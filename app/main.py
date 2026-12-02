"""Điểm khởi chạy chính của máy chủ FastAPI — Reusable AI Agent Framework & Research Assistant."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from langchain_core.language_models import BaseChatModel

from app.api import FrameworkRuntime, api_router
from app.core.agent_config import ModelProfile
from app.core.config import Settings, get_settings
from app.memory.checkpointer import PersistenceManager
from app.retrieval.vector_store import KnowledgeBaseManager
from app.services.hub import ServiceHub


def create_app(
    settings: Settings | None = None,
    *,
    model_getter: Callable[[ModelProfile], BaseChatModel] | None = None,
    services: ServiceHub | None = None,
    knowledge_base: KnowledgeBaseManager | None = None,
    persistence: PersistenceManager | None = None,
) -> FastAPI:
    """Khởi tạo ứng dụng FastAPI kèm vòng đời quản lý kết nối DB, kho Vector và AgentFactory."""
    cfg = settings or get_settings()
    runtime = FrameworkRuntime(
        cfg,
        model_getter=model_getter,
        services=services,
        knowledge_base=knowledge_base,
        persistence=persistence,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        runtime.startup()
        try:
            yield
        finally:
            runtime.close()

    application = FastAPI(
        title="Reusable AI Agent Framework — AI Research Assistant",
        description=(
            "Nền tảng AI Agent module hóa xây dựng trên LangChain 1.5, LangGraph 1.2 và Deep Agents 0.7 "
            "(tích hợp vLLM Qwen3.8-27B, BGE-M3 Embeddings, Qwen3-Reranker-8B, PostgreSQL Checkpointer/Store "
            "và bộ YAML Agent Templates tái sử dụng)."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )
    application.state.settings = cfg
    application.state.runtime = runtime
    application.include_router(api_router)
    return application


app = create_app()


def main() -> None:
    """Chạy máy chủ HTTP phục vụ phát triển cục bộ hoặc đóng gói trong container."""
    cfg = get_settings()
    uvicorn.run(
        "app.main:app",
        host=cfg.app_host,
        port=cfg.app_port,
        reload=False,
    )


if __name__ == "__main__":
    main()
