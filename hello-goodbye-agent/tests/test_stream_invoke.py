"""Tests cho `Agent.stream_invoke` — generator SSE của luồng streaming.

Kỳ vọng: stream_invoke phát SSE `data: {json}` theo thứ tự — token/reasoning
trong lúc LLM sinh, tool_start/tool_result khi gọi tool, `done` mang
new_messages (gồm additional_data của tool), kết thúc bằng `data: [DONE]`.

Chạy: uv run --with pytest python -m pytest tests/test_stream_invoke.py -q
"""

import asyncio
import json

from agent_fakes import llm_final_stream, llm_tool_call_stream, make_agent


def _collect_sse_events(agent, meta=None):
    async def _run():
        events = []
        async for chunk_str in agent.stream_invoke(
            messages=[{"role": "user", "content": "tìm gì đó"}],
            meta=meta or {},
        ):
            for line in chunk_str.splitlines():
                if not line.startswith("data: "):
                    continue
                body = line[6:]
                if body.strip() == "[DONE]":
                    events.append({"type": "[DONE]"})
                    continue
                events.append(json.loads(body))
        return events

    return asyncio.run(_run())


def test_stream_invoke_emits_sse_events_in_order():
    agent = make_agent(
        [llm_tool_call_stream("search", {"q": "x"}), llm_final_stream("Xong")]
    )
    events = _collect_sse_events(agent, meta={"allowed_agents": []})

    types = [e["type"] for e in events]
    assert "tool_start" in types
    assert "tool_result" in types
    assert "token" in types
    assert types[-2:] == ["done", "[DONE]"]
    # tool_start phải đứng trước tool_result
    assert types.index("tool_start") < types.index("tool_result")

    tool_result = next(e for e in events if e["type"] == "tool_result")
    assert tool_result["name"] == "search"
    assert tool_result["result"] == "ket qua tim kiem"

    tokens = "".join(e["content"] for e in events if e["type"] == "token")
    assert "Xong" in tokens


def test_stream_invoke_done_event_carries_new_messages():
    agent = make_agent(
        [llm_tool_call_stream("search", {"q": "x"}), llm_final_stream("Xong")]
    )
    events = _collect_sse_events(agent, meta={"allowed_agents": []})

    done = next(e for e in events if e["type"] == "done")
    roles = [m.get("role") for m in done["new_messages"]]
    assert "assistant" in roles
    assert "tool" in roles

    tool_msg = next(m for m in done["new_messages"] if m.get("role") == "tool")
    assert tool_msg["content"] == "ket qua tim kiem"
