"""OS Compatibility dimension scorer (Requirement 7).

Scores a server on how favorable its operating system is for containerization.
The base score is driven by ``os_type``/``os_name`` from the server inventory
(Reqs 7.1-7.3); kernel-dependency, Windows-service (MSSQL/IIS), and
hypervisor-tools signals derived from the process list apply modifiers
(Reqs 7.4-7.7). The final score is clamped to 0-100 (Req 7.8).

The dimension is unscorable (returns ``None``) only when the server has no
inventory data at all, so no ``os_type`` is available (Req 17.2).

Standard library only (Requirement 18.4): this module MUST NOT import
``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

from typing import Optional

from ..models import DimensionScore, ServerRecord

try:  # Prefer the shared helper; tolerate a parallel task not yet creating it.
    from ._util import clamp
except ImportError:  # pragma: no cover - defensive fallback
    def clamp(value: float, low: int = 0, high: int = 100) -> int:
        return int(max(low, min(high, value)))

__all__ = ["score_os_compatibility"]


# --- Base-score lookup tables (research.md section 3, Reqs 7.1-7.3) ----------

_LINUX_98 = {"alpine linux"}
_LINUX_90 = {"ubuntu", "amazon linux", "debian gnu/linux"}
_LINUX_85 = {
    "centos stream",
    "rocky linux",
    "almalinux",
    "red hat enterprise linux server",
}
_LINUX_75 = {"centos linux", "sles"}

# --- Process-signal markers ---------------------------------------------------

# Markers suggesting a workload depends on custom kernel modules / drivers.
# Kept conservative so ordinary Linux servers are not penalized; detection
# defaults to "none" when the process data shows no such markers.
_KERNEL_DEP_MARKERS = (
    "modprobe",
    "insmod",
    "rmmod",
    "kmod",
    ".ko",
    "dkms",
    "kernel-module",
    "kernel_module",
)

# Hypervisor guest tools / daemons (research.md infrastructure-noise list).
_HYPERVISOR_MARKERS = (
    "vmtoolsd",
    "vgauthservice",
    "hv_kvp_daemon",
    "hv_vss_daemon",
    "hv_fcopy_daemon",
)

_MSSQL_MARKERS = ("sqlservr", "mssql")
_IIS_MARKERS = ("w3wp", "inetinfo", "iisexpress", "w3svc")


def _get_field(data: dict, key: str) -> str:
    """Case/format-tolerant lookup of a CSV-derived field.

    Ingestion stores rows with their original header keys; this normalizes
    both the stored keys and the requested key so lookups are robust.
    """

    if not data:
        return ""
    target = key.strip().lower().replace(" ", "_")
    for raw_key, value in data.items():
        if raw_key is None:
            continue
        if str(raw_key).strip().lower().replace(" ", "_") == target:
            return "" if value is None else str(value).strip()
    return ""


def _process_text(process: dict) -> str:
    """Lower-cased name + command line for a process, for marker matching."""

    name = _get_field(process, "process_name")
    cmd = _get_field(process, "process_command_line")
    return f"{name} {cmd}".lower()


def _detect_kernel_dependencies(processes: list[dict]) -> int:
    """Count distinct kernel-dependency markers across the process list.

    Defensive: returns 0 when nothing indicative is present (Req 7.4).
    """

    found: set[str] = set()
    for process in processes or []:
        text = _process_text(process)
        for marker in _KERNEL_DEP_MARKERS:
            if marker in text:
                found.add(marker)
    return len(found)


def _detect_windows_services(processes: list[dict]) -> set[str]:
    """Detect Windows services of interest (MSSQL, IIS) from processes."""

    services: set[str] = set()
    for process in processes or []:
        text = _process_text(process)
        if any(marker in text for marker in _MSSQL_MARKERS):
            services.add("MSSQL")
        if any(marker in text for marker in _IIS_MARKERS):
            services.add("IIS")
    return services


def _has_hypervisor_tools(processes: list[dict]) -> bool:
    """True when guest hypervisor tools/daemons are present (Req 7.7)."""

    for process in processes or []:
        text = _process_text(process)
        if any(marker in text for marker in _HYPERVISOR_MARKERS):
            return True
    return False


def score_os_compatibility(record: ServerRecord) -> Optional[DimensionScore]:
    """Score the OS Compatibility dimension for a server (Requirement 7).

    Returns ``None`` only when the server has no inventory data, so no
    ``os_type`` is available (Req 17.2). Otherwise returns a clamped
    :class:`DimensionScore` (Req 7.8).
    """

    inventory = record.inventory
    if not inventory:
        return None

    os_type = _get_field(inventory, "os_type")
    os_name = _get_field(inventory, "os_name")
    os_version = _get_field(inventory, "os_version")
    os_type_lower = os_type.lower()
    os_name_lower = os_name.lower()

    evidence: list[str] = []

    # Step 1: Base OS score (Reqs 7.1-7.3).
    if os_type_lower == "linux":
        if os_name_lower in _LINUX_98:
            base_score = 98
            finding = f"{os_name or 'Linux'} — purpose-built for containers"
        elif os_name_lower in _LINUX_90:
            base_score = 90
            finding = f"{os_name or 'Linux'} — excellent container base image availability"
        elif os_name_lower in _LINUX_85:
            base_score = 85
            finding = f"{os_name or 'Linux'} — good container support (UBI images available)"
        elif os_name_lower in _LINUX_75:
            base_score = 75
            finding = f"{os_name or 'Linux'} — older distribution, may need base image work"
        else:
            base_score = 70
            finding = f"{os_name or 'Unknown Linux'} — Linux, likely container-compatible"
        evidence.append("Linux OS")
    elif os_type_lower == "windows":
        if "server 2022" in os_name_lower:
            base_score = 45
        elif "server 2019" in os_name_lower:
            base_score = 40
        elif "server 2016" in os_name_lower:
            base_score = 30
        else:
            base_score = 20
        finding = f"{os_name or 'Windows'} — Windows container support is limited"
        evidence.append("Windows OS")
    else:
        base_score = 10
        finding = f"{os_type or 'Unknown'} — unsupported OS for containers"
        evidence.append(f"OS type: {os_type or 'unknown'}")

    if os_name:
        detail = os_name if not os_version else f"{os_name} {os_version}"
        evidence.append(detail)

    # Step 2: Kernel dependency modifier (Req 7.4).
    kernel_deps = _detect_kernel_dependencies(record.processes)
    if kernel_deps == 0:
        kernel_modifier = 0
        evidence.append("no kernel dependencies")
    elif kernel_deps <= 2:
        kernel_modifier = -15
        evidence.append(f"{kernel_deps} kernel dependency signal(s) — privileged container may work")
    else:
        kernel_modifier = -30
        evidence.append(f"{kernel_deps} kernel dependency signals — hard blocker")

    # Step 3: Windows-specific service penalties (Reqs 7.5, 7.6).
    service_modifier = 0
    if os_type_lower == "windows":
        services = _detect_windows_services(record.processes)
        if "MSSQL" in services:
            service_modifier -= 10
            evidence.append("Microsoft SQL Server detected — consider RDS")
        if "IIS" in services:
            service_modifier -= 5
            evidence.append("IIS detected — containerizable but complex")

    # Step 4: Hypervisor tools modifier (Req 7.7).
    if _has_hypervisor_tools(record.processes):
        hyp_modifier = -5
        evidence.append("hypervisor guest tools detected — remove before migration")
    else:
        hyp_modifier = 0

    # Step 5: Clamp (Req 7.8).
    score = clamp(base_score + kernel_modifier + service_modifier + hyp_modifier, 0, 100)

    return DimensionScore(score=score, finding=finding, evidence=evidence)
