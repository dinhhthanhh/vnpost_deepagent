"""MCP client (STDIO, SSE, Streamable HTTP) và bộ nạp cấu hình chuẩn `.mcp.json`."""

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
from typing import Any, Literal

from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from otel_helpers import add_request_baggage
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from .tool import Tool

_DEFAULT_SSE_TIMEOUT = 5.0
_DEFAULT_HTTP_TIMEOUT = 30.0
_DEFAULT_SSE_READ_TIMEOUT = 300.0
_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")
_TRANSPORT_MAP: dict[str, Literal["stdio", "sse", "http"]] = {
    "stdio": "stdio",
    "sse": "sse",
    "http": "http",
    "streamable-http": "http",
    "streamable_http": "http",
}


class MCPConnectionError(Exception):
    """Ngoại lệ phát sinh khi kết nối hoặc khởi tạo phiên với MCP server thất bại."""


@dataclass(frozen=True)
class MCPServerSpec:
    """Thông số đã kiểm tra và nội suy biến môi trường của một MCP server."""

    name: str
    transport: Literal["stdio", "sse", "http"]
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


class _MCPServerEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: StrictStr | None = None
    command: StrictStr | None = None
    args: list[StrictStr] = Field(default_factory=list)
    env: dict[StrictStr, StrictStr] | None = None
    cwd: StrictStr | None = None
    url: StrictStr | None = None
    headers: dict[StrictStr, StrictStr] | None = None
    timeout: StrictInt | StrictFloat | None = Field(default=None, gt=0)
    sse_read_timeout: StrictInt | StrictFloat | None = Field(
        default=_DEFAULT_SSE_READ_TIMEOUT, gt=0
    )
    disabled: StrictBool = False

    @field_validator("sse_read_timeout", mode="before")
    @classmethod
    def _default_sse_read_timeout(cls, value: Any) -> Any:
        return _DEFAULT_SSE_READ_TIMEOUT if value is None else value

    @model_validator(mode="after")
    def _validate_transport_fields(self) -> "_MCPServerEntry":
        if self.type is None:
            if self.command is not None and self.url is None:
                transport: Literal["stdio", "sse", "http"] = "stdio"
            else:
                raise ValueError("bắt buộc khai báo 'type' (stdio, http, streamable-http, sse).")
        else:
            mapped = _TRANSPORT_MAP.get(self.type.strip().lower())
            if mapped is None:
                raise ValueError(f"không hỗ trợ transport '{self.type}'.")
            transport = mapped

        self.type = transport
        if transport == "stdio":
            if not self.command or not self.command.strip():
                raise ValueError("transport 'stdio' yêu cầu 'command' là chuỗi không rỗng.")
        elif not self.url or not self.url.strip():
            raise ValueError(f"transport '{transport}' yêu cầu 'url' là chuỗi không rỗng.")
        return self


class _MCPConfigFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mcpServers: dict[StrictStr, _MCPServerEntry]


def parse_mcp_servers_config(config_data: Mapping[str, Any]) -> list[MCPServerSpec]:
    """Phân tích dictionary cấu hình chuẩn Claude (`{"mcpServers": {...}}`) thành `MCPServerSpec`."""
    if not isinstance(config_data, Mapping):
        raise ValueError("Cấu hình MCP phải là JSON object chứa khóa gốc 'mcpServers'.")
    parsed = _MCPConfigFile.model_validate(config_data)
    specs: list[MCPServerSpec] = []
    for server_name, entry in parsed.mcpServers.items():
        if not server_name.strip():
            raise ValueError("Tên MCP server trong 'mcpServers' phải là chuỗi không rỗng.")
        expand = partial(_expand_env_vars, server_name=server_name)
        timeout = float(entry.timeout) if entry.timeout is not None else None
        if entry.type == "stdio":
            specs.append(
                MCPServerSpec(
                    name=server_name,
                    transport="stdio",
                    command=expand(entry.command),
                    args=tuple(expand(arg) for arg in entry.args),
                    env={key: expand(val) for key, val in (entry.env or {}).items()},
                    cwd=expand(entry.cwd) if entry.cwd is not None else None,
                    timeout=timeout,
                    disabled=entry.disabled,
                )
            )
        else:
            specs.append(
                MCPServerSpec(
                    name=server_name,
                    transport=entry.type,
                    url=expand(entry.url),
                    headers={key: expand(val) for key, val in (entry.headers or {}).items()},
                    timeout=timeout,
                    sse_read_timeout=float(entry.sse_read_timeout),
                    disabled=entry.disabled,
                )
            )
    return specs


def load_mcp_servers_config(config_path: str) -> list[MCPServerSpec]:
    """Đọc và phân tích file cấu hình `.mcp.json` từ đường dẫn `config_path`."""
    with open(config_path, "r", encoding="utf-8") as file:
        return parse_mcp_servers_config(json.load(file))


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
    client_cls = SSEMCPClient if spec.transport == "sse" else StreamableHTTPMCPClient
    return await client_cls.create(
        mcp_server_url=spec.url,
        timeout=spec.timeout,
        headers=spec.headers or None,
        sse_read_timeout=spec.sse_read_timeout,
    )


class MCPClient:
    """Lớp cơ sở quản lý phiên kết nối, lấy schema tool và gọi tool trên MCP server."""

    def __init__(self, timeout: float | None = None) -> None:
        self.timeout = timedelta(seconds=timeout) if timeout is not None else None
        self.closed = False
        self.tools: dict[str, Tool] = {}
        self._session: ClientSession | None = None
        self._client_context: Any = None
        self._session_context: Any = None

    @classmethod
    async def create(cls, *args: Any, **kwargs: Any) -> "MCPClient":
        """Factory async tạo instance, mở kết nối tới MCP server và đăng ký `self.tools`."""
        instance = cls(*args, **kwargs)
        await instance.connect()
        try:
            listed_tools = (await instance.list_tools()).tools
        except Exception:
            await instance.close()
            raise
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
            for mcp_tool in listed_tools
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
        result = await self._session.call_tool(name, arguments, meta={**forwarded_meta, "otel_context": carrier})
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
        super().__init__(timeout)
        self.command = command
        self.args = list(args)
        merged_env = {**os.environ, **env} if env else os.environ.copy()
        self.server_params = StdioServerParameters(
            command=command,
            args=self.args,
            env=merged_env,
            cwd=cwd,
        )

    async def connect(self) -> None:
        """Khởi chạy tiến trình MCP server qua STDIO và hoàn tất bước `initialize`."""
        self._client_context = stdio_client(self.server_params)
        read_stream, write_stream = await self._client_context.__aenter__()
        await self._open_session(
            read_stream,
            write_stream,
            f"Kết nối tới MCP server thất bại: {self.command}, {self.args}",
        )


class _RemoteMCPClient(MCPClient):
    """Lớp dùng chung cho MCP client kết nối mạng qua SSE hoặc Streamable HTTP."""

    _default_http_timeout: float

    def __init__(
        self,
        mcp_server_url: str,
        timeout: float | None = None,
        headers: Mapping[str, str] | None = None,
        sse_read_timeout: float = _DEFAULT_SSE_READ_TIMEOUT,
    ) -> None:
        super().__init__(timeout)
        self.mcp_server_url = mcp_server_url
        self.http_timeout = timeout if timeout is not None else self._default_http_timeout
        self.sse_read_timeout = sse_read_timeout
        self.headers = dict(headers) if headers else None

    def _transport_kwargs(self) -> dict[str, Any]:
        return {
            "url": self.mcp_server_url,
            "headers": self.headers,
            "timeout": self.http_timeout,
            "sse_read_timeout": self.sse_read_timeout,
        }


class SSEMCPClient(_RemoteMCPClient):
    """MCP client kết nối tới MCP server từ xa qua SSE (Server-Sent Events)."""

    _default_http_timeout = _DEFAULT_SSE_TIMEOUT

    async def connect(self) -> None:
        """Mở luồng SSE tới MCP server và hoàn tất bước `initialize`."""
        self._client_context = sse_client(**self._transport_kwargs())
        read_stream, write_stream = await self._client_context.__aenter__()
        await self._open_session(
            read_stream, write_stream, f"Lỗi giao thức MCP với {self.mcp_server_url}"
        )


class StreamableHTTPMCPClient(_RemoteMCPClient):
    """MCP client kết nối tới MCP server từ xa qua Streamable HTTP."""

    _default_http_timeout = _DEFAULT_HTTP_TIMEOUT

    async def connect(self) -> None:
        """Mở kết nối Streamable HTTP tới MCP server và hoàn tất bước `initialize`."""
        self._client_context = streamablehttp_client(**self._transport_kwargs())
        read_stream, write_stream, _ = await self._client_context.__aenter__()
        await self._open_session(
            read_stream, write_stream, f"Kết nối tới MCP server thất bại: {self.mcp_server_url}"
        )
