"""Quản lý tập trung cấu hình hệ thống (LLM, BGE-M3 Embedding, Qwen3-Reranker, Qwen3-ASR, DB)."""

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
    embedding_provider: Literal["vnpost_bge_m3", "openai", "local_hash"] = "vnpost_bge_m3"
    embedding_base_url: str = "https://ai.vnpost.vn/vllm-bge-m3/v1"
    embedding_api_key: SecretStr = Field(default=SecretStr("no-key"))
    embedding_model: str = ""
    embedding_timeout: float = Field(default=15.0, ge=1.0, le=120.0)
    embedding_fallback_local: bool = True

    # 3. Reranker API (vLLM Qwen3-Reranker-8B: https://ai.vnpost.vn/vllm-qwen3-reranker-8b/rerank)
    reranker_enabled: bool = True
    reranker_url: str = "https://ai.vnpost.vn/vllm-qwen3-reranker-8b/rerank"
    reranker_api_key: SecretStr = Field(default=SecretStr("no-key"))
    reranker_model: str = ""
    reranker_timeout: float = Field(default=15.0, ge=1.0, le=120.0)

    # 4. External Tool Timeouts & Paths
    weather_api_timeout: float = Field(default=10.0, ge=1.0, le=60.0)
    workspace_dir: Path = Field(default=PROJECT_ROOT / "workspace")
    configs_dir: Path = Field(default=PROJECT_ROOT / "configs")
    prompts_dir: Path = Field(default=PROJECT_ROOT / "app" / "prompts")
    preload_sample_docs: bool = True

    # 5. Default Principal & Multi-Tenant Context
    default_user_id: str = Field(default="vnpost_operator_01", min_length=1)
    default_tenant_id: str = Field(default="vnpost_hn", min_length=1)
    default_role: Literal["customer", "operator", "manager"] = "operator"

    # 6. Persistence & LangSmith Observability
    database_url: str | None = Field(
        default=None,
        description="Chuỗi kết nối PostgreSQL cho Checkpointer, Store và dữ liệu nghiệp vụ.",
    )
    langchain_tracing_v2: bool = False
    langchain_project: str = "reusable-ai-agent-framework"

    # 7. FastAPI Server
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Trả về đối tượng cấu hình duy nhất được lưu đệm trong suốt vòng đời tiến trình."""
    return Settings()
