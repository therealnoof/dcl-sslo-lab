"""
semantic.py - a second opinion on what a document is ABOUT.

Markings tell us what the author SAID the document is. This module looks at
the content itself, using the same embedding + cosine-similarity idea as the
intent classifier:

  examples/<category>.txt  -> example sentences for each content category
  document text            -> split into chunks, each chunk embedded
  score per category       -> best chunk's top-k average similarity

We use it to flag likely SPILLAGE: a document marked UNCLASSIFIED (or not
marked at all) whose content looks like operations, intelligence or weapons
technical data. It is a lead for a human reviewer, never a classification
decision.
"""

import os
from pathlib import Path

import numpy as np


class ContentClassifier:
    def __init__(self, examples_dir, model_name="BAAI/bge-small-en-v1.5",
                 top_k=3, chunk_words=120, max_chunks=40, encoder=None):
        self.top_k = top_k
        self.chunk_words = chunk_words
        self.max_chunks = max_chunks  # cap work on very long documents

        if encoder is None:
            # Heavy imports only when a real model is wanted (tests pass a fake).
            import torch
            from sentence_transformers import SentenceTransformer

            # Keep PyTorch from using every core per call: with several requests
            # at once that causes heavy contention. A few threads each is faster.
            torch.set_num_threads(max(1, min(4, (os.cpu_count() or 2) // 2)))
            device = "cuda" if torch.cuda.is_available() else "cpu"
            encoder = SentenceTransformer(model_name, device=device)
            if device == "cuda":
                encoder.half()  # FP16 for GPUs such as the T4
        self.encoder = encoder

        # "Training" = embed every example sentence once.
        self.categories = {}
        for path in sorted(Path(examples_dir).glob("*.txt")):
            lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
            if lines:
                self.categories[path.stem] = self._embed(lines)

    def _embed(self, texts):
        vectors = self.encoder.encode(texts, normalize_embeddings=True, convert_to_numpy=True)
        return np.asarray(vectors, dtype=np.float32)

    def _chunks(self, text):
        """Split text into ~chunk_words-word windows so one sensitive paragraph
        inside a long, boring document still stands out."""
        words = text.split()
        if not words:
            return []
        step = self.chunk_words
        chunks = [" ".join(words[i:i + step]) for i in range(0, len(words), step)]
        return chunks[: self.max_chunks]

    def score(self, text):
        """Return {"scores": {category: score}, "top": category, "top_score": x}."""
        chunks = self._chunks(text)
        if not chunks or not self.categories:
            return {"scores": {}, "top": None, "top_score": 0.0}

        chunk_vecs = self._embed(chunks)  # shape: (n_chunks, dims)
        scores = {}
        for name, examples in self.categories.items():
            sims = chunk_vecs @ examples.T          # every chunk vs every example
            k = min(self.top_k, sims.shape[1])
            # For each chunk: mean of its k closest examples. Then keep the
            # strongest chunk - "is ANY part of this doc about <category>?"
            per_chunk = np.sort(sims, axis=1)[:, -k:].mean(axis=1)
            scores[name] = round(float(per_chunk.max()), 4)

        top = max(scores, key=scores.get)
        return {"scores": scores, "top": top, "top_score": scores[top]}
