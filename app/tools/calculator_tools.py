"""Công cụ tính toán số học an toàn bằng cây cú pháp AST."""

from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from app.core.agent_config import Principal
from app.services.calculator_service import CalculatorService
from app.services.hub import format_tool_json
from app.tools.registry import NonEmptyStr, ToolEntry, require_principal


def build_calculator_tools(calculator_service: CalculatorService) -> tuple[ToolEntry, ...]:
    """Khởi tạo công cụ tính toán số học an toàn (`calculator`)."""

    @tool
    def calculator(
        expression: Annotated[
            NonEmptyStr,
            Field(
                description=(
                    "Biểu thức toán học chuẩn không có dấu phân cách hàng nghìn, "
                    'ví dụ "125 * 48" hoặc "(94.2 - 81.4) / 81.4 * 100".'
                )
            ),
        ],
        runtime: ToolRuntime[Principal],
    ) -> str:
        """Tính chính xác biểu thức toán học bằng cây cú pháp AST an toàn (không dùng eval)."""
        require_principal(runtime)
        return format_tool_json(calculator_service.evaluate(expression))

    return (ToolEntry(tool=calculator, required_scope="calculator:read"),)
