"""Declarative MCP v2 `DomainRouter` for `intent` (4 canonical `eprjphys_intent_*` tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.intent import (
    IntentAmendRequest,
    IntentAmendResponse,
    IntentDraftRequest,
    IntentDraftResponse,
    IntentGlanceRequest,
    IntentGlanceResponse,
    IntentHydrateRequest,
    IntentHydrateResponse,
)
from eprjphys.services.intent_service import (
    run_intent_amend,
    run_intent_draft,
    run_intent_glance,
    run_intent_hydrate,
)

router = DomainRouter(domain="intent", default_toolset="intent")


@router.tool(
    "draft",
    title="Draft Power Intent YAML",
    description="Draft an unconfirmed `power-intent.yaml` from a PCB project or netlist JSON.",
    request_model=IntentDraftRequest,
    response_model=IntentDraftResponse,
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_intent_draft(
    req: IntentDraftRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_intent_draft(
        input_path=req.input_path,
        output_yaml=req.output_yaml,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        runtime=runtime,
    )


@router.tool(
    "hydrate",
    title="Hydrate Power Intent Models",
    description="Import power trees and passive part models into a power-intent specification.",
    request_model=IntentHydrateRequest,
    response_model=IntentHydrateResponse,
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_intent_hydrate(req: IntentHydrateRequest) -> dict[str, Any]:
    return run_intent_hydrate(
        req.inputs,
        output=req.output,
        intent_path=req.intent_path,
        trust_imported=req.trust_imported,
    )


@router.tool(
    "glance",
    title="Inspect Power Intent & Rail Roles",
    description=(
        "Read `power-intent.yaml` or auto-drafted rail source/sink roles, per-load "
        "currents/weights, and device thermal dissipation powers for a board."
    ),
    request_model=IntentGlanceRequest,
    response_model=IntentGlanceResponse,
    lane="normal",
    read_only=True,
)
def handle_intent_glance(
    req: IntentGlanceRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_intent_glance(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        intent_path=req.intent_path,
        net=req.net,
        runtime=runtime,
    )


@router.tool(
    "amend",
    title="Amend & Save Power Intent YAML",
    description=(
        "Validate and write `power-intent.yaml` (rails, source/sink overrides, per-load "
        "sink_currents/sink_weights, and device thermal dissipation in W)."
    ),
    request_model=IntentAmendRequest,
    response_model=IntentAmendResponse,
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_intent_amend(
    req: IntentAmendRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_intent_amend(
        req.intent,
        req.output_yaml,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        include_notes=req.include_notes,
        runtime=runtime,
    )


__all__ = ["router"]
