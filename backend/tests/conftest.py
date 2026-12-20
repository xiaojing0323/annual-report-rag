import os

# pytest 进程入口：必须早于 app.main 与 transformers / huggingface_hub 的导入。
# 否则 constants.HF_HUB_OFFLINE 会被缓存成 False，模型加载时访问 huggingface.co。
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
# 测试环境禁用启动时后台 Embedding 预热，避免解释器退出时线程竞态。
os.environ.setdefault("APP_ENV", "test")
# 与开发者本机 .env 隔离：测试按"未配置 API Key"的开放模式运行。
os.environ["APP_API_KEY"] = ""
os.environ["ADMIN_API_KEY"] = ""

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as test_client:
        yield test_client
