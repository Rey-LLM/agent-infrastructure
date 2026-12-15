"""Versioned, deterministic local embedding port. No network access."""

import hashlib
from typing import Protocol

from agentos_server.memory import tokenize


class EmbeddingsProvider(Protocol):
    revision: str
    dimension: int

    def embed(self, content: str) -> list[float]: ...


class TermEmbeddings:
    revision = "terms_v1"
    dimension = 128

    def embed(self, content: str) -> list[float]:
        vector = [0.0] * self.dimension
        for term in tokenize(content):
            vector[hashlib.sha256(term.encode()).digest()[0] % self.dimension] += 1.0
        return vector
