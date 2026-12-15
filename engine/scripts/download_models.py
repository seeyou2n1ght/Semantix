import os
import sys
import argparse
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.model_config import (
    get_embedding_model,
    get_reranker_model,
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


def download_models(token=None, use_mirror=True, profile=None):
    """
    预下载 Semantix 依赖的 NLP 模型到本地缓存。
    """
    if profile:
        os.environ["SEMANTIX_MODEL_PROFILE"] = profile
    preferred_device = device_manager.get_preferred_device()
    embed_model = get_embedding_model(preferred_device)
    rerank_model = get_reranker_model(preferred_device)
    failures = []
    if use_mirror:
        print(">>> 使用 hf-mirror.com 镜像（--no-mirror 可禁用）...")
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"

    if token:
        print(">>> 正在使用提供好的 Token 进行 HuggingFace 鉴权...")
        from huggingface_hub import login
        login(token=token)
    else:
        print(">>> 未提供 Token，将尝试匿名下载（部分模型可能受限）...")

    print(f"\n[1/2] 正在拉取向量模型: {embed_model}")
    try:
        SentenceTransformer(embed_model, **embedding_load_options(embed_model, device="cpu", use_fp16=False))
        print(f"✅ 向量模型 {embed_model} 已就绪。")
    except Exception as e:
        failures.append("embedding")
        print(f"❌ 向量模型下载失败: {e}")

    print(f"\n[2/2] 正在拉取精排模型: {rerank_model}")
    try:
        CrossEncoder(rerank_model, device="cpu", **reranker_load_options(rerank_model, device="cpu", use_fp16=False))
        print(f"✅ 精排模型 {rerank_model} 已就绪。")
    except Exception as e:
        failures.append("reranker")
        print(f"❌ 精排模型下载失败: {e}")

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

    args = parser.parse_args()

    print("=" * 40)
    print("   Semantix Offline Model Downloader")
    print("=" * 40)

    sys.exit(0 if download_models(token=args.token, use_mirror=not args.no_mirror, profile=args.profile) else 1)
