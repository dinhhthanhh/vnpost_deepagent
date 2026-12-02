"""Quản lý Agent Templates, YAML Configs và tạo nóng Agent mới qua `AgentFactory`."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from app.api.auth import resolve_principal
from app.api.routes.chat import get_runtime
from app.api.runtime import FrameworkRuntime
from app.api.schemas.requests import AgentConfigSummary, DynamicAgentRunRequest
from app.core.agent_config import Principal, SubagentSpecConfig
from app.core.exceptions import AgentFrameworkError

agents_router = APIRouter(tags=["Agent Templates & Factory"])


def _summarize_agent_configs(runtime: FrameworkRuntime) -> list[AgentConfigSummary]:
    summaries: list[AgentConfigSummary] = []
    for name in sorted(runtime.agents):
        cfg = runtime.agents[name].config
        subagent_names = [
            s if isinstance(s, str) else s.name
            for s in cfg.subagents
            if isinstance(s, (str, SubagentSpecConfig))
        ]
        summaries.append(
            AgentConfigSummary(
                name=cfg.name,
                type=cfg.type,
                description=cfg.description,
                model_profile=cfg.model.profile,
                tools=list(cfg.tools),
                planning_enabled=cfg.planning.enabled,
                subagents=subagent_names,
                include_sources=cfg.output.include_sources,
                allowed_roles=list(cfg.allowed_roles),
            )
        )
    return summaries


@agents_router.get("/agents/templates")
def list_templates(
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Liệt kê 6 lớp Agent Template chuẩn và các công cụ dùng chung trong `ToolRegistry`."""
    return {
        "templates": runtime.factory.templates.list_templates(),
        "available_tools": runtime.factory.deps.tool_registry.list_tool_names(),
    }


@agents_router.get("/agents/configs", response_model=list[AgentConfigSummary])
@agents_router.get("/specs", response_model=list[AgentConfigSummary])
def list_loaded_agent_configs(
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> list[AgentConfigSummary]:
    """Liệt kê toàn bộ các Agent đã khởi tạo từ thư mục `configs/*.yaml`."""
    return _summarize_agent_configs(runtime)


@agents_router.post("/agents/from-config")
def create_and_run_agent_from_config(
    req: DynamicAgentRunRequest,
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Khởi tạo Agent mới từ cấu hình động qua `AgentFactory` và chạy thử ngay lập tức."""
    if not principal.can_approve_hitl:
        raise HTTPException(
            status_code=403,
            detail="Chỉ operator hoặc manager mới được phép khởi tạo Agent động.",
        )
    try:
        agent = runtime.factory.build_agent(req.config)
        run_res = agent.run(req.query, context=principal)
        if req.register_globally:
            runtime.register_agent(agent)
    except AgentFrameworkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "registered_globally": req.register_globally,
        "agent_name": run_res.agent_name,
        "agent_type": run_res.agent_type,
        "thread_id": run_res.thread_id,
        "status": run_res.status,
        "answer": run_res.answer,
        "duration_ms": run_res.duration_ms,
        "total_tokens": run_res.total_tokens,
        "trace": run_res.trace,
    }


@agents_router.get("/agents/threads/{thread_id}/state")
def inspect_thread_state(
    thread_id: str,
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> dict[str, Any]:
    """Truy xuất trạng thái lưu trữ Checkpointer của một phiên hội thoại `thread_id`."""
    graph = runtime.get_supervisor_graph()
    snap = graph.get_state({"configurable": {"thread_id": thread_id}}, subgraphs=True)
    values = snap.values or {}
    messages = values.get("messages") or []
    has_interrupt = bool(
        snap.interrupts or any(getattr(t, "interrupts", ()) for t in snap.tasks)
    )
    return {
        "thread_id": thread_id,
        "message_count": len(messages),
        "next_nodes": list(snap.next),
        "has_pending_interrupt": has_interrupt,
        "last_answer": values.get("final_answer", ""),
    }
