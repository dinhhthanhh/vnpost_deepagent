"""Regression tests cho parentage của span tool call trong luồng a2a (remote agent).

Bug gốc: span `call-tool <name>` (agent.py) được tạo ngoài block span của
`generate-response` và KHÔNG truyền parent context. Khi agent chạy như remote
agent (route `/a2a` bị FastAPI instrumentation exclude -> current context rỗng),
span tool call thành ROOT của trace mới, không ghép vào trace của caller.

Kỳ vọng: span `call-tool <name>` là sibling của `generate-response` — cùng cha
với span trong carrier `meta["otel_context"]` (do a2a caller inject).

Chạy: uv run --with pytest python -m pytest tests/test_agent_tool_span_parentage.py -q
"""

import asyncio

import pytest
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_fakes import (
    llm_final_response,
    llm_tool_call_response,
    make_agent,
)


# --- Test fixtures ---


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


def make_caller_carrier():
    """Mô phỏng a2a caller (process A): span "Call agent 'B'" được inject vào
    carrier `otel_context` gửi sang remote agent — đúng pattern a2a_client."""
    caller_span = trace.get_tracer("agent.a2a_client").start_span("Call agent 'B'")
    carrier = {}
    propagate.inject(carrier, context=trace.set_span_in_context(caller_span))
    return caller_span, carrier


# --- Tests ---


def test_tool_span_joins_caller_trace_in_remote_agent_flow(exporter):
    """Remote agent (current context rỗng, meta có otel_context):
    span call-tool phải ghép trace của caller — sibling của generate-response."""
    caller_span, carrier = make_caller_carrier()
    agent = make_agent(
        [llm_tool_call_response("search", {"q": "x"}), llm_final_response("Xong")]
    )

    # route /a2a bị exclude -> không có span ambient (current context rỗng)
    token = otel_context.attach(Context())
    try:
        asyncio.run(
            agent.invoke(
                messages=[{"role": "user", "content": "tìm gì đó"}],
                meta={"otel_context": carrier, "allowed_agents": []},
            )
        )
    finally:
        otel_context.detach(token)
    caller_span.end()

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    gen = by_name["generate-response"]
    tool = by_name["call-tool search"]

    # generate-response đã ghép đúng trace caller (qua meta["otel_context"])
    assert gen.parent is not None
    assert gen.parent.span_id == caller_span.context.span_id

    # call-tool cũng phải ghép trace caller (không được là root span mồ côi)
    assert tool.parent is not None, (
        "call-tool span bị orphan (root span) — không ghép trace caller"
    )
    assert tool.parent.span_id == caller_span.context.span_id
    assert tool.context.trace_id == caller_span.context.trace_id


def test_tool_span_child_of_http_span_in_chat_flow(exporter):
    """Chat flow (có HTTP span ambient, meta không có otel_context):
    span call-tool là con của HTTP root span — behavior hiện tại phải giữ nguyên."""
    http_span = (
        trace.get_tracer("test").start_span("GET /chat/", kind=trace.SpanKind.SERVER)
    )
    token = otel_context.attach(trace.set_span_in_context(http_span))
    try:
        agent = make_agent(
            [llm_tool_call_response("search", {"q": "x"}), llm_final_response("Xong")]
        )
        asyncio.run(
            agent.invoke(
                messages=[{"role": "user", "content": "tìm gì đó"}],
                meta={"allowed_agents": []},
            )
        )
    finally:
        otel_context.detach(token)
        http_span.end()

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    gen = by_name["generate-response"]
    tool = by_name["call-tool search"]

    assert gen.parent.span_id == http_span.context.span_id
    assert tool.parent is not None
    assert tool.parent.span_id == http_span.context.span_id
    assert tool.context.trace_id == http_span.context.trace_id
