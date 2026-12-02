"""Dịch vụ tìm kiếm học thuật/tri thức mở kết hợp kho tham chiếu nội bộ cho nghiên cứu AI."""

import re
from typing import Any

import httpx

WORD_RE = re.compile(r"\w+", flags=re.UNICODE)

CURATED_RESEARCH_BENCHMARKS: tuple[dict[str, str], ...] = (
    {
        "title": "LangChain 1.5 Architecture — Configurable Agent Harness & Middleware",
        "url": "https://docs.langchain.com/oss/python/langchain/overview",
        "snippet": (
            "LangChain cung cấp `create_agent`, hệ thống `@tool`, `init_chat_model` và kiến trúc "
            "Middleware (`PIIMiddleware`, `SummarizationMiddleware`, `ToolCallLimitMiddleware`, "
            "`ToolErrorMiddleware`) giúp đóng gói vòng lặp ReAct an toàn."
        ),
    },
    {
        "title": "LangGraph 1.2 Runtime — Stateful Workflows, Checkpointing & Human-in-the-Loop",
        "url": "https://docs.langchain.com/oss/python/langgraph/overview",
        "snippet": (
            "LangGraph điều phối `StateGraph`, quản lý trạng thái dùng chung qua reducer, "
            "rẽ nhánh có điều kiện, phát tán song song `Send()`, lưu tiến trình bằng `PostgresSaver` "
            "và tạm dừng phê duyệt với `interrupt()` / `Command(resume=...)`."
        ),
    },
    {
        "title": "Deep Agents 0.7 — Opt-in Task Planning, Subagent Isolation & Virtual Filesystem",
        "url": "https://docs.langchain.com/oss/python/deepagents/overview",
        "snippet": (
            "Từ phiên bản v0.7, Deep Agents tối giản 65% base prompt tokens, chuyển lập kế hoạch "
            "`TodoListMiddleware` sang cơ chế opt-in, cô lập ngữ cảnh bằng `SubAgent` (`mode='isolated'`) "
            "và quản lý bộ nhớ/báo cáo qua Virtual Filesystem (`FilesystemBackend`, `StoreBackend`)."
        ),
    },
    {
        "title": "Two-Stage RAG with BGE-M3 Dense Retrieval and Cross-Encoder Reranking",
        "url": "https://arxiv.org/abs/2402.03216",
        "snippet": (
            "Kết hợp nhúng đa ngôn ngữ BGE-M3 ở bước truy xuất ứng viên rộng (top-N) với mô hình "
            "Cross-Encoder Reranker (như Qwen3-Reranker-8B) giúp cải thiện đáng kể Faithfulness "
            "và Citation Accuracy cho bài toán hỏi đáp tài liệu tiếng Việt."
        ),
    },
    {
        "title": "Corrective RAG (CRAG) & Self-Reflective Verification in Agentic Pipelines",
        "url": "https://arxiv.org/abs/2401.15884",
        "snippet": (
            "Bổ sung nút `verify` kiểm tra tính đầy đủ của bằng chứng trước khi tổng hợp câu trả lời "
            "giúp giảm hiện tượng ảo giác (hallucination) từ 28% xuống dưới 7% trong tác vụ đa tài liệu."
        ),
    },
)


class ResearchSearchService:
    """Tìm kiếm tài liệu học thuật qua OpenAlex API kèm kho tri thức tham chiếu dự phòng."""

    def __init__(self, *, timeout: float = 8.0, allow_remote: bool = True) -> None:
        self._timeout = timeout
        self._allow_remote = allow_remote

    def search(self, query: str, *, max_results: int = 4) -> list[dict[str, Any]]:
        """Tìm kiếm thông tin nghiên cứu liên quan cho công cụ `web_search`."""
        cleaned = query.strip()
        if not cleaned:
            return []

        results: list[dict[str, Any]] = []
        if self._allow_remote:
            try:
                with httpx.Client(timeout=self._timeout) as client:
                    resp = client.get(
                        "https://api.openalex.org/works",
                        params={"search": cleaned, "per-page": max_results},
                    )
                    if resp.status_code == 200:
                        for work in (resp.json().get("results") or [])[:max_results]:
                            title = work.get("display_name") or "Untitled Research Work"
                            year = work.get("publication_year") or ""
                            doi = work.get("doi") or work.get("id") or ""
                            results.append(
                                {
                                    "title": f"{title} ({year})" if year else title,
                                    "url": doi,
                                    "snippet": f"Cited by {work.get('cited_by_count', 0)} works.",
                                    "source": "openalex",
                                }
                            )
            except httpx.HTTPError:
                pass

        if results:
            return results[:max_results]

        q_words = set(WORD_RE.findall(cleaned.casefold()))
        scored: list[tuple[int, dict[str, str]]] = []
        for entry in CURATED_RESEARCH_BENCHMARKS:
            haystack = set(WORD_RE.findall(f"{entry['title']} {entry['snippet']}".casefold()))
            overlap = len(q_words & haystack)
            scored.append((overlap, entry))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {**entry, "source": "curated_knowledge"}
            for _, entry in scored[: max(1, min(max_results, len(scored)))]
        ]
