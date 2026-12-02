"""Định nghĩa cấu trúc dữ liệu Request/Response cho tầng REST API (Swagger/OpenAPI)."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.agent_config import AgentTemplateType, ModelProfile, RoleType


class ChatRequest(BaseModel):
    """Yêu cầu gửi tin nhắn tới Supervisor Router hoặc chỉ định trực tiếp một YAML Agent."""

    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(..., min_length=1, description="Câu hỏi hoặc yêu cầu bằng ngôn ngữ tự nhiên.")
    thread_id: str | None = Field(
        default=None,
        max_length=255,
        description="Mã phiên hội thoại ngắn hạn (tối đa 255 ký tự theo chuẩn PostgresSaver).",
    )
    agent_name: str | None = Field(
        default=None,
        description="Tùy chọn chỉ định chạy thẳng một Agent cụ thể trong `configs/*.yaml` (bỏ qua phân loại tự động).",
    )


class ApprovalRequest(BaseModel):
    """Yêu cầu phê duyệt, chỉnh sửa hoặc từ chối tác vụ đang tạm dừng ở điểm `interrupt()`."""

    model_config = ConfigDict(str_strip_whitespace=True)

    thread_id: str = Field(..., min_length=1, max_length=255)
    decision: Literal["approve", "edit", "reject"] = Field(default="approve")
    reason: str = Field(default="", description="Lý do từ chối hoặc ghi chú kiểm duyệt.")
    edited_recipient: str | None = None
    edited_subject: str | None = None
    edited_body: str | None = None


class ChatResponse(BaseModel):
    """Phản hồi chuẩn hóa từ hệ thống kèm danh sách tác nhân đã điều phối, token và trace."""

    thread_id: str
    user_id: str
    tenant_id: str
    role: RoleType
    status: Literal["completed", "interrupted"]
    routed_agents: list[str]
    answer: str
    total_duration_ms: float
    total_tokens: int = 0
    interrupt_payload: dict[str, Any] | None = None
    trace: list[dict[str, Any]]


class TextIngestRequest(BaseModel):
    """Yêu cầu nạp nhanh nội dung văn bản nghiên cứu vào kho tri thức Vector."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(..., min_length=1, description="Tên tài liệu (ví dụ `paper_d_rag.md`).")
    content: str = Field(..., min_length=10, description="Nội dung đầy đủ của tài liệu.")


class DynamicAgentRunRequest(BaseModel):
    """Khởi tạo nóng một Agent mới từ cấu hình JSON/YAML và chạy thử ngay (không cần viết lại code)."""

    config: dict[str, Any] = Field(..., description="Cấu hình Agent theo chuẩn `AgentConfig` / YAML.")
    query: str = Field(..., min_length=1, description="Câu hỏi chạy thử trên Agent vừa khởi tạo.")
    register_globally: bool = Field(
        default=False,
        description="Nếu đặt true, đăng ký luôn Agent này vào danh sách phục vụ của hệ thống.",
    )


class AgentConfigSummary(BaseModel):
    """Thông tin tóm tắt của một Agent được nạp từ `configs/*.yaml`."""

    name: str
    type: AgentTemplateType
    description: str
    model_profile: ModelProfile
    tools: list[str]
    planning_enabled: bool
    subagents: list[str]
    include_sources: bool
    allowed_roles: list[RoleType]
