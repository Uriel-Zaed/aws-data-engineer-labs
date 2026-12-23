"""Small made-up product vectors. A real system would get them from an embedding model."""

import numpy as np
import pandas as pd

from labs_common.store import CATEGORIES

DIMENSIONS = len(CATEGORIES) + 2


def embeddings(products: pd.DataFrame, seed: int = 7) -> np.ndarray:
    """One vector per product: its category gives the direction, noise makes it unique."""
    rng = np.random.default_rng(seed)
    vectors = rng.normal(0, 0.15, (len(products), DIMENSIONS))
    category = products["category"].map(CATEGORIES.index).to_numpy()
    vectors[np.arange(len(products)), category] += 1
    return (vectors / np.linalg.norm(vectors, axis=1, keepdims=True)).round(4)


def to_literal(vector: np.ndarray) -> str:
    """The way pgvector writes a vector: [0.1,0.2]"""
    return "[" + ",".join(f"{x:.4f}" for x in vector) + "]"


def nearest(
    vectors: np.ndarray, query: np.ndarray, how_many: int, allowed: np.ndarray
) -> list[int]:
    """The exact answer by brute force: product IDs by cosine distance, closest first."""
    similarity = vectors @ query / np.linalg.norm(vectors, axis=1) / np.linalg.norm(query)
    distance = np.where(allowed, 1 - similarity, np.inf)
    order = np.argsort(distance)[: min(how_many, int(allowed.sum()))]
    return [int(position) + 1 for position in order]  # product IDs start at 1
