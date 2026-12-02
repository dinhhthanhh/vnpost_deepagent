"""Document Analysis Workflow bằng LangGraph 1.2: Classify -> Plan -> Retrieve -> Analyze -> Compare -> Verify -> Synthesize."""

from typing import Annotated, Any, Literal, TypedDict

from langchain.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import RetryPolicy, interrupt
from pydantic import BaseModel, Field

from app.core.agent_config import Principal
from app.retrieval.vector_store import KnowledgeBaseManager

RETRIEVE_RETRY_POLICY = RetryPolicy(max_attempts=2, retry_on=(ConnectionError, TimeoutError))


class VerificationResult(BaseModel):
    """Kết quả kiểm chứng bằng chứng ở nút `verify`."""

    is_sufficient: bool = Field(description="Bằng chứng đã đủ trả lời câu hỏi hay chưa.")
    has_citations: bool = Field(description="Phân tích đã đính kèm nguồn trích dẫn hay chưa.")
    missing_aspects: str = Field(default="", description="Khía cạnh còn thiếu cần truy xuất bổ sung.")


class DocumentWorkflowState(TypedDict, total=False):
    """State dùng chung giữa các node trong Document Analysis Workflow (Mục 3.3.B)."""

    user_query: str
    messages: Annotated[list[AnyMessage], add_messages]
    principal: Principal
    intent: Literal["single_qa", "comparative", "report"]
    plan: list[str]
    documents: list[dict[str, Any]]
    analysis_results: list[str]
    comparison_summary: str
    verification: dict[str, Any]
    retry_count: int
    human_review: dict[str, Any]
    final_answer: str
    errors: list[str]


def _detect_doc_intent(query: str) -> Literal["single_qa", "comparative", "report"]:
    lowered = query.casefold()
    if any(kw in lowered for kw in ("so sánh", "đối chiếu", "ưu nhược điểm", "khác nhau", "compare")):
        return "comparative"
    if any(kw in lowered for kw in ("báo cáo", "tổng hợp", "khoảng trống", "report")):
        return "report"
    return "single_qa"


def build_document_analysis_graph(
    *,
    model: BaseChatModel,
    knowledge_base: KnowledgeBaseManager,
    system_prompt: str = "",
    max_retries: int = 2,
    enable_verification: bool = True,
    require_human_approval: bool = False,
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Biên dịch StateGraph phân tích tài liệu có kiểm chứng bằng chứng, thử lại và HITL."""

    def classify_node(state: DocumentWorkflowState) -> dict[str, Any]:
        raw_q = state.get("user_query", "").strip()
        if not raw_q and state.get("messages"):
            last = state["messages"][-1]
            raw_q = last.text if hasattr(last, "text") else str(last.content)
        intent = _detect_doc_intent(raw_q)
        return {
            "user_query": raw_q,
            "intent": intent,
            "retry_count": 0,
            "errors": [],
        }

    def plan_node(state: DocumentWorkflowState) -> dict[str, Any]:
        intent = state.get("intent", "single_qa")
        if intent == "comparative":
            steps = [
                "Truy xuất các đoạn tài liệu liên quan từ nhiều nguồn",
                "Phân tích phương pháp và số liệu từng tài liệu",
                "Đối chiếu ưu/nhược điểm và khoảng trống nghiên cứu",
                "Kiểm chứng trích dẫn và tổng hợp báo cáo so sánh",
            ]
        elif intent == "report":
            steps = [
                "Thu thập bằng chứng diện rộng từ kho tài liệu",
                "Trích xuất đóng góp chính và kết quả thực nghiệm",
                "Kiểm tra độ bao phủ thông tin và tổng hợp báo cáo có cấu trúc",
            ]
        else:
            steps = [
                "Truy xuất đoạn văn bản sát nhất với câu hỏi",
                "Phân tích và trả lời trực tiếp kèm trích dẫn nguồn",
            ]
        return {"plan": steps}

    def retrieve_node(state: DocumentWorkflowState) -> dict[str, Any]:
        query = state["user_query"]
        retries = int(state.get("retry_count", 0))
        missing = (state.get("verification") or {}).get("missing_aspects", "")
        expanded_query = f"{query} {missing}".strip() if retries > 0 and missing else query
        top_k = min(10, 4 + retries * 3)
        hits = knowledge_base.search(expanded_query, top_k=top_k)
        return {"documents": hits}

    def analyze_node(state: DocumentWorkflowState, config: RunnableConfig) -> dict[str, Any]:
        docs = state.get("documents") or []
        if not docs:
            return {
                "analysis_results": [],
                "errors": [*(state.get("errors") or []), "Không tìm thấy tài liệu phù hợp trong kho tri thức."],
            }

        context_blocks = "\n\n".join(
            f"{d.get('citation', '')}\n{d.get('content', '')}" for d in docs
        )
        prompt = [
            SystemMessage(
                content=(
                    system_prompt
                    or "Hãy phân tích nội dung tài liệu bám sát bằng chứng và giữ nguyên nhãn [Nguồn: ...]."
                )
            ),
            HumanMessage(
                content=(
                    f"Yêu cầu: {state['user_query']}\n\n"
                    f"Các đoạn tài liệu truy xuất được:\n{context_blocks}\n\n"
                    "Hãy trích xuất các luận điểm, phương pháp và số liệu quan trọng kèm trích dẫn [Nguồn: ...]."
                )
            ),
        ]
        reply = model.invoke(prompt, config=config)
        return {"analysis_results": [reply.text]}

    def compare_node(state: DocumentWorkflowState, config: RunnableConfig) -> dict[str, Any]:
        intent = state.get("intent", "single_qa")
        analyses = state.get("analysis_results") or []
        docs = state.get("documents") or []
        unique_sources = {d.get("source") for d in docs if d.get("source")}

        if intent == "single_qa" and len(unique_sources) <= 1:
            return {"comparison_summary": analyses[-1] if analyses else ""}

        joined_analysis = "\n\n".join(analyses)
        reply = model.invoke(
            [
                SystemMessage(
                    content=(
                        "Bạn là chuyên gia đối chiếu học thuật. Từ kết quả phân tích, hãy so sánh rõ "
                        "phương pháp, ưu/nhược điểm và khoảng trống nghiên cứu, giữ nguyên [Nguồn: ...]."
                    )
                ),
                HumanMessage(
                    content=f"Câu hỏi gốc: {state['user_query']}\n\nPhân tích thành phần:\n{joined_analysis}"
                ),
            ],
            config=config,
        )
        return {"comparison_summary": reply.text}

    def verify_node(state: DocumentWorkflowState) -> dict[str, Any]:
        docs = state.get("documents") or []
        draft_text = state.get("comparison_summary") or "\n".join(state.get("analysis_results") or [])
        retries = int(state.get("retry_count", 0))

        if not enable_verification:
            return {
                "verification": {
                    "is_sufficient": True,
                    "has_citations": "[Nguồn:" in draft_text,
                    "missing_aspects": "",
                }
            }

        has_docs = len(docs) > 0
        has_citations = "[Nguồn:" in draft_text or any(
            str(d.get("source", "")) in draft_text for d in docs if d.get("source")
        )
        intent = state.get("intent", "single_qa")
        unique_sources = {d.get("source") for d in docs if d.get("source")}
        needs_more_sources = (
            intent in {"comparative", "report"}
            and len(unique_sources) < 2
            and knowledge_base.document_count >= 2
        )

        is_sufficient = has_docs and has_citations and not needs_more_sources
        missing = ""
        if not has_docs:
            missing = "tổng quan phương pháp kết quả nghiên cứu"
        elif needs_more_sources:
            missing = "phương pháp ưu nhược điểm khoảng trống nghiên cứu các tài liệu A B C"
        elif not has_citations:
            missing = "nguồn trích dẫn cụ thể"

        return {
            "verification": {
                "is_sufficient": is_sufficient,
                "has_citations": has_citations,
                "missing_aspects": missing,
            },
            "retry_count": retries + (0 if is_sufficient else 1),
        }

    def route_after_verify(
        state: DocumentWorkflowState,
    ) -> Literal["retrieve", "human_approval", "synthesize"]:
        ver = state.get("verification") or {}
        retries = int(state.get("retry_count", 0))
        if not ver.get("is_sufficient", True) and retries <= max_retries:
            return "retrieve"
        if require_human_approval:
            return "human_approval"
        return "synthesize"

    def human_approval_node(state: DocumentWorkflowState) -> dict[str, Any]:
        draft_preview = state.get("comparison_summary") or "\n".join(state.get("analysis_results") or [])
        decision = interrupt(
            {
                "type": "workflow_approval",
                "query": state.get("user_query", ""),
                "draft_report": draft_preview,
                "sources": sorted({str(d.get("source", "")) for d in (state.get("documents") or [])}),
            }
        )
        return {"human_review": decision if isinstance(decision, dict) else {"decision": str(decision)}}

    def synthesize_node(state: DocumentWorkflowState, config: RunnableConfig) -> dict[str, Any]:
        review = state.get("human_review") or {}
        if review.get("decision") == "reject":
            reason = review.get("reason") or "Báo cáo phân tích bị từ chối ở bước kiểm duyệt."
            msg = f"Quy trình phân tích đã dừng theo quyết định kiểm duyệt: {reason}"
            return {"final_answer": msg, "messages": [AIMessage(content=msg)]}

        if review.get("edited_body"):
            edited = str(review["edited_body"])
            return {"final_answer": edited, "messages": [AIMessage(content=edited)]}

        docs = state.get("documents") or []
        if not docs:
            fallback = (
                "Hiện không tìm thấy tài liệu nào khớp với yêu cầu trong kho tri thức. "
                "Vui lòng tải lên tài liệu PDF/DOCX/MD qua `/documents/upload` và thử lại."
            )
            return {"final_answer": fallback, "messages": [AIMessage(content=fallback)]}

        draft = state.get("comparison_summary") or "\n".join(state.get("analysis_results") or [])
        citations = sorted({str(d.get("citation", "")) for d in docs if d.get("citation")})
        if "[Nguồn:" not in draft and citations:
            refs = "\n".join(f"- {c}" for c in citations)
            final_text = f"{draft}\n\n### Nguồn trích dẫn\n{refs}"
        else:
            final_text = draft

        return {"final_answer": final_text, "messages": [AIMessage(content=final_text)]}

    builder = StateGraph(DocumentWorkflowState)
    builder.add_node("classify", classify_node)
    builder.add_node("plan", plan_node)
    builder.add_node("retrieve", retrieve_node, retry_policy=RETRIEVE_RETRY_POLICY)
    builder.add_node("analyze", analyze_node)
    builder.add_node("compare", compare_node)
    builder.add_node("verify", verify_node)
    builder.add_node("human_approval", human_approval_node)
    builder.add_node("synthesize", synthesize_node)

    builder.add_edge(START, "classify")
    builder.add_edge("classify", "plan")
    builder.add_edge("plan", "retrieve")
    builder.add_edge("retrieve", "analyze")
    builder.add_edge("analyze", "compare")
    builder.add_edge("compare", "verify")
    builder.add_conditional_edges(
        "verify",
        route_after_verify,
        ["retrieve", "human_approval", "synthesize"],
    )
    builder.add_edge("human_approval", "synthesize")
    builder.add_edge("synthesize", END)

    return builder.compile(checkpointer=checkpointer)
