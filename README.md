# Reusable AI Agent Framework & AI Research Assistant

> **Build Once, Configure Many Agents, Orchestrate Complex Tasks.**  
> Nền tảng AI Agent module hóa, tái sử dụng qua YAML Templates, xây dựng bám sát tài liệu chính thức của **LangChain 1.5**, **LangGraph 1.2** và **Deep Agents 0.7**, tích hợp hạ tầng nội bộ VNPost (**vLLM Qwen3.8-27B**, **vLLM BGE-M3**, **vLLM Qwen3-Reranker-8B**), **Qdrant** và **PostgreSQL 16**.

## 1. Phân tầng Kiến trúc Công nghệ

| Tầng | Công nghệ | Vai trò trong hệ thống |
| :--- | :--- | :--- |
| **Tầng 3 · Agent Harness** | **Deep Agents `0.7`** | Lập kế hoạch opt-in (`TodoListMiddleware` / `write_todos`), ủy quyền `SubAgent` cô lập ngữ cảnh (`document_analyst`, `comparison_agent`, `reviewer`), Virtual Filesystem (`FilesystemBackend` + `FilesystemPermission`), `SKILL.md` và `AGENTS.md`. |
| **Tầng 2 · Agent Framework** | **LangChain `1.5`** | `init_chat_model` (`LLMFactory`), `create_agent`, `@tool` + `ToolRuntime`, Composable Middleware (`PIIMiddleware`, `SummarizationMiddleware`, `ModelCallLimitMiddleware`, `ToolCallLimitMiddleware`, `ToolRetryMiddleware`, `ToolErrorMiddleware`), Two-Stage RAG (`BGE-M3` + `Qwen3-Reranker-8B` + `QdrantVectorStore`). |
| **Tầng 1 · Agent Runtime** | **LangGraph `1.2`** | `StateGraph`, `TypedDict` State & Reducers, Conditional Edges, phát tán song song `Send()`, `PostgresSaver` Checkpointer, `PostgresStore` Long-Term Memory, và Human-in-the-Loop (`interrupt()` / `Command(resume=...)`). |

## 2. Bộ 6 Agent Templates & 6 Cấu hình YAML Chuẩn

Mọi tác nhân đều kế thừa giao diện thống nhất `BaseAgent` (`build`, `run`, `resume`, `get_state`) và được khởi tạo động qua `AgentFactory` từ `configs/*.yaml` hoặc qua API `POST /agents/configs`:

| Template Class | `type` | Công nghệ | File cấu hình trong `configs/` |
| :--- | :--- | :--- | :--- |
| `BasicChatAgent` | `chat` | LangChain `create_agent` | `configs/chat.yaml` |
| `ToolCallingAgent` | `tool` | LangChain + `@tool` (`calculator`, `web_search`) | `configs/tool_assistant.yaml` |
| `RAGAgent` | `rag` | LangChain + Qdrant + BGE-M3 + Qwen3-Reranker | `configs/rag.yaml` |
| `MemoryAgent` | `memory` | LangGraph Checkpointer + `PostgresStore` | `configs/memory_assistant.yaml` |
| `WorkflowAgent` | `workflow` | LangGraph `StateGraph` (Verify/Retry + HITL `interrupt`) | `configs/document_workflow.yaml` |
| `ResearchAgent` | `deep_agent` | Deep Agents 0.7 + 3 Subagents + Virtual FS + Skills | `configs/research.yaml` |

## 3. Cấu trúc Thư mục

```text
├── app/
│   ├── api/                 # FastAPI Gateway (auth, runtime, schemas, routes: chat, documents, agents)
│   ├── core/                # Settings, AgentConfig (YAML), LLMFactory, Middleware, TraceCallback, Exceptions
│   ├── agents/              # BaseAgent, AgentFactory, TemplateRegistry & 6 lớp Agent Templates
│   ├── graphs/              # router_graph.py, document_graph.py, research_graph.py
│   ├── tools/               # ToolRegistry, calculator_tools.py, document_tools.py, search_tools.py
│   ├── retrieval/           # VNPostBgeM3Embeddings, VNPostQwenReranker, PDF/DOCX/TXT/MD Loaders, Qdrant VectorStore
│   ├── memory/              # PostgresSaver Checkpointer & PostgresStore Long-Term Memory
│   ├── prompts/             # PromptRegistry & các tệp System Prompt (.txt)
│   ├── services/            # CalculatorService (AST), ResearchSearchService (OpenAlex)
│   └── main.py              # FastAPI Application Entrypoint
├── configs/                 # 6 tệp cấu hình YAML chuẩn cho 6 Agent Templates
├── workspace/               # Skills (SKILL.md), Memory (AGENTS.md), Sample Docs (A/B/C) & Reports
├── docs/                    # Báo cáo kỹ thuật chi tiết kèm sơ đồ Mermaid (TECHNICAL_REPORT.md)
├── postman/                 # Postman Collection đầy đủ 6 kịch bản Demo
└── tests/                   # Bộ kiểm thử tự động Unit, Routing/Workflow, Security/HITL & Integration
```

## 4. Khởi chạy & Kiểm thử

### Chạy với Docker Compose (FastAPI + PostgreSQL 16 + Qdrant + Adminer)
1. Tạo tệp `.env` từ `.env.example` và điền `POSTGRES_PASSWORD` / `DATABASE_URL` phù hợp.
2. Khởi chạy toàn bộ cụm:
```powershell
docker compose up -d --build
```
- **Swagger UI**: `http://localhost:8000/docs`
- **Qdrant Dashboard**: `http://localhost:6333/dashboard`
- **Adminer (PostgreSQL)**: `http://localhost:8080`
- **Postman Collection**: Import `postman/vnpost_agent_lab.postman_collection.json` để chạy đủ **Demo 1 → Demo 6**.

### Chạy cục bộ & Kiểm thử tự động
```powershell
# Chạy máy chủ FastAPI cục bộ (yêu cầu PostgreSQL và Qdrant đang chạy)
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000

# Kiểm tra chuẩn mã nguồn & chạy toàn bộ kiểm thử ngoại tuyến
.\.venv\Scripts\ruff.exe check app tests --ignore E501
.\.venv\Scripts\python.exe -m pytest -v
```

Xem chi tiết kiến trúc, luồng xử lý và đối chiếu 1–1 với tài liệu chính thức tại [docs/TECHNICAL_REPORT.md](docs/TECHNICAL_REPORT.md).
