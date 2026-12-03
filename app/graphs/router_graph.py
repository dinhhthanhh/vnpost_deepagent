"""Đồ thị Điều phối Trung tâm (Supervisor / Semantic Router Graph) bằng LangGraph 1.2."""

import json
from typing import TYPE_CHECKING, Annotated, Any, Literal, TypedDict

from langchain.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import RetryPolicy, Send
from pydantic import BaseModel, Field, ValidationError

from app.core.agent_config import Principal
from app.core.middleware import redact_sensitive_text, sanitize_internal_identifiers

if TYPE_CHECKING:
    from app.agents.base_agent import BaseAgent

SYNTHESIZE_SYSTEM_PROMPT = (
    "Bạn là bộ tổng hợp kết quả của nền tảng AI Research Assistant.\n"
    "Hãy kết hợp đầu ra từ các tác nhân chuyên biệt thành một phản hồi duy nhất, mạch lạc, có cấu trúc "
    "bằng tiếng Việt; giữ nguyên toàn bộ số liệu tính toán, kết quả tìm kiếm và nhãn trích dẫn [Nguồn: ...]."
)

WORKER_RETRY_POLICY = RetryPolicy(max_attempts=2, retry_on=(ConnectionError, TimeoutError))


class AgentTask(BaseModel):
    """Một tác vụ độc lập đã được Router làm giàu đầy đủ ngữ cảnh để giao cho Agent chuyên biệt."""

    agent_name: str = Field(
        ...,
        description=(
            "Tên tác nhân xử lý: chat_assistant, tool_assistant, rag_assistant, "
            "document_workflow, research_assistant, memory_assistant, hoặc tên agent tùy chỉnh đã đăng ký."
        ),
    )
    sub_query: str = Field(
        ...,
        min_length=1,
        description="Yêu cầu đầy đủ ngữ cảnh dành riêng cho tác nhân được chọn.",
    )


class RoutingPlan(BaseModel):
    """Đầu ra có cấu trúc của Semantic Router: độ phức tạp, tính đầy đủ và danh sách tác vụ."""

    complexity: Literal["simple", "moderate", "complex"] = Field(
        default="simple",
        description="Mức độ phức tạp của yêu cầu: simple, moderate hoặc complex.",
    )
    tasks: list[AgentTask] = Field(
        default_factory=list,
        description="Danh sách các tác vụ cần điều phối (1 tác vụ hoặc nhiều tác vụ song song).",
    )
    needs_clarification: bool = Field(
        default=False,
        description="Đặt true khi yêu cầu thiếu dữ kiện bắt buộc chưa thể thực thi.",
    )
    clarification_question: str | None = Field(
        default=None,
        description="Câu hỏi ngắn gọn đề nghị người dùng bổ sung thông tin còn thiếu.",
    )


def reduce_agent_outputs(
    existing: list[dict[str, Any]] | None,
    update: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Gom kết quả từ các nhánh `Send()` song song trong cùng lượt; truyền `None` để xóa sạch khi sang lượt mới."""
    # `validate_input_node` trả về `{"agent_outputs": None}` ở đầu mỗi lượt chat để tránh trộn kết quả lượt cũ
    if update is None:
        return []
    return [*(existing or []), *update]


class SupervisorState(TypedDict, total=False):
    """Trạng thái dùng chung của đồ thị điều phối trung tâm (Supervisor Router)."""

    messages: Annotated[list[AnyMessage], add_messages]
    principal: Principal
    target_agent: str | None
    file_ids: list[str] | None
    output_format: str | None
    plan: RoutingPlan | None
    agent_outputs: Annotated[list[dict[str, Any]], reduce_agent_outputs]
    final_answer: str


def _pick_fallback_agent(available_agents: set[str]) -> str:
    """Chọn tác nhân dự phòng khi Router không phân loại được hoặc trả về tên không tồn tại."""
    return "chat_assistant" if "chat_assistant" in available_agents else sorted(available_agents)[0]


def _trim_and_sanitize_history(
    messages: list[AnyMessage],
    router_prompt: str,
    *,
    window: int = 6,
) -> list[AnyMessage]:
    # Chỉ lấy tối đa `window` tin nhắn gần nhất và che SĐT/CCCD trước khi đưa cho LLM Router
    recent = messages[-window:] if len(messages) > window else list(messages)
    sanitized: list[AnyMessage] = [
        HumanMessage(content=redact_sensitive_text(msg.text))
        if isinstance(msg, HumanMessage)
        else msg
        for msg in recent
    ]
    return [SystemMessage(content=router_prompt), *sanitized]


def _fallback_parse_plan(raw_text: str) -> RoutingPlan | None:
    """Thử tách khối JSON đầu tiên từ văn bản thô khi structured output gặp lỗi định dạng."""
    text = raw_text.strip()
    if "{" not in text:
        return None
    snippet = text[text.find("{") : text.rfind("}") + 1]
    try:
        return RoutingPlan.model_validate(json.loads(snippet))
    except (ValueError, ValidationError):
        return None


def classify_request_with_router(
    state: SupervisorState,
    *,
    router_model: BaseChatModel,
    router_prompt: str,
    available_agents: set[str],
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """Phân loại ý định, độ phức tạp và tính đầy đủ của yêu cầu; chỉ lập kế hoạch điều phối chứ không tự trả lời."""
    messages = state.get("messages") or []
    last_text = messages[-1].text if messages else ""

    explicit_target = (state.get("target_agent") or "").strip()
    if explicit_target and explicit_target in available_agents:
        return {
            "plan": RoutingPlan(
                complexity="moderate",
                tasks=[AgentTask(agent_name=explicit_target, sub_query=last_text or "Xin chào")],
                needs_clarification=False,
            )
        }

    prompt_msgs = _trim_and_sanitize_history(messages, router_prompt)
    plan: RoutingPlan | None = None

    try:
        structured = router_model.with_structured_output(RoutingPlan)
        res = structured.invoke(prompt_msgs, config=config)
        if isinstance(res, RoutingPlan):
            plan = res
    except (ValidationError, ValueError, TypeError):
        raw_reply = router_model.invoke(prompt_msgs, config=config)
        plan = _fallback_parse_plan(raw_reply.text)

    fallback_agent = _pick_fallback_agent(available_agents)
    if plan is None or (not plan.needs_clarification and not plan.tasks):
        plan = RoutingPlan(
            complexity="simple",
            tasks=[AgentTask(agent_name=fallback_agent, sub_query=last_text or "Xin chào")],
            needs_clarification=False,
        )

    for task in plan.tasks:
        if task.agent_name not in available_agents:
            task.agent_name = fallback_agent

    if plan.needs_clarification and not plan.clarification_question:
        plan.clarification_question = (
            "Vui lòng bổ sung thông tin cụ thể (tài liệu cần phân tích, phép tính hoặc từ khóa tìm kiếm)."
        )

    return {"plan": plan}


def _enrich_worker_query(
    sub_query: str,
    *,
    file_ids: list[str] | None,
    output_format: str | None,
) -> str:
    """Đính kèm phạm vi `file_ids` và định dạng báo cáo vào câu truy vấn cho RAG/Deep Research Agent."""
    notes: list[str] = []
    if file_ids:
        notes.append(f"Chỉ tập trung phân tích các tài liệu: {', '.join(file_ids)}.")
    if output_format == "research_report":
        notes.append("Trình bày đầy đủ theo khung Báo cáo Nghiên cứu 9 mục chuẩn kèm trích dẫn nguồn.")
    elif output_format == "concise":
        notes.append("Trình bày ngắn gọn, súc tích.")
    return f"{sub_query}\n\n" + " ".join(notes) if notes else sub_query


def build_supervisor_router_graph(
    *,
    agents: dict[str, "BaseAgent"],
    router_model: BaseChatModel,
    router_prompt: str,
    checkpointer: BaseCheckpointSaver | None = None,
    protected_identifiers: tuple[str, ...] = (),
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Biên dịch đồ thị Supervisor: kiểm tra đầu vào -> phân loại -> phát tán song song -> tổng hợp câu trả lời."""
    available_names = set(agents.keys())

    def validate_input_node(state: SupervisorState) -> dict[str, Any]:
        if not isinstance(state.get("principal"), Principal):
            raise PermissionError("Thiếu thông tin định danh xác thực (Principal) tại cổng điều phối.")
        # Xóa sạch `agent_outputs` của lượt trước trước khi bắt đầu lượt điều phối mới
        return {"agent_outputs": None, "final_answer": "", "plan": None}

    def router_node(state: SupervisorState, config: RunnableConfig) -> dict[str, Any]:
        return classify_request_with_router(
            state,
            router_model=router_model,
            router_prompt=router_prompt,
            available_agents=available_names,
            config=config,
        )

    def clarify_node(state: SupervisorState) -> dict[str, Any]:
        plan = state.get("plan")
        question = (
            plan.clarification_question
            if plan and plan.clarification_question
            else "Vui lòng cung cấp thêm thông tin chi tiết để tôi thực hiện chính xác."
        )
        return {"final_answer": question, "messages": [AIMessage(content=question)]}

    def _make_template_worker(name: str, agent_obj: "BaseAgent"):
        compiled_child = agent_obj.build(attach_checkpointer=False)

        def _worker(task_input: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
            sub_query = str(task_input.get("sub_query", "")).strip()
            principal: Principal = task_input["principal"]
            history: list[AnyMessage] = list(task_input.get("history") or [])
            file_ids: list[str] = list(task_input.get("file_ids") or [])
            output_format = str(task_input.get("output_format") or "")

            effective_query = (
                _enrich_worker_query(sub_query, file_ids=file_ids, output_format=output_format)
                if agent_obj.config.type in {"rag", "deep_agent"}
                else sub_query
            )
            # Agent trò chuyện và ghi nhớ cần lịch sử hội thoại gần nhất; các agent công cụ/RAG dùng `sub_query` đã làm giàu
            input_messages = (
                [*history, HumanMessage(content=effective_query)]
                if agent_obj.config.type in {"chat", "memory"}
                else [HumanMessage(content=effective_query)]
            )
            child_cfg: RunnableConfig = {
                "configurable": config.get("configurable", {}),
                "callbacks": config.get("callbacks"),
                "metadata": config.get("metadata"),
            }
            res = compiled_child.invoke(
                {
                    "user_query": effective_query,
                    "file_ids": file_ids,
                    "output_format": output_format,
                    "messages": input_messages,
                    "principal": principal,
                },
                config=child_cfg,
                context=principal,
            )
            answer = str(res.get("final_answer") or "")
            if not answer and res.get("messages"):
                last_msg = res["messages"][-1]
                answer = last_msg.text if hasattr(last_msg, "text") else str(last_msg.content)
            return {"agent_outputs": [{"agent": name, "content": answer}]}

        return _worker

    def dispatch_tasks(state: SupervisorState) -> str | list[Send]:
        plan = state.get("plan")
        if plan is None or plan.needs_clarification or not plan.tasks:
            return "clarify"

        principal = state["principal"]
        prior_history = list((state.get("messages") or [])[:-1])[-4:]
        file_ids = list(state.get("file_ids") or [])
        output_format = str(state.get("output_format") or "")
        return [
            Send(
                task.agent_name,
                {
                    "sub_query": task.sub_query,
                    "principal": principal,
                    "history": prior_history,
                    "file_ids": file_ids,
                    "output_format": output_format,
                },
            )
            for task in plan.tasks
        ]

    def synthesize_node(state: SupervisorState, config: RunnableConfig) -> dict[str, Any]:
        outputs = state.get("agent_outputs") or []
        # Nếu chỉ có 1 tác nhân chạy, đi thẳng (pass-through) không gọi LLM thêm để tiết kiệm token và độ trễ
        if len(outputs) == 1:
            content = str(outputs[0]["content"])
            agent_type = agents[outputs[0]["agent"]].config.type if outputs[0]["agent"] in agents else ""
            # Chỉ lọc Output Guardrail cho các agent hội thoại/công cụ thông thường;
            # không chặn các agent đọc tài liệu/nghiên cứu vì tài liệu nguồn có thể chứa thuật ngữ kỹ thuật.
            single = (
                content
                if agent_type in {"rag", "workflow", "deep_agent"} or "[Nguồn:" in content
                else sanitize_internal_identifiers(content, extra_identifiers=protected_identifiers)
            )
            return {"final_answer": single, "messages": [AIMessage(content=single)]}

        sections = "\n\n".join(
            f"[{item['agent'].upper()}]\n{item['content']}" for item in outputs
        )
        original_q = state["messages"][-1].text if state.get("messages") else ""
        merged = router_model.invoke(
            [
                SystemMessage(content=SYNTHESIZE_SYSTEM_PROMPT),
                HumanMessage(
                    content=f"Yêu cầu gốc: {original_q}\n\nKết quả từ từng tác nhân:\n{sections}"
                ),
            ],
            config=config,
        )
        safe_merged = sanitize_internal_identifiers(
            merged.text,
            extra_identifiers=protected_identifiers,
        )
        return {"final_answer": safe_merged, "messages": [AIMessage(content=safe_merged)]}

    builder = StateGraph(SupervisorState)
    builder.add_node("validate_input", validate_input_node)
    builder.add_node("router", router_node)
    builder.add_node("clarify", clarify_node)

    for agent_name, agent_instance in agents.items():
        if agent_instance.config.type == "workflow" and agent_instance.config.workflow.require_human_approval:
            # Gắn trực tiếp đồ thị con (không gắn checkpointer riêng) để LangGraph lưu trạng thái interrupt()
            # vào chung checkpoint của Supervisor và nối tiếp đúng bước khi gọi Command(resume=...)
            builder.add_node(agent_name, agent_instance.build(attach_checkpointer=False))
        else:
            builder.add_node(
                agent_name,
                _make_template_worker(agent_name, agent_instance),
                retry_policy=WORKER_RETRY_POLICY,
            )

    builder.add_node("synthesize", synthesize_node)

    builder.add_edge(START, "validate_input")
    builder.add_edge("validate_input", "router")
    all_targets = ["clarify", *sorted(available_names)]
    builder.add_conditional_edges("router", dispatch_tasks, all_targets)
    for worker_node in sorted(available_names):
        builder.add_edge(worker_node, "synthesize")
    builder.add_edge("clarify", END)
    builder.add_edge("synthesize", END)

    return builder.compile(checkpointer=checkpointer)
