"""Template 6 — ResearchAgent (`type: deep_agent`) xây dựng trên Deep Agents 0.7."""

from collections.abc import Sequence
from typing import Any

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends.filesystem import FilesystemBackend
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from app.agents.base_agent import BaseAgent
from app.core.agent_config import Principal
from app.core.middleware import build_agent_middlewares
from app.graphs.research_graph import resolve_subagents


def build_fs_permissions(writable_paths: Sequence[str]) -> list[FilesystemPermission]:
    """Khóa quyền ghi trên thư mục ảo: chỉ cho phép ghi vào các đường dẫn được cấp, chặn phần còn lại."""
    # Deep Agents đánh giá quyền theo nguyên tắc khớp đầu tiên (first-match-wins),
    # nên các quy tắc "allow" phải đứng trước quy tắc "deny /**".
    rules: list[FilesystemPermission] = []
    if writable_paths:
        rules.append(
            FilesystemPermission(operations=["write"], paths=list(writable_paths), mode="allow")
        )
    rules.append(FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"))
    return rules


class ResearchAgent(BaseAgent):
    """Deep Research Agent: Opt-in Planning (`TodoListMiddleware`), Subagents, Virtual FS & Skills."""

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
        system_prompt = self._resolve_system_prompt("prompts/research_agent.txt")

        # Lưu ý kỹ thuật Deep Agents v0.7: Task planning (`write_todos`) là opt-in qua TodoListMiddleware
        middlewares = build_agent_middlewares(
            max_tool_calls=self.config.planning.max_steps,
            max_model_calls=self.config.planning.max_steps + 6,
            enable_tool_retry=True,
            enable_planning_todos=self.config.planning.enabled,
            enable_summarization=self.config.memory.summarization_enabled,
            summarization_model=model,
            max_tokens_before_summary=self.config.memory.max_tokens_before_summary,
        )

        subagents = (
            resolve_subagents(
                self.config.subagents,
                tool_registry=self.deps.tool_registry,
                prompt_registry=self.deps.prompt_registry,
            )
            if self.config.subagents
            else None
        )

        backend = None
        permissions = None
        skills = None
        memory_files = None
        fs_cfg = self.config.filesystem
        if fs_cfg.enabled and self.deps.workspace_root is not None:
            ws_dir = self.deps.workspace_root.resolve()
            (ws_dir / "reports").mkdir(parents=True, exist_ok=True)
            backend = FilesystemBackend(root_dir=str(ws_dir), virtual_mode=True)
            permissions = build_fs_permissions(fs_cfg.writable_paths)
            skills = list(fs_cfg.skills) if fs_cfg.skills else None
            memory_files = list(fs_cfg.memory_files) if fs_cfg.memory_files else None

        return create_deep_agent(
            model=model,
            tools=tools,
            system_prompt=system_prompt,
            middleware=middlewares,
            subagents=subagents,
            backend=backend,
            permissions=permissions,
            skills=skills,
            memory=memory_files,
            context_schema=Principal,
            checkpointer=checkpointer,
            store=store,
            name=self.config.name,
        )
