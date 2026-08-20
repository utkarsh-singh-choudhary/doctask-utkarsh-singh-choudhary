"""
Proves the real (non-mock) classify/extract path -- JSON parsing, field
grounding (verbatim-substring requirement), confidence pass-through, real
usage-based cost accounting, and retry/degradation on failure -- all
offline, using a fake requests.Session double, same pattern as
tests/test_real_superdocs_client.py. No network call, no API key needed.
"""
import json

import pytest

from app.graph.llm_client import LLMClient, LLMUnavailableError


class FakeResponse:
    def __init__(self, status_code, json_body=None, text=""):
        self.status_code = status_code
        self._json_body = json_body
        self.text = text

    def json(self):
        return self._json_body


class FakeAnthropicSession:
    """Queue of canned responses, one per call to .post(), so a test can
    script exactly what the model 'said' without a live key."""
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, headers=None, data=None, timeout=None):
        self.calls.append({"url": url, "body": json.loads(data)})
        if not self.responses:
            raise AssertionError("FakeAnthropicSession ran out of scripted responses")
        return self.responses.pop(0)


def _anthropic_ok(text_payload: dict, input_tokens=120, output_tokens=40):
    return FakeResponse(200, {
        "content": [{"type": "text", "text": json.dumps(text_payload)}],
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    })


@pytest.fixture(autouse=True)
def _fake_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake-for-offline-test")
    monkeypatch.delenv("DOCTASK_FORCE_MOCK", raising=False)


@pytest.fixture
def real_client(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake-for-offline-test")
    monkeypatch.delenv("DOCTASK_FORCE_MOCK", raising=False)
    client = LLMClient()
    assert client.mock is False
    return client


def test_real_classify_document_parses_json_and_reports_real_usage(real_client):
    real_client.session = FakeAnthropicSession([
        _anthropic_ok({"doc_type": "rfe_notice", "confidence": 0.88}, input_tokens=200, output_tokens=15),
    ])
    doc_type, confidence = real_client.classify_document("Request for Evidence regarding Form I-140...")
    assert doc_type == "rfe_notice"
    assert confidence == 0.88
    assert real_client.last_call.real is True
    assert real_client.last_call.input_tokens == 200
    assert real_client.last_call.output_tokens == 15
    # Real-mode pricing must actually differ from mock pricing, or "real
    # cost tracking" would just be theater.
    assert real_client.last_call.cost_usd == round(200 * 0.000003 + 15 * 0.000015, 6)


def test_real_classify_rejects_unlisted_doc_type():
    client = LLMClient()
    client.mock = False
    client.session = FakeAnthropicSession([
        _anthropic_ok({"doc_type": "totally_made_up_type", "confidence": 0.9}),
    ])
    doc_type, _ = client.classify_document("some text")
    assert doc_type == "unknown"  # never trust a doc_type outside the allowed set


def test_real_extract_grounds_facts_to_exact_source_span(real_client):
    text = "Employer: Acme Analytics Inc. Annual Salary: $135,000 per year."
    real_client.session = FakeAnthropicSession([
        _anthropic_ok({"facts": [
            {"field_name": "employer_name", "field_value": "Acme Analytics Inc", "confidence": 0.95},
            {"field_name": "annual_salary", "field_value": "135,000", "confidence": 0.9},
        ]}),
    ])
    facts = real_client.extract_facts(text, document_id="doc-1")
    by_field = {f["field_name"]: f for f in facts}
    assert by_field["employer_name"]["field_value"] == "Acme Analytics Inc"
    assert text[by_field["employer_name"]["char_start"]:by_field["employer_name"]["char_end"]] == "Acme Analytics Inc"
    assert text[by_field["annual_salary"]["char_start"]:by_field["annual_salary"]["char_end"]] == "135,000"


def test_real_extract_drops_ungrounded_fact_instead_of_fabricating_a_span():
    """If the model returns a field_value that isn't actually a verbatim
    substring of the document (e.g. it paraphrased or hallucinated), the
    fact must be dropped -- not committed with a fake or nearest-guess
    span. This is the grounding requirement made real, not just a claim
    in the README."""
    client = LLMClient()
    client.mock = False
    text = "Employer: Acme Analytics Inc."
    client.session = FakeAnthropicSession([
        _anthropic_ok({"facts": [
            {"field_name": "employer_name", "field_value": "Acme Analytics Incorporated", "confidence": 0.9},
            {"field_name": "priority_date", "field_value": "not present anywhere", "confidence": 0.5},
        ]}),
    ])
    facts = client.extract_facts(text, document_id="doc-2")
    assert facts == []  # neither value is a real substring of the source


def test_real_extract_ignores_fields_outside_the_known_schema():
    client = LLMClient()
    client.mock = False
    text = "Employer: Acme Analytics Inc."
    client.session = FakeAnthropicSession([
        _anthropic_ok({"facts": [
            {"field_name": "legal_hold", "field_value": "Acme Analytics Inc", "confidence": 0.99},
        ]}),
    ])
    facts = client.extract_facts(text, document_id="doc-3")
    assert facts == []  # closed schema -- same protection the Task 2 build already proved


def test_real_call_strips_markdown_fences_if_model_adds_them_anyway():
    client = LLMClient()
    client.mock = False
    fenced = "```json\n" + json.dumps({"doc_type": "unknown", "confidence": 0.4}) + "\n```"
    client.session = FakeAnthropicSession([
        FakeResponse(200, {"content": [{"type": "text", "text": fenced}], "usage": {"input_tokens": 10, "output_tokens": 5}}),
    ])
    doc_type, confidence = client.classify_document("ambiguous text")
    assert doc_type == "unknown"
    assert confidence == 0.4


def test_real_call_failure_retries_then_degrades_honestly():
    """A real API failure (non-200) must flow through the exact same
    retry -> LLMUnavailableError path the mock/regex path already relies
    on, so extract_node's existing degrade-gracefully handling covers the
    real path too, with no separate failure-handling code needed."""
    client = LLMClient()
    client.mock = False
    client.session = FakeAnthropicSession([
        FakeResponse(500, text="internal error"),
        FakeResponse(429, text="rate limited"),
        FakeResponse(500, text="internal error again"),
    ])
    with pytest.raises(LLMUnavailableError):
        client.classify_document("some text")


def test_real_call_recovers_after_one_transient_failure():
    client = LLMClient()
    client.mock = False
    client.session = FakeAnthropicSession([
        FakeResponse(503, text="temporarily unavailable"),
        _anthropic_ok({"doc_type": "support_letter", "confidence": 0.7}),
    ])
    doc_type, confidence = client.classify_document("In support of the petition...")
    assert doc_type == "support_letter"
    assert confidence == 0.7


def test_real_extract_facts_with_agreement_uses_real_pricing_for_both_calls():
    """Dual-run confidence calibration (existing feature) must still work
    over the real path and report combined real-mode cost for both calls,
    not silently fall back to mock pricing."""
    client = LLMClient()
    client.mock = False
    text = "Employer: Acme Analytics Inc.  Job Title: Data Engineer."
    client.session = FakeAnthropicSession([
        _anthropic_ok({"facts": [
            {"field_name": "employer_name", "field_value": "Acme Analytics Inc", "confidence": 0.9},
            {"field_name": "job_title", "field_value": "Data Engineer", "confidence": 0.85},
        ]}, input_tokens=100, output_tokens=30),
        _anthropic_ok({"facts": [
            {"field_name": "employer_name", "field_value": "Acme Analytics Inc", "confidence": 0.9},
            {"field_name": "job_title", "field_value": "Data Engineer", "confidence": 0.85},
        ]}, input_tokens=100, output_tokens=30),
    ])
    facts = client.extract_facts_with_agreement(text, document_id="doc-4")
    by_field = {f["field_name"]: f for f in facts}
    assert by_field["employer_name"]["calibration"] == "dual_run_agree"
    assert client.last_call.real is True
    assert client.last_call.input_tokens == 200  # both real calls summed
    assert client.last_call.cost_usd == round(200 * 0.000003 + 60 * 0.000015, 6)
