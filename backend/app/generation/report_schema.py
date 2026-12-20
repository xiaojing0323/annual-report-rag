"""年报生成层数据契约：答案句必须绑定证据（doc_id + page_start），数值带单位。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ReportAnswerStatus = Literal["answered", "refused"]


class ReportEvidence(BaseModel):
    """一条送模型/展示的证据（来自检索子块或其父块）。"""

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(pattern=r"^S[1-9][0-9]*$")
    chunk_id: str = Field(min_length=1)
    doc_id: str = Field(min_length=1)
    company: str = ""
    section: str = ""
    section_hint: str = ""
    unit: str = ""
    page_start: int = Field(gt=0)
    page_end: int = Field(gt=0)
    raw_text: str = ""

    @model_validator(mode="after")
    def check_pages(self) -> "ReportEvidence":
        if self.page_end < self.page_start:
            raise ValueError("page_end 不能早于 page_start")
        return self


class ReportSentence(BaseModel):
    """一条答案句及其引用的来源编号列表（模型输出的最小可核验单元）。"""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    source_ids: list[str] = Field(default_factory=list)

    @field_validator("source_ids")
    @classmethod
    def check_source_ids(cls, value: list[str]) -> list[str]:
        for source_id in value:
            if not source_id.startswith("S"):
                raise ValueError(f"非法引用编号：{source_id}")
        return value


class LLMReportAnswer(BaseModel):
    """模型输出：仅结论句 + 引用编号，不允许自由发挥元数据。"""

    model_config = ConfigDict(extra="forbid")

    status: ReportAnswerStatus
    sentences: list[ReportSentence] = Field(default_factory=list)
    clarifying_question: str | None = None

    @model_validator(mode="before")
    @classmethod
    def tolerate_refused_sentences(cls, data: Any) -> Any:
        """真实 LLM 常在 refused 时仍附带草稿句；此时忽略，避免结构校验误伤拒答。"""
        if isinstance(data, dict) and data.get("status") == "refused":
            data = {**data, "sentences": []}
        return data

    @model_validator(mode="after")
    def check_status(self) -> "LLMReportAnswer":
        if self.status == "answered" and not self.sentences:
            raise ValueError("answered 状态至少需要一条答案句")
        return self


class ReportValidationIssue(BaseModel):
    """一条校验失败项；severity=veto 表示硬性拒绝，repair 表示可交模型修复。"""

    code: str
    detail: str
    source_id: str = ""
    severity: Literal["repair", "veto"] = "repair"


class ReportGenerationResult(BaseModel):
    """最终返回：答案/拒答 + 带页码与单位的引用 + 置信度 + 中间校验信息。"""

    status: ReportAnswerStatus
    conclusion: str
    sentences: list[ReportSentence] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float = 0.0
    should_refuse: bool = True
    refusal_reason: str = ""
    issues: list[ReportValidationIssue] = Field(default_factory=list)
    prompt_version: str = ""
    llm_model: str = ""
    latency_ms: float = 0.0
