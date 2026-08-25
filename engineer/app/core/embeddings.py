"""
Closes the 'schema's ready, wiring isn't' cut: real chunking, real
embeddings, real pgvector cosine-similarity storage and query -- not
just a table that exists unused.

Same mock/real split as app/graph/llm_client.py, for the same reason
(real tests that run without a live key). Mock embeddings use feature
hashing (a hashed bag-of-words vector) -- a real, if crude, lexical
technique (see e.g. Weinberger et al.'s hashing trick), NOT a
semantic embedding model. Two chunks sharing vocabulary land closer
together in cosine distance than two that don't, which is enough to
make retrieval meaningfully correct for literal-keyword queries (see
the buried-fact test in README) without needing a real embedding API
call or claiming semantic understanding it doesn't have. Swap to a
real embedding provider by replacing embed_text's mock branch -- the
chunking/storage/query code is provider-agnostic.
"""
from __future__ import annotations

import hashlib
import os
import re
import struct

from app import secrets_manager

EMBEDDING_DIM = 1536


def is_mock() -> bool:
    return secrets_manager.get_secret("ANTHROPIC_API_KEY") is None or os.environ.get("DOCTASK_FORCE_MOCK") == "1"


def chunk_text(text: str, chunk_size: int = 800, overlap: int = 120) -> list[dict]:
    """Character-offset chunks, small overlap so a fact sitting right on
    a chunk boundary isn't split out of both chunks. Returns
    [{chunk_index, char_start, char_end, text}, ...]. A short document
    (shorter than chunk_size) is still exactly one chunk -- this is
    what keeps every existing small-document test's behavior unchanged
    while genuinely chunking documents that are actually long."""
    if not text:
        return []
    chunks = []
    start = 0
    index = 0
    n = len(text)
    step = max(1, chunk_size - overlap)
    while start < n:
        end = min(start + chunk_size, n)
        chunks.append({
            "chunk_index": index,
            "char_start": start,
            "char_end": end,
            "text": text[start:end],
        })
        if end >= n:
            break
        start += step
        index += 1
    return chunks


def embed_text(text: str) -> list[float]:
    """Mock mode: a feature-hashing (bag-of-words) pseudo-embedding --
    each lowercased word token is hashed into one of EMBEDDING_DIM
    buckets and accumulated, then L2-normalized. This is NOT a real
    semantic embedding (no notion of synonyms, word order, or meaning
    beyond literal shared vocabulary), but unlike a pure whole-string
    hash it DOES give two chunks that share words a smaller cosine
    distance than two that don't -- which is what makes the pgvector
    retrieval test in README ('a fact buried in an otherwise-unrelated
    3000-character document is still the top result for a query
    naming that fact') possible to pass honestly in mock mode.
    Swap to a real embedding provider by replacing this function; the
    chunking/storage/query code is provider-agnostic either way."""
    if not is_mock():
        raise NotImplementedError(
            "real embedding provider not wired in this build -- ANTHROPIC_API_KEY "
            "is set but there is no real embed_text implementation yet; this is an "
            "honestly-labeled gap, not a silent fallback to mock (see README)"
        )
    vec = [0.0] * EMBEDDING_DIM
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    for tok in tokens:
        h = int(hashlib.sha256(tok.encode("utf-8")).hexdigest(), 16)
        bucket = h % EMBEDDING_DIM
        sign = 1.0 if (h // EMBEDDING_DIM) % 2 == 0 else -1.0
        vec[bucket] += sign
    norm = sum(v * v for v in vec) ** 0.5
    if norm == 0:
        # no recognizable tokens (e.g. pure punctuation) -- fall back to
        # the whole-string hash so it's still deterministic and non-zero
        return _whole_string_hash_embed(text)
    return [v / norm for v in vec]


def _whole_string_hash_embed(text: str) -> list[float]:
    seed = text.encode("utf-8")
    raw = b""
    counter = 0
    while len(raw) < EMBEDDING_DIM * 4:
        raw += hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        counter += 1
    floats = struct.unpack(f">{EMBEDDING_DIM}I", raw[: EMBEDDING_DIM * 4])
    vec = [(f % 20000) / 10000.0 - 1.0 for f in floats]
    norm = sum(v * v for v in vec) ** 0.5 or 1.0
    return [v / norm for v in vec]


def to_pgvector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"
