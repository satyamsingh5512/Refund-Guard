"""Embeddings for the policy chunks in pgvector (768 dimensions, the column size).

- hash: deterministic feature hashing of words and word pairs. No model, no network, works in CI.
  It behaves like keyword search, which is enough for one short policy document.
- ollama: a real embedding model (default nomic-embed-text, 768-d) served by Ollama.

The loader stores the embedder name with each chunk, and search only matches chunks made by the same
embedder, so switching embedders cannot silently compare vectors from different spaces.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
from typing import Protocol

import httpx

DIM = 768
_WORD = re.compile(r"\w+", re.UNICODE)
_STOP = {"the", "a", "an", "and", "or", "of", "to", "for", "is", "are", "in", "on", "it", "be", "with", "if",
         "that", "this", "as", "at", "by", "not", "no", "do", "does", "any", "can", "may", "from", "my", "i"}


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbedder:
    name = "hash-768-v1"

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    @staticmethod
    def _stem(w: str) -> str:
        for suffix in ("ing", "ed", "es", "s"):
            if len(w) > len(suffix) + 3 and w.endswith(suffix):
                return w[: -len(suffix)]
        return w

    def _one(self, text: str) -> list[float]:
        words = [self._stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP]
        features = words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)]
        vec = [0.0] * DIM
        for f in features:
            h = hashlib.blake2b(f.encode(), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "little") % DIM
            sign = 1.0 if h[4] & 1 else -1.0
            vec[idx] += sign * (1.5 if " " in f else 1.0)
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class OllamaEmbedder:
    def __init__(self, model: str = "nomic-embed-text", url: str = "http://localhost:11434"):
        self.model = model
        self.url = url
        self.name = f"ollama:{model}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        r = httpx.post(f"{self.url}/api/embed", json={"model": self.model, "input": texts}, timeout=60)
        r.raise_for_status()
        vectors = r.json()["embeddings"]
        for v in vectors:
            if len(v) != DIM:
                raise ValueError(f"{self.model} returned {len(v)} dimensions; policy_chunks expects {DIM}")
        return vectors


def make_embedder() -> Embedder:
    kind = os.environ.get("EMBEDDER", "hash").lower()
    if kind == "hash":
        return HashEmbedder()
    if kind == "ollama":
        return OllamaEmbedder(os.environ.get("EMBED_MODEL", "nomic-embed-text"),
                              os.environ.get("OLLAMA_URL", "http://localhost:11434"))
    raise ValueError(f"unknown EMBEDDER {kind!r}")


def to_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"
