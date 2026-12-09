## 🧠 Giới thiệu

Chương trình này tạo **agent** sử dụng **MCP (Model Context Protocol)** và **A2A (Agent to Agent)**.
Agent có khả năng kết nối đến nhiều nguồn (model, MCP server, remote agent) và phục vụ qua **HTTP server (FastAPI)**.

Code chính nằm trong file **`agent_server.py`**, nơi khởi tạo client, cấu hình model, gắn các MCP server và khởi chạy server.
Server expose hai endpoint:
* **`/a2a`** – Remote agent (A2A protocol) để các agent khác kết nối đến.
* **`/chat`** – Chat server (FastAPI): gửi lên danh sách message, nhận về list các message mới được tạo ra từ agent.

Về kiến trúc và luồng chạy: Xem ARCHITECTURE.md
Về cách chạy mcp_server: Xem README.md trong thư mục mcp_server

---

## 📂 Cấu trúc dự án

```
.
├── agent/                            # Thư mục chứa code cho Agent
│   ├── __init__.py
│   ├── agent.py
│   ├── a2a_client.py
│   ├── mcp_client.py
│   ├── tool.py
│   └── utils.py
│
├── mcp_server/                       # Thư mục tạo MCP server
│   ├── __init__.py
│   ├── __main__.py
│   ├── log_config.py
│   ├── tools.py                      # File chứa các tool mcp_server cung cấp
│   └── utils/
│
├── tests/                            # Thư mục chứa một số file có thể hữu ích để kiểm tra kết nối đến mcp server
│
├── agent_card.json                   # Agent card (mô tả khả năng của agent cho A2A)
├── eval/
│   └── agent/                        # Đánh giá agent end-to-end (LLM-as-judge)
│
├── agent_server.py                   # Điểm vào chính của chương trình (FastAPI server)
├── config.py                         # Cấu hình (đọc từ .env)
├── system_prompt.md                  # System prompt của agent
├── verify_prompt.md                  # Prompt dùng cho bước verify câu trả lời
├── terminology.json                  # Từ viết tắt / thuật ngữ
├── README.md
├── ARCHITECTURE.md
├── log_config.py
├── pyproject.toml
└── uv.lock                           # Lock file cho dependency
```

---

## ⚙️ Cài đặt

1. Clone repo + thiết lập môi trường:

   ```bash
   git clone <repo-url>
   cd <repo>
   uv sync
   ```
2. Tạo file .env: Copy file .env.example, đổi tên thành .env, sửa lại nội dung nếu muốn đổi sang openai/vllm server khác. Mặc định đang là vllm server nội bộ.

## 🚀 Chạy chương trình

```bash
# Kích hoạt venv trong Windows
.venv\Scripts\activate
# Kích hoạt venv trong Linux
. .venv/bin/activate

# Chạy agent server (gồm cả remote agent /a2a và chat server /chat)
uvicorn agent_server:app --host 0.0.0.0 --port 11001 --workers 1

# Hoặc chạy trực tiếp
python agent_server.py

# Câu chat gọi tool trong template: Tạo lời chào tới Alice
```

Gọi thử chat server:

```bash
curl -X POST http://localhost:11001/chat/ \
  -H "Content-Type: application/json" \
  -d '{"messages": [{"role": "user", "content": "Tạo lời chào tới Alice"}], "meta": {}}'
```

Log trong quá trình chạy (của cả chương trình và mcp server, bao gồm các lượt gọi LLM) được lưu trong thư mục logs

## 🔭 Observability (OpenTelemetry — provider neutral)

Trace được gửi theo chuẩn OpenTelemetry (OTLP/HTTP) tới **OTel Collector** trong
observability stack (repo `dockers/grafana`). Agent chỉ phát attribute theo OTel
semantic conventions — **không phụ thuộc backend nào**. Collector là điểm kết nối
duy nhất tới các backend, mỗi backend có pipeline riêng:

    [agent] --OTLP--> [otel-collector (grafana stack)] --> [backend thô: debug/Tempo/...]
                                     └──(transform/langfuse)──> [Langfuse (self-hosted, k8s)]

Cấu hình ở phía agent (không đổi gì so với trước):
* `OTEL_SERVICE_NAME` — tên service hiện trên trace
* `OTEL_EXPORTER_ENDPOINT` — trỏ về collector, tuỳ nơi agent chạy:
  * Agent nằm **trong cùng compose network** với collector: `http://collector:4318/v1/traces`
  * Agent ở **compose khác / chạy local**: `http://host.docker.internal:4318/v1/traces` (cấu hình đang dùng — collector publish port 4318 ra host)

### Attribute agent phát (trung lập mọi backend)

* `gen_ai.operation.name` — `chat` (generate-response) / `execute_tool` (tool) / `invoke_agent` (remote agent)
* `gen_ai.request.model` + `gen_ai.request.*` — model và sampling params
* `gen_ai.usage.input_tokens` / `output_tokens` / `total_tokens` — token usage
* `gen_ai.input.messages` / `gen_ai.output.messages` — messages chuẩn OpenAI (generation + root span)
* `gen_ai.tool.call.arguments` / `gen_ai.tool.call.result` — input/output của tool
* `gen_ai.response.first_token_time` — thời điểm model sinh token đầu (TTFT, ISO 8601 UTC)
* `session.id`, `user.id` — định danh request: set trên các span chính + propagate
  qua **OTel Baggage** trong carrier `otel_context` gửi theo A2A/MCP;
  `BaggageSpanProcessor` (package `opentelemetry-processor-baggage`) phía nhận
  copy 2 entry này lên mọi span, kể cả span ở process khác
* `meta.<key>` — metadata của request (scalar trực tiếp, dict/list serialize JSON)

### Backend mapping nằm ở collector, không nằm trong code agent

Thêm/đổi backend: chỉ sửa `otel-collector-config.yaml` của grafana stack rồi
`docker compose restart collector` — không cần sửa code agent, không restart agent.

Langfuse (yêu cầu **>= v3.22.0**, OTLP endpoint `/api/public/otel`) nhận trace
qua pipeline riêng `traces/langfuse` có transform processor:
* Trace name = `service.name` (resource) — hiện đúng `OTEL_SERVICE_NAME`
* `session.id` / `user.id` / `gen_ai.usage.*` / `gen_ai.request.*` — Langfuse **tự map native** (docs: https://langfuse.com/integrations/native/opentelemetry)
* Observation type suy từ `gen_ai.operation.name`: `chat` → generation, `invoke_agent` → agent (hiện trên **Agent Graph**), `execute_tool` → tool
* Input/output của từng observation copy từ `gen_ai.input/output.messages` (generation + root), `input/output.message` (remote agent), `gen_ai.tool.call.arguments/result` (tool)
* `meta.*` → `langfuse.trace.metadata.*` (filterable)
* TTFT: `gen_ai.response.first_token_time` → `langfuse.observation.completion_start_time`

Xem trace:
* Grafana UI: `http://localhost:3101` → TraceQL `{resource.service.name="<OTEL_SERVICE_NAME>"}` (khi bật Tempo trong stack)
* Langfuse UI: `{LANGFUSE_BASE_URL}` → project → tab **Traces** / **Sessions** / **Agent Graph**

Helper chung nằm ở `otel_helpers.py`; unit tests ở `tests/test_otel_helpers.py`:

    uv run --with pytest python -m pytest tests/test_otel_helpers.py -q

Khi hệ thống mở rộng thành **multi-agent**: mỗi agent chỉ cần giữ
`OTEL_EXPORTER_ENDPOINT` trỏ về collector (host:4318) — collector là điểm kết nối
duy nhất tới các backend, agent không cần biết backend nào tồn tại.

Lưu ý: eval (`eval/agent/`) chủ động tắt OTEL nên trace eval không lẫn vào backend.

## Sửa template cho agent cụ thể
* Sửa file mcp_server/tools.py: định nghĩa các tool có trên mcp server
* Sửa file agent_server.py: cấu hình agent (model, MCP server, remote agent, system prompt, ...)
* Chạy lại server bằng lệnh `uvicorn` ở trên.

## 🚀 Evaluate agent
* Đánh giá agent end-to-end (LLM-as-judge): xem `eval/agent/README.md`
```bash
docker exec hello-goodbye-agent sh -lc "uv run --group eval python eval/agent/eval_agent.py --input eval/agent/SAMPLE_eval_agent_input.xlsx"
```

## Lưu ý
* Khi dùng **kết nối qua stdio** (MCP server được khởi chạy trực tiếp từ code phía client), server được khởi động một lần khi agent được tạo (trong `lifespan` của FastAPI) và giữ kết nối trong suốt vòng đời của server.
* **Khuyến nghị:** Nếu khởi tạo mcp server tốn thời gian, nên chuyển sang sử dụng kết nối qua **SSE hoặc streamable HTTP**. Khi đó client chỉ cần tạo lại kết nối, mà không phải khởi động lại MCP server.
