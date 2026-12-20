import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# DATA_DIR 优先从环境变量读取，便于容器化部署时显式指定数据目录
# （容器内目录结构与本机不同，依赖 __file__ 的相对推导会错位）。
# 未设置时回退到项目根目录下的 data/，适配本机开发布局。
_env_data_dir = os.environ.get("DATA_DIR")
if _env_data_dir:
    DATA_DIR = Path(_env_data_dir)
    # 容器化模式下 .env 通常由编排工具直接注入环境变量，无需从文件加载
    PROJECT_ROOT = DATA_DIR.parent
else:
    BACKEND_DIR = Path(__file__).resolve().parents[2]
    PROJECT_ROOT = BACKEND_DIR.parent
    DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_DATABASE_URL = f"sqlite:///{(DATA_DIR / 'app.db').as_posix()}"


class Settings(BaseSettings):
    """项目配置，统一从环境变量和根目录 .env 读取。"""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: str = "development"
    log_level: str = "INFO"
    # 单一共享 API-Key：留空时表示不启用鉴权（仅用于本地/测试）。
    # 生产环境必须配置非空值，由前端在 X-API-Key 请求头中携带。
    app_api_key: str = ""
    # 管理端独立 API-Key（X-Admin-API-Key），与 app_api_key 不共用。
    # 为空时管理端接口一律拒绝（fail closed），避免误把管理端点暴露给普通调用方。
    admin_api_key: str = ""
    database_url: str = DEFAULT_DATABASE_URL
    qdrant_url: str = "http://localhost:6335"
    qdrant_timeout_seconds: float = 2.0
    # 年报项目唯一向量集合（数据结构或模型变更必须换 collection）。
    report_collection: str = "report_chunks_bge_m3"
    cors_origins: str = "http://localhost:5173"

    embedding_model_name: str = "BAAI/bge-m3"
    embedding_dimension: int = 1024
    embedding_batch_size: int = 8
    embedding_device: str = "cpu"
    embedding_max_length: int = 1024
    model_cache_dir: str = str(DATA_DIR / "model_cache")
    # 两路召回深度：BM25/Dense 各取 top 100 参与 RRF。年报同一科目在正文多页
    # 出现，资产负债表子块 BM25 常排 40~60 名，top30 会把证据块截断（实测 21 题
    # missed_recall 全因于此）。扩到 100 后召回缺口归零，延迟影响可忽略。
    dense_top_n: int = 100
    context_top_k: int = 5
    max_context_tokens: int = 4500
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_max_tokens: int = Field(default=2000, ge=1, le=32000)
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_json_mode: bool = True

    # T14 可观测性：滑动窗口（秒）与告警阈值
    metrics_window_seconds: int = Field(default=300, ge=1)
    alert_error_rate_threshold: float = Field(default=0.05, ge=0.0, le=1.0)
    alert_downgrade_rate_threshold: float = Field(default=0.10, ge=0.0, le=1.0)

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @model_validator(mode="after")
    def resolve_model_cache_dir(self) -> "Settings":
        """相对路径统一按项目根目录解析，避免受 uvicorn 启动目录影响。"""
        path = Path(self.model_cache_dir).expanduser()
        if not path.is_absolute():
            self.model_cache_dir = str((PROJECT_ROOT / path).resolve())
        return self

    @model_validator(mode="after")
    def enforce_production_security(self) -> "Settings":
        """生产环境强制安全基线：鉴权密钥与 CORS 必须显式、安全配置。

        测试环境（``APP_ENV=test``）与本地开发环境保持宽松，避免破坏既有单测；
        仅在 ``APP_ENV=production`` 时 fail closed。
        """
        if self.app_env != "production":
            return self
        problems: list[str] = []
        if not self.app_api_key or len(self.app_api_key) < 16:
            problems.append("APP_API_KEY 必须配置且长度 ≥ 16")
        if not self.admin_api_key or len(self.admin_api_key) < 16:
            problems.append("ADMIN_API_KEY 必须配置且长度 ≥ 16")
        if self.app_api_key and self.app_api_key == self.admin_api_key:
            problems.append("APP_API_KEY 与 ADMIN_API_KEY 不得相同")
        origins = self.cors_origin_list
        if not origins or "*" in origins:
            problems.append("生产环境 CORS_ORIGINS 必须配置为明确的来源，禁止 *")
        if problems:
            raise ValueError("生产环境安全配置不合规：" + "；".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
