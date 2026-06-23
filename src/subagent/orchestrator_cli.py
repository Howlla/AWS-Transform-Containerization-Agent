"""AWS Transform orchestrator entry point for the Containerization Assessment Agent.

This module is part of the **deployment wrapper** (``src/subagent``). It is the
conversational front door for the standalone containerization-assessment flow:
it greets the user, collects a discovery ZIP S3 URI, routes a single tool call to
the deterministic ``assess_discovery_zip`` tool, and presents the returned fleet
summary. It is allowed to depend on the SDK; the pure core
(``containerization_assessment``) never imports it (packaging boundary,
Requirement 18.4).

Determinism (design decision)
    The LLM is used ONLY for conversation and tool routing. ALL scoring,
    classification, platform/effort/wave recommendations, and counts are produced
    deterministically inside ``assess_discovery_zip`` -> the pure-core
    ``AssessmentService``. No scoring logic lives in this module.

SDK grounding (verified against the installed ``agent_builder_sdk`` in ``.venv``)
    * ``AsyncBaseOrchestrator`` lives in
      ``agent_builder_sdk.orchestrator_strands.base_orchestrator``. Its
      constructor (inherited from ``_BaseOrchestrator.__init__``) accepts the
      named kwargs used below: ``system_prompt`` (str, required),
      ``custom_tools`` (Optional[List]), ``mcp_clients`` (Optional[List[MCPClient]]),
      ``region_name`` (str), and ``model_id`` (str). It does NOT declare a
      ``storage_dir`` parameter — extra kwargs are forwarded to the underlying
      Strands ``Agent``, which would reject ``storage_dir`` — so ``storage_dir``
      is intentionally omitted from the orchestrator construction below.
      ``[sdk:AsyncBaseOrchestrator]``
    * ``AgentRuntimeServer`` lives in
      ``agent_builder_sdk.server.agent_runtime_server`` with the verified
      constructor ``AgentRuntimeServer(agent_factory=..., host=..., port=...,
      storage_dir=..., binary_location=..., delayed_timeout=...)``. The server
      invokes the factory as ``agent_factory(mcp_client, storage_dir)``, which is
      why ``agent_factory`` accepts ``(mcp_client, storage_dir=None)``. It is used
      instead of ``StatelessAgentRuntimeServer`` (hard 28s timeout) so longer
      runs are not killed. ``queue=True`` is NOT passed. ``[sdk:AgentRuntimeServer]``
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

# The wrapper depends on the SDK by design (this is the deploy entry point).
from agent_builder_sdk.orchestrator_strands.base_orchestrator import (
    AsyncBaseOrchestrator,
)
from agent_builder_sdk.server.agent_runtime_server import AgentRuntimeServer

# The assessment tool is the deterministic seam to the pure core. It resolves an
# S3 ZIP reference and delegates ALL scoring to AssessmentService (no re-impl).
# It stays importable as the underlying scoring call, but the orchestrator now
# routes through the plan-creating tool below.
from subagent.tools.assessment_tools import assess_discovery_zip

# The plan-creating tool wraps assess_discovery_zip in a single-step AWS Transform
# job plan (PutJobPlan -> step IN_PROGRESS -> assess -> step SUCCEEDED/FAILED) so
# the run is reflected as a real step in the webapp. It reuses assess_discovery_zip
# for the actual scoring and degrades gracefully to "no plan created" off-platform.
from subagent.tools.job_plan_tools import assess_with_job_plan

logger = logging.getLogger(__name__)

# Canonical AgentCore container values (toolkit orchestrator-patterns / design).
_BINARY_LOCATION = "/home/amazon/AgentBuilderAgenticMCP/bin/agent-builder-agentic-mcp"
_HOST = "0.0.0.0"
_PORT = 8080
_STORAGE_DIR = "/tmp/orchestrator_agent"
# High enough for fleet-sized runs: AgentRuntimeServer acks after its synchronous
# timeout and keeps processing in the background up to this value.
_DELAYED_TIMEOUT = 3600

# Cross-region inference profile id (bare model ids fail with ValidationException).
_MODEL_ID = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
_REGION_NAME = "us-east-1"


def _load_system_prompt() -> str:
    """Load the orchestrator system prompt shipped alongside this module.

    Read relative to this file so it resolves regardless of the process CWD
    (e.g. inside the deployment container).
    """

    prompt_path = Path(__file__).resolve().parent / "prompts" / "orchestrator_prompt.md"
    return prompt_path.read_text(encoding="utf-8")


def agent_factory(mcp_client, storage_dir=None):
    """Build the orchestrator agent.

    The ``AgentRuntimeServer`` invokes this as ``agent_factory(mcp_client,
    storage_dir)``. The ``storage_dir`` argument is accepted for that call
    convention but NOT forwarded to ``AsyncBaseOrchestrator``: the SDK
    constructor does not declare ``storage_dir`` (verified against the installed
    package), and extra kwargs flow through to the Strands ``Agent`` which would
    reject it. Server-side storage is managed by ``AgentRuntimeServer`` itself.

    Args:
        mcp_client: A pre-configured MCP client supplied by the runtime, or
            ``None`` when no MCP server is wired in.
        storage_dir: Runtime storage directory provided by the server (unused
            here; see note above).

    Returns:
        A configured ``AsyncBaseOrchestrator``.
    """

    return AsyncBaseOrchestrator(
        system_prompt=_load_system_prompt(),
        # The plan-creating tool is what the prompt calls: it creates the
        # single-step job plan, runs assess_discovery_zip as that step, and marks
        # the step SUCCEEDED/FAILED. assess_discovery_zip remains importable as the
        # underlying scoring call it delegates to.
        custom_tools=[assess_with_job_plan],
        # mcp_clients must be a plural list or None.
        mcp_clients=[mcp_client] if mcp_client is not None else None,
        region_name=_REGION_NAME,
        model_id=_MODEL_ID,
    )


def _create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the Containerization Assessment orchestrator (AgentRuntimeServer)."
    )
    parser.add_argument("--host", default=_HOST, help="Host to bind the server to")
    parser.add_argument("--port", type=int, default=_PORT, help="Port to bind the server to")
    parser.add_argument(
        "--storage-dir",
        default=_STORAGE_DIR,
        help="Base directory for agent runtime data",
    )
    parser.add_argument(
        "--binary-location",
        default=_BINARY_LOCATION,
        help="Path to the agentic MCP server binary",
    )
    return parser


def main() -> None:
    """Start the AgentRuntimeServer (NOT StatelessAgentRuntimeServer)."""

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    args = _create_parser().parse_args()

    logger.info(
        "Starting Containerization Assessment orchestrator on %s:%s", args.host, args.port
    )
    server = AgentRuntimeServer(
        agent_factory=agent_factory,
        host=args.host,
        port=args.port,
        storage_dir=args.storage_dir,
        binary_location=args.binary_location,
        delayed_timeout=_DELAYED_TIMEOUT,
    )
    server.start()


if __name__ == "__main__":
    main()
