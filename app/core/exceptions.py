"""Hệ thống phân cấp ngoại lệ chuẩn hóa cho toàn bộ Agent Framework."""


class AgentFrameworkError(RuntimeError):
    """Ngoại lệ gốc cho mọi lỗi phát sinh trong Agent Framework."""


class ConfigurationError(AgentFrameworkError):
    """Lỗi cấu hình YAML/AgentConfig, thiếu template hoặc sai thông số model."""


class ToolScopeError(PermissionError, AgentFrameworkError):
    """Lỗi vi phạm phạm vi quyền tối thiểu (least-privilege scope) khi gắn hoặc gọi công cụ."""


class DocumentProcessingError(AgentFrameworkError):
    """Lỗi tải, giải mã hoặc phân mảnh tài liệu (PDF, DOCX, TXT, MD)."""


class ExternalServiceError(AgentFrameworkError):
    """Lỗi kết nối hoặc dữ liệu trả về từ dịch vụ bên ngoài (Embedding, Reranker, OpenAlex)."""


class CalculatorServiceError(ExternalServiceError):
    """Ngoại lệ khi biểu thức toán học không hợp lệ hoặc chứa phép toán không được phép."""
