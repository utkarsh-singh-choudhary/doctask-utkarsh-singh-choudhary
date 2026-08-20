"""
Regression test for a real extraction bug found while live-testing the
watch_folder daemon against informally-worded synthetic documents: the
beneficiary_name/employer_name patterns used re.IGNORECASE globally,
which silently defeats the [A-Z] anchor meant to require a capitalized
name (in Python's re, IGNORECASE applies to character classes too, so
[A-Z] became [A-Za-z] everywhere) -- combined with an unbounded
character class that included a literal period, a field label followed
by ordinary prose ("The employer confirms the corrected annual salary
is 135,000...") matched and captured the entire rest of the sentence
as the "employer_name" value.

Fully offline -- no DB, no LLM call, exercises the regex table (and
the classify/extract graph nodes, which are the actual call sites)
directly.
"""
import os

os.environ.setdefault("DOCTASK_FORCE_MOCK", "1")

from app.graph.llm_client import LLMClient
from app.graph.nodes import extract_node


def test_free_text_prose_does_not_produce_a_garbage_employer_name():
    """The exact failure sentence found during live testing: no colon-
    labeled field, no capitalized proper noun after "employer" -- must
    yield no employer_name fact at all, not a mis-captured sentence
    fragment."""
    client = LLMClient()
    facts = client.extract_facts(
        "The employer confirms the corrected annual salary is 135,000, "
        "superseding prior documentation.",
        document_id="doc-prose",
    )
    employer_facts = [f for f in facts if f["field_name"] == "employer_name"]
    assert employer_facts == []


def test_structured_labels_still_extract_correctly_after_the_fix():
    """The fix must not break the documented, tested format the rest of
    the suite relies on -- colon-labeled fields, still correctly
    extracted with the exact value, no bleed into the next line."""
    client = LLMClient()
    facts = client.extract_facts(
        "Beneficiary: Priya Raman\nEmployer: Acme Analytics Inc\n",
        document_id="doc-structured",
    )
    by_field = {f["field_name"]: f["field_value"] for f in facts}
    assert by_field["beneficiary_name"] == "Priya Raman"
    assert by_field["employer_name"] == "Acme Analytics Inc"


def test_capitalized_employer_value_does_not_bleed_past_sentence_end():
    """Even a genuinely capitalized, otherwise-matchable value must stop
    at the sentence boundary rather than continuing to swallow whatever
    capitalized word happens to start the next sentence."""
    client = LLMClient()
    facts = client.extract_facts(
        "Employer: Acme Corp. The employee also receives standard benefits.",
        document_id="doc-sentence",
    )
    employer_facts = [f for f in facts if f["field_name"] == "employer_name"]
    assert len(employer_facts) == 1
    assert employer_facts[0]["field_value"] == "Acme Corp"


def test_extract_node_end_to_end_on_prose_document_reports_no_employer_fact():
    """Same bug, exercised through the actual node call site the graph
    uses (extract_node), not just the raw client method."""
    state = {
        "pending_documents": [{
            "document_id": "doc-prose-2",
            "filename": "rfe_response.txt",
            "raw_text": (
                "RFE Response Letter\n"
                "The employer confirms the corrected annual salary is 135,000, "
                "superseding prior documentation.\n"
            ),
            "content_hash": "hash-prose-2",
        }],
        "stage_log": [],
    }
    out = extract_node(state)
    employer_facts = [f for f in out["extracted_facts"] if f["field_name"] == "employer_name"]
    assert employer_facts == []
