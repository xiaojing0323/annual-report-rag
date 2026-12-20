"""年报评测数据契约（对齐 T11 冻结 golden_set.jsonl）。"""

from typing import Any, Literal

from pydantic import BaseModel, Field

ReportType = Literal["事实型", "跨页型", "数值型", "无答案型", "注入型"]


class GoldenEvidence(BaseModel):
    doc: str
    page: int = Field(gt=0)
    section: str = ""


class GoldenItem(BaseModel):
    id: str
    question: str
    type: ReportType
    answer: str
    evidence: list[GoldenEvidence] = Field(default_factory=list)
    difficulty: str = "medium"


class EvalCandidate(BaseModel):
    """检索候选（由检索器适配层产出）。"""

    chunk_id: str
    doc_id: str = ""
    page: int = 0
    section: str = ""
    text: str = ""
    rank: int = 0
    score: float = 0.0


class LayerScores(BaseModel):
    """分层指标：检索 / 生成 / 业务 / 成本分开报。"""

    retrieval: dict[str, float] = Field(default_factory=dict)
    generation: dict[str, float] = Field(default_factory=dict)
    business: dict[str, float] = Field(default_factory=dict)
    cost: dict[str, float] = Field(default_factory=dict)


class QuestionEval(BaseModel):
    question_id: str
    type: ReportType
    relevant_pages: list[int]
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    recall_at: dict[str, float] = Field(default_factory=dict)
    reciprocal_rank: float = 0.0
    context_precision: float = 0.0
    # 宽松口径（与严格口径并列，不替换）
    recall_at_relaxed: dict[str, float] = Field(default_factory=dict)
    reciprocal_rank_relaxed: float = 0.0
    context_precision_relaxed: float = 0.0
    # 排序/召回诊断标签（只读扩展，不影响指标）
    diagnosis: str = ""
    faithfulness: float = 0.0
    answer_relevancy: float = 0.0
    answer_status: str = ""
    refusal_reason: str = ""
    expected_refusal: bool = False


class ReportRunResult(BaseModel):
    run_id: str
    config_name: str
    dataset_version: str = "v1"
    dataset_sha256: str = ""
    sample_size: int = 0
    top_k: int = 5
    runs: int = 1
    seed: int = 42
    strategy: str = ""
    rerank: bool = False
    # 检索口径说明：strict 保持历史可比；relaxed 为诊断性宽松上界，不替换严格值
    recall_policy: dict[str, str] = Field(default_factory=dict)
    # 排序/召回诊断：默认关闭；开启后汇总 missed_recall / rank_late 等标签计数
    diagnosis_policy: dict[str, str] = Field(default_factory=dict)
    diagnosis_enabled: bool = False
    diagnosis_summary: dict[str, int] = Field(default_factory=dict)
    # 是否与生产 /api/ask 对齐走 query_rewrite 结构化过滤（默认 False 保历史可比）
    use_query_rewrite: bool = False
    scores: LayerScores = Field(default_factory=LayerScores)
    by_type: dict[str, dict[str, Any]] = Field(default_factory=dict)
    questions: list[QuestionEval] = Field(default_factory=list)
