"""Tests for AssessmentService.assess orchestration (Reqs 18.1, 18.2, 17.3, 17.4)."""

from __future__ import annotations

import csv
import io
import zipfile

import pytest

from containerization_assessment import AssessmentService
from containerization_assessment.ingestion import IngestionError
from containerization_assessment.models import FleetSummary, ServerRecord
from containerization_assessment import service as service_module


def _csv_bytes(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _build_zip(sources: dict[str, list[dict]]) -> bytes:
    """Build an in-memory discovery ZIP from {source_name: [row dicts]}."""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, rows in sources.items():
            zf.writestr(f"{name}.csv", _csv_bytes(rows))
    return buf.getvalue()


def _two_server_zip() -> bytes:
    return _build_zip(
        {
            "server_inventory": [
                {
                    "server_id": "s1",
                    "server_name": "web-01",
                    "os_type": "Linux",
                    "os_name": "Ubuntu",
                    "os_version": "22.04",
                    "total_memory_gb": "8",
                    "cpu_count": "2",
                },
                {
                    "server_id": "s2",
                    "server_name": "db-01",
                    "os_type": "Linux",
                    "os_name": "CentOS Linux",
                    "os_version": "7",
                    "total_memory_gb": "64",
                    "cpu_count": "8",
                },
            ],
            "process_metrics": [
                {"server_id": "s1", "process_name": "nginx", "process_id": "1200", "process_user": "www"},
                {"server_id": "s2", "process_name": "mysqld", "process_id": "900", "process_user": "mysql"},
            ],
            "server_performance_metrics": [
                {"server_id": "s1", "cpu_utilization_avg_pct": "20", "cpu_utilization_peak_pct": "40", "memory_utilization_avg_pct": "45"},
                {"server_id": "s2", "cpu_utilization_avg_pct": "60", "cpu_utilization_peak_pct": "95", "memory_utilization_avg_pct": "70"},
            ],
        }
    )


def _empty_record(server_id: str = "ghost") -> ServerRecord:
    """A server with no usable data for any of the five dimensions."""

    return ServerRecord(
        server_id=server_id,
        server_name=None,
        inventory=None,
        performance=None,
        processes=[],
        network_connections=[],
        network_interfaces=[],
        storage_performance=None,
        storage_config=None,
        present_sources=set(),
    )


def test_assess_returns_fleet_summary_with_sensible_counts():
    summary = AssessmentService().assess(_two_server_zip())

    assert isinstance(summary, FleetSummary)
    assert summary.total_servers_assessed == 2
    assert len(summary.servers) == 2
    assert summary.unassessable_servers == []

    # Classification summary partitions the assessed servers.
    assert sum(summary.classification_summary.values()) == 2

    # Wave counts also partition the assessed servers.
    wave_total = sum(w["count"] for w in summary.migration_waves.values())
    assert wave_total == 2

    # Platform distribution sums to the assessed total.
    assert sum(summary.platform_distribution.values()) == 2

    assert {s.server_id for s in summary.servers} == {"s1", "s2"}


def test_fully_unassessable_server_returns_none_from_assess_server():
    # A server with no usable data for any dimension is "fully unassessable":
    # _assess_server returns None so the caller routes it to unassessable.
    assert AssessmentService()._assess_server(_empty_record()) is None


def test_fully_unassessable_server_lands_in_unassessable_list(monkeypatch):
    # Make ingestion yield one normal server (s1) and one all-empty server so
    # the orchestration loop routes the empty one to unassessable_servers.
    class _FakeIngestion:
        def __init__(self, servers):
            self.servers = servers
            self.parse_errors = []
            self.present_sources = set()

    real = service_module.ingest

    def fake_ingest(_zip_source):
        result = real(_two_server_zip())
        result.servers["ghost"] = _empty_record("ghost")
        return result

    monkeypatch.setattr(service_module, "ingest", fake_ingest)

    summary = AssessmentService().assess(b"ignored")

    assert "ghost" in summary.unassessable_servers
    assert "ghost" not in {s.server_id for s in summary.servers}
    # Assessed total counts only successfully assessed servers.
    assert summary.total_servers_assessed == len(summary.servers) == 2


def test_single_failing_server_does_not_abort_run(monkeypatch):
    # Req 17.3: a single server raising during scoring must not abort the run.
    original = service_module.score_process_model

    def exploding_score(record):
        if record.server_id == "s2":
            raise RuntimeError("boom")
        return original(record)

    monkeypatch.setattr(service_module, "score_process_model", exploding_score)

    summary = AssessmentService().assess(_two_server_zip())

    assert "s2" in summary.unassessable_servers
    assert {s.server_id for s in summary.servers} == {"s1"}
    assert summary.total_servers_assessed == 1


def test_invalid_zip_raises_ingestion_error():
    with pytest.raises(IngestionError):
        AssessmentService().assess(b"this is not a zip archive")
