# Đặc tả trạng thái phiên phân tích

## 1. Phạm vi

Một phiên phân tích bắt đầu khi Analysis API nhận câu hỏi và kết thúc khi có báo cáo đầy đủ, báo cáo một phần hoặc lỗi cuối cùng. Mỗi phiên có một `analysis_id` và có thể chứa nhiều truy vấn có `query_id` riêng.

Đây là thiết kế dự kiến cho cả V1/V2/V3. Trạng thái vòng đời phiên được lưu trong PostgreSQL. `AgentState` lưu bằng chứng và tiến độ xử lý chung theo `analysis_id`. `WorldState` là biểu diễn các dữ kiện phục vụ GOAP ở V2/V3.

## 2. Các trạng thái

| Trạng thái | Ý nghĩa | Thành phần cập nhật |
|---|---|---|
| `PENDING` | API đã lưu phiên hợp lệ, đang chờ Orchestrator nhận yêu cầu. | Analysis API |
| `RUNNING` | Orchestrator đang hiểu câu hỏi, lập kế hoạch, chờ truy vấn hoặc tổng hợp báo cáo. | Agent Orchestrator |
| `COMPLETED` | Đã đạt mục tiêu và lưu báo cáo có bằng chứng. | Agent Orchestrator |
| `PARTIAL` | Đã có kết quả hữu ích nhưng còn thiếu bằng chứng hoặc mục tiêu chưa đạt do giới hạn hay lỗi. | Agent Orchestrator |
| `FAILED` | Không thể tạo báo cáo hữu ích và phiên đã dừng. Lưu mã lỗi và lý do. | Agent Orchestrator hoặc cơ chế phục hồi phiên |

`COMPLETED`, `PARTIAL` và `FAILED` là trạng thái cuối. Một phiên đã kết thúc không tự chuyển lại `RUNNING`. Người dùng muốn phân tích lại sẽ tạo phiên mới.

## 3. Sơ đồ chuyển trạng thái

```mermaid
stateDiagram-v2
    [*] --> PENDING: API lưu phiên
    PENDING --> RUNNING: Orchestrator nhận yêu cầu
    PENDING --> FAILED: Hết hạn chờ và không thể phục hồi
    RUNNING --> COMPLETED: Đủ bằng chứng, lưu báo cáo
    RUNNING --> PARTIAL: Dừng khi còn kết quả hữu ích
    RUNNING --> FAILED: Lỗi cuối, không có báo cáo hữu ích
    COMPLETED --> [*]
    PARTIAL --> [*]
    FAILED --> [*]
```

| Từ | Đến | Điều kiện |
|---|---|---|
| Chưa có phiên | `PENDING` | Câu hỏi hợp lệ, quyền truy cập đã kiểm tra và phiên được lưu thành công. |
| `PENDING` | `RUNNING` | Consumer nhận `AnalysisRequested` hợp lệ và giành quyền xử lý phiên. |
| `PENDING` | `FAILED` | Quá thời hạn chờ đã cấu hình và cơ chế phục hồi không thể đưa phiên vào xử lý. |
| `RUNNING` | `COMPLETED` | Mục tiêu đạt, báo cáo và bằng chứng đã được kiểm tra và lưu. |
| `RUNNING` | `PARTIAL` | Không thể hoàn tất do thiếu dữ liệu, hết ngân sách hoặc lỗi, nhưng còn kết quả có ích. |
| `RUNNING` | `FAILED` | Lỗi không thể phục hồi, hết thời hạn hoặc không có kết quả hữu ích. |

Trong lúc chờ `QueryCompleted` hoặc xử lý retry, phiên vẫn là `RUNNING`. `QueryFailed` kích hoạt đánh giá lỗi và kế hoạch, chưa tự động làm phiên `FAILED`.

## 4. Dữ liệu cần lưu

| Trường | Nội dung |
|---|---|
| `analysis_id` | ID duy nhất của phiên. |
| `owner_id` | Chủ phiên hoặc định danh quyền sở hữu để kiểm tra truy cập. |
| `question` | Câu hỏi gốc đã kiểm tra đầu vào. |
| `agent_version` | `v1`, `v2` hoặc `v3`. |
| `status` | Một trong năm trạng thái ở mục 2. |
| `created_at`, `started_at`, `finished_at`, `updated_at` | Thời điểm UTC. `started_at` và `finished_at` có thể rỗng trước khi đến giai đoạn tương ứng. |
| `agent_state` | Mục tiêu, bằng chứng đã có và tiến độ xử lý chung cho V1/V2/V3. |
| `world_state` | Các dữ kiện GOAP dùng khi lập kế hoạch ở V2/V3. V1 không cần trường này. |
| `query_ids` | Các truy vấn thuộc phiên và trạng thái của từng truy vấn. |
| `budget_usage` | Số truy vấn, lần gọi LLM, bước lập kế hoạch, thời gian và chi phí đã dùng. | f
| `report` | Báo cáo và tham chiếu `query_id`; có thể rỗng khi chưa kết thúc. |
| `error_code`, `error_message` | Mã lỗi và lý do đã lọc dữ liệu nhạy cảm. |
| `state_version` | Phiên bản bản ghi để kiểm soát cập nhật đồng thời. |

Lưu lịch sử hành động, điểm Utility AI nếu có, lần replanning và sự kiện lỗi theo `analysis_id`. Thông tin truy vấn, bộ lọc và kết quả được liên kết bằng `query_id`.

## 5. Xử lý sự kiện và phục hồi

1. API lưu `PENDING` và yêu cầu `AnalysisRequested` bằng cơ chế lưu bền vững có thể phục hồi khi publish lỗi, ví dụ transactional outbox.
2. Orchestrator kiểm tra trạng thái và phiên bản bản ghi trước khi chuyển sang `RUNNING`. Sự kiện trùng không khởi tạo thêm lượt xử lý.
3. Khi nhận `QueryCompleted`, Orchestrator kiểm tra `analysis_id`, `query_id`, cập nhật bằng chứng và ngân sách, rồi quyết định tiếp tục hoặc kết thúc.
4. Khi nhận `QueryFailed`, Orchestrator xem loại lỗi và ngân sách còn lại. Có thể lập lại kế hoạch, trả `PARTIAL` hoặc chuyển `FAILED`.
5. Khi kết thúc, lưu báo cáo, trạng thái và sự kiện chờ gửi trong cùng giao dịch. Phát `AnalysisCompleted` cho `COMPLETED` hoặc `PARTIAL` với trạng thái cụ thể trong payload. Phát `AnalysisFailed` cho `FAILED`.
6. Kết quả đến sau khi phiên đã kết thúc được ghi nhận để theo dõi và không thay đổi trạng thái cuối. Consumer xử lý idempotent theo ID sự kiện và phiên bản trạng thái.
7. Nếu Orchestrator dừng, cơ chế phục hồi kiểm tra phiên `RUNNING` và quyền sở hữu xử lý trước khi tiếp tục từ trạng thái đã lưu. Hết thời hạn thì kết thúc có lý do.

## 6. Ví dụ

Người dùng hỏi doanh thu theo nhóm vật phẩm tháng 11 tăng bao nhiêu so với tháng 10.

1. API tạo phiên `PENDING` và trả `analysis_id`.
2. Orchestrator chuyển `RUNNING`, gửi Q1 lấy doanh thu tháng 11.
3. Q1 hoàn tất. Phiên vẫn `RUNNING` khi Agent gửi Q2 lấy doanh thu kỳ trước.
4. Q2 hoàn tất, Agent tính tăng trưởng nếu có dữ liệu hợp lệ, kiểm tra bằng chứng và lưu `COMPLETED`.
5. Nếu Q2 không có dữ liệu kỳ trước, Agent có thể lưu `PARTIAL` với doanh thu hiện có và lý do chưa tính được tăng trưởng. Nếu không có kết quả hữu ích, phiên kết thúc `FAILED`.

## 7. Đọc trạng thái và kiểm thử

- `GET /analyses/{id}` trả trạng thái và thời điểm theo quyền xem phiên.
- `GET /analyses/{id}/result` trả báo cáo, lý do hoặc trạng thái chưa hoàn tất.
- `GET /analyses/{id}/trace` và `/queries` trả lịch sử và bằng chứng được phép xem.
- Kiểm thử mọi chuyển trạng thái hợp lệ và từ chối chuyển từ trạng thái cuối.
- Kiểm thử message trùng, kết quả đến muộn, timeout, hết ngân sách và Orchestrator dừng giữa phiên.
- Kiểm thử không mất yêu cầu hoặc sự kiện khi lưu thành công nhưng publish thất bại.

Xem thêm [luồng nhiều bước](../../diagrams/sequence-multi-step.md), [xử lý lỗi](../../diagrams/sequence-error-retry.md) và [kiến trúc](../../architecture.md).
