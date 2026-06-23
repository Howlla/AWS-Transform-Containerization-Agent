"""Tests for the OS Compatibility dimension scorer (Requirement 7)."""

from __future__ import annotations

from containerization_assessment.models import ServerRecord
from containerization_assessment.scoring.os_compatibility import (
    score_os_compatibility,
)


def _record(inventory, processes=None) -> ServerRecord:
    return ServerRecord(
        server_id="s1",
        server_name="srv",
        inventory=inventory,
        performance=None,
        processes=processes or [],
        network_connections=[],
        network_interfaces=[],
        storage_performance=None,
        storage_config=None,
        present_sources=set(),
    )


def _proc(name, cmd=""):
    return {"process_name": name, "process_command_line": cmd}


# --- Base scores (Reqs 7.1-7.3) ----------------------------------------------


def test_alpine_linux_base_98():
    score = score_os_compatibility(
        _record({"os_type": "Linux", "os_name": "Alpine Linux", "os_version": "3.20.3"})
    )
    assert score is not None
    assert score.score == 98


def test_ubuntu_amazon_debian_base_90():
    for name in ("Ubuntu", "Amazon Linux", "Debian GNU/Linux"):
        score = score_os_compatibility(_record({"os_type": "Linux", "os_name": name}))
        assert score.score == 90, name


def test_rhel_family_base_85():
    for name in (
        "CentOS Stream",
        "Rocky Linux",
        "AlmaLinux",
        "Red Hat Enterprise Linux Server",
    ):
        score = score_os_compatibility(_record({"os_type": "Linux", "os_name": name}))
        assert score.score == 85, name


def test_centos_sles_base_75():
    for name in ("CentOS Linux", "SLES"):
        score = score_os_compatibility(_record({"os_type": "Linux", "os_name": name}))
        assert score.score == 75, name


def test_other_linux_base_70():
    score = score_os_compatibility(
        _record({"os_type": "Linux", "os_name": "Gentoo"})
    )
    assert score.score == 70


def test_windows_versions():
    cases = {
        "Windows Server 2022": 45,
        "Windows Server 2019": 40,
        "Windows Server 2016": 30,
        "Windows Server 2008": 20,
    }
    for name, expected in cases.items():
        score = score_os_compatibility(_record({"os_type": "Windows", "os_name": name}))
        assert score.score == expected, name


def test_other_os_base_10():
    score = score_os_compatibility(
        _record({"os_type": "AIX", "os_name": "AIX 7.2"})
    )
    assert score.score == 10


# --- Modifiers (Reqs 7.4-7.7) ------------------------------------------------


def test_kernel_dependency_modifiers():
    inv = {"os_type": "Linux", "os_name": "Ubuntu"}  # base 90
    # one-two deps -> -15
    one = score_os_compatibility(_record(inv, [_proc("modprobe", "modprobe nvidia")]))
    assert one.score == 75
    # three+ deps -> -30
    three = score_os_compatibility(
        _record(inv, [_proc("modprobe"), _proc("insmod"), _proc("dkms")])
    )
    assert three.score == 60


def test_windows_mssql_and_iis_penalties():
    # Server 2019 base 40, MSSQL -10, IIS -5 => 25
    score = score_os_compatibility(
        _record(
            {"os_type": "Windows", "os_name": "Windows Server 2019"},
            [_proc("sqlservr.exe"), _proc("w3wp.exe")],
        )
    )
    assert score.score == 25
    assert any("SQL" in e for e in score.evidence)
    assert any("IIS" in e for e in score.evidence)


def test_mssql_iis_not_penalized_on_linux():
    # Linux base 90, MSSQL/IIS markers must not subtract (Windows-only)
    score = score_os_compatibility(
        _record(
            {"os_type": "Linux", "os_name": "Ubuntu"},
            [_proc("sqlservr"), _proc("w3wp")],
        )
    )
    assert score.score == 90


def test_hypervisor_tools_modifier():
    score = score_os_compatibility(
        _record(
            {"os_type": "Linux", "os_name": "Ubuntu"},
            [_proc("vmtoolsd")],
        )
    )
    assert score.score == 85  # 90 - 5


def test_clamp_lower_bound():
    # Windows Server 2016 base 30 - 30 kernel - 10 mssql - 5 iis - 5 hyp = -20 -> 0
    score = score_os_compatibility(
        _record(
            {"os_type": "Windows", "os_name": "Windows Server 2016"},
            [
                _proc("modprobe"),
                _proc("insmod"),
                _proc("dkms"),
                _proc("sqlservr"),
                _proc("w3wp"),
                _proc("vmtoolsd"),
            ],
        )
    )
    assert score.score == 0


def test_unscorable_when_no_inventory():
    assert score_os_compatibility(_record(None)) is None


def test_score_in_range_and_evidence_present():
    score = score_os_compatibility(
        _record({"os_type": "Linux", "os_name": "Alpine Linux"})
    )
    assert 0 <= score.score <= 100
    assert isinstance(score.evidence, list) and score.evidence
    assert score.finding
