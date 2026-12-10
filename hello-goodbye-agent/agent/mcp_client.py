"""MCP client (STDIO, SSE, Streamable HTTP) và bộ nạp cấu hình chuẩn `.mcp.json`."""

import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from otel_helpers import add_request_baggage

from .tool import Tool

_DEFAULT_SSE_TIMEOUT = 5.0
_DEFAULT_HTTP_TIMEOUT = 30.0
_DEFAULT_SSE_READ_TIMEOUT = 300.0
_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")
_HTTP_TRANSPORT_ALIASES = frozenset({"http", "streamable-http", "streamable_http"})
_SUPPORTED_TRANSPORTS = ("stdio", "http", "streamable-http", "sse")


class MCPConnectionError(Exception):
    """Ngoại lệ phát sinh khi kết nối hoặc khởi tạo phiên với MCP server thất bại."""


@dataclass(frozen=True)
class MCPServerSpec:
    """Thông số đã kiểm tra và nội suy biến môi trường của một MCP server."""

    name: str
    transport: str
    command: str | None = None
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    timeout: float | None = None
    sse_read_timeout: float = _DEFAULT_SSE_READ_TIMEOUT
    disabled: bool = False


def _expand_env_vars(raw_text: str, server_name: str) -> str:
    """Thay thế placeholder `${VAR}` và `${VAR:-default}` bằng biến môi trường hiện hành."""

    def _replace(match: re.Match[str]) -> str:
        variable_name, default_value = match.group(1), match.group(2)
        env_value = os.environ.get(variable_name)
        if env_value:
            return env_value
        if default_value is not None:
            return default_value
        if env_value == "":
            return ""
        raise ValueError(
            f"MCP server '{server_name}': biến môi trường '{variable_name}' chưa được khai báo."
        )

    return _ENV_VAR_PATTERN.sub(_replace, raw_text)


def _parse_string_map(raw_map: Any, field_name: str, server_name: str) -> dict[str, str]:
    """Kiểm tra trường object dạng `dict[str, str]` và nội suy biến môi trường từng giá trị."""
    if raw_map is None:
        return {}
    if not isinstance(raw_map, Mapping):
        raise ValueError(f"MCP server '{server_name}': trường '{field_name}' phải là JSON object.")
    parsed: dict[str, str] = {}
    for key, value in raw_map.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError(
                f"MCP server '{server_name}': mọi cặp key/value trong '{field_name}' phải là chuỗi."
            )
        parsed[key] = _expand_env_vars(value, server_name)
    return parsed


def _parse_positive_seconds(
    raw_value: Any,
    field_name: str,
    server_name: str,
    default: float | None = None,
) -> float | None:
    """Kiểm tra giá trị timeout dương (đơn vị giây), từ chối kiểu `bool`."""
    if raw_value is None:
        return default
    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)) or raw_value <= 0:
        raise ValueError(
            f"MCP server '{server_name}': trường '{field_name}' phải là số dương (giây)."
        )
    return float(raw_value)


def parse_mcp_servers_config(config_data: Mapping[str, Any]) -> list[MCPServerSpec]:
    """Phân tích dictionary cấu hình chuẩn Claude (`{"mcpServers": {...}}`) thành `MCPServerSpec`.

    Hỗ trợ quy ước chung của Claude Desktop và Claude Code:
    - `stdio` (hoặc bỏ trống `type` khi khai báo `command`): `command`, tùy chọn `args`, `env`, `cwd`.
    - `http` (alias `streamable-http`, `streamable_http`): `url`, tùy chọn `headers`.
    - `sse`: `url`, tùy chọn `headers`.
    - Trường dùng chung tùy chọn: `timeout` (giây), `sse_read_timeout` (giây), `disabled` (bool).
    - Hỗ trợ nội suy `${VAR}` và `${VAR:-default}` trong `command`, `args`, `env`, `cwd`, `url`, `headers`.
    """
    if not isinstance(config_data, Mapping) or "mcpServers" not in config_data:
        raise ValueError("Cấu hình MCP phải là JSON object chứa khóa gốc 'mcpServers'.")

    raw_servers = config_data["mcpServers"]
    if not isinstance(raw_servers, Mapping):
        raise ValueError("Khóa 'mcpServers' phải là JSON object ánh xạ tên server sang cấu hình.")

    specs: list[MCPServerSpec] = []
    for server_name, raw_entry in raw_servers.items():
        if not isinstance(server_name, str) or not server_name.strip():
            raise ValueError("Tên MCP server trong 'mcpServers' phải là chuỗi không rỗng.")
        if not isinstance(raw_entry, Mapping):
            raise ValueError(f"MCP server '{server_name}': cấu hình server phải là JSON object.")

        disabled = raw_entry.get("disabled", False)
        if not isinstance(disabled, bool):
            raise ValueError(f"MCP server '{server_name}': trường 'disabled' phải là boolean.")

        raw_type = raw_entry.get("type")
        if raw_type is None:
            if "command" in raw_entry and "url" not in raw_entry:
                transport = "stdio"
            else:
                raise ValueError(
                    f"MCP server '{server_name}': bắt buộc khai báo 'type' "
                    f"({', '.join(_SUPPORTED_TRANSPORTS)})."
                )
        elif isinstance(raw_type, str):
            normalized_type = raw_type.strip().lower()
            if normalized_type == "stdio":
                transport = "stdio"
            elif normalized_type == "sse":
                transport = "sse"
            elif normalized_type in _HTTP_TRANSPORT_ALIASES:
                transport = "http"
            else:
                raise ValueError(
                    f"MCP server '{server_name}': không hỗ trợ transport '{raw_type}'. "
                    f"Các giá trị hợp lệ: {', '.join(_SUPPORTED_TRANSPORTS)}."
                )
        else:
            raise ValueError(f"MCP server '{server_name}': trường 'type' phải là chuỗi.")

        timeout = _parse_positive_seconds(raw_entry.get("timeout"), "timeout", server_name)
        sse_read_timeout = _parse_positive_seconds(
            raw_entry.get("sse_read_timeout"),
            "sse_read_timeout",
            server_name,
            default=_DEFAULT_SSE_READ_TIMEOUT,
        )

        if transport == "stdio":
            raw_command = raw_entry.get("command")
            if not isinstance(raw_command, str) or not raw_command.strip():
                raise ValueError(
                    f"MCP server '{server_name}': transport 'stdio' yêu cầu 'command' là chuỗi không rỗng."
                )
            raw_args = raw_entry.get("args", [])
            if not isinstance(raw_args, list) or not all(isinstance(arg, str) for arg in raw_args):
                raise ValueError(
                    f"MCP server '{server_name}': trường 'args' phải là danh sách chuỗi."
                )
            raw_cwd = raw_entry.get("cwd")
            if raw_cwd is not None and not isinstance(raw_cwd, str):
                raise ValueError(f"MCP server '{server_name}': trường 'cwd' phải là chuỗi.")

            specs.append(
                MCPServerSpec(
                    name=server_name,
                    transport="stdio",
                    command=_expand_env_vars(raw_command, server_name),
                    args=tuple(_expand_env_vars(arg, server_name) for arg in raw_args),
                    env=_parse_string_map(raw_entry.get("env"), "env", server_name),
                    cwd=_expand_env_vars(raw_cwd, server_name) if raw_cwd is not None else None,
                    timeout=timeout,
                    disabled=disabled,
                )
            )
            continue

        raw_url = raw_entry.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise ValueError(
                f"MCP server '{server_name}': transport '{transport}' yêu cầu 'url' là chuỗi không rỗng."
            )
        specs.append(
            MCPServerSpec(
                name=server_name,
                transport=transport,
                url=_expand_env_vars(raw_url, server_name),
                headers=_parse_string_map(raw_entry.get("headers"), "headers", server_name),
                timeout=timeout,
                sse_read_timeout=sse_read_timeout or _DEFAULT_SSE_READ_TIMEOUT,
                disabled=disabled,
            )
        )

    return specs


def load_mcp_servers_config(config_path: str) -> list[MCPServerSpec]:
    """Đọc và phân tích file cấu hình `.mcp.json` từ đường dẫn `config_path`."""
    with open(config_path, "r", encoding="utf-8") as file:
        config_data = json.load(file)
    return parse_mcp_servers_config(config_data)


async def create_mcp_client(spec: MCPServerSpec) -> "MCPClient":
    """Khởi tạo và kết nối đúng lớp `MCPClient` tương ứng với `spec.transport`."""
    if spec.transport == "stdio":
        return await STDIOMCPClient.create(
            command=spec.command,
            args=list(spec.args),
            timeout=spec.timeout,
            env=spec.env or None,
            cwd=spec.cwd,
        )
    if spec.transport == "sse":
        return await SSEMCPClient.create(
            mcp_server_url=spec.url,
            timeout=spec.timeout,
            headers=spec.headers or None,
            sse_read_timeout=spec.sse_read_timeout,
        )
    if spec.transport == "http":
        return await StreamableHTTPMCPClient.create(
            mcp_server_url=spec.url,
            timeout=spec.timeout,
            headers=spec.headers or None,
            sse_read_timeout=spec.sse_read_timeout,
        )
    raise ValueError(f"MCP server '{spec.name}': không hỗ trợ transport '{spec.transport}'.")


class MCPClient:
    """Lớp cơ sở quản lý phiên kết nối, lấy schema tool và gọi tool trên MCP server."""

    timeout: timedelta | None
    _session: ClientSession | None
    _client_context: Any
    _session_context: Any

    @classmethod
    async def create(cls, *args: Any, **kwargs: Any) -> "MCPClient":
        """Factory async tạo instance, mở kết nối tới MCP server và đăng ký `self.tools`."""
        instance = cls(*args, **kwargs)
        instance.closed = False
        await instance.connect()

        instance.tools = {
            mcp_tool.name: Tool(
                tool_name=mcp_tool.name,
                tool_define={
                    "type": "function",
                    "name": mcp_tool.name,
                    "description": mcp_tool.description,
                    "parameters": mcp_tool.inputSchema,
                    "strict": True,
                },
                call_tool_function=lambda arguments, name=mcp_tool.name, meta=None: instance.call_tool(
                    name=name,
                    arguments=arguments,
                    meta=meta,
                ),
            )
            for mcp_tool in (await instance.list_tools()).tools
        }
        return instance

    async def _open_session(self, read_stream: Any, write_stream: Any, error_prefix: str) -> None:
        """Tạo `ClientSession` từ cặp stream transport và thực hiện handshake `initialize`."""
        self._session_context = ClientSession(
            read_stream,
            write_stream,
            read_timeout_seconds=self.timeout,
        )
        self._session = await self._session_context.__aenter__()
        try:
            await self._session.initialize()
        except Exception as error:
            await self.close()
            raise MCPConnectionError(f"{error_prefix}: {error}") from error

    async def list_tools(self) -> Any:
        """Lấy danh sách tool được khai báo bởi MCP server."""
        return await self._session.list_tools()

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        meta: dict[str, Any] | None,
    ) -> str:
        """Thực thi một tool trên MCP server, đính kèm metadata và ngữ cảnh trace OpenTelemetry."""
        forwarded_meta = {key: value for key, value in (meta or {}).items() if not key.startswith("_")}
        carrier: dict[str, str] = {}
        extracted_context = propagate.extract(forwarded_meta.get("otel_context") or {})
        base_context = (
            extracted_context
            if trace.get_current_span(extracted_context).get_span_context().is_valid
            else otel_context.get_current()
        )
        propagate.inject(carrier, context=add_request_baggage(base_context, forwarded_meta))
        mcp_meta = {**forwarded_meta, "otel_context": carrier}

        result = await self._session.call_tool(name, arguments, meta=mcp_meta)
        return result.content[0].text

    async def close(self) -> None:
        """Đóng session và giải phóng tài nguyên transport (an toàn khi gọi lặp lại)."""
        if not self.closed:
            self.closed = True
            if self._session_context is not None:
                await self._session_context.__aexit__(None, None, None)
            if self._client_context is not None:
                await self._client_context.__aexit__(None, None, None)


class STDIOMCPClient(MCPClient):
    """MCP client kết nối tới tiến trình cục bộ qua STDIO."""

    def __init__(
        self,
        command: str,
        args: Sequence[str],
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
    ) -> None:
        self.command = command
        self.args = list(args)
        merged_env = {**os.environ, **env} if env else os.environ.copy()
        self.server_params = StdioServerParameters(
            command=command,
            args=self.args,
            env=merged_env,
            cwd=cwd,
        )
        self.timeout = timedelta(seconds=timeout) if timeout is not None else None
        self._session = None
        self._client_context = None
        self._session_context = None

    async def connect(self) -> None:
        """Khởi chạy tiến trình MCP server qua STDIO và hoàn tất bước `initialize`."""
        self._client_context = stdio_client(self.server_params)
        read_stream, write_stream = await self._client_context.__aenter__()
        await self._open_session(
            read_stream,
            write_stream,
            f"Kết nối tới MCP server thất bại: {self.command}, {self.args}",
        )


class SSEMCPClient(MCPClient):
    """MCP client kết nối tới MCP server từ xa qua SSE (Server-Sent Events)."""

    def __init__(
        self,
        mcp_server_url: str,
        timeout: float | None = None,
        headers: Mapping[str, str] | None = None,
        sse_read_timeout: float = _DEFAULT_SSE_READ_TIMEOUT,
    ) -> None:
        self.mcp_server_url = mcp_server_url
        self.http_timeout = timeout if timeout is not None else _DEFAULT_SSE_TIMEOUT
        self.sse_read_timeout = sse_read_timeout
        self.headers = dict(headers) if headers else None
        self.timeout = timedelta(seconds=timeout) if timeout is not None else None
        self._session = None
        self._client_context = None
        self._session_context = None

    async def connect(self) -> None:
        """Mở luồng SSE tới MCP server và hoàn tất bước `initialize`."""
        self._client_context = sse_client(
            url=self.mcp_server_url,
            headers=self.headers,
            timeout=self.http_timeout,
            sse_read_timeout=self.sse_read_timeout,
        )
        read_stream, write_stream = await self._client_context.__aenter__()
        await self._open_session(
            read_stream,
            write_stream,
            f"Lỗi giao thức MCP với {self.mcp_server_url}",
        )


class StreamableHTTPMCPClient(MCPClient):
    """MCP client kết nối tới MCP server từ xa qua Streamable HTTP."""

    def __init__(
        self,
        mcp_server_url: str,
        timeout: float | None = None,
        headers: Mapping[str, str] | None = None,
        sse_read_timeout: float = _DEFAULT_SSE_READ_TIMEOUT,
    ) -> None:
        self.mcp_server_url = mcp_server_url
        self.http_timeout = timeout if timeout is not None else _DEFAULT_HTTP_TIMEOUT
        self.sse_read_timeout = sse_read_timeout
        self.headers = dict(headers) if headers else None
        self.timeout = timedelta(seconds=timeout) if timeout is not None else None
        self._session = None
        self._client_context = None
        self._session_context = None

    async def connect(self) -> None:
        """Mở kết nối Streamable HTTP tới MCP server và hoàn tất bước `initialize`."""
        self._client_context = streamablehttp_client(
            url=self.mcp_server_url,
            headers=self.headers,
            timeout=self.http_timeout,
            sse_read_timeout=self.sse_read_timeout,
        )
        read_stream, write_stream, _ = await self._client_context.__aenter__()
        await self._open_session(
            read_stream,
            write_stream,
            f"Kết nối tới MCP server thất bại: {self.mcp_server_url}",
        )


def log_disabled_mcp_server(server_name: str) -> None:
    """Ghi log thông báo bỏ qua MCP server đang đặt cờ `disabled: true`."""
    logging.info("⏭️ Bỏ qua MCP server đang tắt: %s", server_name)
