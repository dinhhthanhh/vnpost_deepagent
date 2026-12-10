"""Regression tests cho tầng tích hợp LangChain trong package `agent`.

Phủ các tình huống biên:
1. LLM sinh `arguments` JSON gãy cú pháp hoặc không phải object (và trộn lẫn tool call hợp lệ
   cùng tool call lỗi trong cùng một lượt): vòng gọi kế tiếp vẫn gửi nguyên chuỗi thô cho LLM
   tự sửa thay vì raise `JSONDecodeError`.
2. Hậu tố đặc thù `<|...` trên tên tool từ vLLM được chuẩn hóa ngay trong `responses_to_message`.
3. Tool Python cục bộ truyền qua `Agent(tools=[...])` tự tách `additional_data` qua
   `unpack_tool_output` và giữ nguyên `@tool(response_format="content_and_artifact")`.
4. Lịch sử nhiều lượt chứa `additional_data` trên message `role: "tool"` không bị gửi lên LLM.
"""

import asyncio
import json
from types import SimpleNamespace

from langchain_core.tools import tool
from openai.types.responses import (
    ResponseFunctionCallArgumentsDeltaEvent,
    ResponseOutputItemAddedEvent,
)

from agent import Agent, Tool
from agent.a2a_client import CustomA2AClient
from agent_fakes import (
    FakeResponses,
    _completed,
    _created,
    _response,
    _tool_call_item,
    _usage,
    llm_final_response,
    llm_final_stream,
    llm_tool_call_response,
)


def _make_empty_a2a() -> CustomA2AClient:
    a2a = CustomA2AClient()
    a2a.agents = {}
    a2a.tools = {}
    return a2a


def _make_recording_agent(responses: list, *, tools=None, stream: bool = False):
    recorded_inputs: list[list[dict]] = []
    fake = FakeResponses(responses)

    async def _create(**kwargs):
        recorded_inputs.append(kwargs["input"])
        return await fake.create(**kwargs)

    client = SimpleNamespace(base_url="http://fake-llm", responses=SimpleNamespace(create=_create))
    agent = Agent(
        openai_client=client,
        model_name="fake-model",
        temperature=0.0,
        stream=stream,
        get_system_message=lambda meta: "",
        tools=tools,
    )
    agent.a2a_client = _make_empty_a2a()
    return agent, recorded_inputs


@tool
def greet_plain(name: str) -> str:
    """Chào trả về chuỗi thuần."""
    return f"Xin chào {name}"


@tool
def greet_dict_artifact(name: str) -> dict:
    """Chào trả về dict chứa additional_data."""
    return {"result": f"Đã chào {name}", "additional_data": [{"type": "card", "name": name}]}


@tool(response_format="content_and_artifact")
def greet_native_artifact(name: str) -> tuple[str, list[dict]]:
    """Chào theo hợp đồng tuple (content, artifact)."""
    return f"Chào native {name}", [{"type": "badge", "name": name}]


@tool
def ping() -> str:
    """Tool không nhận tham số."""
    return "pong"


def _mixed_invalid_response():
    valid_item = _tool_call_item("greet_plain", json.dumps({"name": "Minh"}))
    valid_item.call_id = "call_valid"
    invalid_item = _tool_call_item("greet_plain", "{bad json")
    invalid_item.call_id = "call_bad"
    non_dict_item = _tool_call_item("greet_plain", "[1, 2]")
    non_dict_item.call_id = "call_list"
    return _response([valid_item, invalid_item, non_dict_item], usage=_usage())


def _invalid_json_stream():
    raw_bad = "{bad json"
    item_empty = _tool_call_item("greet_plain", "")
    item_empty.call_id = "call_stream_bad"
    item_full = _tool_call_item("greet_plain", raw_bad)
    item_full.call_id = "call_stream_bad"
    return [
        _created(),
        ResponseOutputItemAddedEvent(
            type="response.output_item.added",
            sequence_number=1,
            output_index=0,
            item=item_empty,
        ),
        ResponseFunctionCallArgumentsDeltaEvent(
            type="response.function_call_arguments.delta",
            sequence_number=2,
            item_id="fc_1",
            output_index=0,
            delta=raw_bad,
        ),
        _completed([item_full]),
    ]


def test_invoke_recovers_from_invalid_and_non_dict_tool_arguments():
    agent, recorded = _make_recording_agent(
        [_mixed_invalid_response(), llm_final_response("Đã sửa xong")],
        tools=[greet_plain],
    )
    new_messages = asyncio.run(agent.invoke([{"role": "user", "content": "chào"}]))

    tool_messages = {
        message["tool_call_id"]: message["content"]
        for message in new_messages
        if message["role"] == "tool"
    }
    assert tool_messages["call_valid"] == "Xin chào Minh"
    assert tool_messages["call_bad"] == "Argument không hợp lệ: {bad json"
    assert tool_messages["call_list"] == "Argument không hợp lệ: [1, 2]"
    assert new_messages[-1]["content"] == "Đã sửa xong"

    round_two_calls = {
        item["call_id"]: item["arguments"]
        for item in recorded[1]
        if item.get("type") == "function_call"
    }
    assert json.loads(round_two_calls["call_valid"]) == {"name": "Minh"}
    assert round_two_calls["call_bad"] == "{bad json"
    assert round_two_calls["call_list"] == "[1, 2]"


def test_stream_invoke_recovers_from_invalid_tool_arguments():
    agent, recorded = _make_recording_agent(
        [_invalid_json_stream(), llm_final_stream("Đã thử lại thành công")],
        tools=[greet_plain],
    )

    async def _collect():
        events = []
        async for raw_chunk in agent.stream_invoke([{"role": "user", "content": "chào"}]):
            body = raw_chunk.removeprefix("data: ").strip()
            if body != "[DONE]":
                events.append(json.loads(body))
        return events

    events = asyncio.run(_collect())
    tool_result = next(event for event in events if event["type"] == "tool_result")
    assert tool_result["result"] == "Argument không hợp lệ: {bad json"
    done_event = next(event for event in events if event["type"] == "done")
    assert done_event["new_messages"][-1]["content"] == "Đã thử lại thành công"
    assert any(
        item.get("type") == "function_call" and item.get("arguments") == "{bad json"
        for item in recorded[1]
    )


def test_tool_name_suffix_is_normalized_in_messages_and_history():
    agent, recorded = _make_recording_agent(
        [
            llm_tool_call_response("greet_plain<|channel|>commentary", {"name": "Lan"}),
            llm_final_response("Xong"),
        ],
        tools=[greet_plain],
    )
    new_messages = asyncio.run(agent.invoke([{"role": "user", "content": "chào Lan"}]))

    assert new_messages[0]["tool_calls"][0]["function"]["name"] == "greet_plain"
    assert any(
        item.get("type") == "function_call" and item.get("name") == "greet_plain"
        for item in recorded[1]
    )


def test_local_tools_unpack_additional_data_and_support_zero_args():
    agent, recorded = _make_recording_agent(
        [
            llm_tool_call_response("greet_dict_artifact", {"name": "Minh"}),
            llm_tool_call_response("greet_native_artifact", {"name": "Lan"}),
            llm_tool_call_response("ping", {}),
            llm_final_response("Hoàn tất"),
        ],
        tools=[greet_dict_artifact, greet_native_artifact, ping],
    )
    new_messages = asyncio.run(agent.invoke([{"role": "user", "content": "chạy tool"}]))
    tool_messages = [message for message in new_messages if message["role"] == "tool"]

    assert tool_messages[0]["content"] == "Đã chào Minh"
    assert tool_messages[0]["additional_data"] == [{"type": "card", "name": "Minh"}]
    assert tool_messages[1]["content"] == "Chào native Lan"
    assert tool_messages[1]["additional_data"] == [{"type": "badge", "name": "Lan"}]
    assert tool_messages[2]["content"] == "pong"
    assert "additional_data" not in tool_messages[2]
    assert "card" not in json.dumps(recorded[-1])
    assert "badge" not in json.dumps(recorded[-1])


def test_tool_with_none_description_and_multiturn_additional_data_stripped():
    nullable_tool = Tool(
        tool_name="lookup",
        tool_define={
            "type": "function",
            "name": "lookup",
            "description": None,
            "parameters": {"type": "object", "properties": {}},
        },
        call_tool_function=lambda arguments, meta=None: "ok",
    )
    agent, recorded = _make_recording_agent(
        [llm_final_response("Tiếp tục")],
        tools=[nullable_tool],
    )
    history = [
        {"role": "user", "content": "lượt 1"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "function": {"name": "lookup", "arguments": "{}"}}],
        },
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": "ok",
            "additional_data": [{"type": "html", "content": "<div>SECRET_UI</div>"}],
        },
        {"role": "assistant", "content": "Xong lượt 1", "tool_calls": []},
        {"role": "user", "content": "lượt 2"},
    ]
    asyncio.run(agent.invoke(history))
    assert "SECRET_UI" not in json.dumps(recorded[0])
