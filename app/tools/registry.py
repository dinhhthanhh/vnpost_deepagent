"""Sổ đăng ký công cụ (`ToolRegistry`) dùng chung và kiểm soát quyền tối thiểu cho mọi Agent."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool
from pydantic import StringConstraints

from app.core.agent_config import Principal
from app.core.exceptions import ConfigurationError, ToolScopeError

# Kiểu chuỗi bắt buộc khác rỗng dùng chung cho tham số của các công cụ LangChain
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def require_principal(runtime: ToolRuntime[Principal]) -> Principal:
    """Bắt buộc định danh xác thực trong ngữ cảnh thực thi công cụ (fail-closed)."""
    if not isinstance(runtime.context, Principal):
        raise ToolScopeError("Thiếu định danh xác thực (Principal) trong ngữ cảnh chạy công cụ.")
    return runtime.context


@dataclass(frozen=True)
class ToolEntry:
    """Một công cụ LangChain gắn kèm phạm vi quyền bắt buộc."""

    tool: BaseTool
    required_scope: str


class ToolRegistry:
    """Sổ đăng ký công cụ trung tâm dùng chung cho mọi Agent Template."""

    def __init__(self, entries: Sequence[ToolEntry] = ()) -> None:
        self._entries: dict[str, ToolEntry] = {}
        for entry in entries:
            self.register(entry)

    def register(self, entry: ToolEntry) -> None:
        """Đăng ký một công cụ kèm phạm vi quyền truy cập."""
        self._entries[entry.tool.name] = entry

    def list_tool_names(self) -> list[str]:
        """Liệt kê tên toàn bộ công cụ đã đăng ký."""
        return sorted(self._entries.keys())

    def resolve(
        self,
        names: Sequence[str],
        *,
        allowed_read_scopes: Sequence[str] = (),
        allowed_write_scopes: Sequence[str] = (),
    ) -> list[BaseTool]:
        """Trích xuất danh sách công cụ sau khi đối chiếu phạm vi quyền được cấp."""
        granted = set(allowed_read_scopes) | set(allowed_write_scopes)
        resolved: list[BaseTool] = []
        for name in names:
            if name not in self._entries:
                raise ConfigurationError(f"Công cụ '{name}' chưa được đăng ký trong ToolRegistry.")
            entry = self._entries[name]
            if entry.required_scope not in granted:
                raise ToolScopeError(
                    f"Không đủ quyền '{entry.required_scope}' để gắn công cụ '{name}'."
                )
            resolved.append(entry.tool)
        return resolved
