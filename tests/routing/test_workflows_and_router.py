"""Kiểm thử LangGraph Document Workflow (Verify/Retry/HITL) và Supervisor Router (`Send()` song song)."""

import json

from langchain.messages import AIMessage, HumanMessage
from langgraph.types import Command

from app.agents.agent_factory import AgentFactory
from app.core.agent_config import Principal
from app.core.config import PROJECT_ROOT
from app.core.logger import TraceCallback
from app.graphs.document_graph import build_document_analysis_graph
from app.graphs.router_graph import build_supervisor_router_graph, classify_request_with_router
from app.memory.checkpointer import create_memory_checkpointer
from tests.conftest import ScriptedChatModel, make_offline_kb, make_test_dependencies


def test_document_workflow_verify_retry_and_human_approval_interrupt() -> None:
    """Document Workflow tự động thử lại khi thiếu trích dẫn và hỗ trợ tạm dừng `interrupt()` duyệt báo cáo."""
    kb = make_offline_kb(preload=True)
    call_counter = {"analyze": 0}

    def _responder(messages: list, tool_names: list[str]) -> AIMessage:
        call_counter["analyze"] += 1
        # Lần đầu cố tình không trả kèm nhãn [Nguồn: ...] để kích hoạt nhánh retry ở nút verify
        if call_counter["analyze"] <= 2:
            return AIMessage(content="Bản nháp lần 1 chưa đính kèm nguồn.")
        return AIMessage(
            content=(
                "So sánh phương pháp: Tài liệu B đạt Faithfulness 94.2% "
                "[Nguồn: doc_b_stateful_graph_rag.md, trang 1, chunk 1], "
                "Tài liệu C đạt 93.5% [Nguồn: doc_c_deep_hierarchical_agents.md, trang 1, chunk 1]."
            )
        )

    model = ScriptedChatModel(responder=_responder)
    cp = create_memory_checkpointer()
    wf = build_document_analysis_graph(
        model=model,
        knowledge_base=kb,
        max_retries=1,
        enable_verification=True,
        require_human_approval=True,
        checkpointer=cp,
    )

    cfg = {"configurable": {"thread_id": "wf-doc-01"}}
    paused = wf.invoke(
        {"user_query": "So sánh phương pháp giữa Tài liệu B và Tài liệu C"},
        config=cfg,
    )
    assert "__interrupt__" in paused
    assert paused["retry_count"] == 1

    resumed = wf.invoke(Command(resume={"decision": "approve"}), config=cfg)
    assert "94.2%" in resumed["final_answer"]
    assert "[Nguồn:" in resumed["final_answer"]


def test_supervisor_single_passthrough_parallel_send_and_clarification() -> None:
    """Supervisor đi thẳng khi 1 tác nhân, phát tán song song `Send()` khi đa tác vụ và hỏi lại khi mơ hồ."""
    deps = make_test_dependencies()
    factory = AgentFactory(deps=deps)
    agents = factory.load_directory(PROJECT_ROOT / "configs")
    router_prompt = deps.prompt_registry.resolve("prompts/router_supervisor.txt")
    graph = build_supervisor_router_graph(
        agents=agents,
        router_model=deps.llm_factory.for_profile("fast"),
        router_prompt=router_prompt,
        checkpointer=create_memory_checkpointer(),
    )
    operator = Principal(user_id="op_01", tenant_id="vnpost_hn", role="operator")

    # 1. Đơn tác vụ -> synthesize ở chế độ pass_through
    t1 = TraceCallback()
    single = graph.invoke(
        {"messages": [HumanMessage(content="Thời tiết Hà Nội hôm nay thế nào?")], "principal": operator},
        config={"configurable": {"thread_id": "sup-single"}, "callbacks": [t1]},
    )
    assert "Hà Nội" in single["final_answer"]
    synth = [s for s in t1.steps if s.get("type") == "node" and s.get("name") == "synthesize"]
    assert synth[0]["mode"] == "pass_through"

    # 2. Đa tác vụ song song + giữ ngữ cảnh lượt 2
    multi_cfg = {"configurable": {"thread_id": "sup-multi"}}
    t2 = TraceCallback()
    turn_1 = graph.invoke(
        {
            "messages": [
                HumanMessage(
                    content="Xem thời tiết Đà Nẵng hôm nay và tính tổng tiền 4 vé 1.850.000đ cộng 10% thuế"
                )
            ],
            "principal": operator,
        },
        config={**multi_cfg, "callbacks": [t2]},
    )
    assert len(turn_1["agent_outputs"]) == 2
    assert "8,140,000" in turn_1["final_answer"]

    turn_2 = graph.invoke(
        {"messages": [HumanMessage(content="Vậy nếu đổi thành 6 vé và xem thời tiết ngày mai ở đó?")], "principal": operator},
        config=multi_cfg,
    )
    assert "12,210,000" in turn_2["final_answer"]

    # 3. Yêu cầu thiếu thông tin -> rẽ sang clarify
    clarified = graph.invoke(
        {"messages": [HumanMessage(content="Thời tiết hôm nay thế nào?")], "principal": operator},
        config={"configurable": {"thread_id": "sup-clarify"}},
    )
    assert "thành phố nào" in clarified["final_answer"].casefold()

    # 4. Fallback JSON thuần khi structured output bị lỗi định dạng
    def _fallback_json(messages: list, tool_names: list[str]) -> AIMessage:
        if "RoutingPlan" in tool_names:
            raise ValueError("Simulated structured parse error")
        raw = {
            "complexity": "simple",
            "tasks": [{"agent_name": "tool_assistant", "sub_query": "Tính 10 + 20"}],
            "needs_clarification": False,
        }
        return AIMessage(content=f"```json\n{json.dumps(raw)}\n```")

    parsed = classify_request_with_router(
        {"messages": [HumanMessage(content="Tính 10 + 20")]},
        router_model=ScriptedChatModel(responder=_fallback_json),
        router_prompt=router_prompt,
        available_agents=set(agents.keys()),
    )
    assert parsed["plan"].tasks[0].agent_name == "tool_assistant"
