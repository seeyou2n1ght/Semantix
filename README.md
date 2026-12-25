# Semantix

**Local-first semantic retrieval and inspiration discovery for Obsidian.**

Semantix runs beside your editor and surfaces two streams from your own vault—powered entirely by local models on your machine:

- **Related**: Notes most directly relevant to what you are writing or searching right now.
- **Discover**: Unlinked, semantically distinct notes and 2-hop concept bridges (directory-structure agnostic) to spark unexpected connections.

> Version: `v0.19.0` · Desktop Obsidian `1.8.7+` (`isDesktopOnly: true`) · [中文使用指南 (README.zh-CN.md)](README.zh-CN.md)

---

## Core Capabilities

- **Paragraph Focus & Whole-Note Scan**: Follows the paragraph around your cursor (or text selection) while you write, or click **Scan Note** to analyze an entire note in a single pass.
- **Active Semantic Search**: Type any concept or half-remembered idea in the sidebar search box; press `Esc` or clear to return to live writing focus.
- **Interactive Context Chips & Feedback Loop**: See the top keywords driving current results—click a chip to narrow your search, click `×` to hide a noisy term for the session, or dismiss twice / `Shift+Click ×` to permanently suppress it in Focus suggestions (editable in Settings, without blocking active search).
- **Hardware-Adaptive Local Models**:
  - **NVIDIA GPU (`gpu_m3`, auto on CUDA)**: `BAAI/bge-m3` (1024-dim, FP16) + `BAAI/bge-reranker-v2-m3` (FP16) for strong bilingual (Chinese/English), code, and long-context retrieval.
  - **CPU (`cpu_light`, auto on CPU-only machines)**: `BAAI/bge-small-zh-v1.5` (512-dim, FP32) + `BAAI/bge-reranker-base` (FFN dynamic INT8 on CPU by default, toggleable to FP32 via `SEMANTIX_CPU_INT8=0`) for lower memory usage and faster CPU reranking.
  - Switch profiles anytime in the **Semantix service and connection card** in Settings.
- **Vault Isolation & Safe Storage Reclaim**: Multiple vaults safely share one engine (every query and write is strictly vault-scoped). Manual **Optimize storage** reclaims old snapshots older than a safe 60-second active-reader window without risking concurrent reads.
- **Multi-Device Sync Safe**: Retrieval preferences (ranking quality, exclusions, stopwords, etc.) stay in `.obsidian/plugins/semantix/data.json` so they sync cleanly across devices, while machine-specific engine settings (mode, URL, API token, backend path, auto-start, model profile) and incremental index signatures are stored locally per device (Obsidian local storage + IndexedDB) and never overwrite other machines.

---

## Quick Start

### 1. Set Up the Companion Engine

Requires **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)**.

```bash
cd engine
uv sync --locked
```

*(Optional, recommended for first run or offline use)* Pre-download local model weights for your active profile (at runtime, missing reranker models are only downloaded on demand when using `Balanced` or `High quality`, never in `Fast` mode):

```bash
uv run python scripts/download_models.py                  # auto-matches current hardware via hf-mirror.com
uv run python scripts/download_models.py --profile cpu_light --skip-reranker  # CPU Fast mode only
uv run python scripts/download_models.py --no-mirror
```

To run the engine manually (listens on `http://127.0.0.1:8000` by default):

```bash
uv run python main.py
```

### 2. Install the Obsidian Plugin

- **From Obsidian Community Plugins (Recommended)**: Open Obsidian **Settings → Community plugins → Browse**, search for **Semantix**, then click **Install** and **Enable**.
  > Note: Obsidian Community Plugins only installs the plugin assets (`main.js`, `manifest.json`, `styles.css`). You still need the local `engine/` folder (via `git clone` or downloading the repository archive) or a private remote engine URL.
- **From Releases**: Download `main.js`, `manifest.json`, and `styles.css` from [GitHub Releases](https://github.com/seeyou2n1ght/Semantix/releases) into `<YourVault>/.obsidian/plugins/semantix/`, then enable **Semantix** in Obsidian Community Plugins.
- **From Source**: Run `npm ci && npm run build`, then copy `main.js`, `manifest.json`, and `styles.css` into your vault's plugin folder.

### 3. Connect & Index

1. Open **Settings → Semantix**.
2. To let Obsidian auto-start and stop the engine, use the **Service Engine & Connectivity** card in Semantix Settings and set **Backend project path** to your local `engine/` folder.
3. Once status turns **Ready**, Semantix reconciles and indexes your vault automatically in the background (or click **Rebuild Index** anytime).

---

## Engine Environment Variables

Daily options live in Obsidian Settings. For custom deployments or remote engines, the Python sidecar supports:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SEMANTIX_MODEL_PROFILE` | `auto` | Model profile: `auto`, `gpu_m3`, or `cpu_light`. |
| `SEMANTIX_EMBEDDING_MODEL` | *(from profile)* | Override the embedding model ID (e.g. `BAAI/bge-m3`). |
| `SEMANTIX_RERANKER_MODEL` | *(from profile)* | Override the reranker model ID (e.g. `BAAI/bge-reranker-v2-m3`). |
| `SEMANTIX_USE_FP16` | `auto` | Set `1` or `0` to force/disable FP16 on CUDA. |
| `SEMANTIX_INFERENCE_BACKEND` | `auto` | Inference backend: `auto` (ONNX Runtime fused FP32 embedding on CPU + fastest reranker per hardware), `onnx`, or `torch`. |
| `SEMANTIX_CPU_INT8` | `1` | Set `1` or `0` to enable/disable selective FFN-only dynamic INT8 quantization for CPU rerankers (`int8_ffn` vs `fp32`). |
| `SEMANTIX_CPU_THREADS` | `0` *(auto)* | Explicit PyTorch CPU intra-op thread count (`0` auto-tunes up to 16 logical CPUs when `OMP_NUM_THREADS`/`MKL_NUM_THREADS` are unset). |
| `SEMANTIX_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` only on a trusted LAN with a token). |
| `SEMANTIX_PORT` | `8000` | HTTP server port. |
| `SEMANTIX_DB_PATH` | `engine/semantix_lance` | Directory for the LanceDB index and lexical stats. |
| `SEMANTIX_MODELS_DIR` | `engine/models` | Directory for local HuggingFace model weights (`hub/`) and fused ONNX graphs (`onnx/`). |
| `SEMANTIX_API_TOKEN` | *(empty)* | Shared secret required in `X-Semantix-Token` on all requests (recommended for remote engines). |
| `SEMANTIX_ALLOWED_ORIGINS` | `app://obsidian.md,capacitor://localhost,http://localhost` | Comma-separated CORS origins. |
| `SEMANTIX_LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `SEMANTIX_PARENT_PID` | *(unset)* | Set automatically by the plugin so the sidecar exits cleanly with Obsidian. |
| `SEMANTIX_WATCHDOG_TIMEOUT` | `600` | Idle watchdog timeout in seconds when managed as a sidecar (`<=0` disables). |
| `SEMANTIX_IDLE_UNLOAD_SECONDS` | `0` | Optional idle threshold in seconds before unloading the reranker to reclaim RAM/VRAM (`0` disables; reloads automatically on next reranked search). |

---

## Boundaries & Non-Goals

- **Desktop Obsidian only**: Mobile Obsidian is not supported (local model inference requires the desktop Python sidecar).
- **No cloud service**: All notes, embeddings, and indexes remain strictly local unless you configure your own private remote engine.
- **Not a general-purpose vector DB or knowledge graph**: Built solely around Obsidian Markdown writing and retrieval workflows.
- **Model dimension changes require rebuilding the index**: Switching between 512-dim (`cpu_light`) and 1024-dim (`gpu_m3`) models changes vector dimensions. Semantix never silently deletes your database—it displays a clear warning and requires a two-step confirmation in Settings to recreate and rebuild safely.

---

## Troubleshooting

- **First run seems slow**: Model weights are downloading to `engine/models/hub/` (overridable via `SEMANTIX_MODELS_DIR`). Run `cd engine && uv run python scripts/download_models.py` once to see progress directly.
- **"Index rebuild required" banner**: Appears when upgrading from `0.13.x` to `0.14.0` on a GPU or switching model profiles. Follow the two-step rebuild prompt in **Settings → Semantix**.
- **Disk usage grew after rebuilds or bulk edits**: Open **Settings → Semantix → Advanced & Maintenance → Storage Maintenance** and click **Optimize storage** to safely prune old snapshots and report the reclaimed space.
- **Debugging connection or startup issues**: Open **Settings → Semantix → Advanced & Maintenance → Storage & Diagnostics**, optionally toggle **Debug logging (this device)**, and click **Copy diagnostic report** (automatically redacts API tokens and includes recent plugin & engine logs).

---

## Project Docs

- Agent execution guide: [AGENTS.md](AGENTS.md)
- Architecture & HTTP/storage contracts: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Design decisions (ADRs): [docs/DECISION.md](docs/DECISION.md)
- Retrieval benchmarks: [benchmarks/README.md](benchmarks/README.md)
- Current status & open gaps: [docs/PROGRESS.md](docs/PROGRESS.md)

## License

MIT
