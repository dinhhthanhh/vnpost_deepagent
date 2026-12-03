"""Quản lý danh sách Agent Template, tạo/xem cấu hình YAML và trạng thái phiên hội thoại."""

from typing import Annotated, Any

import yaml
from fastapi import APIRouter, Depends, HTTPException

from app.api.routes.chat import get_runtime
from app.api.runtime import FrameworkRuntime
from app.api.schemas.requests import AgentConfigCreateRequest, AgentConfigSummary
from app.core.agent_config import AgentConfig
from app.core.exceptions import ConfigurationError, ToolScopeError
from app.memory.checkpointer import snapshot_has_interrupt

agents_router = APIRouter(tags=["Agent Templates & Factory"])


def _to_summary(cfg: AgentConfig) -> AgentConfigSummary:
    return AgentConfigSummary(
        name=cfg.name,
        type=cfg.type,
        description=cfg.description,
        model_profile=cfg.model.profile,
        tools=list(cfg.tools),
        planning_enabled=cfg.planning.enabled,
        subagents=[s if isinstance(s, str) else s.name for s in cfg.subagents],
        include_sources=cfg.output.include_sources,
    )


@agents_router.get("/agents/templates")
def list_templates(
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Liệt kê 6 mẫu Agent chuẩn và các công cụ dùng chung đã đăng ký."""
    return {
        "templates": runtime.factory.templates.list_templates(),
        "available_tools": runtime.factory.deps.tool_registry.list_tool_names(),
    }


@agents_router.get("/agents/configs", response_model=list[AgentConfigSummary])
def list_loaded_agent_configs(
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> list[AgentConfigSummary]:
    """Liệt kê toàn bộ Agent đang hoạt động được nạp từ `configs/*.yaml` hoặc đăng ký qua API."""
    return [_to_summary(runtime.agents[name].config) for name in sorted(runtime.agents)]


@agents_router.post("/agents/configs", response_model=AgentConfigSummary)
def create_agent_from_config(
    req: AgentConfigCreateRequest,
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> AgentConfigSummary:
    """Tạo và đăng ký nóng một Agent mới từ cấu hình YAML hoặc JSON (Demo 6)."""
    if req.yaml_content and req.yaml_content.strip():
        try:
            raw_cfg = yaml.safe_load(req.yaml_content)
        except yaml.YAMLError as exc:
            raise HTTPException(status_code=400, detail=f"Lỗi cú pháp YAML: {exc}") from exc
    else:
        raw_cfg = req.config

    if not isinstance(raw_cfg, dict):
        raise HTTPException(status_code=400, detail="Cấu hình Agent phải là một đối tượng YAML/JSON mapping.")

    try:
        agent = runtime.register_agent(raw_cfg)
    except (ConfigurationError, ToolScopeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return _to_summary(agent.config)


@agents_router.get("/agents/threads/{thread_id}/state")
def inspect_thread_state(
    thread_id: str,
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Xem nhanh trạng thái đã lưu trong PostgreSQL của một phiên hội thoại `thread_id`."""
    graph = runtime.get_supervisor_graph()
    # Truyền subgraphs=True để phát hiện chính xác trạng thái tạm dừng bên trong subgraph workflow
    snap = graph.get_state({"configurable": {"thread_id": thread_id}}, subgraphs=True)
    values = snap.values or {}
    return {
        "thread_id": thread_id,
        "message_count": len(values.get("messages") or []),
        "next_nodes": list(snap.next),
        "has_pending_interrupt": snapshot_has_interrupt(snap),
        "last_answer": values.get("final_answer", ""),
    }
