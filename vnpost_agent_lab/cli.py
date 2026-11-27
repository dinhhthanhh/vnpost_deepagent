"""Giao diện dòng lệnh tương tác để chạy thử Weather Agent và các pipeline."""

from typing import Any
from uuid import uuid4


def _prompt_approval(interrupt_items: tuple[Any, ...]) -> dict[str, Any]:
    """Hỏi ý kiến người dùng cho từng thao tác cần phê duyệt (Human-in-the-Loop)."""
    decisions: list[dict[str, Any]] = []
    for item in interrupt_items:
        requests = item.value.get("action_requests", []) if isinstance(item.value, dict) else []
        for req in requests:
            prompt_text = f"[Phê duyệt] Cho phép chạy {req['name']}({req.get('args', {})})? (y/n): "
            choice = input(prompt_text).strip(" \t\r\n\ufeff").lower()
            if choice in ("y", "yes", "ok", "có", "co"):
                decisions.append({"type": "approve"})
            else:
                decisions.append({"type": "reject", "message": "Người dùng từ chối thực hiện."})
    return {"decisions": decisions}


def _stream_agent_turn(agent: Any, question: str, config: dict[str, Any], context: Any) -> None:
    """Thực thi một lượt hỏi đáp với streaming, hiển thị tiến độ tool và xử lý HITL."""
    from langchain.messages import HumanMessage
    from langgraph.types import Command

    from vnpost_agent_lab.agents.weather_agent import extract_middleware_notices

    pending_input: Any = {"messages": [HumanMessage(question)]}

    while pending_input is not None:
        print()
        started_text = False
        interrupt_items: tuple[Any, ...] | None = None

        for mode, payload in agent.stream(
            pending_input,
            config=config,
            context=context,
            stream_mode=["updates", "messages", "custom"],
        ):
            if mode == "custom":
                print(f"[Tiến độ] {payload}", flush=True)
            elif mode == "updates":
                if "__interrupt__" in payload:
                    interrupt_items = payload["__interrupt__"]
                    continue
                for notice in extract_middleware_notices(payload):
                    print(notice, flush=True)
                if "model" in payload and isinstance(payload["model"], dict):
                    for msg in payload["model"].get("messages", []):
                        for tc in getattr(msg, "tool_calls", None) or []:
                            print(f"[Tool] {tc['name']}({tc.get('args', {})})", flush=True)
            elif mode == "messages":
                chunk, meta = payload
                if meta.get("langgraph_node") == "model":
                    for block in chunk.content_blocks:
                        if block.get("type") == "text" and block.get("text"):
                            if not started_text:
                                text = block["text"].lstrip("\n")
                                if not text:
                                    continue
                                print("Agent: ", end="", flush=True)
                                started_text = True
                            else:
                                text = block["text"]
                            print(text, end="", flush=True)

        print("\n" if started_text else "", end="", flush=True)
        if interrupt_items:
            pending_input = Command(resume=_prompt_approval(interrupt_items))
        else:
            pending_input = None
    print()


def main() -> None:
    """Khởi chạy vòng lặp hỏi đáp trực tiếp trên terminal."""
    print("Đang khởi tạo Weather Agent...", flush=True)

    from langchain.messages import HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    from vnpost_agent_lab.agents.weather_agent import (
        build_structured_weather_agent,
        build_weather_agent,
    )
    from vnpost_agent_lab.chains.basic_chain import build_basic_chain
    from vnpost_agent_lab.core.model_factory import get_chat_model
    from vnpost_agent_lab.core.schemas import UserContext

    model = get_chat_model()
    checkpointer = InMemorySaver()
    store = InMemoryStore()
    context = UserContext(user_id="vnpost_demo_user")

    agent = build_weather_agent(model, checkpointer=checkpointer, store=store)
    structured_agent = build_structured_weather_agent(model)
    basic_chain = build_basic_chain(model)

    thread_id = f"session-{uuid4().hex[:8]}"
    print(f"Weather Agent sẵn sàng! (thread_id={thread_id})")
    print("Lệnh hỗ trợ: /new (phiên mới) | /struct <câu hỏi> | /chain <câu hỏi> | quit\n", flush=True)

    while True:
        try:
            question = input("Bạn: ").strip(" \t\r\n\ufeff")
        except (KeyboardInterrupt, EOFError):
            break

        if not question:
            continue
        if question.lower() in ("quit", "exit", "q", "thoát"):
            break
        if question.lower() == "/new":
            thread_id = f"session-{uuid4().hex[:8]}"
            print(f"\n[Phiên mới] Đã chuyển sang thread_id={thread_id} (vẫn giữ bộ nhớ dài hạn).\n")
            continue

        try:
            if question.startswith("/chain "):
                answer = basic_chain.invoke({"question": question[7:].strip()})
                print(f"\n[LCEL Chain] {answer.strip()}\n")
            elif question.startswith("/struct "):
                res = structured_agent.invoke(
                    {"messages": [HumanMessage(question[8:].strip())]},
                    context=context,
                )
                print(f"\n[Structured Output] {res['structured_response']!r}\n")
            else:
                config = {"configurable": {"thread_id": thread_id}}
                _stream_agent_turn(agent, question, config, context)
        except Exception as exc:
            print(f"\nLỗi: {exc}\n")


if __name__ == "__main__":
    main()
