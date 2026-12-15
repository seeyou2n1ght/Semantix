# Semantix Testing & Verification Guide

A change is ready only when the relevant automated checks pass with current output and zero hidden warnings. Always distinguish between automated regression verification, offline benchmark measurement, and live Obsidian host verification.

## 1. Quick Verification Commands

### Plugin (TypeScript / Node 22)

```powershell
npm run lint
npm exec tsc -- --noEmit --skipLibCheck --types obsidian
npm run build
npm run check:release
```

### Frontend Regression Tests (`tests/`)

Every top-level suite runs in CI (`.github/workflows/lint.yml` and `.github/workflows/release.yml`):

```powershell
node tests/indexing.cjs
node tests/index-consistency.cjs
node tests/radar-ux.cjs
node tests/radar-state.cjs
node tests/service-manager.cjs
node tests/plugin-lifecycle.cjs
node tests/api-health.cjs
node tests/card-hover-hints.cjs
node tests/regressions.cjs
```

> Note: `tests/radar-state.cjs` also loads and executes `highlights.cjs`, `active-search-and-chips.cjs`, `source-location.cjs`, and `note-scan.cjs`.

### Companion Engine (Python 3.11+ / `uv`)

```powershell
cd engine
uv sync --locked
uv run pytest
```

`engine/tests/conftest.py` isolates every pytest run into a temporary LanceDB directory and cleans it up on teardown—it never touches your production `engine/semantix_lance` database.

### Offline Retrieval Benchmark (when changing chunking, retrieval, ranking, or models)

```powershell
cd engine
uv run python ../benchmarks/eval_retrieval.py --modes fast balanced high_quality
```

See [benchmarks/README.md](../benchmarks/README.md) for metric definitions and baselines.

---

## 2. Behavioral Coverage Matrix

| Area | Suites | What Must Hold |
| --- | --- | --- |
| **Vault isolation & index integrity** | `engine/tests/test_consistency.py`, `test_storage_maintenance.py`, `test_regressions.py`, `tests/indexing.cjs`, `tests/index-consistency.cjs` | All queries and deletes stay scoped to `vault_id`; encoding failures retain previous valid chunks; startup/reconnect reconciliation detects changes and removes obsolete paths; clear/rebuild/reconcile stay mutually exclusive. |
| **Schema safety & storage cleanup** | `engine/tests/test_regressions.py`, `tests/regressions.cjs`, `tests/api-health.cjs` | Dimension mismatches report `requires_rebuild: true` without silent deletion; two-step schema recreate rejects healthy DBs with HTTP `409`; repeated `optimize_database()` calls never bloat disk space; `reclaim_now` enforces `grace_seconds >= 60` and `delete_unverified=False`. |
| **Retrieval, ranking & lexical IDF** | `engine/tests/test_radar.py`, `test_retrieval_contracts.py`, `test_retrieval_quality.py`, `test_ranking_config.py`, `test_ranking_candidates.py`, `test_lexical.py`, `test_token_contract.py`, `test_stopword_persistence.py`, `test_chunker.py`, `test_arrow_rows.py` | Parallel Vector + FTS recall, continuous Vault IDF, technical symbol preservation (`C++`, `C#`, `Next.js`), Chinese/English discourse stopwords, single-pass `/search/note-scan`, degraded reranker fallback warnings, and exact `ranking_config.py` constants. |
| **Model profiles & device selection** | `engine/tests/test_reranker_config.py`, `test_device_service.py`, `test_smoke.py` | Hardware-adaptive `gpu_m3` / `cpu_light` selection, pinned revisions, FP16/FP32 options, and synchronized `package.json` / `engine` version numbers. |
| **Radar UX, freshness & sidecar** | `tests/radar-state.cjs`, `tests/radar-ux.cjs`, `tests/card-hover-hints.cjs`, `tests/service-manager.cjs`, `tests/plugin-lifecycle.cjs`, `tests/regressions.cjs` | Stale `context_id` rejection, Active Search + Context Chips + Ignore flow, `127.0.0.1` migration preserving signatures, HTTP timeouts, no overlapping tooltip on cards, multi-panel sync, and bounded 3-attempt crash recovery. |

---

## 3. Release Verification Checklist

Before bumping a version or publishing a release:

1. Bump version exclusively via `npm run version -- [patch|minor|major]`.
2. Run all Plugin checks (`lint`, `tsc`, `build`, `check:release`, and all 9 top-level `tests/*.cjs`).
3. Run `cd engine; uv sync --locked; uv run pytest` with zero warnings and zero failures.
4. Confirm `git diff --check` is clean and no unintended files or build artifacts are staged.
5. For UI, editor, or lifecycle changes, record honestly whether live Obsidian desktop verification was performed or remains open.
