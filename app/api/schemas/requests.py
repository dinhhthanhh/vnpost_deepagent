"""Định nghĩa cấu trúc dữ liệu Request/Response cho tầng REST API (Swagger/OpenAPI)."""

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from app.core.agent_config import AgentTemplateType, ModelProfile, OutputFormat


class ChatRequest(BaseModel):
    """Yêu cầu gửi câu hỏi tới Supervisor Router hoặc chỉ định trực tiếp một Agent."""

    model_config = ConfigDict(str_strip_whitespace=True, populate_by_name=True)

    message: str = Field(
        ...,
        min_length=1,
        validation_alias=AliasChoices("message", "query"),
        description="Câu hỏi hoặc yêu cầu nghiên cứu bằng ngôn ngữ tự nhiên (chấp nhận khóa `message` hoặc `query`).",
    )
    thread_id: str | None = Field(
        default=None,
        max_length=255,
        validation_alias=AliasChoices("thread_id", "session_id"),
        description="Mã phiên hội thoại (chấp nhận khóa `thread_id` hoặc `session_id`, tối đa 255 ký tự).",
    )
    agent_name: str | None = Field(
        default=None,
        description="Tùy chọn chỉ định chạy thẳng một Agent cụ thể (bỏ qua phân loại tự động của Router).",
    )
    file_ids: list[str] | None = Field(
        default=None,
        description="Danh sách mã `doc_id` hoặc tên tệp cần khoanh vùng phân tích trong kho Qdrant.",
    )
    output_format: OutputFormat | None = Field(
        default=None,
        description="Định dạng đầu ra mong muốn: `markdown`, `research_report` (9 mục chuẩn) hoặc `concise`.",
    )


class ApprovalRequest(BaseModel):
    """Yêu cầu phê duyệt, chỉnh sửa hoặc từ chối bản nháp đang tạm dừng ở điểm `interrupt()`."""

    model_config = ConfigDict(str_strip_whitespace=True, populate_by_name=True)

    thread_id: str = Field(
        ...,
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("thread_id", "session_id"),
    )
    decision: Literal["approve", "edit", "reject"] = Field(default="approve")
    reason: str = Field(default="", description="Lý do từ chối hoặc ghi chú kiểm duyệt.")
    edited_report: str | None = Field(
        default=None,
        description="Nội dung báo cáo đã chỉnh sửa (dùng khi `decision` là `edit`).",
    )


class ChatResponse(BaseModel):
    """Phản hồi chuẩn hóa từ hệ thống kèm mã lượt chạy, tác nhân, token, độ trễ và trace."""

    execution_id: str
    thread_id: str
    user_id: str
    status: Literal["completed", "interrupted", "error"]
    routed_agents: list[str]
    agent_types: list[str]
    answer: str
    error: str | None = None
    total_duration_ms: float
    total_tokens: int = 0
    interrupt_payload: dict[str, Any] | None = None
    trace: list[dict[str, Any]]


class AgentConfigCreateRequest(BaseModel):
    """Yêu cầu tạo và đăng ký Agent mới từ chuỗi YAML hoặc JSON cấu hình (Demo 6)."""

    yaml_content: str | None = Field(
        default=None,
        description="Nội dung cấu hình YAML hoàn chỉnh theo chuẩn `configs/*.yaml`.",
    )
    config: dict[str, Any] | None = Field(
        default=None,
        description="Đối tượng JSON cấu hình Agent (thay thế cho `yaml_content`).",
    )

    @model_validator(mode="after")
    def _require_payload(self) -> "AgentConfigCreateRequest":
        if not (self.yaml_content and self.yaml_content.strip()) and not self.config:
            raise ValueError("Cần cung cấp `yaml_content` hoặc `config` để khởi tạo Agent.")
        return self


class AgentConfigSummary(BaseModel):
    """Thông tin tóm tắt của một Agent đang hoạt động trong hệ thống."""

    name: str
    type: AgentTemplateType
    description: str
    model_profile: ModelProfile
    tools: list[str]
    planning_enabled: bool
    subagents: list[str]
    include_sources: bool
