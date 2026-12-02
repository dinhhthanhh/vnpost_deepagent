# Tài liệu A: Kiến trúc ReAct và Tool-Augmented Agents trong LangChain

## 1. Phương pháp đề xuất
Tài liệu A trình bày kiến trúc **ReAct Single-Loop Agent** sử dụng cơ chế `create_agent` kết hợp vòng lặp `Model -> Tool Call -> Tool Result -> Model`. Thay vì dựa hoàn toàn vào tri thức tham số tĩnh của mô hình ngôn ngữ lớn (LLM), tác nhân chủ động lựa chọn công cụ tính toán AST, tra cứu tài liệu hoặc gọi Web API dựa trên mô tả schema Pydantic.

Bên cạnh vòng lặp cơ bản, phương pháp đề xuất tích hợp tầng **Composable Middleware** gồm `PIIMiddleware` (ẩn thông tin định danh cá nhân), `ToolCallLimitMiddleware` (chặn vòng lặp vô hạn) và `ToolErrorMiddleware` (chuyển ngoại lệ thành phản hồi văn bản để mô hình tự phục hồi).

## 2. Kết quả thực nghiệm chính
- Độ chính xác lựa chọn công cụ (Tool Selection Accuracy) đạt **91.5%** trên các tác vụ đơn bước và hai bước.
- Độ trễ trung bình (Average Latency) thấp nhất trong nhóm tác nhân tự chủ: **1.45 giây** (P95 = 2.60 giây), tiêu thụ trung bình **820 tokens/yêu cầu**.

## 3. Ưu điểm và Nhược điểm
- **Ưu điểm**: Triển khai gọn nhẹ, độ trễ thấp, chi phí token tiết kiệm, rất phù hợp cho hỏi đáp công cụ trực tiếp (Tool QA) và RAG đơn tài liệu.
- **Nhược điểm**: Khi chuỗi suy luận kéo dài quá 6–8 bước hoặc phải đối chiếu đồng thời nhiều tài liệu dài, cửa sổ ngữ cảnh bị phình to (context bloat), làm tỷ lệ hoàn thành nhiệm vụ đa bước giảm xuống chỉ còn **58.0%** và thiếu cơ chế kiểm chứng chéo độc lập trước khi kết luận.

## 4. Khoảng trống nghiên cứu
Chưa giải quyết bài toán lưu trạng thái từng nút để khôi phục sau sự cố (checkpointing) ở mức quy trình tường minh và chưa hỗ trợ tạm dừng chờ phê duyệt con người (Human-in-the-loop) cho các hành động nhạy cảm.
