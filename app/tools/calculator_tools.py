"""Công cụ tính toán số học an toàn (AST) và quy đổi tiền tệ theo chuẩn `@tool` của LangChain."""

from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field, StringConstraints

from app.core.agent_config import Principal
from app.services.calculator_service import CalculatorService
from app.services.hub import format_tool_json
from app.tools.registry import ToolEntry, require_principal

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def build_calculator_tools(calculator_service: CalculatorService) -> tuple[ToolEntry, ...]:
    """Khởi tạo bộ công cụ tính toán số học và quy đổi ngoại tệ."""

    @tool
    def calculator(
        expression: Annotated[
            NonEmptyStr,
            Field(
                description=(
                    "Biểu thức toán học chuẩn không có dấu phân cách hàng nghìn, "
                    'ví dụ "125 * 48" hoặc "4 * 1850000 * 1.1".'
                )
            ),
        ],
        runtime: ToolRuntime[Principal],
    ) -> str:
        """Tính chính xác biểu thức toán học bằng cây cú pháp AST an toàn (không dùng eval)."""
        require_principal(runtime)
        return format_tool_json(calculator_service.evaluate(expression))

    @tool
    def convert_currency(
        amount: Annotated[float, Field(gt=0, description="Số tiền cần quy đổi (lớn hơn 0).")],
        from_currency: Annotated[
            NonEmptyStr,
            Field(description='Mã tiền tệ nguồn (3 ký tự), ví dụ "USD", "EUR", "VND".'),
        ],
        to_currency: Annotated[
            NonEmptyStr,
            Field(description='Mã tiền tệ đích (3 ký tự), ví dụ "VND", "USD", "JPY".'),
        ],
        runtime: ToolRuntime[Principal],
    ) -> str:
        """Quy đổi số tiền giữa các loại tiền tệ phổ biến theo tỷ giá tham chiếu."""
        require_principal(runtime)
        return format_tool_json(
            calculator_service.convert_currency(amount, from_currency, to_currency)
        )

    return (
        ToolEntry(tool=calculator, required_scope="calculator:read"),
        ToolEntry(tool=convert_currency, required_scope="calculator:read"),
    )
