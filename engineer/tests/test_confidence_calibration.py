"""
Proves extraction confidence is a real, checkable signal now, not just a
static 0.9 constant asserted in a prompt. extract_facts_with_agreement
runs extraction twice (raw text + a lightly perturbed variant) and only
boosts confidence when both passes agree on a field's value.

Two cases: (1) a clean, format-stable document -- every field should
agree and end up with confidence bumped above the old flat 0.9, tagged
dual_run_agree. (2) a document engineered so one field's regex match is
sensitive to whitespace collapsing (a real fragility this project has
hit before) -- that field must disagree and get a visibly lower
confidence, tagged dual_run_disagree, while unrelated fields on the same
document are unaffected.
"""
from app.graph.llm_client import LLMClient


def test_agreeing_fields_get_boosted_confidence():
    llm = LLMClient()
    # A trailing double space after the header, and doubled colon-spacing,
    # are real surface variation the perturbation will collapse -- but
    # neither touches any captured field value, so every field should
    # agree across both passes.
    text = (
        "Letter of  Support\n"
        "Beneficiary:  Priya Raman\n"
        "Employer: Acme Analytics Inc\n"
        "Job Title: Senior Data Scientist\n"
        "Annual Salary: $145,000\n"
        "Priority Date: 2024-03-01\n"
    )
    facts = llm.extract_facts_with_agreement(text, "doc-agree")
    assert facts, "expected fields to be extracted from a clean document"
    for fact in facts:
        assert fact["calibration"] == "dual_run_agree"
        assert fact["confidence"] > 0.9


def test_format_sensitive_field_disagrees_and_is_downweighted():
    llm = LLMClient()
    # Double space *inside* the job_title value: job_title's pattern class
    # includes literal spaces, so the double space becomes part of the
    # captured value in the raw pass but gets collapsed away in the
    # perturbed pass -- a genuine value disagreement. Employer/salary are
    # untouched, so we can prove disagreement is field-scoped.
    text = (
        "Job Title: Senior  Data Scientist\n"
        "Employer: Acme Analytics Inc\n"
        "Annual Salary: $145,000\n"
    )
    facts = llm.extract_facts_with_agreement(text, "doc-disagree")
    by_field = {f["field_name"]: f for f in facts}

    assert by_field["job_title"]["calibration"] == "dual_run_disagree"
    assert by_field["job_title"]["confidence"] < 0.9

    # Unaffected sibling fields still agree and still get boosted --
    # disagreement on one field never drags down another.
    assert by_field["employer_name"]["calibration"] == "dual_run_agree"
    assert by_field["employer_name"]["confidence"] > 0.9


def test_no_perturbable_content_falls_back_to_primary_pass_unchanged():
    llm = LLMClient()
    # No whitespace runs, no curly quotes/dashes -- perturbation is a
    # true no-op, so this must NOT fabricate a second independent signal.
    text = "Job Title:Data Scientist"
    facts = llm.extract_facts_with_agreement(text, "doc-no-perturb")
    plain = llm.extract_facts("Job Title:Data Scientist", "doc-no-perturb")
    assert facts == plain
