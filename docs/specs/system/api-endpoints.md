# Đặc tả API dự kiến 

## 1. Phạm vi

Analysis API nhận câu hỏi, tạo phiên bất đồng bộ và cung cấp kết quả theo quyền truy cập. Đây là hợp đồng thiết kế dự kiến. Đường dẫn dưới đây dùng tiền tố `/api/v1` để phân biệt phiên bản API với phiên bản Agent.

## 2. Danh sách endpoint

| Method | Endpoint | Chức năng |
|---|---|---|
| `POST` | `/api/v1/analyses` | Tạo phiên phân tích, trả `analysis_id` và trạng thái `PENDING`. |
| `GET` | `/api/v1/analyses` | Xem danh sách phiên được phép truy cập, có phân trang. |
| `GET` | `/api/v1/analyses/{analysis_id}` | Xem trạng thái và thời điểm của phiên. |
| `GET` | `/api/v1/analyses/{analysis_id}/result` | Xem báo cáo, bằng chứng tham chiếu và lý do nếu kết quả một phần hoặc thất bại. |
| `GET` | `/api/v1/analyses/{analysis_id}/trace` | Xem lịch sử hành động, kế hoạch và điểm Utility AI nếu có. |
| `GET` | `/api/v1/analyses/{analysis_id}/queries` | Xem danh sách Semantic Query và kết quả được phép truy cập trong phiên. |
| `GET` | `/api/v1/analyses/{analysis_id}/queries/{query_id}` | Xem chi tiết một truy vấn thuộc phiên. |
| `GET` | `/health/live` | Kiểm tra tiến trình API còn sống. |
| `GET` | `/health/ready` | Kiểm tra API sẵn sàng phục vụ và các phụ thuộc thiết yếu. |

Evaluation Runner dùng các endpoint trên để chạy V1/V2/V3 và thu thập kết quả. Không công khai endpoint nhận SQL tùy ý. Orchestrator và Query Worker trao đổi qua RabbitMQ theo hợp đồng message riêng.

## 3. Tạo phiên

`POST /api/v1/analyses`

Ví dụ request

```json
{
  "question": "Doanh thu theo nhóm vật phẩm tháng 11/2025 là bao nhiêu?",
  "agent_version": "v1",
  "budget_override": {
    "max_queries": 3
  }
}
```

`agent_version` nhận `v1`, `v2` hoặc `v3`. Trường `budget_override` là **tùy chọn** (phục vụ câu hỏi phân tích mở / chẩn đoán và Evaluation Runner); chỉ được phép siết nhỏ hơn hoặc bằng trần mặc định phía server (`1 <= max_queries <= 8`, `1 <= max_plan_steps <= 15`, `5 <= session_timeout_seconds <= 90`), vượt trần trả `422`. API kiểm tra câu hỏi không rỗng, độ dài theo cấu hình và quyền dữ liệu. Khi hợp lệ, lưu phiên và yêu cầu phát `AnalysisRequested` bằng cơ chế có thể phục hồi.

Phản hồi dự kiến `202 Accepted`

```json
{
  "analysis_id": "a001",
  "status": "PENDING"
}
```

Có thể hỗ trợ header `Idempotency-Key` để gửi lại cùng yêu cầu sau lỗi mạng. Khóa gắn với người gọi và nội dung request. Dùng lại khóa với nội dung khác trả `409 Conflict`.

## 4. Trạng thái và kết quả

`GET /api/v1/analyses/{analysis_id}` trả `analysis_id`, `agent_version`, `status`, `created_at`, `started_at`, `finished_at` và lý do lỗi nếu có. Trạng thái gồm `PENDING`, `RUNNING`, `COMPLETED`, `PARTIAL`, `FAILED`.

`GET /api/v1/analyses/{analysis_id}/result` trả `200 OK` khi phiên kết thúc, gồm trạng thái và báo cáo hoặc lý do thất bại. Khi đang xử lý, trả `202 Accepted` cùng trạng thái hiện tại.

Ví dụ báo cáo

```json
{
  "analysis_id": "11111111-2222-4333-8444-555555555555",
  "status": "COMPLETED",
  "answer": "Nhóm Weapon có doanh thu 150.000 đơn vị tiền game trong tháng 11/2025.",
  "evidence": [
    {
      "query_id": "99999999-8888-4777-8666-555555555555",
      "metric": "total_revenue",
      "reported_value": 150000.0,
      "filters": {"month": "2025-11", "item_category": "Weapon"}
    }
  ],
  "limitations": []
}
```

Số liệu trên chỉ minh họa cấu trúc. Báo cáo `PARTIAL` nêu phần còn thiếu. Với `FAILED`, trả mã lỗi và lý do đã lọc thông tin nhạy cảm.

Danh sách phiên dùng tham số `limit` và `cursor` dự kiến. Trace và danh sách truy vấn cũng cần phân trang khi dài. Chi tiết truy vấn trả bộ lọc, Measure, Dimension, trạng thái, thời gian và dữ liệu được phép xem. Trace chứa hành động, kế hoạch, điểm Utility AI và lý do lựa chọn được lưu có cấu trúc.

## 5. Lỗi và quyền truy cập

| HTTP | Trường hợp |
|---|---|
| `400` / `422` | Request sai cấu trúc hoặc giá trị không hợp lệ. |
| `401` | Chưa xác thực hoặc thông tin xác thực không hợp lệ. |
| `403` | Người gọi không có quyền thực hiện thao tác. |
| `404` | Không tìm thấy phiên hoặc truy vấn được phép xem. |
| `409` | Xung đột khóa idempotency nếu tính năng này được bật. |
| `429` | Vượt giới hạn request hoặc số phiên đồng thời. |
| `503` | Phụ thuộc thiết yếu chưa sẵn sàng. |

Kiểm tra quyền trên server cho mọi endpoint đọc phiên và truy vấn. `query_id` phải thuộc `analysis_id` đang yêu cầu. Phản hồi lỗi không chứa secrets, SQL nội bộ nhạy cảm hoặc dữ liệu ngoài quyền truy cập.

## 6. Kiểm thử hợp đồng

- Tạo phiên hợp lệ cho V1/V2/V3 và theo dõi đến trạng thái cuối.
- Từ chối câu hỏi rỗng, phiên bản không hợp lệ và truy cập trái quyền.
- Kiểm tra truy vấn thuộc đúng phiên, phân trang và giới hạn request.
- Kiểm tra `PARTIAL`, `FAILED`, thời gian chờ và gửi lại request khi bật idempotency.
- Kiểm tra liveness và readiness khi phụ thuộc tạm dừng.

Chi tiết schema, cơ chế xác thực và giá trị giới hạn sẽ được cập nhật cùng triển khai FastAPI. Xem [trạng thái phiên](analysis-session-state.md) và [giới hạn hệ thống](system-functions-and-limits.md).
