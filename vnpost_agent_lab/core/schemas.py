"""Các cấu trúc dữ liệu yêu cầu và phản hồi cho dịch vụ API hội thoại."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    """Yêu cầu gửi câu hỏi hội thoại tới trợ lý thời tiết."""

    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(..., min_length=1, description="Nội dung câu hỏi của người dùng.")
    thread_id: str | None = Field(default=None, description="Mã phiên hội thoại ngắn hạn.")
    user_id: str | None = Field(default=None, description="Mã định danh người dùng gửi yêu cầu.")


class ApprovalRequest(BaseModel):
    """Yêu cầu xác nhận đồng ý hoặc từ chối thao tác đang tạm dừng chờ phê duyệt."""

    model_config = ConfigDict(str_strip_whitespace=True)

    thread_id: str = Field(..., min_length=1, description="Mã phiên hội thoại đang chờ phê duyệt.")
    user_id: str | None = Field(default=None, description="Mã định danh người dùng phê duyệt.")
    approved: bool = Field(default=True, description="Cho phép thực hiện thao tác hay từ chối.")


class ChatResponse(BaseModel):
    """Kết quả phản hồi hội thoại kèm tổng thời gian và chi tiết từng bước thực thi."""

    thread_id: str
    user_id: str
    status: Literal["completed", "interrupted"]
    answer: str
    total_duration_ms: float
    interrupt_requests: list[dict[str, Any]] | None = None
    trace: list[dict[str, Any]]
