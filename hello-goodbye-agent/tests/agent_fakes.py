"""Fake LLM / Agent factory dùng chung cho các test của agent (không phải test module).

Mô phỏng AsyncOpenAI client gọi endpoint `/responses` (non-stream và stream) trả
về tool call rồi câu trả lời cuối, cùng factory dựng Agent với tool `search` thật.
"""

import json
from types import SimpleNamespace

from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseCreatedEvent,
    ResponseFunctionCallArgumentsDeltaEvent,
    ResponseOutputItemAddedEvent,
    ResponseReasoningTextDeltaEvent,
    ResponseTextDeltaEvent,
    ResponseUsage,
)
from openai.types.responses.response_function_tool_call import ResponseFunctionToolCall
from openai.types.responses.response_output_message import ResponseOutputMessage
from openai.types.responses.response_output_text import ResponseOutputText
from openai.types.responses.response_usage import InputTokensDetails, OutputTokensDetails

from agent.a2a_client import CustomA2AClient
from agent.agent import Agent
from agent.tool import Tool


def _usage(prompt_tokens: int = 1, completion_tokens: int = 1) -> ResponseUsage:
    return ResponseUsage(
        input_tokens=prompt_tokens,
        input_tokens_details=InputTokensDetails(cached_tokens=0),
        output_tokens=completion_tokens,
        output_tokens_details=OutputTokensDetails(reasoning_tokens=0),
        total_tokens=prompt_tokens + completion_tokens,
    )


def _response(output: list, usage: ResponseUsage | None = None, status: str = "completed") -> Response:
    return Response.model_construct(
        id="resp-1",
        created_at=0,
        model="fake",
        object="response",
        status=status,
        output=output,
        usage=usage,
        incomplete_details=None,
    )


def _message_item(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(
        type="message",
        id="msg_1",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )


def _tool_call_item(name: str, arguments: str) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        type="function_call",
        id="fc_1",
        call_id="call_1",
        name=name,
        arguments=arguments,
        status="completed",
    )


class FakeResponses:
    def __init__(self, responses: list):
        self._responses = list(responses)

    async def create(self, **kwargs):
        item = self._responses.pop(0)
        if isinstance(item, list):
            # stream mode: trả về async iterator các event
            async def _gen():
                for chunk in item:
                    yield chunk

            return _gen()
        return item


def make_fake_client(responses: list):
    return SimpleNamespace(
        base_url="http://fake-llm",
        responses=SimpleNamespace(create=FakeResponses(responses).create),
    )


def llm_tool_call_response(name: str, arguments: dict) -> Response:
    return _response([_tool_call_item(name, json.dumps(arguments))], usage=_usage())


def llm_final_response(text: str) -> Response:
    return _response([_message_item(text)], usage=_usage())


def _created() -> ResponseCreatedEvent:
    return ResponseCreatedEvent(
        type="response.created",
        sequence_number=0,
        response=_response([], status="in_progress"),
    )


def _text_delta(text: str, seq: int) -> ResponseTextDeltaEvent:
    return ResponseTextDeltaEvent(
        type="response.output_text.delta",
        sequence_number=seq,
        content_index=0,
        delta=text,
        item_id="msg_1",
        output_index=0,
        logprobs=[],
    )


def _completed(output: list) -> ResponseCompletedEvent:
    return ResponseCompletedEvent(
        type="response.completed",
        sequence_number=99,
        response=_response(output, usage=_usage()),
    )


def llm_tool_call_stream(name: str, arguments: dict) -> list:
    """Stream 1 tool call, arguments tách làm 2 delta (test ResponseToolAggregator)."""
    args = json.dumps(arguments)
    mid = len(args) // 2
    return [
        _created(),
        ResponseOutputItemAddedEvent(
            type="response.output_item.added",
            sequence_number=1,
            output_index=0,
            item=_tool_call_item(name, ""),
        ),
        ResponseFunctionCallArgumentsDeltaEvent(
            type="response.function_call_arguments.delta",
            sequence_number=2,
            item_id="fc_1",
            output_index=0,
            delta=args[:mid],
        ),
        ResponseFunctionCallArgumentsDeltaEvent(
            type="response.function_call_arguments.delta",
            sequence_number=3,
            item_id="fc_1",
            output_index=0,
            delta=args[mid:],
        ),
        _completed([_tool_call_item(name, args)]),
    ]


def llm_final_stream(text: str) -> list:
    return [
        _created(),
        _text_delta(text, 1),
        _completed([_message_item(text)]),
    ]


def llm_reasoning_stream(thinking: str, text: str) -> list:
    """Stream có reasoning delta (event `response.reasoning_text.delta`)."""
    return [
        _created(),
        ResponseReasoningTextDeltaEvent(
            type="response.reasoning_text.delta",
            sequence_number=1,
            content_index=0,
            delta=thinking,
            item_id="rs_1",
            output_index=0,
        ),
        _text_delta(text, 2),
        _completed([_message_item(text)]),
    ]


async def _fake_search(arguments, meta):
    return "ket qua tim kiem"


def make_agent(responses: list, **agent_kwargs) -> Agent:
    agent = Agent(
        openai_client=make_fake_client(responses),
        model_name="fake-model",
        temperature=0,
        get_system_message=lambda meta: "",
        **agent_kwargs,
    )
    agent.abbr = {}
    agent.mcp_servers = []
    agent.tools = {
        "search": Tool(
            tool_name="search",
            tool_define={
                "type": "function",
                "name": "search",
                "description": "",
                "parameters": {"type": "object", "properties": {}},
            },
            call_tool_function=_fake_search,
        )
    }
    a2a_client = CustomA2AClient()
    a2a_client.agents = {}
    a2a_client.tools = {}
    agent.a2a_client = a2a_client
    return agent
