"""Dịch vụ tính toán số học an toàn qua cây cú pháp AST (tuyệt đối không dùng eval)."""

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


def _eval_ast_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body)
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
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
    """Bộ tính toán số học chính xác tuyệt đối bằng phân tích AST."""

    def evaluate(self, expression: str) -> dict[str, Any]:
        """Tính giá trị biểu thức số học bằng AST an toàn, không dùng `eval()`."""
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
