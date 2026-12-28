"""Local sentence embeddings, an SQLite cache, and semantic theme scores."""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
from collections.abc import Sequence
from typing import Protocol

import numpy as np

from pulse.config import ScoringWeights, Taxonomy


class Embedder(Protocol):
    model: str

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        """Return one L2-normalized row per text."""
        ...


def normalize_rows(matrix: np.ndarray) -> np.ndarray:
    matrix = np.asarray(matrix, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0, 1.0, norms)


class SentenceTransformerEmbedder:
    """Lazily loaded `sentence-transformers` model on CPU."""

    def __init__(self, model: str) -> None:
        self.model = model
        self._encoder = None

    def _load(self):
        if self._encoder is None:
            os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
            os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
            from sentence_transformers import SentenceTransformer
            from transformers.utils import logging as hf_logging

            hf_logging.set_verbosity_error()
            hf_logging.disable_progress_bar()
            logging.getLogger("sentence_transformers").setLevel(logging.ERROR)
            try:
                # Prefer the local cache so analysis runs offline.
                self._encoder = SentenceTransformer(self.model, device="cpu", local_files_only=True)
            except OSError:
                self._encoder = SentenceTransformer(self.model, device="cpu")
        return self._encoder

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        vectors = self._load().encode(
            list(texts),
            batch_size=64,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return normalize_rows(vectors)


def _digest(texts: Sequence[str]) -> str:
    return hashlib.sha256("\x1f".join(texts).encode("utf-8")).hexdigest()


class EmbeddingCache:
    """Clause embeddings cached per review key and model."""

    def __init__(self, conn: sqlite3.Connection | None, embedder: Embedder) -> None:
        self.conn = conn
        self.embedder = embedder

    def embed_reviews(self, items: Sequence[tuple[str, Sequence[str]]]) -> list[np.ndarray]:
        """Embed each `(review_key, clauses)` pair, reusing cached rows."""
        model = self.embedder.model
        cached: dict[str, tuple[str, int, bytes]] = {}
        if self.conn is not None:
            for row in self.conn.execute(
                "SELECT review_key, text_hash, dim, vectors FROM embeddings WHERE model = ?",
                (model,),
            ):
                cached[row[0]] = (row[1], row[2], row[3])

        result: list[np.ndarray | None] = [None] * len(items)
        missing: list[int] = []
        digests = [_digest(clauses) for _, clauses in items]
        for i, (key, clauses) in enumerate(items):
            hit = cached.get(key)
            if hit and hit[0] == digests[i] and hit[1]:
                result[i] = np.frombuffer(hit[2], dtype=np.float32).reshape(len(clauses), hit[1])
            else:
                missing.append(i)

        flat = [c for i in missing for c in items[i][1]]
        if flat:
            vectors = normalize_rows(self.embedder.encode(flat))
            offset = 0
            rows = []
            for i in missing:
                key, clauses = items[i]
                block = np.ascontiguousarray(vectors[offset : offset + len(clauses)])
                offset += len(clauses)
                result[i] = block
                rows.append((key, model, digests[i], block.shape[1], block.tobytes()))
            if self.conn is not None:
                self.conn.executemany(
                    "INSERT OR REPLACE INTO embeddings (review_key, model, text_hash, dim, vectors)"
                    " VALUES (?, ?, ?, ?, ?)",
                    rows,
                )
        return [r if r is not None else np.zeros((0, 0), dtype=np.float32) for r in result]


class SemanticScorer:
    """Scores clauses by similarity to each theme's nearest example."""

    def __init__(self, taxonomy: Taxonomy, embedder: Embedder, weights: ScoringWeights) -> None:
        self.weights = weights
        examples = [e for t in taxonomy.themes for e in t.examples]
        vectors = normalize_rows(embedder.encode([*examples, *taxonomy.generic_examples]))
        self._examples = vectors[: len(examples)]
        self._generic = vectors[len(examples) :]
        sizes = [len(t.examples) for t in taxonomy.themes]
        self._starts = np.cumsum([0, *sizes[:-1]])

    def score(self, clauses: np.ndarray) -> np.ndarray:
        """Return a `(clauses, themes)` matrix of scores in 0..1."""
        if clauses.shape[0] == 0:
            return np.zeros((0, len(self._starts)), dtype=np.float32)
        nearest = np.maximum.reduceat(clauses @ self._examples.T, self._starts, axis=1)
        generic = (clauses @ self._generic.T).max(axis=1, keepdims=True)
        w = self.weights
        scaled = np.clip(
            (nearest - w.semantic_floor) / (w.semantic_ceiling - w.semantic_floor), 0.0, 1.0
        )
        return np.where(generic > nearest, 0.0, scaled)
