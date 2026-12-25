# Semantix Engine Guide (`engine/`)

Local constraints for modifying the Python FastAPI + LanceDB sidecar. Loaded on demand when touching `engine/`.

## Hard Constraints
- **Model singletons**: Never instantiate `SentenceTransformer` or `CrossEncoder` in business logic; reuse `EmbeddingService` and `RerankerService`.
- **Config SSOT**: Put ranking thresholds, weights, and budgets only in `engine/config/ranking_config.py`; put model profiles, revisions, and precision rules only in `engine/config/model_config.py`.
- **LanceDB maintenance pitfall**: Never call unconditional `table.optimize()` inside active retention windows (LanceDB 0.29.2 duplicates FTS indices and doubles disk usage). Keep `delete_unverified=False`, enforce `grace_seconds >= 60` for manual reclaim, and optimize FTS indices independently via `ds.optimize.optimize_indices()`.
- **Schema safety**: Vector dimension mismatches must surface `requires_rebuild=True` in `/health` and recover only via the guarded two-step `/index/recreate-schema/*` endpoints (HTTP `409` when healthy).
- **Scheduling & lifecycle hygiene**: Register high-priority query waiters *before* contending for inference locks; preserve native GPU/CPU batch sizes and length bucketing during batch indexing; pair throttled dirty flags (FTS/IDF) with trailing timers so final writes are never dropped; avoid dead shutdown branches or `TerminateProcess` bypassing FastAPI `lifespan`.
- **Test isolation**: All pytest runs must stay inside `conftest.py` / `tmp_path` temporary directories—never read or mutate `engine/semantix_lance`.

## Commands
- Sync & test: `cd engine; uv sync --locked; uv run pytest`
- Retrieval benchmark (when changing chunking, retrieval, ranking, or models): `cd engine; uv run python ../benchmarks/eval_retrieval.py --modes fast,balanced,high_quality`
