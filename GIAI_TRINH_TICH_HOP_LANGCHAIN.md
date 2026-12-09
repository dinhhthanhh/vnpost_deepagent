# GIẢI TRÌNH KỸ THUẬT TÍCH HỢP LANGCHAIN & LANGGRAPH VÀO `agent.template`

> **Mục đích tài liệu:** Giải trình rõ ràng từng thay đổi (xóa gì, thêm gì, sửa gì, căn cứ mục nào trên tài liệu chính thức `https://docs.langchain.com/`, hạn chế của code cũ, lợi ích của code mới, và mức độ ảnh hưởng đến đầu ra hệ thống) để phục vụ review code và báo cáo kỹ thuật.
>
> **Nguyên tắc thực hiện:** Sửa trực tiếp từ mã nguồn gốc `agent.template` (commit baseline `d8e18f2` trên nhánh `main` của `vnpost_deepagent`). Chỉ sửa đúng phần tích hợp LangChain/LangGraph; giữ nguyên 100% vỏ giao tiếp API (`/chat`, `/chat/stream`, `/a2a`, `/healthz`, `/terminology`), MCP Server, A2A, MLflow, OpenTelemetry và tên hàm/biến cũ ở các phần không thay đổi bản chất.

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
