"""Containerization Assessment core library.

Pure-Python core for assessing server workloads for containerization
readiness. This package MUST NOT import any AWS Transform, Bedrock
AgentCore, or agent SDK dependencies (Requirement 18.4); it relies only
on the Python standard library at runtime.

The public API consists of the domain models (available now) and
``AssessmentService`` (the orchestration entry point, added in a later
task). ``AssessmentService`` is exposed lazily via :func:`__getattr__` so
importing this package does not fail before ``service.py`` exists.
"""

from typing import TYPE_CHECKING

from .models import (
    CompositeResult,
    DimensionScore,
    FleetSummary,
    PerServerAssessment,
    PlatformRecommendation,
    RemediationAction,
    ServerRecord,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .service import AssessmentService

__all__ = [
    "AssessmentService",
    "CompositeResult",
    "DimensionScore",
    "FleetSummary",
    "PerServerAssessment",
    "PlatformRecommendation",
    "RemediationAction",
    "ServerRecord",
]


def __getattr__(name: str):
    """Lazily expose ``AssessmentService`` once ``service.py`` is implemented.

    Using a module-level ``__getattr__`` (PEP 562) keeps ``AssessmentService``
    in the public API and ``__all__`` without creating a hard import that would
    break while ``service.py`` does not yet exist.
    """
    if name == "AssessmentService":
        from .service import AssessmentService

        return AssessmentService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
