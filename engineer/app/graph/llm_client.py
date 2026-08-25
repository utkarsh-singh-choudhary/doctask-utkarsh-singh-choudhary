"""
Thin wrapper around the model provider. In MOCK mode (default when
ANTHROPIC_API_KEY is unset, and always in tests) it returns deterministic
canned outputs so the whole graph -- including retries and escalation --
is exercisable with zero API spend and zero network calls.

This is what makes `pytest` runnable by a stranger with no key, per
the task's "real tests that run without a live key" requirement.

Every call also returns a usage record (input/output token estimate +
cost) even in mock mode, using a fixed per-mode price table, so cost
tracking (behavior #10) is exercisable offline too -- the numbers are
approximate placeholders in mock mode, clearly labeled as such, and
swapped for the real Anthropic usage block once ANTHROPIC_API_KEY is set.
"""
from __future__ import annotations

import json
import os
import re
import time

import requests

from app import secrets_manager


class LLMUnavailableError(RuntimeError):
    """Raised after retries are exhausted for a single LLM call. Callers
    (graph nodes) are expected to catch this and degrade gracefully --
    never let it propagate up and kill the whole run."""


DOC_TYPE_KEYWORDS = {
    "rfe_response": ["response to request for evidence", "rfe response"],
    "rfe_notice": ["request for evidence", "notice of intent"],
    "support_letter": ["letter of support", "in support of the petition"],
    "petition_letter": ["form i-140", "form i-130", "petition for"],
    "employment_verification": ["employment verification", "salary of", "job title", "annual salary", "employer:"],
}

FIELD_PATTERNS = {
    "beneficiary_name": r"(?i:beneficiary)[:\s]+([A-Z][a-zA-Z\-']*(?: [A-Z][a-zA-Z\-']*){0,4})(?=[.,\n]|$)",
    "priority_date": r"(?i:priority date)[:\s]+([A-Za-z0-9,\- ]+?)(?=[.\n]|$)",
    "job_title": r"(?i:job title)[:\s]+([A-Za-z0-9,\-/ ]+?)(?=[.\n]|$)",
    "annual_salary": r"(?i:annual salary|salary)[:\s]+\$?([0-9,]+)",
    "employer_name": r"(?i:employer)[:\s]+([A-Z][a-zA-Z0-9&\-]*(?: [A-Z0-9][a-zA-Z0-9&\-]*){0,5})(?=[.,\n]|$)",
}

# USD per token, Claude Haiku-class pricing order of magnitude -- placeholder
# for mock mode, replaced by real usage.input_tokens/output_tokens * actual
# model price once a live key is used. Kept as module constants so the
# write-up can point at exactly where "what it cost" numbers come from.
MOCK_PRICE_PER_INPUT_TOKEN = 0.0000008
MOCK_PRICE_PER_OUTPUT_TOKEN = 0.000004

# Real-mode pricing, applied only when a live Anthropic response's own
# usage.input_tokens/output_tokens are available (see LLMCallResult.real).
# This is Anthropic's published list price for the model used below
# (see MODEL) as of this project's last pricing check -- an honest
# approximation, not a live-fetched rate, and clearly separated from the
# mock-mode placeholder above so cost figures are never silently mixed.
REAL_PRICE_PER_INPUT_TOKEN = 0.000003
REAL_PRICE_PER_OUTPUT_TOKEN = 0.000015

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
MODEL = "claude-sonnet-5"


def _perturb_for_agreement_check(text: str) -> str:
    """A real (if simple) input variant used for dual-run confidence
    calibration -- not a no-op copy. Collapses repeated horizontal
    whitespace and straightens curly quotes/dashes to their ASCII
    equivalents, since those are exactly the kinds of surface variation
    a naive regex extractor is fragile to."""
    perturbed = re.sub(r"[ \t]+", " ", text)
    perturbed = perturbed.replace("\u2019", "'").replace("\u2018", "'")
    perturbed = perturbed.replace("\u201c", '"').replace("\u201d", '"')
    perturbed = perturbed.replace("\u2013", "-").replace("\u2014", "-")
    return perturbed


def _estimate_tokens(text: str) -> int:
    # ~4 chars/token, the usual rough estimate -- fine for a mock-mode
    # cost placeholder, not used once real usage blocks are available.
    return max(1, len(text) // 4)


class LLMCallResult:
    def __init__(self, input_tokens: int, output_tokens: int, latency_s: float, real: bool = False):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.latency_s = latency_s
        self.real = real
        price_in = REAL_PRICE_PER_INPUT_TOKEN if real else MOCK_PRICE_PER_INPUT_TOKEN
        price_out = REAL_PRICE_PER_OUTPUT_TOKEN if real else MOCK_PRICE_PER_OUTPUT_TOKEN
        self.cost_usd = round(input_tokens * price_in + output_tokens * price_out, 6)


class LLMClient:
    def __init__(self):
        self.mock = secrets_manager.get_secret("ANTHROPIC_API_KEY") is None or os.environ.get("DOCTASK_FORCE_MOCK") == "1"
        self.last_call: LLMCallResult | None = None
        # Injectable for tests: a fake requests.Session double lets the
        # real-API JSON parsing/grounding logic be exercised offline
        # without a live key or network call, same pattern already used
        # for RealSuperDocsClient/RealBoxClient in the Task 2 build.
        self.session = requests
        # Test/demo hook only: when set, the next N calls raise instead of
        # succeeding, so failure-handling paths are exercisable
        # deterministically rather than hoping a real outage happens
        # during a demo. Never set outside tests/scripts.
        self._force_failures_remaining = 0
        self.max_retries = 2
        # #10: exponential backoff base, in seconds. Zero by default so the
        # offline/mock test suite stays fast (retry logic is exercised via
        # force_failures(), not by actually waiting) -- set
        # DOCTASK_RETRY_BASE_SECONDS to a real value (e.g. "1") for a live
        # deployment so a transient provider outage backs off instead of
        # hammering it. Delay per attempt is base * 2**attempt, capped at 30s.
        self.retry_base_seconds = float(os.environ.get("DOCTASK_RETRY_BASE_SECONDS", "0"))
        # #9: model/provider abstraction + fallback. Primary is Anthropic.
        # If OPENROUTER_API_KEY is set, a second, independent provider is
        # tried after the primary's retries are exhausted -- a real
        # different vendor/model, not a repeat of the same call. Fully
        # optional: with neither key set (mock mode, all tests) this is a
        # no-op and behavior is unchanged.
        self.openrouter_key = secrets_manager.get_secret("OPENROUTER_API_KEY")
        self.openrouter_model = os.environ.get("OPENROUTER_MODEL", "anthropic/claude-3.5-haiku")
        self.last_provider_used: str | None = None

    def force_failures(self, count: int) -> None:
        self._force_failures_remaining = count

    def _maybe_raise_forced_failure(self):
        if self._force_failures_remaining > 0:
            self._force_failures_remaining -= 1
            raise LLMUnavailableError("simulated provider failure (forced for testing)")

    def _backoff_delay(self, attempt: int) -> float:
        if self.retry_base_seconds <= 0:
            return 0.0
        return min(self.retry_base_seconds * (2 ** attempt), 30.0)

    def _with_retry(self, fn, *args, fallback_fn=None):
        """Retries fn with exponential backoff. If fallback_fn is given and
        every primary attempt fails, tries fallback_fn once before giving
        up -- this is the #9 provider-fallback path (e.g. Anthropic down ->
        OpenRouter). fallback_fn failures are not themselves retried with
        backoff; a fallback that also fails means both providers are down,
        which should surface as LLMUnavailableError immediately."""
        last_error = None
        for attempt in range(self.max_retries + 1):
            try:
                self._maybe_raise_forced_failure()
                result = fn(*args)
                self.last_provider_used = "anthropic"
                return result
            except Exception as e:  # noqa: BLE001 -- deliberately broad: any
                # provider failure (timeout, rate limit, malformed response,
                # network error) should be caught here and retried, not
                # let through to crash the graph node.
                last_error = e
                if attempt < self.max_retries:
                    time.sleep(self._backoff_delay(attempt))
                    continue
        if fallback_fn is not None:
            try:
                result = fallback_fn(*args)
                self.last_provider_used = "openrouter_fallback"
                return result
            except Exception as fallback_error:  # noqa: BLE001
                raise LLMUnavailableError(
                    f"LLM call failed after {self.max_retries + 1} attempts on primary "
                    f"({last_error}) and fallback provider also failed: {fallback_error}"
                ) from fallback_error
        raise LLMUnavailableError(f"LLM call failed after {self.max_retries + 1} attempts: {last_error}")

    def _record(self, input_text: str, output_text: str, latency_s: float) -> LLMCallResult:
        result = LLMCallResult(
            input_tokens=_estimate_tokens(input_text),
            output_tokens=_estimate_tokens(output_text),
            latency_s=latency_s,
        )
        self.last_call = result
        return result

    def _record_real(self, usage: dict, latency_s: float) -> LLMCallResult:
        # Real usage numbers straight from the Anthropic response -- not
        # the ~4-chars/token estimate _record() uses for mock mode.
        result = LLMCallResult(
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            latency_s=latency_s,
            real=True,
        )
        self.last_call = result
        return result

    def _call_anthropic_json(self, system_prompt: str, user_content: str) -> tuple[dict, dict]:
        """POSTs a single-turn message to the real Anthropic API asking for
        JSON-only output, and returns (parsed_json, usage). Raises on any
        non-200 response, malformed body, or non-JSON reply -- callers run
        this through _with_retry so a transient failure degrades exactly
        like the mock path already does (retry -> escalate), rather than
        needing a second failure-handling code path."""
        api_key = secrets_manager.require_secret("ANTHROPIC_API_KEY")
        body = {
            "model": MODEL,
            "max_tokens": 1024,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_content}],
        }
        resp = self.session.post(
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
            raise LLMUnavailableError(f"Anthropic API returned {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        text_blocks = [b["text"] for b in data.get("content", []) if b.get("type") == "text"]
        if not text_blocks:
            raise LLMUnavailableError("Anthropic API returned no text content")
        raw = "\n".join(text_blocks).strip()
        # Models sometimes wrap JSON in ```json fences despite instructions
        # not to -- strip those defensively rather than failing the run.
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as e:
            raise LLMUnavailableError(f"Anthropic API returned non-JSON content: {raw[:200]}") from e
        return parsed, data.get("usage", {})

    def _call_openrouter_json(self, system_prompt: str, user_content: str) -> tuple[dict, dict]:
        """Fallback provider (#9): same JSON-only-output contract as
        _call_anthropic_json, against a genuinely different vendor
        (OpenRouter, which itself can route to any of several underlying
        models) rather than a second call to the same Anthropic endpoint.
        Only invoked when OPENROUTER_API_KEY is set AND the primary
        provider's retries are already exhausted -- see _with_retry."""
        if not self.openrouter_key:
            raise LLMUnavailableError("no fallback provider configured (OPENROUTER_API_KEY unset)")
        body = {
            "model": self.openrouter_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        resp = self.session.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {self.openrouter_key}",
                "content-type": "application/json",
            },
            data=json.dumps(body),
            timeout=30,
        )
        if resp.status_code != 200:
            raise LLMUnavailableError(f"OpenRouter fallback returned {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        choices = data.get("choices", [])
        if not choices:
            raise LLMUnavailableError("OpenRouter fallback returned no choices")
        raw = choices[0].get("message", {}).get("content", "").strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as e:
            raise LLMUnavailableError(f"OpenRouter fallback returned non-JSON content: {raw[:200]}") from e
        usage = data.get("usage", {})
        # OpenRouter's usage field uses prompt_tokens/completion_tokens,
        # not Anthropic's input_tokens/output_tokens -- normalize so
        # _record_real() works unmodified for either provider.
        normalized_usage = {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        }
        return parsed, normalized_usage

    def _real_classify_document(self, text: str) -> tuple[str, float]:
        allowed = ", ".join(DOC_TYPE_KEYWORDS.keys()) + ", unknown"
        system = (
            "You classify immigration-case documents. Respond with ONLY a JSON object "
            f'of the exact shape {{"doc_type": "<one of: {allowed}>", "confidence": <0-1 float>}}. '
            "No prose, no markdown fences. If the document doesn't clearly match one of the "
            "listed types, use \"unknown\" with a low confidence rather than guessing."
        )
        start = time.monotonic()
        parsed, usage = self._call_anthropic_json(system, text[:8000])
        self._record_real(usage, time.monotonic() - start)
        doc_type = parsed.get("doc_type", "unknown")
        if doc_type not in DOC_TYPE_KEYWORDS and doc_type != "unknown":
            doc_type = "unknown"
        confidence = float(parsed.get("confidence", 0.5))
        return doc_type, max(0.0, min(1.0, confidence))

    def _real_extract_facts(self, text: str, document_id: str) -> list[dict]:
        fields = ", ".join(FIELD_PATTERNS.keys())
        system = (
            "You extract structured facts from an immigration-case document. "
            f"Only extract these fields if explicitly present in the text: {fields}. "
            "Respond with ONLY a JSON object of the exact shape "
            '{"facts": [{"field_name": "...", "field_value": "...", "confidence": <0-1 float>}]}. '
            "field_value MUST be an exact, verbatim substring copied from the document text -- "
            "never paraphrased, reformatted, or normalized -- since it is used to locate the "
            "source span for provenance. Omit any field that isn't clearly stated. No prose, "
            "no markdown fences."
        )
        start = time.monotonic()
        parsed, usage = self._call_anthropic_json(system, text[:8000])
        self._record_real(usage, time.monotonic() - start)
        facts = []
        for f in parsed.get("facts", []):
            field_name = f.get("field_name")
            field_value = f.get("field_value")
            if field_name not in FIELD_PATTERNS or not field_value:
                continue
            # Grounding requirement (behavior #7 / the brief's "every claim
            # traceable to source"): a fact whose exact value can't be
            # located verbatim in the source text is not committed with a
            # fabricated span -- it's dropped rather than guessed at, same
            # as the honest-zero-findings principle used elsewhere in this
            # project. A case-insensitive fallback covers the model
            # normalizing case without changing the substance of the value.
            idx = text.find(field_value)
            if idx == -1:
                idx = text.lower().find(field_value.lower())
            if idx == -1:
                continue
            facts.append({
                "document_id": document_id,
                "field_name": field_name,
                "field_value": field_value,
                "char_start": idx,
                "char_end": idx + len(field_value),
                "confidence": max(0.0, min(1.0, float(f.get("confidence", 0.7)))),
            })
        return facts

    def classify_document(self, text: str) -> tuple[str, float]:
        if not self.mock:
            return self._with_retry(
                self._real_classify_document, text,
                fallback_fn=self._real_classify_document_via_openrouter,
            )

        def _do():
            start = time.monotonic()
            lowered = text.lower()
            doc_type, confidence = "unknown", 0.35
            for dt, keywords in DOC_TYPE_KEYWORDS.items():
                if any(k in lowered for k in keywords):
                    doc_type, confidence = dt, 0.92
                    break
            self._record(text, doc_type, time.monotonic() - start)
            return doc_type, confidence

        return self._with_retry(_do)

    def _real_classify_document_via_openrouter(self, text: str) -> tuple[str, float]:
        """Same prompt/parsing contract as _real_classify_document, routed
        through the fallback provider. Only reached once Anthropic's own
        retries are exhausted -- see _with_retry."""
        allowed = ", ".join(DOC_TYPE_KEYWORDS.keys()) + ", unknown"
        system = (
            "You classify immigration-case documents. Respond with ONLY a JSON object "
            f'of the exact shape {{"doc_type": "<one of: {allowed}>", "confidence": <0-1 float>}}. '
            "No prose, no markdown fences."
        )
        start = time.monotonic()
        parsed, usage = self._call_openrouter_json(system, text[:8000])
        self._record_real(usage, time.monotonic() - start)
        doc_type = parsed.get("doc_type", "unknown")
        if doc_type not in DOC_TYPE_KEYWORDS and doc_type != "unknown":
            doc_type = "unknown"
        return doc_type, max(0.0, min(1.0, float(parsed.get("confidence", 0.5))))

    def _real_extract_facts_via_openrouter(self, text: str, document_id: str) -> list[dict]:
        fields = ", ".join(FIELD_PATTERNS.keys())
        system = (
            "You extract structured facts from an immigration-case document. "
            f"Only extract these fields if explicitly present in the text: {fields}. "
            "Respond with ONLY a JSON object of the exact shape "
            '{"facts": [{"field_name": "...", "field_value": "...", "confidence": <0-1 float>}]}. '
            "field_value MUST be an exact, verbatim substring copied from the document text. "
            "No prose, no markdown fences."
        )
        start = time.monotonic()
        parsed, usage = self._call_openrouter_json(system, text[:8000])
        self._record_real(usage, time.monotonic() - start)
        facts = []
        for f in parsed.get("facts", []):
            field_name = f.get("field_name")
            field_value = f.get("field_value")
            if field_name not in FIELD_PATTERNS or not field_value:
                continue
            idx = text.find(field_value)
            if idx == -1:
                idx = text.lower().find(field_value.lower())
            if idx == -1:
                continue
            facts.append({
                "document_id": document_id,
                "field_name": field_name,
                "field_value": field_value,
                "char_start": idx,
                "char_end": idx + len(field_value),
                "confidence": max(0.0, min(1.0, float(f.get("confidence", 0.7)))),
            })
        return facts

    def extract_facts_with_agreement(self, text: str, document_id: str) -> list[dict]:
        """
        Real confidence calibration instead of a static per-field constant.
        Runs extraction twice -- once on the raw text, once on a lightly
        perturbed variant (collapsed whitespace, straightened smart quotes/
        dashes) -- and only trusts a field fully if both passes agree on
        its value. This isn't ground-truth calibration (no labeled data
        exists to check against), but it's an honest, real signal: it
        directly targets the exact failure mode this project has already
        hit twice (regex extraction fragile to formatting variation), so a
        field that only survives one phrasing of the same text gets a
        visibly lower confidence and a `calibration` note instead of being
        reported at the same 0.9 as a field that's robust to it.
        If there's nothing to perturb (no whitespace/quote variation in
        the text), the second pass would be identical by construction, so
        this returns the primary pass unchanged rather than faking a
        second independent signal.
        """
        primary = self.extract_facts(text, document_id)
        primary_call = self.last_call
        perturbed_text = _perturb_for_agreement_check(text)
        if perturbed_text == text:
            return primary
        secondary = self.extract_facts(perturbed_text, document_id)
        secondary_call = self.last_call
        secondary_by_field = {f["field_name"]: f["field_value"] for f in secondary}

        calibrated = []
        for fact in primary:
            fact = dict(fact)
            agree = secondary_by_field.get(fact["field_name"]) == fact["field_value"]
            if agree:
                fact["confidence"] = round(min(0.97, fact["confidence"] + 0.05), 2)
                fact["calibration"] = "dual_run_agree"
            else:
                fact["confidence"] = round(fact["confidence"] * 0.5, 2)
                fact["calibration"] = "dual_run_disagree"
            calibrated.append(fact)

        # Both LLM calls actually happened -- report their combined cost
        # rather than silently keeping only the last call's numbers,
        # since callers (extract_node) read self.last_call for cost/token
        # accounting immediately after this returns.
        self.last_call = LLMCallResult(
            input_tokens=primary_call.input_tokens + secondary_call.input_tokens,
            output_tokens=primary_call.output_tokens + secondary_call.output_tokens,
            latency_s=primary_call.latency_s + secondary_call.latency_s,
            real=primary_call.real,
        )
        return calibrated

    def extract_facts(self, text: str, document_id: str) -> list[dict]:
        if not self.mock:
            return self._with_retry(
                self._real_extract_facts, text, document_id,
                fallback_fn=self._real_extract_facts_via_openrouter,
            )

        def _do():
            start = time.monotonic()
            facts = []
            for field, pattern in FIELD_PATTERNS.items():
                match = re.search(pattern, text)
                if match:
                    facts.append({
                        "document_id": document_id,
                        "field_name": field,
                        "field_value": match.group(1).strip(),
                        "char_start": match.start(1),
                        "char_end": match.end(1),
                        "confidence": 0.9,
                    })
            self._record(text, str(facts), time.monotonic() - start)
            return facts

        return self._with_retry(_do)

