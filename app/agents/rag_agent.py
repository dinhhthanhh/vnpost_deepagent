"""Template 3 — RAGAgent (`type: rag`) hỏi đáp trên tài liệu riêng kèm trích dẫn nguồn."""

from typing import Any

from langchain.agents import create_agent
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from app.agents.base_agent import BaseAgent
from app.core.agent_config import Principal
from app.core.middleware import build_agent_middlewares

DEFAULT_RAG_TOOLS = ("document_search", "list_documents", "read_document_chunks")


class RAGAgent(BaseAgent):
    """Agentic RAG kết hợp BGE-M3 + Qwen3-Reranker-8B và yêu cầu trích dẫn nguồn chặt chẽ."""

    def _compile_graph(
        self,
        *,
        checkpointer: BaseCheckpointSaver | None,
        store: BaseStore | None,
    ) -> CompiledStateGraph[Any, Any, Any, Any]:
        model = self.deps.llm_factory.create(self.config.model)
        requested_tools = self.config.tools or list(DEFAULT_RAG_TOOLS)
        scopes = set(self.config.read_scopes) | {"documents:read"}
        tools = self.deps.tool_registry.resolve(
            requested_tools,
            allowed_read_scopes=sorted(scopes),
            allowed_write_scopes=self.config.write_scopes,
        )
        system_prompt = self._resolve_system_prompt("prompts/rag_agent.txt")
        if self.config.output.include_sources and "[Nguồn:" not in system_prompt:
            system_prompt += "\nLuôn đính kèm nhãn trích dẫn `[Nguồn: ...]` cho mọi thông tin từ tài liệu."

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
