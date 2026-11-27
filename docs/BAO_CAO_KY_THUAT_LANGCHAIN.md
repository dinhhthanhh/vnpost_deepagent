# Báo cáo Kỹ thuật: Tổng quan LangChain, Đối chiếu Tài liệu Chuẩn và Tiến độ Triển khai `vnpost-agent-lab`

**Dự án:** `vnpost-agent-lab`  
**Phiên bản nền tảng:** Python `3.11+` · `langchain 1.5.2` · `langgraph 1.2.24` · `langchain-openai 1.8.5`  
**Hạ tầng mô hình ngôn ngữ:** Dịch vụ vLLM nội bộ VNPost (`Qwen/Qwen3.8-27B-FP8`)  
**Trạng thái kiểm thử tự động:** `18/18` bài kiểm thử đơn vị và tích hợp đạt chuẩn (`pytest`), mã nguồn sạch chuẩn `ruff`

---

## 1. Giới thiệu về LangChain và Khả năng Ứng dụng Thực tế

### 1.1. LangChain là gì?

Mô hình ngôn ngữ lớn (LLM) khi hoạt động độc lập chỉ có khả năng nhận văn bản và sinh văn bản dựa trên dữ liệu đã được huấn luyện tĩnh; mô hình tự thân **không thể** tra cứu dữ liệu thời gian thực, không có bộ nhớ giữa các phiên làm việc, không tự kiểm soát an toàn dữ liệu nhạy cảm và không đảm bảo đầu ra đúng định dạng JSON phục vụ tích hợp phần mềm.

**LangChain** là framework chuẩn hóa tầng kết nối giữa mô hình ngôn ngữ lớn với hệ thống phần mềm doanh nghiệp. Thay vì viết mã điều phối thủ công cho từng nhà cung cấp mô hình, LangChain cung cấp bộ giao diện thống nhất để xây dựng ứng dụng AI có khả năng hành động (Agentic Applications).

### 1.2. LangChain giải quyết được những bài toán gì?

Khi áp dụng chuẩn kiến trúc của LangChain hiện đại (`langchain >= 1.5`), hệ thống giải quyết trọn vẹn 7 nhóm năng lực cốt lõi:

1. **Chuẩn hóa kết nối mô hình (`Models`):** Khởi tạo thống nhất qua `init_chat_model`, cho phép kết nối tới hạ tầng tự vận hành nội bộ (như cụm vLLM của VNPost) hoặc thay đổi mô hình chỉ qua cấu hình mà không phải sửa mã nghiệp vụ.
2. **Kết nối công cụ và API nghiệp vụ (`Tools & ToolRuntime`):** Cho phép mô hình tự quyết định thời điểm cần gọi hàm Python hoặc REST API bên ngoài, kiểm tra chặt chẽ tham số đầu vào bằng Pydantic Schema và truyền ngữ cảnh định danh người dùng ẩn (`UserContext`) không lộ ra phía LLM.
3. **Đầu ra có cấu trúc (`Structured Output`):** Ép kết quả trả về của mô hình hoặc của cả vòng lặp Agent tuân thủ tuyệt đối kiểu dữ liệu Pydantic (`WeatherReport`), sẵn sàng trả trực tiếp qua REST API hoặc lưu cơ sở dữ liệu.
4. **Quản lý bộ nhớ hai tầng (`Short-term & Long-term Memory`):**
   - *Bộ nhớ ngắn hạn theo phiên (`Checkpointer` / `thread_id`):* Duy trì mạch hội thoại nhiều lượt hỏi - đáp liên tiếp.
   - *Bộ nhớ dài hạn liên phiên (`BaseStore` / `namespace`):* Lưu trữ thông tin, tùy chọn cá nhân hóa của người dùng xuyên suốt nhiều phiên hội thoại độc lập.
5. **Kiểm soát an toàn và vận hành qua tầng trung gian (`Middleware & Guardrails`):** Tự động lọc thông tin định danh cá nhân (PII như email), giới hạn số vòng gọi công cụ chống lặp vô hạn, bắt và chuyển hóa lỗi API thành thông báo an toàn, và tự động tóm tắt lịch sử khi hội thoại kéo dài.
6. **Phê duyệt của con người (`Human-in-the-Loop - HITL`):** Tự động đóng băng trạng thái thực thi ngay trước các thao tác nhạy cảm (ghi/sửa dữ liệu), chờ con người xác nhận đồng ý hoặc từ chối rồi mới tiếp tục thực thi.
7. **Phản hồi thời gian thực (`Multi-mode Streaming`):** Hiển thị đồng thời từng cụm từ mô hình sinh ra, trạng thái gọi công cụ và thông điệp tiến độ bên trong công cụ (`stream_writer`) giúp giảm độ trễ cảm nhận của người dùng.

### 1.3. Vị trí của LangChain trong lộ trình kiến trúc tổng thể

Để phát triển hệ thống AI bài bản, tránh phức tạp hóa sớm nhưng vẫn mở rộng được cho bài toán lớn, hệ sinh thái được phân tách rõ thành 3 tầng kế thừa nhau:

```mermaid
flowchart LR
    LC["LangChain: Chuẩn hóa Model, Tool, Memory, Middleware (Đã triển khai)"]
    LG["LangGraph: Điều phối đồ thị trạng thái và Multi-Agent (Giai đoạn kế tiếp)"]
    DA["Deep Agents: Tự lập kế hoạch dài hạn và Subagents (Giai đoạn nâng cao)"]
    LC --> LG --> DA
```

| Thành phần | Vai trò cốt lõi | Khi nào sử dụng | Trạng thái tại `vnpost-agent-lab` |
| :--- | :--- | :--- | :--- |
| **LangChain** | Xây dựng nhanh một Agent hoàn chỉnh xoay quanh vòng lặp `Model -> Tool -> Kết quả`, tích hợp sẵn bộ nhớ, middleware an toàn, HITL và đầu ra có cấu trúc qua hàm `create_agent`. | Bài toán trợ lý tra cứu, hỏi đáp nghiệp vụ đơn miền, trích xuất dữ liệu có cấu trúc. | **Đã hoàn thành và kiểm chứng thực tế.** |
| **LangGraph** | Khung điều phối cấp thấp dưới dạng đồ thị trạng thái (`StateGraph` gồm `Node`, `Edge`, `Conditional Edge`), kiểm soát xác định từng nhánh rẽ nghiệp vụ. | Khi hệ thống có nhiều miền nghiệp vụ cần định tuyến tường minh (ví dụ: Tra cứu bưu gửi + Hỏi đáp quy định RAG + Khiếu nại) hoặc phối hợp nhiều Agent. | Nền tảng runtime bên dưới `create_agent` đã hoạt động; phần thiết kế `StateGraph` tùy chỉnh thuộc giai đoạn kế tiếp. |
| **Deep Agents** | Tầng Agent tự chủ mức cao xây trên LangGraph, bổ sung công cụ lập kế hoạch (`write_todos`), không gian tệp nháp và ủy quyền tác vụ cho các Subagent cô lập ngữ cảnh. | Các tác vụ nghiên cứu, tổng hợp báo cáo phức tạp kéo dài nhiều bước, xử lý tài liệu lớn. | Giai đoạn nâng cao sau khi hoàn thiện tầng LangGraph và RAG. |

---

## 2. Đánh giá Tương thích Thực tế trên Hạ tầng AI Nội bộ VNPost

Một nguyên tắc kỹ thuật quan trọng từ tài liệu LangChain là không mặc định một endpoint tương thích giao thức OpenAI sẽ hỗ trợ đầy đủ mọi tính năng nâng cao của Agent. Nhóm phát triển đã thực hiện kiểm chứng thực nghiệm trực tiếp trên các dịch vụ vLLM nội bộ của VNPost:

| Hạng mục hạ tầng | Endpoint nội bộ & Mô hình | Kết quả kiểm chứng thực tế với LangChain | Ghi chú cấu hình kỹ thuật |
| :--- | :--- | :--- | :--- |
| **Chat & Reasoning LLM** | `https://ai.vnpost.vn/vllm-qwen38-27b/v1`<br/>`Qwen/Qwen3.8-27B-FP8` (`128k` context) | **Hoạt động đầy đủ:** Hội thoại nhiều lượt, gọi `tool_calls` đơn và song song, nhận `ToolMessage`, `with_structured_output`, `create_agent(..., response_format=...)` và token streaming. | Máy chủ vLLM Qwen3.8 chỉ chấp nhận `reasoning_effort` thuộc tập `{"low", "medium", "xhigh"}` (truyền `"high"` gây lỗi HTTP `400`). Đã khóa kiểu an toàn bằng `Literal["low", "medium", "xhigh"]` trong `vnpost_agent_lab/config/settings.py`. |
| **Embedding Model** | `https://ai.vnpost.vn/vllm-bge-m3/v1`<br/>`BAAI/bge-m3` (vector `1024` chiều) | **Tương thích tốt:** Sẵn sàng phục vụ đánh chỉ mục và tìm kiếm ngữ nghĩa cho mô-đun RAG giai đoạn tiếp theo. | Khi dùng `OpenAIEmbeddings` cần bật `check_embedding_ctx_length=False` để gửi chuỗi văn bản thô trực tiếp tới vLLM. |
| **Reranker Service** | `https://ai.vnpost.vn/vllm-qwen3-reranker-8b/rerank`<br/>`Qwen/Qwen3-Reranker-8B` | **Tương thích qua HTTP Client:** Sẵn sàng làm tầng xếp hạng lại kết quả truy xuất văn bản nội bộ. | Tích hợp qua REST endpoint `/rerank` chuyên biệt ở tầng `integrations/`. |

> [!IMPORTANT]
> Toàn bộ mã nguồn trong kho lưu trữ hiện tại được cấu hình chuyên biệt, tối giản cho hạ tầng nội bộ VNPost (`ai.vnpost.vn`), hoàn toàn không phụ thuộc vào khóa API thương mại bên ngoài (OpenAI hay Google Gemini).

---

## 3. Đối chiếu Chi tiết Tài liệu Chính thức LangChain với Mã nguồn Dự án

Bảng dưới đây đối chiếu từng chuyên mục trong tài liệu chính thức của **LangChain Python (`docs.langchain.com`)** với các thành phần đã được hiện thực hóa trong `vnpost-agent-lab`:

| Chuyên mục trên LangChain Docs | Khái niệm / API chuẩn của LangChain | Hiện thực hóa trong `vnpost-agent-lab` | Trạng thái |
| :--- | :--- | :--- | :--- |
| **1. Models** | Khởi tạo mô hình chuẩn hóa bằng `init_chat_model`, cấu hình `timeout`, `max_retries`, `temperature`, `reasoning_effort`. | Hàm `get_chat_model()` tại `vnpost_agent_lab/core/model_factory.py` đọc cấu hình tập trung từ `Settings` tại `vnpost_agent_lab/config/settings.py`. | **Hoàn thành (100%)** |
| **2. Messages & Content Blocks** | Sử dụng `HumanMessage`, `AIMessage`, `ToolMessage` và đọc đầu ra chuẩn hóa qua thuộc tính `.content_blocks`. | Vòng lặp nhận diện `chunk.content_blocks` (`block["type"] == "text"`) tại `vnpost_agent_lab/cli.py` và kiểm thử tại `tests/integration/test_weather_agent.py`. | **Hoàn thành (100%)** |
| **3. Prompts & LCEL Chains** | Tách biệt prompt bằng `ChatPromptTemplate`; ghép nối pipeline tuyến tính `Prompt \| Model \| OutputParser` cho tác vụ đơn giản không cần Agent. | Định nghĩa `WEATHER_SYSTEM_PROMPT` & `CHAT_PROMPT` tại `vnpost_agent_lab/core/prompts.py`; hàm `build_basic_chain()` tại `vnpost_agent_lab/chains/basic_chain.py`. | **Hoàn thành (100%)** |
| **4. Structured Output** | Hai cơ chế chuẩn: (1) `model.with_structured_output(Schema)` cho gọi đơn lẻ, và (2) `create_agent(..., response_format=Schema)` cho Agent có gọi công cụ. | Schema `WeatherReport` tại `vnpost_agent_lab/core/schemas.py`; `build_structured_chain()` tại `vnpost_agent_lab/chains/basic_chain.py`; `build_structured_weather_agent()` tại `vnpost_agent_lab/agents/weather_agent.py` trả kết quả qua khóa `structured_response`. | **Hoàn thành (100%)** |
| **5. Tools & Schema Validation** | Định nghĩa công cụ với `@tool`, ràng buộc đầu vào bằng `args_schema` (Pydantic `BaseModel` + `@field_validator`), hỗ trợ gọi song song nhiều công cụ (`parallel tool calling`). | Schema `WeatherRequest` và `AirQualityRequest` tại `vnpost_agent_lab/core/schemas.py`; bộ 4 công cụ `get_weather_forecast`, `get_air_quality`, `get_default_city`, `save_default_city` tại `vnpost_agent_lab/tools/weather_tools.py`. | **Hoàn thành (100%)** |
| **6. ToolRuntime & Context Injection** | Tiêm `ToolRuntime[Context]` vào hàm công cụ để truy cập `runtime.context`, `runtime.store`, `runtime.stream_writer` mà không làm lộ tham số này lên JSON Schema của LLM. | Định nghĩa `@dataclass(frozen=True) UserContext` tại `vnpost_agent_lab/core/schemas.py`; khai báo `context_schema=UserContext` trong `create_agent` và sử dụng `runtime: ToolRuntime[UserContext]` trong toàn bộ 4 công cụ tại `vnpost_agent_lab/tools/weather_tools.py`. | **Hoàn thành (100%)** |
| **7. Agents (`create_agent`)** | Khởi tạo Agent chuẩn mới bằng `langchain.agents.create_agent` (thay thế hoàn toàn `AgentExecutor` và `create_react_agent` cũ). | Hàm `build_weather_agent()` và `build_structured_weather_agent()` tại `vnpost_agent_lab/agents/weather_agent.py`. | **Hoàn thành (100%)** |
| **8. Streaming** | Kết hợp đa chế độ `stream_mode=["updates", "messages", "custom"]` để vừa nhận token tức thời, vừa bắt sự kiện gọi công cụ/middleware, vừa hiển thị tiến độ từ bên trong công cụ. | Hàm `_stream_agent_turn()` tại `vnpost_agent_lab/cli.py` kết hợp phát tiến độ qua `runtime.stream_writer(...)` tại `vnpost_agent_lab/tools/weather_tools.py`. | **Hoàn thành (100%)** |
| **9. Short-term Memory** | Lưu trạng thái hội thoại theo luồng `thread_id` thông qua `checkpointer` (`InMemorySaver`) kết hợp tự động tóm tắt khi hội thoại vượt ngưỡng. | Gắn `InMemorySaver()` và `SummarizationMiddleware(trigger=("messages", 16), keep=("messages", 6))` tại `vnpost_agent_lab/agents/weather_agent.py`; lệnh `/new` trên CLI tạo `thread_id` mới để kiểm chứng tách phiên. | **Hoàn thành (100%)** |
| **10. Long-term Memory** | Lưu trữ dữ liệu bền vững liên phiên qua `BaseStore` (`InMemoryStore`) tổ chức theo `namespace` và `user_id`. | Đọc/ghi trên namespace `("user_preferences",)` theo `runtime.context.user_id` tại `vnpost_agent_lab/tools/weather_tools.py`; giữ nguyên dữ liệu sau khi đổi phiên bằng `/new`. | **Hoàn thành (100%)** |
| **11. Middleware & Guardrails** | Gắn lớp bảo vệ trước/sau mô hình và công cụ: ẩn dữ liệu nhạy cảm (`PIIMiddleware`), chặn vòng lặp (`ToolCallLimitMiddleware`), xử lý ngoại lệ công cụ (`ToolErrorMiddleware`). | Cấu hình đầy đủ trong `build_weather_agent()` và hàm `_handle_tool_error()` tại `vnpost_agent_lab/agents/weather_agent.py`, kèm trích xuất thông báo trực quan qua `extract_middleware_notices()`. | **Hoàn thành (100%)** |
| **12. Human-in-the-Loop (HITL)** | Dùng `HumanInTheLoopMiddleware(interrupt_on=...)` tạm dừng Agent trước thao tác ghi dữ liệu, đọc `__interrupt__` và tiếp tục bằng `Command(resume={"decisions": [...]})`. | Cấu hình chặn `save_default_city` tại `vnpost_agent_lab/agents/weather_agent.py`; xử lý hỏi `y/n` và gửi `Command(resume=...)` tại `vnpost_agent_lab/cli.py`. | **Hoàn thành (100%)** |
| **13. Testing Agents** | Tách biệt kiểm thử đơn vị (mock HTTP client) và kiểm thử tích hợp Agent tất định bằng mô hình giả lập hỗ trợ `bind_tools` mà không phụ thuộc mạng ngoài. | Xây dựng `FakeChatModel(BaseChatModel)` tại `tests/conftest.py`; `7` bài unit test HTTP/schema tại `tests/unit/test_weather_client.py`, `2` bài unit test LCEL/structured tại `tests/unit/test_chains.py`, `9` bài integration test toàn luồng Agent (bao gồm gọi song song 2 công cụ) tại `tests/integration/test_weather_agent.py`. | **Hoàn thành (100%)** |
| **14. Observability (LangSmith)** | Hỗ trợ theo dõi vết thực thi (`trace`) tự động của mọi bước gọi Model/Tool thông qua biến môi trường chuẩn mà không sửa code nghiệp vụ. | Khai báo sẵn mẫu biến cấu hình `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` trong `.env.example`. | **Sẵn sàng bật qua cấu hình** |
| **15. Retrieval (RAG)** | Nạp tài liệu, chia nhỏ (`TextSplitter`), sinh vector (`Embeddings`), truy xuất kết hợp xếp hạng lại (`Reranker`) đóng gói thành công cụ tra cứu tri thức. | Hạ tầng `BAAI/bge-m3` và `Qwen3-Reranker-8B` đã kiểm chứng tương thích. | **Thuộc giai đoạn kế tiếp** |
| **16. Multi-Agent & Custom Graph** | Thiết kế đồ thị `StateGraph` rẽ nhánh xác định, Supervisor / Subagents và phối hợp nhiều tác nhân chuyên biệt. | Thuộc phạm vi **LangGraph** và **Deep Agents** sau khi bổ sung thêm miền tri thức RAG. | **Thuộc giai đoạn kế tiếp** |

---

## 4. Kiến trúc Phân lớp và Luồng Thực thi trong Mã nguồn

### 4.1. Cấu trúc phân lớp tách biệt trách nhiệm (Clean Layered Architecture)

Mã nguồn tại gói `vnpost_agent_lab/` được tổ chức tối giản, tách bạch hoàn toàn giữa cấu hình, mô hình/schema lõi, client giao tiếp dịch vụ ngoài, định nghĩa công cụ và tầng điều phối Agent:

```mermaid
flowchart TD
    CLI["Giao diện dòng lệnh tương tác (cli.py)"]
    AG["Tầng điều phối Agent và Middleware (agents/weather_agent.py)"]
    CH["Tầng chuỗi tuyến tính LCEL (chains/basic_chain.py)"]
    TL["Tầng công cụ và ToolRuntime (tools/weather_tools.py)"]
    CORE["Tầng hạt nhân: Model Factory, Schemas, Prompts (core/)"]
    CFG["Tầng cấu hình môi trường tập trung (config/settings.py)"]
    INT["Tầng tích hợp dịch vụ ngoài: OpenMeteoClient (integrations/weather/)"]
    VLLM["Cụm vLLM nội bộ VNPost (Qwen3.8-27B-FP8)"]
    API["Dịch vụ dữ liệu thực tế (Open-Meteo API)"]

    CLI --> AG
    CLI --> CH
    AG --> TL
    AG --> CORE
    CH --> CORE
    TL --> INT
    TL --> CORE
    CORE --> CFG
    CORE --> VLLM
    INT --> API
```

Điểm nhấn kỹ thuật trong thiết kế phân lớp này:
- **Tầng `integrations/` không phụ thuộc LangChain:** Lớp `OpenMeteoClient` tại `vnpost_agent_lab/integrations/weather/open_meteo_client.py` là thuần Python + `httpx`, hỗ trợ tiêm `http_client` phục vụ kiểm thử đơn vị độc lập và chuẩn hóa toàn bộ lỗi mạng/HTTP/JSON thành ngoại lệ miền `OpenMeteoError`.
- **Tầng `tools/` mỏng và rõ ràng:** Chỉ đảm nhận kiểm tra đầu vào qua `args_schema=WeatherRequest`, phát thông điệp tiến độ qua `runtime.stream_writer`, đọc/ghi `runtime.store` và gọi `OpenMeteoClient`.
- **Tầng `agents/` tập trung chính sách kiểm soát:** Toàn bộ 5 lớp middleware an toàn được khai báo tập trung tại một điểm duy nhất trong `build_weather_agent()`, không làm phình mã xử lý giao diện ở `cli.py`.

### 4.2. Sơ đồ tuần tự một lượt thực thi của Weather Agent

```mermaid
sequenceDiagram
    actor User as Người vận hành CLI
    participant Agent as Weather Agent
    participant MW as Hệ thống Middleware
    participant LLM as VNPost vLLM Qwen3.8-27B
    participant Tool as Weather Tools và ToolRuntime
    participant Store as Checkpointer và Store
    participant API as Open-Meteo API

    User->>Agent: Nhập câu hỏi hoặc yêu cầu lưu tùy chọn
    Agent->>MW: Quét đầu vào qua PIIMiddleware để ẩn email nhạy cảm
    MW->>Store: Nạp lịch sử theo thread_id và tóm tắt nếu vượt 16 tin nhắn
    MW->>LLM: Gửi System Prompt + Lịch sử + JSON Schema của 3 công cụ
    LLM-->>Agent: Trả quyết định gọi công cụ (tool_calls)
    alt Gọi công cụ thay đổi dữ liệu save_default_city
        Agent->>MW: Kích hoạt HumanInTheLoopMiddleware tạm dừng luồng
        MW-->>User: Hiển thị yêu cầu xác nhận phê duyệt y hoặc n
        User->>Agent: Gửi quyết định qua Command resume
    end
    Agent->>Tool: Thực thi công cụ kèm ngữ cảnh ẩn UserContext
    Tool-->>User: Đẩy thông điệp tiến độ tức thời qua stream_writer
    alt Tra cứu thời tiết get_weather_forecast
        Tool->>API: Tìm tọa độ địa lý và lấy dự báo 1-7 ngày
        API-->>Tool: Trả số liệu thực tế hoặc ném OpenMeteoError
    else Truy xuất tùy chọn get hoặc save_default_city
        Tool->>Store: Đọc hoặc ghi InMemoryStore theo user_id
        Store-->>Tool: Xác nhận trạng thái lưu trữ liên phiên
    end
    Tool-->>LLM: Đóng gói kết quả hoặc thông báo lỗi từ ToolErrorMiddleware
    LLM-->>User: Phát luồng văn bản trả lời qua chuẩn content_blocks
```

---

## 5. Hướng dẫn Vận hành và Kịch bản Trình diễn Trực tiếp (Demo Runbook)

### 5.1. Chuẩn bị và khởi chạy

Từ thư mục gốc dự án (`vnpost_deepagent`), đảm bảo file `.env` đã có thông số kết nối vLLM nội bộ (có thể sao chép trực tiếp từ `.env.example`):

1. **Chạy bộ kiểm thử tự động (xác nhận toàn bộ 15 kịch bản chuẩn trước khi demo):**
   ```powershell
   uv run pytest -v
   ```

2. **Khởi động giao diện trình diễn tương tác:**
   ```powershell
   uv run vnpost-lab
   ```
   *(Hoặc chạy qua module Python: `uv run python -m vnpost_agent_lab.cli`)*

Khi khởi chạy thành công, màn hình hiển thị mã phiên hiện tại (`thread_id=session-...`) và danh sách lệnh điều khiển:
- Nhập câu hỏi bình thường: Chạy **Weather Agent** đầy đủ Streaming, Tool Calling, Memory, Middleware và HITL.
- `/new`: Khởi tạo phiên hội thoại mới (`thread_id` mới) để trình diễn sự khác biệt giữa bộ nhớ ngắn hạn và bộ nhớ dài hạn.
- `/struct <câu hỏi>`: Trình diễn Agent gọi API thời tiết thật và ép đầu ra về đối tượng Pydantic `WeatherReport`.
- `/chain <câu hỏi>`: Trình diễn pipeline tuyến tính **LCEL** (`Prompt | Model | StrOutputParser`) không qua vòng lặp Agent.
- `quit`: Kết thúc chương trình.

---

### 5.2. Sáu kịch bản trình diễn toàn diện các tính năng LangChain

Dưới đây là 6 kịch bản tuần tự giúp minh họa trực quan toàn bộ năng lực của LangChain trong 5–7 phút:

#### Kịch bản 1: Gọi song song nhiều công cụ (`Parallel Tool Calling`) + Tiến độ thời gian thực (`stream_writer`)
- **Câu nhập mẫu:**
  ```text
  Chất lượng không khí và thời tiết Đà Nẵng hôm nay thế nào? Có nên chạy bộ ngoài trời không?
  ```
- **Cơ chế LangChain được trình diễn:**
  1. Mô hình tự phân tích câu hỏi và phát đồng thời **2 lệnh gọi công cụ** trong cùng một lượt suy luận: `get_weather_forecast` (thời tiết) và `get_air_quality` (chỉ số AQI, bụi mịn PM2.5, PM10, Ozone, tia UV).
  2. Terminal in ngay hai lệnh gọi `[Tool] get_weather_forecast(...)` và `[Tool] get_air_quality(...)`.
  3. Khi hai công cụ truy vấn Open-Meteo, `runtime.stream_writer` đẩy liên tiếp các dòng `[Tiến độ] Đang tra cứu...` theo thời gian thực.
  4. Mô hình tổng hợp chéo cả hai nguồn dữ liệu (nhiệt độ/gió và mức độ ô nhiễm không khí/UV) để đưa ra lời khuyên chạy bộ ngoài trời thuyết phục, phát trực tiếp từng cụm từ qua chuẩn `content_blocks`.

#### Kịch bản 2: Bộ nhớ ngắn hạn theo phiên (`InMemorySaver` / `thread_id`)
- **Câu nhập mẫu (ngay sau Kịch bản 1, không nhắc lại tên thành phố):**
  ```text
  Thế độ ẩm và tốc độ gió hiện tại ở đó là bao nhiêu?
  ```
- **Cơ chế LangChain được trình diễn:**
  - Nhờ `checkpointer=InMemorySaver()` gắn với `thread_id` hiện hành, Agent hiểu ngay *"ở đó"* chính là **Đà Nẵng** và đối chiếu lại dữ liệu vừa tra cứu trong lịch sử hội thoại để trả lời chính xác mà không cần hỏi lại người dùng.

#### Kịch bản 3: Phê duyệt của con người (`Human-in-the-Loop`) + Ghi bộ nhớ dài hạn (`InMemoryStore`)
- **Câu nhập mẫu:**
  ```text
  Hãy lưu Hà Nội làm thành phố mặc định của tôi.
  ```
- **Cơ chế LangChain được trình diễn:**
  1. Mô hình quyết định gọi `save_default_city({'city': 'Hà Nội'})`.
  2. `HumanInTheLoopMiddleware` lập tức **tạm dừng** đồ thị thực thi trước khi hàm chạm vào bộ nhớ và hiển thị lời nhắc trên CLI:
     ```text
     [Phê duyệt] Cho phép chạy save_default_city({'city': 'Hà Nội'})? (y/n):
     ```
  3. *Thử nghiệm từ chối:* Nhập `n` -> Agent nhận quyết định `reject` qua `Command(resume=...)`, không ghi dữ liệu và phản hồi lịch sự rằng thao tác lưu đã bị hủy theo yêu cầu người dùng.
  4. *Thử nghiệm chấp thuận:* Nhập lại câu trên và gõ `y` -> Công cụ được phép thực thi, lưu `{"default_city": "Hà Nội"}` vào `InMemoryStore` theo `user_id="vnpost_demo_user"`.

#### Kịch bản 4: Kiểm chứng bộ nhớ dài hạn xuyên phiên (`/new` + `ToolRuntime.store`)
- **Thao tác mẫu (2 bước liên tiếp):**
  ```text
  /new
  ```
  Sau khi hệ thống báo đã chuyển sang `thread_id` mới hoàn toàn (lịch sử chat ngắn hạn trống rỗng), nhập tiếp:
  ```text
  Thời tiết hôm nay ở chỗ tôi thế nào?
  ```
- **Cơ chế LangChain được trình diễn:**
  1. Dù phiên chat mới không hề biết người dùng ở đâu, Agent tự động gọi `get_default_city()` để kiểm tra `InMemoryStore` của `vnpost_demo_user`, lấy ra `"Hà Nội"`.
  2. Tiếp theo Agent tự động chuỗi hóa bước 2: gọi `get_weather_forecast({'city': 'Hà Nội', 'forecast_days': 1})` và báo cáo thời tiết Hà Nội hoàn chỉnh. Đây là minh họa tiêu biểu cho năng lực suy luận nhiều bước kết hợp bộ nhớ dài hạn của Agent.

#### Kịch bản 5: Lớp bảo vệ an toàn dữ liệu (`PIIMiddleware`) và chống sập khi lỗi dữ liệu (`ToolErrorMiddleware`)
- **Câu nhập mẫu 1 (kiểm tra lọc PII):**
  ```text
  Email của tôi là nguyenvana@vnpost.vn, xem giúp thời tiết Huế hôm nay.
  ```
  - **Kết quả quan sát:** Trước khi tin nhắn được gửi tới máy chủ LLM, màn hình hiện `[Middleware: PII] Đã che thông tin email nhạy cảm.` — địa chỉ email thực đã được thay thế thành chuỗi ẩn `[REDACTED_EMAIL]`.
- **Câu nhập mẫu 2 (kiểm tra bắt lỗi công cụ an toàn):**
  ```text
  Xem thời tiết thành phố XyzKhongTonTai123 hôm nay.
  ```
  - **Kết quả quan sát:** `OpenMeteoClient` ném ngoại lệ `OpenMeteoError("Không tìm thấy thành phố...")`. Thay vì làm văng lỗi dừng chương trình, `ToolErrorMiddleware` bắt ngoại lệ này, chuyển thành `ToolMessage` báo lỗi để LLM thông báo rõ ràng bằng tiếng Việt cho người dùng.

#### Kịch bản 6: Trích xuất dữ liệu có cấu trúc (`Structured Output`) và Chuỗi đơn giản (`LCEL`)
- **Câu nhập mẫu 1 (`response_format=WeatherReport`):**
  ```text
  /struct Báo cáo thời tiết TP Hồ Chí Minh hiện tại
  ```
  - **Kết quả quan sát:** Agent vẫn gọi `get_weather_forecast` để lấy số liệu thật từ Open-Meteo, nhưng bước cuối trả về đúng đối tượng chuẩn kiểu dữ liệu để tích hợp hệ thống:
    ```text
    [Structured Output] WeatherReport(city='Thành phố Hồ Chí Minh', temperature_c=..., humidity_percent=..., wind_kmh=..., summary='...')
    ```
- **Câu nhập mẫu 2 (`LCEL Chain`):**
  ```text
  /chain Giải thích ngắn gọn chỉ số độ ẩm tương đối là gì?
  ```
  - **Kết quả quan sát:** Đi thẳng qua đường ống `CHAT_PROMPT | model | StrOutputParser()`, phản hồi nhanh cho các tác vụ hỏi đáp tĩnh không cần chi phí điều phối của Agent.

---

## 6. Lộ trình Mở rộng Kỹ thuật Tiếp theo

Trên nền tảng tầng **LangChain** đã hoàn thiện, sạch chuẩn và có bộ kiểm thử tự động bảo vệ, hệ thống sẵn sàng mở rộng tuần tự theo đúng kiến trúc tham chiếu:

1. **Bổ sung Mô-đun Truy xuất Tri thức Nội bộ (Agentic RAG với LangChain):**
   - Xây dựng tầng `integrations/vector/` và công cụ tra cứu văn bản nghiệp vụ sử dụng trực tiếp hai dịch vụ nội bộ đã kiểm chứng của VNPost: embedding `BAAI/bge-m3` kết hợp xếp hạng lại `Qwen/Qwen3-Reranker-8B`.
2. **Nâng cấp Điều phối Đa luồng Nghiệp vụ bằng `LangGraph` (`StateGraph`):**
   - Khi hệ thống có đồng thời nhiều nhóm công cụ (Tra cứu dữ liệu thời gian thực + Tra cứu quy định/bưu chính qua RAG), chuyển tầng điều phối tổng lên đồ thị trạng thái `StateGraph` của LangGraph để định tuyến tường minh, kiểm soát trạng thái xác định và tách biệt ngữ cảnh từng nhánh xử lý.
3. **Ứng dụng `Deep Agents` cho Bài toán Tự chủ Nhiều Bước:**
   - Triển khai trên các tác vụ tổng hợp báo cáo, đối soát hoặc phân tích tài liệu dài cần khả năng tự lập kế hoạch (`write_todos`), lưu nháp trung gian và phân rã công việc cho các Subagent chuyên trách.
