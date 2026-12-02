"""Tích hợp Cross-Encoder Reranker (`https://ai.vnpost.vn/vllm-qwen3-reranker-8b/rerank`)."""

import re
from collections.abc import Sequence
from typing import Any

import httpx
from langchain_core.callbacks import Callbacks
from langchain_core.documents import BaseDocumentCompressor, Document

from app.core.config import Settings, get_settings

WORD_RE = re.compile(r"\w+", flags=re.UNICODE)


def _lexical_overlap_score(query: str, text: str) -> float:
    q_tokens = set(WORD_RE.findall(query.casefold()))
    if not q_tokens:
        return 0.0
    d_tokens = set(WORD_RE.findall(text.casefold()))
    overlap = len(q_tokens & d_tokens)
    return round(overlap / len(q_tokens), 4)


class VNPostQwenReranker(BaseDocumentCompressor):
    """Bộ xếp hạng lại tài liệu (BaseDocumentCompressor) gọi vLLM Qwen3-Reranker-8B."""

    rerank_url: str = "https://ai.vnpost.vn/vllm-qwen3-reranker-8b/rerank"
    api_key: str = "no-key"
    model: str = ""
    top_n: int = 4
    timeout: float = 15.0
    enabled: bool = True
    fallback_lexical: bool = True

    def compress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,
    ) -> Sequence[Document]:
        """Xếp hạng lại danh sách đoạn văn bản ứng viên theo điểm liên quan ngữ nghĩa sâu."""
        if not documents:
            return []
        if not self.enabled:
            return list(documents[: self.top_n])

        payload: dict[str, Any] = {
            "query": query,
            "documents": [doc.page_content for doc in documents],
        }
        if self.model.strip():
            payload["model"] = self.model.strip()

        headers = {"Content-Type": "application/json"}
        if self.api_key and self.api_key != "no-key":
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(self.rerank_url, headers=headers, json=payload)
                resp.raise_for_status()
                body = resp.json()
            results = body.get("results") or body.get("data") or []
            if results:
                ranked: list[tuple[float, Document]] = []
                for item in results:
                    idx = int(item.get("index", 0))
                    score = float(
                        item.get("relevance_score", item.get("score", 0.0))
                    )
                    if 0 <= idx < len(documents):
                        orig = documents[idx]
                        cloned = Document(
                            page_content=orig.page_content,
                            metadata={
                                **orig.metadata,
                                "rerank_score": round(score, 4),
                                "reranker": "qwen3-reranker-8b",
                            },
                        )
                        ranked.append((score, cloned))
                ranked.sort(key=lambda pair: pair[0], reverse=True)
                return [doc for _, doc in ranked[: self.top_n]]
        except httpx.HTTPError:
            if not self.fallback_lexical:
                raise

        # Fallback cục bộ kết hợp điểm vector (nếu có) và độ khớp từ khóa khi chạy offline
        scored_fallback: list[tuple[float, Document]] = []
        for rank_idx, orig in enumerate(documents):
            dense_score = float(orig.metadata.get("vector_score", max(0.0, 1.0 - 0.05 * rank_idx)))
            lex_score = _lexical_overlap_score(query, orig.page_content)
            combined = round(0.55 * dense_score + 0.45 * lex_score, 4)
            cloned = Document(
                page_content=orig.page_content,
                metadata={
                    **orig.metadata,
                    "rerank_score": combined,
                    "reranker": "hybrid_fallback",
                },
            )
            scored_fallback.append((combined, cloned))

        scored_fallback.sort(key=lambda pair: pair[0], reverse=True)
        return [doc for _, doc in scored_fallback[: self.top_n]]


def create_reranker(settings: Settings | None = None, *, top_n: int = 4) -> VNPostQwenReranker:
    """Khởi tạo bộ Reranker theo thông số hệ thống."""
    cfg = settings or get_settings()
    return VNPostQwenReranker(
        rerank_url=cfg.reranker_url,
        api_key=cfg.reranker_api_key.get_secret_value(),
        model=cfg.reranker_model,
        top_n=top_n,
        timeout=cfg.reranker_timeout,
        enabled=cfg.reranker_enabled,
    )
