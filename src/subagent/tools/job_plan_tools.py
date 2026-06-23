"""Job-plan subagent tool: ``assess_with_job_plan``.

This module is part of the AWS Transform **wrapper** layer (``src/subagent``).
It wraps the deterministic assessment in a *three-step* job plan so the run shows
up as real, sequenced steps in the AWS Transform webapp (Gather Discovery Archive
-> Assess Fleet -> Present Results) instead of only answering in chat. ALL scoring
still happens in the pure core via :func:`assess_discovery_zip`; this module
re-implements none of it and never imports ``containerization_assessment`` directly
(the packaging boundary, Requirement 18.4, is preserved — it goes through the
existing tool).

Flow (the LLM calls this once it has an ``s3://`` URI)
    1. ``PutJobPlan`` — create a three-step plan (``override`` mode) with nodes:
       "Gather Discovery Archive", "Assess Fleet", "Present Results".
    2. Resolve each real ``stepId`` from the ``PutJobPlan`` response ``mappings``
       (``PlanStepMappings``) by matching our step labels (label -> stepId map).
    3. Step 1 "Gather Discovery Archive" is already done by the time this tool
       runs (the LLM already has the S3 URI): mark it ``SUCCEEDED`` immediately.
    4. Step 2 "Assess Fleet" -> ``IN_PROGRESS``.
    5. Run the deterministic assessment via :func:`assess_discovery_zip`.
    6. Step 2 -> ``SUCCEEDED`` (ok) or ``FAILED`` (error). On success, step 3
       "Present Results" -> ``SUCCEEDED``; on failure, step 3 -> ``STOPPED``.
    7. Optionally post ``ATX_CHAT`` progress/summary messages.
    8. Return the unchanged :func:`assess_discovery_zip` JSON so the orchestrator
       prompt's results handling continues to work verbatim.

SDK grounding (verified against the installed ``agent_builder_sdk`` in ``.venv``)
    * Agentic client: ``agent_builder_sdk.agentic_framework.client_factory
      .get_agentic_api_client()`` returns a cached boto3 ``transformagenticservice``
      client (reads ``QT_AGENTIC_API_ENDPOINT`` / ``STAGE`` / ``AWS_REGION`` from
      the environment). This is exactly how the SDK's own
      ``SendMessageTools.send_message_to_subagent`` obtains its client.
      ``[sdk:client_factory.get_agentic_api_client]``
    * Request context: ``agent_builder_sdk.env_var.get_agent_context_from_env()``
      builds an ``AgenticApiRequestContext`` from ``WORKSPACE_ID`` / ``JOB_ID`` /
      ``AGENT_INSTANCE_ID`` / ``AUTHORIZATION_TOKEN``; ``.to_dict()`` yields the
      ``RequestContext`` shape the API expects:
      ``{"jobMetadata": {"jobId", "workspaceId"}, "agentInstanceId",
      "authorizationToken"}``. ``[sdk:env_var.get_agent_context_from_env]``
    * ``client.put_job_plan(requestContext, plan, mode, idempotencyToken)`` ->
      ``{"status": PutJobPlanStatus, "mappings": PlanStepMappings}`` where each
      mapping is ``{"stepLabel", "stepId"}``. ``plan`` is a ``JobPlanTree``
      (``{"nodes": [JobPlanStepNode, ...]}``); a ``JobPlanStepNode`` requires
      ``stepLabel`` + ``stepName`` + ``description``. ``mode`` is the
      ``PutJobPlanMode`` union — ``{"override": {}}`` for a fresh create/PUT.
      ``[TransformAgenticApiModel:PutJobPlan]``
    * ``client.update_job_plan_step(requestContext, planStep, idempotencyToken)``
      where ``planStep`` is a ``PlanStepUpdate`` (requires ``stepId``; optional
      ``status`` / ``startTime`` / ``endTime`` / ``description``). ``PlanStepStatus``
      enum is ``NOT_STARTED | IN_PROGRESS | SUCCEEDED | PENDING_HUMAN_INPUT |
      FAILED | STOPPED`` — note the success value is ``SUCCEEDED`` (there is no
      ``COMPLETED`` step status). ``[TransformAgenticApiModel:UpdateJobPlanStep]``
    * Optional chat: ``@tool(context=True)`` exposes ``tool_context`` whose
      ``invocation_state["a2a_context"]`` carries the ``context_id`` needed to
      post to ``ATX_CHAT`` via ``agent_builder_sdk.messages.a2a_message_helper
      .send_message(target_agent_instance_id="ATX_CHAT")`` (mirrors the SDK's
      ``example_tools.research_topic``). ``[sdk:a2a_message_helper.send_message]``

Defensive design
    The job-plan calls are best-effort. If the platform environment is absent
    (e.g. running locally with no ``WORKSPACE_ID`` / ``JOB_ID``) or any agentic
    call fails, the failure is logged as a warning and the tool *still* runs the
    deterministic assessment and returns the fleet summary. The plan flow can
    only enrich the run; it can never block or crash it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

# Reuse the existing deterministic seam to the pure core. This is the SINGLE
# place scoring happens; this module never re-implements any of it.
from subagent.tools.assessment_tools import assess_discovery_zip

logger = logging.getLogger(__name__)

# Strands' @tool decorator. Imported defensively so this module still imports in
# a core-only environment without the agent SDK (mirrors assessment_tools.py).
# The fallback supports BOTH ``@_tool`` and ``@_tool(context=True)`` usage.
try:  # pragma: no cover - exercised indirectly via import
    from strands import tool as _tool
except Exception:  # pragma: no cover - SDK not installed

    def _tool(*args: Any, **kwargs: Any):
        """Identity fallback when Strands is unavailable.

        Supports ``@_tool`` (bare) and ``@_tool(context=True)`` (parameterized).
        """

        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]

        def _decorator(func):
            return func

        return _decorator


__all__ = ["assess_with_job_plan"]

# Internal, stable labels used to correlate each PutJobPlan node with the stepId
# returned in PlanStepMappings. ``stepName`` is the user-facing text in the UI.
_STEP_GATHER_LABEL = "gather-discovery-archive"
_STEP_ASSESS_LABEL = "assess-fleet"
_STEP_PRESENT_LABEL = "present-results"

# The three plan nodes, in display/sequence order. Each is a JobPlanStepNode
# (requires stepLabel + stepName + description).
_PLAN_NODES = [
    {
        "stepLabel": _STEP_GATHER_LABEL,
        "stepName": "Gather Discovery Archive",
        "description": "Collect the S3 URI for the discovery ZIP archive from the user",
    },
    {
        "stepLabel": _STEP_ASSESS_LABEL,
        "stepName": "Assess Fleet",
        "description": "Run containerization assessment on the discovery data",
    },
    {
        "stepLabel": _STEP_PRESENT_LABEL,
        "stepName": "Present Results",
        "description": (
            "Present the fleet summary and containerization readiness results to "
            "the user"
        ),
    },
]

# PlanStepStatus enum values (transformagenticservice service model). The success
# value is SUCCEEDED — there is intentionally no COMPLETED *step* status.
_STATUS_IN_PROGRESS = "IN_PROGRESS"
_STATUS_SUCCEEDED = "SUCCEEDED"
_STATUS_FAILED = "FAILED"
_STATUS_STOPPED = "STOPPED"


def _now() -> datetime:
    """UTC now; botocore serializes ``datetime`` for the ``Timestamp`` shape."""

    return datetime.now(timezone.utc)


def _acquire_agentic_api() -> Tuple[Optional[Any], Optional[dict]]:
    """Acquire the agentic API client and request-context dict from the env.

    Uses the SDK's env-driven helpers (the same path the SDK's own send-message
    tool uses). Returns ``(None, None)`` — never raises — when the SDK or the
    platform environment is unavailable, so the assessment can still proceed.
    """

    try:
        from agent_builder_sdk.agentic_framework.client_factory import (
            get_agentic_api_client,
        )
        from agent_builder_sdk.env_var import get_agent_context_from_env

        client = get_agentic_api_client()
        request_context = get_agent_context_from_env().to_dict()
        return client, request_context
    except Exception as exc:  # noqa: BLE001 - degrade to "no plan created"
        logger.warning(
            "Agentic job-plan API unavailable (%s); proceeding without a job plan.",
            exc,
        )
        return None, None


def _put_three_step_plan(
    client: Any, request_context: dict
) -> Dict[str, str]:
    """Create the three-step plan and resolve each step's real ``stepId``.

    Builds a ``JobPlanTree`` containing all three ``JobPlanStepNode`` entries and
    PUTs it in ``override`` mode, then resolves a ``{stepLabel: stepId}`` map from
    the response ``PlanStepMappings``. Best-effort: returns an empty dict (and
    logs a warning) on any failure, and silently omits any label the API did not
    map back so callers degrade gracefully per-step.
    """

    plan = {"nodes": list(_PLAN_NODES)}

    try:
        response = client.put_job_plan(
            requestContext=request_context,
            plan=plan,
            mode={"override": {}},
            idempotencyToken=str(uuid.uuid4()),
        )
    except Exception as exc:  # noqa: BLE001 - plan creation is best-effort
        logger.warning("PutJobPlan failed (%s); proceeding without a job plan.", exc)
        return {}

    mappings = response.get("mappings") or []
    label_to_step_id: Dict[str, str] = {}
    for mapping in mappings:
        label = mapping.get("stepLabel")
        step_id = mapping.get("stepId")
        if label and step_id:
            label_to_step_id[label] = step_id

    if not label_to_step_id:
        logger.warning(
            "PutJobPlan returned no usable step mappings; cannot track step status."
        )
    else:
        missing = [
            node["stepLabel"]
            for node in _PLAN_NODES
            if node["stepLabel"] not in label_to_step_id
        ]
        if missing:
            logger.warning(
                "PutJobPlan response missing mappings for labels: %s.", missing
            )

    return label_to_step_id


def _update_step(
    client: Any,
    request_context: dict,
    step_id: Optional[str],
    status: str,
    *,
    description: Optional[str] = None,
    set_start: bool = False,
    set_end: bool = False,
) -> None:
    """Update a plan step's status (best-effort; never raises).

    No-op when ``step_id`` is falsy (e.g. the label was not mapped back), so
    callers can pass a resolved id directly without guarding each call.
    """

    if not step_id:
        return

    plan_step: dict = {"stepId": step_id, "status": status}
    if set_start:
        plan_step["startTime"] = _now()
    if set_end:
        plan_step["endTime"] = _now()
    if description:
        # StepDescription max length is 350; keep the surfaced reason bounded.
        plan_step["description"] = description[:350]

    try:
        client.update_job_plan_step(
            requestContext=request_context,
            planStep=plan_step,
            idempotencyToken=str(uuid.uuid4()),
        )
    except Exception as exc:  # noqa: BLE001 - status reporting is best-effort
        logger.warning("UpdateJobPlanStep -> %s failed (%s).", status, exc)


async def _post_chat(tool_context: Any, message: str) -> None:
    """Best-effort ATX_CHAT progress/summary post (never raises).

    Requires an ``a2a_context`` (with ``context_id``) from the orchestrator tool
    context. No-op when context or the SDK helper is unavailable.
    """

    if tool_context is None:
        return
    try:
        invocation_state = getattr(tool_context, "invocation_state", None) or {}
        a2a_context = invocation_state.get("a2a_context")
        context_id = getattr(a2a_context, "context_id", None)
        if not context_id:
            return

        from agent_builder_sdk.messages.a2a_message_helper import send_message

        await send_message(
            message=message,
            context_id=context_id,
            target_agent_instance_id="ATX_CHAT",
        )
    except Exception as exc:  # noqa: BLE001 - chat progress is purely additive
        logger.warning("Could not post ATX_CHAT progress message (%s).", exc)


@_tool(context=True)
async def assess_with_job_plan(s3_uri: str, tool_context: Any = None) -> str:
    """Create a three-step job plan, run the assessment, and sequence the steps.

    This is the plan-creating entry point the orchestrator should call once it
    has the user's ``s3://bucket/key`` discovery archive URI. It surfaces the run
    as three real, sequenced steps in the AWS Transform webapp (Gather Discovery
    Archive -> Assess Fleet -> Present Results) while delegating ALL scoring to
    the deterministic :func:`assess_discovery_zip` (the single source of truth).

    Args:
        s3_uri: The discovery ZIP reference, an ``s3://bucket/key`` URI, passed
            through to :func:`assess_discovery_zip` exactly as given.
        tool_context: Injected by Strands (``@tool(context=True)``); used only for
            the optional ``ATX_CHAT`` progress message. Defaults to ``None`` so
            the function stays directly callable in unit tests.

    Returns:
        The unchanged :func:`assess_discovery_zip` JSON string. On success::

            {"status": "ok", "fleet_summary": { ... }}

        On a missing/unreadable reference or invalid archive::

            {"status": "error", "error": "<reason>", "input": "<reference>"}
    """

    # 1. Acquire the agentic client + request context (env-driven; degrades to
    #    (None, None) locally so the assessment still runs).
    client, request_context = _acquire_agentic_api()

    # 2. Create the three-step plan and resolve label -> stepId (best-effort).
    step_ids: Dict[str, str] = {}
    if client is not None and request_context is not None:
        step_ids = _put_three_step_plan(client, request_context)

    plan_active = bool(step_ids)
    gather_step_id = step_ids.get(_STEP_GATHER_LABEL)
    assess_step_id = step_ids.get(_STEP_ASSESS_LABEL)
    present_step_id = step_ids.get(_STEP_PRESENT_LABEL)

    # 3. Step 1 "Gather Discovery Archive" is already done by the time this tool
    #    runs (the LLM already has the S3 URI): mark it SUCCEEDED immediately.
    if plan_active:
        _update_step(
            client,
            request_context,
            gather_step_id,
            _STATUS_SUCCEEDED,
            set_start=True,
            set_end=True,
        )
        # 4. Step 2 "Assess Fleet" -> IN_PROGRESS.
        _update_step(
            client,
            request_context,
            assess_step_id,
            _STATUS_IN_PROGRESS,
            set_start=True,
        )
        await _post_chat(tool_context, "Assessing the discovery archive...")

    # 5. Run the deterministic assessment. Off-load the blocking S3 + scoring
    #    work to a worker thread so the orchestrator event loop is not blocked.
    result_json = await asyncio.to_thread(assess_discovery_zip, s3_uri)

    try:
        parsed = json.loads(result_json)
        succeeded = parsed.get("status") == "ok"
        error_reason = parsed.get("error")
    except (TypeError, ValueError):
        # assess_discovery_zip always returns JSON, but stay defensive.
        succeeded = False
        error_reason = "assessment returned a non-JSON result"

    # 6. Reflect the outcome on the Assess Fleet + Present Results steps.
    if plan_active:
        if succeeded:
            # Assess Fleet succeeded.
            _update_step(
                client,
                request_context,
                assess_step_id,
                _STATUS_SUCCEEDED,
                set_end=True,
            )
            await _post_chat(tool_context, "Assessment complete.")
            # The orchestrator presents the summary right after this returns, so
            # mark Present Results SUCCEEDED as well.
            _update_step(
                client,
                request_context,
                present_step_id,
                _STATUS_SUCCEEDED,
                set_start=True,
                set_end=True,
            )
        else:
            # Assess Fleet failed.
            _update_step(
                client,
                request_context,
                assess_step_id,
                _STATUS_FAILED,
                description=error_reason or "assessment failed",
                set_end=True,
            )
            # Results were never produced, so Present Results did not start
            # meaningfully — reflect that with STOPPED.
            _update_step(
                client,
                request_context,
                present_step_id,
                _STATUS_STOPPED,
            )

    # 8. Return the assessment JSON unchanged so the prompt's results handling
    #    (and the subagent contract) continue to work verbatim.
    return result_json
