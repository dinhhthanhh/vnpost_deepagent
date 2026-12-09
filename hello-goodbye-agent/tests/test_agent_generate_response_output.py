"""Regression tests cho attribute `gen_ai.output.messages` của span generate-response.

Bug gốc: span generate-response serialize output chỉ gồm `{role, content}` —
bỏ `tool_calls` của phản hồi LLM. Langfuse render mục Tools của generation từ
`gen_ai.tool.definitions` nhưng không thấy tool call nào trong output -> hiển
thị tất cả tool là "not called" dù turn đó LLM có gọi tool.

Kỳ vọng: `gen_ai.output.messages` (OpenAI format) chứa `tool_calls` với
`function.name`/`function.arguments` đầy đủ.

Chạy: uv run --with pytest python -m pytest tests/test_agent_generate_response_output.py -q
"""

import asyncio
import json

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_fakes import (
    llm_final_response,
    llm_final_stream,
    llm_tool_call_response,
    llm_tool_call_stream,
    make_agent,
)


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


def _first_generate_response_span(exporter):
    """Span generate-response đầu tiên (turn LLM trả về tool call)."""
    return next(s for s in exporter.get_finished_spans() if s.name == "generate-response")


def _assert_output_messages_include_tool_call(span):
    out = json.loads(span.attributes["gen_ai.output.messages"])
    assert out[0]["role"] == "assistant"
    tool_calls = out[0].get("tool_calls")
    assert tool_calls, (
        "gen_ai.output.messages thiếu tool_calls — Langfuse hiển thị tool là not called"
    )
    assert tool_calls[0]["function"]["name"] == "search"
    assert json.loads(tool_calls[0]["function"]["arguments"]) == {"q": "x"}


def test_generate_response_output_includes_tool_calls_non_stream(exporter):
    agent = make_agent(
        [llm_tool_call_response("search", {"q": "x"}), llm_final_response("Xong")]
    )
    asyncio.run(
        agent.invoke(
            messages=[{"role": "user", "content": "tìm gì đó"}],
            meta={"allowed_agents": []},
        )
    )
    _assert_output_messages_include_tool_call(_first_generate_response_span(exporter))


def test_generate_response_output_includes_tool_calls_stream(exporter):
    agent = make_agent(
        [llm_tool_call_stream("search", {"q": "x"}), llm_final_stream("Xong")],
        stream=True,
    )
    asyncio.run(
        agent.invoke(
            messages=[{"role": "user", "content": "tìm gì đó"}],
            meta={"allowed_agents": []},
        )
    )
    _assert_output_messages_include_tool_call(_first_generate_response_span(exporter))
