# VNPost Agent Lab

Dự án triển khai **LangChain Weather Agent** kết nối dịch vụ vLLM nội bộ của **VNPost** (`Qwen/Qwen3.8-27B-FP8`), đóng gói **Docker + FastAPI** và trả trực tiếp nhật ký thực thi (`trace`) trên **Postman**.

## Các thành phần chính

- **[core/model_factory.py](vnpost_agent_lab/core/model_factory.py)**: Khởi tạo mô hình ngôn ngữ dùng chung qua `init_chat_model`.
- **[core/schemas.py](vnpost_agent_lab/core/schemas.py)**: Thiết lập `metadata` lưu định danh người dùng và các schema dữ liệu đầu vào/đầu ra.
- **[tools/weather_tools.py](vnpost_agent_lab/tools/weather_tools.py)**: Bộ 4 công cụ tra cứu thời tiết, chất lượng không khí và đọc/lưu thành phố mặc định.
- **[agents/weather_agent.py](vnpost_agent_lab/agents/weather_agent.py)**: Khởi tạo Agent tích hợp bộ nhớ hai tầng, lớp bảo vệ dữ liệu và phê duyệt con người.
- **[main.py](vnpost_agent_lab/main.py)**: Dịch vụ FastAPI gọn nhẹ (`/health`, `/chat`, `/chat/approve`) trả câu trả lời kèm mảng `trace` từng bước gọi LLM, công cụ và thời gian xử lý (`duration_ms`).

## Chạy Docker & Test trên Postman

```bash
docker compose up -d --build
```

- Import [postman/vnpost_agent_lab.postman_collection.json](postman/vnpost_agent_lab.postman_collection.json) vào Postman để test ngay.
- Hoặc mở tài liệu API tại `http://localhost:8000/docs`.
