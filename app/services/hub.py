"""ServiceHub tập trung các dịch vụ nghiệp vụ dùng chung cho Shared Tool Layer."""

import json
from typing import Any

from psycopg_pool import ConnectionPool

from app.core.config import Settings, get_settings
from app.services.calculator_service import CalculatorService
from app.services.notify_service import NotifyService
from app.services.search_service import ResearchSearchService
from app.services.weather_service import OpenMeteoWeatherService


class ServiceHub:
    """Hợp nhất Calculator, Weather, Notify HITL và Research Search."""

    def __init__(
        self,
        pool: ConnectionPool | None = None,
        *,
        settings: Settings | None = None,
        allow_remote_search: bool = True,
    ) -> None:
        cfg = settings or get_settings()
        self.calculator = CalculatorService()
        self.weather = OpenMeteoWeatherService(timeout=cfg.weather_api_timeout)
        self.notify = NotifyService(pool=pool)
        self.search = ResearchSearchService(allow_remote=allow_remote_search)


def format_tool_json(payload: Any) -> str:
    """Định dạng kết quả dịch vụ sang chuỗi JSON UTF-8 phục vụ công cụ."""
    return json.dumps(payload, ensure_ascii=False, indent=2)
