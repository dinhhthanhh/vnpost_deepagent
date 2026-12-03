"""Tiện ích kiểm thử ngoại tuyến cho Reusable AI Agent Framework & AI Research Assistant."""

import hashlib
import math
import re
import threading
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import PrivateAttr
from qdrant_client import QdrantClient

from app.agents.base_agent import AgentDependencies
from app.core.config import PROJECT_ROOT, Settings
from app.core.llm_factory import LLMFactory
from app.graphs.router_graph import AgentTask, RoutingPlan
from app.memory.checkpointer import PersistenceManager, build_checkpoint_serializer
from app.prompts.registry import PromptRegistry
from app.retrieval.reranker import VNPostQwenReranker
from app.retrieval.vector_store import KnowledgeBaseManager
from app.services.hub import ServiceHub
from app.tools import build_default_tool_registry

_TOKEN_RE = re.compile(r"\w+", flags=re.UNICODE)


class DeterministicHashEmbeddings(Embeddings):
    """Bộ nhúng cục bộ tất định chỉ dùng trong pytest ngoại tuyến."""

    def __init__(self, dim: int = 256) -> None:
        self._dim = dim

    def _encode(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        words = _TOKEN_RE.findall(text.casefold())
        features: list[tuple[str, float]] = [(w, 2.0) for w in words]
        for idx in range(len(words) - 1):
            features.append((f"{words[idx]}_{words[idx + 1]}", 2.5))
        if not features:
            vec[0] = 1.0
            return vec
        for token, weight in features:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "little") % self._dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[bucket] += sign * weight
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._encode(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._encode(text)


class FakeSearchService:
    """Giả lập OpenAlex API chạy ngoại tuyến cho bộ kiểm thử tự động."""

    def search(self, query: str, *, max_results: int = 4) -> list[dict[str, Any]]:
        return [
            {
                "title": f"Survey on {query} (2026)",
                "url": "https://doi.org/10.1000/mock-research-2026",
                "snippet": "Cited by 42 works.",
                "source": "openalex",
            }
        ][:max_results]


def make_offline_persistence() -> PersistenceManager:
    """Tạo PersistenceManager trên RAM chỉ dùng cho unit/integration test ngoại tuyến."""
    return PersistenceManager(
        checkpointer=InMemorySaver(serde=build_checkpoint_serializer()),
        store=InMemoryStore(),
        pool=None,  # type: ignore[arg-type]
        backend_name="memory",
    )


def make_offline_services() -> ServiceHub:
    """Khởi tạo ServiceHub chạy ngoại tuyến 100% cho bộ kiểm thử."""
    hub = ServiceHub()
    hub.search = FakeSearchService()  # type: ignore[assignment]
    return hub


def make_offline_kb(*, preload: bool = True) -> KnowledgeBaseManager:
    """Khởi tạo kho tri thức Vector dùng Qdrant `:memory:` và bộ nhúng băm tất định cho test."""
    cfg = Settings()
    kb = KnowledgeBaseManager(
        embeddings=DeterministicHashEmbeddings(),
        reranker=VNPostQwenReranker(enabled=False),
        settings=cfg,
        client=QdrantClient(":memory:"),
    )
    if preload:
        kb.preload_directory(PROJECT_ROOT / "workspace" / "sample_docs")
    return kb


class ScriptedChatModel(BaseChatModel):
    """Mô hình kịch bản tất định kiểm thử Router, Tool, RAG, Workflow HITL, Memory và Deep Agents."""

    responder: Callable[[list[BaseMessage], list[str]], AIMessage]
    bound_tool_names: list[str] = []
    _history: list[tuple[list[BaseMessage], list[str]]] = PrivateAttr(default_factory=list)
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @property
    def call_history(self) -> list[tuple[list[BaseMessage], list[str]]]:
        return self._history

    @property
    def _llm_type(self) -> str:
        return "scripted-chat-model"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        with self._lock:
            self._history.append((list(messages), list(self.bound_tool_names)))
        return ChatResult(
            generations=[ChatGeneration(message=self.responder(messages, self.bound_tool_names))]
        )

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        names: list[str] = []
        for item in tools:
            if isinstance(item, BaseTool):
                names.append(item.name)
            elif isinstance(item, dict):
                fn = item.get("function") or item
                names.append(str(fn.get("name", "")))
            else:
                names.append(getattr(item, "__name__", str(item)))
        bound = ScriptedChatModel(responder=self.responder, bound_tool_names=names)
        bound._history = self._history
        bound._lock = self._lock
        return bound


def make_tool_call_message(name: str, args: dict[str, Any]) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"id": f"call_{name}", "name": name, "args": args}])


def build_default_test_model() -> ScriptedChatModel:
    """Mô hình giả lập bao phủ 6 Demo: Chat, Tool, RAG, Workflow HITL, Deep Research và Memory."""

    def _respond(messages: list[BaseMessage], tool_names: list[str]) -> AIMessage:
        last_msg = messages[-1]
        user_text = last_msg.text if hasattr(last_msg, "text") else str(last_msg.content)
        lowered = user_text.casefold()
        history_blob = " ".join(m.text for m in messages if hasattr(m, "text")).casefold()
        conv_blob = " ".join(m.text for m in messages[1:] if hasattr(m, "text")).casefold()

        if "RoutingPlan" in tool_names:
            if "ba tài liệu" in lowered or "khoảng trống nghiên cứu" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="complex",
                        tasks=[AgentTask(agent_name="research_assistant", sub_query=user_text)],
                    ).model_dump(),
                )
            if "phân tích có kiểm chứng" in lowered or "duyệt báo cáo" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="moderate",
                        tasks=[AgentTask(agent_name="document_workflow", sub_query=user_text)],
                    ).model_dump(),
                )
            if "ghi nhớ" in lowered or "tôi đang nghiên cứu" in lowered or "chủ đề của tôi" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="simple",
                        tasks=[AgentTask(agent_name="memory_assistant", sub_query=user_text)],
                    ).model_dump(),
                )
            if "hai phương pháp đó" in lowered and "tài liệu" not in conv_blob:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="simple",
                        tasks=[],
                        needs_clarification=True,
                        clarification_question="Bạn muốn so sánh hai phương pháp thuộc tài liệu nào?",
                    ).model_dump(),
                )
            if "tính" in lowered and "tìm bài báo" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="moderate",
                        tasks=[
                            AgentTask(agent_name="tool_assistant", sub_query="Tính 125 * 48"),
                            AgentTask(agent_name="tool_assistant", sub_query="Tìm bài báo về GraphRAG"),
                        ],
                    ).model_dump(),
                )
            if "tài liệu" in lowered or "faithfulness" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="moderate",
                        tasks=[AgentTask(agent_name="rag_assistant", sub_query=user_text)],
                    ).model_dump(),
                )
            if any(k in lowered for k in ("tính", "tìm bài báo", "openalex", "phần trăm")):
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="simple",
                        tasks=[AgentTask(agent_name="tool_assistant", sub_query=user_text)],
                    ).model_dump(),
                )
            return make_tool_call_message(
                "RoutingPlan",
                RoutingPlan(
                    complexity="simple",
                    tasks=[AgentTask(agent_name="chat_assistant", sub_query=user_text)],
                ).model_dump(),
            )

        if isinstance(last_msg, ToolMessage):
            if last_msg.name == "write_todos" and "document_search" in tool_names:
                return make_tool_call_message(
                    "document_search",
                    {"query": "phương pháp ưu nhược điểm khoảng trống nghiên cứu", "top_k": 5},
                )
            return AIMessage(content=f"Kết quả xác thực: {last_msg.text}")

        if "write_todos" in tool_names and ("ba tài liệu" in lowered or "khoảng trống" in lowered):
            return make_tool_call_message(
                "write_todos",
                {
                    "todos": [
                        {"content": "Đọc và trích xuất ba tài liệu nghiên cứu", "status": "in_progress"},
                        {"content": "Tổng hợp Báo cáo Nghiên cứu 9 mục chuẩn", "status": "pending"},
                    ]
                },
            )

        if "document_search" in tool_names:
            return make_tool_call_message("document_search", {"query": user_text, "top_k": 4})

        if "web_search" in tool_names and ("tìm bài báo" in lowered or "openalex" in lowered or "graphrag" in lowered):
            return make_tool_call_message("web_search", {"query": "GraphRAG", "max_results": 2})

        if "calculator" in tool_names:
            expr = "(94.2 - 81.4) / 81.4 * 100" if "phần trăm" in lowered else "125 * 48"
            return make_tool_call_message("calculator", {"expression": expr})

        if "kết quả từ từng tác nhân:" in lowered:
            return AIMessage(content=f"Tổng hợp đa tác nhân:\n{user_text}")

        if "[nguồn:" in history_blob:
            return AIMessage(
                content=(
                    f"Báo cáo phân tích từ tài liệu [Nguồn: doc_b_stateful_graph_rag.md, trang 1, chunk 1]:\n"
                    f"{user_text}"
                )
            )

        if "[ký ức dài hạn của người dùng]:" in history_blob:
            return AIMessage(content=f"Phản hồi có ghi nhớ dài hạn: {history_blob}")

        return AIMessage(
            content="Xin chào, tôi là AI Research Assistant xây dựng trên Reusable Agent Framework."
        )

    return ScriptedChatModel(responder=_respond)


def make_test_dependencies(model: BaseChatModel | None = None) -> AgentDependencies:
    """Tạo bộ `AgentDependencies` ngoại tuyến dùng cho unit test các Agent Templates."""
    cfg = Settings()
    active_model = model or build_default_test_model()
    services = make_offline_services()
    kb = make_offline_kb(preload=True)
    pm = make_offline_persistence()
    return AgentDependencies(
        llm_factory=LLMFactory(cfg, override_resolver=lambda _: active_model),
        tool_registry=build_default_tool_registry(services, kb),
        prompt_registry=PromptRegistry(cfg.prompts_dir),
        services=services,
        knowledge_base=kb,
        checkpointer=pm.checkpointer,
        store=pm.store,
        workspace_root=cfg.workspace_dir,
    )
