"""Dịch vụ tính toán số học an toàn qua cây cú pháp AST (không dùng eval) và quy đổi tiền tệ."""

import ast
import operator
from collections.abc import Callable
from typing import Any

from app.core.exceptions import CalculatorServiceError

BINARY_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

VND_REFERENCE_RATES: dict[str, float] = {
    "VND": 1.0,
    "USD": 25_400.0,
    "EUR": 27_500.0,
    "JPY": 168.0,
    "SGD": 18_900.0,
    "GBP": 32_100.0,
    "KRW": 18.5,
    "THB": 740.0,
}


def _eval_ast_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY_OPS:
        return UNARY_OPS[type(node.op)](_eval_ast_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in BINARY_OPS:
        left = _eval_ast_node(node.left)
        right = _eval_ast_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise CalculatorServiceError("Số mũ vượt quá giới hạn an toàn cho phép.")
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise CalculatorServiceError("Không thể chia cho 0.")
        return BINARY_OPS[type(node.op)](left, right)
    raise CalculatorServiceError("Biểu thức chứa phép toán hoặc lời gọi hàm không được phép.")


class CalculatorService:
    """Bộ tính toán số học chính xác tuyệt đối và quy đổi tiền tệ theo tỷ giá tham chiếu."""

    def evaluate(self, expression: str) -> dict[str, Any]:
        """Tính giá trị biểu thức số học bằng AST an toàn, tuyệt đối không dùng `eval()`."""
        normalized = (
            expression.strip()
            .replace("×", "*")
            .replace("÷", "/")
            .replace("^", "**")
            .replace("_", "")
        )
        if not normalized:
            raise CalculatorServiceError("Biểu thức tính toán không được để trống.")
        try:
            tree = ast.parse(normalized, mode="eval")
            value = _eval_ast_node(tree)
        except SyntaxError as exc:
            raise CalculatorServiceError(f"Cú pháp biểu thức không hợp lệ: '{expression}'.") from exc

        rounded = int(value) if value.is_integer() else round(value, 6)
        return {
            "expression": expression.strip(),
            "normalized": normalized,
            "result": rounded,
            "formatted": f"{rounded:,}",
        }

    def convert_currency(
        self,
        amount: float,
        from_currency: str,
        to_currency: str,
    ) -> dict[str, Any]:
        """Quy đổi số tiền giữa các loại tiền tệ phổ biến qua VND trung gian."""
        src = from_currency.strip().upper()
        dst = to_currency.strip().upper()
        if src not in VND_REFERENCE_RATES:
            supported = ", ".join(sorted(VND_REFERENCE_RATES))
            raise CalculatorServiceError(f"Chưa hỗ trợ mã tiền tệ '{src}' (hỗ trợ: {supported}).")
        if dst not in VND_REFERENCE_RATES:
            supported = ", ".join(sorted(VND_REFERENCE_RATES))
            raise CalculatorServiceError(f"Chưa hỗ trợ mã tiền tệ '{dst}' (hỗ trợ: {supported}).")

        rate = VND_REFERENCE_RATES[src] / VND_REFERENCE_RATES[dst]
        converted = round(amount * rate, 2 if dst != "VND" else 0)
        if dst == "VND":
            converted = int(converted)
        return {
            "amount": amount,
            "from_currency": src,
            "to_currency": dst,
            "exchange_rate": round(rate, 6),
            "converted_amount": converted,
            "formatted": f"{converted:,} {dst}",
            "rate_note": "Tỷ giá tham chiếu nội bộ phục vụ ước tính.",
        }
