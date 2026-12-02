"""Giao diện trừu tượng `BaseAgent` thống nhất cho toàn bộ các Agent Template (Mục 4.1)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Command

from app.core.agent_config import AgentConfig, Principal
from app.core.llm_factory import LLMFactory
from app.core.logger import TraceCallback
from app.memory.checkpointer import create_memory_checkpointer, create_memory_store
from app.prompts.registry import PromptRegistry
from app.retrieval.vector_store import KnowledgeBaseManager
from app.services.hub import ServiceHub
from app.tools.registry import ToolRegistry


@dataclass
class AgentDependencies:
    """Tập hợp các thành phần hạ tầng dùng chung được tiêm vào từng Agent Template."""

    llm_factory: LLMFactory
    tool_registry: ToolRegistry
    prompt_registry: PromptRegistry
    services: ServiceHub
    knowledge_base: KnowledgeBaseManager
    checkpointer: BaseCheckpointSaver | None = None
    store: BaseStore | None = None
    workspace_root: Path | None = None


@dataclass
class AgentRunResult:
    """Kết quả chuẩn hóa khi thực thi bất kỳ Agent Template nào."""

    agent_name: str
    agent_type: str
    thread_id: str
    status: str
    answer: str
    duration_ms: float
    total_tokens: int = 0
    interrupt_payload: dict[str, Any] | None = None
    trace: list[dict[str, Any]] = field(default_factory=list)


class BaseAgent(ABC):
    """Lớp cơ sở thống nhất vòng đời `build() -> run() / resume() -> get_state()` cho mọi Agent."""

    def __init__(
        self,
        config: AgentConfig | dict[str, Any],
        deps: AgentDependencies,
    ) -> None:
        self.config = config if isinstance(config, AgentConfig) else AgentConfig.from_dict(config)
        self.deps = deps
        self._compiled_with_cp: CompiledStateGraph[Any, Any, Any, Any] | None = None
        self._compiled_stateless: CompiledStateGraph[Any, Any, Any, Any] | None = None

    def _resolve_checkpointer(self, *, attach_checkpointer: bool) -> BaseCheckpointSaver | None:
        if not attach_checkpointer or not self.config.memory.enabled or self.config.memory.checkpointer == "none":
            return None
        return self.deps.checkpointer or create_memory_checkpointer()

    def _resolve_store(self) -> BaseStore | None:
        if not self.config.memory.long_term_store:
            return None
        return self.deps.store or create_memory_store()

    def _resolve_system_prompt(self, default_prompt: str = "") -> str:
        return self.deps.prompt_registry.resolve(
            self.config.prompt.system,
            default=default_prompt,
        )

    @abstractmethod
    def _compile_graph(
        self,
        *,
        checkpointer: BaseCheckpointSaver | None,
        store: BaseStore | None,
    ) -> CompiledStateGraph[Any, Any, Any, Any]:
        """Phương thức riêng của từng Template để biên dịch đồ thị/agent tương ứng."""

    def build(self, *, attach_checkpointer: bool = True) -> CompiledStateGraph[Any, Any, Any, Any]:
        """Biên dịch và lưu đệm thể hiện đồ thị thực thi của Agent."""
        if attach_checkpointer:
            if self._compiled_with_cp is None:
                self._compiled_with_cp = self._compile_graph(
                    checkpointer=self._resolve_checkpointer(attach_checkpointer=True),
                    store=self._resolve_store(),
                )
            return self._compiled_with_cp

        if self._compiled_stateless is None:
            self._compiled_stateless = self._compile_graph(
                checkpointer=None,
                store=self._resolve_store(),
            )
        return self._compiled_stateless

    def run(
        self,
        query: str,
        context: Principal | None = None,
        *,
        thread_id: str | None = None,
    ) -> AgentRunResult:
        """Thực thi một lượt yêu cầu trên Agent và chuẩn hóa đầu ra kèm Trace."""
        graph = self.build(attach_checkpointer=True)
        principal = context or Principal(user_id="default_user", role="operator")
        tid = thread_id or f"thread-{uuid4().hex[:8]}"
        tracer = TraceCallback()
        run_cfg: RunnableConfig = {
            "configurable": {"thread_id": tid},
            "callbacks": [tracer],
            "metadata": {
                "agent_name": self.config.name,
                "agent_type": self.config.type,
                "user_id": principal.user_id,
            },
        }
        raw = graph.invoke(
            {
                "user_query": query,
                "messages": [HumanMessage(content=query)],
                "principal": principal,
            },
            config=run_cfg,
            context=principal,
        )
        return self._format_result(tid=tid, raw=raw, tracer=tracer)

    def resume(
        self,
        decision: dict[str, Any],
        *,
        thread_id: str,
        context: Principal | None = None,
    ) -> AgentRunResult:
        """Tiếp tục phiên Agent đang tạm dừng ở điểm `interrupt()` qua `Command(resume=...)`."""
        graph = self.build(attach_checkpointer=True)
        principal = context or Principal(user_id="default_operator", role="operator")
        tracer = TraceCallback()
        run_cfg: RunnableConfig = {
            "configurable": {"thread_id": thread_id},
            "callbacks": [tracer],
        }
        raw = graph.invoke(
            Command(resume={**decision, "approver": principal}),
            config=run_cfg,
            context=principal,
        )
        return self._format_result(tid=thread_id, raw=raw, tracer=tracer)

    def get_state(self, thread_id: str) -> dict[str, Any]:
        """Truy xuất trạng thái lưu trữ hiện tại của phiên `thread_id` từ Checkpointer."""
        if not self.config.memory.enabled or self.config.memory.checkpointer == "none":
            return {"thread_id": thread_id, "values": {}, "next": [], "has_interrupt": False}
        graph = self.build(attach_checkpointer=True)
        snap = graph.get_state({"configurable": {"thread_id": thread_id}}, subgraphs=True)
        has_interrupt = bool(
            snap.interrupts or any(getattr(t, "interrupts", ()) for t in snap.tasks)
        )
        msg_count = len((snap.values or {}).get("messages", []))
        return {
            "thread_id": thread_id,
            "agent_name": self.config.name,
            "message_count": msg_count,
            "next": list(snap.next),
            "has_interrupt": has_interrupt,
        }

    def _format_result(
        self,
        *,
        tid: str,
        raw: dict[str, Any],
        tracer: TraceCallback,
    ) -> AgentRunResult:
        interrupts = raw.get("__interrupt__") or ()
        if interrupts:
            first = interrupts[0]
            val = first.value if hasattr(first, "value") else first
            payload = val if isinstance(val, dict) else {"value": val}
            return AgentRunResult(
                agent_name=self.config.name,
                agent_type=self.config.type,
                thread_id=tid,
                status="interrupted",
                answer="Phiên thực thi đang tạm dừng chờ con người phê duyệt (Human-in-the-loop).",
                duration_ms=tracer.total_ms(),
                total_tokens=tracer.total_tokens,
                interrupt_payload=payload,
                trace=tracer.steps,
            )

        answer = str(raw.get("final_answer") or "")
        if not answer and raw.get("messages"):
            last = raw["messages"][-1]
            answer = last.text if hasattr(last, "text") else str(last.content)

        return AgentRunResult(
            agent_name=self.config.name,
            agent_type=self.config.type,
            thread_id=tid,
            status="completed",
            answer=answer,
            duration_ms=tracer.total_ms(),
            total_tokens=tracer.total_tokens,
            interrupt_payload=None,
            trace=tracer.steps,
        )
