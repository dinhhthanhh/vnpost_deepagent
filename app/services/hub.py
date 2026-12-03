"""ServiceHub tập trung các dịch vụ dùng chung cho lớp công cụ (Calculator và Research Search)."""

import json
from typing import Any

from app.services.calculator_service import CalculatorService
from app.services.search_service import ResearchSearchService


class ServiceHub:
    """Hợp nhất Calculator (AST) và Research Search (OpenAlex API)."""

    def __init__(self) -> None:
        self.calculator = CalculatorService()
        self.search = ResearchSearchService()


def format_tool_json(payload: Any) -> str:
    """Chuyển kết quả dịch vụ sang chuỗi JSON UTF-8 dễ đọc cho công cụ LangChain."""
    return json.dumps(payload, ensure_ascii=False, indent=2)
