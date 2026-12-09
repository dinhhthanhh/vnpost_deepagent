import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime

import mlflow
from a2a.types import AgentCard
from fastapi import FastAPI
from openai import AsyncOpenAI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic import BaseModel

from agent.agent import Agent
from config import settings
from log_config import setup_logging
from otel_helpers import add_baggage_span_processor

setup_logging()


def postprocess_func(s):
    """
    Hậu xử lý chuỗi văn bản trả về từ LLM.

    Hàm này thực hiện các bước xử lý sau:
    1. Thay thế ký tự khoảng trắng hẹp `\u202f` được dùng làm dấu phân cách hàng nghìn
        bằng dấu chấm `.` (ví dụ: "1 000" → "1.000").
    2. Chuyển đổi công thức toán dạng LaTeX sang cú pháp Markdown:
        - Khối công thức `\\[...\\]` → `$$...$$` (block math).
        - Công thức nội dòng `\\(...\\)` → `$...$` (inline math).

    Args:
        s (str): Chuỗi đầu vào được sinh ra từ LLM.

    Returns:
        str: Chuỗi sau khi được hậu xử lý, sẵn sàng để hiển thị dạng Markdown.
    """
    pattern = re.compile(r"\d{1,3}(?:[\u202f ]\d{3})+(?:[.,]\d+)?")

    def repl(match: re.Match) -> str:
        num = match.group(0)
        num = re.sub(r"\.", ",", num)
        num = re.sub(r"[\u202f ]", ".", num)
        return num

    s = pattern.sub(repl, s)

    # Block math: \[ ... \]  →  $$ ... $$
    s = re.sub(r"\\\[(.*?)\\\]", r"$$\1$$", s, flags=re.DOTALL)

    # Inline math: \( ... \)  →  $ ... $
    s = re.sub(r"\\\((.*?)\\\)", r"$\1$", s, flags=re.DOTALL)

    return s


def load_text_file(path: str) -> str:
    """Load text file. Dùng để load file md chứa system message"""
    if not os.path.exists(path):
        raise FileNotFoundError(f"Không tìm thấy file {path}")

    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
            return text
    except Exception as e:
        raise RuntimeError(f"Lỗi khi đọc file {path}: {e}")

def _parse_system_prompt_cache_ttl(raw: str) -> int | None:
    """Parse SYSTEM_PROMPT_CACHE_TTL: số giây, hoặc 'disable' (None = load 1 lần, pin version)."""
    raw = (raw or "").strip().lower()
    if raw == "disable":
        return None
    if not raw:
        return 60  # mặc định = TTL alias-based của mlflow
    try:
        return int(raw)
    except ValueError:
        raise ValueError(
            f"SYSTEM_PROMPT_CACHE_TTL phải là số giây hoặc 'disable', nhận: {raw!r}"
        ) from None


# Local prompt luôn đọc sẵn — vừa dùng khi chưa cấu hình MLflow, vừa là fallback
# khi MLflow lỗi (server chết, alias trỏ version đã xóa, network...).
_local_system_prompt = load_text_file("system_prompt.md")
_use_mlflow_prompt = bool(settings.mlflow_tracking_uri and settings.system_prompt_ref)
_prompt_cache_ttl: int | None = _parse_system_prompt_cache_ttl(settings.system_prompt_cache_ttl)
_pinned_system_prompt: str | None = None
_pinned_prompt_version: str = "?"
if _use_mlflow_prompt:
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_workspace("chatbot")
    if _prompt_cache_ttl is None:
        # disable: load 1 lần lúc startup — pin version tại thời điểm này,
        # đổi alias trên MLflow không ảnh hưởng cho tới khi restart.
        try:
            _pinned_system_prompt = mlflow.genai.load_prompt(settings.system_prompt_ref)
            _pinned_prompt_version = str(
                getattr(_pinned_system_prompt, "version", "?")
            )
        except Exception as e:
            logging.warning(
                "MLflow load prompt lúc startup lỗi (%s) — fallback system_prompt.md local",
                e,
            )
            _use_mlflow_prompt = False

logging.info(
    "System prompt mode=%s ref=%s ttl=%s local=system_prompt.md(%d chars)",
    "mlflow" if _use_mlflow_prompt else "local",
    settings.system_prompt_ref or "-",
    "disable" if _prompt_cache_ttl is None else settings.system_prompt_cache_ttl or "-",
    len(_local_system_prompt),
)


def _prompt_to_text(prompt) -> str:
    """Chuyển prompt (local `str` hoặc MLflow `PromptVersion`) về text single-brace.

    `PromptVersion.format()` của MLflow chỉ thay biến theo cú pháp `{{var}}`
    (double brace) hoặc template Jinja2 `{% %}`. Template quản lý trên MLflow
    giữ cú pháp `{current_date}` giống `system_prompt.md` (single brace) — gọi
    `prompt.format()` trực tiếp sẽ KHÔNG thay placeholder mà trả nguyên văn
    `{current_date}` cho LLM.

    Dùng `to_single_brace_format()` (converter chuẩn của MLflow: `{{var}}` ->
    `{var}`, no-op khi template đã single-brace) rồi `str.format()` để hai nguồn
    prompt dùng chung một quy ước. Lưu ý: template không được chứa dấu `{` lẻ
    nào khác ngoài placeholder (hiện local lẫn MLflow template chỉ có 1).
    """
    if isinstance(prompt, str):
        return prompt
    text = prompt.to_single_brace_format()
    return text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)


def get_system_message(meta: dict) -> str:
    prompt = _local_system_prompt
    source = "local:system_prompt.md"
    if _use_mlflow_prompt:
        try:
            if _prompt_cache_ttl is None:
                prompt = _pinned_system_prompt or _local_system_prompt
                source = (
                    f"mlflow(pin):{settings.system_prompt_ref} v{_pinned_prompt_version}"
                )
            else:
                loaded = mlflow.genai.load_prompt(
                    settings.system_prompt_ref, cache_ttl_seconds=_prompt_cache_ttl
                )
                prompt = loaded
                source = (
                    f"mlflow:{settings.system_prompt_ref} "
                    f"v{getattr(loaded, 'version', '?')}"
                )
        except Exception as e:
            # Không để request 500 chỉ vì MLflow — dùng local prompt tạm thời.
            logging.warning(
                "MLflow load_prompt lỗi (%s) — fallback system_prompt.md local", e
            )
            prompt = _local_system_prompt
            source = "fallback-local:system_prompt.md (mlflow error)"
    logging.info("System prompt source: %s", source)
    return _prompt_to_text(prompt).format(
        current_date=datetime.now().strftime("%Y-%m-%d"),
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    default_headers = {"apikey": settings.llm_api_key} if settings.llm_api_key else None
    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key="",
        default_headers=default_headers,
    )

    agent = await Agent.create(
        openai_client=client,
        model_name=settings.model_name,
        temperature=settings.default_temperature,
        top_k=settings.default_top_k,
        top_p=settings.default_top_p,
        min_p=settings.default_min_p,
        presence_penalty=settings.default_presence_penalty,
        frequency_penalty=settings.default_frequency_penalty,
        repetition_penalty=settings.default_repetition_penalty,
        reasoning_effort=settings.default_reasoning_effort,
        stream=True,
        get_system_message=get_system_message,
        postprocess_func=postprocess_func,
        stdio_mcp_server_commands=[["python", ["-m", "mcp_server"]]],
        sse_mcp_server_urls=[],
        streamable_http_mcp_server_urls=[],
        remote_agent_urls=settings.remote_agent_urls,
        default_allowed_agents=settings.default_allowed_agents,
        terminology_file=settings.terminology_file,
    )

    with open("agent_card.json", encoding="utf-8") as f:
        agent_card = AgentCard.model_validate({**json.load(f), "name": settings.agent_name, "url": settings.agent_url})

    a2a_app = agent.get_remote_agent_instance(agent_card=agent_card)
    chat_app = agent.get_chat_server_instance()

    app.mount("/a2a", a2a_app)
    app.mount("/chat", chat_app)

    app.state.agent = agent
    yield
    await agent.close()


app = FastAPI(lifespan=lifespan)

if settings.otel_exporter_endpoint:
    # Ignore a2a traces
    class _A2AFilterProcessor(BatchSpanProcessor):
        def on_end(self, span):
            if not (span.instrumentation_scope and span.instrumentation_scope.name.startswith("a2a")):
                super().on_end(span)

    resource = Resource(attributes={"service.name": settings.otel_service_name})
    provider = TracerProvider(resource=resource)
    # Copy baggage entry `session.id`/`user.id` lên mọi span — các backend cần
    # trace-level attributes trên từng span để filter/aggregation.
    add_baggage_span_processor(provider)
    provider.add_span_processor(
        _A2AFilterProcessor(OTLPSpanExporter(endpoint=settings.otel_exporter_endpoint))
    )
    trace.set_tracer_provider(provider)
    # exclude_spans: bỏ span chi tiết ASGI "http receive"/"http send"
    # (1 span cho mỗi event http.response.start/body) — chỉ gây nhiễu trace.
    FastAPIInstrumentor.instrument_app(
        app, excluded_urls="healthz,a2a", exclude_spans=["receive", "send"]
    )


@app.get("/healthz")
def health_check():
    return {"status": "healthy"}


@app.get("/terminology")
async def get_terminology():
    return app.state.agent.abbr


class TerminologyModel(BaseModel):
    abbr: dict[str, str]


@app.put("/terminology")
async def update_terminology(body: TerminologyModel):
    app.state.agent.abbr = body.abbr
    with open(app.state.agent.terminology_file, "w", encoding="utf-8") as f:
        json.dump(body.abbr, f, ensure_ascii=False, indent=2)
    return body.abbr


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=11001,
    )
