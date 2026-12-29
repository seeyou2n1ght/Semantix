# Semantix 中文使用指南

Semantix 在 Obsidian 侧边栏查找与你正在写的内容相关的笔记。默认由本机的 Python 引擎处理笔记和查询。也可以连接自己部署的远程引擎，笔记正文和查询会发送到该服务。

> 当前版本：`v0.19.1` · 仅支持桌面端 Obsidian 1.8.7 及以上版本 · [English README](README.md)

## 查找笔记

- **跟随写作**时，插件使用选中的文字或光标附近的段落。**强相关（Related）**列出直接匹配的笔记。**跨界发现（Discover）**根据共同引用、少见标签和语义关联查找尚未直接链接的笔记。文件夹位置不参与评分。
- **主动搜索**时，在侧边栏输入关键词或一句话。所有结果都列在强相关中。清空输入框或按 `Esc` 返回跟随模式。
- **扫描全文**会分段检索并合并结果。每次请求最多处理 20 段，较长的笔记分批发送。中途取消时只得到已经完成的部分。
- 点击关键词可直接搜索。点击 `×` 隐藏当前关键词。累计隐藏两次，或按住 `Shift` 点击 `×`，会加入设置中的隐藏列表。可随时恢复，主动搜索不受影响。

## 安装与连接

### 1. 准备引擎

本地运行需要 Python 3.11 或更高版本、[uv](https://docs.astral.sh/uv/) 和项目源码中的 `engine/` 目录。在源码根目录打开终端。

```bash
cd engine
uv sync --locked
```

使用兼容的 NVIDIA 显卡时，可将同步命令换成 `uv sync --locked --extra gpu`，安装项目配置的 CUDA 版 PyTorch。引擎根据实际可用的设备选择模型。模型档位本身不会启用 CUDA。

首次使用需下载向量模型。启动时只预加载已缓存的重排模型。缺少重排模型时，首次需要重排的平衡或精准查询会触发下载。快速模式不需要下载重排模型。

可以在 `engine/` 预先下载模型。下载脚本默认使用 `hf-mirror.com`，加 `--no-mirror` 可关闭镜像。

```bash
uv run --no-sync python scripts/download_models.py
```

如果只在 CPU 上使用快速模式，可加 `--profile cpu_light --skip-reranker`。手动启动引擎使用 `uv run --no-sync python main.py`，默认地址为 `http://127.0.0.1:8000`。

### 2. 安装插件

插件安装包只包含前端文件。使用私有远程引擎时，可跳过本地引擎安装。

- 在 Obsidian 的**设置 → 第三方插件 → 浏览**中搜索 Semantix。如果能找到，安装并启用。
- 手动安装时，从 [GitHub Releases](https://github.com/seeyou2n1ght/Semantix/releases) 下载 `main.js`、`manifest.json` 和 `styles.css`，放入 `<笔记库>/.obsidian/plugins/semantix/` 后启用。
- 从源码构建时，在项目根目录运行 `npm ci` 和 `npm run build`，再复制上述三个文件。

### 3. 连接笔记库

打开**设置 → Semantix**。让插件管理本机引擎时，将后端代码路径设为 `engine/` 的完整路径并启用自动启动。连接远程引擎时，填写服务地址和令牌。引擎就绪后，插件会在后台核对笔记和已有索引。

## 选择模型与维护索引

| 自动选择条件 | 档位 | 向量模型 | 重排模型 |
| --- | --- | --- | --- |
| CUDA 可用 | `gpu_m3` | `BAAI/bge-m3`，1024 维 | `BAAI/bge-reranker-v2-m3` |
| 其他设备 | `cpu_light` | `BAAI/bge-small-zh-v1.5`，512 维 | `BAAI/bge-reranker-base` |

- CUDA 默认使用 FP16。兼容的 BGE-M3 最多缓存 8 种常用单查询长度的计算图。首次建图会增加延迟，也会占用显存。可用 `SEMANTIX_CUDA_GRAPHS=0` 关闭。
- 纯 CPU 默认优先使用 ONNX FP32 向量模型。支持 oneDNN 的 PyTorch 重排模型可在加载时记录带填充的批次计算，减少后续调用开销。`SEMANTIX_CPU_TRACE=0` 关闭这项加速。`SEMANTIX_CPU_INT8=0` 关闭 CPU 重排量化。
- 向量检索在指定笔记库内精确计算余弦距离。旧的近似索引会保留在磁盘上，查询时跳过。无需为此重建，大库查询可能耗时更长。
- **切换向量维度前请检查共享范围。** 普通重建只更新当前笔记库。维度不匹配时，确认重建向量表会清除同一数据库内所有笔记库的旧向量，各库都需要重新索引。原始 Markdown 文件不受影响。
- 检索偏好保存在插件的 `data.json`，可随笔记库同步。连接信息、模型档位和调试开关仅保存在本机。增量索引记录保存在本机 IndexedDB。

## 排查问题

- 首次运行较慢时，可先执行下载脚本查看进度。模型缓存默认位于 `engine/models/`，可用 `SEMANTIX_MODELS_DIR` 更改。
- 连接异常时，在**高级与维护**中打开本机调试日志并复制诊断报告。报告会遮盖 API 令牌，分享前仍请检查笔记路径和日志内容。
- 索引占用较大时，点击**优化存储空间**清理旧版本。引擎至少保留最近 60 秒的版本，实际释放量取决于可清理的文件。

[引擎环境变量](README.md#engine-environment-variables) · [检索评测](benchmarks/README.md) · [当前状态](docs/PROGRESS.md)
