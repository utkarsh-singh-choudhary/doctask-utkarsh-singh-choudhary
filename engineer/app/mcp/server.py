"""
MCP server for the Immigration Case Intelligence agent.

This is the "machine can drive it" proof (behavior #4): every tool
here calls the exact same functions the FastAPI routes call
(app.db.repository + the compiled LangGraph graph) -- there is no
separate code path for "human via HTTP" vs "machine via MCP." A human
clicking through a UI and another program calling these tools are
both just callers of the same underlying operations.

Run with: python -m app.mcp.server
"""
from __future__ import annotations

import json

from fastapi import HTTPException
import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from app.db import repository as repo
from app.core import ingest_service
from app.api import auth
from app.graph.build import build_graph

_graph_cache = {}


def get_graph():
    if "graph" not in _graph_cache:
        from psycopg_pool import ConnectionPool
        from langgraph.checkpoint.postgres import PostgresSaver
        pool = ConnectionPool(conninfo=repo.DB_DSN, max_size=5, kwargs={"autocommit": True})
        cp = PostgresSaver(pool)
        cp.setup()
        _graph_cache["graph"] = build_graph(cp)
    return _graph_cache["graph"]


TOOLS = [
    types.Tool(
        name="ingest_document",
        description=(
            "Upload a new document into a case pile. Triggers classification, "
            "grounded fact extraction, reconciliation against the current "
            "register, and rule checking. Returns counts of facts/conflicts/"
            "findings now awaiting human or machine approval. If pile_id is "
            "omitted, pile_name creates a new pile."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
                "pile_id": {"type": "string"},
                "pile_name": {"type": "string"},
                "filename": {"type": "string"},
                "raw_text": {"type": "string"},
            },
            "required": ["api_key", "filename", "raw_text"],
        },
    ),
    types.Tool(
        name="get_run_status",
        description="Get the status and per-stage log/cost of a specific run.",
        inputSchema={"type": "object", "properties": {
            "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
            "run_id": {"type": "string"},
        }, "required": ["api_key", "run_id"]},
    ),
    types.Tool(
        name="submit_classification_decision",
        description=(
            "Supply the doc_type for a run that is genuinely paused "
            "awaiting a human classification decision (run status "
            "'awaiting_human_classification' -- classification confidence "
            "stayed below threshold after retries). Resumes the checkpointed "
            "LangGraph run from that exact point. Same underlying function "
            "as POST /runs/{run_id}/classification-decision."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
                "run_id": {"type": "string"},
                "doc_type": {"type": "string"},
            },
            "required": ["api_key", "run_id", "doc_type"],
        },
    ),
    types.Tool(
        name="list_pending_approvals",
        description="List all conflicts and findings for a pile that are still pending human/machine decision.",
        inputSchema={"type": "object", "properties": {
            "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
            "pile_id": {"type": "string"},
        }, "required": ["api_key", "pile_id"]},
    ),
    types.Tool(
        name="approve_item",
        description="Approve a single pending conflict or finding by id. Approving a conflict commits its incoming value to the register.",
        inputSchema={
            "type": "object",
            "properties": {
                "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
                "pile_id": {"type": "string"},
                "item_id": {"type": "string"},
                "item_type": {"type": "string", "enum": ["conflict", "finding", "update"]},
            },
            "required": ["api_key", "pile_id", "item_id", "item_type"],
        },
    ),
    types.Tool(
        name="reject_item",
        description="Reject a single pending conflict or finding by id. Rejecting one item never discards the rest of the pending queue.",
        inputSchema={
            "type": "object",
            "properties": {
                "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
                "pile_id": {"type": "string"},
                "item_id": {"type": "string"},
                "item_type": {"type": "string", "enum": ["conflict", "finding", "update"]},
            },
            "required": ["api_key", "pile_id", "item_id", "item_type"],
        },
    ),
    types.Tool(
        name="get_register",
        description="Get the current committed Case Register for a pile: every field's live value with its source fact id and version.",
        inputSchema={"type": "object", "properties": {
            "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
            "pile_id": {"type": "string"},
        }, "required": ["api_key", "pile_id"]},
    ),
    types.Tool(
        name="get_diff",
        description="Get the full change timeline for a pile's register: every field change, when it happened, why (first value vs conflict resolution), and which source document caused it. Not just current state -- the actual history.",
        inputSchema={
            "type": "object",
            "properties": {"pile_id": {"type": "string"}, "field_name": {"type": "string"}},
            "required": ["api_key", "pile_id"],
        },
    ),
    types.Tool(
        name="set_ruleset",
        description="Upload a per-pile rule checklist (compliance checklist, contract playbook, style guide). Every ingest against this pile from now on checks against it instead of the default checklist.",
        inputSchema={
            "type": "object",
            "properties": {
                "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
                "pile_id": {"type": "string"},
                "rules": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "requires_field": {"type": "string"},
                            "description": {"type": "string"},
                            "severity": {"type": "string", "enum": ["info", "warning", "blocking"]},
                        },
                        "required": ["id", "requires_field", "description", "severity"],
                    },
                },
            },
            "required": ["api_key", "pile_id", "rules"],
        },
    ),
    types.Tool(
        name="get_pile_cost",
        description="Get a pile-level cost/time rollup: total cost and tokens across every run against this pile, broken down stage by stage.",
        inputSchema={"type": "object", "properties": {
            "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
            "pile_id": {"type": "string"},
        }, "required": ["api_key", "pile_id"]},
    ),
    types.Tool(
        name="ingest_file",
        description="Upload a PDF, DOCX, .txt, or .md file (base64-encoded content) into a case pile. Same pipeline as ingest_document, with a text-extraction step first.",
        inputSchema={
            "type": "object",
            "properties": {
                "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
                "pile_id": {"type": "string"},
                "pile_name": {"type": "string"},
                "filename": {"type": "string"},
                "content_base64": {"type": "string"},
            },
            "required": ["api_key", "filename", "content_base64"],
        },
    ),
    types.Tool(
        name="search_document_chunks",
        description="Real pgvector cosine-similarity search over a document's or pile's chunked, embedded text. Mock mode uses a deterministic pseudo-embedding, not real semantic similarity -- proves the retrieval plumbing, not semantic quality.",
        inputSchema={
            "type": "object",
            "properties": {
                "api_key": {"type": "string", "description": "Required. The caller's API key (see scripts/create_api_key.py)."},
                "query": {"type": "string"},
                "document_id": {"type": "string"},
                "pile_id": {"type": "string"},
                "top_k": {"type": "integer"},
            },
            "required": ["api_key", "query"],
        },
    ),
]


async def handle_list_tools(ctx, params) -> types.ListToolsResult:
    return types.ListToolsResult(tools=TOOLS)


def _text(payload) -> list[types.ContentBlock]:
    return [types.TextContent(type="text", text=json.dumps(payload, default=str, indent=2))]


def _do_ingest(args: dict, owner_id: str | None) -> dict:
    """Thin MCP wrapper: all real logic lives in
    app.core.ingest_service.run_ingest, the exact same function
    app/api/main.py's POST /ingest calls -- see that module for why this
    matters (README's "no separate code path" claim)."""
    with repo.get_conn() as conn:
        try:
            return ingest_service.run_ingest(
                conn, get_graph(), args.get("pile_id"), args.get("pile_name"),
                args["filename"], args["raw_text"], owner_id=owner_id,
            )
        except (ValueError, RuntimeError) as e:
            return {"error": str(e)}


def _denied() -> types.CallToolResult:
    return types.CallToolResult(
        content=_text({"error": "unauthorized: missing/invalid api_key, or this pile belongs to a different owner"}),
        isError=True,
    )


async def handle_call_tool(ctx, params) -> types.CallToolResult:
    name = params.name
    args = params.arguments or {}

    with repo.get_conn() as conn:
        owner_id = auth.resolve_owner(conn, args.get("api_key"))
    if owner_id is None and __import__("os").environ.get("DOCTASK_DISABLE_AUTH") != "1":
        return _denied()

    if owner_id is not None:
        try:
            with repo.get_conn() as conn:
                auth.check_rate_limit(conn, owner_id)
        except HTTPException as e:
            return types.CallToolResult(content=_text({"error": e.detail}), isError=True)

    def _owns(pile_id: str) -> bool:
        with repo.get_conn() as conn:
            return auth.pile_is_accessible(conn, pile_id, owner_id)

    if name == "ingest_document":
        if args.get("pile_id") and not _owns(args["pile_id"]):
            return _denied()
        return types.CallToolResult(content=_text(_do_ingest(args, owner_id)))

    if name == "get_run_status":
        with repo.get_conn() as conn:
            run = repo.get_run(conn, args["run_id"])
            if not run:
                return types.CallToolResult(content=_text({"error": "run not found"}), isError=True)
            if not auth.pile_is_accessible(conn, str(run["pile_id"]), owner_id):
                return _denied()
            stages = repo.get_run_stages(conn, args["run_id"])
            return types.CallToolResult(content=_text({"run": run, "stages": stages}))

    if name == "submit_classification_decision":
        with repo.get_conn() as conn:
            run = repo.get_run(conn, args["run_id"])
            if not run:
                return types.CallToolResult(content=_text({"error": "run not found"}), isError=True)
            if not auth.pile_is_accessible(conn, str(run["pile_id"]), owner_id):
                return _denied()
            try:
                result = ingest_service.resume_after_human_classification(
                    conn, get_graph(), args["run_id"], args["doc_type"],
                )
                return types.CallToolResult(content=_text(result))
            except ValueError as e:
                return types.CallToolResult(content=_text({"error": str(e)}), isError=True)

    if name == "list_pending_approvals":
        if not _owns(args["pile_id"]):
            return _denied()
        with repo.get_conn() as conn:
            return types.CallToolResult(content=_text(repo.get_pending_items(conn, args["pile_id"])))

    if name in ("approve_item", "reject_item"):
        if not _owns(args["pile_id"]):
            return _denied()
        decision = "approved" if name == "approve_item" else "rejected"
        with repo.get_conn() as conn:
            result = ingest_service.approve_or_reject(conn, args["pile_id"], args["item_id"], args["item_type"], decision)
            return types.CallToolResult(content=_text(result))

    if name == "get_register":
        if not _owns(args["pile_id"]):
            return _denied()
        with repo.get_conn() as conn:
            return types.CallToolResult(content=_text(repo.get_register(conn, args["pile_id"])))

    if name == "get_diff":
        if not _owns(args["pile_id"]):
            return _denied()
        field_name = args.get("field_name")
        with repo.get_conn() as conn:
            timeline = repo.get_register_timeline(conn, args["pile_id"], field_name)
            changes = [
                {
                    "field_name": row["field_name"],
                    "old_value": row["old_value"],
                    "new_value": row["new_value"],
                    "changed_at": row["changed_at"],
                    "reason": row["reason"],
                    "source_document": row["source_filename"],
                }
                for row in timeline
            ]
            return types.CallToolResult(content=_text({"pile_id": args["pile_id"], "changes": changes}))

    if name == "set_ruleset":
        if not _owns(args["pile_id"]):
            return _denied()
        with repo.get_conn() as conn:
            ruleset_id = repo.set_ruleset(conn, args["pile_id"], args["rules"])
            return types.CallToolResult(content=_text(
                {"pile_id": args["pile_id"], "ruleset_id": ruleset_id, "rule_count": len(args["rules"])}
            ))

    if name == "get_pile_cost":
        if not _owns(args["pile_id"]):
            return _denied()
        with repo.get_conn() as conn:
            return types.CallToolResult(content=_text(repo.get_pile_cost(conn, args["pile_id"])))

    if name == "ingest_file":
        if args.get("pile_id") and not _owns(args["pile_id"]):
            return _denied()
        import base64
        content = base64.b64decode(args["content_base64"])
        with repo.get_conn() as conn:
            try:
                result = ingest_service.run_ingest_from_file(
                    conn, get_graph(), args.get("pile_id"), args.get("pile_name"), args["filename"], content,
                    owner_id=owner_id,
                )
                return types.CallToolResult(content=_text(result))
            except (ValueError, RuntimeError) as e:
                return types.CallToolResult(content=_text({"error": str(e)}), isError=True)

    if name == "search_document_chunks":
        with repo.get_conn() as conn:
            results = ingest_service.search_chunks(
                conn, args["query"], document_id=args.get("document_id"),
                pile_id=args.get("pile_id"), top_k=args.get("top_k", 5),
            )
            return types.CallToolResult(content=_text({"query": args["query"], "results": results}))

    return types.CallToolResult(content=_text({"error": f"unknown tool {name}"}), isError=True)


server = Server(
    name="doctask-immigration-case-intelligence",
    version="0.1.0",
    on_list_tools=handle_list_tools,
    on_call_tool=handle_call_tool,
)


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
