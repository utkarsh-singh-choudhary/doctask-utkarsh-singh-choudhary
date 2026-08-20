"""
Test suite for the growth machine.

Run with: pytest tests/ -v

These tests verify the specific claims made in the write-up and measurement
page — not just "the code runs," but the actual behaviors the task brief
grades: determinism, honest handling of bad input, and the no-send guarantee.
"""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import outbound_machine as m


FIXTURE_FIRM = {
    "firm_name": "Test & Example Immigration Law",
    "practice_areas": ["H-1B"],
    "contact_role": "Managing Attorney",
    "public_signal": "Firm blog post about RFE turnaround and manual document rework.",
}

FIXTURE_FIRM_2 = {
    "firm_name": "Second Sample Law Group",
    "practice_areas": ["Family-based immigration"],
    "contact_role": "Senior Paralegal",
    "public_signal": "Blog post describing RFE rework delays.",
}


class TestEnrich:
    def test_matches_known_pain_pattern(self):
        enriched = m.enrich(FIXTURE_FIRM)
        assert "rfe_rework" in enriched["pain_tags"]

    def test_falls_back_to_unclassified_never_invents(self):
        firm = {**FIXTURE_FIRM, "public_signal": "This firm sponsors a local softball team."}
        enriched = m.enrich(firm)
        assert enriched["pain_tags"] == ["unclassified"]

    def test_missing_signal_field_does_not_crash(self):
        firm = {"firm_name": "No Signal Firm"}
        enriched = m.enrich(firm)
        assert enriched["pain_tags"] == ["unclassified"]


class TestWriteEmail:
    def test_produces_draft_for_valid_firm(self):
        enriched = m.enrich(FIXTURE_FIRM)
        email = m.write_email(enriched)
        assert email["skipped"] is False
        assert FIXTURE_FIRM["firm_name"] in email["body"]
        assert "[Your name]" in email["body"]  # never fakes a sender identity

    def test_skips_firm_missing_required_fields_instead_of_crashing(self):
        broken = {"firm_name": "Broken Firm Inc"}
        enriched = m.enrich(broken)
        email = m.write_email(enriched)
        assert email["skipped"] is True
        assert "practice_areas" in email["reason"]
        assert "contact_role" in email["reason"]

    def test_never_invents_missing_firm_name(self):
        broken = {}
        enriched = m.enrich(broken)
        email = m.write_email(enriched)
        assert email["firm_name"] == "UNKNOWN"
        assert email["skipped"] is True


class TestPersonalizationVariety:
    def test_two_firms_same_pain_tag_get_different_copy(self):
        """Directly tests the fix for the failure mode named in
        measurement/numbers.md: firms sharing a pain tag must not receive
        identical hook copy, or personalization collapses into a template
        at volume."""
        e1 = m.enrich(FIXTURE_FIRM)
        e2 = m.enrich(FIXTURE_FIRM_2)
        assert e1["pain_tags"][0] == e2["pain_tags"][0] == "rfe_rework"

        email1 = m.write_email(e1)
        email2 = m.write_email(e2)
        assert email1["body"] != email2["body"]

    def test_variant_selection_is_deterministic_per_firm(self):
        v1 = m.pick_variant("Same Firm Name", m.PAIN_COPY_VARIANTS["rfe_rework"])
        v2 = m.pick_variant("Same Firm Name", m.PAIN_COPY_VARIANTS["rfe_rework"])
        assert v1 == v2

    def test_unclassified_bucket_also_has_variety(self):
        """Regression test for a real gap found by inspecting real research
        data: the 'unclassified' fallback bucket originally had only one
        copy variant, so every firm the classifier couldn't confidently tag
        got byte-identical boilerplate -- undermining the personalization
        fix for classified tags. Confirmed on real data: two of the seven
        real researched firms (Hammond Immigration Law, Corstange Law
        Group) fell into 'unclassified' and received identical copy before
        this fix. Every pain tag, including the fallback, must have real
        variety."""
        assert len(m.PAIN_COPY_VARIANTS["unclassified"]) >= 3

        firm_a = {**FIXTURE_FIRM, "firm_name": "Alpha Unclassified Firm",
                  "public_signal": "This firm sponsors a local softball team."}
        firm_b = {**FIXTURE_FIRM, "firm_name": "Beta Unclassified Firm",
                  "public_signal": "This firm sponsors a local softball team."}
        e_a = m.enrich(firm_a)
        e_b = m.enrich(firm_b)
        assert e_a["pain_tags"] == e_b["pain_tags"] == ["unclassified"]

        email_a = m.write_email(e_a)
        email_b = m.write_email(e_b)
        assert email_a["body"] != email_b["body"]


class TestDeterminism:
    def test_full_run_produces_identical_content_on_repeat(self, tmp_path):
        """This is the test for the brief's own bar: 'a machine that behaves
        the second time exactly as it did the first.' Runs the same input
        twice and diffs every field except timestamps."""
        input_file = tmp_path / "firms.json"
        input_file.write_text(json.dumps([FIXTURE_FIRM, FIXTURE_FIRM_2]))

        out1 = tmp_path / "run1.json"
        out2 = tmp_path / "run2.json"

        record1 = m.run(str(input_file), str(out1), verbose=False)
        record2 = m.run(str(input_file), str(out2), verbose=False)

        def strip_timestamps(record):
            stripped = json.loads(json.dumps(record))
            for result in stripped["results"]:
                result.pop("enriched_at", None)
                result["drafted_email"].pop("generated_at", None)
            stripped.pop("run_started_at", None)
            stripped.pop("stage_timings", None)  # timing varies run to run, by design
            return stripped

        assert strip_timestamps(record1) == strip_timestamps(record2)


class TestNoSendGuarantee:
    def test_no_network_or_email_libraries_imported(self):
        """Static check: the module must not import anything capable of
        sending a message. This test fails loudly if that ever changes."""
        source = Path(m.__file__).read_text()
        forbidden_imports = ["smtplib", "requests", "urllib.request", "httpx", "boto3"]
        for forbidden in forbidden_imports:
            assert forbidden not in source, (
                f"Found forbidden import '{forbidden}' — this machine must never "
                f"gain send capability."
            )

    def test_run_record_always_contains_safety_note(self, tmp_path):
        input_file = tmp_path / "firms.json"
        input_file.write_text(json.dumps([FIXTURE_FIRM]))
        record = m.run(str(input_file), str(tmp_path / "out.json"), verbose=False)
        assert "NO OUTBOUND SEND OCCURRED" in record["safety_note"]


class TestLoadFirms:
    def test_missing_file_raises_clear_error(self):
        with pytest.raises(FileNotFoundError, match="not found"):
            m.load_firms("/nonexistent/path.json")

    def test_invalid_json_raises_clear_error(self, tmp_path):
        bad_file = tmp_path / "bad.json"
        bad_file.write_text("{not valid json")
        with pytest.raises(ValueError, match="not valid JSON"):
            m.load_firms(str(bad_file))

    def test_non_list_json_raises_clear_error(self, tmp_path):
        bad_file = tmp_path / "bad.json"
        bad_file.write_text(json.dumps({"not": "a list"}))
        with pytest.raises(ValueError, match="must contain a JSON list"):
            m.load_firms(str(bad_file))

    def test_empty_list_raises_clear_error(self, tmp_path):
        empty_file = tmp_path / "empty.json"
        empty_file.write_text("[]")
        with pytest.raises(ValueError, match="No firms found"):
            m.load_firms(str(empty_file))


class TestRealDataSafety:
    """This batch contains actual, real company names (permitted per the task
    brief: 'real companies may appear anywhere in your repository'). Because
    it's real data, it gets an extra, explicit safety check beyond the
    general no-send guarantee."""

    def test_real_prospects_file_has_contacted_false_for_every_record(self):
        real_data_path = Path(__file__).parent.parent / "data" / "real_prospects_batch.json"
        if not real_data_path.exists():
            pytest.skip("real_prospects_batch.json not present")

        firms = json.loads(real_data_path.read_text())
        for firm in firms:
            assert firm.get("contacted") is False, (
                f"{firm.get('firm_name')} does not have contacted=false — "
                f"this is a real company record and must be explicitly marked "
                f"as never contacted."
            )

    def test_real_prospects_run_produces_no_send_artifacts(self, tmp_path):
        real_data_path = Path(__file__).parent.parent / "data" / "real_prospects_batch.json"
        if not real_data_path.exists():
            pytest.skip("real_prospects_batch.json not present")

        out_file = tmp_path / "real_run.json"
        record = m.run(str(real_data_path), str(out_file), verbose=False)
        assert "NO OUTBOUND SEND OCCURRED" in record["safety_note"]
        assert record["drafts_written"] > 0


class TestSmartLower:
    def test_preserves_acronyms(self):
        assert m.smart_lower("RFE and NOID Response") == "RFE and NOID response"

    def test_preserves_visa_codes(self):
        assert m.smart_lower("H-1B") == "H-1B"
        assert m.smart_lower("O-1A extraordinary ability") == "O-1A extraordinary ability"

    def test_lowercases_ordinary_phrases(self):
        assert m.smart_lower("Family-based immigration") == "family-based immigration"

    def test_real_firm_email_does_not_mangle_acronyms(self):
        """Regression test for the bug found against real research data:
        blanket .lower() turned 'RFE and NOID Response' into 'rfe and noid
        response' in generated email bodies."""
        firm = m.enrich({
            "firm_name": "Acronym Test Firm",
            "practice_areas": ["RFE and NOID Response"],
            "contact_role": "Managing Attorney",
            "public_signal": "custom-writes every letter",
        })
        email = m.write_email(firm)
        assert "rfe and noid" not in email["body"]
        assert "RFE and NOID response" in email["body"]


class TestCsvInput:
    def test_loads_csv_and_splits_practice_areas_on_semicolon(self, tmp_path):
        csv_file = tmp_path / "firms.csv"
        csv_file.write_text(
            "firm_name,practice_areas,firm_size,public_signal,contact_role\n"
            'Sample Firm,H-1B;PERM,solo,"custom-writes every letter",Attorney\n'
        )
        firms = m.load_firms(str(csv_file))
        assert len(firms) == 1
        assert firms[0]["practice_areas"] == ["H-1B", "PERM"]
        assert firms[0]["firm_name"] == "Sample Firm"

    def test_csv_firm_flows_through_full_pipeline(self, tmp_path):
        csv_file = tmp_path / "firms.csv"
        csv_file.write_text(
            "firm_name,practice_areas,firm_size,public_signal,contact_role\n"
            'CSV Test Firm,H-1B,solo,"RFE rework delays reported",Attorney\n'
        )
        out_file = tmp_path / "out.json"
        record = m.run(str(csv_file), str(out_file), verbose=False)
        assert record["drafts_written"] == 1
        assert record["results"][0]["drafted_email"]["skipped"] is False

    def test_empty_csv_raises_clear_error(self, tmp_path):
        csv_file = tmp_path / "empty.csv"
        csv_file.write_text("firm_name,practice_areas,firm_size,public_signal,contact_role\n")
        with pytest.raises(ValueError, match="No firms found"):
            m.load_firms(str(csv_file))
