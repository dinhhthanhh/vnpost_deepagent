"""Regression tests cho OTel instrumentation của `Agent.stream_invoke` (luồng streaming).

Kỳ vọng: stream_invoke sinh cùng bộ span với invoke() — `generate-response`
theo gen_ai semconv (request params, usage, output messages, TTFT) và
`call-tool <name>` là sibling cùng parent qua `meta["otel_context"]` trong
luồng a2a (không phải root span mồ côi). Root span nhận
`gen_ai.input.messages`/`gen_ai.output.messages` như luồng non-streaming.

Chạy: uv run --with pytest python -m pytest tests/test_stream_invoke_otel.py -q
"""

import asyncio
import json

import pytest
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_fakes import (
    llm_final_stream,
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


def _consume_stream(agent, meta):
    async def _run():
        async for _ in agent.stream_invoke(
            messages=[{"role": "user", "content": "tìm gì đó"}],
            meta=meta,
        ):
            pass

    asyncio.run(_run())


def test_stream_invoke_generate_response_span_semconv(exporter):
    agent = make_agent(
        [
            llm_tool_call_stream("search", {"q": "x"}),
            llm_final_stream("Xong"),
        ]
    )
    _consume_stream(agent, meta={"allowed_agents": []})

    gens = [s for s in exporter.get_finished_spans() if s.name == "generate-response"]
    assert len(gens) == 2, "stream_invoke phải tạo 1 span generate-response mỗi vòng LLM"

    first = gens[0]
    assert first.attributes["gen_ai.operation.name"] == "chat"
    assert first.attributes["gen_ai.request.model"] == "fake-model"
    assert first.attributes["gen_ai.usage.input_tokens"] == 1
    assert first.attributes["gen_ai.usage.output_tokens"] == 1
    assert first.attributes["gen_ai.usage.total_tokens"] == 2
    assert "gen_ai.response.first_token_time" in first.attributes
    out = json.loads(first.attributes["gen_ai.output.messages"])
    assert out[0]["role"] == "assistant"
    tool_calls = out[0].get("tool_calls")
    assert tool_calls, "gen_ai.output.messages phải chứa tool_calls"
    assert tool_calls[0]["function"]["name"] == "search"

    second = gens[1]
    out2 = json.loads(second.attributes["gen_ai.output.messages"])
    assert out2[0]["content"] == "Xong"


def test_stream_invoke_tool_span_joins_caller_trace(exporter):
    """Remote agent flow (current context rỗng, meta có otel_context):
    span call-tool phải ghép trace của caller — sibling của generate-response."""
    caller_span = trace.get_tracer("agent.a2a_client").start_span("Call agent 'B'")
    carrier = {}
    propagate.inject(carrier, context=trace.set_span_in_context(caller_span))

    agent = make_agent(
        [
            llm_tool_call_stream("search", {"q": "x"}),
            llm_final_stream("Xong"),
        ]
    )
    token = otel_context.attach(Context())
    try:
        _consume_stream(agent, meta={"otel_context": carrier, "allowed_agents": []})
    finally:
        otel_context.detach(token)
    caller_span.end()

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    gen = by_name["generate-response"]
    tool = by_name["call-tool search"]

    assert tool.attributes["gen_ai.tool.name"] == "search"
    assert json.loads(tool.attributes["gen_ai.tool.call.arguments"]) == {"q": "x"}
    assert tool.attributes["gen_ai.tool.call.result"] == "ket qua tim kiem"

    assert gen.parent is not None
    assert gen.parent.span_id == caller_span.context.span_id
    assert tool.parent is not None, (
        "call-tool span bị orphan (root span) — không ghép trace caller"
    )
    assert tool.parent.span_id == caller_span.context.span_id
    assert tool.context.trace_id == caller_span.context.trace_id


def test_stream_invoke_sets_root_span_input_output(exporter):
    http_span = (
        trace.get_tracer("test").start_span("POST /chat/stream", kind=trace.SpanKind.SERVER)
    )
    token = otel_context.attach(trace.set_span_in_context(http_span))
    try:
        agent = make_agent([llm_final_stream("Xong")])
        _consume_stream(agent, meta={"allowed_agents": []})
    finally:
        otel_context.detach(token)
        http_span.end()

    root = next(s for s in exporter.get_finished_spans() if s.name == "POST /chat/stream")
    assert "tìm gì đó" in root.attributes["gen_ai.input.messages"]
    out = json.loads(root.attributes["gen_ai.output.messages"])
    assert out["messages"][0]["content"] == "Xong"
