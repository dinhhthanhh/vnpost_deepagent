# Báo cáo kỹ thuật — Reusable AI Agent Framework

**Thiết kế và xây dựng nền tảng AI Agent có khả năng điều phối tác vụ và tái sử dụng thông qua LangChain, LangGraph và Deep Agents.**

## 1. Giới thiệu
Chatbot truyền thống chỉ trả lời dựa trên hội thoại. Bài toán thực tế (đọc, so sánh nhiều tài liệu, viết báo cáo) cần công cụ, workflow có trạng thái và phân công đa agent. Dự án xây một framework "build once, configure many agents"; sản phẩm demo là **AI Research Assistant**.

## 2. Cơ sở công nghệ
| Tầng | Công nghệ | Dùng trong dự án |
| :--- | :--- | :--- |
| Harness | Deep Agents 0.7 | `create_deep_agent`, `TodoListMiddleware` (opt-in), `SubAgent`, `FilesystemBackend`, skills |
| Framework | LangChain 1.5 | `create_agent`, `@tool`, `init_chat_model`, middleware, RAG |
| Runtime | LangGraph 1.2 | `StateGraph`, `Send()`, `interrupt()`, `PostgresSaver`, `PostgresStore` |

## 3. Kiến trúc
```mermaid
flowchart TD
    UI[Client / Postman] --> API[FastAPI]
    API --> SUP[Supervisor Router - LangGraph]
    SUP -->|clarify| END1[Hỏi lại]
    SUP --> CHAT[chat_assistant]
    SUP --> TOOL[tool_assistant]
    SUP --> RAG[rag_assistant]
    SUP --> WF[document_workflow]
    SUP --> RES[research_assistant - Deep Agents]
    SUP --> HITL[notify_hitl]
    SUP --> MEM[memory_assistant]
    RES --> SA1[document_analyst]
    RES --> SA2[comparison_agent]
    RES --> SA3[reviewer]
    TOOL & RAG & RES --> TL[Shared ToolRegistry]
    RAG --> VS[BGE-M3 + Qwen3-Reranker]
    SUP --> PG[(PostgreSQL: Checkpointer + Store)]
```

Document Workflow: `classify → plan → retrieve → analyze → compare → verify → (retrieve lại | human_approval | synthesize)`.

## 4. Triển khai
- `BaseAgent` (`build/run/resume/get_state`) + `AgentFactory` + `TemplateRegistry`; 6 template: chat, tool, rag, workflow, memory, deep_agent.
- 8 file YAML trong `configs/` khởi tạo agent không cần viết lại code; có thể tạo nóng qua `POST /agents/from-config`.
- Tool dùng chung có kiểm soát scope (`ToolRegistry.resolve`), calculator dùng AST (không `eval`).
- Middleware: PII (SĐT/CCCD), giới hạn số lần gọi model/tool, retry, bọc lỗi tool, summarization.
- RAG hai pha: BGE-M3 embeddings → Qwen3-Reranker-8B, có fallback cục bộ khi offline.

## 5. Thực nghiệm
Chạy `python -m evaluations.run_evaluation` để sinh `evaluations/results/latest_report.md`: 100 yêu cầu (5 nhóm × 20), so sánh V1–V4 và ablation A1–A5.

> [!NOTE]
> Chế độ `deterministic` dùng mô hình giả lập tất định để kiểm tra pipeline, **không phải** số liệu chất lượng LLM thật. Để có kết quả đưa vào báo cáo, chạy `--mode live` với endpoint vLLM.

Cần phân tích trong báo cáo cuối: vì sao V4 tốt hơn V1 ở tác vụ đa bước nhưng tốn token/độ trễ hơn; tác động của từng thành phần bị loại trong A1–A5.

## 6. Kết luận và hướng phát triển
Đã hoàn thành framework, 6 template, YAML config, workflow có HITL, Deep Agent có subagent và bộ đánh giá. Hướng tiếp: định tuyến thích ứng chi phí, bộ nhớ nâng cao, LangSmith evaluation, triển khai và giám sát.
