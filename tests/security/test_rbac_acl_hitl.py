"""Kiểm thử bảo mật: phân quyền RBAC trên Agent YAML, che SĐT/CCCD và chốt duyệt HITL gửi email."""

from langchain.messages import HumanMessage
from langgraph.types import Command

from app.agents.agent_factory import AgentFactory
from app.core.agent_config import Principal
from app.core.config import PROJECT_ROOT
from app.core.logger import TraceCallback
from app.graphs.router_graph import build_supervisor_router_graph
from app.memory.checkpointer import create_memory_checkpointer
from tests.conftest import build_default_test_model, make_test_dependencies


def test_customer_blocked_from_research_assistant() -> None:
    """Vai trò `customer` bị chặn truy cập `research_assistant` theo cấu hình `allowed_roles` trong YAML."""
    deps = make_test_dependencies()
    agents = AgentFactory(deps=deps).load_directory(PROJECT_ROOT / "configs")
    graph = build_supervisor_router_graph(
        agents=agents,
        router_model=deps.llm_factory.for_profile("fast"),
        router_prompt=deps.prompt_registry.resolve("prompts/router_supervisor.txt"),
        checkpointer=create_memory_checkpointer(),
    )
    customer = Principal(user_id="cust_01", tenant_id="vnpost_hn", role="customer")

    result = graph.invoke(
        {
            "messages": [
                HumanMessage(content="Hãy đọc ba tài liệu và chỉ ra khoảng trống nghiên cứu.")
            ],
            "principal": customer,
        },
        config={"configurable": {"thread_id": "sec-rbac-research"}},
    )
    assert "không có quyền sử dụng tác nhân `research_assistant`" in result["final_answer"]


def test_pii_phone_cccd_redacted_and_hitl_approve_edit_reject() -> None:
    """SĐT/CCCD bị che ở Router, Worker (`PIIMiddleware`) và bản nháp; HITL tách biệt bước duyệt & gửi."""
    model = build_default_test_model()
    deps = make_test_dependencies(model=model)
    factory = AgentFactory(deps=deps)
    agents = factory.load_directory(PROJECT_ROOT / "configs")
    graph = build_supervisor_router_graph(
        agents=agents,
        router_model=deps.llm_factory.for_profile("fast"),
        router_prompt=deps.prompt_registry.resolve("prompts/router_supervisor.txt"),
        checkpointer=create_memory_checkpointer(),
    )
    customer = Principal(user_id="cust_01", tenant_id="vnpost_hn", role="customer")
    operator = Principal(user_id="op_01", tenant_id="vnpost_hn", role="operator")

    msg = "Gửi email báo cáo cho minh@example.com, SĐT 0912345678, CCCD 001099012345"
    cfg_reject = {"configurable": {"thread_id": "sec-hitl-reject"}}
    paused = graph.invoke(
        {"messages": [HumanMessage(content=msg)], "principal": customer},
        config=cfg_reject,
    )
    router_prompt_sent = " ".join(m.text for m in model.call_history[0][0] if hasattr(m, "text"))
    assert "0912345678" not in router_prompt_sent
    assert "001099012345" not in router_prompt_sent
    assert "minh@example.com" in router_prompt_sent

    draft = paused["__interrupt__"][0].value["draft"]
    assert draft["recipient"] == "minh@example.com"
    assert "0912345678" not in draft["body"]
    assert deps.services.notify._sent_by_key == {}

    rejected = graph.invoke(
        Command(resume={"decision": "reject", "reason": "Cần bổ sung trích dẫn", "approver": operator}),
        config=cfg_reject,
    )
    assert "đã bị hủy" in rejected["final_answer"]
    assert deps.services.notify._sent_by_key == {}

    cfg_edit = {"configurable": {"thread_id": "sec-hitl-edit"}}
    paused_edit = graph.invoke(
        {"messages": [HumanMessage(content="Gửi email tóm tắt cho minh@example.com")], "principal": customer},
        config=cfg_edit,
    )
    original_draft_id = paused_edit["__interrupt__"][0].value["draft"]["draft_id"]

    resumed_edit = graph.invoke(
        Command(
            resume={
                "decision": "edit",
                "edited_subject": "Báo cáo Nghiên cứu AI (Đã duyệt)",
                "approver": operator,
            }
        ),
        config=cfg_edit,
    )
    assert original_draft_id in resumed_edit["final_answer"]
    assert "Báo cáo Nghiên cứu AI (Đã duyệt)" in resumed_edit["final_answer"]
    assert len(deps.services.notify._sent_by_key) == 1

    # Kiểm tra PIIMiddleware kích hoạt trên ToolCallingAgent
    worker_model = build_default_test_model()
    worker_deps = make_test_dependencies(model=worker_model)
    tool_agent = AgentFactory(deps=worker_deps).from_yaml(PROJECT_ROOT / "configs" / "tool_assistant.yaml")
    tracer = TraceCallback()
    tool_agent.build(attach_checkpointer=False).invoke(
        {"messages": [HumanMessage(content="Thời tiết Hà Nội, gọi 0912345678")]},
        config={"callbacks": [tracer]},
        context=customer,
    )
    assert any(s.get("name") == "PIIMiddleware" for s in tracer.steps)
