"""Offline tests for discover.py and discovery/search_client.py.
All run against FakeSearchClient — no network, no API key needed."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from discovery.search_client import FakeSearchClient, SearchClientError, SearchResult
from discover import _parse_candidate, discover, merge_new, load_existing


def test_parse_candidate_valid():
    payload = json.dumps({
        "firm_name": "Test Firm LLC", "location": "X, YY", "practice_areas": ["H-1B"],
        "firm_size_estimate": "solo", "source_url": "https://example.invalid/x",
        "public_signal_raw": "paraphrased signal",
    })
    record = _parse_candidate(payload, None)
    assert record is not None
    assert record["contacted"] is False
    assert record["firm_name"] == "Test Firm LLC"
    assert record["source_url"] == "https://example.invalid/x"


def test_parse_candidate_no_match_returns_none():
    assert _parse_candidate('{"firm_name": null}', None) is None


def test_parse_candidate_malformed_json_skips_not_crashes():
    assert _parse_candidate("not json at all {{{", None) is None


def test_parse_candidate_missing_required_field_skips():
    payload = json.dumps({"firm_name": "X", "location": "Y"})  # missing practice_areas etc
    assert _parse_candidate(payload, None) is None


def test_parse_candidate_requires_a_source_url():
    payload = json.dumps({
        "firm_name": "X", "location": "Y", "practice_areas": ["Z"],
        "firm_size_estimate": "solo", "public_signal_raw": "sig",
    })
    assert _parse_candidate(payload, None) is None  # no source_url, no fallback -> reject


def test_parse_candidate_uses_citation_fallback_when_payload_has_no_url():
    payload = json.dumps({
        "firm_name": "X", "location": "Y", "practice_areas": ["Z"],
        "firm_size_estimate": "solo", "public_signal_raw": "sig",
    })
    record = _parse_candidate(payload, "https://example.invalid/from-citation")
    assert record is not None
    assert record["source_url"] == "https://example.invalid/from-citation"


def test_parse_candidate_strips_markdown_fences():
    payload = "```json\n" + json.dumps({
        "firm_name": "X", "location": "Y", "practice_areas": ["Z"],
        "firm_size_estimate": "solo", "source_url": "https://example.invalid/x",
        "public_signal_raw": "sig",
    }) + "\n```"
    record = _parse_candidate(payload, None)
    assert record is not None
    assert record["firm_name"] == "X"


def test_contacted_is_always_false_even_if_payload_tries_to_set_it():
    payload = json.dumps({
        "firm_name": "X", "location": "Y", "practice_areas": ["Z"],
        "firm_size_estimate": "solo", "source_url": "https://example.invalid/x",
        "public_signal_raw": "sig", "contacted": True,  # attacker/model tries to flip this
    })
    record = _parse_candidate(payload, None)
    assert record["contacted"] is False


def test_discover_end_to_end_with_fake_client():
    client = FakeSearchClient()
    candidates, errors = discover(client, ["query one", "query two"])
    assert errors == []
    assert len(candidates) == 2  # one per query, fake returns one result each
    assert all(c["contacted"] is False for c in candidates)


def test_discover_handles_search_client_error_as_skip_not_crash():
    class FlakyClient:
        def search(self, query):
            raise SearchClientError("simulated network failure")

    candidates, errors = discover(FlakyClient(), ["q1", "q2"])
    assert candidates == []
    assert len(errors) == 2


def test_discover_skips_malformed_results_gracefully():
    client = FakeSearchClient(mode="malformed")
    candidates, errors = discover(client, ["q1"])
    assert candidates == []
    assert errors == []  # malformed is a parse-skip, not a client error


def test_merge_new_dedupes_case_insensitively():
    existing = [{"firm_name": "Acme Immigration Law"}]
    candidates = [
        {"firm_name": "acme immigration law"},  # dup, different case
        {"firm_name": "Brand New Firm LLC"},
    ]
    merged, new = merge_new(existing, candidates)
    assert len(merged) == 2
    assert len(new) == 1
    assert new[0]["firm_name"] == "Brand New Firm LLC"


def test_merge_new_is_idempotent_on_repeat_runs():
    existing = [{"firm_name": "Acme Immigration Law"}]
    candidates = [{"firm_name": "Acme Immigration Law"}]
    merged, new = merge_new(existing, candidates)
    assert merged == existing
    assert new == []


def test_load_existing_missing_file_returns_empty_list(tmp_path):
    assert load_existing(tmp_path / "does_not_exist.json") == []


def test_load_existing_reads_real_file(tmp_path):
    p = tmp_path / "firms.json"
    p.write_text(json.dumps([{"firm_name": "X"}]))
    assert load_existing(p) == [{"firm_name": "X"}]


def test_real_client_from_env_falls_back_to_fake_without_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from discovery.search_client import RealAnthropicSearchClient
    client = RealAnthropicSearchClient.from_env()
    assert isinstance(client, FakeSearchClient)


def test_real_client_from_env_returns_real_when_key_present(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake-for-test")
    from discovery.search_client import RealAnthropicSearchClient
    client = RealAnthropicSearchClient.from_env()
    assert isinstance(client, RealAnthropicSearchClient)


def test_search_result_is_frozen_dataclass():
    r = SearchResult(query="q", text="t", citations=["u"])
    assert r.query == "q" and r.text == "t" and r.citations == ["u"]
