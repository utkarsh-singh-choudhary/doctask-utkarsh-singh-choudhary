"""
Case Copilot -- answers natural-language questions about a pile.

Two modes, chosen the same way LLMClient already does (see
app/graph/llm_client.py): if ANTHROPIC_API_KEY is set and
DOCTASK_FORCE_MOCK isn't, this makes a real call to the Anthropic
Messages API. Otherwise it falls back to a deterministic, honestly-
labeled heuristic over the same data -- never silently pretends to be
a model call it didn't make.

Either way, this reads *only* from data the register/pending/cost
endpoints already expose -- no separate reasoning path, no write
access to the pile, consistent with the rest of the project's "same
repository code, no parallel machine path" principle. The LLM (when
used) is never given tools and can only summarize what's passed in;
it cannot call back into the API or touch the database.
"""
from __future__ import annotations

import json
import os
import time

import requests

from app import secrets_manager

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
MODEL = "claude-sonnet-5"
MAX_TOKENS = 500


class CopilotError(RuntimeError):
    pass


def _is_mock() -> bool:
    return secrets_manager.get_secret("ANTHROPIC_API_KEY") is None or os.environ.get("DOCTASK_FORCE_MOCK") == "1"


def _build_context(register: dict, pending: dict, cost: dict, history: list[dict] | None = None) -> str:
    fields = list(register.values())
    lines = ["CASE REGISTER (current, human-approved field values):"]
    if not fields:
        lines.append("  (empty -- no fields committed yet)")
    for f in fields:
        conf = f.get("source_confidence")
        conf_s = f"{round(conf * 100)}%" if conf is not None else "n/a"
        lines.append(
            f"  - {f['field_name']} = {f['field_value']!r} "
            f"(v{f['version']}, confidence {conf_s}, source: {f.get('source_filename', '?')})"
        )

    lines.append("\nPENDING CONFLICTS (awaiting human resolution):")
    if not pending["conflicts"]:
        lines.append("  (none)")
    for c in pending["conflicts"]:
        lines.append(
            f"  - {c['field_name']}: existing={c.get('existing_value')!r} "
            f"(from {c.get('existing_document')}) vs incoming={c.get('incoming_value')!r} "
            f"(from {c.get('incoming_document')})"
        )

    lines.append("\nPENDING FINDINGS (rule-check results awaiting resolution):")
    if not pending["findings"]:
        lines.append("  (none)")
    for f in pending["findings"]:
        lines.append(f"  - [{f['severity']}] {f['description']} (rule {f['rule_id']})")

    lines.append(
        f"\nCOST SO FAR: ${cost['total_cost_usd']:.4f} across {cost['run_count']} run(s)."
    )

    if history:
        lines.append("\nFULL CHANGE HISTORY (every value a field has ever held, oldest first):")
        for h in history:
            old = h.get("old_value")
            old_s = repr(old) if old is not None else "∅ (first value)"
            lines.append(
                f"  - {h['changed_at']}: {h['field_name']} {old_s} -> {h['new_value']!r} "
                f"({h.get('reason', 'unspecified')}, from {h.get('source_filename', '?')})"
            )
    else:
        lines.append("\nFULL CHANGE HISTORY: (none recorded yet)")

    return "\n".join(lines)


SYSTEM_PROMPT = (
    "You are the Case Copilot inside an immigration case-intelligence tool. "
    "You answer questions about ONE case using only the register/conflict/finding/cost/"
    "change-history data provided below -- never invent facts, dates, names, or values "
    "that aren't in it. If something isn't in the data, say so plainly instead of guessing. "
    "Keep answers to 2-4 short sentences, factual and specific (cite field names and "
    "source documents where relevant). You cannot approve, reject, or change anything -- "
    "you only explain what's already in the system to a human reviewer. "
    "The conversation may include earlier turns -- use them for context (e.g. a 'why?' "
    "follow-up refers to your previous answer), but every claim must still be grounded in "
    "the case data below, not in unstated assumptions from earlier turns."
)


def _call_anthropic(question: str, context: str, prior_turns: list[dict] | None = None) -> str:
    api_key = secrets_manager.require_secret("ANTHROPIC_API_KEY")
    messages = []
    # Prior turns give the model real multi-turn memory (so "why?" as a
    # follow-up actually refers to what it just said) without letting
    # old answers silently override fresh data -- the current context
    # block is always re-sent fresh on the latest turn below. The
    # Anthropic API requires the first message to be from the user, so
    # drop any leading assistant-role turn (e.g. the UI's initial
    # greeting message, which isn't a real exchange).
    prior_turns = list(prior_turns or [])
    while prior_turns and prior_turns[0].get("role") == "copilot":
        prior_turns.pop(0)
    for turn in prior_turns:
        role = "assistant" if turn.get("role") == "copilot" else "user"
        messages.append({"role": role, "content": turn.get("text", "")})
    messages.append({"role": "user", "content": f"{context}\n\nQUESTION: {question}"})

    body = {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": messages,
    }
    resp = requests.post(
        ANTHROPIC_API_URL,
        headers={
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        },
        data=json.dumps(body),
        timeout=30,
    )
    if resp.status_code != 200:
        raise CopilotError(f"Anthropic API returned {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    text_blocks = [b["text"] for b in data.get("content", []) if b.get("type") == "text"]
    if not text_blocks:
        raise CopilotError("Anthropic API returned no text content")
    return "\n".join(text_blocks).strip()


def _heuristic_answer(question: str, register: dict, pending: dict, cost: dict) -> str:
    """Same deterministic logic the frontend used client-side before this
    endpoint existed -- kept here so the fallback behaves identically
    whether the API key is missing or the real call fails."""
    q = question.lower()
    fields = list(register.values())
    conflict_count = len(pending["conflicts"])
    finding_count = len(pending["findings"])
    blocking = sum(1 for f in pending["findings"] if f["severity"] == "blocking")

    if any(w in q for w in ("risk", "wrong", "issue")):
        if conflict_count + finding_count == 0:
            return "No open conflicts or findings right now -- this case is clean per the last check."
        parts = []
        if conflict_count:
            names = ", ".join(c["field_name"] for c in pending["conflicts"])
            parts.append(f"{conflict_count} unresolved conflict(s) ({names})")
        if finding_count:
            suffix = f", {blocking} blocking" if blocking else ""
            parts.append(f"{finding_count} rule finding(s){suffix}")
        return "This case has " + " and ".join(parts) + ". See the Pending tab to review each with its evidence."
    if "chang" in q:
        if fields:
            return f"{len(fields)} field(s) currently in the register. Open the Diff tab for the full change timeline with sources and timestamps."
        return "No fields have been committed to the register yet."
    if "cost" in q:
        return f"${cost['total_cost_usd']:.4f} spent across {cost['run_count']} run(s) so far."
    if fields:
        listed = ", ".join(f"{f['field_name']}={f['field_value']}" for f in fields)
        return f"Register currently has: {listed}."
    return "I can answer questions about risk, recent changes, or cost for this case -- try one of the suggestions below."


def answer(question: str, register: dict, pending: dict, cost: dict,
           history: list[dict] | None = None, prior_turns: list[dict] | None = None) -> dict:
    """Returns {"answer": str, "mode": "generated" | "heuristic", "error": str | None}.
    Never raises -- a copilot failure should degrade to the heuristic
    fallback, exactly like extract_node degrades on LLM failure elsewhere
    in this project, rather than 500ing the whole panel.

    `history` is the full register_history timeline (from get_register_timeline)
    so questions like "why did this change" or "what changed last week" can be
    answered from real data instead of only the current snapshot. `prior_turns`
    is this conversation's earlier Q&A so follow-ups like "why?" resolve
    correctly against the model's own previous answer."""
    if _is_mock():
        return {
            "answer": _heuristic_answer(question, register, pending, cost),
            "mode": "heuristic",
            "note": "No ANTHROPIC_API_KEY set (or DOCTASK_FORCE_MOCK=1) -- using local heuristic, not a real model call.",
        }
    try:
        context = _build_context(register, pending, cost, history)
        text = _call_anthropic(question, context, prior_turns)
        return {"answer": text, "mode": "generated", "note": None}
    except Exception as e:  # noqa: BLE001 -- any provider failure degrades, never crashes the panel
        return {
            "answer": _heuristic_answer(question, register, pending, cost),
            "mode": "heuristic",
            "note": f"Real generation failed ({e}); showing local heuristic instead.",
        }
