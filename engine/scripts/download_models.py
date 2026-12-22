import os
import sys
import argparse
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.model_config import (
    CPU_LIGHT_PROFILE,
    GPU_M3_PROFILE,
    get_hf_cache_dir,
    resolve_model_profile,
    reranker_load_options,
    embedding_load_options,
)
from services.device_service import device_manager

# Import Hugging Face consumers only after CLI mirror settings are applied.
def SentenceTransformer(*args, **kwargs):
    from sentence_transformers import SentenceTransformer as Encoder
    return Encoder(*args, **kwargs)


def CrossEncoder(*args, **kwargs):
    from sentence_transformers import CrossEncoder as Encoder
    return Encoder(*args, **kwargs)


def download_models(token=None, use_mirror=True, profile=None, include_reranker=True):
    """
    按当前硬件与模型配置需求预下载 Semantix 依赖的 NLP 模型到本地缓存。
    """
    if profile == "gpu_m3":
        preferred_device = "cuda"
        resolved_profile = GPU_M3_PROFILE
    elif profile == "cpu_light":
        preferred_device = "cpu"
        resolved_profile = CPU_LIGHT_PROFILE
    else:
        if profile == "auto":
            os.environ["SEMANTIX_MODEL_PROFILE"] = "auto"
        preferred_device = device_manager.get_preferred_device()
        resolved_profile = resolve_model_profile(preferred_device)

    embed_model = resolved_profile.embedding_model
    rerank_model = resolved_profile.reranker_model
    failures = []
    if use_mirror:
        print(">>> 使用 hf-mirror.com 镜像（--no-mirror 可禁用）...")
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"

    print(
        f">>> 目标设备: {preferred_device} | 模型档位: {resolved_profile.name} "
        f"| 缓存目录: {get_hf_cache_dir()} "
        f"| 向量模型: {embed_model} | 精排模型: {rerank_model if include_reranker else '跳过 (--skip-reranker)'}"
    )

    if token:
        print(">>> 正在使用提供好的 Token 进行 HuggingFace 鉴权...")
        from huggingface_hub import login
        login(token=token)
    else:
        print(">>> 未提供 Token，将尝试匿名下载（部分模型可能受限）...")

    total_steps = 2 if include_reranker else 1
    print(f"\n[1/{total_steps}] 正在拉取向量模型: {embed_model}")
    try:
        SentenceTransformer(embed_model, **embedding_load_options(embed_model, device="cpu", use_fp16=False))
        print(f"✅ 向量模型 {embed_model} 已就绪。")
    except Exception as e:
        failures.append("embedding")
        print(f"❌ 向量模型下载失败: {e}")

    if include_reranker:
        print(f"\n[2/{total_steps}] 正在拉取精排模型: {rerank_model}")
        try:
            CrossEncoder(rerank_model, device="cpu", **reranker_load_options(rerank_model, device="cpu", use_fp16=False))
            print(f"✅ 精排模型 {rerank_model} 已就绪。")
        except Exception as e:
            failures.append("reranker")
            print(f"❌ 精排模型下载失败: {e}")
    else:
        print("\n>>> 已按需跳过精排模型下载（适合 Fast 检索模式）。")

    print("\n" + "=" * 40)
    if failures:
        print("模型预下载未完成: " + ", ".join(failures))
        return False
    print("✨ 所有依赖模型已完成预下载！")
    print("现在您可以正常启动 Semantix 后端或在离线环境下使用了。")
    print("=" * 40)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Semantix 模型预下载助手")
    parser.add_argument("token", nargs="?", help="HuggingFace Read Token (用于访问受限模型)")
    parser.add_argument("--no-mirror", action="store_true", help="禁用 hf-mirror 镜像加速")
    parser.add_argument("--profile", choices=["auto", "gpu_m3", "cpu_light"], default=None, help="指定下载的模型 Profile")
    parser.add_argument("--skip-reranker", action="store_true", help="仅下载向量模型，跳过精排模型（适合 Fast 模式）")

    args = parser.parse_args()

    print("=" * 40)
    print("   Semantix Offline Model Downloader")
    print("=" * 40)

    sys.exit(
        0
        if download_models(
            token=args.token,
            use_mirror=not args.no_mirror,
            profile=args.profile,
            include_reranker=not args.skip_reranker,
        )
        else 1
    )
