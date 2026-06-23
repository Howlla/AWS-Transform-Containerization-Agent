"""Unit tests for score_network_dependencies (Requirement 6)."""

from __future__ import annotations

from containerization_assessment.models import DimensionScore, ServerRecord
from containerization_assessment.scoring.network_dependencies import (
    score_network_dependencies,
)


def _record(
    *,
    network_connections=None,
    network_interfaces=None,
    processes=None,
    present_sources=None,
) -> ServerRecord:
    return ServerRecord(
        server_id="srv-1",
        server_name="srv-1",
        inventory=None,
        performance=None,
        processes=processes or [],
        network_connections=network_connections or [],
        network_interfaces=network_interfaces or [],
        storage_performance=None,
        storage_config=None,
        present_sources=present_sources or set(),
    )


def _conn(target_port=None, source_port=None, protocol=None, target_ip=None, state=None):
    row: dict = {}
    if target_port is not None:
        row["Target Port"] = target_port
    if source_port is not None:
        row["Source Port"] = source_port
    if protocol is not None:
        row["Protocol"] = protocol
    if target_ip is not None:
        row["Target IP"] = target_ip
    if state is not None:
        row["State"] = state
    return row


def test_returns_none_when_both_network_sources_absent():
    assert score_network_dependencies(_record()) is None


def test_interfaces_only_still_scores():
    rec = _record(network_interfaces=[{"server_id": "srv-1"}])
    result = score_network_dependencies(rec)
    assert isinstance(result, DimensionScore)
    # Zero connections -> port score 95, no conn modifier (count==0 -> +5),
    # protocol skipped. 95 + 5 = 100 (clamped).
    assert result.score == 100


def test_zero_connections_skips_protocol_modifier():
    # Only interfaces present, no connections: protocol evaluation skipped (6.8).
    rec = _record(network_interfaces=[{"server_id": "srv-1"}])
    result = score_network_dependencies(rec)
    assert all("TCP" not in e for e in result.evidence)


def test_simple_all_tcp():
    conns = [_conn(target_port="443", protocol="TCP")]
    result = score_network_dependencies(_record(network_connections=conns))
    # 1 unique port -> 85; 1 conn -> +5; all TCP -> +5 => 95.
    assert result.score == 95


def test_not_all_tcp_subtracts_5():
    conns = [
        _conn(target_port="443", protocol="TCP"),
        _conn(target_port="53", protocol="UDP"),
    ]
    result = score_network_dependencies(_record(network_connections=conns))
    # 2 ports -> 85; 2 conns -> +5; not all TCP -> -5 => 85.
    assert result.score == 85


def test_more_than_20_ports():
    conns = [_conn(target_port=str(p)) for p in range(1000, 1030)]  # 30 unique
    result = score_network_dependencies(_record(network_connections=conns))
    # 30 ports -> 20; 30 conns -> -10; protocol absent => all TCP -> +5 => 15.
    assert result.score == 15


def test_unique_port_counting_dedupes():
    conns = [_conn(target_port="443") for _ in range(5)]
    result = score_network_dependencies(_record(network_connections=conns))
    assert "1 unique port(s)" in result.evidence[0]


def test_source_and_target_ports_combined():
    conns = [_conn(target_port="443", source_port="55000")]
    result = score_network_dependencies(_record(network_connections=conns))
    assert "2 unique port(s)" in result.evidence[0]


def test_multicast_detected_subtracts_30():
    conns = [_conn(target_port="5353", target_ip="224.0.0.251", protocol="TCP")]
    result = score_network_dependencies(_record(network_connections=conns))
    # 1 port -> 85; 1 conn -> +5; multicast -> -30; all TCP -> +5 => 65.
    assert result.score == 65
    assert any("multicast" in e for e in result.evidence)


def test_broadcast_detected():
    conns = [_conn(target_port="137", target_ip="255.255.255.255")]
    result = score_network_dependencies(_record(network_connections=conns))
    assert any("multicast/broadcast" in e for e in result.evidence)


def test_hardcoded_ip_in_process_subtracts_15():
    conns = [_conn(target_port="443", protocol="TCP")]
    procs = [{"process_command_line": "/usr/bin/app --peer 10.0.0.5:9000"}]
    result = score_network_dependencies(
        _record(network_connections=conns, processes=procs)
    )
    # 85 + 5 (conn) - 15 (hardcoded) + 5 (tcp) = 80.
    assert result.score == 80
    assert any("hardcoded" in e for e in result.evidence)


def test_raw_sockets_subtracts_25():
    conns = [_conn(target_port="0", protocol="RAW")]
    result = score_network_dependencies(_record(network_connections=conns))
    # 85 + 5 - 25 (raw) - 5 (not all TCP, RAW != TCP) = 60.
    assert result.score == 60
    assert any("raw socket" in e for e in result.evidence)


def test_multi_nic_subtracts_10():
    conns = [_conn(target_port="443", protocol="TCP")]
    ifaces = [{"server_id": "srv-1"} for _ in range(3)]
    result = score_network_dependencies(
        _record(network_connections=conns, network_interfaces=ifaces)
    )
    # 85 + 5 (conn) - 10 (multi-nic) + 5 (tcp) = 85.
    assert result.score == 85
    assert any("multi-NIC" in e for e in result.evidence)


def test_two_nics_no_penalty():
    conns = [_conn(target_port="443", protocol="TCP")]
    ifaces = [{"server_id": "srv-1"} for _ in range(2)]
    result = score_network_dependencies(
        _record(network_connections=conns, network_interfaces=ifaces)
    )
    assert not any("multi-NIC" in e for e in result.evidence)


def test_score_clamped_to_zero():
    # Stack many penalties to push below zero before clamping.
    conns = [
        _conn(target_port=str(p), target_ip="224.0.0.1", protocol="UDP")
        for p in range(1000, 1030)
    ]
    procs = [{"process_command_line": "x 10.0.0.1"}]
    ifaces = [{"server_id": "srv-1"} for _ in range(3)]
    result = score_network_dependencies(
        _record(
            network_connections=conns,
            network_interfaces=ifaces,
            processes=procs,
        )
    )
    # 20 -10 -30 -15 -25 -10 -5 = clamp to 0.
    assert result.score == 0


def test_score_always_in_range():
    conns = [_conn(target_port="443", protocol="TCP")]
    result = score_network_dependencies(_record(network_connections=conns))
    assert 0 <= result.score <= 100
