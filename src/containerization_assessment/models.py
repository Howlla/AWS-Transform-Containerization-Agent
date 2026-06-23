"""Domain models for the Containerization Assessment core library.

All domain types are :class:`dataclasses.dataclass` instances. The output
types (:class:`PerServerAssessment` and :class:`FleetSummary`, and the nested
types they contain) provide explicit ``to_dict()`` and ``from_dict()`` methods
to guarantee lossless JSON round-trip integrity (Requirement 16).

``Optional`` fields serialize as JSON ``null``; an unscorable dimension score
(``None``) serializes as ``null`` in the ``dimension_scores`` mapping
(Requirement 17.2).

This module uses ONLY the Python standard library (Requirement 18.4). It MUST
NOT import ``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

__all__ = [
    "DimensionScore",
    "ServerRecord",
    "CompositeResult",
    "PlatformRecommendation",
    "RemediationAction",
    "PerServerAssessment",
    "FleetSummary",
]


@dataclass(frozen=True)
class DimensionScore:
    """The score, finding, and supporting evidence for a single dimension."""

    score: int  # 0-100
    finding: str
    evidence: list[str]

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "finding": self.finding,
            "evidence": list(self.evidence),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DimensionScore":
        return cls(
            score=data["score"],
            finding=data["finding"],
            evidence=list(data["evidence"]),
        )


@dataclass
class ServerRecord:
    """One server's joined discovery data across all parsed data sources.

    This is an internal pipeline type (not part of the JSON output contract),
    so it does not provide ``to_dict``/``from_dict``.
    """

    server_id: str
    server_name: Optional[str]
    inventory: Optional[dict]
    performance: Optional[dict]
    processes: list[dict]
    network_connections: list[dict]
    network_interfaces: list[dict]
    storage_performance: Optional[dict]
    storage_config: Optional[dict]
    present_sources: set[str]  # which of the 7 sources had data (Req 2.4)


@dataclass
class CompositeResult:
    """The result of composite scoring, the gate rule, and classification."""

    composite_score: float
    classification: str  # GREEN | YELLOW | RED
    gate_triggered: bool
    blocking_dimensions: list[str]


@dataclass
class PlatformRecommendation:
    """An AWS target platform recommendation with a human-readable rationale."""

    target: str  # AWS_LAMBDA | AWS_FARGATE | ECS_ON_EC2 | AWS_EKS | AWS_ECS | REHOST_EC2 | RETAIN
    rationale: str

    def to_dict(self) -> dict:
        return {"target": self.target, "rationale": self.rationale}

    @classmethod
    def from_dict(cls, data: dict) -> "PlatformRecommendation":
        return cls(target=data["target"], rationale=data["rationale"])


@dataclass
class RemediationAction:
    """A single remediation action required before a YELLOW server can migrate."""

    dimension: str
    current_finding: str
    target_state: str
    estimated_effort: str
    specific_steps: list[str]

    def to_dict(self) -> dict:
        return {
            "dimension": self.dimension,
            "current_finding": self.current_finding,
            "target_state": self.target_state,
            "estimated_effort": self.estimated_effort,
            "specific_steps": list(self.specific_steps),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RemediationAction":
        return cls(
            dimension=data["dimension"],
            current_finding=data["current_finding"],
            target_state=data["target_state"],
            estimated_effort=data["estimated_effort"],
            specific_steps=list(data["specific_steps"]),
        )


@dataclass
class PerServerAssessment:
    """The structured assessment of a single server (Requirement 13)."""

    server_id: str
    server_name: str
    os_summary: str
    composite_score: float
    classification: str
    gate_triggered: bool
    blocking_dimensions: list[str]
    dimension_scores: dict[str, Optional[DimensionScore]]  # None = unscorable (Req 17.2)
    recommended_platform: PlatformRecommendation
    migration_pathway: str
    estimated_effort: str
    confidence: str
    confidence_rationale: str
    remediation_actions: list[RemediationAction]
    migration_wave: int

    def to_dict(self) -> dict:
        return {
            "server_id": self.server_id,
            "server_name": self.server_name,
            "os_summary": self.os_summary,
            "composite_score": self.composite_score,
            "classification": self.classification,
            "gate_triggered": self.gate_triggered,
            "blocking_dimensions": list(self.blocking_dimensions),
            "dimension_scores": {
                name: (score.to_dict() if score is not None else None)
                for name, score in self.dimension_scores.items()
            },
            "recommended_platform": self.recommended_platform.to_dict(),
            "migration_pathway": self.migration_pathway,
            "estimated_effort": self.estimated_effort,
            "confidence": self.confidence,
            "confidence_rationale": self.confidence_rationale,
            "remediation_actions": [a.to_dict() for a in self.remediation_actions],
            "migration_wave": self.migration_wave,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "PerServerAssessment":
        return cls(
            server_id=data["server_id"],
            server_name=data["server_name"],
            os_summary=data["os_summary"],
            composite_score=data["composite_score"],
            classification=data["classification"],
            gate_triggered=data["gate_triggered"],
            blocking_dimensions=list(data["blocking_dimensions"]),
            dimension_scores={
                name: (DimensionScore.from_dict(score) if score is not None else None)
                for name, score in data["dimension_scores"].items()
            },
            recommended_platform=PlatformRecommendation.from_dict(
                data["recommended_platform"]
            ),
            migration_pathway=data["migration_pathway"],
            estimated_effort=data["estimated_effort"],
            confidence=data["confidence"],
            confidence_rationale=data["confidence_rationale"],
            remediation_actions=[
                RemediationAction.from_dict(a) for a in data["remediation_actions"]
            ],
            migration_wave=data["migration_wave"],
        )


@dataclass
class FleetSummary:
    """The aggregated fleet-level report (Requirement 15)."""

    assessment_date: str
    total_servers_assessed: int
    classification_summary: dict[str, int]  # GREEN/YELLOW/RED counts
    migration_waves: dict[str, dict]
    platform_distribution: dict[str, int]
    top_blocking_dimensions: list[dict]
    unassessable_servers: list[str]  # Req 17.4
    servers: list[PerServerAssessment]

    def to_dict(self) -> dict:
        return {
            "assessment_date": self.assessment_date,
            "total_servers_assessed": self.total_servers_assessed,
            "classification_summary": dict(self.classification_summary),
            "migration_waves": {
                name: dict(wave) for name, wave in self.migration_waves.items()
            },
            "platform_distribution": dict(self.platform_distribution),
            "top_blocking_dimensions": [dict(d) for d in self.top_blocking_dimensions],
            "unassessable_servers": list(self.unassessable_servers),
            "servers": [s.to_dict() for s in self.servers],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "FleetSummary":
        return cls(
            assessment_date=data["assessment_date"],
            total_servers_assessed=data["total_servers_assessed"],
            classification_summary=dict(data["classification_summary"]),
            migration_waves={
                name: dict(wave) for name, wave in data["migration_waves"].items()
            },
            platform_distribution=dict(data["platform_distribution"]),
            top_blocking_dimensions=[dict(d) for d in data["top_blocking_dimensions"]],
            unassessable_servers=list(data["unassessable_servers"]),
            servers=[
                PerServerAssessment.from_dict(s) for s in data["servers"]
            ],
        )
