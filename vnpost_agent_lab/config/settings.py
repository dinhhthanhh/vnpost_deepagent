"""Quản lý tập trung các tham số cấu hình hệ thống từ biến môi trường."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Tập hợp thông số kết nối dịch vụ mô hình ngôn ngữ, tra cứu thời tiết và máy chủ API."""

    model_config = SettingsConfigDict(
        env_file=(".env", str(Path(__file__).resolve().parents[2] / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    llm_base_url: str = "https://ai.vnpost.vn/vllm-qwen38-27b/v1"
    llm_api_key: SecretStr = Field(default=SecretStr("no-key"))
    llm_model: str = "Qwen/Qwen3.8-27B-FP8"
    llm_reasoning_effort: Literal["low", "medium", "xhigh"] = "low"
    llm_timeout: float = Field(default=30.0, ge=1.0, le=300.0)
    llm_max_retries: int = Field(default=2, ge=0, le=10)

    weather_api_timeout: float = Field(default=10.0, ge=1.0, le=60.0)

    default_user_id: str = Field(default="vnpost_demo_user", min_length=1)
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cung cấp đối tượng cấu hình duy nhất được lưu đệm trong suốt vòng đời tiến trình."""
    return Settings()
