"""Khởi tạo bộ mô hình ngôn ngữ lớn dùng chung cho toàn ứng dụng."""

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from vnpost_agent_lab.config.settings import Settings, get_settings


def get_chat_model(settings: Settings | None = None) -> BaseChatModel:
    """Tạo kết nối tới dịch vụ mô hình ngôn ngữ nội bộ của VNPost theo cấu hình hiện hành."""
    cfg = settings or get_settings()
    return init_chat_model(
        cfg.llm_model,
        model_provider="openai",
        base_url=cfg.llm_base_url,
        api_key=cfg.llm_api_key.get_secret_value(),
        temperature=0,
        timeout=cfg.llm_timeout,
        max_retries=cfg.llm_max_retries,
        reasoning_effort=cfg.llm_reasoning_effort,
    )
