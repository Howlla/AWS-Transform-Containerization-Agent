"""Composite scoring, the safety gate, and traffic-light classification.

This module combines the five dimension scores into a single
:class:`~containerization_assessment.models.CompositeResult` (Requirement 8).

Composite score (Req 8.1)
    The weighted sum of the scorable dimension scores using the fixed
    weights in :data:`DIMENSION_WEIGHTS`.

Gate rule (Reqs 8.2, 8.3)
    Any *scorable* dimension whose score is below :data:`GATE_THRESHOLD`
    (20) is a blocking dimension. If one or more blocking dimensions exist,
    the server is classified ``RED`` and the gate-triggered indicator is set
    to ``True`` regardless of the composite value.

Classification (Reqs 8.4-8.7)
    When no blocking dimension exists, the server is classified from the
    composite score: ``GREEN`` for >= 70, ``YELLOW`` for >= 40 and < 70,
    ``RED`` for < 40. In this case gate-triggered is ``False`` and the
    blocking-dimension list is empty.

Unscorable dimensions (Reqs 17.1, 17.2)
    A dimension whose score is ``None`` is unscorable and is *excluded*
    from both the weighted sum and the blocking-dimension set.

    Design decision (documented per the design): missing dimensions are
    excluded from the weighted sum *as-is* — their weights are NOT
    renormalized over the present dimensions. A server missing one or more
    dimensions therefore has a lower composite score because the absent
    weights contribute 0. This keeps composite scores comparable across the
    fleet on a single 0-100 scale and avoids inflating scores from sparse
    data; the separate confidence signal (Requirement 12) reflects the data
    gap rather than the composite hiding it.

Standard library only (Requirement 18.4): this module MUST NOT import
``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

from typing import Optional

from ..models import CompositeResult, DimensionScore

__all__ = ["DIMENSION_WEIGHTS", "GATE_THRESHOLD", "compute_composite"]


# Fixed dimension weights (Req 8.1). They sum to 1.0 when every dimension is
# scorable, so a fully scored server's composite lies on a 0-100 scale.
DIMENSION_WEIGHTS: dict[str, float] = {
    "process_model": 0.25,
    "storage_statefulness": 0.25,
    "resource_utilization": 0.20,
    "network_dependencies": 0.15,
    "os_compatibility": 0.15,
}

# Any dimension scoring below this is a blocking dimension (Reqs 8.2, 22 def).
GATE_THRESHOLD: int = 20


def compute_composite(scores: dict[str, Optional[DimensionScore]]) -> CompositeResult:
    """Combine dimension scores into a composite, gate, and classification.

    Args:
        scores: A mapping of dimension name to its
            :class:`~containerization_assessment.models.DimensionScore`, or
            ``None`` when that dimension is unscorable (Req 17.2). Recognized
            dimension keys are the keys of :data:`DIMENSION_WEIGHTS`.

    Returns:
        A :class:`~containerization_assessment.models.CompositeResult` with
        the composite score, classification, gate-triggered indicator, and
        the list of blocking dimensions.
    """

    # Only consider known, scorable (non-None) dimensions (Reqs 17.1, 17.2).
    scorable = {
        dim: entry.score
        for dim, entry in scores.items()
        if entry is not None and dim in DIMENSION_WEIGHTS
    }

    # Weighted sum over present dimensions; missing weights contribute 0
    # (documented design decision, Reqs 8.1, 17.1).
    composite = float(
        sum(DIMENSION_WEIGHTS[dim] * score for dim, score in scorable.items())
    )

    # Blocking dimensions are scorable dimensions below the gate (Req 8.2).
    blocking_dimensions = [
        dim for dim, score in scorable.items() if score < GATE_THRESHOLD
    ]

    # Gate rule: any blocking dimension forces RED + gate-triggered (Req 8.3).
    if blocking_dimensions:
        return CompositeResult(
            composite_score=composite,
            classification="RED",
            gate_triggered=True,
            blocking_dimensions=blocking_dimensions,
        )

    # No blocking dimension: classify on the composite (Reqs 8.4-8.6).
    if composite >= 70:
        classification = "GREEN"
    elif composite >= 40:
        classification = "YELLOW"
    else:
        classification = "RED"

    # gate-triggered false and empty blocking list (Req 8.7).
    return CompositeResult(
        composite_score=composite,
        classification=classification,
        gate_triggered=False,
        blocking_dimensions=[],
    )
