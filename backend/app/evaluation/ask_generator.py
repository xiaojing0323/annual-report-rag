"""系统级评测生成器：走 /api/ask 的完整编排（事实直答 / RAG / 拒答）。

与 DefaultGenerator 的区别：不假设标注答案，而是真实调用 answer_question，
并把实际使用的证据（事实行或检索子块）回传给 runner，使 recall/faithfulness
反映线上答案而不是检索候选的上限。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.api.ask import FACT_PROMPT_VERSION, answer_question
from app.db.session import get_session_factory


class SystemGenerator(Protocol):
    model: str

    def generate(
        self, question: str, candidates: Any, expected_refusal: bool = False
    ) -> dict[str, Any]: ...


class _CachedRetriever:
    """复用 runner 已检索到的候选，避免系统评测重复跑一遍检索。"""

    def __init__(self, chunks: Any) -> None:
        self.chunks = list(chunks or [])

    def search(self, *args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(chunks=self.chunks)


class AskGenerator:
    """用真实问答编排生成答案，并回传实际证据。"""

    def __init__(
        self,
        *,
        retriever: Any,
        llm: Any,
        session_factory: Any = None,
    ) -> None:
        self.retriever = retriever
        self.llm = llm
        self.session_factory = session_factory or get_session_factory()
        self.model = getattr(llm, "model", "ask-orchestrator")
        self.last_usage: Any = None

    @staticmethod
    def _evidence_from_response(response: Any) -> list[dict[str, Any]]:
        details = list(getattr(response, "retrieval_details", []) or [])
        if details:
            return [
                {
                    "source_id": item.source_id,
                    "chunk_id": item.chunk_id,
                    "doc_id": item.doc_id,
                    "raw_text": item.parent_text or item.text,
                    "page_start": item.page_start,
                    "page_end": item.page_end,
                    "section": item.section,
                    "unit": item.unit,
                    "source": "rag",
                }
                for item in details
            ]
        return [
            {
                "source_id": item.source_id,
                "chunk_id": item.chunk_id,
                "doc_id": item.doc_id,
                "raw_text": item.quote,
                "page_start": item.page_start,
                "page_end": item.page_end,
                "section": item.section,
                "unit": item.unit,
                "source": "fact",
            }
            for item in (getattr(response, "evidence", []) or [])
        ]

    def generate(
        self, question: str, candidates: Any, expected_refusal: bool = False
    ) -> dict[str, Any]:
        session: Session | None = None
        try:
            session = self.session_factory()
            response = answer_question(
                question,
                retriever=_CachedRetriever(candidates),
                llm=self.llm,
                session=session,
            )
        finally:
            if session is not None:
                session.close()
        evidence = self._evidence_from_response(response)
        source = (
            "fact" if response.prompt_version == FACT_PROMPT_VERSION
            else "refused" if response.should_refuse
            else "rag"
        )
        self.last_usage = getattr(self.llm, "last_usage", None)
        return {
            "answer": response.answer,
            "status": response.status,
            "source": source,
            "confidence": response.confidence,
            "should_refuse": response.should_refuse,
            "refusal_reason": response.refusal_reason,
            "trace_id": response.trace_id,
            "prompt_version": response.prompt_version,
            "evidence": evidence,
        }
