"""Helpers OpenTelemetry trung lập backend (provider-neutral).

Agent chỉ phát attribute theo OTel semantic conventions / trung lập:
- `session.id`, `user.id` — trace-level; backend (Langfuse, Phoenix, ...)
  map native từ các key chuẩn này.
- `meta.<key>` — metadata của request; collector của từng backend có thể
  rename prefix khi cần filterable (vd: `meta.*` -> `trace.metadata.*`).

Baggage `session.id`/`user.id` được inject vào carrier `otel_context` gửi qua
A2A/MCP; `BaggageSpanProcessor` (opentelemetry-processor-baggage) ở process nhận
tự copy 2 entry này lên mọi span trong trace.
"""

import json
from typing import Any

from opentelemetry import baggage
from opentelemetry.context import Context
from opentelemetry.processor.baggage import BaggageSpanProcessor

# Baggage keys được copy lên span bởi BaggageSpanProcessor — chỉ 2 key định
# danh phi nhạy cảm (baggage truyền qua biên service, theo docs OTel).
_BAGGAGE_KEYS = frozenset({"session.id", "user.id"})


def _clean_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    """Lọc metadata: bỏ key nội bộ (prefix `_`), key carrier `otel_context`, value None."""
    return {
        key: value
        for key, value in (meta or {}).items()
        if not key.startswith("_") and key != "otel_context" and value is not None
    }


def set_request_attributes(span, meta: dict[str, Any]) -> None:
    """Gắn attribute định danh request lên span: `session.id`, `user.id`, `meta.<key>`.

    Gọi ở các span chính (root, generate, tool, agent). Span ở process khác tự có
    `session.id`/`user.id` qua BaggageSpanProcessor (baggage trong `otel_context`).
    - `session.id`/`user.id` lấy từ `meta["session_id"]`/`meta["user_id"]`.
    - Mọi meta key (kể cả session_id/user_id) cũng vào `meta.<key>` để filterable
      sau khi collector map sang backend cụ thể.
    - Giá trị scalar gắn trực tiếp; giá trị khác serialize thành JSON string.
    """
    cleaned = _clean_meta(meta)
    session_id = cleaned.get("session_id")
    user_id = cleaned.get("user_id")
    if session_id:
        span.set_attribute("session.id", str(session_id))
    if user_id:
        span.set_attribute("user.id", str(user_id))
    for key, value in cleaned.items():
        if isinstance(value, (str, bool, int, float)):
            span.set_attribute(f"meta.{key}", value)
        else:
            span.set_attribute(f"meta.{key}", json.dumps(value, ensure_ascii=False, default=str))


def add_request_baggage(ctx: Context, meta: dict[str, Any]) -> Context:
    """Đặt `session.id`/`user.id` vào OTEL Baggage của `ctx`.

    Dùng trước khi `propagate.inject(carrier)` để baggage đi cùng carrier
    `otel_context` gửi qua A2A/MCP; process nhận dùng BaggageSpanProcessor để
    copy 2 entry này lên mọi span, kể cả span không set tay.

    Lưu ý bảo mật (docs OTel): baggage truyền qua biên service — chỉ đặt giá
    trị định danh phi nhạy cảm (session_id, user_id).
    """
    session_id = (meta or {}).get("session_id")
    user_id = (meta or {}).get("user_id")
    if session_id:
        ctx = baggage.set_baggage("session.id", str(session_id), ctx)
    if user_id:
        ctx = baggage.set_baggage("user.id", str(user_id), ctx)
    return ctx


def add_baggage_span_processor(provider) -> None:
    """Đăng ký BaggageSpanProcessor: copy baggage `session.id`/`user.id` lên mọi span."""

    provider.add_span_processor(
        BaggageSpanProcessor(lambda key: key in _BAGGAGE_KEYS)
    )
