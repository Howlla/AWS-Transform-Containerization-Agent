"""Score the Network Dependencies dimension (Requirement 6).

This is a pure function over a :class:`~containerization_assessment.models.ServerRecord`.
It evaluates connectivity complexity that affects containerization: how many
unique ports the server exposes/consumes, how dense its connection topology is,
whether it exhibits problematic patterns (multicast/broadcast, hardcoded IPs,
raw sockets), whether it is multi-homed (more than two NICs), and whether its
connections are uniformly TCP.

The raw network-connection rows come from ``network_data_full.csv`` and retain
their *original-case* headers (research.md section 2.4):

    "Source Server ID", "Target Server ID", "Source Process Name",
    "Target Process Name", "Target Port", "State", "Count"

Because optional columns (a source port, a protocol, a target address) may or
may not be present in a given dataset, every field access here is defensive: it
matches header names case-insensitively and ignoring surrounding whitespace,
and tolerates missing columns.

This module uses ONLY the Python standard library (Requirement 18.4). It MUST
NOT import ``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

import re
from typing import Optional

from ..models import DimensionScore, ServerRecord

try:  # Prefer the shared clamp helper (a parallel task may own _util.py).
    from ._util import clamp
except Exception:  # pragma: no cover - defensive fallback, keeps scorer pure

    def clamp(value: float, low: int = 0, high: int = 100) -> int:
        if value < low:
            return int(low)
        if value > high:
            return int(high)
        return int(value)


__all__ = ["score_network_dependencies"]


# Candidate header names (normalized to lower-case, stripped) for each logical
# field. The first present, non-empty match wins.
_TARGET_PORT_KEYS = ("target port", "target_port", "targetport", "dest port", "dport")
_SOURCE_PORT_KEYS = ("source port", "source_port", "sourceport", "src port", "sport")
_PROTOCOL_KEYS = ("protocol", "proto", "ip protocol", "transport", "transport_protocol")
_TARGET_ADDR_KEYS = (
    "target ip",
    "target_ip",
    "target address",
    "target_address",
    "destination ip",
    "destination_ip",
    "dest ip",
    "remote address",
    "target ip address",
)
_STATE_KEYS = ("state", "connection state", "status")

# Matches a dotted IPv4 literal anywhere in a string (each octet 0-255).
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4_RE = re.compile(r"\b" + _OCTET + r"(?:\." + _OCTET + r"){3}\b")


def _lookup(row: dict, keys: tuple[str, ...]) -> Optional[str]:
    """Return the first non-empty value for any of ``keys`` in ``row``.

    Header matching is case-insensitive and ignores surrounding whitespace.
    """

    if not isinstance(row, dict):
        return None
    normalized = {
        str(k).strip().lower(): v for k, v in row.items() if k is not None
    }
    for key in keys:
        if key in normalized:
            value = normalized[key]
            if value is not None and str(value).strip() != "":
                return str(value).strip()
    return None


def _is_multicast_or_broadcast_address(addr: str) -> bool:
    """True when ``addr`` is an IPv4 multicast (224.0.0.0/4) or broadcast addr."""

    match = _IPV4_RE.search(addr)
    if match is None:
        return False
    octets = match.group(0).split(".")
    try:
        first = int(octets[0])
    except ValueError:  # pragma: no cover - regex guarantees ints
        return False
    if 224 <= first <= 239:  # 224.0.0.0/4 multicast range
        return True
    if match.group(0) == "255.255.255.255":  # limited broadcast
        return True
    if octets[-1] == "255":  # common subnet-directed broadcast convention
        return True
    return False


def _has_multicast_or_broadcast(connections: list[dict]) -> bool:
    """Detect multicast/broadcast traffic from any available address column.

    Defensive: when no target-address column exists in the data, this returns
    ``False`` (the pattern is simply undetectable, not present).
    """

    for conn in connections:
        addr = _lookup(conn, _TARGET_ADDR_KEYS)
        if addr is not None and _is_multicast_or_broadcast_address(addr):
            return True
    return False


def _has_hardcoded_ips_in_processes(processes: list[dict]) -> bool:
    """Detect IPv4 literals embedded in any process command line."""

    for proc in processes:
        cmd = _lookup(proc, ("process_command_line", "command_line", "cmdline", "command"))
        if cmd is not None and _IPV4_RE.search(cmd) is not None:
            return True
    return False


def _uses_raw_sockets(connections: list[dict]) -> bool:
    """Detect raw-socket usage via a protocol or state column when present."""

    for conn in connections:
        proto = _lookup(conn, _PROTOCOL_KEYS)
        if proto is not None and "raw" in proto.lower():
            return True
        state = _lookup(conn, _STATE_KEYS)
        if state is not None and "raw" in state.lower():
            return True
    return False


def _all_tcp(connections: list[dict]) -> bool:
    """True when every connection's protocol is TCP.

    When a connection has no protocol column, it is treated as TCP by default
    (the dominant transport for the datasets in scope); the all-TCP verdict is
    therefore driven by whatever protocol data is actually present.
    """

    for conn in connections:
        proto = _lookup(conn, _PROTOCOL_KEYS)
        if proto is None:
            continue  # absent -> assume TCP
        if proto.strip().upper() != "TCP":
            return False
    return True


def score_network_dependencies(record: ServerRecord) -> Optional[DimensionScore]:
    """Score the Network Dependencies dimension for one server (Req 6).

    Returns ``None`` only when the server has neither network-connection data
    nor network-interface data (both network sources entirely absent). Otherwise
    it scores using whatever data is present and clamps the result to 0-100.
    """

    connections = record.network_connections or []
    interfaces = record.network_interfaces or []

    # Unscorable only when both network sources are entirely absent (Req 17.2).
    if not connections and not interfaces:
        return None

    evidence: list[str] = []

    # Step 1: count unique target + source ports (Reqs 6.1, 6.2).
    target_ports = set()
    source_ports = set()
    for conn in connections:
        tp = _lookup(conn, _TARGET_PORT_KEYS)
        if tp is not None:
            target_ports.add(tp)
        sp = _lookup(conn, _SOURCE_PORT_KEYS)
        if sp is not None:
            source_ports.add(sp)
    total_unique_ports = len(target_ports | source_ports)

    if total_unique_ports == 0:
        port_score = 95
    elif total_unique_ports <= 5:
        port_score = 85
    elif total_unique_ports <= 10:
        port_score = 65
    elif total_unique_ports <= 20:
        port_score = 45
    else:
        port_score = 20
    evidence.append(f"{total_unique_ports} unique port(s); base port score {port_score}")

    # Step 2: connection-density modifier (Req 6.3).
    connection_count = len(connections)
    if connection_count <= 3:
        conn_modifier = 5
    elif connection_count <= 10:
        conn_modifier = 0
    else:
        conn_modifier = -10
    evidence.append(
        f"{connection_count} connection(s); connection modifier {conn_modifier:+d}"
    )

    # Step 3: problematic-pattern modifiers (Reqs 6.4, 6.5, 6.6).
    problematic_modifier = 0
    if _has_multicast_or_broadcast(connections):
        problematic_modifier -= 30
        evidence.append("multicast/broadcast traffic detected (-30)")
    if _has_hardcoded_ips_in_processes(record.processes or []):
        problematic_modifier -= 15
        evidence.append("hardcoded IP address(es) in process command line (-15)")
    if _uses_raw_sockets(connections):
        problematic_modifier -= 25
        evidence.append("raw socket usage detected (-25)")

    # Step 4: multi-NIC modifier (Req 6.7).
    if len(interfaces) > 2:
        nic_modifier = -10
        evidence.append(f"{len(interfaces)} network interfaces (multi-NIC, -10)")
    else:
        nic_modifier = 0

    # Step 5: protocol modifier (Req 6.8). Skip entirely when zero connections.
    protocol_modifier = 0
    if connection_count >= 1:
        if _all_tcp(connections):
            protocol_modifier = 5
            evidence.append("all connections use TCP (+5)")
        else:
            protocol_modifier = -5
            evidence.append("not all connections use TCP (-5)")

    raw_score = (
        port_score
        + conn_modifier
        + problematic_modifier
        + nic_modifier
        + protocol_modifier
    )
    score = clamp(raw_score, 0, 100)  # Req 6.9

    if total_unique_ports == 0 and connection_count == 0:
        finding = "No network connections observed; isolated workload"
    elif total_unique_ports <= 5:
        finding = f"Simple network topology ({total_unique_ports} unique ports)"
    elif total_unique_ports <= 10:
        finding = f"Moderate network complexity ({total_unique_ports} unique ports)"
    elif total_unique_ports <= 20:
        finding = f"Complex network topology ({total_unique_ports} unique ports)"
    else:
        finding = f"Very complex network topology ({total_unique_ports} unique ports)"

    return DimensionScore(score=score, finding=finding, evidence=evidence)
