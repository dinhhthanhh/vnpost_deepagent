# Tài liệu B: Stateful Graph Workflows và Corrective Two-Stage RAG trên LangGraph

## 1. Phương pháp đề xuất
Tài liệu B đề xuất kiến trúc **Stateful Document Analysis Graph** kết hợp **Corrective Two-Stage RAG** (Dense Embedding BGE-M3 + Cross-Encoder Reranking Qwen3-Reranker-8B). Thay vì để mô hình tự do nhảy bước trong một vòng lặp duy nhất, luồng thực thi được kiểm soát chặt chẽ qua `StateGraph` gồm các nút: `classify -> plan -> retrieve -> analyze -> compare -> verify -> synthesize`.

Điểm cốt lõi của phương pháp là nút **Verify** có rẽ nhánh điều kiện (`conditional_edges`): nếu bằng chứng trích xuất chưa đủ độ tin cậy, đồ thị tự động quay lại bước `retrieve` với truy vấn mở rộng (tối đa `max_retries` lần) hoặc kích hoạt `interrupt()` để yêu cầu chuyên gia kiểm duyệt.

## 2. Kết quả thực nghiệm chính
- Độ trung thực với nguồn (Faithfulness) tăng từ **76.4%** (RAG một pha không kiểm chứng) lên **94.2%** nhờ kết hợp BGE-M3 + Qwen3-Reranker-8B và vòng lặp `verify`.
- Tỷ lệ trích dẫn chính xác (Citation Accuracy) đạt **92.8%**.
- Độ trễ trung bình ở mức vừa phải: **3.20 giây**, tiêu thụ trung bình **1,950 tokens/yêu cầu**.

## 3. Ưu điểm và Nhược điểm
- **Ưu điểm**: Kiểm soát luồng thực thi minh bạch, hỗ trợ lưu tiến trình bền vững qua `PostgresSaver`, khôi phục chính xác sau gián đoạn và giảm mạnh hiện tượng ảo giác (hallucination).
- **Nhược điểm**: Cấu trúc đồ thị tương đối cố định lúc thiết kế; chưa linh hoạt khi gặp nhiệm vụ nghiên cứu mở đòi hỏi tự sinh danh sách công việc động (dynamic todo list) và phân công nhiều tác nhân con cô lập ngữ cảnh.

## 4. Khoảng trống nghiên cứu
Cần kết hợp khả năng điều phối trạng thái bền vững của đồ thị với cơ chế cô lập ngữ cảnh (context quarantine) khi đọc hàng chục tài liệu dung lượng lớn cùng lúc.
