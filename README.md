# Semantix

Semantix finds notes related to the text you are writing in Obsidian. The Python engine processes your notes and queries locally by default. If you configure a private remote engine, the plugin sends text to that server for indexing and search.

> Version: `v0.19.1` · Obsidian desktop 1.8.7 or later · [中文使用指南](README.zh-CN.md)

## Find notes

- **Focus** uses your selection or the paragraph near the cursor. **Related** lists direct matches. **Discover** suggests notes without a direct link using shared references, uncommon tags and semantic similarity. Folder location does not affect the score.
- **Search** in the sidebar accepts keywords or a phrase. All search results appear in Related. Clear the field or press `Esc` to resume Focus.
- **Scan Note** combines matches across the note. The plugin sends up to 20 parts per request and shows progress for longer notes. Cancelling leaves the results already received.
- Click a keyword to search for it. Click `×` to dismiss it. Dismiss twice or use `Shift+Click ×` to hide it in Focus until restored in Settings. Search still accepts the term.

## Install and connect

### 1. Prepare the engine

Local use requires Python 3.11 or later, [uv](https://docs.astral.sh/uv/) and the `engine/` folder from this repository. Start in the repository root.

```bash
cd engine
uv sync --locked
```

For a compatible NVIDIA GPU, use `uv sync --locked --extra gpu` to install the configured CUDA build of PyTorch. The engine checks device availability at runtime. Selecting a model profile alone does not enable CUDA.

The engine needs embedding weights on first use. It preloads the reranker only if cached locally. Balanced and High quality can download a missing reranker on demand. Fast does not require that download.

To download weights in advance, run the following command in `engine/`. The download script uses `hf-mirror.com` by default. Add `--no-mirror` to disable it.

```bash
uv run --no-sync python scripts/download_models.py
```

For CPU Fast mode alone, add `--profile cpu_light --skip-reranker`. To start manually, run `uv run --no-sync python main.py`. The default address is `http://127.0.0.1:8000`.

### 2. Install the desktop plugin

Plugin packages contain only the Obsidian files. If you use a private remote engine, skip the local engine installation.

- Search for Semantix under **Settings → Community plugins → Browse**. Install and enable it if listed.
- For manual installation, copy `main.js`, `manifest.json` and `styles.css` from [GitHub Releases](https://github.com/seeyou2n1ght/Semantix/releases) into `<vault>/.obsidian/plugins/semantix/` and enable Semantix.
- To build from source, run `npm ci` and `npm run build` in the repository root, then copy the same three files.

### 3. Connect a vault

Open **Settings → Semantix**. For a plugin-managed engine, enter the full path to `engine/` and enable automatic startup. For a remote engine, enter the address and token. Once the engine is ready, the plugin checks the existing index and updates it in the background.

### Update the engine

The plugin and engine share a release number and are installed separately. The plugin reads the running engine version on connection. If it falls below the recommended release, you get one reminder per plugin session. Plugin-only releases keep the previous recommendation. The reminder does not block use or install anything.

Open **Settings → Semantix → How to update**. For a remote engine, ask the administrator to update and restart it. For a local engine, stop it, preserve your index, models and local configuration, and update the `engine/` source to the plugin's release. Sync dependencies as above and start the engine again. Select **Check connection** or wait for the next automatic check. The reminder clears once the engine meets the recommendation.

## Models and storage

| Automatic selection | Profile | Embedding model | Reranker |
| --- | --- | --- | --- |
| CUDA available | `gpu_m3` | `BAAI/bge-m3`, 1024 dimensions | `BAAI/bge-reranker-v2-m3` |
| Other devices | `cpu_light` | `BAAI/bge-small-zh-v1.5`, 512 dimensions | `BAAI/bge-reranker-base` |

- CUDA defaults to FP16. Compatible BGE-M3 models cache up to eight query graphs. Building each graph adds initial latency and uses GPU memory. CPU inference prefers ONNX FP32 embedding. On supported CPUs, tracing the padded INT8 reranker adds work at load time. The switches below disable these options independently.
- Exact cosine search is scoped to the current vault. Existing approximate indexes remain on disk and are bypassed. This needs no rebuild and can take longer on large vaults.
- **Check which vaults share the database before switching dimensions.** An ordinary rebuild updates one vault. Confirming schema recreation after a dimension change removes old vectors for every vault in the database. Reindex each affected vault. Markdown files are unchanged.
- Retrieval preferences can sync through the plugin's `data.json`. Connection details, model profile and debug logging stay on the device. Incremental indexing signatures live in local IndexedDB.

## Engine Environment Variables

Set these variables in the environment of the engine process. For a plugin-managed engine, the plugin passes the selected model profile at startup.

| Variable | Default | Purpose |
| --- | --- | --- |
| `SEMANTIX_MODEL_PROFILE` | `auto` | Choose `auto`, `gpu_m3`, or `cpu_light`. |
| `SEMANTIX_EMBEDDING_MODEL` | *(from profile)* | Override the embedding model ID (e.g. `BAAI/bge-m3`). |
| `SEMANTIX_RERANKER_MODEL` | *(from profile)* | Override the reranker model ID (e.g. `BAAI/bge-reranker-v2-m3`). |
| `SEMANTIX_CPU_TRACE` | `1` | Trace padded BGE reranker-base batches on oneDNN with FFN INT8. Adds startup work. Set to 0 to use eager PyTorch. |
| `SEMANTIX_CUDA_GRAPHS` | `1` | Replay frequent padded single-query lengths on compatible CUDA FP16 BGE-M3 models. Up to eight graphs, one-time capture cost per length. Set to 0 to disable. |
| `SEMANTIX_USE_FP16` | `1` | Allow FP16 when the profile supports it. Set `0` to disable. |
| `SEMANTIX_INFERENCE_BACKEND` | `auto` | Choose `auto`, `onnx` or `torch`. On CPU, `auto` prefers ONNX embedding and PyTorch reranking unless CoreML is available. |
| `SEMANTIX_CPU_INT8` | `1` | Set `1` or `0` to enable/disable CPU reranker INT8 quantization. PyTorch quantizes feed-forward layers only. |
| `SEMANTIX_CPU_THREADS` | `0` *(auto)* | Explicit PyTorch CPU intra-op thread count (`0` auto-tunes up to 16 logical CPUs when `OMP_NUM_THREADS`/`MKL_NUM_THREADS` are unset). |
| `SEMANTIX_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` only on a trusted LAN with a token). |
| `SEMANTIX_PORT` | `8000` | HTTP server port. |
| `SEMANTIX_DB_PATH` | `engine/semantix_lance` | Directory for the LanceDB index and lexical stats. |
| `SEMANTIX_MODELS_DIR` | `engine/models` | Directory for local HuggingFace model weights (`hub/`) and fused ONNX graphs (`onnx/`). |
| `SEMANTIX_API_TOKEN` | *(empty)* | Shared secret required in `X-Semantix-Token` on all requests (recommended for remote engines). |
| `SEMANTIX_ALLOWED_ORIGINS` | `http://localhost,http://127.0.0.1,app://obsidian.md,capacitor://localhost` | Comma-separated CORS origins. |
| `SEMANTIX_LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `SEMANTIX_PARENT_PID` | *(unset)* | Set automatically by the plugin so the sidecar exits cleanly with Obsidian. |
| `SEMANTIX_WATCHDOG_TIMEOUT` | `600` | Idle watchdog timeout in seconds when managed as a sidecar (`<=0` disables). |
| `SEMANTIX_IDLE_UNLOAD_SECONDS` | `0` | Optional idle threshold in seconds before unloading the reranker to reclaim memory. Zero disables unloading. The next reranked search reloads it. |

## Troubleshooting

- For slow initial startup, use the download script to see progress. Model files default to `engine/models/`.
- For connection issues, enable local debug logging under **Advanced & Maintenance** and copy the diagnostic report. The plugin redacts API tokens. Review paths and messages before sharing.
- If the index grows after bulk edits, use **Optimize storage** to reclaim old versions. The engine retains at least the last 60 seconds of history. Reclaimed space depends on which versions are eligible.

## Project docs

[Architecture](docs/ARCHITECTURE.md) · [Decisions](docs/DECISION.md) · [Benchmarks](benchmarks/README.md) · [Project status](docs/PROGRESS.md) · [Development checks](AGENTS.md) · [Release guide](docs/RELEASE.md)

## License

[MIT](LICENSE)
