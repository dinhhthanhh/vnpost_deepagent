"""Template 4 — WorkflowAgent (`type: workflow`) đóng gói StateGraph nhiều bước của LangGraph 1.2."""

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from app.agents.base_agent import BaseAgent
from app.core.exceptions import ConfigurationError
from app.graphs.document_graph import build_document_analysis_graph
from app.graphs.notify_graph import build_notify_hitl_graph


class WorkflowAgent(BaseAgent):
    """Agent thực thi theo đồ thị trạng thái kiểm soát chặt các bước, kiểm chứng và HITL."""

    def _compile_graph(
        self,
        *,
        checkpointer: BaseCheckpointSaver | None,
        store: BaseStore | None,
    ) -> CompiledStateGraph[Any, Any, Any, Any]:
        model = self.deps.llm_factory.create(self.config.model)
        wf = self.config.workflow

        if wf.graph_name == "document_analysis":
            system_prompt = self._resolve_system_prompt("prompts/document_workflow.txt")
            return build_document_analysis_graph(
                model=model,
                knowledge_base=self.deps.knowledge_base,
                system_prompt=system_prompt,
                max_retries=wf.max_retries,
                enable_verification=wf.enable_verification,
                require_human_approval=wf.require_human_approval,
                checkpointer=checkpointer,
            )

        if wf.graph_name == "notify_hitl":
            return build_notify_hitl_graph(
                notify_service=self.deps.services.notify,
                draft_model=model,
                agent_name=self.config.name,
                checkpointer=checkpointer,
            )

        raise ConfigurationError(f"Chưa hỗ trợ loại đồ thị workflow: '{wf.graph_name}'.")
