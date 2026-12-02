# Tài liệu C: Hierarchical Deep Agents với Planning, Subagent Isolation và Virtual Filesystem

## 1. Phương pháp đề xuất
Tài liệu C giới thiệu kiến trúc **Hierarchical Deep Agent Harness** (dựa trên Deep Agents v0.7) nhằm xử lý các nhiệm vụ nghiên cứu dài hơi (long-horizon tasks). Hệ thống trang bị cho tác nhân điều phối (`Research Supervisor`) bốn trụ cột:
1. **Opt-in Task Planning (`TodoListMiddleware`)**: Chủ động lập và cập nhật danh sách công việc qua công cụ `write_todos`.
2. **Subagent Context Isolation (`SubAgent` mode=`isolated`)**: Ủy quyền đọc từng tài liệu, so sánh số liệu và phản biện chéo cho các subagents chuyên biệt (`document_analyst`, `comparison_agent`, `reviewer`); Supervisor chỉ nhận bản đúc kết cô đọng thay vì toàn bộ log trung gian.
3. **Virtual Filesystem & Permissions (`FilesystemBackend` + `FilesystemPermission`)**: Lưu nháp và xuất báo cáo dài vào `/reports/**` mà không làm tràn cửa sổ ngữ cảnh.
4. **Progressive Skills (`SKILL.md`) & Summarization**: Chỉ nạp hướng dẫn chuyên môn khi cần và tự động tóm tắt lịch sử hội thoại dài.

## 2. Kết quả thực nghiệm chính
- Tỷ lệ hoàn thành nhiệm vụ nghiên cứu phức tạp đa tài liệu (Multi-step Task Completion Rate) đạt **93.5%** (vượt xa mức 58.0% của Single-Loop Agent trong Tài liệu A).
- Giảm **62%** lượng token dư thừa trong ngữ cảnh chính của Supervisor nhờ cô lập subagents.
- Độ trễ trung bình cao hơn hai kiến trúc trước: **6.80 giây**, tổng lượng token toàn phiên đạt **4,100 tokens/yêu cầu**.

## 3. Ưu điểm và Nhược điểm
- **Ưu điểm**: Xử lý xuất sắc bài toán tổng hợp nhiều tài liệu, lập kế hoạch linh hoạt, có bước phản biện độc lập (`reviewer`) và quản lý tệp báo cáo có cấu trúc.
- **Nhược điểm**: Chi phí token và độ trễ cao nếu lạm dụng cho các câu hỏi đơn giản; đòi hỏi một tầng **Semantic Router** phía trước để chỉ kích hoạt Deep Agents khi nhiệm vụ thực sự phức tạp.

## 4. Khoảng trống nghiên cứu
Thiếu cơ chế định tuyến thích ứng chi phí – độ trễ (Adaptive Cost-Aware Routing) để tự động chọn giữa LangChain Agent, LangGraph Workflow và Deep Agents theo độ khó thực tế của câu hỏi, cũng như chuẩn hóa thành bộ **YAML Agent Templates** tái sử dụng liên miền.
