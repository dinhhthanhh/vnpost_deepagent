"""FrameworkRuntime quản lý vòng đời toàn bộ hạ tầng: Persistence, RAG, AgentFactory & Supervisor."""

import threading
from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph

from app.agents.agent_factory import AgentFactory
from app.agents.base_agent import AgentDependencies, BaseAgent
from app.core.agent_config import AgentConfig, ModelProfile
from app.core.config import Settings
from app.core.llm_factory import LLMFactory
from app.graphs.router_graph import build_supervisor_router_graph
from app.memory.checkpointer import PersistenceManager, create_persistence
from app.prompts.registry import PromptRegistry
from app.retrieval.vector_store import KnowledgeBaseManager
from app.services.hub import ServiceHub
from app.tools import build_default_tool_registry


class FrameworkRuntime:
    """Điều phối khởi tạo trễ và chia sẻ tài nguyên cho toàn bộ các điểm cuối FastAPI."""

    def __init__(
        self,
        settings: Settings,
        *,
        model_getter: Callable[[ModelProfile], BaseChatModel] | None = None,
        services: ServiceHub | None = None,
        knowledge_base: KnowledgeBaseManager | None = None,
        persistence: PersistenceManager | None = None,
    ) -> None:
        self.settings = settings
        self._model_getter = model_getter
        self._persistence = persistence
        self._services = services
        self._kb = knowledge_base
        self._factory: AgentFactory | None = None
        self._agents: dict[str, BaseAgent] = {}
        self._supervisor: CompiledStateGraph[Any, Any, Any, Any] | None = None
        self._lock = threading.Lock()

    def startup(self) -> None:
        """Khởi tạo kết nối DB, kho tri thức Qdrant, nạp tài liệu mẫu và các YAML Agent Templates."""
        with self._lock:
            if self._persistence is None:
                self._persistence = create_persistence(self.settings.database_url)
            if self._services is None:
                self._services = ServiceHub()
            if self._kb is None:
                self._kb = KnowledgeBaseManager(settings=self.settings)
                if self.settings.preload_sample_docs:
                    sample_dir = self.settings.workspace_dir / "sample_docs"
                    self._kb.preload_directory(sample_dir)

            if self._factory is None:
                llm_factory = LLMFactory(
                    self.settings,
                    override_resolver=self._model_getter,
                )
                prompt_registry = PromptRegistry(self.settings.prompts_dir)
                tool_registry = build_default_tool_registry(self._services, self._kb)
                deps = AgentDependencies(
                    llm_factory=llm_factory,
                    tool_registry=tool_registry,
                    prompt_registry=prompt_registry,
                    services=self._services,
                    knowledge_base=self._kb,
                    checkpointer=self._persistence.checkpointer,
                    store=self._persistence.store,
                    workspace_root=self.settings.workspace_dir,
                )
                self._factory = AgentFactory(deps=deps)
                self._agents = self._factory.load_directory(self.settings.configs_dir)

    def close(self) -> None:
        """Đóng kết nối cơ sở dữ liệu an toàn khi tắt máy chủ."""
        with self._lock:
            if self._persistence is not None:
                self._persistence.close()

    @property
    def persistence_backend(self) -> str:
        """Tên hệ quản trị lưu trữ trạng thái hội thoại hiện tại (mặc định là `postgres`)."""
        if self._persistence is None:
            self.startup()
        assert self._persistence is not None
        return self._persistence.backend_name

    @property
    def knowledge_base(self) -> KnowledgeBaseManager:
        """Truy cập kho tri thức Vector RAG."""
        if self._kb is None:
            self.startup()
        assert self._kb is not None
        return self._kb

    @property
    def factory(self) -> AgentFactory:
        """Truy cập `AgentFactory` trung tâm."""
        if self._factory is None:
            self.startup()
        assert self._factory is not None
        return self._factory

    @property
    def agents(self) -> dict[str, BaseAgent]:
        """Từ điển các Agent đã khởi tạo từ thư mục `configs/` và đăng ký qua API."""
        if not self._agents:
            self.startup()
        return self._agents

    def register_agent(self, config: AgentConfig | dict[str, Any]) -> BaseAgent:
        """Khởi tạo, kiểm tra biên dịch và đăng ký nóng một Agent mới từ YAML/dict (Demo 6)."""
        self.startup()
        with self._lock:
            assert self._factory is not None
            agent = self._factory.build_agent(config)
            # Biên dịch thử ngay để phát hiện sớm lỗi tool, quyền hoặc prompt trước khi đăng ký
            agent.build(attach_checkpointer=False)
            self._agents[agent.config.name] = agent
            # Đặt lại Supervisor để lượt gọi tiếp theo nhận luôn Agent mới
            self._supervisor = None
            return agent

    def get_supervisor_graph(self) -> CompiledStateGraph[Any, Any, Any, Any]:
        """Lấy hoặc biên dịch đồ thị Supervisor định tuyến giữa toàn bộ các Agent."""
        if self._supervisor is None:
            self.startup()
            with self._lock:
                if self._supervisor is None:
                    assert self._factory is not None
                    assert self._persistence is not None
                    router_model = self._factory.deps.llm_factory.for_profile("fast")
                    router_prompt = self._factory.deps.prompt_registry.resolve(
                        "prompts/router_supervisor.txt"
                    )
                    self._supervisor = build_supervisor_router_graph(
                        agents=self._agents,
                        router_model=router_model,
                        router_prompt=router_prompt,
                        checkpointer=self._persistence.checkpointer,
                        protected_identifiers=tuple(
                            self._factory.deps.tool_registry.list_tool_names()
                        ),
                    )
        return self._supervisor
