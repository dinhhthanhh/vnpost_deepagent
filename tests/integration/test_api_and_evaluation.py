"""Kiểm thử tích hợp FastAPI toàn trình (Upload tài liệu, Templates, SSE, HITL) và bộ Evaluation."""

import json

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from evaluations.run_evaluation import run_all_experiments
from tests.conftest import build_default_test_model, make_offline_kb, make_offline_services


def _make_client() -> TestClient:
    model = build_default_test_model()
    app = create_app(
        settings=Settings(database_url=None),
        model_getter=lambda _: model,
        services=make_offline_services(),
        knowledge_base=make_offline_kb(preload=True),
    )
    return TestClient(app)


def test_api_health_templates_document_upload_and_dynamic_agent() -> None:
    """Kiểm tra `/health`, `/agents/templates`, `/documents/upload`, `/agents/from-config` và `/chat`."""
    client = _make_client()

    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["indexed_documents"] >= 3
    assert "research_assistant" in body["agents"]

    tpl = client.get("/agents/templates")
    assert tpl.status_code == 200
    assert len(tpl.json()["templates"]) == 6

    configs = client.get("/agents/configs")
    assert configs.status_code == 200
    assert len(configs.json()) >= 8

    # Upload một tài liệu Markdown mới qua multipart/form-data
    upload_resp = client.post(
        "/documents/upload",
        headers={"X-User-Role": "operator"},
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

    # Tạo nóng một Agent mới từ JSON config qua `/agents/from-config`
    dyn = client.post(
        "/agents/from-config",
        headers={"X-User-Role": "manager"},
        json={
            "config": {
                "name": "instant_calc_agent",
                "type": "tool",
                "tools": ["calculator"],
                "prompt": "Luôn dùng calculator.",
            },
            "query": "Tính 4 vé 1850000 cộng 10% thuế",
            "register_globally": True,
        },
    )
    assert dyn.status_code == 200
    assert "8,140,000" in dyn.json()["answer"]

    del_resp = client.delete(f"/documents/{doc_id}", headers={"X-User-Role": "manager"})
    assert del_resp.status_code == 200


def test_api_hitl_workflow_sse_stream_and_thread_state() -> None:
    """Kiểm tra luồng HITL 409/403/approve, phát luồng SSE `/chat/stream` và xem trạng thái thread."""
    client = _make_client()

    paused = client.post(
        "/chat",
        headers={"X-User-Id": "cust_01", "X-User-Role": "customer"},
        json={"thread_id": "api-hitl-01", "message": "Gửi email báo cáo cho minh@example.com"},
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "interrupted"

    conflict = client.post(
        "/chat",
        headers={"X-User-Id": "cust_01", "X-User-Role": "customer"},
        json={"thread_id": "api-hitl-01", "message": "Câu hỏi mới khi chưa duyệt"},
    )
    assert conflict.status_code == 409

    forbidden = client.post(
        "/chat/approve",
        headers={"X-User-Id": "cust_01", "X-User-Role": "customer"},
        json={"thread_id": "api-hitl-01", "decision": "approve"},
    )
    assert forbidden.status_code == 403

    approved = client.post(
        "/chat/approve",
        headers={"X-User-Id": "op_01", "X-User-Role": "operator"},
        json={
            "thread_id": "api-hitl-01",
            "decision": "edit",
            "edited_subject": "Báo cáo đã kiểm duyệt",
        },
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "completed"
    assert "MSG-" in approved.json()["answer"]

    state_resp = client.get("/agents/threads/api-hitl-01/state")
    assert state_resp.status_code == 200
    assert state_resp.json()["has_pending_interrupt"] is False

    with client.stream(
        "POST",
        "/chat/stream",
        headers={"X-User-Role": "operator"},
        json={"thread_id": "api-sse-01", "message": "Quy đổi 500 USD sang VND"},
    ) as sse_resp:
        assert sse_resp.status_code == 200
        events = [
            json.loads(line.removeprefix("data: "))
            for line in sse_resp.iter_lines()
            if line.startswith("data: ")
        ]
    assert len(events) >= 2


def test_evaluation_suite_v1_to_v4_and_ablation_study() -> None:
    """Chạy bộ đánh giá thực nghiệm trên tập mẫu rút gọn xác nhận V4 vượt trội V1 và A5 Retry hoạt động."""
    summary = run_all_experiments(mode="deterministic", limit=25)
    v1_acc = summary["versions"]["V1_LLM_Chatbot_Baseline"]["answer_quality"]["answer_accuracy_pct"]
    v4_acc = summary["versions"]["V4_Full_Supervisor_DeepAgents"]["answer_quality"]["answer_accuracy_pct"]
    assert v4_acc > v1_acc
    a5 = summary["ablations"]["A5_Retry_vs_No_Retry_Under_Transient_Fault"]
    assert a5["with_retry_completion_pct"] == 100.0
    assert a5["without_retry_completion_pct"] == 0.0
