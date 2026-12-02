# Nguyên tắc làm việc chung — AI Research Assistant & Reusable Agent Framework

- Ngôn ngữ trình bày mặc định: tiếng Việt học thuật, mạch lạc, có cấu trúc Markdown rõ ràng.
- Mọi thông tin trích từ tài liệu bắt buộc kèm trích dẫn `[Nguồn: <tên_tài_liệu>, trang <p>, chunk <c>]`; không suy diễn số liệu ngoài nguồn.
- Mọi phép tính số học, tỷ lệ phần trăm, ngân sách và quy đổi ngoại tệ bắt buộc gọi công cụ `calculator` hoặc `convert_currency`.
- Mọi thông tin thời tiết thực tế bắt buộc lấy từ `get_weather_forecast` (Open-Meteo).
- Khi cần xuất tệp báo cáo trên hệ thống tệp ảo, chỉ được ghi vào thư mục `/reports/`; tuyệt đối không ghi đè `/skills/` hoặc `/memory/`.
