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
from app.core.middleware import redact_sensitive_text

if TYPE_CHECKING:
    from app.agents.base_agent import BaseAgent

SYNTHESIZE_SYSTEM_PROMPT = (
    "Bạn là bộ tổng hợp kết quả của nền tảng AI Research Assistant.\n"
    "Hãy kết hợp đầu ra từ các tác nhân chuyên biệt thành một phản hồi duy nhất, mạch lạc, có cấu trúc "
    "bằng tiếng Việt; giữ nguyên toàn bộ số liệu tính toán, dự báo thời tiết, mã thông báo và nhãn trích dẫn [Nguồn: ...]."
)

WORKER_RETRY_POLICY = RetryPolicy(max_attempts=2, retry_on=(ConnectionError, TimeoutError))


class AgentTask(BaseModel):
    """Một tác vụ độc lập đã được Router làm giàu đầy đủ ngữ cảnh để giao cho Agent chuyên biệt."""

    agent_name: str = Field(
        ...,
        description=(
            "Tên tác nhân xử lý: chat_assistant, tool_assistant, rag_assistant, "
            "document_workflow, research_assistant, notify_hitl, memory_assistant, hoặc trip_planner."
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
    """Gom kết quả từ các nhánh `Send()` song song trong cùng lượt và xóa sạch ở đầu lượt mới."""
    if update is None:
        return []
    return [*(existing or []), *update]


class SupervisorState(TypedDict, total=False):
    """Trạng thái của đồ thị điều phối trung tâm (Supervisor Router)."""

    messages: Annotated[list[AnyMessage], add_messages]
    principal: Principal
    target_agent: str | None
    plan: RoutingPlan | None
    agent_outputs: Annotated[list[dict[str, Any]], reduce_agent_outputs]
    final_answer: str


def _trim_and_sanitize_history(
    messages: list[AnyMessage],
    router_prompt: str,
    *,
    window: int = 6,
) -> list[AnyMessage]:
    recent = messages[-window:] if len(messages) > window else list(messages)
    sanitized: list[AnyMessage] = [
        HumanMessage(content=redact_sensitive_text(msg.text))
        if isinstance(msg, HumanMessage)
        else msg
        for msg in recent
    ]
    return [SystemMessage(content=router_prompt), *sanitized]


def _fallback_parse_plan(raw_text: str) -> RoutingPlan | None:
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
    """Phân loại ý định, độ phức tạp và tính đầy đủ của yêu cầu; không tự xử lý nghiệp vụ."""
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

    if plan is None or (not plan.needs_clarification and not plan.tasks):
        default_agent = "chat_assistant" if "chat_assistant" in available_agents else sorted(available_agents)[0]
        plan = RoutingPlan(
            complexity="simple",
            tasks=[AgentTask(agent_name=default_agent, sub_query=last_text or "Xin chào")],
            needs_clarification=False,
        )

    for task in plan.tasks:
        if task.agent_name not in available_agents:
            task.agent_name = (
                "chat_assistant" if "chat_assistant" in available_agents else sorted(available_agents)[0]
            )

    if plan.needs_clarification and not plan.clarification_question:
        plan.clarification_question = (
            "Vui lòng bổ sung thông tin cụ thể (tài liệu, địa điểm, phép tính hoặc email người nhận)."
        )

    return {"plan": plan}


def build_supervisor_router_graph(
    *,
    agents: dict[str, "BaseAgent"],
    router_model: BaseChatModel,
    router_prompt: str,
    checkpointer: BaseCheckpointSaver | None = None,
    enable_router: bool = True,
    default_agent_when_no_router: str = "tool_assistant",
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Biên dịch đồ thị Supervisor kết nối Semantic Router với toàn bộ các Agent Templates."""
    available_names = set(agents.keys())

    def validate_input_node(state: SupervisorState) -> dict[str, Any]:
        if not isinstance(state.get("principal"), Principal):
            raise PermissionError("Thiếu thông tin định danh xác thực (Principal) tại cổng điều phối.")
        return {"agent_outputs": None, "final_answer": "", "plan": None}

    def router_node(state: SupervisorState, config: RunnableConfig) -> dict[str, Any]:
        if not enable_router:
            last_q = state["messages"][-1].text if state.get("messages") else ""
            chosen = (
                default_agent_when_no_router
                if default_agent_when_no_router in available_names
                else sorted(available_names)[0]
            )
            return {
                "plan": RoutingPlan(
                    complexity="moderate",
                    tasks=[AgentTask(agent_name=chosen, sub_query=last_q)],
                    needs_clarification=False,
                )
            }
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

    def denied_node(task_input: dict[str, Any]) -> dict[str, Any]:
        agent_name = str(task_input.get("agent_name", ""))
        principal: Principal = task_input["principal"]
        msg = (
            f"Vai trò `{principal.role}` không có quyền sử dụng tác nhân `{agent_name}`. "
            "Vui lòng liên hệ nhân viên vận hành (operator) hoặc quản lý (manager)."
        )
        return {"agent_outputs": [{"agent": agent_name, "content": msg}]}

    def _make_template_worker(name: str, agent_obj: "BaseAgent"):
        compiled_child = agent_obj.build(attach_checkpointer=False)

        def _worker(task_input: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
            sub_query = str(task_input.get("sub_query", "")).strip()
            principal: Principal = task_input["principal"]
            history: list[AnyMessage] = list(task_input.get("history") or [])
            input_messages = (
                [*history, HumanMessage(content=sub_query)]
                if agent_obj.config.type in {"chat", "memory"}
                else [HumanMessage(content=sub_query)]
            )
            child_cfg: RunnableConfig = {
                "configurable": config.get("configurable", {}),
                "callbacks": config.get("callbacks"),
                "metadata": config.get("metadata"),
            }
            res = compiled_child.invoke(
                {
                    "user_query": sub_query,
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
        sends: list[Send] = []
        for task in plan.tasks:
            agent_obj = agents[task.agent_name]
            role_ok = principal.can_access_agent(task.agent_name) and (
                principal.role in agent_obj.config.allowed_roles
            )
            if not role_ok:
                sends.append(
                    Send("denied", {"agent_name": task.agent_name, "principal": principal})
                )
            else:
                sends.append(
                    Send(
                        task.agent_name,
                        {
                            "sub_query": task.sub_query,
                            "principal": principal,
                            "history": prior_history,
                        },
                    )
                )
        return sends

    def synthesize_node(state: SupervisorState, config: RunnableConfig) -> dict[str, Any]:
        outputs = state.get("agent_outputs") or []
        if len(outputs) == 1:
            single = str(outputs[0]["content"])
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
        return {"final_answer": merged.text, "messages": [AIMessage(content=merged.text)]}

    builder = StateGraph(SupervisorState)
    builder.add_node("validate_input", validate_input_node)
    builder.add_node("router", router_node)
    builder.add_node("clarify", clarify_node)
    builder.add_node("denied", denied_node)

    for agent_name, agent_instance in agents.items():
        if agent_instance.config.type == "workflow" and agent_instance.config.workflow.graph_name == "notify_hitl":
            # Gắn trực tiếp CompiledSubgraph (checkpointer=None) để LangGraph bảo toàn trạng thái con khi interrupt/resume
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
    all_targets = ["clarify", "denied", *sorted(available_names)]
    builder.add_conditional_edges("router", dispatch_tasks, all_targets)
    for worker_node in ("denied", *sorted(available_names)):
        builder.add_edge(worker_node, "synthesize")
    builder.add_edge("clarify", END)
    builder.add_edge("synthesize", END)

    return builder.compile(checkpointer=checkpointer)
