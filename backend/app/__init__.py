"""A股年报 RAG 后端应用包。"""

import os

# huggingface_hub.constants 在首次 import 时就把 HF_HUB_OFFLINE 缓存为常量，
# 程序内部再改 os.environ 已来不及。这里作为 app 包入口，保证任何子模块
# （以及后续 import 的 transformers / sentence_transformers）看到的是离线模式。
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
