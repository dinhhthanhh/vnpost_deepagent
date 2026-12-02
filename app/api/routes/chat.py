"""Các điểm cuối hội thoại chính: `/health`, `/chat`, `/chat/stream` (SSE) và `/chat/approve` (HITL)."""

import json
from collections.abc import Iterator
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain.messages import HumanMessage
from langchain_core.messages import AIMessageChunk
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from app.api.auth import resolve_principal
from app.api.runtime import FrameworkRuntime
from app.api.schemas.requests import ApprovalRequest, ChatRequest, ChatResponse
from app.core.agent_config import Principal
from app.core.logger import TraceCallback

chat_router = APIRouter(tags=["Chat & Supervisor Orchestration"])


def get_runtime(request: Request) -> FrameworkRuntime:
    """Lấy thể hiện `FrameworkRuntime` gắn trên `app.state`."""
    return request.app.state.runtime


def _has_pending_interrupt(graph: CompiledStateGraph[Any, Any, Any, Any], thread_id: str) -> bool:
    snapshot = graph.get_state({"configurable": {"thread_id": thread_id}}, subgraphs=True)
    return bool(
        snapshot.interrupts or any(getattr(task, "interrupts", ()) for task in snapshot.tasks)
    )


def _extract_routed_agents(result: dict[str, Any]) -> list[str]:
    plan = result.get("plan")
    if plan is not None and getattr(plan, "tasks", None):
        return [task.agent_name for task in plan.tasks]
    return [
        str(item["agent"]) for item in (result.get("agent_outputs") or []) if "agent" in item
    ]


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _make_run_config(
    thread_id: str,
    principal: Principal,
    tracer: TraceCallback,
) -> RunnableConfig:
    return {
        "configurable": {"thread_id": thread_id},
        "metadata": {
            "user_id": principal.user_id,
            "tenant_id": principal.tenant_id,
            "role": principal.role,
        },
        "callbacks": [tracer],
    }


def _build_chat_response(
    *,
    thread_id: str,
    principal: Principal,
    result: dict[str, Any],
    tracer: TraceCallback,
) -> ChatResponse:
    routed_agents = _extract_routed_agents(result)
    interrupts = result.get("__interrupt__") or ()
    if interrupts:
        first = interrupts[0]
        raw_payload = first.value if hasattr(first, "value") else first
        payload = raw_payload if isinstance(raw_payload, dict) else {"value": raw_payload}
        draft = payload.get("draft", {}) if isinstance(payload.get("draft"), dict) else {}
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
        if draft:
            answer = (
                f"Đã soạn bản nháp email `{draft.get('draft_id', '')}` gửi tới "
                f'`{draft.get("recipient", "")}` với tiêu đề "{draft.get("subject", "")}". '
                "Phiên đang tạm dừng chờ duyệt (`approve` / `edit` / `reject`) qua `/chat/approve`."
            )
        else:
            answer = "Phiên đang tạm dừng chờ con người kiểm duyệt qua `/chat/approve`."

        return ChatResponse(
            thread_id=thread_id,
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            role=principal.role,
            status="interrupted",
            routed_agents=routed_agents,
            answer=answer,
            total_duration_ms=tracer.total_ms(),
            total_tokens=tracer.total_tokens,
            interrupt_payload=payload,
            trace=tracer.steps,
        )

    return ChatResponse(
        thread_id=thread_id,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        role=principal.role,
        status="completed",
        routed_agents=routed_agents,
        answer=str(result.get("final_answer", "")),
        total_duration_ms=tracer.total_ms(),
        total_tokens=tracer.total_tokens,
        interrupt_payload=None,
        trace=tracer.steps,
    )


@chat_router.get("/health")
def health_check(runtime: Annotated[FrameworkRuntime, Depends(get_runtime)]) -> dict[str, Any]:
    """Kiểm tra trạng thái sẵn sàng của hệ thống, mô hình, RAG và danh sách Agent YAML."""
    return {
        "status": "ok",
        "llm_model": runtime.settings.llm_model,
        "llm_base_url": runtime.settings.llm_base_url,
        "embedding_provider": runtime.settings.embedding_provider,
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
    if _has_pending_interrupt(graph, thread_id):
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
        },
        config=_make_run_config(thread_id, principal, tracer),
    )
    return _build_chat_response(
        thread_id=thread_id,
        principal=principal,
        result=result,
        tracer=tracer,
    )


@chat_router.post("/chat/stream")
def chat_stream_endpoint(
    req: ChatRequest,
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> StreamingResponse:
    """Phát luồng tiến trình điều phối và từng token phản hồi theo chuẩn Server-Sent Events (SSE)."""
    graph = runtime.get_supervisor_graph()
    thread_id = req.thread_id or f"thread-{uuid4().hex[:8]}"
    if _has_pending_interrupt(graph, thread_id):
        raise HTTPException(
            status_code=409,
            detail=f"Phiên '{thread_id}' đang tạm dừng chờ phê duyệt qua `/chat/approve`.",
        )

    tracer = TraceCallback()
    run_cfg = _make_run_config(thread_id, principal, tracer)

    def _event_generator() -> Iterator[str]:
        for mode, chunk in graph.stream(
            {
                "messages": [HumanMessage(content=req.message)],
                "principal": principal,
                "target_agent": req.agent_name,
            },
            config=run_cfg,
            stream_mode=["updates", "messages"],
        ):
            if mode == "messages":
                msg, meta = chunk
                node_name = (meta or {}).get("langgraph_node", "")
                if isinstance(msg, AIMessageChunk) and msg.text and node_name != "router":
                    yield _format_sse("token", {"node": node_name, "delta": msg.text})
                continue

            if "__interrupt__" in chunk:
                first = chunk["__interrupt__"][0]
                payload = first.value if hasattr(first, "value") else first
                yield _format_sse("interrupt", {"thread_id": thread_id, "data": payload})
                continue

            for node_name, update in chunk.items():
                summary: dict[str, Any] = {"node": node_name}
                if isinstance(update, dict):
                    if update.get("plan") is not None and hasattr(update["plan"], "model_dump"):
                        summary["plan"] = update["plan"].model_dump()
                    if update.get("agent_outputs"):
                        summary["agent_outputs"] = update["agent_outputs"]
                    if update.get("final_answer"):
                        summary["final_answer"] = update["final_answer"]
                yield _format_sse("node_update", summary)

        yield _format_sse(
            "done",
            {
                "thread_id": thread_id,
                "total_duration_ms": tracer.total_ms(),
                "total_tokens": tracer.total_tokens,
            },
        )

    return StreamingResponse(_event_generator(), media_type="text/event-stream")


@chat_router.post("/chat/approve", response_model=ChatResponse)
def approve_hitl_endpoint(
    req: ApprovalRequest,
    principal: Annotated[Principal, Depends(resolve_principal)],
    runtime: Annotated[FrameworkRuntime, Depends(get_runtime)],
) -> ChatResponse:
    """Kiểm tra thẩm quyền độc lập và tiếp tục phiên đang chờ duyệt qua `Command(resume=...)`."""
    if not principal.can_approve_hitl:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Vai trò '{principal.role}' không có thẩm quyền phê duyệt HITL. "
                "Chỉ nhân viên vận hành (operator) hoặc quản lý (manager) mới được phép duyệt."
            ),
        )

    graph = runtime.get_supervisor_graph()
    if not _has_pending_interrupt(graph, req.thread_id):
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
                "edited_recipient": req.edited_recipient,
                "edited_subject": req.edited_subject,
                "edited_body": req.edited_body,
                "approver": principal,
            }
        ),
        config=_make_run_config(req.thread_id, principal, tracer),
    )
    return _build_chat_response(
        thread_id=req.thread_id,
        principal=principal,
        result=result,
        tracer=tracer,
    )
