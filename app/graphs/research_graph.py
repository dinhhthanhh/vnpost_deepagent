"""Thư viện SubAgent chuyên biệt cho Deep Agents v0.7 (cô lập ngữ cảnh nghiên cứu & lập kế hoạch)."""

from collections.abc import Sequence

from deepagents import SubAgent

from app.core.agent_config import SubagentSpecConfig
from app.core.exceptions import ConfigurationError
from app.core.middleware import build_agent_middlewares
from app.prompts.registry import PromptRegistry
from app.tools.registry import ToolRegistry

BUILTIN_SUBAGENT_PROFILES: dict[str, SubagentSpecConfig] = {
    "document_analyst": SubagentSpecConfig(
        name="document_analyst",
        description="Đọc sâu từng tài liệu, trích xuất phương pháp đề xuất, số liệu thực nghiệm và nhãn trích dẫn nguồn.",
        prompt=(
            "Bạn là Chuyên viên Phân tích Tài liệu (Document Analyst Subagent).\n"
            "Hãy dùng `list_documents`, `document_search` và `read_document_chunks` để đọc kỹ tài liệu được giao, "
            "trích xuất chính xác phương pháp, kết quả định lượng và luôn giữ nhãn `[Nguồn: ...]`."
        ),
        tools=["document_search", "list_documents", "read_document_chunks"],
        read_scopes=["documents:read"],
        mode="isolated",
        max_steps=5,
    ),
    "comparison_agent": SubagentSpecConfig(
        name="comparison_agent",
        description="Đối chiếu ưu nhược điểm giữa nhiều phương pháp/tài liệu, tính chênh lệch số liệu và phát hiện khoảng trống nghiên cứu.",
        prompt=(
            "Bạn là Chuyên gia Đối chiếu Phương pháp (Comparison Subagent).\n"
            "Hãy so sánh trực diện các phương pháp theo độ chính xác, độ trễ, tiêu thụ token, ưu/nhược điểm "
            "và chỉ ra khoảng trống nghiên cứu. Dùng `calculator` khi cần tính tỷ lệ chênh lệch."
        ),
        tools=["document_search", "calculator"],
        read_scopes=["documents:read", "calculator:read"],
        mode="isolated",
        max_steps=5,
    ),
    "reviewer": SubagentSpecConfig(
        name="reviewer",
        description="Kiểm tra chéo tính nhất quán của báo cáo, đối chiếu bằng chứng nguồn và bổ sung tài liệu tham khảo.",
        prompt=(
            "Bạn là Chuyên gia Phản biện & Kiểm chứng (Review Subagent).\n"
            "Hãy kiểm tra xem các nhận định đã có bằng chứng nguồn `[Nguồn: ...]` đầy đủ chưa, phát hiện mâu thuẫn "
            "số liệu (nếu có) và tra cứu bổ sung qua `document_search` hoặc `web_search`."
        ),
        tools=["document_search", "web_search"],
        read_scopes=["documents:read", "search:read"],
        mode="isolated",
        max_steps=4,
    ),
    "weather_researcher": SubagentSpecConfig(
        name="weather_researcher",
        description="Thu thập dự báo thời tiết thực tế từng ngày cho điểm đến công tác từ Open-Meteo.",
        prompt=(
            "Bạn là chuyên viên tra cứu thời tiết.\n"
            "Luôn gọi `get_weather_forecast` để lấy số liệu thực tế theo thành phố và số ngày yêu cầu."
        ),
        tools=["get_weather_forecast"],
        read_scopes=["weather:read"],
        mode="isolated",
        max_steps=3,
    ),
    "budget_researcher": SubagentSpecConfig(
        name="budget_researcher",
        description="Tính toán chính xác dự toán chi phí, thuế và quy đổi ngoại tệ chuyến công tác.",
        prompt=(
            "Bạn là chuyên viên dự toán ngân sách.\n"
            "Luôn gọi `calculator` hoặc `convert_currency` cho mọi phép tính chi phí và thuế."
        ),
        tools=["calculator", "convert_currency"],
        read_scopes=["calculator:read"],
        mode="isolated",
        max_steps=4,
    ),
}


def resolve_subagents(
    specs: Sequence[str | SubagentSpecConfig],
    *,
    tool_registry: ToolRegistry,
    prompt_registry: PromptRegistry,
) -> list[SubAgent]:
    """Chuyển đổi danh sách tên hoặc cấu hình YAML thành danh sách `SubAgent` chuẩn Deep Agents 0.7."""
    compiled: list[SubAgent] = []
    for item in specs:
        if isinstance(item, str):
            if item not in BUILTIN_SUBAGENT_PROFILES:
                raise ConfigurationError(
                    f"Subagent '{item}' chưa được định nghĩa sẵn. Hỗ trợ: {sorted(BUILTIN_SUBAGENT_PROFILES)}"
                )
            cfg = BUILTIN_SUBAGENT_PROFILES[item]
        else:
            cfg = item

        sub_tools = tool_registry.resolve(
            cfg.tools,
            allowed_read_scopes=cfg.read_scopes,
        )
        sys_prompt = prompt_registry.resolve(cfg.prompt, default=cfg.description)
        subagent_def: SubAgent = {
            "name": cfg.name,
            "description": cfg.description,
            "system_prompt": sys_prompt,
            "tools": sub_tools,
            "mode": cfg.mode,
            "middleware": build_agent_middlewares(
                max_tool_calls=cfg.max_steps,
                max_model_calls=cfg.max_steps + 3,
            ),
        }
        compiled.append(subagent_def)
    return compiled
