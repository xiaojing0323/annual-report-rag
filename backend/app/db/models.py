from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class ChatSession(Base):
    """一个会话，包含若干问答对。"""

    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), default="新会话")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class QAPair(Base):
    """一次问答：检索、生成状态、引用与延迟 trace。"""

    __tablename__ = "qa_pairs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True
    )
    question: Mapped[str] = mapped_column(Text)
    answer_status: Mapped[str] = mapped_column(String(32), index=True)
    conclusion: Mapped[str] = mapped_column(Text, default="")
    clarifying_question: Mapped[str | None] = mapped_column(Text, nullable=True)
    citations_json: Mapped[str] = mapped_column(Text, default="[]")
    evidence_json: Mapped[str] = mapped_column(Text, default="[]")
    prompt_version: Mapped[str] = mapped_column(String(50), default="")
    llm_model: Mapped[str] = mapped_column(String(100), default="")
    retrieval_latency_ms: Mapped[float] = mapped_column(default=0.0)
    generation_latency_ms: Mapped[float] = mapped_column(default=0.0)
    disclaimer: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Feedback(Base):
    """用户对一次问答的反馈：点赞/点踩、错误类型与备注。"""

    __tablename__ = "feedback"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    qa_id: Mapped[str] = mapped_column(
        ForeignKey("qa_pairs.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    rating: Mapped[str] = mapped_column(String(16))  # up / down
    error_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class FinancialFact(Base):
    """结构化财务事实（金额/比率/同比），供 query_sql 确定性计算。

    字段对齐方案 §5.3；唯一键 (company, fiscal_year, metric, scope) 防止重复灌数。
    """

    __tablename__ = "financial_facts"
    __table_args__ = (
        UniqueConstraint(
            "company", "fiscal_year", "metric", "scope", name="uq_financial_facts_key"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    company: Mapped[str] = mapped_column(String(100), nullable=False)
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False)
    metric: Mapped[str] = mapped_column(String(200), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(String(50), nullable=False)
    # scope 可为 NULL（不区分合并/母公司的事实用例）；SQLite 中 NULL 不参与唯一约束。
    scope: Mapped[str | None] = mapped_column(String(50), nullable=True)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
