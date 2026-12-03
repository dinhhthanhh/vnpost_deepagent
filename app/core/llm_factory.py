"""Khởi tạo mô hình ngôn ngữ (LLM) tập trung qua `init_chat_model` của LangChain 1.5."""

from collections.abc import Callable
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from app.core.agent_config import ModelConfig, ModelProfile
from app.core.config import Settings, get_settings
from app.core.exceptions import ConfigurationError


class LLMFactory:
    """Tạo đối tượng Chat Model cho từng Agent theo cấu hình, tách biệt khỏi nhà cung cấp cụ thể."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        override_resolver: Callable[[ModelProfile], BaseChatModel] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._override_resolver = override_resolver

    def create(self, model_cfg: ModelConfig | None = None) -> BaseChatModel:
        """Tạo Chat Model tương ứng với cấu hình của Agent (hỗ trợ ghi đè khi chạy kiểm thử)."""
        cfg = model_cfg or ModelConfig()
        if self._override_resolver is not None:
            return self._override_resolver(cfg.profile)

        provider = (cfg.provider or self._settings.llm_provider or "openai").strip().lower()
        raw_name = (cfg.name or "").strip()
        # Nếu YAML để trống hoặc ghi "your-model"/"default", tự động lấy tên model mặc định trong .env
        model_name = (
            self._settings.llm_model
            if not raw_name or raw_name in {"your-model", "default"}
            else raw_name
        )

        # Hồ sơ "reasoning" cần thời gian chờ lâu hơn và mức suy luận sâu hơn so với "fast"
        is_fast = cfg.profile == "fast"
        kwargs: dict[str, Any] = {
            "model_provider": provider,
            "temperature": cfg.temperature,
            "timeout": self._settings.llm_timeout if is_fast else max(self._settings.llm_timeout, 90.0),
            "max_retries": self._settings.llm_max_retries,
        }
        if provider == "openai":
            kwargs["base_url"] = cfg.base_url or self._settings.llm_base_url
            kwargs["api_key"] = self._settings.llm_api_key.get_secret_value()
            kwargs["reasoning_effort"] = (
                self._settings.llm_reasoning_effort
                if is_fast
                else self._settings.llm_deep_reasoning_effort
            )

        try:
            return init_chat_model(model_name, **kwargs)
        except Exception as exc:
            raise ConfigurationError(
                f"Không thể khởi tạo mô hình '{model_name}' (provider='{provider}'): {exc}"
            ) from exc

    def for_profile(self, profile: ModelProfile = "fast") -> BaseChatModel:
        """Lấy nhanh mô hình theo hồ sơ trả lời nhanh (`fast`) hoặc suy luận sâu (`reasoning`)."""
        return self.create(ModelConfig(profile=profile))
