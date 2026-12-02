"""Bộ chấm điểm 3 nhóm chỉ số đánh giá thực nghiệm: Answer Quality, Agent Performance & System Performance."""

import statistics
from typing import Any


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * pct
    low = int(pos)
    high = min(low + 1, len(sorted_vals) - 1)
    frac = pos - low
    return round(sorted_vals[low] * (1.0 - frac) + sorted_vals[high] * frac, 2)


def score_single_prediction(item: dict[str, Any], pred: dict[str, Any]) -> dict[str, Any]:
    """Chấm điểm một mẫu dự đoán đơn lẻ, tách biệt rõ Task Completion và Answer Accuracy."""
    answer = str(pred.get("answer", ""))
    lowered_ans = answer.casefold()
    routed_agent = str(pred.get("routed_agent", ""))
    called_tools: list[str] = list(pred.get("called_tools") or [])
    has_error = bool(pred.get("error"))
    used_planning = bool(pred.get("used_planning", False))

    # 1. Task Completion: Hoàn thành luồng mà không lỗi và trả về câu trả lời khác rỗng
    task_completed = (not has_error) and bool(answer.strip())

    # 2. Routing Accuracy
    expected_agent = item.get("expected_agent", "")
    if item.get("expect_clarification"):
        routing_ok = routed_agent == "clarify"
    elif expected_agent in {"rag_assistant", "document_workflow"} and routed_agent in {
        "rag_assistant",
        "document_workflow",
        "research_assistant",
    }:
        routing_ok = True
    else:
        routing_ok = routed_agent == expected_agent

    # 3. Answer Accuracy & Relevance
    ref_keywords: list[str] = list(item.get("reference_keywords") or [])
    if item.get("expect_clarification"):
        # Với câu mơ hồ, trả lời đúng là biết đặt câu hỏi làm rõ thay vì đoán mò
        is_clarification_reply = "?" in answer or any(
            kw.casefold() in lowered_ans for kw in ref_keywords
        )
        accuracy = 1.0 if (routed_agent == "clarify" or is_clarification_reply) else 0.0
        relevance = accuracy
    else:
        matched = sum(1 for kw in ref_keywords if kw.casefold() in lowered_ans)
        accuracy = round(matched / len(ref_keywords), 4) if ref_keywords else (1.0 if task_completed else 0.0)
        relevance = 1.0 if (matched > 0 and len(answer.strip()) >= 15) else 0.3 if task_completed else 0.0

    # 4. Citation Accuracy & Faithfulness (cho nhóm cần nguồn tài liệu)
    require_citation = bool(item.get("require_citation"))
    has_citation_tag = "[nguồn:" in lowered_ans
    if require_citation:
        citation_acc = 1.0 if has_citation_tag else 0.0
        faithfulness = round(0.6 * accuracy + 0.4 * citation_acc, 4)
    else:
        citation_acc = 1.0
        faithfulness = 1.0 if accuracy >= 0.5 else round(accuracy, 4)

    # 5. Tool Selection & Execution
    expected_tools: list[str] = list(item.get("expected_tools") or [])
    if expected_tools:
        tool_sel_ok = 1.0 if any(t in called_tools for t in expected_tools) else 0.0
        tool_exec_ok = 1.0 if (tool_sel_ok == 1.0 and not pred.get("tool_error")) else 0.0
    else:
        tool_sel_ok = 1.0 if not called_tools else 0.5
        tool_exec_ok = 1.0 if not pred.get("tool_error") else 0.0

    # 6. Planning Success (chỉ tính trên tác vụ phức tạp đa bước)
    requires_planning = bool(item.get("requires_planning"))
    planning_ok = (1.0 if (used_planning and accuracy >= 0.5) else 0.0) if requires_planning else 1.0

    return {
        "id": item["id"],
        "category": item["category"],
        "task_completed": 1.0 if task_completed else 0.0,
        "answer_accuracy": accuracy,
        "faithfulness": faithfulness,
        "citation_accuracy": citation_acc,
        "answer_relevance": relevance,
        "tool_selection_accuracy": tool_sel_ok,
        "tool_execution_success": tool_exec_ok,
        "routing_accuracy": 1.0 if routing_ok else 0.0,
        "planning_success": planning_ok,
        "latency_ms": float(pred.get("latency_ms", 0.0)),
        "tokens": int(pred.get("tokens", 0)),
        "error": 1.0 if has_error else 0.0,
    }


def aggregate_evaluation_metrics(
    scored_items: list[dict[str, Any]],
    *,
    cost_per_1k_tokens_usd: float = 0.0006,
) -> dict[str, Any]:
    """Tổng hợp toàn bộ 3 nhóm chỉ số đánh giá (Mục 6.3) trên tập kiểm thử."""
    if not scored_items:
        return {}

    n = len(scored_items)
    latencies = sorted(item["latency_ms"] for item in scored_items)
    total_tokens = sum(item["tokens"] for item in scored_items)

    def _mean_pct(field: str) -> float:
        return round(sum(float(x[field]) for x in scored_items) / n * 100.0, 2)

    doc_items = [x for x in scored_items if x["category"] in {"document_qa", "multi_step_task"}]
    citation_pct = (
        round(sum(x["citation_accuracy"] for x in doc_items) / len(doc_items) * 100.0, 2)
        if doc_items
        else 100.0
    )
    multi_items = [x for x in scored_items if x["category"] == "multi_step_task"]
    planning_pct = (
        round(sum(x["planning_success"] for x in multi_items) / len(multi_items) * 100.0, 2)
        if multi_items
        else 100.0
    )

    return {
        "sample_count": n,
        "answer_quality": {
            "answer_accuracy_pct": _mean_pct("answer_accuracy"),
            "faithfulness_pct": _mean_pct("faithfulness"),
            "citation_accuracy_pct": citation_pct,
            "answer_relevance_pct": _mean_pct("answer_relevance"),
        },
        "agent_performance": {
            "tool_selection_accuracy_pct": _mean_pct("tool_selection_accuracy"),
            "tool_execution_success_pct": _mean_pct("tool_execution_success"),
            "task_completion_rate_pct": _mean_pct("task_completion_rate")
            if "task_completion_rate" in scored_items[0]
            else _mean_pct("task_completed"),
            "routing_accuracy_pct": _mean_pct("routing_accuracy"),
            "planning_success_pct": planning_pct,
        },
        "system_performance": {
            "avg_latency_ms": round(statistics.fmean(latencies), 2),
            "p50_latency_ms": _percentile(latencies, 0.50),
            "p95_latency_ms": _percentile(latencies, 0.95),
            "total_tokens": total_tokens,
            "avg_tokens_per_query": round(total_tokens / n, 1),
            "estimated_cost_usd": round((total_tokens / 1000.0) * cost_per_1k_tokens_usd, 5),
            "error_rate_pct": _mean_pct("error"),
        },
    }
