"""Nhà máy `AgentFactory` và `TemplateRegistry` giúp tạo Agent mới từ file YAML hoặc dict."""

from pathlib import Path
from typing import Any

from app.agents.base_agent import AgentDependencies, BaseAgent
from app.agents.chat_agent import BasicChatAgent
from app.agents.memory_agent import MemoryAgent
from app.agents.rag_agent import RAGAgent
from app.agents.research_agent import ResearchAgent
from app.agents.tool_agent import ToolCallingAgent
from app.agents.workflow_agent import WorkflowAgent
from app.core.agent_config import AgentConfig
from app.core.config import Settings, get_settings
from app.core.exceptions import ConfigurationError
from app.core.llm_factory import LLMFactory
from app.memory.checkpointer import create_persistence
from app.prompts.registry import PromptRegistry
from app.retrieval.vector_store import KnowledgeBaseManager
from app.services.hub import ServiceHub
from app.tools import build_default_tool_registry

DEFAULT_TEMPLATES: dict[str, type[BaseAgent]] = {
    "chat": BasicChatAgent,
    "tool": ToolCallingAgent,
    "rag": RAGAgent,
    "workflow": WorkflowAgent,
    "memory": MemoryAgent,
    "deep_agent": ResearchAgent,
}


class TemplateRegistry:
    """Sổ đăng ký các lớp Agent Template cho phép mở rộng thêm loại agent mới mà không sửa lõi."""

    def __init__(self) -> None:
        self._templates: dict[str, type[BaseAgent]] = dict(DEFAULT_TEMPLATES)

    def register(self, agent_type: str, cls: type[BaseAgent]) -> None:
        """Đăng ký hoặc ghi đè một lớp template theo mã loại."""
        self._templates[agent_type] = cls

    def get(self, agent_type: str) -> type[BaseAgent]:
        """Lấy lớp Agent tương ứng với `type` trong cấu hình."""
        if agent_type not in self._templates:
            raise ConfigurationError(
                f"Loại agent không được hỗ trợ: '{agent_type}'. Hỗ trợ: {sorted(self._templates)}"
            )
        return self._templates[agent_type]

    def list_templates(self) -> list[dict[str, str]]:
        """Liệt kê danh sách các Agent Template hiện có trong hệ thống."""
        return [
            {
                "type": key,
                "class_name": cls.__name__,
                "description": (cls.__doc__ or "").strip(),
            }
            for key, cls in self._templates.items()
        ]


def build_default_dependencies(settings: Settings | None = None) -> AgentDependencies:
    """Tạo bộ phụ thuộc kết nối PostgreSQL + Qdrant khi gọi `AgentFactory.create(config)` độc lập."""
    cfg = settings or get_settings()
    persistence = create_persistence(cfg.database_url)
    services = ServiceHub()
    kb = KnowledgeBaseManager(settings=cfg)
    return AgentDependencies(
        llm_factory=LLMFactory(cfg),
        tool_registry=build_default_tool_registry(services, kb),
        prompt_registry=PromptRegistry(cfg.prompts_dir),
        services=services,
        knowledge_base=kb,
        checkpointer=persistence.checkpointer,
        store=persistence.store,
        workspace_root=cfg.workspace_dir,
    )


class AgentFactory:
    """Nhà máy khởi tạo Agent từ cấu hình Python dict hoặc tệp YAML."""

    def __init__(
        self,
        deps: AgentDependencies | None = None,
        template_registry: TemplateRegistry | None = None,
    ) -> None:
        self.deps = deps or build_default_dependencies()
        self.templates = template_registry or TemplateRegistry()

    def build_agent(self, config: AgentConfig | dict[str, Any]) -> BaseAgent:
        """Khởi tạo thể hiện `BaseAgent` từ `AgentConfig` hoặc `dict`."""
        parsed = config if isinstance(config, AgentConfig) else AgentConfig.from_dict(config)
        template_cls = self.templates.get(parsed.type)
        return template_cls(parsed, self.deps)

    def from_yaml(self, yaml_path: str | Path) -> BaseAgent:
        """Đọc tệp cấu hình `.yaml` và khởi tạo Agent tương ứng."""
        cfg = AgentConfig.from_yaml(yaml_path)
        return self.build_agent(cfg)

    def load_directory(self, configs_dir: str | Path) -> dict[str, BaseAgent]:
        """Nạp toàn bộ các tệp `.yaml`/`.yml` trong thư mục thành từ điển Agent sẵn sàng phục vụ."""
        folder = Path(configs_dir)
        if not folder.is_dir():
            raise ConfigurationError(f"Không tìm thấy thư mục cấu hình: {folder}")
        loaded: dict[str, BaseAgent] = {}
        for file_path in sorted(folder.iterdir()):
            if file_path.is_file() and file_path.suffix.lower() in {".yaml", ".yml"}:
                agent = self.from_yaml(file_path)
                loaded[agent.config.name] = agent
        return loaded

    @staticmethod
    def create(
        config: AgentConfig | dict[str, Any],
        deps: AgentDependencies | None = None,
    ) -> BaseAgent:
        """Phương thức tĩnh tương thích trực tiếp giao diện mẫu `AgentFactory.create(config)`."""
        return AgentFactory(deps=deps).build_agent(config)
