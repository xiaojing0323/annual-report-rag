"""中文 BM25 检索：jieba 分词 + 自维护倒排索引（确定性，无外部服务）。

语料来自年报子块的 ``raw_text``；索引随检索器实例构建，适合中小语料。
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

import jieba

# 数字/科目/公司名等年报高频 token 的兜底切分：jieba 对编号支持较弱
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[.,][A-Za-z0-9]+)*|[\u4e00-\u9fff]")


class BM25Error(RuntimeError):
    """BM25 语料或查询非法。"""


def tokenize(text: str, keep_terms: Sequence[str] = ()) -> list[str]:
    """中文用 jieba，连续字母数字（含千分位编号）作为整体 token。

    keep_terms 中的词（如会计科目「应收票据」）在分词前按整词切出，
    避免 jieba 拆成「应收」「票据」后与正文高频片段混淆，提升 BM25 精度。
    """
    if not text:
        return []
    tokens: list[str] = []
    remaining = str(text)
    # 整词优先：先按长度降序切出 keep_terms，替换为空格后再走 jieba
    for term in sorted(keep_terms, key=len, reverse=True):
        term = str(term).strip()
        if not term:
            continue
        count = remaining.count(term)
        if count:
            tokens.extend(term.lower() for _ in range(count))
            remaining = remaining.replace(term, " ")
    for segment in re.split(r"\s+", remaining):
        if not segment:
            continue
        # 数字串（含逗号/小数点）整体保留，避免"333,512,927"被拆散
        if _TOKEN_RE.fullmatch(segment):
            tokens.append(segment.lower())
            continue
        tokens.extend(token.lower() for token in jieba.lcut(segment) if token.strip())
    return tokens


@dataclass
class BM25Document:
    point_id: str
    chunk_id: str
    text: str
    tokens: list[str]


class BM25Index:
    """Okapi BM25（k1=1.5, b=0.75），纯 Python 确定性实现。"""

    def __init__(
        self, k1: float = 1.5, b: float = 0.75, keep_terms: Sequence[str] = ()
    ) -> None:
        self.k1 = k1
        self.b = b
        self.keep_terms = tuple(keep_terms)
        self.documents: list[BM25Document] = []
        self._doc_freq: Counter[str] = Counter()
        self._avg_len: float = 0.0

    def build(self, docs: list[dict]) -> None:
        """docs: [{"point_id", "chunk_id", "text"}, ...]。"""
        self.documents = []
        self._doc_freq = Counter()
        for item in docs:
            text = str(item.get("text", ""))
            tokens = tokenize(text, self.keep_terms)
            if not tokens:
                continue
            self.documents.append(
                BM25Document(
                    point_id=str(item["point_id"]),
                    chunk_id=str(item["chunk_id"]),
                    text=text,
                    tokens=tokens,
                )
            )
            self._doc_freq.update(set(tokens))
        if self.documents:
            self._avg_len = sum(len(doc.tokens) for doc in self.documents) / len(
                self.documents
            )
        else:
            self._avg_len = 0.0

    def search(self, query: str, top_k: int = 10) -> list[tuple[str, float]]:
        """返回 [(point_id, score), ...]，按分数降序、point_id 升序稳定排序。"""
        query_tokens = tokenize(query, self.keep_terms)
        if not query_tokens or not self.documents:
            return []
        n = len(self.documents)
        scores: list[tuple[str, float]] = []
        for doc in self.documents:
            tf = Counter(doc.tokens)
            doc_len = len(doc.tokens)
            score = 0.0
            for token in query_tokens:
                freq = tf.get(token, 0)
                if not freq:
                    continue
                df = self._doc_freq.get(token, 0)
                # BM25 IDF（加 0.5 平滑，保证正值）
                idf = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (
                    1.0 - self.b + self.b * doc_len / self._avg_len
                )
                score += idf * (freq * (self.k1 + 1.0)) / denom
            if score > 0:
                scores.append((doc.point_id, score))
        scores.sort(key=lambda item: (-item[1], item[0]))
        return scores[:top_k]
