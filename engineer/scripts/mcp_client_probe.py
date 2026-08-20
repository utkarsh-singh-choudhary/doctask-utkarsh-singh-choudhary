"""
Spawns app/mcp/server.py as a real subprocess speaking MCP over stdio
(exactly how another program -- Claude Code, Cursor, an orchestrator --
would drive it) and exercises the four core tools plus get_register.
This is the "a machine can drive it, without a human clicking through
your interface" behavior, proven live rather than asserted.

Also proves MCP-level auth is real, not just present on the HTTP
surface: mints a real API key the normal way (scripts/create_api_key.py's
own code path) and passes it as every tool call's required api_key
argument -- then makes one call with a garbage key to confirm it's
genuinely rejected, not silently accepted.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

REPO_ROOT = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO_ROOT)

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.api import auth
from app.db import repository as repo_module


async def main():
    with repo_module.get_conn() as conn:
        raw_key, key_hash = auth.generate_api_key()
        owner_id = repo_module.create_api_key(conn, "mcp_client_probe.py", key_hash)
    print(f"Minted a real API key (owner {owner_id}) for this probe run.")

    env = dict(os.environ)
    env["DOCTASK_FORCE_MOCK"] = "1"
    env["DOCTASK_DB_DSN"] = "postgresql://doctask:doctask@localhost:5432/doctask"
    env["PYTHONPATH"] = REPO_ROOT
    env.pop("DOCTASK_DISABLE_AUTH", None)  # this probe proves auth works ON, not off

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp.server"],
        cwd=REPO_ROOT,
        env=env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            print("TOOLS:", [t.name for t in tools.tools])

            # A garbage key must be genuinely rejected, not silently accepted.
            denied = await session.call_tool("ingest_document", {
                "api_key": "not-a-real-key",
                "pile_name": "should never be created",
                "filename": "x.txt",
                "raw_text": "x",
            })
            denied_payload = json.loads(denied.content[0].text)
            print("GARBAGE KEY REJECTED:", denied.is_error, denied_payload)
            assert denied.is_error, "a garbage MCP api_key was NOT rejected -- auth is broken"

            ingest_result = await session.call_tool("ingest_document", {
                "api_key": raw_key,
                "pile_name": "MCP Client Test Pile",
                "filename": "support_letter.txt",
                "raw_text": (
                    "Letter of Support\nBeneficiary: Arjun Mehta\n"
                    "Employer: Northwind Labs\nJob Title: ML Engineer\n"
                    "Annual Salary: $132,000\nPriority Date: 2024-06-01\n"
                ),
            })
            payload = json.loads(ingest_result.content[0].text)
            print("INGEST:", payload)
            pile_id = payload["pile_id"]

            register = await session.call_tool("get_register", {"api_key": raw_key, "pile_id": pile_id})
            print("REGISTER AFTER INGEST:", json.loads(register.content[0].text))

            conflict_doc = await session.call_tool("ingest_document", {
                "api_key": raw_key,
                "pile_id": pile_id,
                "filename": "rfe_response.txt",
                "raw_text": (
                    "Response to Request for Evidence\nBeneficiary: Arjun Mehta\n"
                    "Employer: Northwind Labs\nAnnual Salary: $140,000\n"
                    "Priority Date: 2024-06-01\n"
                ),
            })
            print("SECOND INGEST (conflicting salary):", json.loads(conflict_doc.content[0].text))

            pending = await session.call_tool("list_pending_approvals", {"api_key": raw_key, "pile_id": pile_id})
            pending_payload = json.loads(pending.content[0].text)
            print("PENDING:", pending_payload)

            if pending_payload["conflicts"]:
                item_id = pending_payload["conflicts"][0]["id"]
                approve = await session.call_tool("approve_item", {
                    "api_key": raw_key, "pile_id": pile_id, "item_id": item_id, "item_type": "conflict",
                })
                print("APPROVE:", json.loads(approve.content[0].text))

            final_register = await session.call_tool("get_register", {"api_key": raw_key, "pile_id": pile_id})
            print("FINAL REGISTER:", json.loads(final_register.content[0].text))

            # A second, different real tenant's real key must not be able
            # to touch this pile.
            with repo_module.get_conn() as conn:
                other_raw_key, other_key_hash = auth.generate_api_key()
                repo_module.create_api_key(conn, "mcp_client_probe.py (other tenant)", other_key_hash)
            cross_tenant = await session.call_tool("get_register", {"api_key": other_raw_key, "pile_id": pile_id})
            print("CROSS-TENANT READ DENIED:", cross_tenant.is_error, json.loads(cross_tenant.content[0].text))
            assert cross_tenant.is_error, "a different real tenant's key was able to read this pile -- auth is broken"


asyncio.run(main())
