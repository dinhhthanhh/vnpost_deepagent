"""Workflow gửi thông báo Email có điểm dừng phê duyệt con người (`interrupt` / `Command(resume)`)."""

import re
from typing import Annotated, Any, TypedDict

from langchain.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from pydantic import BaseModel, Field, ValidationError

from app.core.agent_config import Principal
from app.core.middleware import redact_sensitive_text
from app.services.notify_service import NotifyService

EMAIL_EXTRACT_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

DRAFT_EMAIL_PROMPT = (
    "Bạn là trợ lý soạn thảo email chuyên nghiệp bằng tiếng Việt.\n"
    "Từ yêu cầu sau, hãy trích xuất chính xác địa chỉ email người nhận (`recipient`), "
    "soạn tiêu đề ngắn gọn (`subject`) và nội dung email mạch lạc đầy đủ thông tin (`body`)."
)


class EmailDraftInput(BaseModel):
    """Cấu trúc đầu ra có cấu trúc khi trích xuất bản nháp email."""

    recipient: str = Field(..., description="Địa chỉ email người nhận hợp lệ.")
    subject: str = Field(..., min_length=1, description="Tiêu đề ngắn gọn của email.")
    body: str = Field(..., min_length=1, description="Nội dung đầy đủ của email bằng tiếng Việt.")


class NotifyWorkflowState(TypedDict, total=False):
    """Trạng thái đồ thị soạn nháp -> tạm dừng phê duyệt -> gửi email."""

    user_query: str
    sub_query: str
    messages: Annotated[list[AnyMessage], add_messages]
    principal: Principal
    draft: dict[str, Any]
    approval_decision: dict[str, Any]
    agent_outputs: list[dict[str, Any]]
    final_answer: str


def _compose_draft_fields(
    query: str,
    model: BaseChatModel,
    config: RunnableConfig,
) -> tuple[str, str, str]:
    safe_query = redact_sensitive_text(query)
    try:
        structured = model.with_structured_output(EmailDraftInput)
        draft_in = structured.invoke(
            [
                SystemMessage(content=DRAFT_EMAIL_PROMPT),
                HumanMessage(content=safe_query),
            ],
            config=config,
        )
        if isinstance(draft_in, EmailDraftInput):
            return draft_in.recipient, draft_in.subject, redact_sensitive_text(draft_in.body)
    except (ValidationError, ValueError, TypeError):
        pass

    match = EMAIL_EXTRACT_RE.search(safe_query)
    recipient = match.group(0) if match else ""
    return recipient, "Báo cáo tổng hợp từ AI Research Assistant", safe_query


def build_notify_hitl_graph(
    *,
    notify_service: NotifyService,
    draft_model: BaseChatModel,
    agent_name: str = "notify_hitl",
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Biên dịch đồ thị gửi email tách biệt tuyệt đối bước dừng duyệt `interrupt()` và bước gửi."""

    def draft_email(state: NotifyWorkflowState, config: RunnableConfig) -> dict[str, Any]:
        raw_q = (state.get("sub_query") or state.get("user_query") or "").strip()
        if not raw_q and state.get("messages"):
            last = state["messages"][-1]
            raw_q = last.text if hasattr(last, "text") else str(last.content)
        principal = state.get("principal") or Principal(user_id="system", role="operator")
        recipient, subject, body = _compose_draft_fields(raw_q, draft_model, config)
        draft = notify_service.create_draft(
            recipient=recipient,
            subject=subject,
            body=body,
            principal=principal,
        )
        return {"user_query": raw_q, "draft": draft}

    def approval_gate(state: NotifyWorkflowState) -> dict[str, Any]:
        decision = interrupt(
            {
                "type": "email_approval",
                "draft": state["draft"],
            }
        )
        return {"approval_decision": decision if isinstance(decision, dict) else {}}

    def send_email(state: NotifyWorkflowState) -> dict[str, Any]:
        draft = state["draft"]
        decision_data = state.get("approval_decision") or {}
        default_principal = state.get("principal") or Principal(user_id="system", role="operator")
        approver: Principal = decision_data.get("approver") or default_principal
        action = decision_data.get("decision", "reject")
        reason = str(decision_data.get("reason", ""))

        if action == "reject":
            rejected = notify_service.reject_draft(
                draft_id=draft["draft_id"],
                approver=approver,
                reason=reason,
            )
            msg = (
                f"Bản nháp email `{rejected['draft_id']}` tới `{rejected['recipient']}` đã bị "
                f"hủy bởi `{approver.user_id}` (Lý do: {rejected['reject_reason']}). "
                "Không có email nào được gửi đi."
            )
            return {
                "final_answer": msg,
                "agent_outputs": [{"agent": agent_name, "content": msg}],
                "messages": [AIMessage(content=msg)],
            }

        sent = notify_service.send_email(
            draft=draft,
            approver=approver,
            idempotency_key=draft["idempotency_key"],
            edited_recipient=decision_data.get("edited_recipient") if action == "edit" else None,
            edited_subject=decision_data.get("edited_subject") if action == "edit" else None,
            edited_body=decision_data.get("edited_body") if action == "edit" else None,
        )
        action_label = "chỉnh sửa và gửi" if action == "edit" else "phê duyệt và gửi"
        msg = (
            f"Đã {action_label} email thành công:\n"
            f"- Mã thông báo: `{sent['message_id']}` (từ bản nháp `{sent['draft_id']}`)\n"
            f"- Người nhận: `{sent['recipient']}`\n"
            f"- Tiêu đề: {sent['subject']}\n"
            f"- Người duyệt: `{sent['approved_by']}`\n"
            f"- Khóa chống gửi trùng: `{sent['idempotency_key']}`"
        )
        return {
            "final_answer": msg,
            "agent_outputs": [{"agent": agent_name, "content": msg}],
            "messages": [AIMessage(content=msg)],
        }

    builder = StateGraph(NotifyWorkflowState)
    builder.add_node("draft_email", draft_email)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("send_email", send_email)
    builder.add_edge(START, "draft_email")
    builder.add_edge("draft_email", "approval_gate")
    builder.add_edge("approval_gate", "send_email")
    builder.add_edge("send_email", END)
    return builder.compile(checkpointer=checkpointer)
