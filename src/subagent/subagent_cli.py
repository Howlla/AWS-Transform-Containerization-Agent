"""AWS Transform subagent entry point for the Containerization Assessment Agent.

This module is the **deployment wrapper** (``src/subagent``). It is the single
place where the AWS Transform / Bedrock AgentCore SDK and the pure core
(``containerization_assessment``) meet. It is allowed to depend on the SDK; the
core never imports it (packaging boundary, Requirement 18.4).

Responsibilities
    * ``agent_factory(mcp_client, storage_dir=None)`` builds an
      ``AssessmentSubagent`` whose ``process_message_async`` extracts the
      discovery ZIP reference from the incoming A2A message, delegates the
      assessment to the deterministic ``assess_discovery_zip`` tool (which in
      turn calls the pure-core ``AssessmentService``), and reports the result
      back to the orchestrator as ``COMPLETED`` (with the serialized fleet
      summary) or ``FAILED`` (with a status reason) (Reqs 18.1, 18.2, 18.3).
    * ``main()`` starts an ``AgentRuntimeServer`` configured for fleet-sized
      runs.

Determinism (current design decision)
    The assessment path is intentionally deterministic: no LLM is invoked for
    scoring. ``process_message_async`` is overridden to call the core directly.
    The module is kept modular so future LLM pre/post-processing can be layered
    on without touching the core (see the ``model_id`` note in ``agent_factory``
    and the marked hook points in ``assess_discovery_zip``).

SDK grounding (verified against the installed ``agent_builder_sdk`` in ``.venv``)
    * ``AsyncBaseSubagent`` lives in
      ``agent_builder_sdk.base_subagent.base_subagent`` and exposes
      ``async process_message_async(self, message)`` where ``message`` is a
      ``ProcessMessageRequest`` (``.message`` str + ``.context``). Its base
      implementation returns a Strands ``AgentResult``; the queue handler reads
      ``result.message["content"]`` to extract text, so this override returns a
      well-formed ``AgentResult`` too.  ``[sdk:AsyncBaseSubagent]``
    * Final status is reported via
      ``agent_builder_sdk.agentic_framework.agent_lifecycle.get_agent_instance_manager()``
      -> ``AgentInstanceManager.update_status(agent_instance_id, status,
      status_reason=None, agent_output=None)``. ``agent_output`` is the
      ``AgentOutputPayload`` struct ``{"serializedPayload": "<json>"}`` per the
      ``transformagenticservice`` botocore model.  ``[sdk:AsyncBaseSubagent]``
    * ``AgentRuntimeServer`` lives in
      ``agent_builder_sdk.server.agent_runtime_server`` with the verified
      constructor ``AgentRuntimeServer(agent_factory=..., host=..., port=...,
      binary_location=..., delayed_timeout=...)``. It is used instead of
      ``StatelessAgentRuntimeServer`` (hard 28s timeout) so long fleet runs are
      not killed.  ``[sdk:AgentRuntimeServer]``
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

# The wrapper depends on the SDK by design (this is the deploy entry point).
from agent_builder_sdk.server.agent_runtime_server import AgentRuntimeServer

# The assessment tool is the deterministic seam to the pure core. It resolves a
# ZIP reference and delegates ALL scoring to Assessment(no re-implementation).
from subagent.tools.assessment_tools import assess_discovery_zip

logger = logging.getLogger(__name__)

# Canonical AgentCore container values (toolkit subagent-patterns / design).
_BINARY_LOCATION = "/home/amazon/AgentBuilderAgenticMCP/bin/agent-builder-agentic-mcp"
_HOST = "0.0.0.0"
_PORT = 8080
# High enough for fleet-sized runs: AgentRuntimeServer acks after its 28s
# synchronous timeout and keeps processing in the background up to this value.
_DELAYED_TIMEOUT = 3600

# Cross-region inference profile id (bare model ids fail with ValidationException).
# NOTE (dormant extension point): the assessment path is currently DETERMINISTIC
# and does NOT invoke an LLM, so this model_id is unused at runtime today. It is
# kept as the reserved seam where future LLM pre/post-processing would hook in
# (see assess_discovery_zip's marked hook points). Removing it now would mean
# re-plumbing the model wiring later; keeping it preserves the modular-later design.
_MODEL_ID = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
_REGION_NAME = "us-east-1"


def _load_system_prompt() -> str:
    """Load the assessment system prompt shipped alongside this module.

    Read relative to this file so it resolves regardless of the process CWD
    (e.g. inside the deployment container).
    """

    prompt_path = Path(__file__).resolve().parent / "prompts" / "subagent_prompt.md"
    return prompt_path.read_text(encoding="utf-8")


def _extract_message_text(request: object) -> str:
    """Extract the plain message text from an incoming request, defensively.

    Handles both shapes the SDK may hand us:
      * a ``ProcessMessageRequest`` with a ``.message`` attribute, and
      * a raw A2A dict using the ``parts[0].text`` convention.
    Falls back to ``str(...)`` so extraction never raises.
    """

    # ProcessMessageRequest (the queue handler's normal case) -> unwrap .message.
    message = getattr(request, "message", request)

    if isinstance(message, dict):
        parts = message.get("parts")
        if isinstance(parts, list) and parts:
            first = parts[0]
            if isinstance(first, dict):
                text = first.get("text")
                if isinstance(text, str):
                    return text
        # Some payloads carry the text directly under "text".
        text = message.get("text")
        if isinstance(text, str):
            return text
        return str(message)

    return message if isinstance(message, str) else str(message)


def _extract_zip_reference(text: str) -> str:
    """Resolve the discovery ZIP reference embedded in the message text.

    The orchestrator references the archive as an ``s3://`` URI or a path. Pick
    the most specific token (an ``s3://`` URI, then a ``.zip`` token); otherwise
    fall back to the whole stripped message so a bare reference still works.
    """

    tokens = text.split()
    for token in tokens:
        if token.startswith("s3://"):
            return token
    for token in tokens:
        if token.lower().endswith(".zip"):
            return token
    return text.strip()


def _build_agent_result(payload_text: str):
    """Wrap a result payload string in a Strands ``AgentResult``.

    The queue handler extracts response text via ``result.message["content"]``;
    returning a well-formed ``AgentResult`` keeps that path working in addition
    to the explicit ``update_status`` status reporting.
    """

    from strands.agent import AgentResult

    return AgentResult(
        stop_reason="end_turn",
        message={"role": "assistant", "content": [{"text": payload_text}]},
        metrics=None,
        state={},
    )


def _report_status(status: str, *, agent_output=None, status_reason=None) -> None:
    """Report final status to the orchestrator via the SDK instance manager.

    Uses the verified ``AgentInstanceManager.update_status`` API. Guarded so a
    missing platform environment (e.g. local unit invocation) logs a warning
    rather than masking the real assessment outcome.
    """

    try:
        from agent_builder_sdk.agentic_framework.agent_lifecycle import (
            get_agent_instance_manager,
        )

        manager = get_agent_instance_manager()
        manager.update_status(
            manager.agent_instance_id,
            status,
            status_reason=status_reason,
            agent_output=agent_output,
        )
    except Exception as exc:  # noqa: BLE001 - status reporting must not crash the run
        logger.warning("Could not report %s status to orchestrator: %s", status, exc)


def agent_factory(mcp_client, storage_dir=None):
    """Build the assessment subagent.

    The subagent subclass is declared INSIDE this factory: module-level
    subclasses of ``AsyncBaseSubagent`` hang in production containers
    (verified SDK requirement, ``[sdk:AsyncBaseSubagent]``).
    """

    # Import inside the factory alongside the in-factory subclass definition.
    from agent_builder_sdk.base_subagent.base_subagent import AsyncBaseSubagent

    class AssessmentSubagent(AsyncBaseSubagent):
        """Deterministic subagent that assesses a discovery ZIP and reports back.

        ``process_message_async`` does the only SDK<->core I/O: it extracts the
        ZIP reference from the A2A message, calls the deterministic core via the
        ``assess_discovery_zip`` tool, and reports ``COMPLETED``/``FAILED``. No
        LLM is invoked (see the ``model_id`` note above).
        """

        async def process_message_async(self, request):
            # 1. Extract the A2A message text (ProcessMessageRequest + dict forms).
            text = _extract_message_text(request)

            # 2. Resolve the discovery ZIP reference from the message.
            reference = _extract_zip_reference(text)

            try:
                # 3. Delegate ALL scoring to the deterministic core tool. It
                #    returns a JSON string: {"status": "ok", "fleet_summary": ...}
                #    or {"status": "error", "error": ..., "input": ...} (Req 18.3).
                result_json = assess_discovery_zip(reference)
                parsed = json.loads(result_json)
            except Exception as exc:  # noqa: BLE001 - any failure -> FAILED status
                reason = f"assessment failed for input {reference!r}: {exc}"
                logger.exception("Assessment raised for input %r", reference)
                _report_status("FAILED", status_reason=reason)
                return _build_agent_result(
                    json.dumps({"status": "error", "error": reason, "input": reference})
                )

            # 4a. Tool reported a missing/unreadable/invalid input -> FAILED.
            if parsed.get("status") == "error":
                _report_status("FAILED", status_reason=parsed.get("error"))
                return _build_agent_result(result_json)

            # 4b. Success -> COMPLETED with the serialized fleet summary payload.
            _report_status(
                "COMPLETED",
                agent_output={"serializedPayload": result_json},
            )
            return _build_agent_result(result_json)

    return AssessmentSubagent(
        system_prompt=_load_system_prompt(),
        # Custom tool registered so the deterministic core is reachable; also the
        # seam for a future LLM-driven path. mcp_clients must be a plural list or None.
        custom_tools=[assess_discovery_zip],
        mcp_clients=[mcp_client] if mcp_client is not None else None,
        region_name=_REGION_NAME,
        model_id=_MODEL_ID,  # reserved/dormant: unused on the deterministic path (see note above)
    )


def _create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the Containerization Assessment subagent (AgentRuntimeServer)."
    )
    parser.add_argument("--host", default=_HOST, help="Host to bind the server to")
    parser.add_argument("--port", type=int, default=_PORT, help="Port to bind the server to")
    parser.add_argument(
        "--binary-location",
        default=_BINARY_LOCATION,
        help="Path to the agentic MCP server binary",
    )
    parser.add_argument(
        "--delayed-timeout",
        type=int,
        default=_DELAYED_TIMEOUT,
        help="Background processing timeout (seconds) for fleet-sized runs",
    )
    return parser


def main() -> None:
    """Start the AgentRuntimeServer (NOT StatelessAgentRuntimeServer)."""

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    args = _create_parser().parse_args()

    logger.info("Starting Containerization Assessment subagent on %s:%s", args.host, args.port)
    server = AgentRuntimeServer(
        agent_factory=agent_factory,
        host=args.host,
        port=args.port,
        binary_location=args.binary_location,
        delayed_timeout=args.delayed_timeout,
    )
    server.start()


if __name__ == "__main__":
    main()
