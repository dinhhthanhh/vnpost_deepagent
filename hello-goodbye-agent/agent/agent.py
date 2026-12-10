"""Lớp điều phối trung tâm `Agent` kết nối đồ thị LangGraph, model LangChain, MCP và A2A."""

import json
import logging
import time
import traceback
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Any

from a2a.types import AgentCard
from fastapi import FastAPI
from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from openai import AsyncOpenAI
from opentelemetry import trace

from .a2a_client import CustomA2AClient
from .graph import AgentContext, AgentState, DEFAULT_RECURSION_LIMIT, build_agent_graph
from .mcp_client import create_mcp_client, load_mcp_servers_config
from .model import (
    ContextLengthExceededError,
    RequestOptions,
    adapt_openai_client,
    build_chat_model,
    parse_request_options,
)
from .servers import build_a2a_app, build_chat_app
from .tool import Tool
from .utils import (
    _set_genai_request_params,
    _set_genai_usage,
    extract_parent_span_context,
    load_terminology,
    messages_from_dicts,
    messages_to_dicts,
    set_root_span_input,
    set_root_span_output,
    to_jsonable,
)

__all__ = [
    "Agent",
    "ContextLengthExceededError",
    "_set_genai_request_params",
    "_set_genai_usage",
]

llm_logger = logging.getLogger("LLM")
_tracer = trace.get_tracer(__name__)


def _register_initial_tools(tools: Mapping[str, Any] | Sequence[Any] | None) -> dict[str, Tool]:
    """Chuẩn hóa danh sách tool truyền vào constructor thành map theo tên và chặn trùng lặp."""
    registry: dict[str, Tool] = {}
    items = tools.values() if isinstance(tools, Mapping) else (tools or ())
    for item in items:
        tool_item = item if isinstance(item, Tool) else Tool.from_function(item)
        if tool_item.tool_name in registry:
            raise KeyError(f"❌ Tool trùng lặp: {tool_item.tool_name}")
        registry[tool_item.tool_name] = tool_item
    return registry


def _format_sse(payload: dict[str, Any]) -> str:
    """Đóng gói một payload dict thành thông điệp Server-Sent Events."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class Agent:
    """Điều phối hội thoại LLM kết hợp công cụ Python cục bộ, MCP server và remote agent A2A.

    Cả `invoke` (trả JSON danh sách message mới) và `stream_invoke` (phát SSE theo thời gian
    thực) đều chạy trên cùng một đồ thị `StateGraph` (`AnyMessage` + `add_messages`).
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
        tools: Mapping[str, Any] | Sequence[Any] | None = None,
        postprocess_func: Callable[[str], str] = lambda text: text,
        mcp_config_file: str | None = None,
        remote_agent_urls: Sequence[str] | None = None,
        default_allowed_agents: Sequence[str] | None = None,
        terminology_file: str = "terminology.json",
        recursion_limit: int = DEFAULT_RECURSION_LIMIT,
    ) -> None:
        if isinstance(recursion_limit, bool) or recursion_limit < 2:
            raise ValueError("recursion_limit phải là số nguyên lớn hơn hoặc bằng 2.")

        self.openai_client = openai_client
        self._adapted_client = adapt_openai_client(openai_client)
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
        self.tools = _register_initial_tools(tools)
        self.postprocess_func = postprocess_func
        self.mcp_config_file = mcp_config_file
        self.remote_agent_urls = list(remote_agent_urls or ())
        self.default_allowed_agents = list(default_allowed_agents or ())
        self.terminology_file = terminology_file
        self.recursion_limit = recursion_limit
        self.mcp_servers: list[Any] = []
        self.abbr: dict[str, str] = {}
        self.a2a_client: CustomA2AClient | None = None
        self.graph = build_agent_graph()

    @classmethod
    async def create(cls, *args: Any, **kwargs: Any) -> "Agent":
        """Khởi tạo `Agent` cùng bảng thuật ngữ, các MCP server từ `.mcp.json` và remote A2A."""
        instance = cls(*args, **kwargs)
        instance.abbr = load_terminology(instance.terminology_file)

        try:
            if instance.mcp_config_file:
                for spec in load_mcp_servers_config(instance.mcp_config_file):
                    if spec.disabled:
                        logging.info("⏭️ Bỏ qua MCP server đang tắt: %s", spec.name)
                        continue
                    client = None
                    try:
                        client = await create_mcp_client(spec)
                        conflict = set(instance.tools) & set(client.tools)
                        if conflict:
                            raise KeyError(f"❌ Tool trùng lặp: {', '.join(conflict)}")
                        instance.mcp_servers.append(client)
                        instance.tools.update(client.tools)
                        logging.info(
                            "✅ Đã thêm %s MCP server: %s với tools: %s",
                            spec.transport,
                            spec.name,
                            list(client.tools.keys()),
                        )
                    except Exception:
                        logging.error(
                            "❌ Thêm %s MCP server thất bại: %s\n%s",
                            spec.transport,
                            spec.name,
                            traceback.format_exc(),
                        )
                        if client is not None:
                            await client.close()
                        raise

            try:
                instance.a2a_client = await CustomA2AClient.create(
                    a2a_server_urls=instance.remote_agent_urls
                )
                conflict = set(instance.tools) & set(instance.a2a_client.tools)
                if conflict:
                    raise KeyError(f"❌ Tool trùng lặp: {', '.join(conflict)}")
                instance.tools.update(instance.a2a_client.tools)
            except Exception:
                logging.error(
                    "❌ Thêm remote agent thất bại: %s\n%s",
                    instance.remote_agent_urls,
                    traceback.format_exc(),
                )
                raise
        except Exception:
            await instance.close()
            raise

        return instance

    def get_filtered_tools(self, effective_allowed_agents: list[str]) -> dict[str, Tool]:
        """Trả về bảng tool đã lọc riêng `call_agent` theo danh sách remote agent được phép gọi."""
        filtered = {name: item for name, item in self.tools.items() if name != "call_agent"}
        filtered.update(self.a2a_client.get_filtered_tools(effective_allowed_agents))
        return filtered

    def _prepare_execution(
        self,
        messages: Sequence[dict[str, Any]],
        meta: dict[str, Any] | None,
        *,
        use_model_stream: bool,
        emit_stream_events: bool,
    ) -> tuple[AgentState, AgentContext, Any, int]:
        """Chuyển lịch sử sang `AnyMessage`, dựng `AgentContext` và gắn input root span OTel."""
        request_meta = dict(meta) if meta else {}
        defaults = RequestOptions(
            temperature=self.temperature,
            top_p=self.top_p,
            top_k=self.top_k,
            min_p=self.min_p,
            presence_penalty=self.presence_penalty,
            frequency_penalty=self.frequency_penalty,
            repetition_penalty=self.repetition_penalty,
            reasoning_effort=self.reasoning_effort,
            effective_allowed_agents=list(self.default_allowed_agents),
        )
        options = parse_request_options(request_meta, defaults, self.default_allowed_agents)
        request_meta["_effective_allowed_agents"] = options.effective_allowed_agents

        filtered_tools = self.get_filtered_tools(options.effective_allowed_agents)
        tool_defines_json = json.dumps(
            to_jsonable([item.tool_define for item in filtered_tools.values()]),
            ensure_ascii=False,
        )
        structured_tools = {
            name: item.to_structured_tool(meta=request_meta)
            for name, item in filtered_tools.items()
        }
        model = build_chat_model(
            adapted_client=self._adapted_client,
            model_name=self.model_name,
            options=options,
            structured_tools=list(structured_tools.values()),
        )

        initial_messages = messages_from_dicts(messages)
        user_question = next(
            (msg.content for msg in reversed(initial_messages) if isinstance(msg, HumanMessage)),
            "",
        )
        root_span = trace.get_current_span()
        set_root_span_input(root_span, user_question, request_meta)

        context = AgentContext(
            model=model,
            model_name=self.model_name,
            api_base=str(self.openai_client.base_url),
            options=options,
            base_system_message=self.get_system_message(request_meta),
            tool_defines_json=tool_defines_json,
            structured_tools=structured_tools,
            request_meta=request_meta,
            parent_span_context=extract_parent_span_context(request_meta),
            user_question=user_question,
            use_model_stream=use_model_stream,
            emit_stream_events=emit_stream_events,
            abbreviations=self.abbr,
            postprocess_func=self.postprocess_func,
            build_announcement_prefix=self.a2a_client.build_announcement_prefix,
            tracer=_tracer,
            logger=llm_logger,
        )
        if emit_stream_events:
            request_meta["_on_chunk"] = context.emit_remote_chunk

        return {"messages": initial_messages}, context, root_span, len(initial_messages)

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        meta: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Chạy `StateGraph` tới khi hoàn tất và trả về danh sách message mới dạng JSON dict."""
        initial_state, context, root_span, input_count = self._prepare_execution(
            messages, meta, use_model_stream=self.stream, emit_stream_events=False
        )
        started_at = time.perf_counter()
        final_state = await self.graph.ainvoke(
            initial_state,
            context=context,
            config={"recursion_limit": self.recursion_limit},
        )
        steps_detail = "\n\t".join(context.step_logs)
        llm_logger.info(
            "Câu hỏi: %s | Tổng thời gian: %.4fs\n\t%s",
            context.user_question,
            time.perf_counter() - started_at,
            steps_detail,
        )
        new_messages = messages_to_dicts(final_state["messages"][input_count:], include_artifact=True)
        set_root_span_output(root_span, new_messages)
        return new_messages

    async def stream_invoke(
        self,
        messages: list[dict[str, Any]],
        meta: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        """Chạy `StateGraph` ở chế độ stream và phát SSE (`reasoning`, `token`, tool, `done`)."""
        initial_state, context, root_span, input_count = self._prepare_execution(
            messages, meta, use_model_stream=True, emit_stream_events=True
        )
        final_state = initial_state
        try:
            async for mode, data in self.graph.astream(
                initial_state,
                context=context,
                config={"recursion_limit": self.recursion_limit},
                stream_mode=["custom", "values"],
            ):
                if mode == "custom":
                    yield _format_sse(data)
                elif mode == "values":
                    final_state = data
        except ContextLengthExceededError:
            yield _format_sse({"type": "error", "detail": "Context length exceeded"})
            return
        except GraphRecursionError:
            yield _format_sse({"type": "error", "detail": "Maximum agent steps exceeded"})
            return

        new_messages = messages_to_dicts(final_state["messages"][input_count:], include_artifact=True)
        set_root_span_output(root_span, new_messages)
        yield _format_sse({"type": "done", "new_messages": new_messages})
        yield "data: [DONE]\n\n"

    async def close(self) -> None:
        """Đóng toàn bộ kết nối tới các MCP server đang hoạt động."""
        for mcp_server in self.mcp_servers:
            await mcp_server.close()

    def get_remote_agent_instance(self, agent_card: AgentCard) -> Any:
        """Trả về ứng dụng Starlette phục vụ agent này theo giao thức A2A."""
        return build_a2a_app(self, agent_card)

    def get_chat_server_instance(self) -> FastAPI:
        """Trả về FastAPI sub-app phục vụ các endpoint HTTP chat."""
        return build_chat_app(self)
