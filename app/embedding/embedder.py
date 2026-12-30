"""Embedding models behind one small interface, with a cache keyed by chunk text."""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

import numpy as np

from app.config import ConfigError, Settings


class Embedder(Protocol):
    name: str
    # Cosine similarity above which a chunk counts as relevant by meaning alone,
    # with no shared words. Differs from model to model.
    strong_similarity: float

    def embed(self, texts: list[str]) -> np.ndarray:
        """Return L2-normalised float32 vectors, one row per text."""


class WordLlamaEmbedder:
    """Small static model. The weights are inside the pip package, so it works offline."""

    name = "wordllama-l2-supercat-256"
    strong_similarity = 0.55

    def __init__(self) -> None:
        import wordllama

        # Pointing the cache at the package folder makes it find its bundled tokenizer.
        self._model = wordllama.WordLlama.load(
            cache_dir=Path(wordllama.__file__).parent, disable_download=True
        )

    def embed(self, texts: list[str]) -> np.ndarray:
        return _normalise(self._model.embed(texts, batch_size=64))


class SentenceTransformerEmbedder:
    """Stronger model. Downloads its weights from Hugging Face on first use."""

    strong_similarity = 0.45

    def __init__(self, model: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise ConfigError(
                "EMBEDDING_BACKEND=sentence-transformers needs: pip install -r requirements-minilm.txt"
            ) from exc
        self.name = model
        self._model = SentenceTransformer(model)

    def embed(self, texts: list[str]) -> np.ndarray:
        return _normalise(self._model.encode(texts, batch_size=32, show_progress_bar=False))


def _normalise(vectors) -> np.ndarray:
    vectors = np.nan_to_num(np.asarray(vectors, dtype=np.float32))
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return np.ascontiguousarray(vectors / np.where(norms == 0, 1, norms), dtype=np.float32)


def create_embedder(settings: Settings) -> Embedder:
    if settings.embedding_backend == "wordllama":
        return WordLlamaEmbedder()
    if settings.embedding_backend == "sentence-transformers":
        return SentenceTransformerEmbedder(settings.embedding_model)
    raise ConfigError("EMBEDDING_BACKEND must be 'wordllama' or 'sentence-transformers'")
