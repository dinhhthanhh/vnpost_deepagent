"""Cấu hình tập trung từ biến môi trường cho kết nối LLM nội bộ VNPost và Weather API."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Tham số cấu hình ứng dụng đọc từ file `.env`."""

    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    llm_base_url: str = "https://ai.vnpost.vn/vllm-qwen38-27b/v1"
    llm_model: str = "Qwen/Qwen3.8-27B-FP8"
    llm_reasoning_effort: Literal["low", "medium", "xhigh"] = "low"
    llm_timeout: float = Field(default=30.0, ge=1.0, le=300.0)
    llm_max_retries: int = Field(default=2, ge=0, le=10)
    weather_api_timeout: float = Field(default=10.0, ge=1.0, le=60.0)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Trả về đối tượng cấu hình dùng chung trong tiến trình."""
    return Settings()
