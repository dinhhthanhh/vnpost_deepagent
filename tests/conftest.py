"""Tiện ích kiểm thử ngoại tuyến cho Reusable AI Agent Framework."""

import threading
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from pydantic import PrivateAttr

from app.agents.base_agent import AgentDependencies
from app.core.config import PROJECT_ROOT, Settings
from app.core.exceptions import WeatherServiceError
from app.core.llm_factory import LLMFactory
from app.graphs.router_graph import AgentTask, RoutingPlan
from app.memory.checkpointer import create_memory_checkpointer, create_memory_store
from app.prompts.registry import PromptRegistry
from app.retrieval.embeddings import DeterministicHashEmbeddings
from app.retrieval.vector_store import KnowledgeBaseManager
from app.services.hub import ServiceHub
from app.tools import build_default_tool_registry


class FakeWeatherService:
    """Giả lập Open-Meteo chạy ngoại tuyến cho bộ kiểm thử tự động."""

    _DATA: dict[str, dict[str, Any]] = {
        "HÀ NỘI": {
            "location": "Hà Nội",
            "country": "Việt Nam",
            "timezone": "Asia/Ho_Chi_Minh",
            "current": {"temperature_c": 24.5, "condition": "Ít mây"},
            "daily_forecast": [{"date": "2026-12-02", "condition": "Ít mây", "temp_max_c": 26.0}],
        },
        "ĐÀ NẴNG": {
            "location": "Đà Nẵng",
            "country": "Việt Nam",
            "timezone": "Asia/Ho_Chi_Minh",
            "current": {"temperature_c": 27.0, "condition": "Có mây rải rác"},
            "daily_forecast": [
                {"date": "2026-12-02", "condition": "Có mây rải rác", "temp_max_c": 29.0},
                {"date": "2026-12-03", "condition": "Mưa rào nhẹ", "temp_max_c": 27.0},
            ],
        },
    }

    def forecast(self, city: str, *, days: int = 3) -> dict[str, Any]:
        key = city.strip().upper()
        if key not in self._DATA:
            raise WeatherServiceError(f"Không tìm thấy thành phố: '{city}'.")
        payload = dict(self._DATA[key])
        payload["daily_forecast"] = payload["daily_forecast"][:days]
        return payload


def make_offline_services() -> ServiceHub:
    """Khởi tạo ServiceHub chạy ngoại tuyến 100%."""
    cfg = Settings(database_url=None)
    hub = ServiceHub(settings=cfg, allow_remote_search=False)
    hub.weather = FakeWeatherService()  # type: ignore[assignment]
    return hub


def make_offline_kb(*, preload: bool = True) -> KnowledgeBaseManager:
    """Khởi tạo kho tri thức Vector dùng bộ nhúng băm tất định ngoại tuyến."""
    cfg = Settings(database_url=None)
    kb = KnowledgeBaseManager(embeddings=DeterministicHashEmbeddings(), settings=cfg)
    if preload:
        kb.preload_directory(PROJECT_ROOT / "workspace" / "sample_docs")
    return kb


class ScriptedChatModel(BaseChatModel):
    """Mô hình kịch bản tất định kiểm thử đầy đủ Router, Tool, RAG, Workflow, HITL và Deep Agents."""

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
        return ChatResult(generations=[ChatGeneration(message=self.responder(messages, self.bound_tool_names))])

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
    """Mô hình giả lập bao phủ các kịch bản đơn/đa tác nhân, RAG, Workflow, HITL và Deep Research."""

    def _respond(messages: list[BaseMessage], tool_names: list[str]) -> AIMessage:
        last_msg = messages[-1]
        user_text = last_msg.text if hasattr(last_msg, "text") else str(last_msg.content)
        lowered = user_text.casefold()
        history_blob = " ".join(m.text for m in messages if hasattr(m, "text")).casefold()

        if "RoutingPlan" in tool_names:
            if "ba tài liệu" in lowered or "khoảng trống nghiên cứu" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="complex",
                        tasks=[AgentTask(agent_name="research_assistant", sub_query=user_text)],
                    ).model_dump(),
                )
            if "phân tích có kiểm chứng" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="moderate",
                        tasks=[AgentTask(agent_name="document_workflow", sub_query=user_text)],
                    ).model_dump(),
                )
            if "tài liệu" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="moderate",
                        tasks=[AgentTask(agent_name="rag_assistant", sub_query=user_text)],
                    ).model_dump(),
                )
            if "gửi email" in lowered or "thông báo" in lowered:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="moderate",
                        tasks=[AgentTask(agent_name="notify_hitl", sub_query=user_text)],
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
            if ("đổi thành 6 vé" in lowered or "ở đó" in lowered) and "đà nẵng" in history_blob:
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="moderate",
                        tasks=[
                            AgentTask(agent_name="tool_assistant", sub_query="Thời tiết ngày mai tại Đà Nẵng"),
                            AgentTask(agent_name="tool_assistant", sub_query="Tính tổng tiền 6 vé 1850000 cộng 10% thuế"),
                        ],
                    ).model_dump(),
                )
            if "thời tiết" in lowered and ("tính" in lowered or "vé" in lowered):
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="moderate",
                        tasks=[
                            AgentTask(agent_name="tool_assistant", sub_query="Xem thời tiết Đà Nẵng hôm nay"),
                            AgentTask(agent_name="tool_assistant", sub_query="Tính tổng tiền 4 vé 1850000 cộng 10% thuế"),
                        ],
                    ).model_dump(),
                )
            if "thời tiết" in lowered and not any(c in lowered for c in ("hà nội", "đà nẵng")):
                return make_tool_call_message(
                    "RoutingPlan",
                    RoutingPlan(
                        complexity="simple",
                        tasks=[],
                        needs_clarification=True,
                        clarification_question="Bạn muốn xem thời tiết ở thành phố nào?",
                    ).model_dump(),
                )
            if any(k in lowered for k in ("thời tiết", "tính", "quy đổi", "usd")):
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

        if "EmailDraftInput" in tool_names:
            return make_tool_call_message(
                "EmailDraftInput",
                {
                    "recipient": "minh@example.com",
                    "subject": "Báo cáo tổng hợp nghiên cứu",
                    "body": f"Chào anh Minh,\nNội dung tổng hợp: {user_text}",
                },
            )

        if isinstance(last_msg, ToolMessage):
            if last_msg.name == "write_todos" and "document_search" in tool_names:
                return make_tool_call_message(
                    "document_search",
                    {"query": "phương pháp ưu nhược điểm khoảng trống tài liệu A B C", "top_k": 5},
                )
            return AIMessage(content=f"Kết quả xác thực: {last_msg.text}")

        if "write_todos" in tool_names and ("ba tài liệu" in lowered or "khoảng trống" in lowered):
            return make_tool_call_message(
                "write_todos",
                {
                    "todos": [
                        {"content": "Đọc và trích xuất ba tài liệu A, B, C", "status": "in_progress"},
                        {"content": "Tổng hợp báo cáo nghiên cứu", "status": "pending"},
                    ]
                },
            )

        if "document_search" in tool_names:
            return make_tool_call_message("document_search", {"query": user_text, "top_k": 4})

        if "get_weather_forecast" in tool_names and "thời tiết" in lowered:
            city = "Đà Nẵng" if "đà nẵng" in lowered else "Hà Nội"
            return make_tool_call_message("get_weather_forecast", {"city": city, "days": 3})

        if "calculator" in tool_names:
            if "usd" in lowered:
                return make_tool_call_message(
                    "convert_currency",
                    {"amount": 500, "from_currency": "USD", "to_currency": "VND"},
                )
            expr = "6 * 1850000 * 1.1" if "6 vé" in lowered else "4 * 1850000 * 1.1"
            return make_tool_call_message("calculator", {"expression": expr})

        if "kết quả từ từng tác nhân:" in lowered:
            return AIMessage(content=f"Tổng hợp đa tác nhân:\n{user_text}")

        if "[nguồn:" in history_blob:
            return AIMessage(content=f"Báo cáo phân tích từ tài liệu:\n{user_text}")

        if "[ký ức dài hạn của người dùng]:" in history_blob:
            return AIMessage(content=f"Phản hồi có ghi nhớ dài hạn: {history_blob}")

        return AIMessage(content="Xin chào, tôi là AI Research Assistant xây dựng trên Reusable Agent Framework.")

    return ScriptedChatModel(responder=_respond)


def make_test_dependencies(model: BaseChatModel | None = None) -> AgentDependencies:
    """Tạo bộ `AgentDependencies` ngoại tuyến dùng cho unit test các Agent Templates."""
    cfg = Settings(database_url=None)
    active_model = model or build_default_test_model()
    services = make_offline_services()
    kb = make_offline_kb(preload=True)
    return AgentDependencies(
        llm_factory=LLMFactory(cfg, override_resolver=lambda _: active_model),
        tool_registry=build_default_tool_registry(services, kb),
        prompt_registry=PromptRegistry(cfg.prompts_dir),
        services=services,
        knowledge_base=kb,
        checkpointer=create_memory_checkpointer(),
        store=create_memory_store(),
        workspace_root=cfg.workspace_dir,
    )
