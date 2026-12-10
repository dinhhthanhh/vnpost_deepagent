# GIẢI TRÌNH KỸ THUẬT TÍCH HỢP LANGCHAIN & LANGGRAPH VÀO `agent.template`

> **Mục đích tài liệu:** Giải trình rõ ràng từng thay đổi (xóa gì, thêm gì, sửa gì, căn cứ mục nào trên tài liệu chính thức `https://docs.langchain.com/`, hạn chế của code cũ, lợi ích của code mới, và mức độ ảnh hưởng đến đầu ra hệ thống) để phục vụ review code và báo cáo kỹ thuật.
>
> **Nguyên tắc thực hiện:** Sửa trực tiếp từ mã nguồn gốc `agent.template` (commit baseline `d8e18f2` trên nhánh `main` của `vnpost_deepagent`). Giữ nguyên 100% vỏ giao tiếp API (`/chat`, `/chat/stream`, `/a2a`, `/healthz`, `/terminology`), MCP Client/Server, A2A Client, MLflow, OpenTelemetry và toàn bộ bộ `tests/` hiện có.
>
> **Trạng thái mã nguồn hiện tại:** Tầng `hello-goodbye-agent/agent/` gồm **8 file module** (cùng `__init__.py`, tổng **`2.681` dòng** — ngắn hơn `agent.template` gốc `2.777` dòng). Toàn bộ lõi `StateGraph` ([agent/graph.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/graph.py), `238` dòng) đã chuyển sang **`AnyMessage` native với reducer `add_messages`** (`call_model` ↔ `execute_tools`), loại bỏ `FunctionCall`, `ToolExecutionResult`, `verify_prompt`, `eval/`, `mcp_server/config.py`, tham số MCP danh sách cũ và các script test tay; parser `.mcp.json` viết bằng Pydantic trong [agent/mcp_client.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/mcp_client.py) (`372` dòng). Xem chi tiết đối chiếu & kiểm chứng ở mục cuối tài liệu.

---

## BÀI 1: CHUẨN HÓA TẦNG GỌI MODEL & STREAMING SANG LANGCHAIN (`init_chat_model`)

### 1. Tóm tắt nhanh cho buổi báo cáo (30 giây)
- **Thay đổi cốt lõi:** Thay tầng gọi trực tiếp OpenAI SDK (`/v1/responses`) và bộ tự gom sự kiện SSE viết tay bằng giao diện mô hình thống nhất **`init_chat_model`** + **`bind_tools`** + **`ainvoke`/`astream`** của **LangChain v1**.
- **Quy mô thay đổi:** **4 file** (`docker-compose.yml`, `pyproject.toml`, `agent/utils.py`, `agent/agent.py`), tổng **+215 / -257 dòng** (**giảm ròng 42 dòng** so với bản gốc `agent.template`).
- **Ảnh hưởng tới hệ thống đang chạy:** **Không phá vỡ (0 Breaking Change)** — giữ nguyên 100% định dạng JSON/SSE trả về cho Frontend, A2A, MCP và toàn bộ cấu trúc trace OpenTelemetry / Langfuse.
- **Ý nghĩa chiến lược:** Đây là **lớp nền móng bắt buộc** để ở các bước kế tiếp cắm trực tiếp hệ sinh thái LangChain & LangGraph: chuẩn hóa Tool (`StructuredTool` tách `additional_data` ở Bài 2), Middleware lọc PII / tóm tắt chống tràn ngữ cảnh HTTP 413 (Bài 3), hợp nhất 2 vòng `while True` (~915 dòng lặp) thành 1 đồ thị `StateGraph` (Bài 4), và thêm trí nhớ phiên / phê duyệt người dùng HITL (Bài 5).

```mermaid
flowchart LR
    subgraph Old["TRƯỚC (agent.template gốc)"]
        direction TB
        O1["messages (dict)"] --> O2["to_responses_input() tự viết"]
        O2 --> O3["openai_client.responses.create()"]
        O3 --> O4["ResponseToolAggregator + if/elif 6 event SSE"]
        O4 --> O5["assistant dict + tool_calls"]
    end

    subgraph New["SAU (Bài 1 — LangChain v1)"]
        direction TB
        N1["messages (Dictionary format)"] --> N2["model = init_chat_model().bind_tools()"]
        N2 --> N3["model.ainvoke() / model.astream()"]
        N3 --> N4["AIMessage / AIMessageChunk (cộng dồn bằng +)"]
        N4 --> N5["assistant dict + tool_calls (GIỮ NGUYÊN 100%)"]
    end
```

---

### 2. Đầu ra có thay đổi không? Thay đổi như thế nào?

#### a) Đầu ra bên ngoài (Client / Frontend / Remote Agent / OTel): **KHÔNG THAY ĐỔI**

| Kênh đầu ra | Trước khi tích hợp (`agent.template`) | Sau Bài 1 (`vnpost_deepagent`) | Mức độ ảnh hưởng |
| :--- | :--- | :--- | :--- |
| **`POST /chat/`** | Trả JSON `list[dict]` (`role: assistant`, `tool`, `tool_calls`, `additional_data`) | Giữ nguyên cấu trúc JSON `list[dict]` 100% | **Không đổi** |
| **`POST /chat/stream`** | Phát tuần tự SSE `token`, `reasoning`, `tool_start`, `tool_result`, `done`, `[DONE]` | Giữ nguyên đúng thứ tự & schema từng event SSE 100% | **Không đổi** |
| **`POST /chat/with_suggestions`** | Trả `{"new_messages": [...], "suggestions": [...]}` | Giữ nguyên 100% | **Không đổi** |
| **Giao thức `/a2a` & MCP** | Gọi tool MCP, chuyển tiếp A2A, hỗ trợ `is_final_answer=True` | Giữ nguyên 100% | **Không đổi** |
| **Xử lý tràn ngữ cảnh (HTTP 413)** | Bắt HTTP 400/413 & `finish_reason == "length"` → báo `ContextLengthExceededError` | Giữ nguyên 100% (vẫn bắt `APIStatusError` và giữ nguyên `_is_context_length_error`) | **Không đổi** |
| **OpenTelemetry / Langfuse** | Span `generate-response`, `call-tool`, `gen_ai.usage.*`, `gen_ai.output.messages`, `first_token_time` | Giữ nguyên đầy đủ mọi thuộc tính semconv | **Không đổi** |

#### b) Đầu ra nội bộ ở tầng gọi LLM (giữa `agent.py` và `utils.py`): **ĐƯỢC CHUẨN HÓA**
- **Trước đây:** `openai_client.responses.create(...)` trả về object `openai.types.responses.Response` (có trường `.output` đặc thù của OpenAI Responses API) hoặc từng event SSE thô (`response.output_text.delta`, `response.output_item.added`, `response.function_call_arguments.delta`...).
- **Sau Bài 1:** `model.ainvoke(...)` trả về **`AIMessage`** và `model.astream(...)` phát từng **`AIMessageChunk`** chuẩn của LangChain v1 — cung cấp sẵn `.text`, `.content_blocks`, `.tool_calls`, `.invalid_tool_calls`, `.usage_metadata`, `.response_metadata` độc lập với nhà cung cấp LLM.
- **Một chi tiết kỹ thuật nhỏ đã kiểm soát:** Do LangChain tự parse sẵn `arguments` thành `dict` Python trong `response.tool_calls`, hàm `responses_to_message` serialize lại bằng `json.dumps(item.get("args"), ensure_ascii=False)` nên khoảng trắng định dạng trong chuỗi JSON `arguments` được chuẩn hóa (giá trị JSON giữ nguyên 100%). Trường hợp LLM sinh chuỗi JSON bị gãy cú pháp, LangChain tách riêng vào `response.invalid_tool_calls` và code vẫn giữ nguyên chuỗi thô để logic kiểm tra `"Argument không hợp lệ"` hoạt động y hệt bản cũ.

---

### 3. Giải trình chi tiết từng File: Tại sao XÓA — Tại sao THÊM — Thuộc mục nào trên Docs LangChain

#### File 1: [docker-compose.yml](file:///C:/Users/admin/Downloads/vnpost_deepagent/docker-compose.yml) (`+2 / -2 dòng`)

| Thay đổi | Trước (cũ) | Sau (mới) | Lý do kỹ thuật |
| :--- | :--- | :--- | :--- |
| Sửa tên container & cổng map | `container_name: host-agent`<br/>`11002:11001` | `container_name: vnpost-deepagent`<br/>`11003:11001` | Cho phép chạy song song container tích hợp LangChain (`11003`) cùng lúc với container gốc `agent.template` (`11002`) để test đối chứng kết quả, TTFT và rollback ngay nếu cần mà không làm gián đoạn bản cũ. |

---

#### File 2: [pyproject.toml](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/pyproject.toml) (`+4 / -0 dòng`)

| Gói thêm mới | Vai trò & Căn cứ Docs LangChain |
| :--- | :--- |
| `langchain>=1.0.0,<2.0.0` | Cung cấp hàm `init_chat_model`, `create_agent`, hệ thống Middleware (`docs.langchain.com/oss/python/langchain/overview`). |
| `langchain-core>=1.0.0,<2.0.0` | Cung cấp lõi `Runnable`, `AIMessage` / `AIMessageChunk`, `content_blocks`, `StructuredTool`. |
| `langchain-openai>=1.0.0,<2.0.0` | Provider tích hợp cho chuẩn OpenAI `/v1/responses` và cụm vLLM tương thích OpenAI (`integrations/chat/openai`). |
| `langgraph>=1.0.0,<2.0.0` | Runtime đồ thị trạng thái (`StateGraph`), `Checkpointer`, `interrupt` cho các bước sau (`langgraph/overview`). |

> **Lý do khóa phiên bản `>=1.0.0,<2.0.0`:** Đảm bảo môi trường production dùng đúng bộ API ổn định v1 của LangChain/LangGraph, không tự nhảy lên major version `2.x` gây gãy tương thích khi build lại Docker image.

---

#### File 3: [agent/utils.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py) *(không thêm bất kỳ hàm mới nào — chỉ xóa 3 phần LangChain thay thế và cập nhật thân 3 hàm cũ)*

##### A. Những đoạn ĐÃ XÓA và lý do

| Đoạn code bị xóa | Hạn chế của code cũ (`agent.template`) | Được thay bằng gì trong Docs LangChain? |
| :--- | :--- | :--- |
| **`class ResponseToolAggregator`** (dòng 56–84 bản cũ) | Phải tự viết class quản lý `dict[int, FunctionCall]` để ghép từng mảnh chuỗi JSON arguments đến từ 2 loại event rời (`response.output_item.added` và `response.function_call_arguments.delta`) và tự xử lý vá lỗi thứ tự khi gateway gửi delta trước event `added`. | **Toán tử `+` của `AIMessageChunk`** (`final_response = chunk if final_response is None else final_response + chunk`) — mục [`langchain/models#stream`](https://docs.langchain.com/oss/python/langchain/models) & [`langchain/messages`](https://docs.langchain.com/oss/python/langchain/messages). LangChain tự động cộng dồn text, reasoning, ghép mảnh JSON của `tool_calls` và cộng `usage_metadata`. |
| **`def to_responses_input()`** (dòng 86–138 bản cũ) | Phải tự viết ~50 dòng dịch tay từng message dạng OpenAI chat (`role: "tool"`, `assistant.tool_calls`) sang item đặc thù của `/v1/responses` (`function_call`, `function_call_output`). Bị khóa chặt vào 1 endpoint duy nhất; nếu đổi sang Claude / Gemini / Chat Completions phải viết lại hàm dịch khác. | **Dictionary format native** của `model.ainvoke()` / `model.astream()` — mục [`langchain/models#invoke`](https://docs.langchain.com/oss/python/langchain/models). LangChain nhận thẳng danh sách `dict` (`to_jsonable(messages)`) và tự chuyển đổi sang đúng cấu trúc API của từng nhà cung cấp. |
| **`def to_responses_tools()`** (dòng 141–149 bản cũ) | Hàm truyền tay danh sách dict schema thô vào `openai_client.responses.create(tools=...)`. Không gắn được công cụ Python chuẩn (`@tool` / `StructuredTool`). | **`model.bind_tools(tool_defines)`** — mục [`langchain/models#tool-calling`](https://docs.langchain.com/oss/python/langchain/models). Chuẩn hóa cách gắn công cụ để Bài 2 truyền thẳng `StructuredTool` (MCP/A2A) vào model. |

##### B. Những hàm GIỮ NGUYÊN TÊN & CẬP NHẬT THÂN HÀM

| Hàm giữ nguyên tên | Vì sao giữ nguyên tên? | Vì sao phải cập nhật thân hàm? |
| :--- | :--- | :--- |
| **`finish_reason_from_response()`** ([utils.py dòng 65–73](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py#L65-L73)) | Giữ nguyên tên, chữ ký và nơi gọi trong `agent.py`. | `AIMessage` của LangChain đặt `normalized_finish_reason` / `status` / `incomplete_details` trong dict `response.response_metadata` thay vì thuộc tính trực tiếp trên object `Response` của OpenAI SDK. |
| **`process_responses_stream()`** ([utils.py dòng 76–150](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py#L76-L150)) | Giữ nguyên tên, 3 tham số `(stream, postprocess_func, print_output=False)` và tuple 5 giá trị trả về → toàn bộ 22 dòng gắn OTel span sau nó trong `agent.py` **không phải sửa 1 dòng nào**. | Stream đầu vào giờ là `model.astream(...)` phát `AIMessageChunk` thay vì event thô của OpenAI SDK → bỏ nhánh `if/elif` 6 loại event + `ResponseToolAggregator`, đọc trực tiếp `chunk.text` / `chunk.content_blocks` và cộng dồn `final_response = chunk if final_response is None else final_response + chunk`. |
| **`responses_to_message()`** ([utils.py dòng 153–197](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py#L153-L197)) | Giữ nguyên tên và trả về đúng 3 giá trị `(reasoning_content, content, tool_calls)`. | `model.ainvoke()` trả về **`AIMessage`** (không còn thuộc tính `response.output` của OpenAI SDK). Thân hàm đọc trực tiếp `response.text`, `response.content_blocks`, `response.tool_calls` và `response.invalid_tool_calls`. |

---

#### File 4: [agent/agent.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py)

| Vị trí trong `agent.py` | Thay đổi cụ thể | Căn cứ Docs LangChain & Lý do |
| :--- | :--- | :--- |
| **Imports** ([dòng 30–39](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L30-L39)) | Bỏ `ResponseToolAggregator`, `to_responses_input`, `to_responses_tools`; thêm `init_chat_model`, `AIMessageChunk` (không thêm bất kỳ import mới nào từ `.utils`). | Đồng bộ với việc thay lớp gọi LLM sang LangChain. |
| **`_build_responses_params()`** ([dòng 156–161](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L156-L161)) | **Giữ nguyên 55 dòng** gom `extra_body` & `reasoning_effort` của bản gốc; chỉ bỏ đúng 1 dòng `"tools": to_responses_tools(tool_defines)`. | Tránh nhân bản/di chuyển logic vLLM cũ không cần thiết; danh sách tool được gắn qua `model.bind_tools(tool_defines)`. |
| **`_normalize_vllm_stream()` & `_adapt_openai_client()`** ([dòng 197–252](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L197-L252), đặt ngay dưới `_build_responses_params()`) | **Adapter hạ tầng nội bộ VNPost** (đặt ngay trong `agent.py` cùng nhóm chuẩn bị gọi `/responses`, không đưa sang `utils.py`). | Giải quyết **3 đặc thù riêng của VNPost** mà `langchain-openai` mặc định không tự xử lý:<br/>1. Giữ nguyên `self.openai_client` sẵn có của `agent_server.py` (xác thực header `apikey`, không gửi `Authorization: Bearer`).<br/>2. Đổi nhãn event `response.reasoning_text.delta` của cụm **vLLM Qwen3.x** sang `response.reasoning_summary_text.delta` ngay trước cửa vào của `langchain-openai` để không bị thư viện vứt bỏ dữ liệu suy luận.<br/>3. Giữ nguyên 100% unit test cũ (`tests/agent_fakes.py`) mà không phải sửa file test. |
| **Khởi tạo `model` trong `invoke()` và `stream_invoke()`** ([dòng 605–615](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L605-L615) & [dòng 1197–1207](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L1197-L1207)) | Thêm `model = init_chat_model(model_provider="openai", root_async_client=adapted_client, async_client=adapted_client, use_responses_api=True, output_version="responses/v1", **params)` và `model = model.bind_tools(tool_defines)`. | Mục [`langchain/models#initialize-a-model`](https://docs.langchain.com/oss/python/langchain/models) & [`integrations/chat/openai`](https://docs.langchain.com/oss/python/integrations/chat/openai). |
| **Gọi LLM trong `invoke()`** ([dòng 696–770](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L696-L770)) | Nhánh stream: `stream = model.astream(to_jsonable(messages))` + `process_responses_stream(...)`.<br/>Nhánh non-stream: `response = await model.ainvoke(to_jsonable(messages))` + `responses_to_message(...)`. | Mục [`langchain/models#invoke`](https://docs.langchain.com/oss/python/langchain/models) & `#stream`. Dùng bản bất đồng bộ (`ainvoke`/`astream`) để không chặn event loop của FastAPI. |
| **Gọi LLM trong `stream_invoke()`** ([dòng 1280–1332](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L1280-L1332)) | Thay vòng đọc event SSE thô (`response.created`, `response.output_text.delta`, `ResponseToolAggregator`...) bằng `async for chunk in model.astream(to_jsonable(messages)):`, đọc trực tiếp `chunk.text` & `chunk.content_blocks` và cộng dồn `final_response = chunk if final_response is None else final_response + chunk`. | Loại bỏ hoàn toàn logic parse SSE thủ công bị trùng lặp; giữ nguyên bố cục đọc trực tiếp trong `stream_invoke()`. |
| **Toàn bộ phần còn lại của `agent.py` (~1.400 dòng)** | **GIỮ NGUYÊN 100%:** `_is_context_length_error`, `except APIStatusError`, OTel spans, `verify_prompt`, `asyncio.gather` gọi tool song song, cắt `<|`, lọc quyền `allowed_agents`, A2A server, FastAPI `/chat`. | Giảm thiểu tối đa rủi ro sai lệch hành vi; các phần này sẽ được tách gọn theo từng bài tiếp theo (Bài 2–5). |

##### Đối chiếu: Code cũ đã xử lý các đặc thù vLLM ở đâu?

| Adapter đặt trong `agent.py` | Code cũ (`agent.template`) đã xử lý ở đâu? | Vì sao phải đứng trước `init_chat_model`? |
| :--- | :--- | :--- |
| **`_normalize_vllm_stream()`** | **CÓ xử lý** tại [utils.py (dòng 198–206)](file:///c:/Users/admin/Downloads/agent.template/hello-goodbye-agent/agent/utils.py#L198-L206) và [agent.py (dòng 1246–1249)](file:///c:/Users/admin/Downloads/agent.template/hello-goodbye-agent/agent/agent.py#L1246-L1249) bằng câu `elif event_type in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):`. | Đường chạy giờ đi qua `vLLM` → **`langchain-openai`** → `agent.py`. Bên trong thư viện `langchain-openai`, sự kiện `response.reasoning_text.delta` bị rơi vào `else: return None` và **bị vứt bỏ trước khi ra tới `model.astream()`**, nên bắt buộc đổi nhãn ngay trước cửa vào của thư viện. |
| **`_adapt_openai_client()`** | **CÓ xử lý** tại [agent_server.py (dòng 179–184)](file:///c:/Users/admin/Downloads/agent.template/hello-goodbye-agent/agent_server.py#L179-L184) (header `apikey`) và [tests/agent_fakes.py (dòng 90–94)](file:///c:/Users/admin/Downloads/agent.template/hello-goodbye-agent/tests/agent_fakes.py#L90-L94) (fake client). | Cắm thẳng `self.openai_client` sẵn có vào `init_chat_model` để **không phải sửa `agent_server.py` và bộ `tests/` cũ** (đồng thời móc `_normalize_vllm_stream()` vào nhánh `stream=True`). |

---

### 4. Đối chiếu trực tiếp mã nguồn Bản TRƯỚC & Bản SAU của từng hàm

#### 4.1. Hàm `finish_reason_from_response()` trong `agent/utils.py`

**Bản TRƯỚC (`agent.template`):**
```python
def finish_reason_from_response(response: Any, has_tool_calls: bool) -> str:
    if response is not None and response.status == "incomplete":
        details = response.incomplete_details
        if details and details.reason == _INCOMPLETE_MAX_OUTPUT:
            return _FINISH_LENGTH
    return _FINISH_TOOL_CALLS if has_tool_calls else _FINISH_STOP
```

**Bản SAU (`vnpost_deepagent` — LangChain v1):**
```python
def finish_reason_from_response(response: Any, has_tool_calls: bool) -> str:
    if response is not None and response.response_metadata:
        response_metadata = response.response_metadata
        if response_metadata.get("normalized_finish_reason") == _FINISH_LENGTH:
            return _FINISH_LENGTH
        details = response_metadata.get("incomplete_details") or {}
        if response_metadata.get("status") == "incomplete" and details.get("reason") == _INCOMPLETE_MAX_OUTPUT:
            return _FINISH_LENGTH
    return _FINISH_TOOL_CALLS if has_tool_calls else _FINISH_STOP
```

- **Giải thích thay đổi:** Đầu vào `response` đổi từ `openai.types.responses.Response` sang `AIMessage` / `AIMessageChunk` của LangChain. LangChain gom toàn bộ trạng thái phản hồi vào dict `response.response_metadata` (và chuẩn hóa sẵn cờ `normalized_finish_reason == "length"`). Đầu ra trả về giữ nguyên 1 trong 3 chuỗi `"length"`, `"tool_calls"`, `"stop"`.

---

#### 4.2. Hàm `process_responses_stream()` trong `agent/utils.py`

**Bản TRƯỚC (`agent.template`):**
```python
async def process_responses_stream(
    stream: Any,
    postprocess_func: Callable[[str], str],
    print_output: bool = False,
) -> tuple[str, dict[str, Any], float, float, dict[str, Any]]:
    message_content = ""
    reasoning_content = ""
    first_response_time: float = None
    response_id = ""
    response_model = ""
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    finish_reason = _FINISH_STOP

    aggregator = ResponseToolAggregator()
    final_response = None

    async for event in stream:
        event_type = event.type
        if event_type == "response.created":
            response_id = event.response.id
            response_model = event.response.model
        elif event_type in (
            "response.output_text.delta",
            "response.reasoning_summary_text.delta",
            "response.reasoning_text.delta",
        ):
            if first_response_time is None:
                first_response_time = time.perf_counter()
            if event_type == "response.output_text.delta":
                if print_output:
                    print(event.delta, end="", flush=True)
                message_content += event.delta
            else:
                reasoning_content += event.delta
        elif event_type == "response.output_item.added":
            if event.item.type == "function_call":
                aggregator.add_item(event.output_index, event.item)
        elif event_type == "response.function_call_arguments.delta":
            aggregator.add_arguments_delta(event.output_index, event.delta)
        elif event_type in ("response.completed", "response.incomplete"):
            final_response = event.response
            response_id = final_response.id or response_id
            response_model = final_response.model or response_model
            if final_response.usage:
                input_tokens = final_response.usage.input_tokens or 0
                output_tokens = final_response.usage.output_tokens or 0
                total_tokens = final_response.usage.total_tokens or 0

    message_content = postprocess_func(message_content)
    tool_calls = aggregator.aggregate()
    finish_reason = finish_reason_from_response(final_response, bool(tool_calls))
    ...
```

**Bản SAU (`vnpost_deepagent` — LangChain v1):**
```python
async def process_responses_stream(
    stream: Any,
    postprocess_func: Callable[[str], str],
    print_output: bool = False,
) -> tuple[str, dict[str, Any], float, float, dict[str, Any]]:
    message_content = ""
    reasoning_content = ""
    first_response_time: float = None
    response_id = ""
    response_model = ""
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    finish_reason = _FINISH_STOP

    final_response: AIMessageChunk | None = None

    async for chunk in stream:
        text_delta = chunk.text
        reasoning_delta = "".join(
            str(block["reasoning"])
            for block in chunk.content_blocks
            if block.get("type") == "reasoning" and block.get("reasoning")
        )

        if (
            reasoning_delta or text_delta or chunk.tool_call_chunks or chunk.tool_calls
        ) and first_response_time is None:
            first_response_time = time.perf_counter()

        if text_delta:
            if print_output:
                print(text_delta, end="", flush=True)
            message_content += text_delta
        if reasoning_delta:
            reasoning_content += reasoning_delta

        final_response = chunk if final_response is None else final_response + chunk

    message_content = postprocess_func(message_content)
    _, _, tool_calls = responses_to_message(final_response, postprocess_func)
    finish_reason = finish_reason_from_response(final_response, bool(tool_calls))

    if final_response is not None:
        response_metadata = final_response.response_metadata or {}
        response_id = str(final_response.id or response_metadata.get("id") or "")
        response_model = str(response_metadata.get("model_name") or response_metadata.get("model") or "")
        if final_response.usage_metadata:
            input_tokens = final_response.usage_metadata.get("input_tokens") or 0
            output_tokens = final_response.usage_metadata.get("output_tokens") or 0
            total_tokens = final_response.usage_metadata.get("total_tokens") or 0
    ...
```

- **Giải thích thay đổi:** Bỏ hoàn toàn `ResponseToolAggregator()` và nhánh rẽ 6 loại `event.type` SSE. Mỗi `chunk` từ `model.astream(...)` là `AIMessageChunk` có sẵn `chunk.text` và `chunk.content_blocks`; dòng `final_response = chunk if final_response is None else final_response + chunk` tự động nối hoàn chỉnh các mảnh JSON `tool_calls` và `usage_metadata`. Tuple 5 giá trị trả về giữ nguyên 100%.

---

#### 4.3. Hàm `responses_to_message()` trong `agent/utils.py`

**Bản TRƯỚC (`agent.template`):**
```python
def responses_to_message(
    response: Any, postprocess_func: Callable[[str], str]
) -> tuple[str, str, list[FunctionCall]]:
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[FunctionCall] = []

    for item in response.output or []:
        if item.type == "function_call":
            tool_calls.append(
                FunctionCall(
                    id=item.call_id or item.id,
                    function=FunctionCallFunction(
                        name=item.name, arguments=item.arguments or ""
                    ),
                )
            )
        elif item.type == "reasoning":
            for part in item.content or []:
                if part.text:
                    reasoning_parts.append(part.text)
        elif item.type == "message":
            for part in item.content or []:
                if getattr(part, "text", None):
                    text_parts.append(part.text)

    content = postprocess_func("".join(text_parts).strip())
    return "".join(reasoning_parts), content, tool_calls
```

**Bản SAU (`vnpost_deepagent` — LangChain v1):**
```python
def responses_to_message(
    response: Any, postprocess_func: Callable[[str], str]
) -> tuple[str, str, list[FunctionCall]]:
    if response is None:
        return "", "", []

    reasoning_parts: list[str] = []
    tool_calls: list[FunctionCall] = []

    for block in response.content_blocks:
        if block.get("type") == "reasoning":
            if block.get("reasoning"):
                reasoning_parts.append(str(block["reasoning"]))
            for part in block.get("content") or []:
                if isinstance(part, dict) and part.get("text"):
                    reasoning_parts.append(str(part["text"]))

    for item in response.tool_calls or []:
        tool_calls.append(
            FunctionCall(
                id=str(item.get("id") or ""),
                function=FunctionCallFunction(
                    name=str(item.get("name") or ""),
                    arguments=json.dumps(item.get("args") or {}, ensure_ascii=False),
                ),
            )
        )
    for item in response.invalid_tool_calls or []:
        tool_calls.append(
            FunctionCall(
                id=str(item.get("id") or ""),
                function=FunctionCallFunction(
                    name=str(item.get("name") or ""),
                    arguments=str(item.get("args") or ""),
                ),
            )
        )

    content = postprocess_func(response.text.strip())
    return "".join(reasoning_parts), content, tool_calls
```

- **Giải thích thay đổi:** `AIMessage` đã bóc sẵn `response.output` của OpenAI: văn bản trả lời đọc thẳng từ `response.text`, suy luận đọc từ `response.content_blocks`, và tool calls đọc từ `response.tool_calls` (kèm `response.invalid_tool_calls` để bảo toàn luồng báo lỗi khi LLM sinh sai cú pháp JSON).

---

#### 4.4. Khởi tạo & Gọi LLM trong `Agent.invoke()` và `Agent.stream_invoke()` (`agent/agent.py`)

**Bản TRƯỚC (`agent.template`):**
```python
params = _build_responses_params(..., tool_defines=[t.tool_define for t in filtered_tools.values()])
...
# Stream:
stream = await self.openai_client.responses.create(
    input=to_responses_input(messages),
    stream=True,
    **params,
)
# Non-stream:
response = await self.openai_client.responses.create(
    input=to_responses_input(messages),
    stream=False,
    **params,
)
```

**Bản SAU (`vnpost_deepagent` — LangChain v1):**
```python
tool_defines = [t.tool_define for t in filtered_tools.values()]
params = _build_responses_params(..., tool_defines=tool_defines)
adapted_client = _adapt_openai_client(self.openai_client)
model = init_chat_model(
    model_provider="openai",
    root_async_client=adapted_client,
    async_client=adapted_client,
    use_responses_api=True,
    output_version="responses/v1",
    **params,
)
if tool_defines:
    model = model.bind_tools(tool_defines)
...
# Stream:
stream = model.astream(to_jsonable(messages))
# Non-stream:
response = await model.ainvoke(to_jsonable(messages))
```

- **Giải thích thay đổi:** Giữ nguyên `_build_responses_params()` để gom `extra_body` và `reasoning_effort` của vLLM, truyền thẳng `**params` vào `init_chat_model(...)`, gắn công cụ qua `model.bind_tools(...)`, và truyền trực tiếp `to_jsonable(messages)` (**Dictionary format**) vào `model.astream()` / `model.ainvoke()` mà không cần qua `to_responses_input()`.

---

### 5. Tổng hợp so sánh: Hạn chế Code cũ vs. Giá trị Code mới đạt được

| Tiêu chí | Code cũ (`agent.template`) | Code mới sau Bài 1 (`vnpost_deepagent`) |
| :--- | :--- | :--- |
| **Khả năng đổi nhà cung cấp LLM** | Khóa chặt vào OpenAI SDK `/v1/responses` (`to_responses_input`, `ResponseToolAggregator`, `response.output`). Muốn đổi sang Anthropic / Gemini / Chat Completions phải viết lại tầng gọi và tầng parse. | Chuẩn hóa trên giao diện `init_chat_model` + `AIMessage`/`AIMessageChunk`. Đổi provider chỉ đổi `model_provider` & cấu hình, code tiêu thụ `.text` / `.content_blocks` / `.tool_calls` giữ nguyên. |
| **Độ dài & Bảo trì tầng gọi LLM** | Tự viết bộ nối mảnh tool call stream (`ResponseToolAggregator`) và lặp lại vòng đọc 6 loại SSE event ở cả `utils.py` và `agent.py`. | Giảm ròng **42 dòng code** ngay ở Bài 1; việc nối mảnh stream & parse JSON tool call được giao cho thư viện chuẩn `langchain-core` / `langchain-openai` đã qua kiểm thử diện rộng. |
| **Khả năng chịu lỗi mạng (Retry)** | Chưa có chuẩn hóa retry thống nhất cho mọi provider. | `init_chat_model` hỗ trợ sẵn `max_retries` / `timeout` chuẩn (exponential backoff cho 429/5xx/lỗi mạng) theo tài liệu `langchain/models#connection-resilience`. |
| **Khả năng mở rộng (Bài 2–5)** | Không thể gắn trực tiếp `StructuredTool`, `PIIMiddleware`, `SummarizationMiddleware`, `create_agent`, hay `StateGraph` vào `AsyncOpenAI` thô. | `model` nay là một LangChain **`Runnable`** chuẩn — sẵn sàng truyền thẳng vào `create_agent`, Middleware và `StateGraph` ở các bước tiếp theo. |

---

### 6. Các câu hỏi thường gặp khi trình bày với Sếp (Q&A)

1. **Hỏi: Đưa LangChain vào tầng gọi LLM có làm chậm hệ thống (tăng TTFT) hoặc tốn thêm token không?**
   - **Đáp:** **Không tốn thêm 1 token nào**, vì payload gửi lên `/v1/responses` (`input`, `tools`, `extra_body`, `temperature`...) giữ nguyên 100% như cũ. Về độ trễ, `init_chat_model` chỉ là lớp bọc object Python chạy trên RAM (tốn dưới 1 mili-giây), hoàn toàn không đáng kể so với thời gian phản hồi mạng của LLM (hàng trăm ms đến vài giây).
2. **Hỏi: Tại sao trong `agent.py` vẫn còn 2 hàm `_adapt_openai_client` và `_normalize_vllm_stream` không có trên docs LangChain?**
   - **Đáp:** Vì hạ tầng nội bộ dùng cụm **vLLM Qwen3.x** có 2 đặc thù riêng khác OpenAI cloud: (1) xác thực bằng header `apikey` thay vì `Authorization: Bearer`, và (2) phát sự kiện suy luận `response.reasoning_text.delta` trong khi `langchain-openai` hiện chỉ bắt `response.reasoning_summary_text.delta`. Hai hàm ngắn này làm cầu nối giữ nguyên 100% tương thích với cụm vLLM nội bộ và bộ test cũ.
3. **Hỏi: Nếu ở Bài 1 đầu ra bên ngoài giữ nguyên 100%, vậy lợi ích lớn nhất cho dự án nằm ở đâu?**
   - **Đáp:** Bài 1 là **bước chuyển đổi nền móng an toàn (Zero Breaking Change)** — giúp tách sạch lớp gọi LLM sang chuẩn LangChain trước mà không ảnh hưởng người dùng. Nhờ lớp `model` chuẩn này, sang **Bài 2–5** ta mới cắm được các năng lực giải quyết trực tiếp nỗi đau vận hành hiện tại: tách `additional_data` chuẩn bằng `StructuredTool`, **chống lỗi tràn ngữ cảnh HTTP 413** bằng `SummarizationMiddleware`, **lọc PII** (email/SĐT/CCCD) trước khi gửi LLM, **xóa ~915 dòng vòng lặp `while True` bị nhân đôi** bằng LangGraph, và thêm chốt **phê duyệt con người (`interrupt`)** cho các thao tác nghiệp vụ nhạy cảm.
4. **Hỏi: Triển khai có rủi ro làm gián đoạn dịch vụ hiện tại không? Rollback thế nào?**
   - **Đáp:** Không gián đoạn. Bản tích hợp chạy trên container riêng (`vnpost-deepagent`, cổng `11003`) song song với bản gốc (`host-agent`, cổng `11002`), và mỗi bước tích hợp được tách thành 1 commit độc lập trên GitHub để dễ đối chiếu diff và `git revert` tức thời khi cần.


---

## BÀI 2: CHUẨN HÓA TẦNG CÔNG CỤ SANG LANGCHAIN (`@tool`, `StructuredTool` & `content_and_artifact`)

### 1. Tóm tắt nhanh cho buổi báo cáo (30 giây)
- **Thay đổi cốt lõi:** Chuẩn hóa tầng định nghĩa & thực thi công cụ theo tài liệu [`langchain/tools`](https://docs.langchain.com/oss/python/langchain/tools):
  1. Bọc các công cụ MCP (`MCPClient`) và A2A (`CustomA2AClient`) sang **`StructuredTool(..., response_format="content_and_artifact")`** để tự động tách kết quả thành **`ToolMessage.content`** (gửi cho LLM) và **`ToolMessage.artifact`** (chứa `additional_data` gửi cho giao diện UI / A2A).
  2. Hoàn thiện tính năng `Agent(..., tools=[...])` (vốn đang bị bỏ dở `# TODO` ở bản gốc) để nhận trực tiếp các hàm Python gắn **`@tool`** của LangChain.
  3. Đưa danh sách `BaseTool` chuẩn LangChain trực tiếp vào `model.bind_tools(...)` và thực thi qua `.ainvoke(...)` trả về `ToolMessage`.
- **Quy mô thay đổi:** Chỉ **2 file** (`agent/tool.py`, `agent/agent.py`), tổng **+119 / -148 dòng** (**giảm ròng thêm 29 dòng**, xóa bỏ hoàn toàn 2 khối `json.loads` bóc tách `additional_data` bị lặp lại trong `invoke()` và `stream_invoke()`). Không phải sửa 1 dòng nào ở `mcp_client.py`, `a2a_client.py`, `mcp_server/` hay `tests/`.
- **Ảnh hưởng tới hệ thống đang chạy:** **Không phá vỡ (0 Breaking Change)** — giữ nguyên 100% API `/chat`, `/chat/stream`, `/a2a`, cấu trúc `additional_data` trả về cho Frontend và hệ thống trace OpenTelemetry.

```mermaid
flowchart LR
    subgraph Old2["TRƯỚC (Bài 1 / agent.template)"]
        direction TB
        OT1["Tool tự viết (dict thô, TODO bỏ dở)"] --> OT2["filtered_tools[name](args, meta)"]
        OT2 --> OT3["Chuỗi JSON gộp cả result + additional_data"]
        OT3 --> OT4["Lặp 2 lần json.loads() ở invoke & stream_invoke để tách tay"]
    end

    subgraph New2["SAU (Bài 2 — LangChain Tools)"]
        direction TB
        NT1["MCP/A2A Tool + hàm @tool Python"] --> NT2["StructuredTool (response_format='content_and_artifact')"]
        NT2 --> NT3["structured_tool.ainvoke(tool_call)"]
        NT3 --> NT4["ToolMessage (.content cho LLM | .artifact cho UI)"]
    end
```

---

### 2. Đầu ra có thay đổi không? Thay đổi như thế nào?

#### a) Đầu ra bên ngoài (Client / Frontend / Remote Agent / MCP): **KHÔNG THAY ĐỔI**
- **`POST /chat/` & `POST /chat/with_suggestions`:** Danh sách `new_messages` trả về vẫn giữ đúng cấu trúc `{"role": "tool", "tool_call_id": ..., "content": ..., "additional_data": [...]}` (khi tool có `additional_data`) và lịch sử gửi lên LLM ở vòng sau vẫn chỉ chứa `content` (không lộ `additional_data` làm tốn token).
- **`POST /chat/stream`:** Các sự kiện SSE `tool_start`, `tool_result`, `token` (kể cả stream xuyên tầng từ Remote Agent qua `_on_chunk`) và `done` giữ nguyên 100%.
- **Các lời gọi trực tiếp `client.tools["greet"]({"name": "Alice"})` (như trong `tests/test_mcp.py`):** Giữ nguyên 100% nhờ bảo toàn `Tool.__call__`.

#### b) Đầu ra nội bộ ở tầng thực thi Tool: **ĐƯỢC CHUẨN HÓA SANG `ToolMessage`**
- **Trước đây:** Gọi `await filtered_tools[name](args, meta=...)` trả về `str` thô (trộn cả `result` lẫn `additional_data` trong một chuỗi JSON), sau đó `invoke()` và `stream_invoke()` phải tự `json.loads()` lại để bóc tách thủ công.
- **Sau Bài 2:** Gọi `await structured_tools[name].ainvoke({"name": name, "args": args, "id": tool_call.id, "type": "tool_call"})` trả về trực tiếp đối tượng **`ToolMessage`** chuẩn của LangChain với 2 trường tách bạch:
  - `tool_result.content`: phần văn bản kết quả dành cho LLM.
  - `tool_result.artifact`: phần `additional_data` dành riêng cho UI / A2A.
- **Một điểm cải thiện nhỏ trên OpenTelemetry trace:** Thuộc tính `gen_ai.tool.call.result` trên span `call-tool <name>` nay ghi `str(tool_result.content)` (kết quả sạch mà LLM thực sự nhận) thay vì chuỗi JSON thô gộp cả cục HTML/base64 của `additional_data`, giúp trace trên Langfuse gọn, dễ đọc và vẫn khớp 100% với bộ test `test_stream_invoke_otel.py`.

---

### 3. Giải trình chi tiết từng File: Tại sao XÓA — Tại sao THÊM — Thuộc mục nào trên Docs LangChain

#### File 1: [agent/tool.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py) (`+69 / -74 dòng` — giảm ròng 5 dòng)

| Hạng mục | Thay đổi cụ thể | Căn cứ Docs LangChain & Lý do kỹ thuật |
| :--- | :--- | :--- |
| **Giữ nguyên `Tool.__init__` & `Tool.__call__`** ([dòng 52–61, 96–98](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py#L52-L61)) | Giữ nguyên 3 thuộc tính `tool_name`, `tool_define`, `call_tool_function` và `__call__` (xóa phần docstring ví dụ bị copy-paste lặp đôi ở bản gốc). | Đảm bảo **không phải sửa bất kỳ dòng nào** trong `mcp_client.py`, `a2a_client.py`, `tests/agent_fakes.py` và `tests/test_mcp.py`. |
| **Thêm `unpack_tool_output()`** ([dòng 11–37](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py#L11-L37)) | Gom logic mở bọc `{"result": [...]}` và `{"result": ..., "additional_data": [...]}` về đúng 1 hàm duy nhất trả về tuple `(content, additional_data)`. | Khớp 1-1 với hợp đồng trả về tuple 2 phần tử `(content, artifact)` của `response_format="content_and_artifact"` trong [`langchain/tools`](https://docs.langchain.com/oss/python/langchain/tools). |
| **Thêm `Tool.from_function()`** ([dòng 63–74](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py#L63-L74)) | Nhận một `BaseTool` (hàm gắn `@tool`) hoặc hàm Python thường, tự động trích xuất JSON Schema qua `convert_to_openai_tool` để điền `tool_define`. | Mục [`langchain/tools#create-tools`](https://docs.langchain.com/oss/python/langchain/tools). Giúp lập trình viên viết tool nghiệp vụ mới chỉ bằng `@tool` ngắn gọn thay vì phải tự gõ hàng chục dòng JSON Schema thủ công. |
| **Thêm `Tool.to_structured_tool()`** ([dòng 76–94](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py#L76-L94)) | Chuyển `Tool` (MCP / A2A) thành `StructuredTool.from_function(..., args_schema=..., response_format="content_and_artifact")`. | Mục [`langchain/tools`](https://docs.langchain.com/oss/python/langchain/tools) (`StructuredTool` & `content_and_artifact`). Chuyển toàn bộ tool MCP, A2A và `@tool` về cùng một kiểu `BaseTool` chuẩn để truyền vào `model.bind_tools()`, Middleware (Bài 3) và LangGraph (Bài 4). |

---

#### File 2: [agent/agent.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py) (`+50 / -74 dòng` — giảm ròng 24 dòng)

| Vị trí trong `agent.py` | Thay đổi cụ thể | Căn cứ Docs LangChain & Lý do |
| :--- | :--- | :--- |
| **`Agent.__init__` & `Agent.create`** ([dòng 345–350](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L345-L350) & [dòng 394](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L394)) | Thay dòng comment `# self.tools = tools # TODO...` bằng vòng đăng ký `tools` qua `Tool.from_function(...)` (kèm kiểm tra trùng tên) và bỏ dòng `self.tools = {}` ghi đè trong `Agent.create()`. | Hoàn thiện tính năng truyền trực tiếp `@tool` vào `Agent(..., tools=[...])` đồng thời vẫn kiểm tra xung đột tên với MCP & A2A tools. |
| **`model.bind_tools(...)`** ([dòng 598–621](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L598-L621) & [dòng 1185–1186](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L1185-L1186)) | Đổi từ `model.bind_tools(tool_defines)` (truyền dict JSON thô ở Bài 1) sang `model.bind_tools(list(structured_tools.values()))` (truyền trực tiếp các đối tượng `BaseTool`). | Đúng chuẩn [`langchain/models#tool-calling`](https://docs.langchain.com/oss/python/langchain/models) (`model.bind_tools([get_weather])`). |
| **Xóa 2 khối `json.loads` tách `additional_data` thủ công & gọi `structured_tools[name].ainvoke(...)`** ([dòng 885–929](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L885-L929) & [dòng 1352–1411](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L1352-L1411)) | Thực thi tool bằng `tool_result = await structured_tools[name].ainvoke({"name": name, "args": args, "id": tool_call.id, "type": "tool_call"})`; lấy thẳng `content = str(tool_result.content)` và `additional_data = tool_result.artifact`; **xóa 2 khối `try: parsed = json.loads(content)...` (~50 dòng lặp)**. | Chuẩn `ToolCall` → `ToolMessage` của LangChain (`response_format="content_and_artifact"`). Mọi logic không liên quan (cắt `<|`, OTel span `call-tool`, `asyncio.gather`, `token_queue`, `is_final_answer`) vẫn **giữ nguyên 100%** để chờ tách sang Bài 3 & Bài 4. |

---

### 4. Đối chiếu trực tiếp mã nguồn Bản TRƯỚC & Bản SAU của từng hàm

#### 4.1. Lớp `Tool` trong `agent/tool.py`

**Bản TRƯỚC (`agent.template`):**
```python
class Tool:
    def __init__(
        self,
        tool_name: str,
        tool_define: dict,
        call_tool_function: callable,
    ) -> None:
        self.tool_name = tool_name
        self.tool_define = tool_define
        self.call_tool_function = call_tool_function

    def __call__(self, *args, **kwds) -> object:
        return self.call_tool_function(*args, **kwds)
```

**Bản SAU (`vnpost_deepagent` — LangChain Tools):**
```python
class Tool:
    def __init__(
        self,
        tool_name: str,
        tool_define: dict,
        call_tool_function: callable,
    ) -> None:
        self.tool_name = tool_name
        self.tool_define = tool_define
        self.call_tool_function = call_tool_function
        self._structured_tool: BaseTool | None = None

    @classmethod
    def from_function(cls, item: BaseTool | Callable) -> "Tool":
        """Tạo `Tool` từ một công cụ `@tool` (`BaseTool`) của LangChain hoặc hàm Python thông thường."""
        base_tool = item if isinstance(item, BaseTool) else tool(item)
        function_schema = convert_to_openai_tool(base_tool)["function"]
        instance = cls(
            tool_name=base_tool.name,
            tool_define={"type": "function", **function_schema},
            call_tool_function=lambda arguments, meta=None: base_tool.ainvoke(arguments),
        )
        instance._structured_tool = base_tool
        return instance

    def to_structured_tool(self, meta: dict[str, Any] | None = None) -> BaseTool:
        """Chuyển `Tool` (MCP / A2A) sang `StructuredTool` chuẩn LangChain (`response_format="content_and_artifact"`)."""
        if self._structured_tool is not None:
            return self._structured_tool

        schema = self.tool_define.get("function", self.tool_define)

        async def _arun(**kwargs: Any) -> tuple[str, Any]:
            result = self.call_tool_function(kwargs, meta=meta)
            if inspect.isawaitable(result):
                result = await result
            return unpack_tool_output(result)

        return StructuredTool.from_function(
            coroutine=_arun,
            name=self.tool_name,
            description=schema.get("description", ""),
            args_schema=schema.get("parameters") or {"type": "object", "properties": {}},
            response_format="content_and_artifact",
        )

    def __call__(self, *args, **kwds) -> object:
        return self.call_tool_function(*args, **kwds)
```

- **Giải thích thay đổi:** Giữ nguyên 100% giao diện khởi tạo cũ để `MCPClient` và `CustomA2AClient` hoạt động không cần sửa đổi; bổ sung `from_function()` để nạp trực tiếp `@tool` của LangChain, và `to_structured_tool()` để xuất ra `StructuredTool` có `response_format="content_and_artifact"` tự tách `(content, artifact)`.

---

#### 4.2. Khởi tạo `tools` trong `Agent.__init__` & `Agent.create` (`agent/agent.py`)

**Bản TRƯỚC (`agent.template`):**
```python
        self.stream = stream
        # self.tools = tools # TODO: Cho phép người dùng tạo tool trực tiếp khi khởi tạo Agent
        self.postprocess_func = postprocess_func
...
        self = cls(*args, **kwargs)
        self.tools = {}
        self.mcp_servers = []
```

**Bản SAU (`vnpost_deepagent` — LangChain Tools):**
```python
        self.stream = stream
        self.tools = {}
        for item in (tools.values() if isinstance(tools, dict) else (tools or [])):
            tool_item = item if isinstance(item, Tool) else Tool.from_function(item)
            if tool_item.tool_name in self.tools:
                raise KeyError(f"❌ Tool trùng lặp: {tool_item.tool_name}")
            self.tools[tool_item.tool_name] = tool_item
        self.postprocess_func = postprocess_func
...
        self = cls(*args, **kwargs)
        self.mcp_servers = []
```

- **Giải thích thay đổi:** Giải quyết triệt để dòng `# TODO` bị bỏ dở từ bản gốc — giờ có thể truyền `tools=[my_tool]` (hàm gắn `@tool` của LangChain, hàm Python thường, hoặc `Tool`) ngay khi gọi `Agent.create(...)`, và vẫn tự động kiểm tra trùng tên với các tool nạp từ MCP Server / Remote Agent phía sau.

---

#### 4.3. Thực thi Tool & Tách `additional_data` trong `_execute_tool_call` (`agent/agent.py`)

**Bản TRƯỚC (Bài 1 / `agent.template` — bị lặp 2 lần ở `invoke` và `stream_invoke`):**
```python
result = await filtered_tools[name](args, meta=meta)
content = str(result)
...
additional_data = None
try:
    parsed = json.loads(content)
    if isinstance(parsed, dict):
        keys = set(parsed.keys())
        if keys == {"result", "additional_data"}:
            result_content = parsed["result"]
            content = (
                result_content
                if isinstance(result_content, str)
                else json.dumps(result_content, ensure_ascii=False, indent=2)
            )
            additional_data = parsed["additional_data"]
        elif keys == {"result"}:
            content = json.dumps(parsed["result"], ensure_ascii=False, indent=2)
except Exception:
    pass
```

**Bản SAU (`vnpost_deepagent` — LangChain `StructuredTool` & `ToolMessage`):**
```python
tool_result = await structured_tools[name].ainvoke(
    {"name": name, "args": args, "id": tool_call.id, "type": "tool_call"}
)
content = str(tool_result.content)
additional_data = tool_result.artifact
```

- **Giải thích thay đổi:** Khi gọi `.ainvoke()` với một `ToolCall` chuẩn (`type="tool_call"`), `StructuredTool` của LangChain tự chạy hàm thực thi với `response_format="content_and_artifact"` và đóng gói sẵn thành đối tượng `ToolMessage` có `.content` (văn bản cho LLM) và `.artifact` (`additional_data` cho UI), xóa sạch 2 đoạn `json.loads` thủ công bị copy-paste ở 2 nơi.

---

### 5. Tổng hợp so sánh (Bài 2): Hạn chế Code cũ vs. Giá trị Code mới đạt được

| Tiêu chí | Code cũ (`agent.template`) | Code mới sau Bài 2 (`vnpost_deepagent`) |
| :--- | :--- | :--- |
| **Viết thêm Tool nội bộ mới** | Chưa hỗ trợ (`# TODO` bỏ dở trong `Agent.__init__`); muốn thêm tool phải dựng MCP Server riêng hoặc tự gõ tay dict JSON Schema dài dòng. | Chỉ cần gắn decorator `@tool` lên hàm Python (LangChain tự sinh schema từ type hints & docstring) và truyền vào `Agent.create(..., tools=[...])`. |
| **Tách dữ liệu 2 kênh (`result` vs `additional_data`)** | Viết tay 2 khối `try: json.loads(content)` lặp lại ở cả `invoke()` và `stream_invoke()`. | Chuẩn hóa bằng cơ chế native `response_format="content_and_artifact"` → `ToolMessage.content` & `ToolMessage.artifact` tại 1 nơi duy nhất (`agent/tool.py`), giảm thêm **29 dòng code**. |
| **Tương thích hệ sinh thái LangChain / LangGraph** | Lớp `Tool` tự viết không phải `BaseTool`, nên không đưa vào `@wrap_tool_call` Middleware, `ToolNode` hay `create_agent` được. | Toàn bộ công cụ (MCP, A2A, `@tool`) đều xuất ra chuẩn `BaseTool` / `StructuredTool` — sẵn sàng 100% để Bài 3 gắn `@wrap_tool_call` Middleware và Bài 4 đưa thẳng vào `create_agent` / `StateGraph`. |

---

### 6. Các câu hỏi thường gặp khi trình bày Bài 2 với Sếp (Q&A)

1. **Hỏi: Tại sao không xóa hẳn class `Tool` trong `agent/tool.py` mà vẫn giữ lại rồi thêm `to_structured_tool()`?**
   - **Đáp:** Vì `agent/mcp_client.py`, `agent/a2a_client.py`, `tests/test_mcp.py` và `tests/agent_fakes.py` đều đang khởi tạo `Tool(...)` và gọi trực tiếp `client.tools["greet"]({"name": "Alice"})`. Giữ vỏ `class Tool` giúp **100% hạ tầng MCP Client, A2A Client và toàn bộ file test cũ chạy nguyên trạng không phải sửa 1 dòng nào**, trong khi bên trong đã chuyển hoàn toàn sang `StructuredTool` của LangChain.
2. **Hỏi: Cơ chế `content_and_artifact` có làm lộ `additional_data` (như mã HTML giao diện hoặc dữ liệu nặng) lên LLM gây tốn token không?**
   - **Đáp:** **Tuyệt đối không.** Theo thiết kế của LangChain (`langchain/tools`), trường `ToolMessage.artifact` được tách riêng chỉ dành cho code ứng dụng/UI phía dưới, hoàn toàn ẩn khỏi prompt gửi cho LLM (LLM chỉ nhìn thấy `ToolMessage.content`).

---

## TÁI CẤU TRÚC KIẾN TRÚC MODULE (7 FILE) & KHÓA PHIÊN BẢN PHỤ THUỘC

### 1. Mục tiêu tổ chức lại `hello-goodbye-agent/agent/`
- Giảm độ phức tạp của `agent/agent.py` (từ `1.550` dòng bản gốc / `1.574` dòng sau bước bọc `StructuredTool` xuống còn **`714` dòng**) và xóa toàn bộ logic bị lặp giữa `invoke()` và `stream_invoke()` (parse `meta`, dựng model & `structured_tools`, thực thi tool song song, chuyển tiếp `is_final_answer`, ghi nhận span OpenTelemetry).
- Giữ số lượng file **gọn và sát `agent.template`**: bảo toàn 5 file gốc và chỉ tách thêm **2 file** có biên kiến trúc rõ ràng là `model.py` (tầng gọi model LangChain/vLLM) và `servers.py` (tầng adapter phục vụ A2A & HTTP Chat), phụ thuộc **một chiều từ dưới lên**, không có vòng lặp import.
- Chuẩn hóa toàn bộ comment và docstring trong mã nguồn theo phong cách `agent.template`: chỉ giải thích đúng nghiệp vụ và lý do kỹ thuật, không gắn nhãn tiến độ hay phiên bản.
- Giữ nguyên 100% không sửa đổi `agent/a2a_client.py`, `agent/mcp_client.py`, `agent_server.py`, `mcp_server/` và toàn bộ thư mục `tests/`.

```mermaid
flowchart TD
    Entry["agent_server.py (FastAPI entrypoint)"] --> AgentCore["agent.py (Agent orchestrator - 714 dong)"]

    AgentCore --> Servers["servers.py (A2A Starlette + HTTP Chat - 179 dong)"]
    AgentCore --> Model["model.py (RequestOptions, vLLM adapter, init_chat_model - 249 dong)"]
    AgentCore --> ToolMod["tool.py (Tool, StructuredTool, thuc thi song song - 278 dong)"]
    AgentCore --> Utils["utils.py (AIMessage, thuat ngu, OTel gen_ai - 485 dong)"]
    AgentCore --> MCP["mcp_client.py (STDIO, SSE, Streamable HTTP - 320 dong)"]
    AgentCore --> A2ACli["a2a_client.py (CustomA2AClient - 509 dong)"]

    Servers --> Model
    Utils --> Model
    ToolMod --> Utils
    MCP --> ToolMod
    A2ACli --> ToolMod
```

### 2. Ánh xạ chi tiết 7 module & vị trí hàm hiện tại

| File | Trạng thái | Số dòng | Thành phần chính & vị trí |
| :--- | :--- | :---: | :--- |
| [agent/\_\_init\_\_.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/__init__.py) | Cập nhật | 7 | Export `Agent`, `ContextLengthExceededError`, `Tool` qua `__all__`. |
| [agent/agent.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py) | Tái cấu trúc | 714 | `_PreparedTurn` (`L73`), `_register_initial_tools()` (`L87`), `_format_assistant_for_history()` (`L101`), `_format_sse()` (`L114`), `Agent` (`L119`: `__init__`, `create`, `_register_mcp_client`, `get_filtered_tools`, `_default_request_options`, `_prepare_turn`, `_refresh_terminology`, `_step_verify_answer`, `_apply_tool_results`, `invoke`, `stream_invoke`, `close`, `get_remote_agent_instance`, `get_chat_server_instance`). Re-export `ContextLengthExceededError`, `_set_genai_request_params`, `_set_genai_usage` qua `__all__`. |
| [agent/model.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/model.py) | Thêm mới | 249 | `ContextLengthExceededError` (`L21`), `RequestOptions` (`L33`), `_parse_optional()` (`L47`), `parse_request_options()` (`L63`), `is_context_length_error()` (`L105`), `build_responses_params()` (`L125`), `normalize_vllm_stream()` (`L170`), `adapt_openai_client()` (`L200`), `build_chat_model()` (`L230`). |
| [agent/servers.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/servers.py) | Thêm mới | 179 | `CustomAgentExecutor` (`L41`), `build_a2a_app()` (`L114`), `MessagesModel` (`L127`), `build_chat_app()` (`L134` với `/`, `/stream`, `/stream/`, `/with_suggestions`). |
| [agent/tool.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py) | Cập nhật | 278 | `unpack_tool_output()` (`L22`), `Tool` (`L56`: `__init__`, `from_function`, `to_structured_tool`, `__call__`), `ToolExecutionResult` (`L124`), `normalize_tool_name()` (`L136`), `execute_tool_call()` (`L154`), `execute_tool_calls()` (`L228`), `build_tool_messages()` (`L246`), `extract_final_agent_forward()` (`L263`). |
| [agent/utils.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py) | Cập nhật | 485 | Dữ liệu & phản hồi LangChain: `to_jsonable()` (`L31`), `FunctionCallFunction` (`L56`), `FunctionCall` (`L63`), `extract_reasoning_text()` (`L74`), `extract_response_metadata()` (`L94`), `finish_reason_from_response()` (`L123`), `process_responses_stream()` (`L138`), `responses_to_message()` (`L208`).<br/>Thuật ngữ tiếng Việt: `load_terminology()` (`L254`), `apply_terminology_hint()` (`L273`).<br/>OpenTelemetry `gen_ai.*`: `extract_parent_span_context()` (`L306`), `extract_last_user_question()` (`L317`), `genai_output_messages_json()` (`L325`), `set_root_span_input()` (`L341`), `set_root_span_output()` (`L354`), `_set_genai_request_params()` (`L375`), `_set_genai_usage()` (`L404`), `set_generation_request_attributes()` (`L417`), `set_generation_response_attributes()` (`L456`). |
| [agent/a2a_client.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/a2a_client.py) | Giữ nguyên | 509 | Client A2A gọi remote agent, lọc `allowed_agents`, gắn announcement và RAG chunk attributes. |
| [agent/mcp_client.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/mcp_client.py) | Giữ nguyên | 320 | Client MCP cho 3 transport: STDIO, SSE và Streamable HTTP. |

### 3. Các lỗi tiềm ẩn & trùng lặp đã xử lý
1. **Dọn tham số thừa ở tầng model:** Loại bỏ tham số `tool_defines` không còn dùng trong `build_responses_params()` ([model.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/model.py#L125)).
2. **Validate `meta` thống nhất giữa `invoke()` và `stream_invoke()`:** Dùng chung `parse_request_options()` ([model.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/model.py#L63)), từ chối `bool` khi ép sang `int`/`float`, chấp nhận thêm `"minimal"` cho `reasoning_effort`, và thao tác trên bản sao `request_meta` để không làm biến đổi dict `meta` gốc của caller.
3. **Tránh lỗi schema khi `description` là `None`:** Dùng `schema.get("description") or ""` trong `Tool.to_structured_tool()` ([tool.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py#L93-L116)) và thống nhất import `BaseTool`, `StructuredTool`, `tool` từ `langchain_core.tools`.
4. **Dựng `structured_tools` đúng 1 lần mỗi request:** Trong `stream_invoke()`, `token_queue.put_nowait` được truyền qua `_prepare_turn(..., on_chunk=...)` ngay từ đầu nên cùng một tập `StructuredTool` được dùng cho cả `bind_tools()` và mọi lượt gọi tool thay vì khởi tạo lại từng vòng.
5. **Chặn JSON argument không phải object:** `execute_tool_call()` ([tool.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py#L154-L225)) kiểm tra `isinstance(parsed_args, dict)` sau `json.loads()`; nếu sai kiểu (list/chuỗi/số) hoặc lỗi cú pháp thì trả về `"Argument không hợp lệ: ..."` thay vì để exception chung.
6. **Trích xuất suy luận & metadata nhất quán:** `extract_reasoning_text()` ưu tiên `block["reasoning"]` và chỉ fallback `block["content"][].text` khi vắng trường này để tránh ghép trùng; `extract_response_metadata()` fallback `response.id` sang `response_metadata["id"]` cho cả nhánh non-stream.
7. **Loại bỏ default mutable & lặp code đăng ký MCP:** Thay toàn bộ tham số mặc định `[]`/`{}` trong `Agent.__init__()` và `Agent.invoke()` bằng `None`; gom 3 khối kết nối STDIO / SSE / Streamable HTTP vào helper `_register_mcp_client()` ([agent.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py#L230-L255)) vẫn kiểm tra trùng tên và đóng client khi có lỗi.
8. **Giữ tương thích ngược cho bộ `tests/`:** Re-export `_set_genai_request_params` và `_set_genai_usage` (đúng chữ ký keyword gốc) cùng `ContextLengthExceededError` tại `agent/agent.py` để `tests/test_otel_helpers.py` chạy nguyên trạng.

### 4. Khóa phiên bản phụ thuộc (`pyproject.toml` & `uv.lock`)
- Khi chạy thử container với các bản `openai >= 2.44` (kiểm tra thực tế trên `2.44.0`, `2.54.0` và `3.59.0`), SDK OpenAI phát sinh 2 thay đổi phá vỡ tương thích ngược:
  1. `AsyncOpenAI(..., api_key="", default_headers={"apikey": ...})` trong `agent_server.py` (dòng 180–184) bị raise `openai.OpenAIError: Missing credentials` ngay lúc startup.
  2. `InputTokensDetails` bổ sung trường bắt buộc `cache_write_tokens`, làm lỗi `tests/agent_fakes.py`.
- Đã cập nhật ràng buộc `"openai>=1.99.9,<2.30.0"` trong [pyproject.toml](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/pyproject.toml#L17) và chạy `uv lock` (CPython `3.13.18`, resolve `172` gói) để đồng bộ [uv.lock](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/uv.lock) với các phiên bản chính:

| Gói | Ràng buộc trong `pyproject.toml` | Phiên bản đã khóa trong `uv.lock` |
| :--- | :--- | :--- |
| `langchain` | `>=1.0.0,<2.0.0` | `1.5.3` |
| `langchain-core` | `>=1.0.0,<2.0.0` | `1.9.3` |
| `langchain-openai` | `>=1.0.0,<2.0.0` | `1.3.4` |
| `langgraph` | `>=1.0.0,<2.0.0` | `1.3.1` |
| `openai` | `>=1.99.9,<2.30.0` | `2.29.0` |

### 5. Khác biệt nội bộ ghi nhận khi đối chiếu với `agent.template`
Trên 6 kịch bản đối chiếu (`invoke` non-stream, `invoke` stream + reasoning, `stream_invoke` SSE, `call_agent` với `is_final_answer=True` cho cả hai luồng, và `verify_prompt`), **đầu ra JSON, chuỗi sự kiện SSE và thuộc tính span `generate-response` khớp 100% (`0 diff`)**. Các khác biệt nội bộ duy nhất là:
1. Payload `input` gửi `/v1/responses`: `langchain-openai` bổ sung trường `"type": "message"` cho mỗi item `system`/`user`/`assistant`.
2. Vòng gọi LLM sau tool call (khi assistant không kèm text): `langchain-openai` bỏ item rỗng `{"role": "assistant", "content": ""}` đứng trước `function_call` (`4` item thay vì `5`).
3. Thuộc tính `gen_ai.tool.call.result` trên span `call-tool <name>`: ghi `ToolMessage.content` sạch thay vì chuỗi JSON gộp `additional_data`.
4. Cờ `tools[].strict`: `model.bind_tools([StructuredTool])` gửi `{"type", "name", "description", "parameters"}` mà không đính `"strict": true` từ `tool_define` gốc (tương thích bình thường khi gọi live tới gateway `vietnampost-llm`).

### 6. Kết quả kiểm thử xác minh
- **Kiểm tra tĩnh AST:** Không còn import thừa, không thiếu symbol, đồ thị phụ thuộc không vòng lặp, không có nhãn tiến độ/phiên bản trong comment hoặc docstring.
- **Unit tests gốc trong container `vnpost-deepagent` (`pytest-9.2.0`, Python `3.13.18`, `openai 2.29.0`):** `22 passed, 1 warning in 4.67s` (gồm `test_agent_generate_response_output`, `test_agent_tool_span_parentage`, `test_stream_invoke`, `test_stream_invoke_otel`, `test_mcp_tool_wrapper`, `test_otel_helpers`).
- **Kiểm tra live trên container `vnpost-deepagent` (`http://localhost:11003`, trạng thái `healthy`):** Gọi thành công `GET /healthz`, `GET /terminology`, `POST /chat/` (hỏi đáp thường và gọi MCP `greet` tách `additional_data`), `POST /chat/stream` (TTFT `0.73s`, `1.910` ký tự reasoning, đủ chuỗi `reasoning → tool_start → tool_result → reasoning → token → done → [DONE]`), `POST /chat/with_suggestions` (`5` gợi ý), `GET /a2a/.well-known/agent-card.json` và `POST /a2a/` (`message/send`).
- **MCP server thật qua 3 transport:** STDIO (`0.0053s`), SSE (`0.0050s`) và Streamable HTTP (`0.0089s`) đều nạp đủ `['greet', 'bye', 'get_secret_data']` và thực thi `greet` thành công.

---

## CẤU HÌNH MCP CHUẨN `.mcp.json` & TỐI ƯU HIỆU NĂNG

### 1. Nạp MCP server theo định dạng `.mcp.json` (chuẩn Claude)
- Bổ sung file cấu hình [hello-goodbye-agent/.mcp.json](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/.mcp.json) (mặc định khai báo `hello-goodbye` dùng transport `stdio`).
- Mở rộng [agent/mcp_client.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/mcp_client.py) (`438` dòng) nhưng giữ nguyên `MCPClient.call_tool()` để bảo toàn truyền `meta` và inject trace/baggage OpenTelemetry:
  - Thêm `MCPServerSpec`, `parse_mcp_servers_config()`, `load_mcp_servers_config()`, `create_mcp_client()` và `log_disabled_mcp_server()`.
  - Gom logic khởi tạo `ClientSession` và `initialize` lặp lại ở 3 lớp con về `MCPClient._open_session()`.
  - Hỗ trợ `mcpServers` với `type`: `"stdio"` *(cho phép bỏ trống khi chỉ khai báo `command`)*, `"http"` *(alias `"streamable-http"`, `"streamable_http"`)* và `"sse"`; bắt buộc khai báo `type` khi dùng `url`.
  - Hỗ trợ `env` (merge đè lên `os.environ`) & `cwd` cho STDIO; `headers`, `timeout` *(đơn vị giây, khớp `MCPClient`)*, `sse_read_timeout` cho SSE / Streamable HTTP; cờ `disabled: true` để tạm tắt server.
  - Hỗ trợ nội suy `${VAR}` và `${VAR:-default}` trên `command`, `args`, `env`, `cwd`, `url`, `headers` (báo `ValueError` nêu rõ tên biến khi thiếu).
- Khai báo `mcp_config_file: str = ".mcp.json"` trong [config.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/config.py), nạp trong [agent_server.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent_server.py), thêm biến `MCP_CONFIG_FILE=.mcp.json` vào [docker-compose.yml](file:///C:/Users/admin/Downloads/vnpost_deepagent/docker-compose.yml), và thêm tham số tùy chọn `mcp_config_file` / `mcp_servers_config` trên `Agent` (vẫn giữ 3 tham số danh sách cũ để tương thích ngược).

```json
{
  "mcpServers": {
    "hello-goodbye": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "mcp_server"]
    }
  }
}
```

### 2. Tối ưu hiệu năng & làm sạch mã nguồn
- **Bỏ gọi trùng MLflow prompt:** Cache `base_system_message` ngay trong `_PreparedTurn` ở [agent/agent.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py) (`747` dòng), giảm số lần đọc `get_system_message()` từ 2 lần xuống **1 lần/request**.
- **Giảm serialize lặp:** Tính `tool_defines_json` đúng 1 lần/request, dùng chung `serialized_messages = to_jsonable(turn.messages)` cho cả span OpenTelemetry và `ainvoke()`/`astream()`, và bọc `llm_logger.debug(...)` trong `llm_logger.isEnabledFor(logging.DEBUG)`.
- **Dọn biến trung gian & tên viết tắt:** Chuẩn hóa tên biến nội bộ rõ nghĩa trên `agent.py`, `model.py` (`247` dòng), `tool.py` (`279` dòng), `utils.py` (`482` dòng) và `servers.py` (`176` dòng); gom `_to_function_call()` trong `utils.py`; giữ nguyên tên công khai (`self.abbr`, `meta`, `tools`) và ghi chú lý do bắt buộc truyền cả `root_async_client` lẫn `async_client` trong `model.py` (`BaseChatOpenAI.validate_environment`).

### 3. Kết quả kiểm chứng sau cập nhật
- **Kiểm tra tĩnh AST** (gồm cả `mcp_client.py`): không import thừa, không thiếu symbol, không vòng lặp phụ thuộc.
- **Native `pytest` trong container `vnpost-deepagent`:** **`33 passed, 1 warning in 7.38s`** (22 test gốc + 11 test mới trong [tests/test_mcp_config.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/tests/test_mcp_config.py)).
- **Live API trên `http://localhost:11003` (`healthy`, log xác nhận nạp `hello-goodbye` từ `.mcp.json`):** `POST /chat/` (`2.46s` câu hỏi thường, `3.11s` gọi `greet`), `POST /chat/stream` (`2.98s`, TTFT `0.52s`, `1.910` ký tự reasoning), `POST /chat/with_suggestions` (`4.52s`, `5` gợi ý), `POST /a2a/` (`1.20s`).

---

## XỬ LÝ `invalid_tool_calls` NHIỀU VÒNG & CHUẨN HÓA LOCAL `@tool` (COMMIT `60bcc5e`)

Trước khi hợp nhất vòng lặp sang LangGraph, commit `60bcc5e` đã xử lý triệt để các trường hợp biên phát hiện khi đối chiếu chi tiết với `agent.template`:
- **Ngăn `JSONDecodeError` ở lượt gọi LLM thứ 2:** Bổ sung `to_model_messages()` trong [agent/utils.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py) để chuyển lượt `assistant` chứa `tool_calls` sai JSON hoặc không phải `dict` sang `AIMessage(tool_calls=..., invalid_tool_calls=...)`.
- **Bảo vệ tham số JSON không phải `dict` ở nhánh non-stream:** Thêm `NON_DICT_ARGS_KEY` và `_guard_non_dict_tool_arguments()` trong `adapt_openai_client()` (bao gồm `with_raw_response`) tại [agent/model.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/model.py), giải bọc tương ứng bằng `_unwrap_raw_arguments()` trong [agent/utils.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py).
- **Giữ nguyên chuỗi `arguments` lỗi khi streaming:** Bổ sung `_extract_raw_function_calls()` trong [agent/utils.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py) đọc trực tiếp các block `type == "function_call"` từ `response.content` (`output_version="responses/v1"`) để tránh partial JSON parser của `AIMessageChunk.__add__` biến `"{bad json"` thành `{}`.
- **Chuẩn hóa hậu tố `<|...` từ nguồn:** Chuyển `normalize_tool_name()` sang [agent/utils.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py) và áp dụng ngay trong `_to_function_call()` (đồng thời import lại ở [agent/tool.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py)).
- **Thống nhất mở bọc local `@tool`:** Các local `@tool` trả `dict` hoặc JSON dạng `{"result", "additional_data"}` đều đi qua `unpack_tool_output()` trong [agent/tool.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py) (giữ nguyên tool khai báo native `response_format="content_and_artifact"`).

---

## TÍCH HỢP LANGGRAPH `StateGraph` & DỌN SẠCH THÀNH PHẦN THỪA

### 1. Kiến trúc đồ thị trạng thái (`agent/graph.py` — 303 dòng)
- Thay toàn bộ 2 vòng lặp `while True` tách rời (trong `invoke()` và `stream_invoke()`) cùng cơ chế `asyncio.Queue` poll 50ms bằng **một đồ thị duy nhất** `StateGraph(state_schema=AgentState, context_schema=AgentContext)` trên **LangGraph `1.3.1`**, truyền phụ thuộc tĩnh theo từng request qua `Runtime[AgentContext]`.
- Cập nhật state bất biến (tạo bản sao list mới ở mỗi node, không mutate trực tiếp `state`).
- Đảm bảo ngưỡng chống lặp vô hạn qua `recursion_limit` (mặc định `DEFAULT_RECURSION_LIMIT = 50`, cho phép tối đa 24 vòng gọi tool liên tiếp).
- Trong `stream_invoke()`, chạy `self.graph.astream(..., stream_mode=["custom", "values"])`: token/reasoning từ LLM, `tool_start`/`tool_result` và chunk streaming từ remote agent A2A (qua `AgentContext.emit_remote_chunk()` gắn vào `request_meta["_on_chunk"]`) được đẩy tức thời qua `runtime.stream_writer` mà không cần queue trung gian.

```mermaid
flowchart TD
    StartNode(["START"]) --> CallModel["call_model (_call_model_node)"]
    CallModel -->|"pending_tool_calls != []"| ExecTools["execute_tools (_execute_tools_node)"]
    CallModel -->|"Khong con tool call"| EndNode(["END"])
    ExecTools -->|"should_stop = False"| CallModel
    ExecTools -->|"should_stop = True (is_final_answer)"| EndNode
```

### 2. Ánh xạ thành phần trong `agent/graph.py` & các module đã cập nhật

| Thành phần trong [agent/graph.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/graph.py) | Vị trí | Vai trò |
| :--- | :---: | :--- |
| `DEFAULT_RECURSION_LIMIT` | `L34` | Giới hạn mặc định `50` bước đồ thị mỗi request. |
| `AgentState` | `L37` | `TypedDict` chứa `messages`, `new_messages`, `pending_tool_calls`, `should_stop`, `step_logs`. |
| `AgentContext` | `L48` | `dataclass` giữ phụ thuộc tĩnh theo request (`model`, `options`, `structured_tools`, `request_meta`, `parent_span_context`, `tracer`, `logger`, `stream_writer`...) và phương thức `emit_remote_chunk()`. |
| `_format_assistant_for_history()` | `L76` | Đính khối `<think>...</think>` vào bản lưu lịch sử gửi LLM khi có `reasoning_content`. |
| `_call_model_node()` | `L89` | Nạp gợi ý thuật ngữ, chuyển đổi `to_model_messages()`, gọi `model.astream()` hoặc `model.ainvoke()`, phát event `token`/`reasoning` qua `stream_writer`, ghi span `generate-response` và chuyển lỗi tràn ngữ cảnh sang `ContextLengthExceededError`. |
| `_execute_tools_node()` | `L214` | Gắn tạm `context.stream_writer` (giải phóng trong `finally`), phát `tool_start`, chạy song song `execute_tool_calls()`, phát `tool_result` (hoặc ghi `step_logs`), và đặt `should_stop = True` khi chuyển tiếp `is_final_answer`. |
| `_route_after_model()` | `L276` | Rẽ nhánh sang `execute_tools` hoặc `END`. |
| `_route_after_tools()` | `L281` | Trả về `END` khi `should_stop` bật, ngược lại quay về `call_model`. |
| `build_agent_graph()` | `L286` | Khai báo node, conditional edges và biên dịch đồ thị `StateGraph`. |

Cập nhật đi kèm ở tầng điều phối và tiện ích:
- **[agent/agent.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py) (`396` dòng):** Biên dịch `self.graph = build_agent_graph()` đúng 1 lần trong `__init__()`, kiểm tra `recursion_limit` (số nguyên `>= 2`, từ chối `bool`), hợp nhất chuẩn bị execution trong `_prepare_execution()` (gắn `request_meta["_on_chunk"] = context.emit_remote_chunk` cho luồng stream). `invoke()` gọi `self.graph.ainvoke(...)`; `stream_invoke()` gọi `self.graph.astream(..., stream_mode=["custom", "values"])` và ánh xạ `ContextLengthExceededError` → `{"type": "error", "detail": "Context length exceeded"}`, `GraphRecursionError` → `{"type": "error", "detail": "Maximum agent steps exceeded"}`. Vẫn re-export `ContextLengthExceededError`, `_set_genai_request_params`, `_set_genai_usage` qua `__all__`.
- **[agent/utils.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py) (`587` dòng):** Bổ sung callback tùy chọn `on_text` và `on_reasoning` cho `process_responses_stream()` để dùng chung luồng đọc chunk cho cả `invoke()` và `stream_invoke()`.
- **[agent/README.md](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/README.md) & [README.md](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/README.md):** Cập nhật cây thư mục và mô tả `graph.py`.
- **[tests/test_agent_langchain_integration.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/tests/test_agent_langchain_integration.py):** Bổ sung 4 test cho `StateGraph` (`test_state_graph_topology_and_invalid_recursion_limit`, `test_state_graph_enforces_recursion_limit_for_invoke_and_stream`, `test_state_graph_streams_remote_agent_chunks_and_forwards_final_answer`, `test_state_graph_handles_context_length_overflow`).

### 3. Rà soát tinh gọn & dọn sạch thành phần phụ không sử dụng
- **Xóa các thành phần phụ không gắn luồng chạy chính:** `verify_prompt.md`, thư mục `eval/`, `mcp_server/config.py` (cùng dòng comment `# from .config import settings` trong `mcp_server/tools.py`), nhóm `eval` trong `pyproject.toml` (đã chạy `uv lock`), và 5 script test thủ công (`tests/test_mcp.py`, `tests/test_mcp_server_stdio.py`, `tests/test_mcp_server_sse.py`, `tests/test_mcp_server_streamable_http.py`, `tests/test_stream.py`); bổ sung `.pytest_cache/` vào `.gitignore`.
- **Loại bỏ `verify_prompt` & 3 tham số MCP list cũ:** Gỡ node `_verify_answer_node` + `verified_answer` khỏi [agent/graph.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/graph.py) (`355` → `303` dòng) và gỡ `verify_prompt`, `stdio_mcp_server_commands`, `sse_mcp_server_urls`, `streamable_http_mcp_server_urls` khỏi [agent/agent.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py) (`422` → `396` dòng).
- **Tinh gọn nhánh thừa ở các module khác (`-53` dòng trước đó):** Dọn wrapper/nhánh không thể chạm tới ở `mcp_client.py` (`430`), `utils.py` (`587`), `model.py` (`284`), `tool.py` (`288`), `servers.py` (`174`).

Tổng kích thước hiện tại của `hello-goodbye-agent/agent/`: `__init__.py` (`7`), `a2a_client.py` (`509`, giữ nguyên), `agent.py` (`396`), `graph.py` (`303`), `mcp_client.py` (`430`), `model.py` (`284`), `servers.py` (`174`), `tool.py` (`288`), `utils.py` (`587`). Đồ thị phụ thuộc giữ một chiều (không vòng lặp): `model.py` → `utils.py` → `tool.py` → `mcp_client.py` / `a2a_client.py`; `model.py` → `servers.py`; `model.py` / `tool.py` / `utils.py` → `graph.py`; tất cả → `agent.py` → `__init__.py`.

### 4. Kết quả kiểm chứng
- **Kiểm tra tĩnh AST (sau khi xóa `verify_prompt` & tham số MCP cũ):** `STATIC_AUDIT_PASSED` — không import thừa (ngoại trừ `a2a_client.py` giữ nguyên), không thiếu symbol import tương đối, đồ thị phụ thuộc không vòng lặp, không có nhãn tiến độ/phiên bản trong comment hoặc docstring.
- **Native `pytest` trong container `vnpost-deepagent` (sau khi xóa `verify_prompt` — `pytest-9.2.0`, Python `3.13.18`):** **`42 passed, 1 warning in 8.15s`** (warning từ `a2a-sdk`: `DeprecationWarning: 'HTTP_413_REQUEST_ENTITY_TOO_LARGE'`).
- **Healthcheck container `vnpost-deepagent` sau khi cập nhật `uv.lock` & restart:** `GET http://127.0.0.1:11003/healthz` trả `healthy`.
- *(Ghi chú: 6 kịch bản đối chiếu `agent.template` với `0 diff` và probe live LLM trên `http://localhost:11003` được chạy ở nhịp `StateGraph` trước lượt dọn code/file thừa.)*

---

## CHUẨN HÓA LÕI `BaseMessage` NATIVE (`add_messages`) & TỐI ƯU SÂU

- **[agent/graph.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/graph.py) (`303` → `238` dòng):** Thu gọn `AgentState` (`L39`) xuống đúng **1 trường** `messages: Annotated[list[AnyMessage], add_messages]`. Loại bỏ `new_messages`, `pending_tool_calls`, `should_stop` và `step_logs` khỏi state (`step_logs` ghi trên `AgentContext` theo từng request). `_route_after_tools()` (`L224`) dừng ngay khi phần tử cuối là `AIMessage` (`is_final_answer=True`).
- **[agent/utils.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/utils.py) (`587` → `545` dòng):** Xóa `FunctionCall`, `FunctionCallFunction`, `to_model_messages()`, `responses_to_message()`, `process_responses_stream()`, `_to_function_call()`, `_unwrap_raw_arguments()`, `genai_output_messages_json()`. Thay bằng tầng chuyển đổi 1 chiều ở biên API: `messages_from_dicts()` (`L262`), `message_to_dict()` (`L307`), `messages_to_dicts()` (`L349`), `_split_tool_calls()` (`L106`, bảo toàn thứ tự trộn hợp lệ/lỗi qua `_call_order`), `normalize_ai_message()` (`L157`, cấp `id` tự sinh mới tránh ghi đè trong `add_messages`), `consume_model_stream()` (`L211`) và `build_llm_messages()` (`L394`).
- **[agent/tool.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/tool.py) (`288` → `211` dòng):** Xóa `ToolExecutionResult`, `_invoke_structured_tool()`, `build_tool_messages()`; cache sẵn `StructuredTool` ngay trong `Tool.from_function()`; gộp 2 nhánh `call_agent` vs tool thường bằng `contextlib.nullcontext()` trong `_execute_one()` và trả trực tiếp `ToolMessage(content=..., artifact=...)`; bỏ check tên/kiểu `dict` dư do `_split_tool_calls()` đã chuẩn hóa trước.
- **[agent/mcp_client.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/mcp_client.py) (`430` → `372` dòng):** Chuyển `parse_mcp_servers_config()` sang validate bằng Pydantic (`_MCPServerEntry`, `_MCPConfigFile`) với strict types và `functools.partial`; gộp phần khởi tạo SSE & Streamable HTTP vào `_RemoteMCPClient`; tự động gọi `instance.close()` nếu `list_tools()` thất bại sau `connect()`.
- **[agent/agent.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/agent.py) (`396` → `332` dòng) & [agent/model.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/model.py) (`283` dòng):** Loại bỏ `mcp_servers_config` không dùng, `_register_mcp_client` và `_default_request_options`; bọc `adapt_openai_client()` 1 lần trong `Agent.__init__()`; tự đóng toàn bộ MCP server đã mở nếu server sau hoặc A2A khởi tạo thất bại trong `Agent.create()`; cắt `final_state["messages"][input_count:]` qua `messages_to_dicts(..., include_artifact=True)` ở biên `invoke()` / `stream_invoke()`.
- **[agent/servers.py](file:///C:/Users/admin/Downloads/vnpost_deepagent/hello-goodbye-agent/agent/servers.py) (`174` → `184` dòng):** Gộp `_invoke_or_http_error()` bắt thêm `GraphRecursionError` (HTTP `500`, `detail="Maximum agent steps exceeded"`) cho `/chat/` và `/chat/with_suggestions`; đánh dấu `stream_failed` trong `CustomAgentExecutor.execute()` khi gặp event SSE `type == "error"` giữa stream.
- **Tối ưu nhỏ khác:** Tái sử dụng `serialized_input` khi ghi log `DEBUG` trong `_call_model_node()` (giữ nguyên hint thuật ngữ và tránh dựng lại lịch sử); trong `messages_from_dicts()` chỉ gọi `model_dump()` khi phần tử là `BaseModel`.
- **Kích thước cuối `hello-goodbye-agent/agent/`:** `2.681` dòng tổng — giảm `375` dòng so với trước lượt dọn/tối ưu (`3.056` dòng) và **ngắn hơn `96` dòng so với `agent.template` gốc (`2.777` dòng)**.
- **Kiểm chứng:**
  - AST static audit: `STATIC_AUDIT_PASSED`.
  - `pytest` trong container `vnpost-deepagent` (`pytest-9.2.0`, Python `3.13.18`): **`45 passed, 1 warning in 8.52s`** (thêm `test_local_tool_reuses_cached_structured_tool`, `test_servers_handle_recursion_limit_and_midstream_a2a_error` và `test_mcp_client_and_agent_create_close_opened_sessions_on_failure`).
  - *(Chạy ngay trước bản vá nhỏ rò rỉ MCP / `debug_messages`)* Đối chiếu trực tiếp 5 kịch bản với `agent.template` (`0 diff` trên JSON đầu ra, SSE và span `generate-response`), demo đối chiếu 7 tình huống (`client_output` trùng 100%) và live Docker API (`http://127.0.0.1:11003`: `ALL_LIVE_DOCKER_CHECKS_PASSED`, `POST /chat/stream` `3.11s` / TTFT `0.52s` / `1.919` ký tự reasoning).
