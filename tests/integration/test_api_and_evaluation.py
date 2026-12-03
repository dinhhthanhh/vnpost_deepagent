"""Kiểm thử tích hợp FastAPI toàn trình (Health, 6 Templates, Upload tài liệu, Demo 6 YAML API, Chat & HITL)."""

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.conftest import (
    build_default_test_model,
    make_offline_kb,
    make_offline_persistence,
    make_offline_services,
)


def _make_client() -> TestClient:
    model = build_default_test_model()
    app = create_app(
        settings=Settings(),
        model_getter=lambda _: model,
        services=make_offline_services(),
        knowledge_base=make_offline_kb(preload=True),
        persistence=make_offline_persistence(),
    )
    return TestClient(app)


def test_api_health_templates_documents_and_dynamic_yaml_agent_demo6() -> None:
    """Kiểm tra `/health`, `/agents/templates`, `/agents/configs` (GET & POST Demo 6) và `/documents/upload`."""
    client = _make_client()

    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["indexed_documents"] >= 3
    assert set(body["agents"]) == {
        "chat_assistant",
        "document_workflow",
        "memory_assistant",
        "rag_assistant",
        "research_assistant",
        "tool_assistant",
    }

    tpl = client.get("/agents/templates")
    assert tpl.status_code == 200
    assert len(tpl.json()["templates"]) == 6
    assert set(tpl.json()["available_tools"]) == {
        "calculator",
        "document_search",
        "list_documents",
        "read_document_chunks",
        "web_search",
    }

    configs = client.get("/agents/configs")
    assert configs.status_code == 200
    assert len(configs.json()) == 6

    # Demo 6: Tạo & đăng ký nóng Agent mới từ cấu hình YAML rồi chạy thử ngay qua /chat
    custom_yaml = """
agent:
  name: custom_calc_agent
  type: tool
  description: Agent tính toán số liệu nghiên cứu tạo động từ YAML.
  tools:
    - calculator
  memory:
    enabled: true
"""
    created = client.post("/agents/configs", json={"yaml_content": custom_yaml})
    assert created.status_code == 200
    assert created.json()["name"] == "custom_calc_agent"
    assert created.json()["type"] == "tool"

    run_custom = client.post(
        "/chat",
        json={
            "session_id": "demo-6-session",
            "agent_name": "custom_calc_agent",
            "query": "Tính 125 * 48",
        },
    )
    assert run_custom.status_code == 200
    res_body = run_custom.json()
    assert res_body["execution_id"].startswith("exec-")
    assert res_body["routed_agents"] == ["custom_calc_agent"]
    assert res_body["agent_types"] == ["tool"]
    assert "6,000" in res_body["answer"]

    # Demo 3: Upload và xóa tài liệu
    upload_resp = client.post(
        "/documents/upload",
        headers={"X-User-Id": "researcher_01"},
        files={
            "file": (
                "paper_d_custom.md",
                b"# Paper D\nAdaptive Router giam 47% chi phi token trung binh.",
                "text/markdown",
            )
        },
    )
    assert upload_resp.status_code == 200
    doc_id = upload_resp.json()["document"]["doc_id"]

    del_resp = client.delete(f"/documents/{doc_id}")
    assert del_resp.status_code == 200


def test_api_document_workflow_hitl_and_file_ids_session_state() -> None:
    """Kiểm tra Demo 4 (HITL `document_workflow` 409/approve), `file_ids` và xem trạng thái phiên."""
    client = _make_client()

    paused = client.post(
        "/chat",
        headers={"X-User-Id": "researcher_01"},
        json={
            "session_id": "api-hitl-doc-01",
            "query": "Phân tích có kiểm chứng Tài liệu B",
            "file_ids": ["doc_b_stateful_graph_rag.md"],
            "output_format": "research_report",
        },
    )
    assert paused.status_code == 200
    paused_body = paused.json()
    assert paused_body["status"] == "interrupted"
    assert paused_body["interrupt_payload"]["type"] == "report_approval"

    # Khi đang chờ duyệt, gửi tin mới vào cùng thread phải nhận 409 Conflict
    conflict = client.post(
        "/chat",
        json={"thread_id": "api-hitl-doc-01", "message": "Câu hỏi mới khi chưa duyệt"},
    )
    assert conflict.status_code == 409

    # Phê duyệt kèm chỉnh sửa nội dung báo cáo qua /chat/approve
    approved = client.post(
        "/chat/approve",
        json={
            "thread_id": "api-hitl-doc-01",
            "decision": "edit",
            "edited_report": "# Báo cáo nghiên cứu đã kiểm duyệt\nTài liệu B đạt Faithfulness 94.2%.",
        },
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "completed"
    assert "Báo cáo nghiên cứu đã kiểm duyệt" in approved.json()["answer"]

    state_resp = client.get("/agents/threads/api-hitl-doc-01/state")
    assert state_resp.status_code == 200
    assert state_resp.json()["has_pending_interrupt"] is False
