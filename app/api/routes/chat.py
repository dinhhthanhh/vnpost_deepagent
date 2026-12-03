"""Các điểm cuối hội thoại chính: `/health`, `/chat` và `/chat/approve` (phê duyệt HITL)."""

from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from langchain.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from app.api.auth import resolve_principal
from app.api.runtime import FrameworkRuntime
from app.api.schemas.requests import ApprovalRequest, ChatRequest, ChatResponse
from app.core.agent_config import Principal
from app.core.logger import TraceCallback
from app.memory.checkpointer import has_pending_interrupt

chat_router = APIRouter(tags=["Chat & Supervisor Orchestration"])


def get_runtime(request: Request) -> FrameworkRuntime:
    """Lấy đối tượng `FrameworkRuntime` dùng chung gắn trên `app.state`."""
    return request.app.state.runtime


def _extract_routed_agents(result: dict[str, Any]) -> list[str]:
    plan = result.get("plan")
    if plan is not None and getattr(plan, "tasks", None):
        return [task.agent_name for task in plan.tasks]
    return [
        str(item["agent"]) for item in (result.get("agent_outputs") or []) if "agent" in item
    ]


def _make_run_config(
    thread_id: str,
    principal: Principal,
    tracer: TraceCallback,
) -> RunnableConfig:
    return {
        "configurable": {"thread_id": thread_id},
        "metadata": {"user_id": principal.user_id},
        "callbacks": [tracer],
    }


def _build_chat_response(
    *,
    thread_id: str,
    principal: Principal,
    runtime: FrameworkRuntime,
    result: dict[str, Any],
    tracer: TraceCallback,
) -> ChatResponse:
    routed_agents = _extract_routed_agents(result)
    agent_types = [
        runtime.agents[name].config.type for name in routed_agents if name in runtime.agents
    ]
    interrupts = result.get("__interrupt__") or ()
    status: Literal["completed", "interrupted", "error"] = "completed"
    payload: dict[str, Any] | None = None
    answer = str(result.get("final_answer", ""))

    if interrupts:
        first = interrupts[0]
        raw_payload = first.value if hasattr(first, "value") else first
        payload = raw_payload if isinstance(raw_payload, dict) else {"value": raw_payload}
        tracer.steps.append(
            {
                "step": len(tracer.steps) + 1,
                "type": "hitl_interrupt",
                "name": payload.get("type", "human_approval"),
                "duration_ms": 0.0,
                "status": "interrupted",
                "output": payload,
            }
        )
        status = "interrupted"
        sources = payload.get("sources") or []
        source_note = f" (nguồn: {', '.join(sources)})" if sources else ""
        answer = (
            f"Đã hoàn thành bản nháp phân tích{source_note}. "
            "Phiên đang tạm dừng chờ xác nhận (`approve` / `edit` / `reject`) qua `/chat/approve`."
        )

    return ChatResponse(
        execution_id=f"exec-{uuid4().hex[:12]}",
        thread_id=thread_id,
        user_id=principal.user_id,
        status=status,
        routed_agents=routed_agents,
        agent_types=agent_types,
        answer=answer,
        error=None,
        total_duration_ms=tracer.total_ms(),
        total_tokens=tracer.total_tokens,
        interrupt_payload=payload,
        trace=tracer.steps,
    )


@chat_router.get("/health")
def health_check(runtime: Annotated[FrameworkRuntime, Depends(get_runtime)]) -> dict[str, Any]:
    """Kiểm tra trạng thái sẵn sàng của hệ thống, mô hình, RAG và danh sách Agent YAML."""
    return {
        "status": "ok",
        "llm_model": runtime.settings.llm_model,
        "llm_base_url": runtime.settings.llm_base_url,
        "reranker_enabled": runtime.settings.reranker_enabled,
        "persistence": runtime.persistence_backend,
        "indexed_documents": runtime.knowledge_base.document_count,
        "agents": sorted(runtime.agents.keys()),
    }


@chat_router.post("/chat", response_model=ChatResponse)
def chat_endpoint(
    req: ChatRequest,
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> ChatResponse:
    """Phân tích yêu cầu qua Supervisor Router (hoặc chạy thẳng `agent_name`) và trả kết quả."""
    if req.agent_name and req.agent_name not in runtime.agents:
        raise HTTPException(
            status_code=404,
            detail=f"Không tìm thấy Agent '{req.agent_name}'. Hiện có: {sorted(runtime.agents)}",
        )

    graph = runtime.get_supervisor_graph()
    thread_id = req.thread_id or f"thread-{uuid4().hex[:8]}"
    if has_pending_interrupt(graph, thread_id):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Phiên '{thread_id}' đang tạm dừng chờ phê duyệt Human-in-the-Loop. "
                "Vui lòng gọi `/chat/approve` để hoàn tất trước khi gửi câu hỏi mới."
            ),
        )

    tracer = TraceCallback()
    result = graph.invoke(
        {
            "messages": [HumanMessage(content=req.message)],
            "principal": principal,
            "target_agent": req.agent_name,
            "file_ids": req.file_ids,
            "output_format": req.output_format,
        },
        config=_make_run_config(thread_id, principal, tracer),
    )
    return _build_chat_response(
        thread_id=thread_id,
        principal=principal,
        runtime=runtime,
        result=result,
        tracer=tracer,
    )


@chat_router.post("/chat/approve", response_model=ChatResponse)
def approve_hitl_endpoint(
    req: ApprovalRequest,
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> ChatResponse:
    """Tiếp tục phiên đang tạm dừng chờ duyệt báo cáo thông qua `Command(resume=...)`."""
    graph = runtime.get_supervisor_graph()
    if not has_pending_interrupt(graph, req.thread_id):
        raise HTTPException(
            status_code=400,
            detail=f"Phiên '{req.thread_id}' hiện không có tác vụ nào đang chờ phê duyệt.",
        )

    tracer = TraceCallback()
    result = graph.invoke(
        Command(
            resume={
                "decision": req.decision,
                "reason": req.reason,
                "edited_report": req.edited_report,
                "approver": principal,
            }
        ),
        config=_make_run_config(req.thread_id, principal, tracer),
    )
    return _build_chat_response(
        thread_id=req.thread_id,
        principal=principal,
        runtime=runtime,
        result=result,
        tracer=tracer,
    )
