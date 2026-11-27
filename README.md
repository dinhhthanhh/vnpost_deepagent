# VNPost Agent Lab

Dự án nghiên cứu và trình diễn kiến trúc Agent sử dụng **LangChain** kết nối với dịch vụ vLLM nội bộ của **VNPost** (`Qwen/Qwen3.8-27B-FP8`).

## Các năng lực đã triển khai

- **Khởi tạo Model thống nhất**: `init_chat_model` kết nối endpoint OpenAI-compatible nội bộ ([core/model_factory.py](vnpost_agent_lab/core/model_factory.py)).
- **LCEL & Structured Chain**: `ChatPromptTemplate | model | StrOutputParser` và `with_structured_output` ([chains/basic_chain.py](vnpost_agent_lab/chains/basic_chain.py)).
- **Tools & `ToolRuntime`**: `@tool` kết hợp `args_schema` (`WeatherRequest`, `AirQualityRequest`), hỗ trợ gọi song song nhiều công cụ, truy cập `runtime.context` (`UserContext`), `runtime.store` (bộ nhớ dài hạn) và `runtime.stream_writer` ([tools/weather_tools.py](vnpost_agent_lab/tools/weather_tools.py)).
- **Agent, Memory & Structured Output**: `create_agent` tích hợp `InMemorySaver` (ngắn hạn theo `thread_id`), `InMemoryStore` (dài hạn xuyên phiên) và `response_format=WeatherReport` ([agents/weather_agent.py](vnpost_agent_lab/agents/weather_agent.py)).
- **Middleware & Human-in-the-Loop**: `PIIMiddleware`, `ToolCallLimitMiddleware`, `ToolErrorMiddleware`, `SummarizationMiddleware` và `HumanInTheLoopMiddleware` (xin phê duyệt trước khi lưu tùy chọn người dùng).
- **Streaming đa chế độ**: `stream_mode=["updates", "messages", "custom"]` đọc `content_blocks` thời gian thực ([cli.py](vnpost_agent_lab/cli.py)).

## Chạy ứng dụng

```bash
uv run vnpost-lab
# hoặc: python -m vnpost_agent_lab.cli
```

Các lệnh thử nhanh trong giao diện hỏi đáp:
- Gõ câu hỏi bất kỳ để trò chuyện với Weather Agent (ví dụ: `"Thời tiết Hà Nội 3 ngày tới?"` hoặc `"Chất lượng không khí Hà Nội hôm nay thế nào? Có nên chạy bộ ngoài trời không?"` để xem gọi song song 2 công cụ).
- `"Lưu thành phố mặc định của tôi là Đà Nẵng"` → kiểm tra **Human-in-the-Loop (`y/n`)** và **Long-term Store**.
- `/new` → tạo phiên hội thoại mới (xóa lịch sử ngắn hạn), sau đó hỏi `"Thời tiết ở thành phố mặc định của tôi hôm nay thế nào?"` để kiểm chứng bộ nhớ dài hạn xuyên phiên.
- `/struct Thời tiết Hà Nội hôm nay?` → Agent gọi API thời tiết thật rồi xuất `WeatherReport`.
- `/chain Thời tiết khác khí hậu thế nào?` → chạy chuỗi LCEL cơ bản.

## Kiểm thử & Kiểm tra mã nguồn

```bash
pytest -v
ruff check vnpost_agent_lab tests
```
