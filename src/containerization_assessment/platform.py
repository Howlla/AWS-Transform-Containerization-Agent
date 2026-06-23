"""Platform_Recommender: map a feasible server to an AWS target platform.

Responsible for Requirement 9. ``recommend_platform`` evaluates platform
eligibility in a strict, short-circuiting order (Req 9.1):

    AWS Lambda -> AWS Fargate -> ECS on EC2 -> AWS EKS -> default AWS ECS

following the predicates in Reqs 9.2-9.6. The first matching branch wins, and
every recommendation carries a non-empty, human-readable rationale (Req 9.7).

Servers that are not viable containerization candidates are routed away from a
container platform entirely: a server classified ``RED`` by the gate rule, or a
powered-off / inactive workload, is mapped to a rehost/retain pathway
(``REHOST_EC2`` / ``RETAIN``) rather than to Lambda/Fargate/ECS/EKS. A server
whose composite result is missing (unassessable) is likewise routed to rehost.

The implementation mirrors the sequential ``recommend_platform`` reference in
``research.md`` section 3.4 but adapts it to operate over a
:class:`~containerization_assessment.models.ServerRecord`, the per-dimension
:class:`~containerization_assessment.models.DimensionScore` mapping, and the
:class:`~containerization_assessment.models.CompositeResult`. Every input is
treated defensively: raw CSV cells may be strings or missing, dimension scores
may be ``None`` (unscorable, Req 17.2), and a ``None`` dimension is never
treated as satisfying a ``>=`` threshold.

This module uses ONLY the Python standard library (Requirement 18.4). It MUST
NOT import ``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

import re
from typing import Optional

from .models import (
    CompositeResult,
    DimensionScore,
    PlatformRecommendation,
    ServerRecord,
)

try:  # Prefer the shared numeric parsers.
    from .scoring._util import parse_float, parse_int
except Exception:  # pragma: no cover - defensive fallback (stdlib only)

    def parse_float(value: object) -> Optional[float]:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value).strip()
        if text == "":
            return None
        try:
            return float(text)
        except ValueError:
            return None

    def parse_int(value: object) -> Optional[int]:
        parsed = parse_float(value)
        return None if parsed is None else int(parsed)


try:  # Reuse the inactive-workload predicate when available.
    from .scoring.resource_utilization import (
        INACTIVE_FINDING_MARKER,
        is_inactive_workload,
    )
except Exception:  # pragma: no cover - defensive fallback
    INACTIVE_FINDING_MARKER = "powered-off/inactive - excluded from modernization"

    def is_inactive_workload(record: ServerRecord) -> bool:  # type: ignore[misc]
        return False


__all__ = ["recommend_platform"]

# Dimension keys (see Scoring_Engine output mapping).
_STORAGE = "storage_statefulness"
_PROCESS = "process_model"
_NETWORK = "network_dependencies"

# Markers that suggest an event-driven / short-lived process pattern (Req 9.2).
_EVENT_DRIVEN_MARKERS = (
    "lambda",
    "cron",
    "crond",
    "event",
    "queue",
    "worker",
    "consumer",
    "sqs",
    "kafka",
    "celery",
    "sidekiq",
    "scheduler",
    "trigger",
    "batch",
    "function",
)

# Markers suggesting a process needs privileged / host-level access (Req 9.3).
_PRIVILEGED_MARKERS = (
    "--privileged",
    "privileged",
    "modprobe",
    "insmod",
    "rmmod",
    "iptables",
    "ip6tables",
    "mount ",
    "sysctl",
    "setcap",
    "/dev/",
    "cap_sys_admin",
    "kernel module",
)

# Markers suggesting a GPU workload (Req 9.3 / 9.4).
_GPU_MARKERS = (
    "nvidia",
    "cuda",
    "nvcc",
    "cudnn",
    "tensorrt",
    "rocm",
    "gpu",
    "/dev/nvidia",
)

# Markers suggesting the workload requires a specific EC2 instance type (Req 9.4).
_INSTANCE_TYPE_KEYS = (
    "instance_type",
    "required_instance_type",
    "ec2_instance_type",
    "preferred_instance_type",
)


def _score_of(
    scores: dict[str, Optional[DimensionScore]], key: str
) -> Optional[int]:
    """Return the integer score for a dimension, or ``None`` when unscorable.

    A missing key or a ``None`` :class:`DimensionScore` both yield ``None`` so a
    threshold check (``>=``) never treats an unscorable dimension as satisfied.
    """

    dim = scores.get(key) if scores else None
    if dim is None:
        return None
    return dim.score


def _meets(score: Optional[int], threshold: int) -> bool:
    """``True`` only when ``score`` is present AND ``>= threshold`` (Req 17.2)."""

    return score is not None and score >= threshold


def _lookup(row: object, keys: tuple[str, ...]) -> Optional[str]:
    """First non-empty value among ``keys`` from a raw CSV row (tolerant)."""

    if not isinstance(row, dict):
        return None
    normalized = {
        str(k).strip().lower().replace(" ", "_"): v
        for k, v in row.items()
        if k is not None
    }
    for key in keys:
        target = key.strip().lower().replace(" ", "_")
        if target in normalized:
            value = normalized[target]
            if value is not None and str(value).strip() != "":
                return str(value).strip()
    return None


def _inventory_value(record: ServerRecord, keys: tuple[str, ...]) -> Optional[str]:
    return _lookup(record.inventory, keys)


def _total_memory_gb(record: ServerRecord) -> Optional[float]:
    return parse_float(_inventory_value(record, ("total_memory_gb", "memory_gb")))


def _cpu_count(record: ServerRecord) -> Optional[int]:
    return parse_int(_inventory_value(record, ("cpu_count", "vcpu_count", "vcpus")))


def _process_text(process: dict) -> str:
    """Lower-cased name + command line for marker matching."""

    name = _lookup(process, ("process_name", "name")) or ""
    cmd = _lookup(
        process, ("process_command_line", "command_line", "cmdline", "command")
    ) or ""
    return f"{name} {cmd}".lower()


def is_event_driven(record: ServerRecord) -> bool:
    """Detect an event-driven / short-duration process pattern (Req 9.2).

    Defensive by design: it returns ``True`` only on positive evidence found in
    a process name or command line (cron/lambda/event/queue/worker markers). If
    there are no processes, or no marker is found, it returns ``False`` so that
    Lambda is recommended only when there is real supporting signal.
    """

    for proc in record.processes or []:
        text = _process_text(proc)
        if any(marker in text for marker in _EVENT_DRIVEN_MARKERS):
            return True
    return False


def requires_privileged_access(processes: list[dict]) -> bool:
    """Detect a process that needs privileged / host-level access (Req 9.3)."""

    for proc in processes or []:
        text = _process_text(proc)
        if any(marker in text for marker in _PRIVILEGED_MARKERS):
            return True
    return False


def requires_gpu(processes: list[dict]) -> bool:
    """Detect a GPU-dependent workload from process signals (Reqs 9.3, 9.4)."""

    for proc in processes or []:
        text = _process_text(proc)
        if any(marker in text for marker in _GPU_MARKERS):
            return True
    return False


def requires_persistent_host_storage(storage_performance: Optional[dict]) -> bool:
    """Detect a need for persistent host storage (Req 9.4).

    Heuristic and defensive: treats the presence of a local/direct-attached disk
    device type, or a non-trivial sustained IOPS profile on a local filesystem,
    as evidence of persistent host-storage needs. Returns ``False`` when storage
    performance data is absent (undetectable, not present).
    """

    if not isinstance(storage_performance, dict):
        return False

    disk_type = _lookup(
        storage_performance, ("disk_device_type", "disk_type", "device_type")
    )
    if disk_type is not None:
        lowered = disk_type.lower()
        if any(token in lowered for token in ("local", "direct", "instance", "ephemeral-")):
            return True

    avg_iops = parse_float(
        _lookup(storage_performance, ("disk_total_iops_avg", "iops_avg"))
    )
    if avg_iops is not None and avg_iops >= 100:
        return True

    return False


def requires_specific_instance_type(record: ServerRecord) -> bool:
    """Detect a hard requirement for a specific EC2 instance type (Req 9.4)."""

    return _inventory_value(record, _INSTANCE_TYPE_KEYS) is not None


def _distinct_target_ports(connections: list[dict]) -> int:
    ports: set[str] = set()
    for conn in connections or []:
        port = _lookup(conn, ("target_port", "targetport", "dest_port", "dport"))
        if port is not None:
            ports.add(port)
    return len(ports)


def _distinct_connected_services(connections: list[dict]) -> int:
    services: set[str] = set()
    for conn in connections or []:
        svc = _lookup(
            conn,
            (
                "target_server_id",
                "target_process_name",
                "target_address",
                "target_ip",
            ),
        )
        if svc is not None:
            services.add(svc)
    return len(services)


def has_many_microservices(record: ServerRecord) -> bool:
    """Detect a many-microservices topology (Req 9.5).

    Keys off a high count of distinct connected services/ports. Defensive: with
    no network data this returns ``False``.
    """

    connections = record.network_connections or []
    if not connections:
        return False
    return (
        _distinct_connected_services(connections) >= 10
        or _distinct_target_ports(connections) >= 10
    )


def requires_kubernetes_native_tooling(record: ServerRecord) -> bool:
    """Detect Kubernetes-native tooling on the host (Req 9.5).

    Looks for kube/helm/istio/container-orchestrator markers in process data.
    Defensive: returns ``False`` without positive evidence.
    """

    markers = (
        "kubelet",
        "kube-proxy",
        "kubectl",
        "kubeadm",
        "helm",
        "istio",
        "envoy",
        "containerd",
        "crio",
        "cri-o",
        "etcd",
        "k3s",
        "k8s",
        "kubernetes",
    )
    for proc in record.processes or []:
        text = _process_text(proc)
        if any(marker in text for marker in markers):
            return True
    return False


def recommend_platform(
    record: ServerRecord,
    scores: dict[str, Optional[DimensionScore]],
    composite: CompositeResult,
) -> PlatformRecommendation:
    """Recommend an AWS target platform for a server (Requirement 9).

    Evaluation is strictly ordered and short-circuits at the first match:
    Lambda -> Fargate -> ECS on EC2 -> EKS -> default ECS (Reqs 9.1-9.6). RED
    and unassessable servers, and powered-off/inactive workloads, are routed to
    a rehost/retain pathway instead of a container platform. Every returned
    recommendation has a non-empty rationale (Req 9.7).
    """

    # --- Non-feasible servers are routed away from container platforms ---
    if composite is None:
        return PlatformRecommendation(
            target="REHOST_EC2",
            rationale=(
                "No composite assessment available for this server; routing to a "
                "rehost-to-EC2 pathway rather than a container platform until the "
                "workload can be assessed."
            ),
        )

    # A powered-off / inactive host is not a modernization candidate (Req 5.2):
    # retain it rather than recommending any migration target.
    if is_inactive_workload(record):
        return PlatformRecommendation(
            target="RETAIN",
            rationale=(
                "Server appears powered-off/inactive (0% CPU with negligible "
                "memory and network activity); retain in place rather than "
                "containerizing until activity is confirmed."
            ),
        )

    if str(composite.classification).upper() == "RED":
        blocking = ", ".join(composite.blocking_dimensions) or "one or more dimensions"
        return PlatformRecommendation(
            target="REHOST_EC2",
            rationale=(
                "Server classified RED by the gate rule "
                f"(blocking: {blocking}); not a viable containerization candidate, "
                "so routing to a rehost-to-EC2 pathway rather than a container "
                "platform."
            ),
        )

    memory_gb = _total_memory_gb(record)
    cpu_count = _cpu_count(record)
    processes = record.processes or []

    storage_score = _score_of(scores, _STORAGE)
    process_score = _score_of(scores, _PROCESS)

    gpu = requires_gpu(processes)
    privileged = requires_privileged_access(processes)

    # --- Check 1: AWS Lambda (Req 9.2) ---
    lambda_eligible = (
        _meets(storage_score, 90)
        and memory_gb is not None
        and memory_gb <= 10
        and _meets(process_score, 85)
        and is_event_driven(record)
    )
    if lambda_eligible:
        return PlatformRecommendation(
            target="AWS_LAMBDA",
            rationale=(
                "Stateless, event-driven workload "
                f"(storage statefulness {storage_score}, process model "
                f"{process_score}) with {memory_gb:g} GB memory (<=10 GB); fits "
                "AWS Lambda."
            ),
        )

    # --- Check 2: AWS Fargate (Req 9.3) ---
    fargate_eligible = (
        cpu_count is not None
        and cpu_count <= 4
        and memory_gb is not None
        and memory_gb <= 30
        and _meets(storage_score, 60)
        and not privileged
        and not gpu
    )
    if fargate_eligible:
        return PlatformRecommendation(
            target="AWS_FARGATE",
            rationale=(
                "Serverless container fit: "
                f"{cpu_count} vCPU (<=4), {memory_gb:g} GB memory (<=30 GB), "
                f"storage statefulness {storage_score} (>=60), no privileged or "
                "GPU requirements; recommend AWS Fargate."
            ),
        )

    # --- Check 3: ECS on EC2 (Req 9.4) ---
    persistent_host_storage = requires_persistent_host_storage(record.storage_performance)
    specific_instance = requires_specific_instance_type(record)
    large_memory = memory_gb is not None and memory_gb > 30
    if gpu or large_memory or persistent_host_storage or specific_instance:
        reasons: list[str] = []
        if gpu:
            reasons.append("GPU requirement")
        if large_memory:
            reasons.append(f"{memory_gb:g} GB memory (>30 GB)")
        if persistent_host_storage:
            reasons.append("persistent host storage needs")
        if specific_instance:
            reasons.append("a specific instance-type requirement")
        return PlatformRecommendation(
            target="ECS_ON_EC2",
            rationale=(
                "Requires EC2-backed containers due to "
                + ", ".join(reasons)
                + "; recommend ECS on EC2."
            ),
        )

    # --- Check 4: AWS EKS (Req 9.5) ---
    many_microservices = has_many_microservices(record)
    k8s_native = requires_kubernetes_native_tooling(record)
    if composite.composite_score >= 70 and (many_microservices or k8s_native):
        driver = (
            "a many-microservices topology"
            if many_microservices
            else "Kubernetes-native tooling"
        )
        return PlatformRecommendation(
            target="AWS_EKS",
            rationale=(
                "Complex orchestration warranted "
                f"(composite score {composite.composite_score:g} >= 70) with "
                f"{driver}; recommend AWS EKS."
            ),
        )

    # --- Default: AWS ECS general purpose (Req 9.6) ---
    return PlatformRecommendation(
        target="AWS_ECS",
        rationale=(
            "No specialized platform constraints detected; recommend AWS ECS as "
            "the general-purpose container platform."
        ),
    )
