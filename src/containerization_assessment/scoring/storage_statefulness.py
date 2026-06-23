"""Storage Statefulness dimension scorer (Requirement 4).

Scores how compatible a server's storage/persistence profile is with
containerization. The base score is derived from average IOPS and then
adjusted by filesystem, capacity, and disk-type modifiers. The result is
clamped to the inclusive range 0-100 (Req 4.7).

Inputs are joined onto the :class:`ServerRecord` from two CSV-derived
sources:

* ``storage_performance`` (``server_storage_performance.csv``):
  ``file_system``, ``disk_total_gb``, ``disk_used_gb``,
  ``disk_total_iops_avg``, ``disk_total_iops_peak``,
  ``disk_total_throughput_avg_mbps``.
* ``storage_config`` (``storage_config.csv``): ``disk_device_type``,
  ``disk_provisioned_gb``, ``disk_interface_type``.

The function returns ``None`` only when BOTH storage sources are absent
for the server (Req 17.2). When only one source is present it scores
using whatever data is available.

Standard-library only (Requirement 18.4). MUST NOT import
``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

from typing import Optional

from ..models import DimensionScore, ServerRecord
from ._util import clamp, parse_float

__all__ = ["score_storage_statefulness"]

# Neutral base used only when no average-IOPS reading is available
# (e.g. storage_config present but storage_performance absent). Statefulness
# cannot be inferred from IOPS in that case, so we start from a midpoint and
# let the available modifiers adjust it.
_NEUTRAL_BASE = 50


def score_storage_statefulness(record: ServerRecord) -> Optional[DimensionScore]:
    """Score the storage statefulness dimension for a single server.

    Returns ``None`` only when both ``storage_performance`` and
    ``storage_config`` are absent (Req 17.2); otherwise returns a
    :class:`DimensionScore` with a clamped 0-100 integer score.
    """
    perf = record.storage_performance
    config = record.storage_config

    # Req 17.2: unscorable only when every storage input source is absent.
    if not perf and not config:
        return None

    perf = perf or {}
    config = config or {}

    evidence: list[str] = []

    # Step 1: base score from average IOPS (Req 4.1).
    avg_iops = parse_float(perf.get("disk_total_iops_avg"))
    if avg_iops is None:
        base_score = _NEUTRAL_BASE
        if perf:
            evidence.append(
                "Average IOPS unavailable; using neutral base "
                f"{_NEUTRAL_BASE}."
            )
        else:
            evidence.append(
                "No storage performance data; using neutral base "
                f"{_NEUTRAL_BASE}."
            )
    elif avg_iops == 0:
        base_score = 100
        evidence.append("Average IOPS 0 (completely stateless): base 100.")
    elif avg_iops < 10:
        base_score = 85
        evidence.append(
            f"Average IOPS {avg_iops:g} (<10, minimal writes): base 85."
        )
    elif avg_iops < 50:
        base_score = 65
        evidence.append(
            f"Average IOPS {avg_iops:g} (<50, moderate): base 65."
        )
    elif avg_iops < 200:
        base_score = 40
        evidence.append(
            f"Average IOPS {avg_iops:g} (<200, significant): base 40."
        )
    else:
        base_score = 15
        evidence.append(
            f"Average IOPS {avg_iops:g} (>=200, heavy I/O): base 15."
        )

    peak_iops = parse_float(perf.get("disk_total_iops_peak"))
    if peak_iops is not None:
        evidence.append(f"Peak IOPS {peak_iops:g}.")

    # Step 2: filesystem modifier (Reqs 4.2, 4.3).
    fs_modifier = 0
    file_system = perf.get("file_system")
    fs_normalized = str(file_system).strip().lower() if file_system else ""
    if fs_normalized in ("ext4", "xfs"):
        fs_modifier = 5
        evidence.append(
            f"Filesystem {str(file_system).strip()} (Linux-native): +5."
        )
    elif fs_normalized == "ntfs":
        fs_modifier = -15
        evidence.append("Filesystem NTFS (Windows-dependent): -15.")
    elif file_system:
        evidence.append(f"Filesystem {str(file_system).strip()}: no modifier.")

    # Step 3: capacity modifier based on disk used (Req 4.4).
    capacity_modifier = 0
    used_gb = parse_float(perf.get("disk_used_gb"))
    if used_gb is not None:
        if used_gb < 10:
            capacity_modifier = 5
            evidence.append(f"Disk used {used_gb:g} GB (<10, ephemeral): +5.")
        elif used_gb < 50:
            capacity_modifier = 0
            evidence.append(f"Disk used {used_gb:g} GB (<50, manageable): 0.")
        elif used_gb < 100:
            capacity_modifier = -10
            evidence.append(
                f"Disk used {used_gb:g} GB (<100, needs PV strategy): -10."
            )
        else:
            capacity_modifier = -25
            evidence.append(
                f"Disk used {used_gb:g} GB (>=100, major stateful concern): -25."
            )

    # Step 4: disk-type modifier from config (Reqs 4.5, 4.6).
    type_modifier = 0
    disk_type = config.get("disk_device_type")
    disk_type_clean = str(disk_type).strip() if disk_type else ""
    disk_type_normalized = disk_type_clean.lower()
    if disk_type_normalized in ("nvme ssd", "ssd"):
        type_modifier = 5
        evidence.append(f"Disk type {disk_type_clean} (modern SSD): +5.")
    elif disk_type_normalized == "hdd":
        type_modifier = -5
        evidence.append("Disk type HDD (legacy, possibly persistent): -5.")
    elif disk_type_clean:
        evidence.append(f"Disk type {disk_type_clean}: no modifier.")

    raw_score = base_score + fs_modifier + capacity_modifier + type_modifier
    score = clamp(raw_score, 0, 100)  # Req 4.7

    finding = _build_finding(score, avg_iops)

    return DimensionScore(score=score, finding=finding, evidence=evidence)


def _build_finding(score: int, avg_iops: Optional[float]) -> str:
    """Produce a concise human-readable finding for the score."""
    if avg_iops is None:
        iops_phrase = "storage activity could not be measured"
    elif avg_iops == 0:
        iops_phrase = "no measured disk activity (stateless)"
    elif avg_iops < 50:
        iops_phrase = "low-to-moderate disk activity"
    elif avg_iops < 200:
        iops_phrase = "significant disk activity (likely needs external volumes)"
    else:
        iops_phrase = "heavy disk activity (likely a stateful datastore)"

    if score >= 70:
        verdict = "Storage profile is container-friendly"
    elif score >= 40:
        verdict = "Storage profile needs a persistence strategy"
    else:
        verdict = "Storage profile is strongly stateful"

    return f"{verdict}; {iops_phrase} (score {score})."
