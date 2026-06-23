"""AssessmentService: orchestrate the end-to-end containerization assessment.

This module wires the pure-core pipeline into a single entry point
(Requirements 18.1, 18.2):

    ingestion -> per-server dimension scoring -> composite / gate /
    classification -> platform recommendation -> per-server report ->
    fleet summary

:class:`AssessmentService` exposes :meth:`assess`, which accepts a discovery
ZIP archive (raw bytes or a path) and returns a
:class:`~containerization_assessment.models.FleetSummary`.

Resilience (Requirements 17.3, 17.4)
    Each server's assessment runs inside a ``try``/``except`` so a single
    failing server can never abort the whole run. A server is added to the
    ``unassessable`` list when either:

    * its assessment raises an exception, OR
    * it is *fully unassessable* — every one of the five dimension scores is
      ``None`` (no usable data for any dimension), per the documented design
      decision below.

    A server with at least one scorable dimension is assessed normally. The
    fleet summary is then built from the successful assessments plus the
    collected unassessable server ids.

Whole-archive failures (Requirement 18 error conditions)
    An invalid ZIP or an archive containing none of the seven recognized
    sources raises :class:`~containerization_assessment.ingestion.IngestionError`
    from :func:`~containerization_assessment.ingestion.ingest`. These are NOT
    per-server failures, so :meth:`assess` deliberately lets them propagate to
    the caller / invocation wrapper. Req 17.3 isolates per-server failures, not
    whole-archive failures.

Design decision — "fully unassessable" server
    A server whose every dimension is ``None`` has no usable discovery data to
    score against. Producing a composite over zero scorable dimensions would
    yield a misleading ``0.0`` composite (and a RED classification) that is
    indistinguishable from a genuinely poor-but-measured workload. Instead such
    a server is reported in ``unassessable_servers`` (Req 17.4) and no
    per-server assessment is produced for it. A server with even one scorable
    dimension is assessed normally — the composite excludes the ``None``
    dimensions and the confidence signal reflects the gaps (Reqs 17.1, 17.2).

Standard library only (Requirement 18.4): this module MUST NOT import
``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .ingestion import ingest
from .models import DimensionScore, FleetSummary, PerServerAssessment, ServerRecord
from .platform import recommend_platform
from .report import build_fleet_summary, build_per_server_assessment
from .scoring.composite import compute_composite
from .scoring.network_dependencies import score_network_dependencies
from .scoring.os_compatibility import score_os_compatibility
from .scoring.process_model import score_process_model
from .scoring.resource_utilization import score_resource_utilization
from .scoring.storage_statefulness import score_storage_statefulness

__all__ = ["AssessmentService"]


class AssessmentService:
    """Orchestrates the full containerization assessment pipeline.

    The service holds no mutable state, so a single instance can assess many
    archives. The entry point is :meth:`assess`.
    """

    def assess(self, zip_source: bytes | str | Path) -> FleetSummary:
        """Assess every server in a discovery ZIP and return a fleet summary.

        Args:
            zip_source: A discovery ZIP archive, as raw bytes or a path to a
                ZIP file on disk.

        Returns:
            A :class:`~containerization_assessment.models.FleetSummary`
            aggregating the per-server assessments and listing any servers that
            could not be assessed (Req 17.4).

        Raises:
            IngestionError: For whole-archive failures only — an invalid ZIP
                (Req 1.3) or an archive containing none of the seven recognized
                sources (Req 1.4). Per-server failures never raise (Req 17.3).
        """

        # Whole-archive failures propagate (IngestionError) — not isolated here.
        ingestion = ingest(zip_source)

        assessments: list[PerServerAssessment] = []
        unassessable: list[str] = []

        for server_id, record in ingestion.servers.items():
            try:
                assessment = self._assess_server(record)
            except Exception:
                # Req 17.3: a single failing server cannot abort the run.
                unassessable.append(server_id)
                continue

            if assessment is None:
                # Fully unassessable: no dimension could be scored (Req 17.4).
                unassessable.append(server_id)
                continue

            assessments.append(assessment)

        return build_fleet_summary(assessments, unassessable)

    def _assess_server(self, record: ServerRecord) -> Optional[PerServerAssessment]:
        """Assess a single server, or return ``None`` if fully unassessable.

        Runs the per-server pipeline: five dimension scorers -> composite /
        gate / classification -> platform recommendation -> report building.

        Returns ``None`` when every dimension score is ``None`` (no usable data
        for any dimension), so the caller can route the server to the
        unassessable list (Req 17.4). Otherwise returns the populated
        :class:`PerServerAssessment`.
        """

        scores: dict[str, Optional[DimensionScore]] = {
            "process_model": score_process_model(record),
            "storage_statefulness": score_storage_statefulness(record),
            "resource_utilization": score_resource_utilization(record),
            "network_dependencies": score_network_dependencies(record),
            "os_compatibility": score_os_compatibility(record),
        }

        # Fully unassessable: nothing scorable at all (Req 17.4 / design note).
        if all(score is None for score in scores.values()):
            return None

        composite = compute_composite(scores)
        platform = recommend_platform(record, scores, composite)
        return build_per_server_assessment(record, scores, composite, platform)
