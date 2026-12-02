# Reusable AI Agent Framework — AI Research Assistant

> **Build once, configure many agents.**  
> Nền tảng AI Agent module hóa, tái sử dụng qua YAML Templates, xây dựng bám sát tài liệu chính thức của **LangGraph 1.2** (Agent Runtime), **LangChain 1.5** (Agent Framework) và **Deep Agents 0.7** (Agent Harness).

## 1. Phân tầng Kiến trúc Công nghệ

| Tầng | Công nghệ | Vai trò trong hệ thống |
| :--- | :--- | :--- |
| **Tầng 3 · Agent Harness** | **Deep Agents `0.7`** | Lập kế hoạch opt-in (`TodoListMiddleware` / `write_todos`), ủy quyền `SubAgent` cô lập ngữ cảnh (`mode="isolated"`), Virtual Filesystem (`FilesystemBackend` + `FilesystemPermission`), `SKILL.md` và `AGENTS.md`. |
| **Tầng 2 · Agent Framework** | **LangChain `1.5`** | `init_chat_model` đa nhà cung cấp (`LLMFactory`), `create_agent`, `@tool` + `ToolRuntime`, Composable Middleware (`PIIMiddleware`, `SummarizationMiddleware`, `ToolCallLimitMiddleware`, `ToolRetryMiddleware`, `ToolErrorMiddleware`), Two-Stage RAG (`BGE-M3` + `Qwen3-Reranker-8B`). |
| **Tầng 1 · Agent Runtime** | **LangGraph `1.2`** | `StateGraph`, `TypedDict` State & Reducers, Conditional Edges, phát tán song song `Send()`, `PostgresSaver` Checkpointer, `PostgresStore` Long-Term Memory, và Human-in-the-Loop (`interrupt()` / `Command(resume=...)`). |

## 2. Bộ 6 Agent Templates & 8 Cấu hình YAML Mẫu

Mọi tác nhân đều kế thừa giao diện thống nhất `BaseAgent` (`build`, `run`, `resume`, `get_state`) và được khởi tạo động qua `AgentFactory`:

| Template Class | `type` | Công nghệ | File cấu hình mẫu trong `configs/` |
| :--- | :--- | :--- | :--- |
| `BasicChatAgent` | `chat` | LangChain `create_agent` | `configs/chat.yaml` |
| `ToolCallingAgent` | `tool` | LangChain + `@tool` + Middleware | `configs/tool_assistant.yaml` |
| `RAGAgent` | `rag` | LangChain + BGE-M3 + Qwen3-Reranker | `configs/rag.yaml` |
| `WorkflowAgent` | `workflow` | LangGraph `StateGraph` (Verify/Retry/HITL) | `configs/document_workflow.yaml`, `configs/notify_hitl.yaml` |
| `MemoryAgent` | `memory` | LangGraph Checkpointer + `BaseStore` | `configs/memory_assistant.yaml` |
| `ResearchAgent` | `deep_agent` | Deep Agents v0.7 + Subagents + Virtual FS | `configs/research.yaml`, `configs/trip_planner.yaml` |

## 3. Cấu trúc Thư mục

```text
├── app/
│   ├── api/                 # FastAPI Gateway (auth, runtime, schemas, routes: chat, documents, agents)
│   ├── core/                # Settings, AgentConfig (YAML), LLMFactory, Middleware, Logger/Tracer, Exceptions
│   ├── agents/              # BaseAgent, AgentFactory, TemplateRegistry & 6 lớp Agent Templates
│   ├── graphs/              # router_graph.py, document_graph.py, research_graph.py, notify_graph.py
│   ├── tools/               # ToolRegistry, calculator_tools.py, document_tools.py, search_tools.py
│   ├── retrieval/           # VNPostBgeM3Embeddings, VNPostQwenReranker, PDF/DOCX/MD Loaders, VectorStore
│   ├── memory/              # PostgresSaver / InMemorySaver & PostgresStore / InMemoryStore
│   ├── prompts/             # PromptRegistry & các tệp System Prompt (.txt)
│   ├── services/            # Calculator AST, Open-Meteo Weather, Idempotent Notify HITL, Research Search
│   └── main.py              # FastAPI Application Entrypoint
├── configs/                 # 8 tệp cấu hình YAML khởi tạo Agent không cần viết lại code
├── workspace/               # Skills (SKILL.md), Memory (AGENTS.md), Sample Research Docs (A/B/C) & Reports
├── evaluations/             # Bộ kiểm thử 100 mẫu, chấm điểm V1–V4 & Ablation Study A1–A5
├── docs/                    # Báo cáo kỹ thuật đầy đủ 6 chương kèm sơ đồ Mermaid (TECHNICAL_REPORT.md)
├── postman/                 # Postman Collection kiểm thử toàn trình
└── tests/                   # Bộ kiểm thử tự động Unit, Routing/Workflow, Security/HITL & Integration
```

## 4. Khởi chạy & Sử dụng

### Chạy với Docker Compose (FastAPI + PostgreSQL 16 + Adminer)
```powershell
docker compose up -d --build
```
- **Swagger UI**: `http://localhost:8000/docs`
- **Adminer**: `http://localhost:8080`
- **Postman Collection**: Import `postman/vnpost_agent_lab.postman_collection.json`

### Chạy cục bộ, Kiểm thử & Thực nghiệm Đánh giá (V1–V4 + Ablation A1–A5)
```powershell
# Chạy máy chủ FastAPI cục bộ
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000

# Kiểm tra chuẩn mã nguồn & chạy toàn bộ bộ test
.\.venv\Scripts\ruff.exe format --check app evaluations tests
.\.venv\Scripts\ruff.exe check app evaluations tests
.\.venv\Scripts\python.exe -m pytest -v

# Chạy thực nghiệm 100 mẫu (xuất kết quả ra evaluations/results/latest_report.md)
.\.venv\Scripts\python.exe -m evaluations.run_evaluation --mode deterministic
```

Xem chi tiết thiết kế hệ thống, sơ đồ kiến trúc và phân tích kết quả thực nghiệm tại [docs/TECHNICAL_REPORT.md](docs/TECHNICAL_REPORT.md).
