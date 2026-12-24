# Kiến trúc Agentic BI

Xem [Architecture Diagram tổng thể](diagrams/architecture_diagram.md) để theo dõi các kết nối giữa thành phần.

## 1. Trách nhiệm các thành phần

Thiết kế dự kiến theo [phạm vi đề tài](project-scope.md). Các thành phần dưới đây là ranh giới trách nhiệm logic. Có thể triển khai chung tiến trình ở giai đoạn đầu khi phù hợp.

| Thành phần | Trách nhiệm | Đầu vào / đầu ra |
|---|---|---|
| Frontend (React) | Nhận câu hỏi, hiển thị trạng thái, báo cáo, bằng chứng và lịch sử thực thi. | Câu hỏi, lựa chọn phiên bản → Analysis API; trạng thái và báo cáo → giao diện. |
| Analysis API (FastAPI) | Xác thực, kiểm tra quyền và giới hạn request; tạo phiên, lưu câu hỏi, phát `AnalysisRequested`; cung cấp API trạng thái, kết quả và trace. | Request → `analysis_id` và trạng thái; ID → dữ liệu phiên được phép xem. |
| Agent Orchestrator | Điều phối phiên, gọi LLM, chọn cơ chế V1/V2/V3, quản lý trạng thái và ngân sách, gửi truy vấn, nhận kết quả, quyết định tiếp tục hoặc tổng hợp báo cáo. Bỏ qua kết quả muộn của phiên đã kết thúc. | `AnalysisRequested`, `QueryCompleted`, `QueryFailed` → `QueryRequested`, `AnalysisCompleted` hoặc `AnalysisFailed`. |
| LLM Adapter | Cung cấp interface hiểu câu hỏi, chọn công cụ ở V1 và tổng hợp báo cáo từ bằng chứng. Kiểm tra schema đầu ra, ghi thời gian, token và lỗi. | Câu hỏi, danh mục và bằng chứng → intent, tool call hoặc báo cáo có nguồn. |
| GOAP Planner | Ở V2/V3, tìm chuỗi hành động theo Goal, World State, Preconditions, Effects và Action Cost. Trả kế hoạch hoặc trạng thái không tìm được; Orchestrator cập nhật state từ kết quả thực tế và yêu cầu lập lại kế hoạch khi cần. | State, Goal, tập Action → kế hoạch và chi phí. |
| Utility AI | Ở V3, chấm điểm và xếp hạng các hướng phân tích khả thi theo tiêu chí và ngân sách. Ghi điểm thành phần, lý do và hướng chọn để Orchestrator chuyển thành Goal. | Câu hỏi, state, ứng viên, ngân sách → hướng chọn và điểm. |
| Budget Controller | Kiểm tra giới hạn truy vấn, bước lập kế hoạch, số lần gọi LLM, thời gian và chi phí trước khi thực thi. Tính cả retry và ngăn truy vấn lặp không cần thiết. Dùng chung cho V1/V2/V3. | Số liệu sử dụng, giới hạn → cho phép hoặc dừng có lý do. |
| RabbitMQ | Định tuyến sự kiện giữa API, Orchestrator và Worker. Cấu hình queue, ACK, publisher confirms, retry có giới hạn và DLQ. | Message có ID, phiên bản schema và correlation ID → consumer tương ứng. |
| Query Worker | Nhận và kiểm tra message, gọi Semantic Layer, lưu kết quả theo `query_id`, phát `QueryCompleted` hoặc `QueryFailed`. Xử lý message trùng, timeout và retry; chỉ ACK theo chính sách xử lý an toàn. | `QueryRequested` → kết quả hoặc lỗi truy vấn. |
| Semantic Layer | Quản lý Measure, Dimension, KPI và bộ lọc; kiểm tra tương thích và quyền dữ liệu, sinh SQL tham số hóa, giới hạn truy vấn và chuẩn hóa kết quả. Từ chối SQL tùy ý. | Semantic Query có cấu trúc → dữ liệu, metadata hoặc lỗi có cấu trúc. |
| PostgreSQL | Lưu dữ liệu RPG, phiên phân tích, kết quả truy vấn và trace. Áp dụng ràng buộc, index và tách quyền đọc BI khỏi quyền ghi trạng thái và migration. | SQL đã tham số hóa → bản ghi hoặc kết quả tổng hợp. |
| Evaluation Runner | Chạy cùng bộ câu hỏi trên V1/V2/V3 với cấu hình cố định, chấm theo đáp án và bằng chứng, ghi metric, trace và xuất CSV/JSON. | Bộ câu hỏi, đáp án, cấu hình → kết quả và báo cáo so sánh. |
| Logging và Observability | Thu thập log, metrics và trace theo `analysis_id`, `query_id`, `message_id`; theo dõi độ trễ, lỗi, queue, token và chi phí. Lọc secrets khỏi log. | Sự kiện vận hành → dữ liệu theo dõi và cảnh báo. |

## 2. Ranh giới giữa các phiên bản

- V1 dùng LLM chọn công cụ và quyết định tiếp tục hoặc dừng.
- V2 dùng LLM và GOAP để lập kế hoạch theo mục tiêu.
- V3 bổ sung Utility AI để ưu tiên hướng phân tích trước khi GOAP lập kế hoạch.
- Cả ba dùng chung API, dữ liệu, Semantic Layer, RabbitMQ, công cụ, kiểm soát ngân sách và cơ chế tổng hợp bằng chứng.

## 3. Luồng phối hợp dự kiến

1. API tạo phiên và gửi `AnalysisRequested` qua RabbitMQ.
2. Orchestrator hiểu câu hỏi, chọn hướng hoặc kế hoạch theo phiên bản và kiểm tra ngân sách.
3. Orchestrator gửi `QueryRequested`. Worker gọi Semantic Layer để truy vấn PostgreSQL.
4. Worker lưu kết quả và phát `QueryCompleted` hoặc `QueryFailed`. Orchestrator kiểm tra phiên, cập nhật bằng chứng và quyết định bước tiếp theo.
5. Khi đủ bằng chứng hoặc hết giới hạn, Orchestrator lưu báo cáo và trạng thái cuối, phát sự kiện hoàn tất hoặc thất bại. API cung cấp trạng thái và báo cáo cho giao diện.

Định nghĩa payload, routing, chính sách retry và idempotency sẽ được chi tiết hóa trong tài liệu hợp đồng message khi triển khai.
