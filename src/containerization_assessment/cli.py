"""Standalone CLI for the containerization assessment core.

Runs the full assessment pipeline against a discovery ZIP archive and prints
the resulting fleet summary as JSON::

    python -m containerization_assessment.cli <discovery.zip>

This module is the proof that the pure-Python core runs with **zero AWS
dependencies** (Requirement 18.4): it imports only the standard library
(``argparse``, ``json``, ``sys``, ``pathlib``) plus the in-package core. It MUST
NOT import ``agent_builder_sdk``, ``boto3``, or ``strands``.

Exit codes:
    0  success — fleet summary JSON written to stdout (or ``--output`` file).
    2  whole-archive failure (invalid ZIP, no recognized sources) or a missing
       input path.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import AssessmentService
from .ingestion import IngestionError

__all__ = ["main"]


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser for the CLI."""

    parser = argparse.ArgumentParser(
        prog="python -m containerization_assessment.cli",
        description=(
            "Assess a discovery ZIP archive for containerization readiness and "
            "print the fleet summary as JSON."
        ),
    )
    parser.add_argument(
        "discovery_zip",
        metavar="DISCOVERY_ZIP",
        help="Path to the discovery ZIP archive to assess.",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="PATH",
        help="Write the fleet summary JSON to this file instead of stdout.",
    )
    parser.add_argument(
        "--indent",
        type=int,
        default=2,
        help="Indentation level for the JSON output (default: 2).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argument list (excluding the program name). Defaults to
            ``sys.argv[1:]`` when ``None``.

    Returns:
        Process exit code: ``0`` on success, ``2`` on a whole-archive failure
        or a missing input path.
    """

    parser = _build_parser()
    args = parser.parse_args(argv)

    zip_path = Path(args.discovery_zip)

    try:
        summary = AssessmentService().assess(zip_path)
    except FileNotFoundError:
        print(f"Error: discovery ZIP not found: {zip_path}", file=sys.stderr)
        return 2
    except IngestionError as exc:
        print(f"Error: could not assess discovery archive: {exc}", file=sys.stderr)
        return 2

    output = json.dumps(summary.to_dict(), indent=args.indent)

    if args.output:
        Path(args.output).write_text(output, encoding="utf-8")
    else:
        print(output)

    return 0


if __name__ == "__main__":
    sys.exit(main())
