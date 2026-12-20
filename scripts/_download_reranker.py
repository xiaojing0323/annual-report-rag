import sys
from huggingface_hub import snapshot_download

cache = "f:/PXJ_project/plan/annual-report-rag/data/model_cache"
try:
    path = snapshot_download(
        "BAAI/bge-reranker-base",
        cache_dir=cache,
        allow_patterns=["*.json", "*.safetensors", "*.txt", "*.model"],
    )
    print("DONE", path)
    sys.exit(0)
except Exception as exc:
    print("FAILED", type(exc).__name__, str(exc)[:500])
    sys.exit(1)
