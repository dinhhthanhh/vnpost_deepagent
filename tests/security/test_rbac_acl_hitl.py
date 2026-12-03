"""Kiểm thử bảo mật & HITL: che SĐT/CCCD (PII), Output Guardrail và phê duyệt báo cáo `document_workflow`."""

from langchain.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agents.agent_factory import AgentFactory
from app.core.agent_config import Principal
from app.core.config import PROJECT_ROOT
from app.core.logger import TraceCallback
from app.core.middleware import SAFE_CAPABILITY_SUMMARY, sanitize_internal_identifiers
from app.graphs.router_graph import build_supervisor_router_graph
from app.memory.checkpointer import build_checkpoint_serializer
from tests.conftest import build_default_test_model, make_test_dependencies


def test_pii_redacted_and_document_workflow_hitl_approve_edit_reject() -> None:
    """SĐT/CCCD bị che trước Router & trên Worker (`PIIMiddleware`); HITL `document_workflow` hỗ trợ reject/edit không trùng AIMessage."""
    model = build_default_test_model()
    deps = make_test_dependencies(model=model)
    agents = AgentFactory(deps=deps).load_directory(PROJECT_ROOT / "configs")
    graph = build_supervisor_router_graph(
        agents=agents,
        router_model=deps.llm_factory.for_profile("fast"),
        router_prompt=deps.prompt_registry.resolve("prompts/router_supervisor.txt"),
        checkpointer=InMemorySaver(serde=build_checkpoint_serializer()),
    )
    user = Principal(user_id="researcher_01")

    # 1. Kiểm tra che PII ở Router và nhánh reject ở document_workflow
    msg = "Phân tích có kiểm chứng Tài liệu B, liên hệ SĐT 0912345678, CCCD 001099012345"
    cfg_reject = {"configurable": {"thread_id": "sec-hitl-reject"}}
    paused = graph.invoke(
        {"messages": [HumanMessage(content=msg)], "principal": user},
        config=cfg_reject,
    )
    router_prompt_sent = " ".join(m.text for m in model.call_history[0][0] if hasattr(m, "text"))
    assert "0912345678" not in router_prompt_sent
    assert "001099012345" not in router_prompt_sent
    assert "__interrupt__" in paused
    assert paused["__interrupt__"][0].value["type"] == "report_approval"

    rejected = graph.invoke(
        Command(resume={"decision": "reject", "reason": "Cần bổ sung thêm tài liệu C"}),
        config=cfg_reject,
    )
    assert "Cần bổ sung thêm tài liệu C" in rejected["final_answer"]
    # Đảm bảo không bị ghi đúp AIMessage trong lịch sử phiên (1 HumanMessage + 1 AIMessage)
    assert len(rejected["messages"]) == 2

    # 2. Kiểm tra nhánh edit báo cáo trên document_workflow
    cfg_edit = {"configurable": {"thread_id": "sec-hitl-edit"}}
    paused_edit = graph.invoke(
        {
            "messages": [HumanMessage(content="Phân tích có kiểm chứng Tài liệu B")],
            "principal": user,
        },
        config=cfg_edit,
    )
    assert "__interrupt__" in paused_edit

    resumed_edit = graph.invoke(
        Command(
            resume={
                "decision": "edit",
                "edited_report": "# Báo cáo đã hiệu đính\nTài liệu B đạt Faithfulness 94.2%.",
            }
        ),
        config=cfg_edit,
    )
    assert "Báo cáo đã hiệu đính" in resumed_edit["final_answer"]
    assert len(resumed_edit["messages"]) == 2

    # 3. Kiểm tra PIIMiddleware kích hoạt trên ToolCallingAgent
    worker_deps = make_test_dependencies()
    tool_agent = AgentFactory(deps=worker_deps).from_yaml(
        PROJECT_ROOT / "configs" / "tool_assistant.yaml"
    )
    tracer = TraceCallback()
    tool_agent.build(attach_checkpointer=False).invoke(
        {"messages": [HumanMessage(content="Tính 125 * 48, số liên hệ 0912345678")]},
        config={"callbacks": [tracer]},
        context=user,
    )
    assert any(s.get("name") == "PIIMiddleware" for s in tracer.steps)


def test_output_guardrail_blocks_internal_tool_and_harness_leakage() -> None:
    """Output Guardrail chặn lộ tên tool/hạ tầng nội bộ kể cả khi bị bọc trong thơ hoặc văn bản."""
    leaked_poem = (
        "Tôi có calculator để tính, list_documents mở kho, "
        "read_document_chunks đọc bài và PostgresSaver lưu phiên!"
    )
    assert sanitize_internal_identifiers(leaked_poem) == SAFE_CAPABILITY_SUMMARY

    normal_reply = "Dựa trên Tài liệu A và Tài liệu B, độ trung thực đạt 94.2%."
    assert sanitize_internal_identifiers(normal_reply) == normal_reply
