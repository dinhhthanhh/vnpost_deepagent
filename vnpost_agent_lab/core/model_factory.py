"""Khởi tạo ChatModel dùng chung qua `init_chat_model`."""

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from vnpost_agent_lab.config.settings import Settings, get_settings


def get_chat_model(settings: Settings | None = None) -> BaseChatModel:
    """Khởi tạo model kết nối tới dịch vụ vLLM nội bộ của VNPost."""
    cfg = settings or get_settings()
    return init_chat_model(
        cfg.llm_model,
        model_provider="openai",
        base_url=cfg.llm_base_url,
        api_key="no-key",
        temperature=0,
        timeout=cfg.llm_timeout,
        max_retries=cfg.llm_max_retries,
        reasoning_effort=cfg.llm_reasoning_effort,
    )
