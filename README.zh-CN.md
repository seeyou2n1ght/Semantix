# Semantix 中文使用指南

**专为 Obsidian 打造的本地优先语义检索与灵感发现插件。**

Semantix 运行在你的编辑器侧边栏，在你写作或查找资料时，完全依赖本地模型提供两条清晰的内容线索：

- **强相关（Related）**：与当前段落或搜索意图最直接相关的笔记。
- **跨界发现（Discover）**：尚未建链的远距离语义关联与 2-hop 概念共引笔记（不依赖文件夹层级结构），用来激发跨主题联想。

> 当前版本：`v0.19.0` · 仅支持桌面端 Obsidian `1.8.7+` · [English README](README.md)

---

## 核心能力

- **段落实时跟随 + 一键全文扫描**：写作或移动光标时自动围绕当前段落（或选中文本）刷新推荐；点击 **扫描全文（Scan Note）** 可一次性分析整篇长文并聚合跨段落关联。
- **侧边栏主动语义搜索**：想到任何模糊概念直接输入即可搜全库；按 `Esc` 或清空输入框立即回到写作跟随模式。
- **可交互关键词标签与自学习降噪（Context Chips）**：自动过滤模板标题与低价值口语词，展示驱动当前推荐的核心词条——**点击词条**立刻围绕该词深入搜索；**点击 `×`** 本次隐藏，累计隐藏两次或 **`Shift+点击 ×`** 自动加入「隐藏的跟随关键词」持久化同步（可随时在设置中恢复，且不影响主动搜索）。
- **按硬件自动匹配本地模型**：
  - **NVIDIA 显卡（`gpu_m3`，自动启用）**：`BAAI/bge-m3`（1024 维 FP16）+ `BAAI/bge-reranker-v2-m3`（FP16），中英双语、代码与长文理解能力更强。
  - **纯 CPU 设备（`cpu_light`，自动启用）**：`BAAI/bge-small-zh-v1.5`（512 维 FP32）+ `BAAI/bge-reranker-base`（CPU 默认启用 FFN 选择性动态 INT8 量化以加速精排，可通过 `SEMANTIX_CPU_INT8=0` 回退 FP32），内存占用更轻、响应更快。
  - 随时可在设置中的 **Semantix 服务与连接卡** 切换。
- **多库严格隔离 + 安全存储清理**：多个 Obsidian 仓库可安全共用同一本地引擎；手动点击 **优化存储空间** 会保留 60 秒安全读写窗口，立即回收旧版本空间而不影响正在进行的检索。
- **多设备配置同步友好**：写作与检索偏好（质量策略、排除规则、停用词等）留在 `data.json` 随仓库同步；服务引擎与连接配置（运行模式、地址、API 令牌、后端路径、自启开关、模型档位）与增量索引签名仅保存在当前设备（Obsidian 本机存储 + IndexedDB），跨设备同步时独显机与纯 CPU 机互不覆盖、不产生同步冲突。

---

## 快速上手

### 1. 准备本地计算引擎

前置环境：**Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/)**。

```bash
cd engine
uv sync --locked
```

建议首次使用前按当前设备需求预下载模型（运行时引擎仅在本地已有缓存时才启动预热精排；未缓存时仅在 `平衡` / `精准` 检索首次需要精排时按需下载，`快速` 模式永远不会下载精排模型；默认通过 `hf-mirror.com` 加速，海外网络可加 `--no-mirror`）：

```bash
uv run python scripts/download_models.py                                      # 自动按当前硬件档位下载
uv run python scripts/download_models.py --profile cpu_light --skip-reranker  # 纯 CPU 快速模式仅下载向量模型
```

如需手动启动后端（默认监听 `http://127.0.0.1:8000`）：

```bash
uv run python main.py
```

### 2. 安装并启用插件

- **通过 Obsidian 官方社区插件市场安装（推荐）**：在 Obsidian **设置 → 第三方插件 → 浏览** 中搜索 **Semantix**，点击安装并启用。
  > 提示：Obsidian 官方插件市场仅分发插件前端文件（`main.js`、`manifest.json`、`styles.css`），不含本地计算引擎。若使用本地模式，仍需先 `git clone` 或下载仓库源码压缩包获取 `engine/` 目录（或直接连接已部署的私有远程引擎）。
- **通过 GitHub Release 手动安装**：从 [GitHub Releases](https://github.com/seeyou2n1ght/Semantix/releases) 下载 `main.js`、`manifest.json`、`styles.css`，放入 `<你的仓库>/.obsidian/plugins/semantix/`，在 Obsidian **设置 → 第三方插件** 中启用 **Semantix**。
- **从源码构建**：在仓库根目录执行 `npm ci && npm run build`，将生成的三个文件复制到插件目录。

### 3. 连接与建库

1. 打开 **设置 → Semantix**。
2. 如需让 Obsidian 自动启停引擎，在 Semantix 设置的 **服务引擎与连接** 卡片中，将 **后端代码路径** 设为本地 `engine/` 目录。
3. 顶部状态变为 **就绪（Ready）** 后，插件会自动在后台核对并索引你的笔记库（也可随时手动点击 **重建索引**）。

---

## 已知边界与刻意不做（Non-Goals）

- **仅支持桌面端 Obsidian**：本地模型推理依赖桌面端 Python 引擎，不支持移动端。
- **不提供云端托管服务**：所有笔记、向量与索引默认只保存在你的本机（如需跨设备，可自行部署私有远程引擎并配置 API Token）。
- **不做通用向量数据库或知识图谱平台**：聚焦于 Obsidian 写作与语义检索场景，保持轻量可维护。
- **切换不同维度的模型必须重建索引**：在 512 维（`cpu_light`）与 1024 维（`gpu_m3`）模型间切换或从 `0.13.x` 升级到 `0.14.0` 时，Semantix **绝不会悄悄删库**，而是给出醒目提示，按设置页的两步确认即可安全重建。

---

## 常见问题

- **首次启动等待较久**：引擎正在下载本地模型权重至 `engine/models/hub/`（可通过 `SEMANTIX_MODELS_DIR` 自定义），可先执行 `cd engine && uv run python scripts/download_models.py` 直观看到进度。
- **侧边栏提示“需要重建索引”**：通常是切换了模型配置或升级了新版高维模型，前往 **设置 → Semantix** 按两步确认重建即可。
- **多次编辑或重建后目录占用变大**：前往 **设置 → Semantix → 高级与维护 → 存储维护** 点击 **优化存储空间**，系统会安全清理旧版本并汇报释放的空间大小。
- **排查启动或连接异常**：前往 **设置 → Semantix → 高级与维护**，可开启 **调试日志（仅本机）** 并点击 **复制诊断报告**（自动脱敏 API 令牌，附带近期插件日志与引擎输出）。
- **环境变量与远程部署参数**：全部 `SEMANTIX_*` 环境变量定义统一维护在英文主文档的 [Engine Environment Variables](README.md#engine-environment-variables)（避免双份参数表漂移）。
