"""Quản lý tập trung cấu hình hệ thống (LLM, BGE-M3 Embedding, Qwen3-Reranker, Qdrant, PostgreSQL)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Thông số kết nối hạ tầng AI nội bộ VNPost, cơ sở dữ liệu, không gian làm việc và API."""

    model_config = SettingsConfigDict(
        env_file=(".env", str(PROJECT_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 1. Chat LLM (vLLM OpenAI-compatible: Qwen3.8-27B-FP8 hoặc provider tương thích)
    llm_provider: str = "openai"
    llm_base_url: str = "https://ai.vnpost.vn/vllm-qwen38-27b/v1"
    llm_api_key: SecretStr = Field(default=SecretStr("no-key"))
    llm_model: str = "Qwen/Qwen3.8-27B-FP8"
    llm_reasoning_effort: Literal["low", "medium", "xhigh"] = "low"
    llm_deep_reasoning_effort: Literal["low", "medium", "xhigh"] = "medium"
    llm_timeout: float = Field(default=45.0, ge=1.0, le=300.0)
    llm_max_retries: int = Field(default=2, ge=0, le=10)

    # 2. Embedding API (vLLM BGE-M3: https://ai.vnpost.vn/vllm-bge-m3/v1/embeddings)
    embedding_base_url: str = "https://ai.vnpost.vn/vllm-bge-m3/v1"
    embedding_api_key: SecretStr = Field(default=SecretStr("no-key"))
    embedding_model: str = ""
    embedding_timeout: float = Field(default=15.0, ge=1.0, le=120.0)

    # 3. Reranker API (vLLM Qwen3-Reranker-8B: https://ai.vnpost.vn/vllm-qwen3-reranker-8b/rerank)
    reranker_enabled: bool = True
    reranker_url: str = "https://ai.vnpost.vn/vllm-qwen3-reranker-8b/rerank"
    reranker_api_key: SecretStr = Field(default=SecretStr("no-key"))
    reranker_model: str = ""
    reranker_timeout: float = Field(default=15.0, ge=1.0, le=120.0)

    # 4. Qdrant Vector Database
    qdrant_url: str = Field(
        default="http://localhost:6333",
        min_length=1,
        description="URL máy chủ Qdrant (vd: http://qdrant:6333 hoặc http://localhost:6333).",
    )
    qdrant_api_key: SecretStr = Field(default=SecretStr(""))
    qdrant_collection_name: str = "research_documents"

    # 5. Workspace & Paths
    workspace_dir: Path = Field(default=PROJECT_ROOT / "workspace")
    configs_dir: Path = Field(default=PROJECT_ROOT / "configs")
    prompts_dir: Path = Field(default=PROJECT_ROOT / "app" / "prompts")
    preload_sample_docs: bool = True
    default_user_id: str = Field(default="researcher_01", min_length=1)

    # 6. PostgreSQL Persistence (Checkpointer + BaseStore)
    database_url: str = Field(
        default="postgresql://vnpost:123456@localhost:5432/vnpost_ai",
        min_length=1,
        description="Chuỗi kết nối PostgreSQL cho Checkpointer và bộ nhớ dài hạn.",
    )

    # 7. FastAPI Server
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Trả về đối tượng cấu hình duy nhất được lưu đệm trong suốt vòng đời tiến trình."""
    return Settings()
