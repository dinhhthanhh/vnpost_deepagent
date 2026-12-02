"""FrameworkRuntime quản lý vòng đời toàn bộ hạ tầng: Persistence, RAG, AgentFactory & Supervisor."""

import threading
from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph

from app.agents.agent_factory import AgentFactory
from app.agents.base_agent import AgentDependencies, BaseAgent
from app.core.agent_config import ModelProfile
from app.core.config import Settings
from app.core.llm_factory import LLMFactory
from app.core.logger import configure_langsmith_env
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
        """Khởi tạo kết nối DB, kho tri thức BGE-M3, nạp tài liệu mẫu và các YAML Agent Templates."""
        configure_langsmith_env(
            enabled=self.settings.langchain_tracing_v2,
            project=self.settings.langchain_project,
        )
        with self._lock:
            if self._persistence is None:
                self._persistence = create_persistence(self.settings.database_url)
            if self._services is None:
                self._services = ServiceHub(
                    pool=self._persistence.pool,
                    settings=self.settings,
                )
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
        """Loại kho lưu trữ trạng thái hiện tại (`postgres` hoặc `memory`)."""
        return self._persistence.backend_name if self._persistence is not None else "memory"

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
        """Từ điển các Agent đã khởi tạo từ thư mục `configs/`."""
        if not self._agents:
            self.startup()
        return self._agents

    def register_agent(self, agent: BaseAgent) -> None:
        """Đăng ký nóng một Agent mới vào hệ thống và làm mới đồ thị Supervisor."""
        with self._lock:
            self._agents[agent.config.name] = agent
            self._supervisor = None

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
                    )
        return self._supervisor
