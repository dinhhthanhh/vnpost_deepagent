"""Template 2 — ToolCallingAgent (`type: tool`) dùng `create_agent` + `@tool` của LangChain 1.5."""

from typing import Any

from langchain.agents import create_agent
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from app.agents.base_agent import BaseAgent
from app.core.agent_config import Principal
from app.core.middleware import build_agent_middlewares


class ToolCallingAgent(BaseAgent):
    """Agent chủ động chọn và thực thi công cụ có kiểm tra quyền, thử lại và bọc lỗi."""

    def _compile_graph(
        self,
        *,
        checkpointer: BaseCheckpointSaver | None,
        store: BaseStore | None,
    ) -> CompiledStateGraph[Any, Any, Any, Any]:
        model = self.deps.llm_factory.create(self.config.model)
        tools = self.deps.tool_registry.resolve(
            self.config.tools,
            allowed_read_scopes=self.config.read_scopes,
            allowed_write_scopes=self.config.write_scopes,
        )
        system_prompt = self._resolve_system_prompt("prompts/tool_agent.txt")
        middlewares = build_agent_middlewares(
            max_tool_calls=self.config.planning.max_steps,
            max_model_calls=self.config.planning.max_steps + 4,
            enable_tool_retry=True,
            enable_summarization=self.config.memory.summarization_enabled,
            summarization_model=model,
            max_tokens_before_summary=self.config.memory.max_tokens_before_summary,
        )
        return create_agent(
            model=model,
            tools=tools,
            system_prompt=system_prompt,
            middleware=middlewares,
            context_schema=Principal,
            checkpointer=checkpointer,
            store=store,
            name=self.config.name,
        )
