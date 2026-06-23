"""Shared helpers for the dimension scorers.

Standard-library only (Requirement 18.4). MUST NOT import
``agent_builder_sdk``, ``boto3``, or ``strands``.
"""

from __future__ import annotations

from typing import Optional

__all__ = ["clamp", "parse_float", "parse_int"]


def clamp(value: float, lo: int, hi: int) -> int:
    """Constrain ``value`` to the inclusive integer range ``[lo, hi]``.

    The result is returned as an ``int`` so dimension scores satisfy the
    0-100 integer contract (Reqs 3.9, 4.7, 5.7, 6.9, 7.8).
    """
    if value < lo:
        return int(lo)
    if value > hi:
        return int(hi)
    return int(value)


def parse_float(value: object) -> Optional[float]:
    """Best-effort parse of a CSV cell into a float; ``None`` on failure."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_int(value: object) -> Optional[int]:
    """Best-effort parse of a CSV cell into an int; ``None`` on failure."""
    parsed = parse_float(value)
    if parsed is None:
        return None
    return int(parsed)
