"""Regression tests cho `tool_wrapper` (MCP server).

Yêu cầu: tool_wrapper KHÔNG tạo OTEL span — trace chỉ còn span client
`call-tool {name}` phía agent (1 tool call = 1 span). Wrapper vẫn phải giữ:
bọc list result (quy ước MCP), xử lý ngoại lệ, log thời gian chạy.

Chạy: uv run --with pytest python -m pytest tests/test_mcp_tool_wrapper.py -q
"""

import asyncio

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from mcp_server.utils.mcp_server_utils import tool_wrapper


@pytest.fixture()
def exporter():
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    exp = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    yield exp
    exp.clear()


def test_tool_wrapper_creates_no_span_sync(exporter):
    @tool_wrapper
    def greet(name: str, ctx=None):
        return {"result": f"Hello, {name}"}

    greet(name="Alice")
    assert exporter.get_finished_spans() == ()


def test_tool_wrapper_creates_no_span_async(exporter):
    @tool_wrapper
    async def greet(name: str, ctx=None):
        return {"result": f"Hello, {name}"}

    asyncio.run(greet(name="Alice"))
    assert exporter.get_finished_spans() == ()


def test_tool_wrapper_wraps_list_result():
    @tool_wrapper
    def search(ctx=None):
        return ["a", "b"]

    assert search() == {"result": ["a", "b"]}


def test_tool_wrapper_returns_error_message_on_exception():
    @tool_wrapper
    def greet(name: str, ctx=None):
        raise RuntimeError("boom")

    assert greet(name="Alice") == "Thực thi tool thất bại. Đã có lỗi xảy ra."
