"""Local-only vector encoding and bounded hybrid ranking for one authorized document version."""
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from threading import Lock

import numpy as np

from app.core.config import settings
from app.services import research_center_finance as finance
from app.services.research_workflow import store

MAX_DIMENSIONS = 1536
MAX_CHUNKS = 160
INFERENCE = Lock()


def model():
    name = settings.research_document_embedding_model.strip()
    revision = settings.research_document_embedding_revision.strip()
    directory = Path(settings.research_document_embedding_path)
    if ("research_library_embeddings" in finance.features() and name and revision and directory.is_absolute()
            and directory.is_dir() and find_spec("fastembed") is not None):
        return name, revision, str(directory.resolve())
    return None


def identity(config):
    return store.digest(config[:2]) if config else None


@lru_cache(maxsize=1)
def encoder(name, revision, path):
    from fastembed import TextEmbedding

    # Explicit local path, local-files-only, CPU; never load the cloud embedding configuration.
    return TextEmbedding(name, specific_model_path=path, local_files_only=True, threads=1,
                         providers=["CPUExecutionProvider"])


def encode(config, texts, *, query=False):
    if not config or not 1 <= len(texts) <= MAX_CHUNKS:
        raise ValueError("document_embedding_unavailable")
    try:
        with INFERENCE:
            runtime = encoder(*config)
            values = runtime.query_embed(texts) if query else runtime.passage_embed(texts, batch_size=16)
            vectors = np.asarray(list(values), dtype=np.float32)
        if (vectors.ndim != 2 or vectors.shape[0] != len(texts)
                or not 1 <= vectors.shape[1] <= MAX_DIMENSIONS or not np.isfinite(vectors).all()):
            raise ValueError("invalid_embedding_shape")
        norms = np.linalg.norm(vectors, axis=1)
        if not np.isfinite(norms).all() or (norms <= 0).any():
            raise ValueError("invalid_embedding_norm")
        return (vectors / norms[:, None]).tolist()
    except Exception as exc:
        raise ValueError("document_embedding_unavailable") from exc


def hybrid(keywords, candidates, vector):
    needle = np.asarray(vector, dtype=np.float32)
    ranked = []
    for row in candidates:
        values = row.pop("embedding")
        if len(values) != len(vector):
            continue
        score = float(np.dot(needle, values))
        if np.isfinite(score) and score > 0:
            ranked.append((score, row))
    semantic = [row for _, row in sorted(ranked, key=lambda value: (-value[0], value[1]["locator_id"]))[:30]]
    hits = {}
    for method, rows in (("keyword", keywords), ("semantic", semantic)):
        for rank, row in enumerate(rows, start=1):
            hit = hits.setdefault(row["locator_id"], {**row, "matches": [], "rank": 0.0})
            hit["matches"].append(method)
            hit["rank"] += 1 / (60 + rank)
    return [{key: value for key, value in row.items() if key != "rank"}
            for row in sorted(hits.values(), key=lambda hit: (-hit["rank"], hit["locator_id"]))[:40]]
