"""Template 1 — BasicChatAgent (`type: chat`) xây dựng bằng `create_agent` của LangChain 1.5."""

from typing import Any

from langchain.agents import create_agent
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from app.agents.base_agent import BaseAgent
from app.core.agent_config import Principal
from app.core.middleware import build_agent_middlewares


class BasicChatAgent(BaseAgent):
    """Trợ lý trò chuyện nhiều lượt có che thông tin nhạy cảm (PII) và ghi nhớ ngữ cảnh phiên."""

    def _compile_graph(
        self,
        *,
        checkpointer: BaseCheckpointSaver | None,
        store: BaseStore | None,
    ) -> CompiledStateGraph[Any, Any, Any, Any]:
        model = self.deps.llm_factory.create(self.config.model)
        system_prompt = self._resolve_system_prompt("prompts/chat_agent.txt")
        middlewares = build_agent_middlewares(
            max_tool_calls=0,
            max_model_calls=self.config.planning.max_steps,
            enable_tool_retry=False,
            enable_summarization=self.config.memory.summarization_enabled,
            summarization_model=model,
            max_tokens_before_summary=self.config.memory.max_tokens_before_summary,
        )
        return create_agent(
            model=model,
            tools=[],
            system_prompt=system_prompt,
            middleware=middlewares,
            context_schema=Principal,
            checkpointer=checkpointer,
            store=store,
            name=self.config.name,
        )
