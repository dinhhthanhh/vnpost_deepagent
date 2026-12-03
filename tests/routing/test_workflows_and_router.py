"""Kiểm thử LangGraph Document Workflow (Verify/Retry/HITL) và Supervisor Router (`Send()` song song)."""

import json

from langchain.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agents.agent_factory import AgentFactory
from app.core.agent_config import Principal
from app.core.config import PROJECT_ROOT
from app.core.logger import TraceCallback
from app.graphs.document_graph import build_document_analysis_graph
from app.graphs.router_graph import build_supervisor_router_graph, classify_request_with_router
from app.memory.checkpointer import build_checkpoint_serializer
from tests.conftest import ScriptedChatModel, make_offline_kb, make_test_dependencies


def test_document_workflow_verify_retry_and_human_approval_interrupt() -> None:
    """Document Workflow tự động thử lại khi thiếu trích dẫn và tạm dừng `interrupt()` chờ duyệt báo cáo."""
    kb = make_offline_kb(preload=True)
    call_counter = {"analyze": 0}

    def _responder(messages: list, tool_names: list[str]) -> AIMessage:
        call_counter["analyze"] += 1
        # Lần đầu cố tình thiếu nhãn [Nguồn: ...] để kích hoạt nhánh retry ở nút verify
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
    cp = InMemorySaver(serde=build_checkpoint_serializer())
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
    assert paused["__interrupt__"][0].value["type"] == "report_approval"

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
        checkpointer=InMemorySaver(serde=build_checkpoint_serializer()),
    )
    user = Principal(user_id="researcher_01")

    # 1. Đơn tác vụ -> synthesize ở chế độ pass_through
    t1 = TraceCallback()
    single = graph.invoke(
        {"messages": [HumanMessage(content="Tính 125 * 48 giúp tôi")], "principal": user},
        config={"configurable": {"thread_id": "sup-single"}, "callbacks": [t1]},
    )
    assert "6,000" in single["final_answer"]
    synth = [s for s in t1.steps if s.get("type") == "node" and s.get("name") == "synthesize"]
    assert synth[0]["mode"] == "pass_through"

    # 2. Đa tác vụ song song (tính toán + tìm bài báo OpenAlex)
    t2 = TraceCallback()
    multi = graph.invoke(
        {
            "messages": [
                HumanMessage(content="Tính 125 * 48 và tìm bài báo về GraphRAG giúp tôi")
            ],
            "principal": user,
        },
        config={"configurable": {"thread_id": "sup-multi"}, "callbacks": [t2]},
    )
    assert len(multi["agent_outputs"]) == 2
    assert "6,000" in multi["final_answer"]
    assert "GraphRAG" in multi["final_answer"]

    # 3. Yêu cầu thiếu ngữ cảnh -> rẽ sang clarify
    clarified = graph.invoke(
        {"messages": [HumanMessage(content="So sánh hai phương pháp đó")], "principal": user},
        config={"configurable": {"thread_id": "sup-clarify"}},
    )
    assert "tài liệu nào" in clarified["final_answer"].casefold()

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
