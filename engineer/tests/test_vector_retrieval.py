"""
Proves app.core.embeddings.embed_text (feature-hashing / bag-of-words
mock embedding) actually gives a semantically-buried fact a smaller
cosine distance than unrelated filler text -- i.e. that retrieval is
correct, not just that pgvector storage/query plumbing runs without
error. This test caught a real weakness during development: the
original mock embedding (a hash of the whole string) had zero notion
of shared vocabulary and returned essentially random chunks; a live
end-to-end run against a 3200-character synthetic document with a
fact buried in the middle retrieved the WRONG chunk. Fixed by
switching to feature hashing, re-verified against the same live
scenario, then locked in here so it can't regress silently.

No DB needed -- this exercises embed_text and cosine similarity
directly, matching the "real tests that run without a live key"
requirement.
"""
from app.core.embeddings import embed_text, chunk_text


def _cosine_distance(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return 1 - dot  # both vectors are unit-normalized by embed_text


def test_shared_vocabulary_chunk_beats_unrelated_filler():
    filler_a = (
        "This document describes general onboarding procedures and does not "
        "contain any case-specific information relevant to retrieval. "
    ) * 12
    target = (
        "\n\nEmployer sponsor contact: Northwind Analytics Immigration Desk, "
        "phone 555-0199, handles all RFE responses for this case.\n\n"
    )
    filler_b = (
        "Additional boilerplate about filing procedures and general USCIS "
        "guidance follows here, unrelated to the sponsor contact information. "
    ) * 12
    doc = filler_a + target + filler_b

    chunks = chunk_text(doc, chunk_size=800, overlap=120)
    assert len(chunks) >= 3, "test needs a genuinely multi-chunk document"

    target_chunk = next(c for c in chunks if "Northwind Analytics Immigration Desk" in c["text"])
    other_chunks = [c for c in chunks if c is not target_chunk]

    query_vec = embed_text("Northwind Analytics sponsor contact phone")
    target_distance = _cosine_distance(query_vec, embed_text(target_chunk["text"]))
    other_distances = [_cosine_distance(query_vec, embed_text(c["text"])) for c in other_chunks]

    assert target_distance < min(other_distances), (
        f"the chunk actually containing the queried fact (distance={target_distance:.4f}) "
        f"should be closer than every unrelated chunk (min other distance="
        f"{min(other_distances):.4f}) -- if this regresses, retrieval is silently "
        f"returning the wrong chunk again"
    )


def test_identical_text_embeds_identically():
    # determinism: required for the mock/no-live-key testing story --
    # a flaky embedding would make retrieval tests flaky too.
    a = embed_text("Beneficiary: Priya Raman, Employer: Acme Analytics Inc")
    b = embed_text("Beneficiary: Priya Raman, Employer: Acme Analytics Inc")
    assert a == b


def test_completely_disjoint_vocabulary_is_far():
    a = embed_text("beneficiary employer salary priority date visa")
    b = embed_text("qzx wvb jkl mno pqr stu")  # no shared tokens by construction
    distance = _cosine_distance(a, b)
    assert distance > 0.9, f"disjoint-vocabulary texts should be far apart, got distance={distance:.4f}"
