"""Assessment subagent tool: ``assess_discovery_zip``.

This module is part of the AWS Transform **wrapper** layer (``src/subagent``).
Unlike the pure core (``containerization_assessment``, which is standard-library
only per Requirement 18.4), the wrapper is allowed to depend on the agent SDK
and on ``boto3`` for S3 access. The packaging boundary is one-directional: the
wrapper imports the core, the core never imports the wrapper.

The single responsibility of this tool is to act as a thin, deterministic
adapter for Requirement 18:

    discovery ZIP reference -> resolve to bytes -> AssessmentService().assess
        -> serialize FleetSummary.to_dict() to JSON

ALL scoring/classification/recommendation logic lives in the core
``AssessmentService``; this tool delegates to it and re-implements none of it.

Determinism (current design decision)
    The agent is intentionally deterministic for now: no LLM is invoked here.
    The module is kept modular so future LLM pre/post-processing can be layered
    on later without touching the core (see the marked hook points below).

Tool registration
    The tool is decorated with Strands' ``@tool`` so it can be registered as a
    ``custom_tools`` entry on the ``AsyncBaseSubagent`` in the subagent entry
    point (Task 17.2). Per the toolkit's ``subagent-patterns.md``, custom tools
    are defined as ``@tool``-decorated functions. A ``DecoratedFunctionTool``
    remains directly callable, so unit tests can invoke it as a plain function.
    If Strands is unavailable at import time (e.g. the core-only environment),
    the decorator degrades to an identity decorator so the module still imports
    and the function stays callable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Union

# The core is imported at module scope: the wrapper depends on the core by
# design. Scoring is delegated entirely to AssessmentService (no re-implementation).
from containerization_assessment import AssessmentService
from containerization_assessment.ingestion import IngestionError

# Strands' @tool decorator is the SDK-confirmed way to define a subagent custom
# tool (subagent-patterns.md, Step 3). Import it defensively so this module is
# still usable/importable without the agent SDK installed (e.g. core-only CI).
try:  # pragma: no cover - exercised indirectly via import
    from strands import tool as _tool
except Exception:  # pragma: no cover - SDK not installed

    def _tool(func):
        """Identity fallback when Strands is unavailable."""

        return func


__all__ = ["assess_discovery_zip"]

# A discovery ZIP reference may be an s3:// URI, a local filesystem path, or
# raw ZIP bytes already in hand.
ZipReference = Union[str, bytes, bytearray]


def _describe_reference(reference: object) -> str:
    """Return a short, log-safe description of the input for error payloads."""

    if isinstance(reference, (bytes, bytearray)):
        return f"<{len(reference)} raw bytes>"
    return str(reference)


def _error(reference: object, message: str) -> str:
    """Build the structured error payload (Req 18.3) as a JSON string.

    The payload identifies both the offending input and the problem so the
    caller can report exactly which reference was missing or unreadable.
    """

    return json.dumps(
        {
            "status": "error",
            "error": message,
            "input": _describe_reference(reference),
        }
    )


def _resolve_s3(uri: str) -> bytes:
    """Resolve an ``s3://bucket/key`` URI to ZIP bytes via boto3.

    boto3 is imported lazily so that importing this module never hard-fails in
    environments without boto3 (the dependency is only needed for S3 refs).

    Raises:
        FileNotFoundError: If the URI is malformed or the object cannot be
            retrieved (missing object, access denied, missing credentials).
            The caller converts this into the structured error contract.
    """

    # Lazy import: only S3 references need boto3.
    try:
        import boto3
        from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
    except ImportError as exc:  # boto3 not installed in this environment
        raise FileNotFoundError(f"boto3 is required to resolve S3 references: {exc}")

    without_scheme = uri[len("s3://") :]
    bucket, _, key = without_scheme.partition("/")
    if not bucket or not key:
        raise FileNotFoundError(
            f"malformed S3 URI (expected s3://bucket/key): {uri!r}"
        )

    try:
        client = boto3.client("s3")
        response = client.get_object(Bucket=bucket, Key=key)
        return response["Body"].read()
    except (ClientError, BotoCoreError, NoCredentialsError) as exc:
        # Object missing, access denied, no credentials, network error, etc.
        raise FileNotFoundError(f"could not retrieve S3 object {uri!r}: {exc}")


def _resolve_to_zip_bytes(reference: ZipReference) -> bytes:
    """Resolve a discovery ZIP reference to raw ZIP bytes.

    Resolution modes (S3 connector first, direct fallback):
        1. ``s3://bucket/key`` URI  -> fetched via boto3.
        2. local filesystem path    -> read from disk.
        3. raw ``bytes``/``bytearray`` -> used as-is.

    Raises:
        FileNotFoundError: If the reference cannot be resolved to readable bytes
            (no such S3 object, no such file, not a regular file, unreadable).
    """

    if isinstance(reference, (bytes, bytearray)):
        return bytes(reference)

    if isinstance(reference, str):
        # S3 connector path first (Req: S3 connector first, direct fallback).
        if reference.startswith("s3://"):
            return _resolve_s3(reference)

        # Direct local filesystem fallback.
        path = Path(reference)
        if not path.exists():
            raise FileNotFoundError(f"no such file: {reference!r}")
        if not path.is_file():
            raise FileNotFoundError(f"not a regular file: {reference!r}")
        try:
            return path.read_bytes()
        except OSError as exc:
            raise FileNotFoundError(f"could not read file {reference!r}: {exc}")

    raise FileNotFoundError(
        f"unsupported discovery ZIP reference type: {type(reference).__name__}"
    )


@_tool
def assess_discovery_zip(reference: str) -> str:
    """Assess a discovery ZIP archive and return the fleet summary as JSON.

    Resolves ``reference`` to ZIP bytes (S3 connector first, then a direct local
    path / raw bytes fallback), delegates the full assessment to the pure-core
    :class:`~containerization_assessment.AssessmentService`, and serializes the
    resulting fleet summary. This adapter performs no scoring itself.

    The public (LLM-facing) parameter is typed ``str`` because the Strands
    ``@tool`` schema is generated from this annotation, and the model always
    supplies a reference as text (an ``s3://`` URI or a path). Raw ``bytes`` are
    still accepted when the function is invoked directly in Python (e.g. unit
    tests), since direct calls bypass the schema-based input validation.

    Args:
        reference: A discovery ZIP reference — an ``s3://bucket/key`` URI, a
            local filesystem path to a ``.zip``, or raw ZIP bytes (direct calls).

    Returns:
        A JSON string. On success::

            {"status": "ok", "fleet_summary": { ...FleetSummary.to_dict()... }}

        On a missing/unreadable reference or an invalid/unrecognized archive
        (Req 18.3)::

            {"status": "error", "error": "<reason>", "input": "<reference>"}
    """

    # 1. Resolve the reference to ZIP bytes. A missing/unreadable reference
    #    becomes a structured error rather than an exception (Req 18.3).
    try:
        zip_bytes = _resolve_to_zip_bytes(reference)
    except FileNotFoundError as exc:
        return _error(reference, str(exc))

    # --- Future LLM hook point (pre-processing) ---------------------------
    # A later iteration could inspect/enrich the discovery payload here before
    # scoring. Intentionally a no-op today: the agent is deterministic.
    # ----------------------------------------------------------------------

    # 2. Delegate ALL scoring to the pure core. An invalid ZIP or an archive
    #    with none of the recognized sources raises IngestionError, which we
    #    also surface as the structured error contract (Req 18.3).
    try:
        summary = AssessmentService().assess(zip_bytes)
    except IngestionError as exc:
        return _error(reference, f"invalid or unrecognized discovery archive: {exc}")

    # --- Future LLM hook point (post-processing) --------------------------
    # A later iteration could summarize/annotate the fleet summary here.
    # Intentionally a no-op today.
    # ----------------------------------------------------------------------

    # 3. Serialize the fleet summary for the subagent result payload.
    return json.dumps({"status": "ok", "fleet_summary": summary.to_dict()})
