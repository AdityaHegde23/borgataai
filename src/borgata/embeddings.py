"""Local text embeddings, shared by old jobs (§12) and the dossier (§7.4).

Vectors are float32 BLOBs in SQLite, scored by brute-force cosine in Python: a racket holds
at most a few thousand rows, so no extension is needed (D-019 replaces sqlite-vec with this).
Embeddings come from Ollama on this machine (`nomic-embed-text`), so no racket text leaves it.
Plain Python + urllib: no LLM library.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
import urllib.error
import urllib.request
from array import array
from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

BATCH = 32

_WORD = re.compile(r"[^\W_]+")


class EmbedError(Exception):
    pass


@runtime_checkable
class Embedder(Protocol):
    """Turns texts into vectors. `model` names the vector space; vectors of different
    models are never compared."""

    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbedder:
    """Ollama's `POST /api/embed`, local only."""

    def __init__(
        self,
        url: str = "http://localhost:11434",
        model: str = "nomic-embed-text",
        *,
        timeout_s: float = 120.0,
    ) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), BATCH):
            out.extend(self._post(texts[start : start + BATCH]))
        return out

    def _post(self, texts: list[str]) -> list[list[float]]:
        payload = json.dumps({"model": self.model, "input": texts}).encode()
        request = urllib.request.Request(
            f"{self.url}/api/embed",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                body = json.loads(response.read())
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise EmbedError(f"ollama embed failed: {exc}") from exc
        vectors = body.get("embeddings") if isinstance(body, dict) else None
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise EmbedError("ollama embed returned an unexpected response")
        return [[float(x) for x in v] for v in vectors]


class FakeEmbedder:
    """Deterministic bag-of-words hashing embedder for tests: texts sharing words get close
    vectors. `aliases` maps words to a shared concept (e.g. "login" -> "auth") so a test can
    model paraphrases that share no word. No network, no model."""

    def __init__(
        self, dim: int = 64, model: str = "fake-hash", aliases: Mapping[str, str] | None = None
    ) -> None:
        self.dim = dim
        self.model = model
        self.aliases = dict(aliases or {})
        self.calls = 0
        self.texts: list[str] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        self.texts.extend(texts)
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for token in words(text):
            token = self.aliases.get(token, token)
            h = hashlib.blake2b(token.encode(), digest_size=8).digest()
            index = int.from_bytes(h[:4], "little") % self.dim
            v[index] += 1.0 if h[4] & 1 else -1.0
        return v


def words(text: str) -> list[str]:
    """Lower-case word tokens with diacritics removed."""
    folded = unicodedata.normalize("NFKD", text.casefold())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return _WORD.findall(folded)


def pack(vector: Sequence[float]) -> bytes:
    """float32 little-endian (array's native order on every Mac Borgata runs on)."""
    return array("f", vector).tobytes()


def unpack(blob: bytes) -> array[float]:
    a = array("f")
    a.frombytes(blob)
    return a


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def embed_one(embedder: Embedder, text: str) -> list[float]:
    """One vector, or EmbedError (also for a malformed answer)."""
    vectors = embedder.embed([text])
    if len(vectors) != 1:
        raise EmbedError("embedder returned the wrong number of vectors")
    return vectors[0]
