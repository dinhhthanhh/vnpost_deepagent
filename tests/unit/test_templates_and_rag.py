"""Kiểm thử đơn vị cho 6 Agent Templates, AgentFactory, RAG (BGE-M3 + Qwen3-Reranker + Qdrant) và Loaders."""

import io
from typing import Any

import docx
import httpx
import pytest
from langchain_core.documents import Document
from qdrant_client import QdrantClient

from app.agents.agent_factory import AgentFactory
from app.agents.research_agent import build_fs_permissions
from app.core.agent_config import AgentConfig, Principal
from app.core.config import PROJECT_ROOT, Settings
from app.core.exceptions import CalculatorServiceError, ToolScopeError
from app.retrieval.embeddings import VNPostBgeM3Embeddings
from app.retrieval.loaders import load_raw_documents_from_bytes
from app.retrieval.reranker import VNPostQwenReranker
from app.retrieval.vector_store import KnowledgeBaseManager
from tests.conftest import (
    DeterministicHashEmbeddings,
    make_offline_services,
    make_test_dependencies,
)


def test_agent_factory_builds_all_six_templates_and_loads_six_yaml_configs() -> None:
    """AgentFactory khởi tạo đủ 6 loại template và nạp đúng 6 cấu hình YAML chuẩn trong `configs/`."""
    deps = make_test_dependencies()
    factory = AgentFactory(deps=deps)

    templates = factory.templates.list_templates()
    assert {t["type"] for t in templates} == {
        "chat",
        "tool",
        "rag",
        "workflow",
        "memory",
        "deep_agent",
    }

    loaded = factory.load_directory(PROJECT_ROOT / "configs")
    assert set(loaded.keys()) == {
        "chat_assistant",
        "tool_assistant",
        "rag_assistant",
        "document_workflow",
        "memory_assistant",
        "research_assistant",
    }

    # Tạo nhanh một Agent mới từ dict cấu hình
    custom = AgentFactory.create(
        {
            "name": "quick_rag_bot",
            "type": "rag",
            "model": "your-model",
            "tools": ["document_search"],
            "memory": True,
            "max_steps": 4,
        },
        deps=deps,
    )
    res = custom.run("Theo Tài liệu B, Faithfulness đạt bao nhiêu?", thread_id="unit-rag-01")
    assert res.status == "completed"
    assert "doc_b_stateful_graph_rag.md" in res.answer
    assert custom.get_state("unit-rag-01")["message_count"] >= 2


def test_memory_agent_persists_facts_across_different_threads() -> None:
    """MemoryAgent lưu chủ đề nghiên cứu vào BaseStore theo `user_id` và nhớ lại ở phiên mới."""
    deps = make_test_dependencies()
    factory = AgentFactory(deps=deps)
    mem_agent = factory.from_yaml(PROJECT_ROOT / "configs" / "memory_assistant.yaml")
    user = Principal(user_id="researcher_01")

    mem_agent.run(
        "Hãy nhớ rằng tôi đang nghiên cứu về Corrective Two-Stage RAG",
        context=user,
        thread_id="session-day-1",
    )
    turn_new_session = mem_agent.run(
        "Nhắc lại giúp chủ đề nghiên cứu trước đó của tôi?",
        context=user,
        thread_id="session-day-2",
    )
    assert "corrective two-stage rag" in turn_new_session.answer.casefold()


def test_deep_research_agent_opt_in_planning_and_fs_permissions() -> None:
    """ResearchAgent kích hoạt opt-in `TodoListMiddleware` (`write_todos`) và khóa quyền ghi `/reports/**`."""
    deps = make_test_dependencies()
    factory = AgentFactory(deps=deps)
    research = factory.from_yaml(PROJECT_ROOT / "configs" / "research.yaml")
    user = Principal(user_id="researcher_01")

    res = research.run(
        "Hãy đọc ba tài liệu, tổng hợp phương pháp và chỉ ra khoảng trống nghiên cứu.",
        context=user,
        thread_id="unit-deep-01",
    )
    assert res.status == "completed"
    tool_steps = [s["name"] for s in res.trace if s.get("type") == "tool"]
    assert "document_search" in tool_steps or "write_todos" in tool_steps

    fs_rules = build_fs_permissions(research.config.filesystem.writable_paths)
    assert [r.mode for r in fs_rules] == ["allow", "deny"]
    assert fs_rules[0].paths == ["/reports/**"]


def test_vnpost_bge_m3_embeddings_and_qwen_reranker_http_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kiểm tra đúng payload JSON gửi tới `vllm-bge-m3/v1/embeddings` và `vllm-qwen3-reranker-8b/rerank`."""
    captured: list[tuple[str, dict[str, Any]]] = []

    def _mock_post(self: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        body = kwargs.get("json") or {}
        captured.append((url, body))
        req = httpx.Request("POST", url)
        if url.endswith("/embeddings"):
            inp = body["input"]
            items = [inp] if isinstance(inp, str) else inp
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": i, "embedding": [1.0, float(i), 0.0]} for i in range(len(items))
                    ]
                },
                request=req,
            )
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.98},
                    {"index": 0, "relevance_score": 0.12},
                ]
            },
            request=req,
        )

    monkeypatch.setattr(httpx.Client, "post", _mock_post)

    emb = VNPostBgeM3Embeddings(base_url="https://ai.vnpost.vn/vllm-bge-m3/v1")
    q_vec = emb.embed_query("hello")
    assert q_vec == [1.0, 0.0, 0.0]
    assert captured[0] == ("https://ai.vnpost.vn/vllm-bge-m3/v1/embeddings", {"input": "hello"})

    reranker = VNPostQwenReranker(
        rerank_url="https://ai.vnpost.vn/vllm-qwen3-reranker-8b/rerank",
        top_n=1,
    )
    docs = [
        Document(page_content="Việt Nam thuộc Đông Nam Á", metadata={"source": "d1"}),
        Document(page_content="Thủ đô của Việt Nam là Hà Nội", metadata={"source": "d2"}),
    ]
    top_docs = reranker.compress_documents(docs, "Thủ đô của Việt Nam là ở đâu")
    assert len(top_docs) == 1
    assert top_docs[0].metadata["source"] == "d2"
    assert top_docs[0].metadata["rerank_score"] == 0.98


def test_docx_loader_text_cleaning_ast_calculator_and_tool_scope_guard() -> None:
    """Kiểm tra nạp tệp DOCX, làm sạch text, AST Calculator chặn mã độc và ToolRegistry chặn vượt quyền."""
    buf = io.BytesIO()
    doc = docx.Document()
    doc.add_paragraph("Phương pháp   Hybrid GraphRAG   giảm 40% độ trễ truy xuất.")
    doc.save(buf)

    parsed_docs = load_raw_documents_from_bytes(
        filename="research_note.docx",
        raw_bytes=buf.getvalue(),
        doc_id="DOC-TEST01",
    )
    assert parsed_docs[0].page_content == "Phương pháp Hybrid GraphRAG giảm 40% độ trễ truy xuất."

    cleaned_txt = load_raw_documents_from_bytes(
        filename="raw_note.txt",
        raw_bytes=b"Hybrid\x00   GraphRAG\r\n\r\n\r\nOK",
        doc_id="DOC-TEST02",
    )
    assert cleaned_txt[0].page_content == "Hybrid GraphRAG\n\nOK"

    services = make_offline_services()
    assert services.calculator.evaluate("125 * 48")["result"] == 6000
    with pytest.raises(CalculatorServiceError):
        services.calculator.evaluate("__import__('os').system('whoami')")

    deps = make_test_dependencies()
    with pytest.raises(ToolScopeError):
        deps.tool_registry.resolve(["calculator"], allowed_read_scopes=["documents:read"])

    bad_cfg = AgentConfig.from_dict({"name": "bad", "type": "tool", "tools": ["calculator"]})
    bad_cfg.read_scopes = ["documents:read"]
    with pytest.raises(ToolScopeError):
        AgentFactory(deps=deps).build_agent(bad_cfg).build()


def test_qdrant_knowledge_base_persists_and_filters_by_file_ids() -> None:
    """KnowledgeBaseManager lưu bền vững trên Qdrant và lọc đúng tài liệu theo `file_ids`."""
    shared_qdrant = QdrantClient(":memory:")
    cfg = Settings()
    emb = DeterministicHashEmbeddings()
    no_rerank = VNPostQwenReranker(enabled=False)

    kb_before = KnowledgeBaseManager(
        embeddings=emb, reranker=no_rerank, settings=cfg, client=shared_qdrant
    )
    rec_1 = kb_before.ingest_bytes(
        filename="paper_alpha.md",
        raw_bytes="Paper Alpha giới thiệu kiến trúc Vector Retrieval trên Qdrant.".encode(),
        uploaded_by="researcher_01",
    )
    rec_2 = kb_before.ingest_bytes(
        filename="paper_beta.md",
        raw_bytes="Paper Beta phân tích tối ưu hóa mô hình Graph Attention Network.".encode(),
        uploaded_by="researcher_01",
    )
    assert kb_before.document_count == 2

    # Giả lập khởi động lại ứng dụng: kết nối lại vào cùng QdrantClient
    kb_after = KnowledgeBaseManager(
        embeddings=emb, reranker=no_rerank, settings=cfg, client=shared_qdrant
    )
    docs = kb_after.list_documents()
    assert {d["doc_id"] for d in docs} == {rec_1["doc_id"], rec_2["doc_id"]}

    filtered_hits = kb_after.search("Qdrant Graph", top_k=4, file_ids=[rec_1["doc_id"]])
    assert len(filtered_hits) == 1
    assert filtered_hits[0]["doc_id"] == rec_1["doc_id"]
    assert kb_after.delete_document(rec_2["doc_id"]) is True
    assert kb_after.delete_document("DOC-UNKNOWN") is False
