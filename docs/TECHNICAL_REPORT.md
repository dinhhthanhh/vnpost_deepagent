# Báo Cáo Kỹ Thuật — Reusable AI Agent Framework & AI Research Assistant

> **Mục tiêu tài liệu:** Trình bày đầy đủ kiến trúc module hóa, luồng thực thi từ API đến từng node đồ thị, cơ chế RAG hai pha trên Qdrant, quy trình Workflow HITL và cách mở rộng bộ **6 Agent Templates** bám sát đặc tả [PROJECT_SPECIFICATION.md](../PROJECT_SPECIFICATION.md) và tài liệu chính thức của **LangChain 1.5**, **LangGraph 1.2**, **Deep Agents 0.7**.

---

## 1. Kiến trúc tổng thể 3 tầng công nghệ

Hệ thống phân tách rõ trách nhiệm của 3 thư viện thay vì dựng 3 hệ thống tách rời:

```mermaid
flowchart TB
    User["User / Postman / Swagger"] --> API["FastAPI Gateway\n(/chat · /chat/approve · /documents · /agents)"]
    API --> Runtime["FrameworkRuntime\n(Persistence · Qdrant · AgentFactory · Supervisor)"]
    Runtime --> Router["LangGraph Supervisor Router\n(validate_input -> router -> Send() -> synthesize)"]

    Router --> LC["LangChain 1.5 Agents\n(chat · tool · rag)"]
    Router --> LG["LangGraph 1.2 Workflows\n(memory · document_workflow + HITL)"]
    Router --> DA["Deep Agents 0.7 Harness\n(research_assistant + TodoList + Virtual FS + Skills)"]

    DA --> Sub1["document_analyst"]
    DA --> Sub2["comparison_agent"]
    DA --> Sub3["reviewer"]

    LC --> Shared["Shared Layer\nToolRegistry · Qdrant RAG (BGE-M3 + Qwen3-Reranker) · PostgreSQL (Checkpointer + Store)"]
    LG --> Shared
    Sub1 --> Shared
    Sub2 --> Shared
    Sub3 --> Shared
```

### Bản đồ công nghệ theo từng module

| Tầng | Thành phần chính | Module trong `app/` | Chức năng |
| :--- | :--- | :--- | :--- |
| **LangChain 1.5** | `init_chat_model` | `app/core/llm_factory.py` | Khởi tạo LLM tập trung (`vLLM Qwen3.8-27B`, hồ sơ `fast` và `reasoning`) |
| **LangChain 1.5** | `create_agent`, `@tool`, `ToolRuntime` | `app/agents/{chat,tool,rag}_agent.py`, `app/tools/` | Xây 3 template ReAct và 4 nhóm công cụ (`calculator`, `document_search`, `read_document_chunks`/`list_documents`, `web_search`) |
| **LangChain 1.5** | Composable Middleware | `app/core/middleware.py` | `PIIMiddleware`, `SummarizationMiddleware`, `TodoListMiddleware`, `ModelCallLimitMiddleware`, `ToolCallLimitMiddleware`, `ToolRetryMiddleware`, `ToolErrorMiddleware` + Output Guardrail |
| **LangChain 1.5** | `with_structured_output`, `BaseCallbackHandler` | `app/graphs/router_graph.py`, `app/core/logger.py` | Ép đầu ra `RoutingPlan` của Router và ghi `TraceCallback` (token, latency, từng bước) |
| **LangChain 1.5** | `Embeddings`, `BaseDocumentCompressor`, `QdrantVectorStore` | `app/retrieval/` | Đọc/làm sạch/chia đoạn PDF/DOCX/TXT/MD, nhúng BGE-M3, lưu Qdrant, xếp hạng lại bằng Qwen3-Reranker-8B |
| **LangGraph 1.2** | `StateGraph`, `Send()`, Custom Reducer, `RetryPolicy` | `app/graphs/router_graph.py` | Điều phối đa tác nhân song song, làm rõ yêu cầu mơ hồ (`clarify`), tổng hợp `pass_through` / `llm_merge` |
| **LangGraph 1.2** | `StateGraph`, `interrupt()`, `Command(resume=...)` | `app/graphs/document_graph.py`, `app/api/routes/chat.py` | Quy trình 8 bước phân tích tài liệu có `verify → retrieve` retry và dừng duyệt báo cáo HITL |
| **LangGraph 1.2** | `PostgresSaver`, `PostgresStore`, `JsonPlusSerializer` | `app/memory/checkpointer.py`, `app/agents/memory_agent.py` | Lưu trạng thái phiên ngắn hạn, khôi phục workflow sau restart và lưu trí nhớ dài hạn theo `user_id` |
| **Deep Agents 0.7** | `create_deep_agent`, `SubAgent`, `FilesystemBackend`, `FilesystemPermission` | `app/agents/research_agent.py`, `app/graphs/research_graph.py` | Lập kế hoạch `write_todos`, ủy quyền 3 subagent cô lập ngữ cảnh, đọc `/skills/` & `/memory/AGENTS.md`, khóa chỉ cho ghi `/reports/**` |

---

## 2. Luồng thực thi chi tiết (Startup → Chat → HITL Resume)

### 2.1. Vòng đời khởi động (`app/main.py` → `app/api/runtime.py`)
1. `get_settings()` đọc cấu hình từ `.env` (`LLM_*`, `EMBEDDING_*`, `RERANKER_*`, `QDRANT_*`, `DATABASE_URL`).
2. `create_persistence()` mở `ConnectionPool` PostgreSQL, chạy `PostgresSaver.setup()` và `PostgresStore.setup()`.
3. `ServiceHub()` khởi tạo `CalculatorService` (AST) và `ResearchSearchService` (OpenAlex).
4. `KnowledgeBaseManager()` kết nối Qdrant, tự tạo collection nếu chưa tồn tại và nạp sẵn tài liệu mẫu trong `workspace/sample_docs/` (không nạp trùng tên file đã có).
5. `AgentFactory` nạp 6 tệp YAML trong `configs/` thành 6 đối tượng `BaseAgent`.

### 2.2. Luồng xử lý `POST /chat` và `POST /chat/approve`
1. `resolve_principal()` trích xuất `X-User-Id` (dùng làm khóa namespace cho `MemoryAgent` và xác thực ngữ cảnh chạy công cụ).
2. `has_pending_interrupt(graph, thread_id)` kiểm tra qua `get_state(..., subgraphs=True)`: nếu phiên đang treo chờ duyệt → trả HTTP `409 Conflict`.
3. `Supervisor` chạy `validate_input` (xóa sạch `agent_outputs` lượt trước) → `router` (che PII, phân loại ra `RoutingPlan`) → `dispatch_tasks`:
   - Thiếu thông tin → `clarify` → `END`.
   - Đủ thông tin → phát tán `Send(agent_name, {sub_query, principal, history, file_ids, output_format})`.
4. Với **`document_workflow`** (`require_human_approval: true`):
   - Được gắn trực tiếp dưới dạng **Compiled Subgraph** (`checkpointer=None`) để dùng chung `PostgresSaver` của Supervisor.
   - Chạy `classify` → `plan` → `retrieve` (lọc theo `file_ids` nếu có) → `analyze` → `compare` → `verify` (tự động quay lại `retrieve` nếu thiếu trích dẫn/nguồn trong giới hạn `max_retries`) → **`human_approval` (`interrupt()`)**.
   - API trả `status: "interrupted"` kèm `interrupt_payload` chứa `draft_report` và `sources`.
   - Người dùng gọi `POST /chat/approve` với `decision: "approve" | "edit" | "reject"` (và `edited_report` nếu sửa) → `Command(resume=...)` đánh thức đúng nút `human_approval`, sang `synthesize` chốt báo cáo cuối mà không chạy lại các bước trước.
5. Với **`research_assistant`** (`deep_agent`):
   - Lập danh sách nhiệm vụ (`write_todos`), đọc kỹ năng trong `/skills/`, ủy quyền cho `document_analyst`, `comparison_agent`, `reviewer` và xuất **Báo cáo Nghiên cứu đủ 9 mục chuẩn** kèm trích dẫn `[Nguồn: ...]`.

---

## 3. Bộ 6 Agent Templates & Cơ chế mở rộng không sửa lõi

Mọi Agent đều được khai báo bằng YAML/JSON qua `AgentConfig` (`app/core/agent_config.py`) và khởi tạo bởi `AgentFactory`:
- **Thêm Agent bằng file**: Đặt thêm tệp `.yaml` vào thư mục `configs/`.
- **Thêm Agent động qua API (Demo 6)**: Gửi cấu hình YAML/JSON tới `POST /agents/configs`. Hệ thống tự động validate schema, kiểm tra quyền công cụ (`ToolRegistry`), biên dịch thử và đăng ký vào `runtime.agents` để chạy ngay trên `POST /chat`.

---

## 4. Pipeline RAG hai pha trên Qdrant

```mermaid
flowchart LR
    File["PDF / DOCX / TXT / MD"] --> Load["Loader + Text Cleaning\n(loaders.py)"]
    Load --> Split["RecursiveCharacterTextSplitter\n(900 chars, overlap 150)\n+ [Nguồn: file, trang, chunk]"]
    Split --> Emb["VNPost BGE-M3\n(/v1/embeddings)"]
    Emb --> Qdrant["QdrantVectorStore\n(Cosine · UUIDv5 chống trùng)"]
    Query["User Query + file_ids"] --> Qdrant
    Qdrant -->|"Top fetch_k"| Rerank["VNPost Qwen3-Reranker-8B\n(/rerank · thread-safe model_copy)"]
    Rerank -->|"Top k + Citation"| Agent["RAG / Workflow / Research Agent"]
```

---

## 5. Danh sách API chuẩn của hệ thống

| Method | Endpoint | Mục đích |
| :--- | :--- | :--- |
| `GET` | `/health` | Kiểm tra trạng thái LLM, Reranker, PostgreSQL, Qdrant và danh sách Agent |
| `GET` | `/agents/templates` | Liệt kê 6 Agent Template và danh sách Tool dùng chung |
| `GET` | `/agents/configs` | Liệt kê các Agent đang hoạt động |
| `POST` | `/agents/configs` | Tạo & đăng ký nóng Agent mới từ cấu hình YAML/JSON (**Demo 6**) |
| `GET` | `/agents/threads/{thread_id}/state` | Kiểm tra trạng thái phiên và cờ đang chờ duyệt HITL |
| `GET` | `/documents` | Liệt kê toàn bộ tài liệu đã lập chỉ mục trên Qdrant |
| `POST` | `/documents/upload` | Tải lên PDF/DOCX/TXT/MD vào kho Qdrant (**Demo 3**) |
| `DELETE` | `/documents/{doc_id}` | Xóa tài liệu khỏi Qdrant |
| `POST` | `/chat` | Chat / Điều phối đa Agent / Chạy thẳng `agent_name` (hỗ trợ `session_id`, `query`, `file_ids`, `output_format`) |
| `POST` | `/chat/approve` | Phê duyệt / Chỉnh sửa / Từ chối phiên đang dừng ở `interrupt()` (**Demo 4**) |
