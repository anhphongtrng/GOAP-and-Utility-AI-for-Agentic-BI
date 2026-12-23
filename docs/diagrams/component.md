# Component Diagram

## 1. Agent Orchestrator

![Component diagram 1](component-1.svg)

| Component | Trách nhiệm |
|---|---|
| Event Consumer | Kiểm tra schema message, chuyển sự kiện vào đúng phiên. |
| Session Coordinator | Điều phối phiên, chọn cơ chế V1/V2/V3 và quyết định bước tiếp theo. |
| World State Manager | Lưu trạng thái, kết quả, bằng chứng và lịch sử; kiểm tra kết quả đến muộn. |
| Budget Controller | Kiểm tra số truy vấn, bước, thời gian, chi phí và retry. |
| LLM Adapter | Gọi mô hình để hiểu câu hỏi, hỗ trợ chọn công cụ và tổng hợp báo cáo. |
| V1 Tool Selector | Dùng LLM chọn công cụ tiếp theo hoặc dừng. |
| Utility Scorer | V3 chấm điểm hướng khả thi, lưu điểm và lý do lựa chọn. |
| GOAP Planner | V2/V3 tìm kế hoạch theo Goal, State, Preconditions, Effects và Cost. |
| Action Executor | Thực hiện hành động, gửi truy vấn hoặc tính toán cục bộ; trả kết quả cho Coordinator. |
| Report Builder | Tổng hợp kết luận từ bằng chứng, ghi trạng thái cuối và báo cáo. |
| Event Publisher | Phát sự kiện truy vấn và kết quả phiên qua RabbitMQ. |

Khi nhận `QueryCompleted` hoặc `QueryFailed`, Coordinator cập nhật trạng thái, kiểm tra ngân sách và chọn bước tiếp theo. Nếu còn thiếu bằng chứng, Agent có thể gửi `QueryRequested` mới. Khi kết thúc, Agent lưu báo cáo và phát sự kiện kết quả phiên.

## 2. Query Worker và Semantic Layer

![Component diagram 2](component-2.svg)

| Component | Trách nhiệm |
|---|---|
| Message Consumer | Nhận `QueryRequested`, kiểm tra message và ACK theo chính sách xử lý. |
| Query Handler | Kiểm tra `query_id`, điều phối truy vấn và xử lý lỗi, retry có giới hạn. |
| Catalog | Định nghĩa Measure, Dimension, KPI, bộ lọc và quan hệ tương thích. |
| Query Validator | Kiểm tra yêu cầu, quyền dữ liệu, tổ hợp và giới hạn truy vấn. |
| SQL Generator | Ánh xạ danh mục sang SQL có tham số, tránh JOIN cộng trùng. |
| Query Engine | Chạy SQL bằng quyền đọc BI và áp dụng timeout. |
| Result Formatter | Chuẩn hóa dữ liệu, bộ lọc và metadata bằng chứng. |
| Query Result Store | Lưu kết quả theo `query_id` và hỗ trợ nhận diện truy vấn đã xử lý. |
| Event Publisher | Phát `QueryCompleted` hoặc `QueryFailed` khi đã ghi nhận kết quả cuối. |

## 3. Phạm vi sơ đồ

- Đây là thiết kế module dự kiến trong hai container của [Container Diagram](container.md).
- GOAP chỉ được dùng ở V2/V3, Utility AI chỉ được dùng ở V3. Cả ba phiên bản dùng chung Worker và Semantic Layer.
- Các mũi tên thể hiện phụ thuộc và dữ liệu trao đổi. Thứ tự từng lần gửi, nhận và xử lý sẽ được mô tả trong Sequence Diagram.
- Hợp đồng message và cơ chế phục hồi khi lưu kết quả hoặc publish lỗi cần được chi tiết hóa khi thiết kế messaging.
