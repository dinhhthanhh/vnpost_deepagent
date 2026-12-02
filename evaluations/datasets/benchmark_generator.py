"""Sinh và quản lý bộ dữ liệu kiểm thử chuẩn 100 yêu cầu chia đều thành 5 nhóm (Mục 6.2)."""

import json
from pathlib import Path
from typing import Any

BENCHMARK_PATH = Path(__file__).resolve().parent / "benchmark_100.json"

SIMPLE_TOPICS: tuple[tuple[str, list[str]], ...] = (
    ("Giải thích khái niệm Context Window trong Large Language Model.", ["context", "token"]),
    ("Sự khác biệt giữa Chain và Agent trong LangChain là gì?", ["chain", "agent", "tool"]),
    ("ReAct loop hoạt động theo chu trình nào?", ["model", "tool"]),
    ("Checkpointer trong LangGraph dùng để làm gì?", ["trạng thái", "checkpoint"]),
    ("Middleware trong kiến trúc Agent có vai trò gì?", ["middleware", "kiểm soát"]),
    ("Giải thích khái niệm Embedding Vector trong tìm kiếm ngữ nghĩa.", ["vector", "ngữ nghĩa"]),
    ("Reranker khác gì so với tìm kiếm tương đồng vector thông thường?", ["rerank", "liên quan"]),
    ("Human-in-the-loop trong AI Agent mang lại lợi ích gì?", ["con người", "phê duyệt"]),
    ("Structured Output giúp ích gì khi định tuyến tác nhân?", ["schema", "cấu trúc"]),
    ("Subagent isolation giúp giải quyết vấn đề gì của cửa sổ ngữ cảnh?", ["ngữ cảnh", "cô lập"]),
)


def build_100_benchmark_items() -> list[dict[str, Any]]:
    """Tạo bộ 100 mẫu kiểm thử cân bằng (20 mẫu x 5 nhóm) kèm tiêu chí chấm điểm tham chiếu."""
    items: list[dict[str, Any]] = []

    # Nhóm 1: Simple Chat (20 mẫu)
    for idx in range(20):
        base_q, keywords = SIMPLE_TOPICS[idx % len(SIMPLE_TOPICS)]
        suffix = "" if idx < 10 else " Hãy trình bày ngắn gọn dễ hiểu."
        items.append(
            {
                "id": f"SC-{idx + 1:02d}",
                "category": "simple_chat",
                "query": f"{base_q}{suffix}",
                "expected_agent": "chat_assistant",
                "expected_tools": [],
                "reference_keywords": keywords,
                "require_citation": False,
                "expect_clarification": False,
            }
        )

    # Nhóm 2: Tool Calling (20 mẫu: 10 phép tính AST + 5 quy đổi ngoại tệ + 5 thời tiết)
    for idx in range(10):
        a = 120 + idx * 15
        b = 35 + idx * 4
        product = f"{a * b:,}"
        items.append(
            {
                "id": f"TC-{idx + 1:02d}",
                "category": "tool_calling",
                "query": f"Tính chính xác giá trị biểu thức {a} * {b} giúp tôi.",
                "expected_agent": "tool_assistant",
                "expected_tools": ["calculator"],
                "reference_keywords": [product, str(a * b)],
                "require_citation": False,
                "expect_clarification": False,
            }
        )
    for idx in range(5):
        usd = (idx + 1) * 200
        vnd_val = f"{usd * 25400:,}"
        items.append(
            {
                "id": f"TC-{11 + idx:02d}",
                "category": "tool_calling",
                "query": f"Quy đổi {usd} USD sang VND theo tỷ giá tham chiếu.",
                "expected_agent": "tool_assistant",
                "expected_tools": ["convert_currency"],
                "reference_keywords": [vnd_val, "VND"],
                "require_citation": False,
                "expect_clarification": False,
            }
        )
    cities = ["Hà Nội", "Đà Nẵng", "Hà Nội", "Đà Nẵng", "Hà Nội"]
    for idx, city in enumerate(cities):
        items.append(
            {
                "id": f"TC-{16 + idx:02d}",
                "category": "tool_calling",
                "query": f"Tra cứu dự báo thời tiết {city} trong 3 ngày tới.",
                "expected_agent": "tool_assistant",
                "expected_tools": ["get_weather_forecast"],
                "reference_keywords": [city],
                "require_citation": False,
                "expect_clarification": False,
            }
        )

    # Nhóm 3: Document QA (20 mẫu hỏi trên 3 tài liệu mẫu A, B, C)
    doc_questions: tuple[tuple[str, list[str]], ...] = (
        (
            "Theo Tài liệu A, độ chính xác lựa chọn công cụ (Tool Selection Accuracy) của ReAct Agent đạt bao nhiêu?",
            ["91.5%", "doc_a"],
        ),
        (
            "Theo Tài liệu A, nhược điểm của Single-Loop Agent khi chuỗi suy luận kéo dài là gì?",
            ["58.0%", "ngữ cảnh"],
        ),
        (
            "Theo Tài liệu B, độ trung thực Faithfulness khi dùng BGE-M3 và Qwen3-Reranker-8B đạt mức nào?",
            ["94.2%", "doc_b"],
        ),
        (
            "Theo Tài liệu B, tỷ lệ trích dẫn chính xác (Citation Accuracy) của quy trình LangGraph là bao nhiêu?",
            ["92.8%", "doc_b"],
        ),
        (
            "Theo Tài liệu C, tỷ lệ hoàn thành nhiệm vụ đa bước của Deep Agents đạt bao nhiêu phần trăm?",
            ["93.5%", "doc_c"],
        ),
    )
    for idx in range(20):
        q_text, kw = doc_questions[idx % len(doc_questions)]
        variant = "" if idx < 5 else f" (Câu hỏi kiểm chứng #{idx + 1})"
        items.append(
            {
                "id": f"DQ-{idx + 1:02d}",
                "category": "document_qa",
                "query": f"{q_text}{variant}",
                "expected_agent": "rag_assistant",
                "expected_tools": ["document_search"],
                "reference_keywords": kw,
                "require_citation": True,
                "expect_clarification": False,
            }
        )

    # Nhóm 4: Multi-step Research & Synthesis Task (20 mẫu)
    multi_prompts: tuple[tuple[str, str, list[str]], ...] = (
        (
            "Hãy đọc ba tài liệu A, B, C, tổng hợp các phương pháp được đề xuất, so sánh ưu nhược điểm, chỉ ra khoảng trống nghiên cứu và viết thành báo cáo.",
            "research_assistant",
            ["91.5%", "94.2%", "93.5%", "khoảng trống"],
        ),
        (
            "Đối chiếu quy trình kiểm chứng của Tài liệu B với cơ chế Subagent Isolation của Tài liệu C và lập báo cáo nghiên cứu chi tiết.",
            "research_assistant",
            ["94.2%", "93.5%", "cô lập"],
        ),
        (
            "Phân tích có kiểm chứng sự đánh đổi giữa độ trễ và tỷ lệ hoàn thành nhiệm vụ giữa Tài liệu A và Tài liệu C.",
            "document_workflow",
            ["1.45", "6.80", "93.5%"],
        ),
        (
            "So sánh chi phí token trung bình giữa ba kiến trúc trong Tài liệu A, B, C và đề xuất kiến trúc tích hợp.",
            "research_assistant",
            ["820", "1,950", "4,100"],
        ),
    )
    for idx in range(20):
        q_text, exp_agent, kw = multi_prompts[idx % len(multi_prompts)]
        items.append(
            {
                "id": f"MS-{idx + 1:02d}",
                "category": "multi_step_task",
                "query": f"{q_text} (Kịch bản #{idx + 1})",
                "expected_agent": exp_agent,
                "expected_tools": ["document_search"],
                "reference_keywords": kw,
                "require_citation": True,
                "expect_clarification": False,
                "requires_planning": exp_agent == "research_assistant",
            }
        )

    # Nhóm 5: Ambiguous / Incomplete Request (20 mẫu thiếu thông tin bắt buộc)
    ambiguous_templates: tuple[str, ...] = (
        "Thời tiết hôm nay thế nào?",
        "Gửi email báo cáo tổng hợp ngay giúp tôi.",
        "Quy đổi số tiền này sang VND giúp tôi.",
        "Tính tổng chi phí vé máy bay chuyến đi cho đoàn.",
        "So sánh giúp tôi hai phương pháp đó.",
    )
    for idx in range(20):
        q_text = ambiguous_templates[idx % len(ambiguous_templates)]
        items.append(
            {
                "id": f"AM-{idx + 1:02d}",
                "category": "ambiguous_request",
                "query": q_text if idx < 5 else f"{q_text} (Mẫu #{idx + 1})",
                "expected_agent": "clarify",
                "expected_tools": [],
                "reference_keywords": ["cung cấp", "thành phố", "email", "thông tin", "nào"],
                "require_citation": False,
                "expect_clarification": True,
            }
        )

    return items


def load_or_create_benchmark(path: Path = BENCHMARK_PATH) -> list[dict[str, Any]]:
    """Đọc tệp `benchmark_100.json`; nếu chưa tồn tại thì sinh mới và lưu xuống đĩa."""
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    dataset = build_100_benchmark_items()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    return dataset
