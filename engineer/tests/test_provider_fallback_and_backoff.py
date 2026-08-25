"""
Proves #9 (model/provider abstraction + fallback) and #10 (exponential
backoff) for real, offline -- fake HTTP doubles for both Anthropic and
OpenRouter, no network call, no live keys needed.
"""
import json
import time

import pytest

from app.graph.llm_client import LLMClient, LLMUnavailableError


class FakeResponse:
    def __init__(self, status_code, json_body=None, text=""):
        self.status_code = status_code
        self._json_body = json_body
        self.text = text

    def json(self):
        return self._json_body


class RoutingFakeSession:
    """Routes .post() by URL so a single fake session can stand in for
    both providers in one test -- Anthropic always fails, OpenRouter
    always succeeds (or vice versa, depending on the test)."""

    def __init__(self, anthropic_responses, openrouter_responses):
        self.anthropic_responses = list(anthropic_responses)
        self.openrouter_responses = list(openrouter_responses)
        self.calls = []

    def post(self, url, headers=None, data=None, timeout=None):
        self.calls.append(url)
        if "anthropic.com" in url:
            if not self.anthropic_responses:
                raise AssertionError("ran out of scripted Anthropic responses")
            return self.anthropic_responses.pop(0)
        if "openrouter.ai" in url:
            if not self.openrouter_responses:
                raise AssertionError("ran out of scripted OpenRouter responses")
            return self.openrouter_responses.pop(0)
        raise AssertionError(f"unexpected URL: {url}")


def _ok_classify(input_tokens=100, output_tokens=30):
    return FakeResponse(200, {
        "content": [{"type": "text", "text": json.dumps({"doc_type": "rfe_response", "confidence": 0.88})}],
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    })


def _ok_classify_openrouter(prompt_tokens=90, completion_tokens=25):
    return FakeResponse(200, {
        "choices": [{"message": {"content": json.dumps({"doc_type": "rfe_response", "confidence": 0.81})}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    })


def _down(status=500):
    return FakeResponse(status, text="service unavailable")


@pytest.fixture
def client_with_fallback(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fake")
    monkeypatch.delenv("DOCTASK_FORCE_MOCK", raising=False)
    monkeypatch.setenv("DOCTASK_RETRY_BASE_SECONDS", "0")  # keep test fast
    client = LLMClient()
    assert client.mock is False
    assert client.openrouter_key == "sk-or-fake"
    return client


def test_falls_back_to_openrouter_when_anthropic_is_fully_down(client_with_fallback):
    client = client_with_fallback
    # max_retries=2 -> 3 total Anthropic attempts, all fail, then fallback.
    client.session = RoutingFakeSession(
        anthropic_responses=[_down(), _down(), _down()],
        openrouter_responses=[_ok_classify_openrouter()],
    )
    doc_type, confidence = client.classify_document("An RFE response letter...")
    assert doc_type == "rfe_response"
    assert confidence == 0.81
    assert client.last_provider_used == "openrouter_fallback"
    assert client.last_call.real is True
    assert client.last_call.input_tokens == 90
    assert client.last_call.output_tokens == 25


def test_no_fallback_used_when_anthropic_succeeds(client_with_fallback):
    client = client_with_fallback
    client.session = RoutingFakeSession(
        anthropic_responses=[_ok_classify()],
        openrouter_responses=[],  # never touched
    )
    doc_type, confidence = client.classify_document("An RFE response letter...")
    assert doc_type == "rfe_response"
    assert client.last_provider_used == "anthropic"


def test_raises_when_both_providers_are_down(client_with_fallback):
    client = client_with_fallback
    client.session = RoutingFakeSession(
        anthropic_responses=[_down(), _down(), _down()],
        openrouter_responses=[_down()],
    )
    with pytest.raises(LLMUnavailableError, match="fallback provider also failed"):
        client.classify_document("An RFE response letter...")


def test_no_fallback_configured_raises_normally(monkeypatch):
    """With OPENROUTER_API_KEY unset (the default), behavior is unchanged
    from before this round -- no fallback attempted, same error shape."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("DOCTASK_FORCE_MOCK", raising=False)
    client = LLMClient()
    client.session = RoutingFakeSession(
        anthropic_responses=[_down(), _down(), _down()],
        openrouter_responses=[],
    )
    with pytest.raises(LLMUnavailableError, match="LLM call failed after 3 attempts"):
        client.classify_document("An RFE response letter...")


def test_exponential_backoff_delays_grow_between_retries(monkeypatch):
    """Proves the delay actually follows base * 2**attempt (capped at 30s)
    rather than the previous fixed time.sleep(0) -- by monkeypatching
    time.sleep to record delays instead of actually waiting."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("DOCTASK_FORCE_MOCK", raising=False)
    monkeypatch.setenv("DOCTASK_RETRY_BASE_SECONDS", "1")
    client = LLMClient()
    assert client.retry_base_seconds == 1.0

    recorded_delays = []
    monkeypatch.setattr(time, "sleep", lambda s: recorded_delays.append(s))

    client.session = RoutingFakeSession(
        anthropic_responses=[_down(), _down(), _down()],
        openrouter_responses=[],
    )
    with pytest.raises(LLMUnavailableError):
        client.classify_document("An RFE response letter...")

    # max_retries=2 -> attempts 0,1,2 -> sleeps happen after attempt 0 and
    # attempt 1 (not after the final attempt, which just raises).
    assert recorded_delays == [1.0, 2.0]


def test_backoff_delay_is_capped_at_30_seconds(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
    monkeypatch.delenv("DOCTASK_FORCE_MOCK", raising=False)
    monkeypatch.setenv("DOCTASK_RETRY_BASE_SECONDS", "100")
    client = LLMClient()
    assert client._backoff_delay(0) == 30.0
    assert client._backoff_delay(5) == 30.0


def test_zero_base_means_no_real_wait_default_behavior(monkeypatch):
    """Default (no DOCTASK_RETRY_BASE_SECONDS set) keeps the offline test
    suite fast, same as before this round."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
    monkeypatch.delenv("DOCTASK_RETRY_BASE_SECONDS", raising=False)
    monkeypatch.delenv("DOCTASK_FORCE_MOCK", raising=False)
    client = LLMClient()
    assert client.retry_base_seconds == 0.0
    assert client._backoff_delay(3) == 0.0
