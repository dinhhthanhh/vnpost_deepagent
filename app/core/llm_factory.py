"""LLMFactory & ModelRegistry đa nhà cung cấp — tách biệt khởi tạo mô hình khỏi logic Agent."""

from collections.abc import Callable
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from app.core.agent_config import ModelConfig, ModelProfile
from app.core.config import Settings, get_settings
from app.core.exceptions import ConfigurationError

ModelResolver = Callable[[ModelConfig], BaseChatModel]


class LLMFactory:
    """Nhà máy khởi tạo Chat Model thống nhất qua `init_chat_model` của LangChain 1.5."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        override_resolver: Callable[[ModelProfile], BaseChatModel] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._override_resolver = override_resolver
        self._registered_models: dict[str, BaseChatModel] = {}

    def register_model(self, alias: str, model: BaseChatModel) -> None:
        """Đăng ký sẵn một thể hiện mô hình theo bí danh trong ModelRegistry."""
        self._registered_models[alias] = model

    def create(self, model_cfg: ModelConfig | None = None) -> BaseChatModel:
        """Tạo hoặc lấy Chat Model tương ứng với cấu hình của Agent Template."""
        cfg = model_cfg or ModelConfig()
        if cfg.name and cfg.name in self._registered_models:
            return self._registered_models[cfg.name]

        if self._override_resolver is not None:
            return self._override_resolver(cfg.profile)

        provider = (cfg.provider or self._settings.llm_provider or "openai").strip().lower()
        raw_name = (cfg.name or "").strip()
        # Cho phép file YAML mẫu dùng placeholder "your-model" mà vẫn chạy với model cấu hình trong .env
        model_name = (
            self._settings.llm_model
            if not raw_name or raw_name in {"your-model", "default"}
            else raw_name
        )

        timeout = (
            self._settings.llm_timeout
            if cfg.profile == "fast"
            else max(self._settings.llm_timeout, 90.0)
        )
        effort = (
            self._settings.llm_reasoning_effort
            if cfg.profile == "fast"
            else self._settings.llm_deep_reasoning_effort
        )

        kwargs: dict[str, Any] = {
            "model_provider": provider,
            "temperature": cfg.temperature,
            "timeout": timeout,
            "max_retries": self._settings.llm_max_retries,
        }
        if provider == "openai":
            kwargs["base_url"] = cfg.base_url or self._settings.llm_base_url
            kwargs["api_key"] = self._settings.llm_api_key.get_secret_value()
            kwargs["reasoning_effort"] = effort

        try:
            return init_chat_model(model_name, **kwargs)
        except Exception as exc:
            raise ConfigurationError(
                f"Không thể khởi tạo mô hình '{model_name}' (provider='{provider}'): {exc}"
            ) from exc

    def for_profile(self, profile: ModelProfile = "fast") -> BaseChatModel:
        """Lấy nhanh mô hình theo hồ sơ tốc độ (`fast`) hoặc suy luận sâu (`reasoning`)."""
        return self.create(ModelConfig(profile=profile))
