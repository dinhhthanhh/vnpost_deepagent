import asyncio
import json
import logging
import re
import time
import traceback
import unicodedata
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCard, TaskStatus, TaskStatusUpdateEvent, TaskState
from a2a.utils import new_agent_text_message
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from openai import APIStatusError, AsyncOpenAI
from openai.types.responses import ResponseReasoningSummaryTextDeltaEvent
from pydantic import BaseModel

from .a2a_client import CustomA2AClient
from .mcp_client import SSEMCPClient, STDIOMCPClient, StreamableHTTPMCPClient
from opentelemetry import propagate, trace
from otel_helpers import set_request_attributes

from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessageChunk
from .utils import (
    finish_reason_from_response,
    process_responses_stream,
    responses_to_message,
    to_jsonable,
)

llm_logger = logging.getLogger("LLM")
_tracer = trace.get_tracer(__name__)


class ContextLengthExceededError(Exception):
    """Cuộc hội thoại vượt quá context window của model.

    Gộp 2 trường hợp vốn được bắt rời rạc trước đây thành một tín hiệu nhất quán:
    - Input (messages + tool result) tự nó đã dài hơn context window → LLM trả HTTP 400
      (hoặc proxy trả 413 khi body request quá lớn).
    - Input vừa khít nhưng phần LLM sinh ra chạm trần context → finish_reason == "length"
      (áp dụng cho cả khi bị cắt lúc đang "thinking" lẫn lúc đang sinh câu trả lời).
    """


def _is_context_length_error(e: APIStatusError) -> bool:
    """Kiểm tra một lỗi HTTP từ LLM có phải do vượt context window hay không.

    Thông điệp lỗi khác nhau giữa các phiên bản vLLM / proxy nên nhận diện theo nhiều
    dấu hiệu thay vì một chuỗi cố định:
    - 400 + "maximum context length is ... tokens": prompt dài hơn context window.
    - 400 + "max_tokens must be at least 1": vLLM bản cũ, budget sinh = 0.
    - 413 Request Entity Too Large: nginx/proxy chặn vì body request quá lớn.
    """
    status = getattr(e, "status_code", None)
    if status == 413:
        return True
    if status == 400:
        msg = str(e).lower()
        return (
            "maximum context length" in msg
            or "max_tokens must be at least 1" in msg
            or "reduce the length" in msg
        )
    return False


def _set_genai_request_params(
    span,
    *,
    temperature,
    top_p,
    top_k,
    min_p,
    presence_penalty,
    frequency_penalty,
    repetition_penalty,
    reasoning_effort,
) -> None:
    """Gắn model parameters theo semantic convention `gen_ai.request.*`.

    Docs Langfuse map `gen_ai.request.*` -> modelParameters của generation;
    tên `request.*` cũ không thuộc bảng mapping (rơi vào metadata.attributes).
    Param chưa set (None/rỗng) thì không gắn attribute rỗng.
    """
    span.set_attribute("gen_ai.request.temperature", temperature)
    optional = (
        ("top_p", top_p),
        ("top_k", top_k),
        ("min_p", min_p),
        ("presence_penalty", presence_penalty),
        ("frequency_penalty", frequency_penalty),
        ("repetition_penalty", repetition_penalty),
    )
    for name, value in optional:
        if value is not None:
            span.set_attribute(f"gen_ai.request.{name}", value)
    if reasoning_effort:
        span.set_attribute("gen_ai.request.reasoning_effort", reasoning_effort)


def _set_genai_usage(span, *, input_tokens, output_tokens, total_tokens) -> None:
    """Gắn token usage theo semconv `gen_ai.usage.*` (backend map native)."""
    span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    span.set_attribute("gen_ai.usage.total_tokens", total_tokens)


def _genai_output_messages_json(message: dict[str, Any]) -> str:
    """Serialize output message (OpenAI format) cho attribute `gen_ai.output.messages`.

    Giữ cả `tool_calls` — backend (Langfuse) render tool call của generation từ
    đây; thiếu tool_calls thì các tool (`gen_ai.tool.definitions`) hiển thị là
    "not called" dù LLM thực sự có gọi tool.
    """
    out: dict[str, Any] = {
        "role": message.get("role", "assistant"),
        "content": message.get("content", ""),
    }
    tool_calls = to_jsonable(message.get("tool_calls") or [])
    if tool_calls:
        out["tool_calls"] = tool_calls
    return json.dumps([out], ensure_ascii=False)


def _build_responses_params(
    *,
    model_name: str,
    temperature: float,
    top_p: float | None,
    top_k: int | None,
    min_p: float | None,
    presence_penalty: float | None,
    frequency_penalty: float | None,
    repetition_penalty: float | None,
    reasoning_effort: str,
    tool_defines: list[dict[str, Any]],
) -> dict[str, Any]:
    """Dựng kwargs cho `client.responses.create`.

    `/responses` thu hẹp bộ param so với chat/completions: không có
    `presence_penalty`/`frequency_penalty`/`stream_options`, và `reasoning_effort`
    thành object `reasoning`. Các param mà endpoint này không nhận dồn vào
    `extra_body` — gateway vẫn forward xuống vLLM.
    """
    params: dict[str, Any] = {
        "model": model_name,
        "temperature": temperature,
        "store": False,
    }

    if top_p is not None:
        params["top_p"] = top_p

    extra_body: dict[str, Any] = {}
    if presence_penalty is not None:
        extra_body["presence_penalty"] = presence_penalty
    if frequency_penalty is not None:
        extra_body["frequency_penalty"] = frequency_penalty
    if top_k is not None:
        extra_body["top_k"] = top_k
    if min_p is not None:
        extra_body["min_p"] = min_p
    if repetition_penalty is not None:
        extra_body["repetition_penalty"] = repetition_penalty
    if extra_body:
        params["extra_body"] = extra_body

    # `reasoning.effort` của OpenAI chỉ nhận minimal/low/medium/high. "xhigh" (gpt-oss)
    # và "none" là giá trị riêng của backend -> gửi qua extra_body. "enable"/"disable"
    # là cờ chat_template của qwen3.6, cũng vậy.
    if reasoning_effort in ("low", "medium", "high"):
        params["reasoning"] = {"effort": reasoning_effort}
    elif reasoning_effort in ("minimal", "xhigh", "none"):
        extra_body.setdefault("reasoning_effort", reasoning_effort)
    elif reasoning_effort == "enable":
        extra_body.setdefault("chat_template_kwargs", {"enable_thinking": True})
    elif reasoning_effort == "disable":
        extra_body.setdefault("chat_template_kwargs", {"enable_thinking": False})
    if extra_body:
        params["extra_body"] = extra_body

    return params


@asynccontextmanager
async def _normalize_vllm_stream(stream: Any):
    """Chuẩn hóa luồng SSE từ vLLM `/v1/responses` cho `init_chat_model`.

    vLLM Qwen3.x phát sự kiện `response.reasoning_text.delta`, trong khi
    `langchain-openai` chỉ đọc `response.reasoning_summary_text.delta`.
    Hàm này đồng bộ tên sự kiện để model gom đủ phần suy luận vào
    `content_blocks`, đồng thời tương thích với generator giả lập trong `tests/`.
    """

    async def _iter_events(source: Any):
        async for event in source:
            if getattr(event, "type", None) == "response.reasoning_text.delta":
                yield ResponseReasoningSummaryTextDeltaEvent.model_construct(
                    type="response.reasoning_summary_text.delta",
                    delta=getattr(event, "delta", ""),
                    item_id=getattr(event, "item_id", "rs_0"),
                    output_index=getattr(event, "output_index", 0),
                    sequence_number=getattr(event, "sequence_number", 0),
                    summary_index=getattr(event, "content_index", 0),
                )
            else:
                yield event

    if isinstance(stream, AbstractAsyncContextManager):
        async with stream as active_stream:
            yield _iter_events(active_stream)
    else:
        yield _iter_events(stream)


def _adapt_openai_client(openai_client: Any) -> Any:
    """Tái sử dụng `AsyncOpenAI` sẵn có cho `init_chat_model` (giữ nguyên header `apikey`,
    không gửi `Authorization: Bearer`, và tương thích với fake client trong `tests/`).
    """
    orig_responses = openai_client.responses

    async def _create(**kwargs: Any) -> Any:
        res = await orig_responses.create(**kwargs)
        if kwargs.get("stream"):
            return _normalize_vllm_stream(res)
        return res

    async def _raw_create(**kwargs: Any) -> Any:
        if hasattr(orig_responses, "with_raw_response") and not kwargs.get("stream"):
            return await orig_responses.with_raw_response.create(**kwargs)
        parsed = await _create(**kwargs)
        return SimpleNamespace(parse=lambda: parsed, headers={})

    return SimpleNamespace(
        base_url=getattr(openai_client, "base_url", ""),
        responses=SimpleNamespace(
            create=_create,
            with_raw_response=SimpleNamespace(create=_raw_create),
        ),
    )


def _normalize(text: str) -> str:
    """Chuẩn hóa văn bản: lowercase, đ→d, bỏ dấu tiếng Việt."""
    text = text.lower().replace("đ", "d")
    return "".join(
        c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn"
    )


def _find_matched_abbr(messages: list[dict], abbr: dict[str, str]) -> dict[str, str]:
    """Tìm các từ viết tắt xuất hiện trong nội dung messages (case-insensitive, chuẩn hóa tiếng Việt)."""
    all_text = " ".join(
        msg.get("content", "") or ""
        for msg in messages
        if isinstance(msg.get("content"), str)
    )
    normalized_text = _normalize(all_text)
    return {
        key: value
        for key, value in abbr.items()
        if re.search(r"\b" + re.escape(_normalize(key)) + r"\b", normalized_text)
    }


def _build_abbr_hint(matched: dict[str, str]) -> str:
    """Tạo chuỗi gợi ý từ viết tắt để thêm vào cuối system prompt."""
    if not matched:
        return ""
    lines = "\n".join(f"- {k}: {v}" for k, v in matched.items())
    return f"\nMột số từ viết tắt, thuật ngữ:\n{lines}"


class Agent:
    """Class đại diện cho một agent tích hợp với LLM (tương tác dưới dạng OpenAI client) có khả năng gọi tool, giao tiếp với MCP server và hoạt động như remote agent.

    Class này có thể stream dữ liệu từ LLM, xử lý tool calls, phục vụ trên giao diện người dùng (Streamlit) hoặc như một remote agent.

    Attributes:
        openai_client (AsyncOpenAI): Async Client tương thích với thư viện OpenAI để gọi API LLM.
        model_name (str): Tên mô hình LLM được sử dụng.
        temperature (float): Temperature khi gọi LLM, ảnh hưởng đến độ sáng tạo của đầu ra.
        get_system_message (Callable[[dict[str, Any]], str]): Hàm nhận meta dict và trả về system message string. Cho phép system prompt thay đổi động dựa trên metadata từ request (ví dụ: ngôn ngữ, vai trò người dùng, ngữ cảnh).
        reasoning_effort (str): Mức độ reason của mô hình: "" (mặc định, không gửi thêm tham số), "low"/"medium"/"high"/"xhigh"/"none" (gpt-oss), "enable"/"disable" (qwen3.6).
        stream (bool): Phản hồi của LLM có ở dạng stream hay không. Nếu có verify_prompt, sẽ tự chuyển thành False. Mặc định: False.
        tools (dict): Danh sách các tool mà agent có thể gọi.
        postprocess_func (Callable[[str], str]): Hàm hậu xử lý nội dung text trả ra từ LLM (str -> str), mặc định là identity function: x -> x
        verify_prompt (str): Prompt dùng cho việc verify câu trả lời của agent.
        stdio_mcp_server_commands (list[list[Any]]): Danh sách lệnh để khởi tạo stdio MCP servers. Các tool từ mcp server sẽ được cập nhật vào danh sách tool của agent.
        sse_mcp_server_urls (list[str]): Danh sách URL SSE MCP servers. Các tool từ mcp server sẽ được cập nhật vào danh sách tool của agent.
        streamable_http_mcp_server_urls (list[str]): Danh sách URL streamable HTTP MCP servers. Các tool từ mcp server sẽ được cập nhật vào danh sách tool của agent.
        remote_agent_urls (list[str]): Danh sách URL remote agents. Các remote agent sẽ được cung cấp cho agent dưới dạng tool.
        default_allowed_agents (list[str]): Danh sách agent luôn được phép truy cập, bất kể allowed_agents trong meta. Được dùng để cấu hình các agent mặc định không cần khai báo mỗi request.
    """

    def __init__(
        self,
        openai_client: AsyncOpenAI,
        model_name: str,
        temperature: float,
        get_system_message: Callable[[dict[str, Any]], str],
        top_k: int | None = None,
        top_p: float | None = None,
        min_p: float | None = None,
        presence_penalty: float | None = None,
        frequency_penalty: float | None = None,
        repetition_penalty: float | None = None,
        reasoning_effort: str = "",
        stream: bool = False,
        tools: dict = [],
        postprocess_func: Callable[[str], str] = (lambda x: x),
        verify_prompt: str = "",
        stdio_mcp_server_commands: list[list[Any]] = [],
        sse_mcp_server_urls: list[str] = [],
        streamable_http_mcp_server_urls: list[str] = [],
        remote_agent_urls: list[str] = [],
        default_allowed_agents: list[str] = [],
        terminology_file: str = "terminology.json",
    ):
        self.openai_client = openai_client
        self.model_name = model_name
        self.temperature = temperature
        self.top_k = top_k
        self.top_p = top_p
        self.min_p = min_p
        self.presence_penalty = presence_penalty
        self.frequency_penalty = frequency_penalty
        self.repetition_penalty = repetition_penalty
        self.get_system_message = get_system_message
        self.reasoning_effort = reasoning_effort
        self.stream = stream
        # self.tools = tools # TODO: Cho phép người dùng tạo tool trực tiếp khi khởi tạo Agent
        self.postprocess_func = postprocess_func
        self.verify_prompt = verify_prompt
        if self.verify_prompt:
            self.stream = False  # Khi có verify kết quả thì disable stream
        self.stdio_mcp_server_commands = stdio_mcp_server_commands
        self.sse_mcp_server_urls = sse_mcp_server_urls
        self.streamable_http_mcp_server_urls = streamable_http_mcp_server_urls
        self.remote_agent_urls = remote_agent_urls
        self.default_allowed_agents = default_allowed_agents
        self.terminology_file = terminology_file

    @classmethod
    async def create(cls, *args, **kwargs) -> "Agent":
        """Khởi tạo agent cùng với MCP servers và remote agents.

        Sử dụng method này để tạo instance thay vì __init__.
        Lý do: trong python hàm __init__ không được phép là hàm async -> Dùng async classmethod create để khởi tạo.

        Returns:
            Agent: Một instance của Agent đã được cấu hình với tools và MCP servers.

        Raises:
            KeyError: Nếu có tool trùng lặp giữa các MCP servers hoặc remote agents.

        Example:
            ```python
            client = AsyncOpenAI(
                base_url=os.getenv("LLM_BASE_URL"),
                api_key=os.getenv("LLM_API_KEY"),
            )

            agent = await Agent.create(
                openai_client=client,
                model_name=os.getenv("MODEL_NAME"),
                temperature=0,
                get_system_message=lambda meta: "Bạn là trợ lý ảo hữu ích.",
                tools=[],
                stdio_mcp_server_commands=[["python", ["-m", "mcp_server"]]],
                # sse_mcp_server_urls=["http://localhost:8001/sse"],
                # streamable_http_mcp_server_urls=["http://localhost:8001/mcp"],
                # remote_agent_urls=[],
            )
            ```
        """
        self = cls(*args, **kwargs)
        self.tools = {}
        self.mcp_servers = []

        # Load abbreviations/terminology from file
        try:
            with open(self.terminology_file, "r", encoding="utf-8") as f:
                self.abbr = json.load(f)
        except FileNotFoundError:
            self.abbr = {}
            with open(self.terminology_file, "w", encoding="utf-8") as f:
                json.dump({}, f, ensure_ascii=False, indent=2)

        # Thêm stdio MCP servers
        for stdio_mcp_server_command in self.stdio_mcp_server_commands:
            stdio_mcp_client = None
            try:
                stdio_mcp_client = await STDIOMCPClient.create(
                    *stdio_mcp_server_command
                )
                conflict = set(self.tools) & set(stdio_mcp_client.tools)
                if conflict:
                    raise KeyError(f"❌ Tool trùng lặp: {', '.join(conflict)}")

                self.mcp_servers.append(stdio_mcp_client)
                self.tools.update(stdio_mcp_client.tools)
                logging.info(
                    f"✅ Đã thêm stdio MCP server: {stdio_mcp_server_command} với tools: {list(stdio_mcp_client.tools.keys())}"
                )
            except:
                logging.error(
                    f"❌ Thêm stdio MCP server thất bại: {stdio_mcp_server_command}\n{traceback.format_exc()}"
                )
                if stdio_mcp_client:
                    await stdio_mcp_client.close()

                raise

        # Thêm SSE MCP servers
        for sse_mcp_server_url in self.sse_mcp_server_urls:
            sse_mcp_client = None
            try:
                sse_mcp_client = await SSEMCPClient.create(sse_mcp_server_url)
                conflict = set(self.tools) & set(sse_mcp_client.tools)
                if conflict:
                    raise KeyError(f"❌ Tool trùng lặp: {', '.join(conflict)}")

                self.mcp_servers.append(sse_mcp_client)
                self.tools.update(sse_mcp_client.tools)
                logging.info(
                    f"✅ Đã thêm SSE MCP server: {sse_mcp_server_url} với tools: {list(sse_mcp_client.tools.keys())}"
                )
            except:
                logging.error(
                    f"❌ Thêm SSE MCP server thất bại: {sse_mcp_server_url}\n{traceback.format_exc()}"
                )
                if sse_mcp_client:
                    await sse_mcp_client.close()

                raise

        # Thêm streamable HTTP MCP servers
        for streamable_http_mcp_server_url in self.streamable_http_mcp_server_urls:
            streamable_http_mcp_client = None
            try:
                streamable_http_mcp_client = await StreamableHTTPMCPClient.create(
                    streamable_http_mcp_server_url
                )
                conflict = set(self.tools) & set(streamable_http_mcp_client.tools)
                if conflict:
                    raise KeyError(f"❌ Tool trùng lặp: {', '.join(conflict)}")

                self.mcp_servers.append(streamable_http_mcp_client)
                self.tools.update(streamable_http_mcp_client.tools)
                logging.info(
                    f"✅ Đã thêm Streamable HTTP MCP server: {streamable_http_mcp_server_url} với tools: {list(streamable_http_mcp_client.tools.keys())}"
                )
            except:
                logging.error(
                    f"❌ Thêm Streamable HTTP MCP server thất bại: {streamable_http_mcp_server_url}\n{traceback.format_exc()}"
                )
                if streamable_http_mcp_client:
                    await streamable_http_mcp_client.close()

                raise

        # Thêm remote agents
        try:
            self.a2a_client = await CustomA2AClient.create(
                a2a_server_urls=self.remote_agent_urls
            )
            conflict = set(self.tools) & set(self.a2a_client.tools)
            if conflict:
                raise KeyError(f"❌ Tool trùng lặp: {', '.join(conflict)}")
            self.tools.update(self.a2a_client.tools)
        except:
            logging.error(
                f"❌ Thêm remote agent thất bại: {self.remote_agent_urls}\n{traceback.format_exc()}"
            )

            raise

        return self

    def get_filtered_tools(self, effective_allowed_agents: list[str]) -> dict:
        """Lấy danh sách tool sau khi đã loại bỏ các agent không được phép truy cập trong tool call_agent.

        Args:
            effective_allowed_agents (list[str]): Danh sách các agent được phép truy cập (đã merge với default_allowed_agents).

        Returns:
            dict: Danh sách tool mới (bao gồm các tool gốc và call_agent đã lọc).
        """
        # Giữ lại tất cả các tool trừ call_agent
        filtered_tools = {
            tool_name: tool
            for tool_name, tool in self.tools.items()
            if tool_name != "call_agent"
        }

        # Thêm tool call_agent mới chỉ chứa các agent được phép
        filtered_tools.update(self.a2a_client.get_filtered_tools(effective_allowed_agents))

        return filtered_tools

    async def invoke(
        self,
        messages: list[dict],
        meta: dict[str, Any] = {},
    ) -> list[dict]:
        """Gọi LLM với danh sách messages và xử lý tool calls nếu có.

        Args:
            messages (list[dict]): Danh sách messages đầu vào.
            meta (dict[str, Any]): Meatadata (bắt buộc có key allowed_agents nếu muốn gọi agent khác)

        Returns:
            list[dict]: Danh sách messages sau khi LLM phản hồi và xử lý tool calls.
        """
        # Copy để không mutate list của caller (invoke chèn system message ở đầu và append
        # các message mới). Tránh tác dụng phụ, ví dụ /with_suggestions tái sử dụng list này.
        messages = list(messages)

        try:
            allowed_agents = meta["allowed_agents"]
            if not (
                isinstance(allowed_agents, list)
                and all(isinstance(a, str) for a in allowed_agents)
            ):
                raise ValueError
        except Exception:
            allowed_agents = []

        # Merge defaults for local use only — do NOT overwrite meta["allowed_agents"]
        # so remote agents downstream receive only the original caller-specified list,
        # not this agent's defaults.
        effective_allowed_agents = list(set(allowed_agents) | set(self.default_allowed_agents))
        meta["_effective_allowed_agents"] = effective_allowed_agents

        try:
            temperature = float(meta["temperature"])
        except Exception:
            temperature = self.temperature

        try:
            top_k = int(meta["top_k"])
        except Exception:
            top_k = self.top_k

        try:
            top_p = float(meta["top_p"])
        except Exception:
            top_p = self.top_p

        try:
            min_p = float(meta["min_p"])
        except Exception:
            min_p = self.min_p

        try:
            presence_penalty = float(meta["presence_penalty"])
        except Exception:
            presence_penalty = self.presence_penalty

        try:
            frequency_penalty = float(meta["frequency_penalty"])
        except Exception:
            frequency_penalty = self.frequency_penalty

        try:
            repetition_penalty = float(meta["repetition_penalty"])
        except Exception:
            repetition_penalty = self.repetition_penalty

        try:
            reasoning_effort = str(meta["reasoning_effort"]).strip().lower()
            if reasoning_effort not in ["", "low", "medium", "high", "xhigh", "none", "enable", "disable"]:
                raise
        except Exception:
            reasoning_effort = self.reasoning_effort

        filtered_tools = self.get_filtered_tools(effective_allowed_agents)
        tool_defines = [t.tool_define for t in filtered_tools.values()]

        params = _build_responses_params(
            model_name=self.model_name,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            min_p=min_p,
            presence_penalty=presence_penalty,
            frequency_penalty=frequency_penalty,
            repetition_penalty=repetition_penalty,
            reasoning_effort=reasoning_effort,
            tool_defines=tool_defines,
        )
        adapted_client = _adapt_openai_client(self.openai_client)
        model = init_chat_model(
            model_provider="openai",
            root_async_client=adapted_client,
            async_client=adapted_client,
            use_responses_api=True,
            output_version="responses/v1",
            **params,
        )
        if tool_defines:
            model = model.bind_tools(tool_defines)

        # Thêm system message
        system_message = self.get_system_message(meta)
        if system_message:
            messages.insert(0, {"role": "system", "content": system_message})

        # Extract OTel context from meta["otel_context"] (injected by a2a caller).
        # Only use it if valid — avoids creating a root span for normal (non-a2a) calls.
        _extracted_ctx = propagate.extract(meta.get("otel_context") or {})
        _parent_span_ctx = trace.get_current_span(_extracted_ctx).get_span_context()
        _span_ctx = _extracted_ctx if _parent_span_ctx.is_valid else None

        llm_answer = ""
        new_messages = []

        # Tracking thời gian và câu hỏi
        start_time = time.perf_counter()
        step_logs = []
        user_question = ""

        # Lấy câu hỏi từ message cuối cùng của user
        for msg in reversed(messages):
            if msg.get("role") == "user":
                user_question = msg.get("content", "")
                break

        # Gắn input/output của root span (span HTTP của FastAPI) theo semconv
        # `gen_ai.*` — backend suy ra trace input/output từ root span. Với luồng
        # a2a (bị instrumentor exclude), current span không recording -> bỏ qua.
        _root_span = trace.get_current_span()
        if _root_span.is_recording() and "gen_ai.input.messages" not in _root_span.attributes:
            _root_span.set_attribute(
                "gen_ai.input.messages",
                json.dumps(
                    {"messages": [{"role": "user", "content": user_question}]},
                    ensure_ascii=False,
                ),
            )
            set_request_attributes(_root_span, meta)

        while True:
            step_start = time.perf_counter()

            # Cập nhật gợi ý từ viết tắt vào system message (mỗi vòng vì tool result có thể chứa thêm thuật ngữ)
            if messages and messages[0]["role"] == "system" and self.abbr:
                base_system = self.get_system_message(meta)
                abbr_hint = _build_abbr_hint(_find_matched_abbr(messages, self.abbr))
                messages[0]["content"] = base_system + abbr_hint

            reasoning_content = ""
            message = {}
            tool_calls = []

            with _tracer.start_as_current_span("generate-response", context=_span_ctx) as _span:
                _span.set_attribute("gen_ai.operation.name", "chat")
                _span.set_attribute("gen_ai.request.model", self.model_name)
                _span.set_attribute("gen_ai.provider.name", "openai")
                _span.set_attribute("openai.api_base", str(self.openai_client.base_url))
                _set_genai_request_params(
                    _span,
                    temperature=temperature,
                    top_p=top_p,
                    top_k=top_k,
                    min_p=min_p,
                    presence_penalty=presence_penalty,
                    frequency_penalty=frequency_penalty,
                    repetition_penalty=repetition_penalty,
                    reasoning_effort=reasoning_effort,
                )
                _span.set_attribute("is_streaming", self.stream)
                _span.set_attribute("gen_ai.tool.definitions", json.dumps(
                    [t.tool_define for t in filtered_tools.values()], ensure_ascii=False
                ))
                _span.set_attribute("gen_ai.input.messages", json.dumps(
                    to_jsonable(messages), ensure_ascii=False
                ))
                _span.set_attribute("input.input_message", user_question)
                _span.set_attribute("meta", json.dumps(to_jsonable(meta), ensure_ascii=False))
                set_request_attributes(_span, meta)

                if self.stream:
                    # Gọi đến LLM (stream)
                    t0 = time.perf_counter()
                    t0_wall = time.time()
                    try:
                        stream = model.astream(to_jsonable(messages))
                        reasoning_content, message, first_response_time, end_response_time, stream_meta = (
                            await process_responses_stream(
                                stream,
                                postprocess_func=self.postprocess_func,
                                print_output=False,
                            )
                        )
                    except APIStatusError as e:
                        if _is_context_length_error(e):
                            raise ContextLengthExceededError() from e
                        raise

                    tool_calls = message["tool_calls"]
                    finish_reason = stream_meta["finish_reason"]

                    _span.set_attribute("response.id", stream_meta["response_id"])
                    _span.set_attribute("gen_ai.response.model", stream_meta["model"])
                    _span.set_attribute("response.finish_reason", stream_meta["finish_reason"])
                    _span.set_attribute("response.reasoning", reasoning_content or "")
                    _set_genai_usage(
                        _span,
                        input_tokens=stream_meta["input_tokens"],
                        output_tokens=stream_meta["output_tokens"],
                        total_tokens=stream_meta["total_tokens"],
                    )
                    _span.set_attribute("gen_ai.output.messages", _genai_output_messages_json(message))
                    # Thời điểm model bắt đầu sinh token đầu (TTFT)
                    if first_response_time is not None:
                        _span.set_attribute(
                            "gen_ai.response.first_token_time",
                            datetime.fromtimestamp(
                                t0_wall + (first_response_time - t0), tz=timezone.utc
                            ).isoformat(),
                        )
                else:
                    # Gọi đến LLM (non-stream)
                    t0 = time.perf_counter()
                    try:
                        response = await model.ainvoke(to_jsonable(messages))
                    except APIStatusError as e:
                        if _is_context_length_error(e):
                            raise ContextLengthExceededError() from e
                        raise
                    first_response_time = end_response_time = time.perf_counter()

                    reasoning_content, content, tool_calls = responses_to_message(
                        response, self.postprocess_func
                    )
                    message = {
                        "role": "assistant",
                        "content": content,
                        "tool_calls": tool_calls,
                    }

                    finish_reason = finish_reason_from_response(response, bool(tool_calls))
                    response_metadata = response.response_metadata or {}

                    _span.set_attribute("response.id", response.id or "")
                    _span.set_attribute("gen_ai.response.model", response_metadata.get("model_name") or response_metadata.get("model") or "")
                    _span.set_attribute("response.finish_reason", finish_reason)
                    _span.set_attribute("response.reasoning", reasoning_content or "")
                    if response.usage_metadata:
                        _set_genai_usage(
                            _span,
                            input_tokens=response.usage_metadata.get("input_tokens") or 0,
                            output_tokens=response.usage_metadata.get("output_tokens") or 0,
                            total_tokens=response.usage_metadata.get("total_tokens") or 0,
                        )
                    _span.set_attribute("gen_ai.output.messages", _genai_output_messages_json(message))
            # finish_reason == "length": LLM bị cắt giữa chừng vì chạm trần context window.
            # Agent không set max_tokens nên đây luôn là do hết context (input + phần sinh > context),
            # đúng cho cả khi content rỗng (bị cắt lúc "thinking") lẫn khi đang sinh câu trả lời.
            if finish_reason == "length":
                raise ContextLengthExceededError()

            # Thêm reasoning và content
            if reasoning_content is not None and reasoning_content.strip():
                messages.append(
                    {**message, "content": f"<think>\n{reasoning_content}\n</think>\n\n{message['content']}"}
                )
            else:
                messages.append(message)
            new_messages.append(message)

            # Log phản hồi từ LLM
            # Stream chỉ có tool call không sinh text delta thì không có TTFT —
            # dùng thời điểm kết thúc stream thay cho log.
            _ttft = first_response_time if first_response_time is not None else end_response_time
            llm_time = time.perf_counter() - step_start
            step_logs.append(f"Phản hồi từ LLM: {llm_time:.4f}s")

            # Log LLM Call
            llm_logger.debug(
                f"\n\tBắt đầu phản hồi: {_ttft-t0:.4f}s"
                f"\n\tTổng thời gian: {end_response_time-t0:.4f}s"
                f"\n\tTemperature: {temperature}"
                f"\n\tReasoning effort: {reasoning_effort}"
                f"\n\tMetadata: {meta}"
                f"\n\tTools: {json.dumps(to_jsonable([t.tool_define for t in filtered_tools.values()]), ensure_ascii=False)}"
                f"\n\tMessages: {json.dumps(to_jsonable(messages), ensure_ascii=False)}"
            )

            # Verify lại kết quả từ LLM (nếu có)
            if not tool_calls:
                if self.stream:
                    break  # Có dùng stream -> không có bước verify

                if not self.verify_prompt:
                    break  # Nếu không có bước verify -> break

                message_content = messages[-1]["content"]
                if not llm_answer:
                    llm_answer = message_content
                    messages[-1] = {
                        "role": "system",
                        "content": self.verify_prompt.format(answer=llm_answer),
                    }
                    continue
                else:
                    if (
                        message_content.strip().strip(".").lower()
                        == "câu trả lời chính xác"
                    ):
                        messages[-1]["content"] = llm_answer

                        break
                    elif message_content.strip().startswith("Câu trả lời đã sửa lại:"):
                        new_llm_answer = message_content.strip()[
                            len("Câu trả lời đã sửa lại:") :
                        ].strip()

                        # Nếu câu trả lời mới y hệt câu trả lời cũ:
                        if new_llm_answer == llm_answer:
                            messages[-1] = {
                                "role": "assistant",
                                "content": llm_answer,
                                "tool_calls": [],
                            }
                            break

                        # Nếu câu trả lời được sửa lại:
                        llm_answer = new_llm_answer
                        messages[-1] = {
                            "role": "system",
                            "content": self.verify_prompt.format(answer=llm_answer),
                        }

                        continue
                    else:
                        messages[-1] = {
                            "role": "system",
                            "content": "Hãy trả lời đúng định dạng",
                        }

                        continue

            # Xử lý tool calls
            # Các tool trong cùng một lượt phản hồi của LLM là độc lập với nhau
            # (LLM chưa thấy kết quả của tool nào cho đến khi tất cả trả về), nên
            # chạy chúng song song. Phần hậu xử lý (append message, kiểm tra
            # is_final_answer) vẫn chạy tuần tự theo đúng thứ tự tool_calls.
            async def _execute_tool_call(tool_call):
                tool_start = time.perf_counter()

                # Gọi tool
                # Workaround for vllm bug: sometimes generates tool names with extra suffix, e.g. "get_delivery_info<|channel|>commentary"
                name = tool_call.function.name.split("<|")[0]
                args = None
                try:
                    args = json.loads(tool_call.function.arguments)
                except:
                    content = f"Argument không hợp lệ: {tool_call.function.arguments}"
                else:
                    if name in filtered_tools:
                        # Span cho từng tool call (Langfuse: observation type TOOL),
                        # là sibling của generation requesting nó — cùng parent qua
                        # context=_span_ctx (trong luồng a2a current context rỗng,
                        # không truyền explicit thì span thành root trace mồ côi).
                        # Riêng call_agent không bọc span ở đây — a2a_client đã tự
                        # tạo span type AGENT cho nó.
                        if name == "call_agent":
                            try:
                                result = await filtered_tools[name](args, meta=meta)
                                content = str(result)
                            except Exception:
                                content = f"Đã xảy ra lỗi khi gọi tool"
                        else:
                            with _tracer.start_as_current_span(
                                f"call-tool {name}",
                                context=_span_ctx,
                            ) as _tool_span:
                                _tool_span.set_attribute("gen_ai.operation.name", "execute_tool")
                                _tool_span.set_attribute("gen_ai.tool.name", name)
                                _tool_span.set_attribute(
                                    "gen_ai.tool.call.arguments",
                                    json.dumps(args, ensure_ascii=False) if args is not None else tool_call.function.arguments,
                                )
                                set_request_attributes(_tool_span, meta)
                                try:
                                    result = await filtered_tools[name](args, meta=meta)
                                    content = str(result)
                                except Exception:
                                    content = f"Đã xảy ra lỗi khi gọi tool"
                                    _tool_span.set_attribute("gen_ai.tool.call.result", content)
                                    _tool_span.set_status(
                                        trace.Status(trace.StatusCode.ERROR, "Tool execution failed")
                                    )
                                else:
                                    _tool_span.set_attribute("gen_ai.tool.call.result", content)
                    else:
                        content = f"Tool {name} không tồn tại"

                # Parse nội dung tool (JSON) đúng 1 lần để xử lý 2 trường hợp:
                #   1. {"result": [...]}: MCP server bọc giá trị trả về dạng list thành
                #      {"result": [...]} để client nhận về 1 TextContent duy nhất (thay vì
                #      mỗi phần tử 1 TextContent). Mở bọc và serialize lại thành JSON string.
                #   2. {"result": ..., "additional_data": [...]}: tách additional_data
                #      (dữ liệu hiển thị cho người dùng / UI mà LLM không cần biết) ra khỏi
                #      nội dung. LLM chỉ thấy phần "result"; "additional_data" được đính kèm
                #      vào tool message trong new_messages để UI / agent phía trên (qua A2A) dùng.
                # Nếu không đúng định dạng -> giữ nguyên content như cũ.
                additional_data = None
                try:
                    parsed = json.loads(content)
                    if isinstance(parsed, dict):
                        keys = set(parsed.keys())
                        if keys == {"result", "additional_data"}:
                            result_content = parsed["result"]
                            content = (
                                result_content
                                if isinstance(result_content, str)
                                else json.dumps(
                                    result_content, ensure_ascii=False, indent=2
                                )
                            )
                            additional_data = parsed["additional_data"]
                        elif keys == {"result"}:
                            content = json.dumps(
                                parsed["result"], ensure_ascii=False, indent=2
                            )
                except Exception:
                    pass

                tool_time = time.perf_counter() - tool_start
                args_str = (
                    json.dumps(args, ensure_ascii=False)
                    if args is not None
                    else tool_call.function.arguments
                )
                return name, args, content, additional_data, tool_time, args_str

            # Chạy song song tất cả tool calls
            tool_results = await asyncio.gather(
                *(_execute_tool_call(tool_call) for tool_call in tool_calls)
            )

            # Hậu xử lý tuần tự theo đúng thứ tự tool_calls
            stop = False
            for tool_call, (
                name,
                args,
                content,
                additional_data,
                tool_time,
                args_str,
            ) in zip(tool_calls, tool_results):
                tool_message = {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": content,
                }
                messages.append(tool_message)

                # new_messages giữ thêm additional_data (nếu có) để UI / agent phía trên dùng.
                # messages (gửi cho LLM) thì không chứa additional_data.
                new_tool_message = dict(tool_message)
                if additional_data is not None:
                    new_tool_message["additional_data"] = additional_data
                new_messages.append(new_tool_message)

                # Log tool call
                step_logs.append(
                    f'Gọi tool "{name}" với tham số {args_str}: {tool_time:.4f}s'
                )

                # Nếu gọi đến remote agent và is_final_answer=True => trả trực tiếp kết quả cho người dùng
                if (
                    name == "call_agent"
                    and args is not None
                    and "is_final_answer" in args
                    and args["is_final_answer"]
                ):
                    # Tool message (lịch sử cho LLM) vẫn giữ announcement ở đầu để các lượt
                    # chat sau LLM biết nội dung đã được hiển thị cho người dùng. Nhưng câu trả
                    # lời forward thẳng cho người dùng thì bỏ announcement (thông báo nội bộ).
                    forwarded_content = content
                    prefix = self.a2a_client.build_announcement_prefix(additional_data)
                    if prefix and forwarded_content.startswith(prefix):
                        forwarded_content = forwarded_content[len(prefix):]

                    new_messages.append(
                        {
                            "role": "assistant",
                            "content": forwarded_content,
                            "tool_calls": [],
                        }
                    )

                    messages.append(
                        {
                            "role": "assistant",
                            "content": forwarded_content,
                            "tool_calls": [],
                        }
                    )

                    llm_logger.debug(
                        f"\n\tForward trực tiếp kết quả từ remote agent cho người dùng."
                        f"\n\tMessages: {json.dumps(to_jsonable(messages), ensure_ascii=False)}"
                    )

                    step_logs.append(
                        f"Forward trực tiếp kết quả từ remote agent cho người dùng."
                    )
                    stop = True
                    break
            if stop:
                break

        # Log tổng hợp trên 1 dòng
        total_time = time.perf_counter() - start_time
        steps_detail = "\n\t".join(step_logs)
        llm_logger.info(
            f"Câu hỏi: {user_question} | Tổng thời gian: {total_time:.4f}s\n\t{steps_detail}"
        )

        # Output của root span = câu trả lời của assistant. Chỉ set 1 lần:
        # luồng /with_suggestions gọi invoke() 2 lần trên cùng root span, giữ
        # output là câu trả lời chính.
        if _root_span.is_recording() and "gen_ai.output.messages" not in _root_span.attributes:
            final_answer = ""
            for msg in reversed(new_messages):
                if msg.get("role") == "assistant":
                    final_answer = msg.get("content") or ""
                    break
            _root_span.set_attribute(
                "gen_ai.output.messages",
                json.dumps(
                    {"messages": [{"role": "assistant", "content": final_answer}]},
                    ensure_ascii=False,
                ),
            )

        return to_jsonable(new_messages)

    async def close(self):
        for mcp_server in self.mcp_servers:
            await mcp_server.close()

    def get_remote_agent_instance(self, agent_card: AgentCard):
        class CustomAgentExecutor(AgentExecutor):
            def __init__(self, agent: "Agent"):
                self.agent = agent

            async def execute(
                self,
                context: RequestContext,
                event_queue: EventQueue,
            ) -> None:
                try:
                    full_text = ""
                    additional_data = []
                    task_id = context.task_id or uuid.uuid4().hex
                    context_id = context.context_id or uuid.uuid4().hex

                    async for chunk_str in self.agent.stream_invoke(
                        messages=[
                            {"role": "user", "content": context.get_user_input()}
                        ],
                        meta=context.metadata,
                    ):
                        if not chunk_str.startswith("data: "):
                            continue
                        data_body = chunk_str[6:].strip()
                        if not data_body or data_body == "[DONE]":
                            continue

                        try:
                            payload = json.loads(data_body)
                            chunk_type = payload.get("type")
                            if chunk_type == "token":
                                content_token = payload.get("content", "")
                                if content_token:
                                    full_text += content_token
                                    status_update = TaskStatusUpdateEvent(
                                        task_id=task_id,
                                        context_id=context_id,
                                        final=False,
                                        status=TaskStatus(
                                            state=TaskState.working,
                                            message=new_agent_text_message(content_token),
                                        ),
                                    )
                                    await event_queue.enqueue_event(status_update)
                            elif chunk_type == "done":
                                new_msgs = payload.get("new_messages", [])
                                for m in new_msgs:
                                    if isinstance(m, dict) and m.get("additional_data"):
                                        additional_data.extend(m["additional_data"])
                        except Exception:
                            pass

                    if not full_text:
                        await event_queue.enqueue_event(
                            new_agent_text_message("Tôi không tìm thấy nội dung này trong kho tri thức của tôi. Vui lòng đặt câu hỏi khác!")
                        )
                    elif additional_data:
                        await event_queue.enqueue_event(
                            new_agent_text_message(
                                json.dumps(
                                    {
                                        "result": full_text,
                                        "additional_data": additional_data,
                                    },
                                    ensure_ascii=False,
                                )
                            )
                        )
                    else:
                        await event_queue.enqueue_event(
                            new_agent_text_message(full_text)
                        )
                except ContextLengthExceededError:
                    await event_queue.enqueue_event(
                        new_agent_text_message("Tôi không tìm thấy nội dung này trong kho tri thức của tôi. Vui lòng đặt câu hỏi khác!")
                    )
                except Exception as e:
                    logging.error(traceback.format_exc())
                    await event_queue.enqueue_event(
                        new_agent_text_message("Đã có lỗi xảy ra.")
                    )

            async def cancel(
                self, context: RequestContext, event_queue: EventQueue
            ) -> None:
                """Hiện tại chưa hỗ trợ cancel request."""
                raise Exception("cancel not supported")

        request_handler = DefaultRequestHandler(
            agent_executor=CustomAgentExecutor(self),
            task_store=InMemoryTaskStore(),
        )

        server = A2AStarletteApplication(
            agent_card=agent_card,
            http_handler=request_handler,
        )

        return server.build()

    async def stream_invoke(self, messages: list[dict], meta: dict[str, Any] = None):
        """Async generator stream từng token, suy luận, tool execution và kết quả của Agent dưới dạng SSE."""
        if meta is None:
            meta = {}

        messages = [dict(m) for m in messages]

        temperature = meta.get("temperature", self.temperature)
        top_k = meta.get("top_k", self.top_k)
        top_p = meta.get("top_p", self.top_p)
        min_p = meta.get("min_p", self.min_p)
        presence_penalty = meta.get("presence_penalty", self.presence_penalty)
        frequency_penalty = meta.get("frequency_penalty", self.frequency_penalty)
        repetition_penalty = meta.get("repetition_penalty", self.repetition_penalty)
        reasoning_effort = meta.get("reasoning_effort", self.reasoning_effort)

        effective_allowed_agents = list(set(self.default_allowed_agents) | set(
            meta.get("allowed_agents", [])
        ))
        meta["_effective_allowed_agents"] = effective_allowed_agents
        filtered_tools = self.get_filtered_tools(effective_allowed_agents)
        tool_defines = [t.tool_define for t in filtered_tools.values()]

        params = _build_responses_params(
            model_name=self.model_name,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            min_p=min_p,
            presence_penalty=presence_penalty,
            frequency_penalty=frequency_penalty,
            repetition_penalty=repetition_penalty,
            reasoning_effort=reasoning_effort,
            tool_defines=tool_defines,
        )
        adapted_client = _adapt_openai_client(self.openai_client)
        model = init_chat_model(
            model_provider="openai",
            root_async_client=adapted_client,
            async_client=adapted_client,
            use_responses_api=True,
            output_version="responses/v1",
            **params,
        )
        if tool_defines:
            model = model.bind_tools(tool_defines)

        system_message = self.get_system_message(meta)
        if system_message:
            messages.insert(0, {"role": "system", "content": system_message})

        # Extract OTel context from meta["otel_context"] (injected by a2a caller).
        # Only use it if valid — avoids creating a root span for normal (non-a2a) calls.
        _extracted_ctx = propagate.extract(meta.get("otel_context") or {})
        _parent_span_ctx = trace.get_current_span(_extracted_ctx).get_span_context()
        _span_ctx = _extracted_ctx if _parent_span_ctx.is_valid else None

        # Lấy câu hỏi từ message cuối cùng của user
        user_question = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                user_question = msg.get("content", "")
                break

        # Gắn input/output của root span (span HTTP của FastAPI) theo semconv
        # `gen_ai.*` — backend suy ra trace input/output từ root span. Với luồng
        # a2a (bị instrumentor exclude), current span không recording -> bỏ qua.
        _root_span = trace.get_current_span()
        if _root_span.is_recording() and "gen_ai.input.messages" not in _root_span.attributes:
            _root_span.set_attribute(
                "gen_ai.input.messages",
                json.dumps(
                    {"messages": [{"role": "user", "content": user_question}]},
                    ensure_ascii=False,
                ),
            )
            set_request_attributes(_root_span, meta)

        new_messages = []

        while True:
            if messages and messages[0]["role"] == "system" and self.abbr:
                base_system = self.get_system_message(meta)
                abbr_hint = _build_abbr_hint(_find_matched_abbr(messages, self.abbr))
                messages[0]["content"] = base_system + abbr_hint

            reasoning_content = ""
            message_content = ""
            response_id = ""
            response_model = ""

            with _tracer.start_as_current_span("generate-response", context=_span_ctx) as _span:
                _span.set_attribute("gen_ai.operation.name", "chat")
                _span.set_attribute("gen_ai.request.model", self.model_name)
                _span.set_attribute("gen_ai.provider.name", "openai")
                _span.set_attribute("openai.api_base", str(self.openai_client.base_url))
                _set_genai_request_params(
                    _span,
                    temperature=temperature,
                    top_p=top_p,
                    top_k=top_k,
                    min_p=min_p,
                    presence_penalty=presence_penalty,
                    frequency_penalty=frequency_penalty,
                    repetition_penalty=repetition_penalty,
                    reasoning_effort=reasoning_effort,
                )
                _span.set_attribute("is_streaming", True)
                _span.set_attribute("gen_ai.tool.definitions", json.dumps(
                    [t.tool_define for t in filtered_tools.values()], ensure_ascii=False
                ))
                _span.set_attribute("gen_ai.input.messages", json.dumps(
                    to_jsonable(messages), ensure_ascii=False
                ))
                _span.set_attribute("input.input_message", user_question)
                _span.set_attribute("meta", json.dumps(to_jsonable(meta), ensure_ascii=False))
                set_request_attributes(_span, meta)

                # Thời điểm model bắt đầu sinh phản hồi đầu (TTFT)
                first_response_wall = None
                final_response: AIMessageChunk | None = None

                try:
                    async for chunk in model.astream(to_jsonable(messages)):
                        text_delta = chunk.text
                        reasoning_delta = "".join(
                            str(block["reasoning"])
                            for block in chunk.content_blocks
                            if block.get("type") == "reasoning" and block.get("reasoning")
                        )
                        if (
                            reasoning_delta or text_delta or chunk.tool_call_chunks or chunk.tool_calls
                        ) and first_response_wall is None:
                            first_response_wall = time.time()
                        if text_delta:
                            message_content += text_delta
                            yield f"data: {json.dumps({'type': 'token', 'content': text_delta}, ensure_ascii=False)}\n\n"
                        if reasoning_delta:
                            reasoning_content += reasoning_delta
                            yield f"data: {json.dumps({'type': 'reasoning', 'content': reasoning_delta}, ensure_ascii=False)}\n\n"
                        final_response = chunk if final_response is None else final_response + chunk
                except APIStatusError as e:
                    if _is_context_length_error(e):
                        _span.set_status(
                            trace.Status(trace.StatusCode.ERROR, "Context length exceeded")
                        )
                        yield f"data: {json.dumps({'type': 'error', 'detail': 'Context length exceeded'}, ensure_ascii=False)}\n\n"
                        return
                    raise

                _, _, tool_calls = responses_to_message(final_response, self.postprocess_func)
                finish_reason = finish_reason_from_response(final_response, bool(tool_calls))
                postprocessed_content = self.postprocess_func(message_content)

                message = {
                    "role": "assistant",
                    "content": postprocessed_content.strip(),
                    "tool_calls": tool_calls,
                }

                if final_response is not None:
                    response_metadata = final_response.response_metadata or {}
                    response_id = str(final_response.id or response_metadata.get("id") or "")
                    response_model = str(response_metadata.get("model_name") or response_metadata.get("model") or "")
                    if final_response.usage_metadata:
                        _set_genai_usage(
                            _span,
                            input_tokens=final_response.usage_metadata.get("input_tokens") or 0,
                            output_tokens=final_response.usage_metadata.get("output_tokens") or 0,
                            total_tokens=final_response.usage_metadata.get("total_tokens") or 0,
                        )
                _span.set_attribute("response.id", response_id)
                _span.set_attribute("gen_ai.response.model", response_model)
                _span.set_attribute("response.finish_reason", finish_reason)
                _span.set_attribute("response.reasoning", reasoning_content or "")
                _span.set_attribute("gen_ai.output.messages", _genai_output_messages_json(message))
                if first_response_wall is not None:
                    _span.set_attribute(
                        "gen_ai.response.first_token_time",
                        datetime.fromtimestamp(first_response_wall, tz=timezone.utc).isoformat(),
                    )

            if finish_reason == "length":
                yield f"data: {json.dumps({'type': 'error', 'detail': 'Context length exceeded'}, ensure_ascii=False)}\n\n"
                return

            if reasoning_content and reasoning_content.strip():
                messages.append(
                    {**message, "content": f"<think>\n{reasoning_content}\n</think>\n\n{message['content']}"}
                )
            else:
                messages.append(message)
            new_messages.append(message)

            if not tool_calls:
                break

            yield f"data: {json.dumps({'type': 'tool_start', 'tools': [t.function.name.split('<|')[0] for t in tool_calls]}, ensure_ascii=False)}\n\n"

            token_queue = asyncio.Queue()

            def _on_chunk(chunk_text: str):
                token_queue.put_nowait(chunk_text)

            meta_with_stream = {**meta, "_on_chunk": _on_chunk}

            async def _execute_tool_call(tool_call):
                tool_start = time.perf_counter()
                name = tool_call.function.name.split("<|")[0]
                args = None
                try:
                    args = json.loads(tool_call.function.arguments)
                except Exception:
                    content = f"Argument không hợp lệ: {tool_call.function.arguments}"
                else:
                    if name in filtered_tools:
                        # Span cho từng tool call (Langfuse: observation type TOOL),
                        # là sibling của generate-response — cùng parent qua
                        # context=_span_ctx (trong luồng a2a current context rỗng,
                        # không truyền explicit thì span thành root trace mồ côi).
                        # Riêng call_agent không bọc span ở đây — a2a_client đã tự
                        # tạo span type AGENT cho nó.
                        if name == "call_agent":
                            try:
                                result = await filtered_tools[name](args, meta=meta_with_stream)
                                content = str(result)
                            except Exception:
                                content = f"Đã xảy ra lỗi khi gọi tool"
                        else:
                            with _tracer.start_as_current_span(
                                f"call-tool {name}",
                                context=_span_ctx,
                            ) as _tool_span:
                                _tool_span.set_attribute("gen_ai.operation.name", "execute_tool")
                                _tool_span.set_attribute("gen_ai.tool.name", name)
                                _tool_span.set_attribute(
                                    "gen_ai.tool.call.arguments",
                                    json.dumps(args, ensure_ascii=False) if args is not None else tool_call.function.arguments,
                                )
                                set_request_attributes(_tool_span, meta)
                                try:
                                    result = await filtered_tools[name](args, meta=meta_with_stream)
                                    content = str(result)
                                except Exception:
                                    content = f"Đã xảy ra lỗi khi gọi tool"
                                    _tool_span.set_attribute("gen_ai.tool.call.result", content)
                                    _tool_span.set_status(
                                        trace.Status(trace.StatusCode.ERROR, "Tool execution failed")
                                    )
                                else:
                                    _tool_span.set_attribute("gen_ai.tool.call.result", content)
                    else:
                        content = f"Tool {name} không tồn tại"

                additional_data = None
                try:
                    parsed = json.loads(content)
                    if isinstance(parsed, dict):
                        keys = set(parsed.keys())
                        if keys == {"result", "additional_data"}:
                            result_content = parsed["result"]
                            content = (
                                result_content
                                if isinstance(result_content, str)
                                else json.dumps(
                                    result_content, ensure_ascii=False, indent=2
                                )
                            )
                            additional_data = parsed["additional_data"]
                        elif keys == {"result"}:
                            content = json.dumps(
                                parsed["result"], ensure_ascii=False, indent=2
                            )
                except Exception:
                    pass

                tool_time = time.perf_counter() - tool_start
                return name, args, content, additional_data

            async def _run_all_tools():
                return await asyncio.gather(
                    *(_execute_tool_call(tool_call) for tool_call in tool_calls)
                )

            tool_task = asyncio.create_task(_run_all_tools())

            while not tool_task.done():
                try:
                    chunk = await asyncio.wait_for(token_queue.get(), timeout=0.05)
                    yield f"data: {json.dumps({'type': 'token', 'content': chunk}, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    pass

            while not token_queue.empty():
                chunk = token_queue.get_nowait()
                yield f"data: {json.dumps({'type': 'token', 'content': chunk}, ensure_ascii=False)}\n\n"

            tool_results = await tool_task

            stop = False
            for tool_call, (name, args, content, additional_data) in zip(tool_calls, tool_results):
                tool_message = {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": content,
                }
                messages.append(tool_message)

                new_tool_message = dict(tool_message)
                if additional_data is not None:
                    new_tool_message["additional_data"] = additional_data
                new_messages.append(new_tool_message)

                yield f"data: {json.dumps({'type': 'tool_result', 'name': name, 'result': content}, ensure_ascii=False)}\n\n"

                if (
                    name == "call_agent"
                    and args is not None
                    and "is_final_answer" in args
                    and args["is_final_answer"]
                ):
                    forwarded_content = content
                    prefix = self.a2a_client.build_announcement_prefix(additional_data)
                    if prefix and forwarded_content.startswith(prefix):
                        forwarded_content = forwarded_content[len(prefix):]

                    new_messages.append(
                        {
                            "role": "assistant",
                            "content": forwarded_content,
                            "tool_calls": [],
                        }
                    )
                    messages.append(
                        {
                            "role": "assistant",
                            "content": forwarded_content,
                            "tool_calls": [],
                        }
                    )
                    stop = True
                    break

            if stop:
                break

        # Output của root span = câu trả lời của assistant. Chỉ set 1 lần.
        if _root_span.is_recording() and "gen_ai.output.messages" not in _root_span.attributes:
            final_answer = ""
            for msg in reversed(new_messages):
                if msg.get("role") == "assistant":
                    final_answer = msg.get("content") or ""
                    break
            _root_span.set_attribute(
                "gen_ai.output.messages",
                json.dumps(
                    {"messages": [{"role": "assistant", "content": final_answer}]},
                    ensure_ascii=False,
                ),
            )

        yield f"data: {json.dumps({'type': 'done', 'new_messages': to_jsonable(new_messages)}, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    def get_chat_server_instance(self) -> FastAPI:
        class MessagesModel(BaseModel):
            messages: list[dict]
            meta: dict[str, Any] = {}

        app = FastAPI(title="Chat Agent Server")

        # Cuộc hội thoại quá dài -> trả về 413 cho client.
        _too_long_detail = "Cuộc hội thoại quá dài, xin vui lòng bắt đầu một cuộc hội thoại mới"

        @app.post("/")
        async def invoke_endpoint(body: MessagesModel):
            try:
                return await self.invoke(messages=body.messages, meta=body.meta)
            except ContextLengthExceededError:
                raise HTTPException(status_code=413, detail=_too_long_detail)

        @app.post("/stream")
        @app.post("/stream/")
        async def stream_endpoint(body: MessagesModel):
            # Đăng ký cả `/stream/` (trailing slash): client gõ nhầm URL dạng
            # `/chat/stream/` sẽ bị FastAPI trả 307 redirect. Span HTTP 307 chết
            # trước handler nên không có `gen_ai.input.messages` — collector chỉ
            # map observation input/output khi attr này tồn tại → Langfuse sinh
            # 1 trace rỗng riêng cho mỗi lần redirect, cùng thời điểm với trace
            # thật. Nhận trực tiếp cả hai dạng URL để loại 307 từ gốc.
            return StreamingResponse(
                self.stream_invoke(messages=body.messages, meta=body.meta),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

        @app.post("/with_suggestions")
        async def invoke_with_suggestions(body: MessagesModel):
            try:
                new_messages = await self.invoke(messages=body.messages, meta=body.meta)
            except ContextLengthExceededError:
                raise HTTPException(status_code=413, detail=_too_long_detail)

            suggestion_prompt = (
                body.messages
                + new_messages
                + [
                    {
                        "role": "user",
                        "content": (
                            "Hãy tạo ra 5 câu hỏi gợi ý mà người dùng có thể hỏi tiếp mà bạn có thể trả lời được.\n"
                            "Câu hỏi phải ở dạng người dùng hỏi: ví dụ 'Thời tiết hôm nay như thế nào?' thay vì 'Bạn muốn biết thời tiết hôm nay không?'\n"
                            "Trả về mỗi câu hỏi trên 1 dòng.\n"
                            "Không giải thích gì thêm."
                        ),
                    }
                ]
            )

            # Nếu phần gợi ý làm tràn context thì vẫn trả câu trả lời chính (không có gợi ý)
            # thay vì báo lỗi 413 và vứt bỏ câu trả lời đã sinh thành công.
            try:
                suggestion_result = await self.invoke(
                    messages=suggestion_prompt, meta=body.meta
                )
                suggestion_text = suggestion_result[-1]["content"]
                suggestions = [
                    line.strip() for line in suggestion_text.split("\n") if line.strip()
                ]
            except ContextLengthExceededError:
                suggestions = []

            return {"new_messages": new_messages, "suggestions": suggestions}

        return app
