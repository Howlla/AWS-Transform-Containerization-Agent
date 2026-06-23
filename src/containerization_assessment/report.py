"""Report_Generator: derive per-server reporting fields and the fleet summary.

This module turns the raw scoring outputs (dimension scores, the
:class:`~containerization_assessment.models.CompositeResult`, and the
:class:`~containerization_assessment.models.PlatformRecommendation`) into the
human-facing reporting fields of a
:class:`~containerization_assessment.models.PerServerAssessment` and, ultimately,
the :class:`~containerization_assessment.models.FleetSummary`.

It is built up across three sequential tasks:

* **Helpers (this task)** - effort sizing (Req 10.1-10.6), migration pathway
  (Req 10.7), migration wave (Req 14), and assessment confidence from data
  completeness (Req 12).
* **Remediation generation** - remediation actions for YELLOW servers
  (Req 11), added later.
* **Builders** - ``build_per_server_assessment`` and ``build_fleet_summary``
  (Reqs 13, 15, 17.4), added later.

Standard library only (Requirement 18.4): this module MUST NOT import
``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

import datetime
from typing import Optional

from .models import (
    CompositeResult,
    DimensionScore,
    FleetSummary,
    PerServerAssessment,
    PlatformRecommendation,
    RemediationAction,
    ServerRecord,
)

__all__ = [
    "TOTAL_DATA_SOURCES",
    "estimate_effort",
    "assign_wave",
    "compute_confidence",
    "assign_pathway",
    "build_remediation",
    "build_per_server_assessment",
    "build_fleet_summary",
]


# The seven expected discovery data sources (Req 12.1). Confidence is computed
# as the fraction of these that were present for a given server.
TOTAL_DATA_SOURCES: int = 7


# ---------------------------------------------------------------------------
# Effort sizing (Requirement 10.1-10.6)
# ---------------------------------------------------------------------------
def estimate_effort(
    classification: str,
    os_type: str,
    remediation_actions: list[RemediationAction],
) -> str:
    """Return the T-shirt migration-effort size for a server (Req 10.1-10.6).

    Mapping (transcribed from ``research.md`` ``estimate_effort`` and the EARS
    criteria of Requirement 10):

    * GREEN + Linux -> ``"Small"`` (Req 10.1)
    * GREEN + Windows -> ``"Medium"`` (Req 10.2)
    * YELLOW with <= 2 remediation actions -> ``"Medium"`` (Req 10.3)
    * YELLOW with 3 or 4 remediation actions -> ``"Large"`` (Req 10.4)
    * YELLOW with >= 5 remediation actions -> ``"X-Large"`` (Req 10.5)
    * RED (any OS) -> ``"Not Applicable"`` (Req 10.6)

    Args:
        classification: The traffic-light band (``GREEN`` / ``YELLOW`` / ``RED``);
            compared case-insensitively.
        os_type: The server OS family; only ``Linux`` vs ``Windows`` matters and
            the comparison is case-insensitive.
        remediation_actions: The remediation actions for the server; only the
            count is used (relevant for YELLOW servers).

    Returns:
        One of ``"Small"``, ``"Medium"``, ``"Large"``, ``"X-Large"``, or
        ``"Not Applicable"``.
    """

    band = (classification or "").strip().upper()
    os_family = (os_type or "").strip().lower()
    action_count = len(remediation_actions or [])

    if band == "GREEN":
        # Linux is a direct containerization; Windows containers cost more.
        return "Small" if os_family == "linux" else "Medium"

    if band == "YELLOW":
        if action_count <= 2:
            return "Medium"
        if action_count <= 4:  # 3 or 4 actions
            return "Large"
        return "X-Large"  # 5 or more actions

    # RED (or any non-feasible classification) is not a containerization target.
    return "Not Applicable"


# ---------------------------------------------------------------------------
# Migration wave (Requirement 14.1-14.3)
# ---------------------------------------------------------------------------
def assign_wave(classification: str) -> int:
    """Return the migration wave for a server from its classification (Req 14).

    * GREEN -> wave ``1`` (Req 14.1)
    * YELLOW -> wave ``2`` (Req 14.2)
    * RED (or anything else) -> wave ``3`` (Req 14.3)

    Args:
        classification: The traffic-light band; compared case-insensitively.

    Returns:
        The migration wave number ``1``, ``2``, or ``3``.
    """

    band = (classification or "").strip().upper()
    if band == "GREEN":
        return 1
    if band == "YELLOW":
        return 2
    return 3


# ---------------------------------------------------------------------------
# Assessment confidence from data completeness (Requirement 12.1-12.5)
# ---------------------------------------------------------------------------
def compute_confidence(present_source_count: int) -> tuple[str, str]:
    """Derive a confidence level and rationale from data completeness (Req 12).

    The completeness ratio is ``present_source_count / 7`` (Req 12.1). The
    confidence band is then (Reqs 12.2-12.4):

    * ratio >= 0.85 -> ``"High"``
    * 0.60 <= ratio < 0.85 -> ``"Medium"``
    * ratio < 0.60 -> ``"Low"``

    The rationale always states how many of the seven data sources were present
    (Req 12.5).

    Args:
        present_source_count: The number of the seven expected data sources that
            were present for the server (0-7).

    Returns:
        A ``(confidence, rationale)`` tuple. ``confidence`` is ``"High"``,
        ``"Medium"``, or ``"Low"``; ``rationale`` references the
        present-out-of-seven count.
    """

    present = max(0, int(present_source_count))
    ratio = present / TOTAL_DATA_SOURCES

    if ratio >= 0.85:
        confidence = "High"
        rationale = f"{present}/{TOTAL_DATA_SOURCES} data sources available"
    elif ratio >= 0.60:
        confidence = "Medium"
        rationale = f"{present}/{TOTAL_DATA_SOURCES} data sources available"
    else:
        confidence = "Low"
        rationale = (
            f"{present}/{TOTAL_DATA_SOURCES} data sources available "
            "- assessment may be incomplete"
        )

    return confidence, rationale


# ---------------------------------------------------------------------------
# Migration pathway (Requirement 10.7)
# ---------------------------------------------------------------------------
# Recommended-platform targets that represent a true containerization landing
# zone. Any of these implies a Gartner 7R "Replatform" pathway.
_CONTAINER_TARGETS = frozenset(
    {"AWS_LAMBDA", "AWS_FARGATE", "ECS_ON_EC2", "AWS_EKS", "AWS_ECS"}
)


def assign_pathway(classification: str, platform_target: str) -> str:
    """Return a Gartner 7R-style migration pathway (Req 10.7).

    The pathway is kept consistent with both the classification and the
    recommended platform target produced by the Platform_Recommender:

    * A container target (Lambda / Fargate / ECS / ECS-on-EC2 / EKS) -> ``"Replatform"``
      - the workload moves into a managed container/serverless runtime.
    * ``REHOST_EC2`` -> ``"Rehost"`` - lift-and-shift to EC2 (used for RED /
      unassessable servers that are not container candidates).
    * ``RETAIN`` -> ``"Retain"`` - leave the workload in place (e.g.
      powered-off / inactive hosts).

    When the platform target is unrecognized, the pathway falls back to the
    classification: GREEN/YELLOW (feasible) -> ``"Replatform"``, otherwise
    ``"Retain"``.

    Args:
        classification: The traffic-light band; compared case-insensitively.
        platform_target: The recommended platform target string (see
            :class:`~containerization_assessment.models.PlatformRecommendation`).

    Returns:
        A pathway label: ``"Replatform"``, ``"Rehost"``, or ``"Retain"``.
    """

    target = (platform_target or "").strip().upper()
    band = (classification or "").strip().upper()

    if target in _CONTAINER_TARGETS:
        return "Replatform"
    if target == "REHOST_EC2":
        return "Rehost"
    if target == "RETAIN":
        return "Retain"

    # Unrecognized target: stay consistent with the classification.
    if band in ("GREEN", "YELLOW"):
        return "Replatform"
    return "Retain"


# ---------------------------------------------------------------------------
# Remediation generation (Requirement 11.1-11.3)
# ---------------------------------------------------------------------------
# A dimension "lowered the score" when it scored below the GREEN/healthy band
# (the GREEN threshold is 70 per the framework). Any scorable dimension below
# this value is dragging the composite down and gets a remediation action.
_REMEDIATION_THRESHOLD: int = 70

# Canonical, fixed dimension order so remediation output is deterministic.
_DIMENSION_ORDER: tuple[str, ...] = (
    "process_model",
    "storage_statefulness",
    "resource_utilization",
    "network_dependencies",
    "os_compatibility",
)

# Per-dimension remediation templates: target_state goal + concrete steps.
_REMEDIATION_TEMPLATES: dict[str, tuple[str, list[str]]] = {
    "process_model": (
        "Decompose the workload into single-process, single-purpose containers",
        [
            "Inventory the long-running processes and daemons on the host",
            "Identify the primary application process and its supporting services",
            "Split co-located services into separate container images",
            "Replace host init/systemd supervision with a container entrypoint",
            "Validate each container starts and runs as a single foreground process",
        ],
    ),
    "storage_statefulness": (
        "Externalize persistent storage to Amazon EFS or RDS",
        [
            "Identify data written to local volumes",
            "Classify as database (\u2192 RDS), file share (\u2192 EFS), or object (\u2192 S3)",
            "Refactor application to use network-attached storage",
            "Validate with load testing before migration",
        ],
    ),
    "resource_utilization": (
        "Right-size compute and address burst/saturation before migration",
        [
            "Review CPU, memory, and network utilization trends",
            "Right-size the container task to match steady-state demand",
            "Configure autoscaling or burst headroom for peak periods",
            "Load-test the right-sized configuration to confirm headroom",
        ],
    ),
    "network_dependencies": (
        "Reduce and standardize network connectivity to a container-friendly pattern",
        [
            "Map inbound and outbound connections and the ports in use",
            "Consolidate or eliminate non-standard and ephemeral port usage",
            "Externalize shared dependencies behind stable service endpoints",
            "Document the required security-group / network policy rules",
        ],
    ),
    "os_compatibility": (
        "Migrate to a container-friendly base image or replatform OS-specific services",
        [
            "Identify OS-specific and kernel-level dependencies",
            "Select a supported container base image for the runtime",
            "Replatform or replace incompatible Windows/OS services",
            "Rebuild and smoke-test the application on the new base image",
        ],
    ),
}


def _action_effort(score: int) -> str:
    """Size a single remediation action by how far the dimension is below target.

    The further a dimension sits below the GREEN threshold (70), the more work
    the corresponding remediation represents:

    * score >= 55 -> ``"Small"`` (just under target)
    * 40 <= score < 55 -> ``"Medium"``
    * score < 40 -> ``"Large"``
    """

    if score >= 55:
        return "Small"
    if score >= 40:
        return "Medium"
    return "Large"


def build_remediation(
    record: ServerRecord,
    scores: dict[str, Optional[DimensionScore]],
    classification: str,
) -> list[RemediationAction]:
    """Build remediation actions for a server (Req 11.1-11.3).

    Remediation actions are produced only for YELLOW servers and target the
    dimensions that lowered the composite score (scorable dimensions scoring
    below the GREEN threshold of 70). GREEN servers yield an empty list
    (Req 11.3); RED servers are routed to rehost/retain and also yield an empty
    list here.

    Each produced action populates the target ``dimension``, the
    ``current_finding`` (taken from the dimension's :class:`DimensionScore`),
    a dimension-appropriate ``target_state`` goal, a per-action
    ``estimated_effort`` T-shirt size (sized by how far below target the
    dimension scored), and a non-empty ``specific_steps`` list (Req 11.2).

    Actions are emitted in a fixed canonical dimension order
    (``process_model``, ``storage_statefulness``, ``resource_utilization``,
    ``network_dependencies``, ``os_compatibility``) so the output is
    deterministic and reproducible.

    For YELLOW servers, at least one action is always returned (Req 11.1): if
    no dimension is below the threshold (an edge case), the lowest-scoring
    scorable dimension is targeted instead.

    Args:
        record: The joined discovery data for the server. Reserved for richer
            findings; the current implementation derives findings from ``scores``.
        scores: Mapping of dimension name to its :class:`DimensionScore`, or
            ``None`` for an unscorable dimension (which is skipped).
        classification: The traffic-light band; compared case-insensitively.

    Returns:
        A list of :class:`RemediationAction`; empty for GREEN and RED.
    """

    band = (classification or "").strip().upper()
    if band != "YELLOW":
        return []

    # Scorable dimensions in canonical order, paired with their scores.
    scorable = [
        (name, scores[name])
        for name in _DIMENSION_ORDER
        if scores.get(name) is not None
    ]

    # Dimensions that lowered the score: scorable and below the GREEN threshold.
    targets = [
        (name, ds) for name, ds in scorable if ds.score < _REMEDIATION_THRESHOLD
    ]

    # Guarantee at least one action for YELLOW (Req 11.1). If nothing is below
    # the threshold, target the lowest-scoring scorable dimension.
    if not targets and scorable:
        lowest = min(scorable, key=lambda item: item[1].score)
        targets = [lowest]

    actions: list[RemediationAction] = []
    for name, ds in targets:
        target_state, steps = _REMEDIATION_TEMPLATES[name]
        actions.append(
            RemediationAction(
                dimension=name,
                current_finding=ds.finding,
                target_state=target_state,
                estimated_effort=_action_effort(ds.score),
                specific_steps=list(steps),
            )
        )

    return actions


# ---------------------------------------------------------------------------
# Per-server assessment builder (Requirement 13)
# ---------------------------------------------------------------------------
def _inventory_field(inventory: Optional[dict], key: str) -> str:
    """Return a stripped string for ``key`` from ``inventory`` (defensive)."""

    if not inventory:
        return ""
    value = inventory.get(key)
    if value is None:
        return ""
    return str(value).strip()


def _build_os_summary(inventory: Optional[dict]) -> str:
    """Compose a human-readable OS summary from inventory (Req 13).

    Combines ``os_name`` + ``os_version`` into an OS label and appends the
    hypervisor (e.g. ``"Alpine Linux 3.20.3 on Hyper-V"``). All fields are
    treated defensively: missing pieces are simply omitted, and when nothing is
    known the summary falls back to ``"Unknown OS"``.
    """

    os_name = _inventory_field(inventory, "os_name")
    os_version = _inventory_field(inventory, "os_version")
    hypervisor = _inventory_field(inventory, "hypervisor_type")

    os_label = " ".join(part for part in (os_name, os_version) if part)
    if not os_label:
        os_label = "Unknown OS"

    if hypervisor:
        return f"{os_label} on {hypervisor}"
    return os_label


def build_per_server_assessment(
    record: ServerRecord,
    scores: dict[str, Optional[DimensionScore]],
    composite: CompositeResult,
    platform: PlatformRecommendation,
) -> PerServerAssessment:
    """Assemble the full :class:`PerServerAssessment` for a server (Req 13).

    Pulls together the identity, OS summary, composite scoring outputs, the
    per-dimension scores (preserving ``None`` for unscorable dimensions per
    Req 17.2 / 13.3), the recommended platform, and all derived reporting
    fields (pathway, effort, confidence, remediation, wave).

    Remediation is built *before* effort sizing so that YELLOW effort reflects
    the number of remediation actions (Req 10.3-10.5).

    Args:
        record: The joined discovery data for the server.
        scores: Mapping of dimension name to its :class:`DimensionScore` or
            ``None`` when the dimension was unscorable.
        composite: The composite scoring / gate / classification result.
        platform: The recommended AWS target platform.

    Returns:
        A fully-populated :class:`PerServerAssessment`.
    """

    server_id = record.server_id
    server_name = record.server_name or server_id

    os_summary = _build_os_summary(record.inventory)
    os_type = _inventory_field(record.inventory, "os_type")

    classification = composite.classification

    # Remediation FIRST so YELLOW effort can reflect the action count (Req 10).
    remediation_actions = build_remediation(record, scores, classification)
    estimated_effort = estimate_effort(classification, os_type, remediation_actions)

    migration_pathway = assign_pathway(classification, platform.target)
    confidence, confidence_rationale = compute_confidence(len(record.present_sources))
    migration_wave = assign_wave(classification)

    return PerServerAssessment(
        server_id=server_id,
        server_name=server_name,
        os_summary=os_summary,
        composite_score=composite.composite_score,
        classification=classification,
        gate_triggered=composite.gate_triggered,
        blocking_dimensions=list(composite.blocking_dimensions),
        dimension_scores=scores,
        recommended_platform=platform,
        migration_pathway=migration_pathway,
        estimated_effort=estimated_effort,
        confidence=confidence,
        confidence_rationale=confidence_rationale,
        remediation_actions=remediation_actions,
        migration_wave=migration_wave,
    )


# ---------------------------------------------------------------------------
# Fleet summary builder (Requirements 15, 17.4)
# ---------------------------------------------------------------------------
# Fixed wave descriptions (research.md fleet sample / Req 15.3).
_WAVE_DESCRIPTIONS: dict[str, str] = {
    "wave_1": "Container-ready, immediate migration",
    "wave_2": "Requires remediation, 2-4 week prep",
    "wave_3": "Deferred or excluded from containerization",
}


def build_fleet_summary(
    assessments: list[PerServerAssessment],
    unassessable: list[str],
) -> FleetSummary:
    """Aggregate per-server assessments into a :class:`FleetSummary` (Req 15, 17.4).

    Produces fleet-level rollups: total assessed, classification counts, wave
    counts with descriptions, platform distribution, and the top blocking
    dimensions (each with a count and a representative finding). The full
    per-server array is carried through (Req 15.6), alongside the list of
    unassessable server ids (Req 17.4).

    Determinism: ``top_blocking_dimensions`` is sorted by count descending,
    then by dimension name ascending, so output is stable.

    Args:
        assessments: The per-server assessments to aggregate.
        unassessable: Server ids that could not be assessed (Req 17.4).

    Returns:
        A populated :class:`FleetSummary`.
    """

    # Classification summary - always include all three keys (Req 15.2).
    classification_summary: dict[str, int] = {"GREEN": 0, "YELLOW": 0, "RED": 0}

    # Wave counts keyed wave_1/wave_2/wave_3 (Req 15.3).
    wave_counts: dict[str, int] = {"wave_1": 0, "wave_2": 0, "wave_3": 0}

    platform_distribution: dict[str, int] = {}

    # Aggregate blocking dimensions -> count + a representative finding.
    blocking_counts: dict[str, int] = {}
    blocking_findings: dict[str, str] = {}

    for assessment in assessments:
        band = (assessment.classification or "").strip().upper()
        if band in classification_summary:
            classification_summary[band] += 1

        wave_key = f"wave_{assessment.migration_wave}"
        if wave_key in wave_counts:
            wave_counts[wave_key] += 1

        target = assessment.recommended_platform.target
        platform_distribution[target] = platform_distribution.get(target, 0) + 1

        for dimension in assessment.blocking_dimensions:
            blocking_counts[dimension] = blocking_counts.get(dimension, 0) + 1
            # Capture a representative finding for the dimension from a server
            # whose blocking set includes it (first one wins, deterministically).
            if dimension not in blocking_findings:
                score = assessment.dimension_scores.get(dimension)
                if score is not None:
                    blocking_findings[dimension] = score.finding

    migration_waves: dict[str, dict] = {
        key: {"count": wave_counts[key], "description": _WAVE_DESCRIPTIONS[key]}
        for key in ("wave_1", "wave_2", "wave_3")
    }

    # Sort by count desc, then dimension name asc, for stable output.
    top_blocking_dimensions: list[dict] = [
        {
            "dimension": dimension,
            "count": count,
            "common_finding": blocking_findings.get(dimension, ""),
        }
        for dimension, count in sorted(
            blocking_counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]

    return FleetSummary(
        assessment_date=datetime.date.today().isoformat(),
        total_servers_assessed=len(assessments),
        classification_summary=classification_summary,
        migration_waves=migration_waves,
        platform_distribution=platform_distribution,
        top_blocking_dimensions=top_blocking_dimensions,
        unassessable_servers=list(unassessable),
        servers=list(assessments),
    )
