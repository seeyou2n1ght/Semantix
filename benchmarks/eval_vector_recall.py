"""Measure top-45 vector recall before and after adding a legacy ANN index."""
from contextlib import closing
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import pyarrow as pa

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from services.retrieval_service import RetrievalService
from storage.lancedb_storage import LanceDBStorage


ROWS = 16_384
QUERIES = 64
TOP_K = 45


def unit(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


def evaluate(storage, rng):
    dim = storage.dim
    centers = unit(rng.standard_normal((512, dim), dtype=np.float32))

    def sample(n):
        noise = rng.standard_normal((n, dim), dtype=np.float32) * np.float32(2.5 / np.sqrt(dim))
        return unit(centers[np.arange(n) % len(centers)] + noise)

    vectors = sample(ROWS)
    queries = sample(QUERIES).tolist()
    paths = [f"p{i}.md" for i in range(ROWS)]
    table = storage.table
    table.add(pa.Table.from_pydict({
        "vault_id": ["test"] * ROWS, "path": paths, "chunk_index": np.zeros(ROWS, dtype=np.int32),
        "vector": pa.FixedSizeListArray.from_arrays(pa.array(vectors.ravel()), dim),
        "text": ["term"] * ROWS, "parent_text": ["text"] * ROWS, "full_path": paths,
        "tags": [[]] * ROWS, "links": [[]] * ROWS, "fts_tokens": ["term"] * ROWS,
    }, schema=table.schema))
    storage.ensure_query_indices()
    if table.list_indices():
        raise AssertionError("Unexpected index created during maintenance")
    service = RetrievalService(storage)

    def search(q, legacy=False):
        if legacy:
            result = table.search(q).metric("cosine").where("vault_id = 'test'").limit(80).to_arrow()
            return result.column("path").to_pylist()[:TOP_K]
        warnings = []
        hits = service.retrieve_candidates("test", q, candidate_limit=TOP_K, warnings=warnings)
        if warnings or len(hits) != TOP_K:
            raise AssertionError(f"Incomplete retrieval: {warnings}")
        return [hit.path for hit in hits]

    reference = [search(q) for q in queries]
    table.create_index(metric="cosine", vector_column_name="vector", index_type="IVF_HNSW_SQ", replace=False)
    storage.ensure_query_indices()
    if not any("vector" in index.columns for index in table.list_indices()):
        raise AssertionError("Legacy vector index must survive maintenance")
    overlaps, times = [], []
    for q, expected in zip(queries, reference):
        legacy = search(q, legacy=True)
        overlaps.append(len(set(legacy) & set(expected)) / TOP_K)
        t = perf_counter()
        actual = search(q)
        times.append(1000 * (perf_counter() - t))
        if actual != expected:
            raise AssertionError(f"Exact candidate order changed at query {len(overlaps)}")
    return dict(dim=dim, rows=ROWS, exact_orders=len(times), legacy_overlap_at_45=np.mean(overlaps),
                service_p50_ms=np.median(times), service_p95_ms=np.percentile(times, 95, method="higher"))


if __name__ == "__main__":
    rng = np.random.default_rng(20261229)
    for dim in (512, 1024):
        with TemporaryDirectory(prefix="semantix-ann-") as tmp, closing(LanceDBStorage(tmp, dim=dim)) as storage:
            print(json.dumps(evaluate(storage, rng)))
