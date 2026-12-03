"""Template 5 — MemoryAgent (`type: memory`) kết hợp Checkpointer (ngắn hạn) & BaseStore (dài hạn)."""

import re
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict
from uuid import uuid4

from langchain.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.messages import AnyMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from app.agents.base_agent import BaseAgent
from app.core.agent_config import Principal
from app.core.exceptions import ConfigurationError
from app.core.middleware import redact_sensitive_text

MEMORY_TRIGGERS = (
    "hãy nhớ",
    "ghi nhớ",
    "tôi tên là",
    "tôi đang nghiên cứu",
    "chủ đề của tôi là",
    "sở thích của tôi",
    "lưu ý rằng",
    "remember that",
    "my research focus",
)


class MemoryAgentState(TypedDict, total=False):
    """Trạng thái của MemoryAgent gồm lịch sử phiên hiện tại và ký ức liên phiên."""

    user_query: str
    messages: Annotated[list[AnyMessage], add_messages]
    principal: Principal
    recalled_memories: list[str]
    final_answer: str


def _should_persist_fact(text: str) -> bool:
    lowered = text.casefold()
    return any(trigger in lowered for trigger in MEMORY_TRIGGERS)


class MemoryAgent(BaseAgent):
    """Agent duy trì cả trạng thái phiên (`thread_id`) lẫn bộ nhớ cá nhân liên phiên (`BaseStore`)."""

    def _compile_graph(
        self,
        *,
        checkpointer: BaseCheckpointSaver | None,
        store: BaseStore | None,
    ) -> CompiledStateGraph[Any, Any, Any, Any]:
        model = self.deps.llm_factory.create(self.config.model)
        active_store = store or self.deps.store
        if active_store is None:
            raise ConfigurationError("MemoryAgent yêu cầu BaseStore (PostgresStore) hợp lệ.")
        base_prompt = self._resolve_system_prompt("prompts/memory_agent.txt")

        def recall_and_store_node(state: MemoryAgentState) -> dict[str, Any]:
            principal = state.get("principal") or Principal(user_id="researcher_01")
            namespace = ("user_memories", principal.user_id)
            raw_q = state.get("user_query", "").strip()
            if not raw_q and state.get("messages"):
                last = state["messages"][-1]
                raw_q = last.text if hasattr(last, "text") else str(last.content)

            safe_q = redact_sensitive_text(raw_q)
            if safe_q and _should_persist_fact(safe_q):
                fact = re.sub(r"\s+", " ", safe_q).strip()
                active_store.put(
                    namespace,
                    f"mem-{uuid4().hex[:8]}",
                    {"fact": fact, "updated_at": datetime.now(UTC).isoformat()},
                )

            items = active_store.search(namespace, limit=10)
            memories = [
                str(item.value.get("fact", ""))
                for item in items
                if isinstance(item.value, dict) and item.value.get("fact")
            ]
            return {"user_query": raw_q, "recalled_memories": memories}

        def respond_node(state: MemoryAgentState, config: RunnableConfig) -> dict[str, Any]:
            memories = state.get("recalled_memories") or []
            mem_block = (
                "\n".join(f"- {m}" for m in memories)
                if memories
                else "(Chưa có ghi chú dài hạn nào từ các phiên trước)"
            )
            sys_msg = SystemMessage(
                content=f"{base_prompt}\n\n[Ký ức dài hạn của người dùng]:\n{mem_block}"
            )
            recent = list(state.get("messages") or [])[-8:]
            if not recent and state.get("user_query"):
                recent = [HumanMessage(content=state["user_query"])]

            reply = model.invoke([sys_msg, *recent], config=config)
            return {"final_answer": reply.text, "messages": [AIMessage(content=reply.text)]}

        builder = StateGraph(MemoryAgentState)
        builder.add_node("recall_memory", recall_and_store_node)
        builder.add_node("respond", respond_node)
        builder.add_edge(START, "recall_memory")
        builder.add_edge("recall_memory", "respond")
        builder.add_edge("respond", END)

        return builder.compile(checkpointer=checkpointer, store=active_store)
