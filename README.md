# Semantix

**Local-first semantic retrieval and inspiration discovery for Obsidian.**

Semantix runs quietly beside your editor and surfaces two distinct views of your vault—all powered by local models on your own machine:

- **Related**: The notes most directly relevant to what you are writing or searching right now.
- **Discover**: Relevant yet diverse notes from other contexts or folders to spark unexpected connections.

All notes, indexes, and model inference stay completely local unless you explicitly connect to your own private remote engine.

> **Version**: 当前版本：`v0.14.0` · Desktop Obsidian only (`isDesktopOnly: true`) · Companion Python engine included under `engine/`.
>
> Looking for Chinese documentation? [跳到中文说明](#中文说明)

---

## Highlights

- **Paragraph Focus & Whole-Note Scan**: Automatically follows the paragraph around your cursor (or selected text) while you write, or click **Scan Note** to analyze an entire long note in one pass.
- **Active Semantic Search**: Type any idea, phrase, or half-remembered concept directly into the sidebar search box. Press `Esc` or clear the box to return immediately to live writing focus.
- **Interactive Context Chips**: See the exact keywords driving your current results. Click a chip to narrow your search around that term, or click `×` to temporarily mute a noisy word during your session.
- **One-Click Noise Control**: Dismiss an irrelevant suggestion card right from the sidebar without leaving your note.
- **Hardware-Adaptive Local Models**:
  - **CUDA GPU (`gpu_m3`, automatic on NVIDIA GPUs)**: Uses `BAAI/bge-m3` (1024-dim, FP16) + `BAAI/bge-reranker-v2-m3` (FP16) for strong bilingual (Chinese/English), code, and long-context understanding.
  - **CPU (`cpu_light`, automatic on CPU-only machines)**: Uses `BAAI/bge-small-zh-v1.5` (512-dim, FP32) + `BAAI/bge-reranker-base` (FP32) for lighter memory footprint and faster CPU response.
  - Switch profiles anytime in **Settings → Advanced & Maintenance → Model profile** (with guided, safe index rebuild when vector dimensions change).
- **Vault Isolation & Safe Storage**: Multiple Obsidian vaults can share one engine safely—every search, index update, and deletion is strictly scoped to its vault. Built-in storage cleanup reclaims disk space safely without breaking active reads.

---

## Quick Start

### 1. Prepare the Local Companion Engine

Prerequisites: **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)**.

```bash
cd engine
uv sync --locked
```

> **Optional — Pre-download models (recommended for first run or offline use)**:
> ```bash
> uv run python scripts/download_models.py
> ```
> By default this uses `hf-mirror.com` for faster downloads in mainland China (pass `--no-mirror` to download directly from Hugging Face, or `--profile gpu_m3` / `--profile cpu_light` to fetch a specific profile).

If you prefer starting the engine manually instead of letting Obsidian manage it:

```bash
cd engine
uv run python main.py
```

By default, the engine listens locally on `http://127.0.0.1:8000`.

### 2. Install the Obsidian Plugin

- **From GitHub Releases**: Download `main.js`, `manifest.json`, and `styles.css` from the latest release into `<YourVault>/.obsidian/plugins/semantix/`, then enable **Semantix** in Obsidian → **Settings → Community plugins**.
- **From Source**:
  ```bash
  npm ci
  npm run build
  ```
  Copy `main.js`, `manifest.json`, and `styles.css` into `<YourVault>/.obsidian/plugins/semantix/`.

### 3. Connect & Build Your First Index

1. Open **Settings → Semantix**.
2. In **Advanced & Maintenance → Service Engine & Connectivity**, set **Backend project path** to your local `engine/` folder if you want Semantix to start and stop the engine automatically with Obsidian (default URL: `http://127.0.0.1:8000`).
3. Once the status indicator turns **Ready**, Semantix automatically reconciles and indexes your vault in the background. You can also click **Rebuild Index** at any time.

---

## Everyday Workflow

| Action | What It Does |
| --- | --- |
| **Write or move cursor** | Updates **Related** and **Discover** around your current paragraph or text selection. |
| **Type in sidebar search box** | Switches to **Active Search** mode with a single unified relevance list. Press `Esc` or click clear to return to live writing focus. |
| **Click a Context Chip** | Immediately searches for that concept across your vault. |
| **Click `×` on a Context Chip** | Temporarily ignores that keyword for the current session and refreshes results. |
| **Click `Scan Note`** | Analyzes the full active note in one unified pass, surfacing notes connected to multiple sections plus diverse **Discover** leads. |
| **Hover a card (`Ctrl/Cmd + Hover`)** | Opens Obsidian's native page preview without blocking the view. |
| **Click / `Shift + Click` a card** | Opens the note in the current pane or a new tab, scrolling to the matched passage when possible. |
| **Link icon on a card** | Inserts a Markdown/Wiki link to that note at your editor cursor. |
| **`×` icon on a card** | Hides that note from future suggestions (managed in Excluded paths). |

---

## Settings Overview

Semantix organizes settings into three clear levels so everyday controls stay uncluttered:

1. **Status & Index Overview (Top)**: Live engine health, active model profile, indexed note count, disk usage, **Check connection**, and **Rebuild Index**.
2. **Daily Settings**:
   - **Ranking quality**: `Fast` (semantic + lexical, lowest latency), `Balanced` *(recommended)*, or `High Quality` (deeper reranking).
   - **Update while writing**: Toggle live refresh as you type and adjust the typing pause delay (`200–2000 ms`).
   - **Results per section**: Number of cards shown per stream (`2–8`).
   - **Excluded paths**: Folders or glob rules excluded from both indexing and recommendations.
3. **Advanced & Maintenance (Collapsible)**:
   - **Engine & Model**: Local sidecar vs. remote engine URL, API token, model profile (`Auto` / `Dual-M3 GPU` / `CPU Light`), auto-start, and process restart controls.
   - **Algorithm & Filtering**: Discover diversity (`MMR λ`), background sync interval, and custom stopwords (extra words excluded from keyword matching and highlights; continuous Vault IDF weighting always runs automatically).
   - **Storage Maintenance**:
     - **History retention days** (default `7` days, minimum `1` day): Controls how long automatic background maintenance keeps previous database versions.
     - **Optimize storage**: Immediately cleans up obsolete history older than a safe 60-second reader window and compacts fragmented storage—reclaiming disk space right away after rebuilds or bulk edits without risking active reads.

> **Upgrading from `v0.13.x` or switching between GPU / CPU model profiles**:
> Changing from a 512-dim model (`cpu_light`) to a 1024-dim model (`gpu_m3`) changes the vector format. Semantix **never silently deletes** your existing index. Instead, it displays a clear warning banner in the sidebar and Settings with a two-step **Reset & Rebuild Index** confirmation so you stay in full control.

---

## Engine Environment Variables

Most users never need to touch environment variables—Settings handles daily options. For custom deployments or remote engines, the Python sidecar supports:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SEMANTIX_MODEL_PROFILE` | `auto` | Model profile: `auto`, `gpu_m3`, or `cpu_light`. |
| `SEMANTIX_EMBEDDING_MODEL` | *(from profile)* | Override the embedding model ID (e.g. `BAAI/bge-m3`). |
| `SEMANTIX_RERANKER_MODEL` | *(from profile)* | Override the reranker model ID (e.g. `BAAI/bge-reranker-v2-m3` or `BAAI/bge-reranker-base`). |
| `SEMANTIX_USE_FP16` | `auto` | Set `1`/`0` to force or disable FP16 precision on CUDA. |
| `SEMANTIX_HOST` | `127.0.0.1` | Bind address for the FastAPI server (`0.0.0.0` only when explicitly exposing on a trusted LAN). |
| `SEMANTIX_PORT` | `8000` | HTTP port for the backend server. |
| `SEMANTIX_DB_PATH` | `engine/semantix_lance` | Directory for the local LanceDB index and lexical stats. |
| `SEMANTIX_API_TOKEN` | *(empty)* | Shared secret required in the `X-Semantix-Token` header when configured (recommended for remote engines). |
| `SEMANTIX_ALLOWED_ORIGINS` | `app://obsidian.md,capacitor://localhost,http://localhost` | Comma-separated CORS origins. |
| `SEMANTIX_LOG_LEVEL` | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `SEMANTIX_PARENT_PID` | *(unset)* | Set automatically by the plugin so the sidecar exits cleanly when Obsidian closes. |
| `SEMANTIX_WATCHDOG_TIMEOUT` | `1800` | Idle watchdog timeout in seconds when managed as a sidecar. |

---

## Troubleshooting & FAQ

- **First startup takes a while**: On first launch, the engine downloads local model weights to your Hugging Face cache. Run `cd engine && uv run python scripts/download_models.py` once to watch download progress clearly.
- **Sidebar shows "Index rebuild required"**: Your active model profile uses a different vector dimension than the existing database (for example, upgrading from `0.13.0` to `0.14.0` on a GPU). Open **Settings → Semantix** and click the guided two-step rebuild button.
- **Disk usage grew after many edits or rebuilds**: Open **Settings → Semantix → Advanced & Maintenance → Storage Maintenance** and click **Optimize storage**. It safely prunes old snapshots older than 60 seconds and reports the exact space reclaimed.
- **Using a remote engine**: Set `SEMANTIX_API_TOKEN` on the remote server, switch **Backend mode** to **Remote** in Settings, and enter your server URL and token.

---

## Documentation for Developers

- Architecture & data contracts: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Testing & verification guide: [docs/TESTING.md](docs/TESTING.md)
- Retrieval benchmark harness: [benchmarks/README.md](benchmarks/README.md)
- Design decisions (ADRs): [docs/DECISION.md](docs/DECISION.md)
- Release history & status: [docs/PROGRESS.md](docs/PROGRESS.md)

---

<a id="中文说明"></a>
## 中文说明

**Semantix** 是一款专为 Obsidian 打造的**本地优先语义检索与灵感发现插件**。它安静地运行在你的编辑器侧边栏，在你写作或查找资料时提供两条清晰的内容线索：

- **强相关（Related）**：与你当前段落或搜索意图最直接相关的笔记。
- **跨界发现（Discover）**：与当前主题有语义联系、但来自不同角度或目录的笔记，用来激发跨主题联想。

所有笔记内容、索引数据和模型推理均在你的本地设备完成，不会上传到任何第三方云端。

### 核心能力

1. **写作实时跟随 + 全文扫描**
   - 写作或移动光标时，自动围绕当前段落（或选中文本）刷新推荐。
   - 点击 **扫描全文（Scan Note）**，一次请求完成整篇长文的跨段落共识聚合与全局多样性筛选。
2. **主动语义搜索**
   - 侧边栏常驻搜索框，想到什么概念、模糊记忆直接输入即可搜全库；按 `Esc` 或清空搜索框立刻回到写作跟随模式。
3. **可交互语义关键词（Context Chips）**
   - 直观展示当前推荐所依赖的核心词条。
   - **点击词条**：立即以该词为核心进行语义搜索；**点击 `×`**：在当前会话中临时屏蔽干扰词并刷新结果。
4. **一键忽略干扰笔记**
   - 卡片右上角支持一键忽略不相关笔记，自动加入排除规则，让推荐越用越准。
5. **按硬件自动适配本地模型**
   - **NVIDIA 显卡（`gpu_m3`，自动启用）**：使用 `BAAI/bge-m3`（1024 维 FP16）+ `BAAI/bge-reranker-v2-m3`（FP16），中英双语、代码与长文理解能力大幅提升。
   - **纯 CPU 设备（`cpu_light`，自动启用）**：使用 `BAAI/bge-small-zh-v1.5`（512 维 FP32）+ `BAAI/bge-reranker-base`（FP32），内存占用更低、响应轻快。
   - 随时可在 **设置 → 高级与维护 → 模型配置** 中手动切换。
6. **多库严格隔离与安全存储优化**
   - 多个 Obsidian 仓库可安全共用同一个本地引擎，索引、检索和清理严格按仓库隔离。
   - 内置存储维护：定时任务按保留天数清理历史版本；手动点击 **优化存储空间** 时使用 60 秒安全读写保护窗口，立即回收重建或批量编辑产生的旧版本空间，不会中断正在进行的检索。

### 快速上手

#### 1. 准备本地计算引擎

前置环境：**Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/)**。

```bash
cd engine
uv sync --locked
```

建议首次使用前先预下载模型，便于查看下载进度（默认使用国内 `hf-mirror.com` 镜像加速，海外环境可加 `--no-mirror`）：

```bash
uv run python scripts/download_models.py
```

如需手动启动引擎（默认监听 `http://127.0.0.1:8000`）：

```bash
uv run python main.py
```

#### 2. 安装并启用插件

- **通过 GitHub Release 安装**：下载最新版本的 `main.js`、`manifest.json`、`styles.css`，放入 `<你的仓库>/.obsidian/plugins/semantix/`，在 Obsidian 的 **设置 → 第三方插件** 中启用 **Semantix**。
- **从源码构建**：在项目根目录执行 `npm ci && npm run build`，将生成的 `main.js`、`manifest.json`、`styles.css` 复制到插件目录。

#### 3. 首次连接与建库

1. 打开 **设置 → Semantix**。
2. 展开底部的 **高级与维护**，将 **后端代码路径** 设为本地的 `engine/` 目录，即可开启随 Obsidian 自动启动与关闭（默认地址 `http://127.0.0.1:8000`）。
3. 顶部状态变为 **就绪（Ready）** 后，插件会自动在后台核对并索引笔记；你也可以随时点击 **重建索引**。

### 设置说明（三层结构）

- **顶部状态与索引概览**：一眼查看引擎健康状态、当前模型配置、已索引笔记数、磁盘占用，以及 **检查连接** 和 **重建索引**。
- **日常设置**：
  - **排序质量**：`极速（Fast）`、`均衡（Balanced，推荐）`、`高质量（High Quality）`。
  - **写作时自动刷新** 与 **输入防抖延迟**（`200–2000 ms`）。
  - **每区显示数量**（`2–8` 张卡片）。
  - **排除路径**：支持目录与通配符规则，同时作用于索引与推荐展示。
- **高级与维护（默认折叠）**：
  - 引擎运行模式（本地托管 / 远程引擎）、模型配置切换、自定义停用词（全库连续 IDF 权重已自动生效，无需再手动维护高频词列表）、探索多样性（`MMR λ`）与存储空间优化。

### 常见问题

- **从 `0.13.x` 升级到 `0.14.0` 后提示需要重建索引？**
  如果你使用的是 NVIDIA 显卡，`0.14.0` 默认升级到了更强的 1024 维 `bge-m3` 向量模型，与旧版 512 维索引格式不同。Semantix 绝不会悄悄删库，而是在侧边栏与设置页给出醒目提示，按界面引导完成两步确认即可安全重建索引。
- **多次编辑或重建后，索引目录占用变大怎么办？**
  打开 **设置 → Semantix → 高级与维护 → 存储维护**，点击 **优化存储空间**。系统会在保留 60 秒读写安全窗口的前提下立即清理过期历史版本，并显示实际释放的空间大小。
- **想把引擎部署在另一台电脑或局域网服务器上？**
  在服务端配置 `SEMANTIX_API_TOKEN`（并在需要时设置 `SEMANTIX_HOST=0.0.0.0`），然后在插件设置中将 **后端模式** 切换为 **远程引擎**，填入地址和 Token 即可。

## License

MIT
