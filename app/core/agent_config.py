"""Chuẩn hóa cấu hình YAML/JSON cho bộ Agent Template (Build once, configure many agents)."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.core.exceptions import ConfigurationError

AgentTemplateType = Literal["chat", "tool", "rag", "workflow", "memory", "deep_agent"]
RoleType = Literal["customer", "operator", "manager"]
ModelProfile = Literal["fast", "reasoning"]

ROLE_ALLOWED_AGENTS: dict[RoleType, tuple[str, ...]] = {
    "customer": (
        "chat_assistant",
        "tool_assistant",
        "rag_assistant",
        "memory_assistant",
        "notify_hitl",
    ),
    "operator": ("*",),
    "manager": ("*",),
}


@dataclass(frozen=True)
class Principal:
    """Thông tin định danh và phân quyền người dùng đã xác thực tại tầng API Gateway."""

    user_id: str
    tenant_id: str = "vnpost_hn"
    role: RoleType = "operator"

    def can_access_agent(self, agent_name: str) -> bool:
        """Kiểm tra vai trò hiện tại có được phép gọi tác nhân chỉ định hay không."""
        allowed = ROLE_ALLOWED_AGENTS.get(self.role, ())
        return "*" in allowed or agent_name in allowed

    @property
    def can_approve_hitl(self) -> bool:
        """Kiểm tra quyền phê duyệt các điểm dừng Human-in-the-Loop (operator/manager)."""
        return self.role in {"operator", "manager"}


class ModelConfig(BaseModel):
    """Cấu hình mô hình ngôn ngữ độc lập nhà cung cấp cho từng Agent Template."""

    provider: str = Field(default="openai", description="Nhà cung cấp mô hình (openai, anthropic, google_genai).")
    name: str | None = Field(default=None, description="Tên model cụ thể; để trống sẽ lấy từ Settings.")
    profile: ModelProfile = Field(default="fast", description="Hồ sơ suy luận: fast (low) hoặc reasoning (medium).")
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    base_url: str | None = Field(default=None, description="URL máy chủ vLLM/OpenAI-compatible tùy chọn.")


class PromptConfig(BaseModel):
    """Cấu hình nguồn System Prompt (đường dẫn tệp trong prompts/ hoặc chuỗi trực tiếp)."""

    system: str | None = Field(default=None, description="Đường dẫn tệp prompt (vd: prompts/research_agent.txt) hoặc nội dung trực tiếp.")


class MemoryConfig(BaseModel):
    """Cấu hình bộ nhớ hội thoại ngắn hạn (Checkpointer) và dài hạn liên phiên (Store)."""

    enabled: bool = True
    checkpointer: Literal["auto", "memory", "postgres", "none"] = "auto"
    long_term_store: bool = False
    summarization_enabled: bool = False
    max_tokens_before_summary: int = Field(default=4000, ge=500)


class PlanningConfig(BaseModel):
    """Cấu hình lập kế hoạch công việc (opt-in TodoListMiddleware trong Deep Agents v0.7)."""

    enabled: bool = False
    max_steps: int = Field(default=8, ge=1, le=30)


class WorkflowConfig(BaseModel):
    """Cấu hình chi tiết cho các đồ thị trạng thái LangGraph (WorkflowAgent)."""

    graph_name: Literal["document_analysis", "notify_hitl"] = "document_analysis"
    max_retries: int = Field(default=2, ge=0, le=5)
    require_human_approval: bool = False
    enable_verification: bool = True


class FilesystemConfig(BaseModel):
    """Cấu hình hệ thống tệp ảo, kỹ năng (Skills) và vùng ghi an toàn cho Deep Agents."""

    enabled: bool = True
    skills: list[str] = Field(default_factory=list)
    memory_files: list[str] = Field(default_factory=list)
    writable_paths: list[str] = Field(default_factory=lambda: ["/reports/**"])


class OutputConfig(BaseModel):
    """Cấu hình định dạng đầu ra và yêu cầu trích dẫn nguồn."""

    format: Literal["markdown", "structured_report", "concise"] = "markdown"
    include_sources: bool = False


class SubagentSpecConfig(BaseModel):
    """Cấu hình một tác nhân con chuyên biệt (SubAgent) trong Deep Agents."""

    name: str = Field(..., min_length=1)
    description: str = Field(..., min_length=1)
    prompt: str | None = None
    tools: list[str] = Field(default_factory=list)
    read_scopes: list[str] = Field(default_factory=list)
    mode: Literal["isolated", "fork"] = "isolated"
    max_steps: int = Field(default=4, ge=1, le=15)


class AgentConfig(BaseModel):
    """Đặc tả cấu hình thống nhất để khởi tạo bất kỳ Agent nào qua AgentFactory."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1, description="Tên định danh duy nhất của agent.")
    type: AgentTemplateType = Field(..., description="Loại template: chat, tool, rag, workflow, memory, deep_agent.")
    description: str = Field(default="", description="Mô tả nhiệm vụ để Router hoặc người dùng lựa chọn.")
    model: ModelConfig = Field(default_factory=ModelConfig)
    prompt: PromptConfig = Field(default_factory=PromptConfig)
    tools: list[str] = Field(default_factory=list)
    read_scopes: list[str] = Field(default_factory=list)
    write_scopes: list[str] = Field(default_factory=list)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    planning: PlanningConfig = Field(default_factory=PlanningConfig)
    workflow: WorkflowConfig = Field(default_factory=WorkflowConfig)
    filesystem: FilesystemConfig = Field(default_factory=FilesystemConfig)
    subagents: list[str | SubagentSpecConfig] = Field(default_factory=list)
    output: OutputConfig = Field(default_factory=OutputConfig)
    allowed_roles: list[RoleType] = Field(
        default_factory=lambda: ["customer", "operator", "manager"]
    )

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AgentConfig":
        """Chuẩn hóa dữ liệu cấu hình từ dict phẳng hoặc dict bọc dưới khóa `agent`."""
        if not isinstance(raw, dict):
            raise ConfigurationError("Cấu hình Agent phải là một đối tượng từ điển (dict/YAML mapping).")
        payload = dict(raw["agent"]) if isinstance(raw.get("agent"), dict) else dict(raw)

        # Hỗ trợ cú pháp ngắn gọn `model: "model-name"` và `memory: True` từ ví dụ mục 4.1
        if isinstance(payload.get("model"), str):
            payload["model"] = {"name": payload["model"]}
        if isinstance(payload.get("memory"), bool):
            payload["memory"] = {"enabled": payload["memory"]}
        if isinstance(payload.get("prompt"), str):
            payload["prompt"] = {"system": payload["prompt"]}
        if "max_steps" in payload and "planning" not in payload:
            payload["planning"] = {"enabled": payload.get("type") == "deep_agent", "max_steps": payload["max_steps"]}

        # Tự động suy diễn quyền đọc cơ bản từ danh sách công cụ nếu file YAML không khai báo tường minh
        if payload.get("tools") and not payload.get("read_scopes"):
            inferred_scopes: list[str] = []
            for tool_name in payload["tools"]:
                if tool_name in {"document_search", "list_documents", "read_document_chunks"}:
                    inferred_scopes.append("documents:read")
                elif tool_name in {"calculator", "convert_currency"}:
                    inferred_scopes.append("calculator:read")
                elif tool_name == "web_search":
                    inferred_scopes.append("search:read")
                elif tool_name == "get_weather_forecast":
                    inferred_scopes.append("weather:read")
            payload["read_scopes"] = sorted(set(inferred_scopes))

        try:
            return cls.model_validate(payload)
        except Exception as exc:
            raise ConfigurationError(f"Cấu hình Agent không hợp lệ: {exc}") from exc

    @classmethod
    def from_yaml(cls, path: str | Path) -> "AgentConfig":
        """Đọc và xác thực đặc tả Agent từ tệp cấu hình YAML."""
        yaml_path = Path(path)
        if not yaml_path.is_file():
            raise ConfigurationError(f"Không tìm thấy tệp cấu hình YAML: {yaml_path}")
        try:
            content = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigurationError(f"Lỗi cú pháp YAML trong tệp '{yaml_path.name}': {exc}") from exc
        if not isinstance(content, dict):
            raise ConfigurationError(f"Tệp YAML '{yaml_path.name}' phải chứa một mapping ở cấp gốc.")
        return cls.from_dict(content)
