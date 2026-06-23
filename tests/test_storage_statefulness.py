"""Unit and property tests for the storage statefulness scorer (Req 4)."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from containerization_assessment.models import DimensionScore, ServerRecord
from containerization_assessment.scoring.storage_statefulness import (
    score_storage_statefulness,
)


def _record(storage_performance=None, storage_config=None) -> ServerRecord:
    return ServerRecord(
        server_id="s1",
        server_name="srv-1",
        inventory=None,
        performance=None,
        processes=[],
        network_connections=[],
        network_interfaces=[],
        storage_performance=storage_performance,
        storage_config=storage_config,
        present_sources=set(),
    )


# --- Req 17.2: unscorable only when both sources absent -------------------

def test_returns_none_when_both_storage_sources_absent():
    assert score_storage_statefulness(_record()) is None


def test_scores_when_only_performance_present():
    score = score_storage_statefulness(
        _record(storage_performance={"disk_total_iops_avg": "0"})
    )
    assert isinstance(score, DimensionScore)
    assert score.score == 100


def test_scores_when_only_config_present():
    score = score_storage_statefulness(
        _record(storage_config={"disk_device_type": "SSD"})
    )
    assert isinstance(score, DimensionScore)
    # neutral base 50 + SSD +5
    assert score.score == 55


# --- Req 4.1: IOPS base thresholds ----------------------------------------

def test_iops_base_thresholds():
    cases = {"0": 100, "5": 85, "25": 65, "100": 40, "200": 15, "500": 15}
    for iops, expected in cases.items():
        score = score_storage_statefulness(
            _record(storage_performance={"disk_total_iops_avg": iops})
        )
        assert score.score == expected, f"iops={iops}"


# --- Reqs 4.2/4.3: filesystem modifiers -----------------------------------

def test_ext4_and_xfs_add_five():
    for fs in ("ext4", "xfs"):
        score = score_storage_statefulness(
            _record(
                storage_performance={"disk_total_iops_avg": "5", "file_system": fs}
            )
        )
        assert score.score == 90  # 85 + 5


def test_ntfs_subtracts_fifteen():
    score = score_storage_statefulness(
        _record(
            storage_performance={"disk_total_iops_avg": "5", "file_system": "NTFS"}
        )
    )
    assert score.score == 70  # 85 - 15


# --- Req 4.4: capacity modifiers ------------------------------------------

def test_capacity_modifiers():
    cases = {"5": 90, "30": 85, "75": 75, "150": 60}  # base 85 +/- modifier
    for used, expected in cases.items():
        score = score_storage_statefulness(
            _record(
                storage_performance={
                    "disk_total_iops_avg": "5",
                    "disk_used_gb": used,
                }
            )
        )
        assert score.score == expected, f"used={used}"


# --- Reqs 4.5/4.6: disk-type modifiers ------------------------------------

def test_disk_type_modifiers():
    for dt, delta in (("NVMe SSD", 5), ("SSD", 5), ("HDD", -5)):
        score = score_storage_statefulness(
            _record(
                storage_performance={"disk_total_iops_avg": "5"},
                storage_config={"disk_device_type": dt},
            )
        )
        assert score.score == 85 + delta, dt


# --- Req 4.7: clamping -----------------------------------------------------

def test_clamps_low():
    # heavy IOPS base 15, NTFS -15, >=100GB -25, HDD -5 => -30 -> clamp 0
    score = score_storage_statefulness(
        _record(
            storage_performance={
                "disk_total_iops_avg": "300",
                "file_system": "NTFS",
                "disk_used_gb": "500",
            },
            storage_config={"disk_device_type": "HDD"},
        )
    )
    assert score.score == 0


def test_clamps_high():
    # stateless base 100, ext4 +5, <10GB +5, SSD +5 => 115 -> clamp 100
    score = score_storage_statefulness(
        _record(
            storage_performance={
                "disk_total_iops_avg": "0",
                "file_system": "ext4",
                "disk_used_gb": "1",
            },
            storage_config={"disk_device_type": "NVMe SSD"},
        )
    )
    assert score.score == 100


def test_defensive_parsing_of_garbage_values():
    score = score_storage_statefulness(
        _record(
            storage_performance={
                "disk_total_iops_avg": "not-a-number",
                "disk_used_gb": "",
            }
        )
    )
    # avg IOPS unparseable -> neutral base 50, no capacity modifier
    assert score.score == 50


# --- Property 1 (subset): scorable results are clamped ints 0-100 ---------

@given(
    avg_iops=st.one_of(st.none(), st.floats(min_value=0, max_value=100000)),
    used_gb=st.one_of(st.none(), st.floats(min_value=0, max_value=100000)),
    fs=st.sampled_from([None, "ext4", "xfs", "NTFS", "zfs"]),
    disk_type=st.sampled_from([None, "NVMe SSD", "SSD", "HDD", "Unknown"]),
)
def test_property_score_is_clamped_int(avg_iops, used_gb, fs, disk_type):
    """**Validates: Requirements 4.7**"""
    perf = {}
    if avg_iops is not None:
        perf["disk_total_iops_avg"] = str(avg_iops)
    if used_gb is not None:
        perf["disk_used_gb"] = str(used_gb)
    if fs is not None:
        perf["file_system"] = fs
    config = {} if disk_type is None else {"disk_device_type": disk_type}

    score = score_storage_statefulness(
        _record(storage_performance=perf or None, storage_config=config or None)
    )
    if score is not None:
        assert isinstance(score.score, int)
        assert 0 <= score.score <= 100
