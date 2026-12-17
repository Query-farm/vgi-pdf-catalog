"""Rank paragraph-sized passages locally using BM25 or optional MiniLM embeddings."""

from __future__ import annotations

import importlib
import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

from .datasets import Rows
from .document import document

MODEL = Path.home() / ".cache" / "vgi-pdf-catalog" / "minilm-1110a243"
SETUP = (
    "Semantic search needs local MiniLM. Run uv sync --extra semantic and "
    "uv run --extra semantic python scripts/setup_semantic.py."
)


def bm25(query: str, texts: list[str]) -> list[float]:
    """Use term frequency and inverse document frequency with length normalization."""
    terms = set(re.findall(r"\w+", query.casefold()))
    if not terms:
        raise ValueError("Ranked search needs at least one word.")
    counts = [Counter(re.findall(r"\w+", t.casefold())) for t in texts]
    avg = sum(c.total() for c in counts) / len(counts) or 1
    freq: Counter[str] = Counter()
    for c in counts:
        freq.update(terms.intersection(c))
    weights = {term: math.log(1 + (len(counts) - df + 0.5) / (df + 0.5)) for term, df in freq.items()}
    return [
        sum(
            weights[t] * c[t] * 2.2 / (c[t] + 1.2 * (0.25 + 0.75 * c.total() / avg))
            for t in sorted(terms.intersection(c))
        )
        for c in counts
    ]


@lru_cache(maxsize=1)
def model() -> tuple[Any, Any, Any]:
    """Load model files only from the fixed local directory on explicit request."""
    if not all((MODEL / f).is_file() for f in ("tokenizer.json", "model.onnx")):
        raise ValueError(SETUP)
    try:
        ort = importlib.import_module("onnxruntime")
        np = importlib.import_module("numpy")
        tokenizer = importlib.import_module("tokenizers").Tokenizer.from_file(str(MODEL / "tokenizer.json"))
    except ImportError as exc:
        raise ValueError(SETUP) from exc
    tokenizer.enable_truncation(max_length=256)
    tokenizer.enable_padding()
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    session = ort.InferenceSession(str(MODEL / "model.onnx"), opts, providers=["CPUExecutionProvider"])
    return session, tokenizer, np


def embed(texts: list[str]) -> Any:
    """Mean-pool token vectors with attention masking and normalize for cosine similarity."""
    session, tokenizer, np = model()
    batches = []
    for i in range(0, len(texts), 32):
        encoded = tokenizer.encode_batch(texts[i : i + 32])
        ids = np.asarray([t.ids for t in encoded], dtype=np.int64)
        mask = np.asarray([t.attention_mask for t in encoded], dtype=np.int64)
        states = session.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)})[0]
        pooled = (states * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
        batches.append(pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12))
    return np.concatenate(batches)


@lru_cache(maxsize=1)
def passage_vectors(key: bytes, page: int) -> Any:
    """Reuse embeddings across successive queries against the same immutable snapshot."""
    return embed([item["text"] for item in passages(key, page)])


def passages(key: bytes, page: int) -> Rows:
    """Share candidate ordering between lexical and vector scoring."""
    rows = document(key).rows
    candidates = [e for e in rows["elements"] if e.get("text") and e.get("line_no") and (not page or e["page"] == page)]
    candidates.extend(line for line in rows["lines"] if line.get("in_grid") and (not page or line["page"] == page))
    return candidates


@lru_cache(maxsize=2)
def rank(key: bytes, phrase: str, mode: str, page: int, radius: int) -> Rows:
    """Score passages, retaining their original source boxes and section titles."""
    rows = document(key).rows
    sections = {s["section_id"]: s["title"] for s in rows["sections"]}
    candidates = passages(key, page)
    if not candidates:
        return []
    texts = [e["text"] for e in candidates]
    scores = (passage_vectors(key, page) @ embed([phrase])[0]).tolist() if mode == "semantic" else bm25(phrase, texts)
    lines = {(source_line["page"], source_line["line_no"]): source_line["text"] for source_line in rows["lines"]}
    results = []
    for e, score in zip(candidates, scores, strict=True):
        if mode == "ranked" and not score:
            continue
        p = e["page"]
        first = e["line_no"]
        last = e.get("last_line") or first
        excerpt = "\n".join(lines[p, i] for i in range(first - radius, last + radius + 1) if (p, i) in lines)
        results.append(
            {
                **e,
                "paragraph": e["text"],
                "excerpt": excerpt,
                "score": float(score),
                "section": sections.get(e.get("section_id")),
            }
        )
    return sorted(results, key=lambda r: (-r["score"], r["page"], r["line_no"]))
