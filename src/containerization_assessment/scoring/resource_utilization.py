"""Resource Utilization dimension scorer (Requirement 5).

Scores how well a server's CPU, burst, memory-sizing, and memory-utilization
profile fits a containerized / serverless target. The active-workload scoring
follows the framework in ``research.md`` section 3.3 exactly:

* Base CPU score from average CPU utilization (Req 5.1).
* Burst ratio = peak / avg CPU, using 1.0 when average CPU is 0 (Req 5.3),
  with a burst modifier (Req 5.4).
* Memory sizing modifier from ``total_memory_gb`` (Req 5.5).
* Memory utilization modifier from average memory utilization (Req 5.6).
* Final score clamped to 0-100 (Req 5.7).

Powered-off / inactive workloads (Requirement 5.2)
--------------------------------------------------
``research.md`` assigns a server with 0% average CPU a *high* base score of 90
("idle - perfect for serverless"). Requirement 5.2 explicitly OVERRIDES this:
a server reporting 0% average CPU together with negligible memory AND negligible
network activity is almost certainly powered-off or otherwise inactive, and
must NOT be presented as an attractive modernization candidate. Treating such a
host as "container-ready" would mislead migration planning.

Decision: when :func:`is_inactive_workload` detects this state, the scorer
returns a ``DimensionScore`` with ``score = 0`` and a finding that clearly
states the server is "powered-off/inactive - excluded from modernization", with
supporting evidence. The module also exposes :func:`is_inactive_workload` so the
service / report layer can consult the same predicate directly (for example to
route the server into an "excluded" bucket rather than a migration wave).
Downstream code can therefore rely on EITHER signal:

* ``is_inactive_workload(record) is True``, or
* the Resource Utilization ``DimensionScore.finding`` containing the
  ``"powered-off/inactive"`` marker (see :data:`INACTIVE_FINDING_MARKER`).

This module uses ONLY the Python standard library (Requirement 18.4). It MUST
NOT import ``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

from typing import Optional

from ..models import DimensionScore, ServerRecord

try:  # Prefer the shared helpers; tolerate a parallel scorer creating them.
    from ._util import clamp, parse_float as _to_float
except ImportError:  # pragma: no cover - defensive fallback (stdlib only)

    def clamp(value: float, lo: int, hi: int) -> int:
        """Clamp ``value`` to the inclusive integer range ``[lo, hi]``."""

        return int(max(lo, min(hi, value)))

    def _to_float(value: object):  # type: ignore[no-redef]
        """Best-effort parse of a CSV cell to ``float``; ``None`` if not numeric."""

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


__all__ = ["score_resource_utilization", "is_inactive_workload", "INACTIVE_FINDING_MARKER"]

# Marker embedded in the finding so downstream layers can detect the inactive
# state from the DimensionScore alone (Req 5.2).
INACTIVE_FINDING_MARKER = "powered-off/inactive - excluded from modernization"

# Thresholds for classifying a 0%-CPU server as powered-off / inactive (Req 5.2).
# "Negligible" memory and network activity: essentially no work being done.
_INACTIVE_MEM_UTIL_MAX_PCT = 1.0  # average memory utilization below 1%
_INACTIVE_NETWORK_MAX_MBPS = 0.1  # average + peak network throughput near zero


def _get(mapping: Optional[dict], key: str) -> Optional[float]:
    """Case/space-tolerant numeric lookup against a raw CSV row dict."""

    if not mapping:
        return None
    if key in mapping:
        parsed = _to_float(mapping[key])
        if parsed is not None:
            return parsed
    target = key.strip().lower().replace(" ", "_")
    for raw_key, raw_val in mapping.items():
        if str(raw_key).strip().lower().replace(" ", "_") == target:
            return _to_float(raw_val)
    return None


def is_inactive_workload(record: ServerRecord) -> bool:
    """Return ``True`` when the server is a powered-off / inactive workload.

    Per Requirement 5.2 a server is inactive when it reports 0% average CPU
    utilization together with negligible memory AND negligible network activity.
    Such servers are excluded from modernization recommendations rather than
    being assigned a high readiness score.

    Returns ``False`` when performance data is absent or any of the required
    signals indicate activity (or are missing), so the normal scoring path is
    used instead.
    """

    perf = record.performance
    if not perf:
        return False

    cpu_avg = _get(perf, "cpu_utilization_avg_pct")
    mem_avg = _get(perf, "memory_utilization_avg_pct")
    net_avg = _get(perf, "network_total_avg_mbps")
    net_peak = _get(perf, "network_total_peak_mbps")

    # Require an explicit 0% average CPU signal.
    if cpu_avg is None or cpu_avg != 0:
        return False

    # Memory must be present and negligible.
    if mem_avg is None or mem_avg >= _INACTIVE_MEM_UTIL_MAX_PCT:
        return False

    # Network must be present and negligible (avg, and peak when reported).
    if net_avg is None or net_avg >= _INACTIVE_NETWORK_MAX_MBPS:
        return False
    if net_peak is not None and net_peak >= _INACTIVE_NETWORK_MAX_MBPS:
        return False

    return True


def score_resource_utilization(record: ServerRecord) -> Optional[DimensionScore]:
    """Score the Resource Utilization dimension for a server (Requirement 5).

    Returns ``None`` only when the performance data source is absent for the
    server (Req 17.2). Otherwise returns a clamped 0-100 ``DimensionScore``.
    """

    perf = record.performance
    if not perf:
        return None

    # --- Req 5.2: powered-off / inactive workloads are excluded ---
    if is_inactive_workload(record):
        cpu_avg = _get(perf, "cpu_utilization_avg_pct") or 0.0
        mem_avg = _get(perf, "memory_utilization_avg_pct") or 0.0
        net_avg = _get(perf, "network_total_avg_mbps") or 0.0
        evidence = [
            f"{cpu_avg:.1f}% avg CPU utilization",
            f"{mem_avg:.1f}% avg memory utilization (negligible)",
            f"{net_avg:.2f} Mbps avg network throughput (negligible)",
            "Classified as powered-off/inactive per Requirement 5.2",
        ]
        return DimensionScore(
            score=clamp(0, 0, 100),
            finding=(
                f"Server appears {INACTIVE_FINDING_MARKER}: 0% CPU with negligible "
                "memory and network activity indicates a powered-off or dormant "
                "host, not a high-readiness containerization candidate."
            ),
            evidence=evidence,
        )

    # --- Active workload scoring (research.md section 3.3) ---
    cpu_avg = _get(perf, "cpu_utilization_avg_pct")
    cpu_peak = _get(perf, "cpu_utilization_peak_pct")
    mem_avg = _get(perf, "memory_utilization_avg_pct")
    memory_gb = _get(record.inventory, "total_memory_gb")

    evidence: list[str] = []

    # Step 1: base CPU score from average CPU utilization (Req 5.1).
    cpu_avg_val = cpu_avg if cpu_avg is not None else 0.0
    if cpu_avg is None:
        evidence.append("avg CPU utilization missing; treated as 0%")
    if cpu_avg_val == 0:
        # Idle-but-powered host (failed the inactive test above): research.md
        # base of 90. Not the misleading inactive case.
        cpu_score = 90
        cpu_note = "0% avg CPU (idle but active) - over-provisioned"
    elif cpu_avg_val < 30:
        cpu_score = 85
        cpu_note = f"{cpu_avg_val:.1f}% avg CPU - low/over-provisioned"
    elif cpu_avg_val < 70:
        cpu_score = 75
        cpu_note = f"{cpu_avg_val:.1f}% avg CPU - moderate, good container fit"
    elif cpu_avg_val < 90:
        cpu_score = 55
        cpu_note = f"{cpu_avg_val:.1f}% avg CPU - high, needs careful limits"
    else:
        cpu_score = 35
        cpu_note = f"{cpu_avg_val:.1f}% avg CPU - saturated, investigate first"
    evidence.append(cpu_note)

    # Step 2: burst ratio + modifier (Reqs 5.3, 5.4).
    cpu_peak_val = cpu_peak if cpu_peak is not None else 0.0
    if cpu_avg_val > 0:
        burst_ratio = cpu_peak_val / cpu_avg_val
    else:
        burst_ratio = 1.0  # Req 5.3: avg 0% -> ratio 1.0 regardless of peak
    if burst_ratio <= 2:
        burst_modifier = 5
    elif burst_ratio <= 5:
        burst_modifier = 0
    elif burst_ratio <= 10:
        burst_modifier = -10
    else:
        burst_modifier = -20
    evidence.append(f"burst ratio {burst_ratio:.2f} (modifier {burst_modifier:+d})")

    # Step 3: memory sizing modifier from total_memory_gb (Req 5.5).
    if memory_gb is None:
        mem_modifier = 0
        evidence.append("total memory unknown; sizing modifier 0")
    elif memory_gb <= 4:
        mem_modifier = 5
        evidence.append(f"{memory_gb:.2f} GB memory - fits Fargate easily (+5)")
    elif memory_gb <= 30:
        mem_modifier = 0
        evidence.append(f"{memory_gb:.2f} GB memory - within Fargate max (0)")
    else:
        mem_modifier = -10
        evidence.append(f"{memory_gb:.2f} GB memory - exceeds Fargate, needs EC2 (-10)")

    # Step 4: memory utilization efficiency modifier (Req 5.6).
    if mem_avg is None:
        mem_util_modifier = 0
        evidence.append("avg memory utilization unknown; efficiency modifier 0")
    elif mem_avg < 50:
        mem_util_modifier = 5
        evidence.append(f"{mem_avg:.1f}% avg memory - over-provisioned (+5)")
    elif mem_avg < 80:
        mem_util_modifier = 0
        evidence.append(f"{mem_avg:.1f}% avg memory - balanced (0)")
    else:
        mem_util_modifier = -5
        evidence.append(f"{mem_avg:.1f}% avg memory - tight, careful limits (-5)")

    score = clamp(cpu_score + burst_modifier + mem_modifier + mem_util_modifier, 0, 100)

    finding = (
        f"Resource utilization scored {score}: {cpu_note}; burst ratio "
        f"{burst_ratio:.2f}."
    )

    return DimensionScore(score=score, finding=finding, evidence=evidence)
