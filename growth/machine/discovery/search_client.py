"""
search_client.py — the network boundary for live discovery.

WHY THIS FILE EXISTS
`discover.py` needs to search the public web at runtime to find real
solo/boutique immigration law firms. That's a genuinely different
capability from `outbound_machine.py`'s "send" boundary, and it's kept
in its own module for the same reason the Box/SuperDocs task kept
send-capable and read-only clients apart: so the safety-relevant
boundary (never send) is easy to audit independently of the
read-only boundary (may fetch public web content).

Nothing in this file, or in discover.py, ever contacts a firm. It only
ever calls Anthropic's Messages API (to use Claude's own web_search
tool) to find and read public information. See PROGRESS.md for the
honest status of live verification in the submission sandbox.

INTERFACE
SearchClient is the abstraction outbound-facing code depends on.
Two implementations:
  - RealAnthropicSearchClient: makes a real network call to
    api.anthropic.com, using the web_search tool, and returns the
    text + citations Claude's search produced.
  - FakeSearchClient: canned, deterministic responses for offline
    tests and for anyone running this without an API key.

RealAnthropicSearchClient.from_env() returns a Real client if
ANTHROPIC_API_KEY is set in the environment, otherwise falls back to
Fake automatically -- same pattern as RealBoxClient/RealSuperDocsClient
used elsewhere in this submission set.
"""

from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class SearchResult:
    """One piece of text Claude's web search produced for a query, with
    whatever source citations came back attached. `citations` is a list
    of source URLs (strings) — may be empty if the model answered from
    a page without a clean per-sentence citation."""

    query: str
    text: str
    citations: list[str]


class SearchClient(ABC):
    @abstractmethod
    def search(self, query: str) -> list[SearchResult]:
        """Run one query, return whatever result blocks came back."""
        raise NotImplementedError


class SearchClientError(Exception):
    """Raised when a real search call fails (network, auth, malformed
    response). Callers should catch this and degrade gracefully — a
    failed discovery query is not a reason to crash the whole run."""


class RealAnthropicSearchClient(SearchClient):
    """Calls the real Anthropic Messages API with the web_search tool.
    Makes an actual outbound HTTPS request to api.anthropic.com --
    this is the one place in the whole submission that talks to the
    live internet, and it only ever reads."""

    API_URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, api_key: str, model: str = "claude-sonnet-4-6", timeout_s: int = 60):
        self._api_key = api_key
        self._model = model
        self._timeout_s = timeout_s

    @classmethod
    def from_env(cls) -> "SearchClient":
        """Real client if ANTHROPIC_API_KEY is set, Fake otherwise --
        so discover.py always runs, with or without a key."""
        key = os.environ.get("ANTHROPIC_API_KEY")
        if key:
            return cls(api_key=key)
        return FakeSearchClient()

    def search(self, query: str) -> list[SearchResult]:
        import requests  # imported lazily so offline/test paths never need it installed

        prompt = (
            "Use web search to find one real, currently-operating solo or "
            "boutique U.S. immigration law firm matching this description: "
            f"{query}\n\n"
            "Reply with ONLY a JSON object (no prose, no markdown fences) "
            'shaped exactly like: {"firm_name": "...", "location": "...", '
            '"practice_areas": ["..."], "firm_size_estimate": "solo|boutique|unknown", '
            '"source_url": "https://...", "public_signal_raw": "one paraphrased '
            'sentence, in your own words, describing a specific public sign of '
            'manual document/editing pain -- never a verbatim quote"}. '
            "If you cannot find a real firm matching this, reply with exactly: "
            '{"firm_name": null}'
        )

        try:
            resp = requests.post(
                self.API_URL,
                headers={
                    "x-api-key": self._api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": self._model,
                    "max_tokens": 1024,
                    "messages": [{"role": "user", "content": prompt}],
                    "tools": [{"type": "web_search_20250305", "name": "web_search"}],
                },
                timeout=self._timeout_s,
            )
            resp.raise_for_status()
        except Exception as e:  # noqa: BLE001 - network call, any failure degrades gracefully
            raise SearchClientError(f"search request failed for {query!r}: {e}") from e

        data = resp.json()
        results: list[SearchResult] = []
        for block in data.get("content", []):
            if block.get("type") == "text":
                citations = []
                for c in block.get("citations", []) or []:
                    url = c.get("url")
                    if url:
                        citations.append(url)
                results.append(SearchResult(query=query, text=block.get("text", ""), citations=citations))
        return results


class FakeSearchClient(SearchClient):
    """Deterministic, offline. Used by the test suite and by anyone
    running discover.py without an ANTHROPIC_API_KEY. Returns a small,
    fixed set of canned (clearly-fake, never-real) leads so the
    discovery pipeline's parsing/validation logic can be tested without
    a network call or an API key.

    IMPORTANT for anyone using this to demonstrate run_growth_machine.py
    "twice, on fresh batches" offline: a single canned firm reused for
    every query would make every run identical, which defeats the whole
    point of a fresh-batch check. So each of discover.py's DEFAULT_QUERIES
    is mapped to its own distinct (still clearly-fake) fixture firm below.
    Two runs over disjoint query slices therefore produce two genuinely
    non-overlapping candidate sets even fully offline -- see
    run_growth_machine.py's --queries-start flag."""

    _BY_QUERY: dict[str, dict] = {
        "solo immigration attorney blog post about RFE or NOID response burden": {
            "firm_name": "Fixture Firm A — RFE Rework (fake, offline test double)",
            "location": "Test City, ZZ",
            "practice_areas": ["Family-based immigration"],
            "firm_size_estimate": "solo",
            "source_url": "https://example.invalid/fixture-firm-a",
            "public_signal_raw": "Fixture record for offline testing, not a real firm.",
        },
        "boutique immigration law firm LinkedIn post about manual support letter drafting": {
            "firm_name": "Fixture Firm B — Manual Drafting (fake, offline test double)",
            "location": "Test City, ZZ",
            "practice_areas": ["H-1B"],
            "firm_size_estimate": "boutique",
            "source_url": "https://example.invalid/fixture-firm-b",
            "public_signal_raw": "Fixture record for offline testing, not a real firm.",
        },
        "small immigration law firm website mentioning custom-written case briefs or templates": {
            "firm_name": "Fixture Firm C — Custom Briefs (fake, offline test double)",
            "location": "Test City, ZZ",
            "practice_areas": ["Asylum"],
            "firm_size_estimate": "solo",
            "source_url": "https://example.invalid/fixture-firm-c",
            "public_signal_raw": "Fixture record for offline testing, not a real firm.",
        },
        "immigration paralegal complaining about late-night document prep on social media": {
            "firm_name": "Fixture Firm D — Late-Night Prep (fake, offline test double)",
            "location": "Test City, ZZ",
            "practice_areas": ["Adjustment of status"],
            "firm_size_estimate": "boutique",
            "source_url": "https://example.invalid/fixture-firm-d",
            "public_signal_raw": "Fixture record for offline testing, not a real firm.",
        },
        "solo practice immigration lawyer AILA directory high case volume small firm": {
            "firm_name": "Fixture Firm E — High Volume Solo (fake, offline test double)",
            "location": "Test City, ZZ",
            "practice_areas": ["Waivers"],
            "firm_size_estimate": "solo",
            "source_url": "https://example.invalid/fixture-firm-e",
            "public_signal_raw": "Fixture record for offline testing, not a real firm.",
        },
    }
    _DEFAULT = {
        "firm_name": "Fixture Immigration Law (fake — offline test double)",
        "location": "Test City, ZZ",
        "practice_areas": ["H-1B"],
        "firm_size_estimate": "boutique",
        "source_url": "https://example.invalid/fixture-firm",
        "public_signal_raw": "Fixture record for offline testing, not a real firm.",
    }
    _MALFORMED = {"not_json": "this triggers the parser's error path in tests"}

    def __init__(self, mode: str = "default"):
        self._mode = mode

    def search(self, query: str) -> list[SearchResult]:
        if self._mode == "malformed":
            payload = self._MALFORMED
        else:
            # Unrecognized queries (e.g. ad-hoc queries passed in tests) fall
            # back to the single generic fixture; DEFAULT_QUERIES entries get
            # their own distinct fixture so offline runs can produce disjoint
            # "fresh batches" across different query slices.
            payload = self._BY_QUERY.get(query, self._DEFAULT)
        return [SearchResult(query=query, text=json.dumps(payload), citations=[payload.get("source_url", "")] if "source_url" in payload else [])]
