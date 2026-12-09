"""Unit tests cho helper OpenTelemetry trung lập backend (otel_helpers.py).

Phủ:
1. set_request_attributes: `session.id`, `user.id`, `meta.<key>`
   (scalar gắn trực tiếp, dict/list serialize JSON, bỏ key nội bộ/carrier/None).
2. add_request_baggage: chỉ set `session.id`/`user.id` vào baggage.
3. BaggageSpanProcessor: copy đúng 2 key trên lên mọi span, bỏ qua key khác.

Chạy: uv run --with pytest python -m pytest tests/test_otel_helpers.py -q
"""

import json

import pytest
from opentelemetry import baggage
from opentelemetry.baggage import get_baggage
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from otel_helpers import (
    add_baggage_span_processor,
    add_request_baggage,
    set_request_attributes,
)


def _make_provider():
    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({}))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


# --- set_request_attributes ---

def test_set_request_attributes_sets_session_user_and_meta():
    provider, exporter = _make_provider()
    meta = {
        "session_id": "sess-1",
        "user_id": 42,
        "channel": "web",
        "options": {"stream": True},
        "allowed_agents": ["a", "b"],
        "_internal": "skip",
        "otel_context": {"traceparent": "00-abc"},
        "none_val": None,
    }
    with provider.get_tracer("test").start_as_current_span("root") as span:
        set_request_attributes(span, meta)

    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["session.id"] == "sess-1"
    assert attrs["user.id"] == "42"
    # Mọi meta key (kể cả session_id/user_id — parity với hành vi cũ) đều vào
    # `meta.<key>` để collector map thành metadata filterable của từng backend.
    assert attrs["meta.session_id"] == "sess-1"
    assert attrs["meta.user_id"] == 42
    assert attrs["meta.channel"] == "web"
    assert json.loads(attrs["meta.options"]) == {"stream": True}
    assert json.loads(attrs["meta.allowed_agents"]) == ["a", "b"]
    # Key nội bộ, key carrier, value None bị bỏ qua
    assert not any(k.startswith("meta._") for k in attrs)
    assert "meta.otel_context" not in attrs
    assert "meta.none_val" not in attrs


def test_set_request_attributes_without_session_user():
    provider, exporter = _make_provider()
    with provider.get_tracer("test").start_as_current_span("root") as span:
        set_request_attributes(span, {})
    attrs = exporter.get_finished_spans()[0].attributes
    assert "session.id" not in attrs
    assert "user.id" not in attrs


# --- add_request_baggage ---

def test_add_request_baggage_sets_session_and_user():
    ctx = add_request_baggage(Context(), {"session_id": "s1", "user_id": "u1"})
    assert get_baggage("session.id", ctx) == "s1"
    assert get_baggage("user.id", ctx) == "u1"


def test_add_request_baggage_skips_missing_ids():
    ctx = add_request_baggage(Context(), {})
    assert get_baggage("session.id", ctx) is None
    assert get_baggage("user.id", ctx) is None


# --- BaggageSpanProcessor ---

def test_baggage_span_processor_copies_request_baggage_to_spans():
    provider, exporter = _make_provider()
    add_baggage_span_processor(provider)

    ctx = add_request_baggage(Context(), {"session_id": "s1", "user_id": "u1"})
    with provider.get_tracer("test").start_as_current_span("child", context=ctx):
        pass

    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["session.id"] == "s1"
    assert attrs["user.id"] == "u1"


def test_baggage_span_processor_ignores_other_keys():
    provider, exporter = _make_provider()
    add_baggage_span_processor(provider)

    ctx = baggage.set_baggage("tenant.id", "acme", Context())
    with provider.get_tracer("test").start_as_current_span("child", context=ctx):
        pass

    assert "tenant.id" not in exporter.get_finished_spans()[0].attributes


# --- gen_ai semconv helpers (agent.agent) ---

def test_genai_request_params_uses_semconv_and_skips_unset():
    from agent.agent import _set_genai_request_params

    provider, exporter = _make_provider()
    with provider.get_tracer("test").start_as_current_span("gen") as span:
        _set_genai_request_params(
            span,
            temperature=0.7,
            top_p=None,
            top_k=40,
            min_p=None,
            presence_penalty=None,
            frequency_penalty=None,
            repetition_penalty=None,
            reasoning_effort="",
        )

    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["gen_ai.request.temperature"] == 0.7
    assert attrs["gen_ai.request.top_k"] == 40
    # Param chưa set -> không set attribute rỗng
    assert "gen_ai.request.top_p" not in attrs
    assert "gen_ai.request.min_p" not in attrs
    assert "gen_ai.request.reasoning_effort" not in attrs


def test_genai_request_params_includes_reasoning_effort_when_set():
    from agent.agent import _set_genai_request_params

    provider, exporter = _make_provider()
    with provider.get_tracer("test").start_as_current_span("gen") as span:
        _set_genai_request_params(
            span,
            temperature=0.1,
            top_p=0.9,
            top_k=None,
            min_p=None,
            presence_penalty=None,
            frequency_penalty=None,
            repetition_penalty=None,
            reasoning_effort="high",
        )

    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["gen_ai.request.reasoning_effort"] == "high"
    assert attrs["gen_ai.request.top_p"] == 0.9


def test_genai_usage_semconv_only():
    from agent.agent import _set_genai_usage

    provider, exporter = _make_provider()
    with provider.get_tracer("test").start_as_current_span("gen") as span:
        _set_genai_usage(span, input_tokens=10, output_tokens=5, total_tokens=15)

    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["gen_ai.usage.input_tokens"] == 10
    assert attrs["gen_ai.usage.output_tokens"] == 5
    assert attrs["gen_ai.usage.total_tokens"] == 15
    # Provider-neutral: không còn attribute riêng của backend nào
    assert "langfuse.observation.usage_details" not in attrs
    assert "usage.total_tokens" not in attrs


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
