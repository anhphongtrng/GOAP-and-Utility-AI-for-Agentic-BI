# Đặc tả Bảng mã lỗi chuẩn (Error Taxonomy)

## 1. Phạm vi và nguyên tắc thiết kế

Tài liệu này chuẩn hóa toàn bộ mã lỗi nội bộ dùng chung cho **Analysis API**, **Agent Orchestrator**, **Query Worker**, **Semantic Layer** và **LLM Adapter**, đồng bộ với [hợp đồng API](api-endpoints.md), [Semantic Layer Catalog](../data-layer/semantic-catalog.md), [Messaging Contract](../agent/messaging-contract.md) và [GOAP & Utility AI](../agent/goap-utility-design.md).

Các nguyên tắc bắt buộc:
- **Phân loại rạch ròi `RETRYABLE` vs `NON_RETRYABLE`:** Lỗi tạm thời do hạ tầng mới được retry trong giới hạn ngân sách và `deadline_at`; lỗi dữ liệu, sai schema, vi phạm whitelist, thiếu quyền hay hết ngân sách bị từ chối ngay.
- **Tách lỗi truy vấn khỏi lỗi phiên:** `QueryFailed` chưa tự động làm phiên `FAILED` — Orchestrator dựa trên mã lỗi và ngân sách để replan, trả `PARTIAL` hoặc kết thúc `FAILED`.
- **Không lộ thông tin nhạy cảm:** `error_message` trả ra API hoặc sự kiện không bao giờ chứa câu SQL nội bộ, tên bảng/cột nhạy cảm, stack trace, API key, connection string hay dữ liệu ngoài quyền truy cập.
- **Không nhầm dữ liệu hợp lệ thành lỗi:** Kết quả rỗng (`rows = []`, `is_empty = true`) và KPI không xác định do mẫu số `0` / thiếu kỳ trước (`UNDEFINED_*`) là trạng thái nghiệp vụ hợp lệ (`COMPLETED`), **không** phải lỗi hệ thống.

---

## 2. Cấu trúc JSON lỗi chuẩn (API & Event)

### 2.1. Phản hồi lỗi đồng bộ từ Analysis API

```json
{
  "error": {
    "code": "IDEMPOTENCY_CONFLICT",
    "message": "Khóa yêu cầu đã được sử dụng cho một câu hỏi hoặc cấu hình khác.",
    "retryable": false,
    "correlation_id": "11111111-2222-4333-8444-555555555555"
  }
}
```

### 2.2. Mã lỗi trong phiên bất đồng bộ (`app.analysis_sessions` / `QueryFailed` / `AnalysisFailed`)
Lưu đồng nhất hai trường `error_code` (chuỗi `UPPER_SNAKE_CASE` theo bảng dưới) và `error_message` (thông báo tiếng Việt an toàn, tối đa 500 ký tự).

---

## 3. Phân loại `RETRYABLE` vs `NON_RETRYABLE` và Bảng ánh xạ đầy đủ

### 3.1. Nhóm lỗi API, Xác thực & Giới hạn Request

| Mã lỗi (`error_code`) | Loại | HTTP | Tác động phiên / Retry | Thông báo tiếng Việt an toàn |
|---|---|---|---|---|
| `INVALID_REQUEST` | `NON_RETRYABLE` | `400` / `422` | Từ chối tạo phiên | Yêu cầu không đúng định dạng hoặc thiếu trường bắt buộc. |
| `EMPTY_QUESTION` | `NON_RETRYABLE` | `422` | Từ chối tạo phiên | Câu hỏi không được để trống. |
| `QUESTION_TOO_LONG` | `NON_RETRYABLE` | `422` | Từ chối tạo phiên | Câu hỏi vượt quá độ dài tối đa cho phép. |
| `INVALID_AGENT_VERSION` | `NON_RETRYABLE` | `422` | Từ chối tạo phiên | Phiên bản Agent không hợp lệ (chỉ hỗ trợ `v1`, `v2`, `v3`). |
| `PROMPT_INJECTION_DETECTED` | `NON_RETRYABLE` | `400` | Từ chối ngay | Câu hỏi chứa nội dung không hợp lệ hoặc vi phạm chính sách an toàn. |
| `UNAUTHORIZED` | `NON_RETRYABLE` | `401` | Từ chối truy cập | Chưa xác thực hoặc thông tin xác thực không hợp lệ. |
| `FORBIDDEN` | `NON_RETRYABLE` | `403` | Từ chối truy cập | Bạn không có quyền thực hiện thao tác hoặc xem phiên này. |
| `ANALYSIS_NOT_FOUND` | `NON_RETRYABLE` | `404` | Không tìm thấy | Không tìm thấy phiên phân tích được phép truy cập. |
| `QUERY_NOT_FOUND` | `NON_RETRYABLE` | `404` | Không tìm thấy | Không tìm thấy truy vấn thuộc phiên phân tích này. |
| `IDEMPOTENCY_CONFLICT` | `NON_RETRYABLE` | `409` | Từ chối tạo phiên | Khóa yêu cầu đã được sử dụng cho nội dung khác. |
| `RATE_LIMIT_EXCEEDED` | `RETRYABLE` *(phía client)* | `429` | Client thử lại sau `Retry-After` | Hệ thống đang giới hạn tần suất yêu cầu, vui lòng thử lại sau. |
| `SERVICE_UNAVAILABLE` | `RETRYABLE` *(phía client)* | `503` | Phụ thuộc chưa sẵn sàng | Dịch vụ tạm thời chưa sẵn sàng, vui lòng thử lại sau. |

### 3.2. Nhóm lỗi Semantic Layer & Truy vấn BI (Query Worker)

| Mã lỗi (`error_code`) | Loại | HTTP *(khi phản ánh)* | Hành vi Worker / Orchestrator | Thông báo tiếng Việt an toàn |
|---|---|---|---|---|
| `RAW_SQL_REJECTED` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Hệ thống không cho phép thực thi truy vấn SQL tùy ý. |
| `UNKNOWN_MEASURE` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` (Orchestrator có thể sửa/replan) | Chỉ số yêu cầu không nằm trong danh mục dữ liệu hỗ trợ. |
| `UNKNOWN_DIMENSION` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Chiều phân tích yêu cầu không nằm trong danh mục hỗ trợ. |
| `UNKNOWN_KPI` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | KPI yêu cầu không nằm trong danh mục hỗ trợ. |
| `INCOMPATIBLE_FACT_TABLES` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` (tách thành 2 query độc lập) | Không thể kết hợp các chỉ số từ hai nguồn dữ liệu khác nhau trong cùng một truy vấn. |
| `INCOMPATIBLE_DIMENSION` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Chiều phân tích không tương thích với chỉ số đã chọn. |
| `INVALID_FILTER_OPERATOR` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Toán tử lọc không được hỗ trợ. |
| `INVALID_FILTER_VALUE` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu. |
| `FILTER_VALUE_TOO_LARGE` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Danh sách giá trị trong bộ lọc vượt quá giới hạn cho phép. |
| `LIMIT_EXCEEDED` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Số dòng kết quả yêu cầu vượt quá giới hạn tối đa. |
| `DATE_RANGE_EXCEEDED` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Khoảng thời gian truy vấn vượt quá giới hạn tối đa cho phép. |
| `TOO_MANY_DIMENSIONS` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Số chiều phân tích trong một truy vấn vượt quá giới hạn. |
| `TOO_MANY_FILTERS` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Số lượng bộ lọc trong một truy vấn vượt quá giới hạn. |
| `TOO_MANY_METRICS` | `NON_RETRYABLE` | `400` | 0 retry → `QueryFailed` | Số lượng chỉ số và KPI trong một truy vấn vượt quá giới hạn. |
| `DATA_ACCESS_DENIED` | `NON_RETRYABLE` | `403` | 0 retry → `QueryFailed` | Không có quyền truy cập phạm vi dữ liệu được yêu cầu. |
| `QUERY_TIMEOUT` | **`RETRYABLE`** | `504` | Worker retry tối đa 2 lần trong `deadline_at` → hết hạn phát `QueryFailed` | Truy vấn dữ liệu quá thời gian cho phép. |
| `DB_CONNECTION_ERROR` | **`RETRYABLE`** | `503` | Worker retry tối đa 2 lần trong `deadline_at` → hết hạn phát `QueryFailed` | Tạm thời không thể kết nối tới cơ sở dữ liệu. |

### 3.3. Nhóm lỗi Messaging & Outbox

| Mã lỗi (`error_code`) | Loại | HTTP | Hành vi hệ thống | Thông báo tiếng Việt an toàn |
|---|---|---|---|---|
| `BROKER_PUBLISH_ERROR` | **`RETRYABLE`** | `503` | Outbox Relay thử gửi lại theo backoff (tối đa 10 lần) | Hệ thống đang xử lý hàng đợi chậm hơn dự kiến. |
| `INVALID_MESSAGE_ENVELOPE` | `NON_RETRYABLE` | `500` | Đẩy thẳng sang `q.bi.dlq` (`requeue=False`) | Lỗi định dạng thông điệp nội bộ. |
| `UNSUPPORTED_SCHEMA_VERSION` | `NON_RETRYABLE` | `500` | Đẩy thẳng sang `q.bi.dlq` (`requeue=False`) | Phiên bản thông điệp nội bộ không được hỗ trợ. |

### 3.4. Nhóm lỗi LLM, Evidence & Điều phối Ngân sách / GOAP / Utility AI

| Mã lỗi (`error_code`) | Loại | HTTP *(trong `/result`)* | Hành vi Orchestrator | Thông báo tiếng Việt an toàn |
|---|---|---|---|---|
| `LLM_RATE_LIMITED` | **`RETRYABLE`** | `503` | Backoff + retry trong ngân sách thời gian & chi phí | Dịch vụ phân tích ngôn ngữ tạm thời quá tải, vui lòng thử lại sau. |
| `LLM_PROVIDER_ERROR` | **`RETRYABLE`** | `503` | Backoff + retry trong ngân sách thời gian & chi phí | Dịch vụ phân tích ngôn ngữ tạm thời gặp sự cố. |
| `LLM_SCHEMA_VALIDATION_FAILED` | **`RETRYABLE` (1 lần repair)** | `500` | Thử sửa cấu trúc đầu ra tối đa 1 lần; nếu vẫn lỗi → `PARTIAL` hoặc `FAILED` | Không thể chuẩn hóa kết quả phân tích từ mô hình ngôn ngữ. |
| `EVIDENCE_VERIFICATION_FAILED` | `NON_RETRYABLE` | `200` (`PARTIAL`) / `500` (`FAILED`) | Chặn phát hành báo cáo sai số liệu; trả `PARTIAL` có bằng chứng gốc hoặc `FAILED` | Báo cáo tổng hợp không khớp với bằng chứng truy vấn nên đã bị chặn để đảm bảo chính xác. |
| `QUERY_BUDGET_EXCEEDED` | `NON_RETRYABLE` | `200` (`PARTIAL`) | Dừng gửi truy vấn mới, tổng hợp báo cáo từ bằng chứng hiện có | Đã chạm giới hạn số truy vấn tối đa trong phiên phân tích. |
| `PLAN_STEP_LIMIT_EXCEEDED` | `NON_RETRYABLE` | `200` (`PARTIAL`) | Dừng lập kế hoạch, tổng hợp phần bằng chứng hiện có | Đã chạm giới hạn số bước lập kế hoạch tối đa trong phiên. |
| `REPLAN_LIMIT_EXCEEDED` | `NON_RETRYABLE` | `200` (`PARTIAL`) | Dừng lập kế hoạch lại, tổng hợp phần bằng chứng hiện có | Đã chạm giới hạn số lần điều chỉnh kế hoạch trong phiên. |
| `SESSION_TIMEOUT` | `NON_RETRYABLE` | `200` (`PARTIAL`) / `504` (`FAILED`) | Kết thúc phiên tại mốc 90 giây với `PARTIAL` (nếu có bằng chứng) hoặc `FAILED` | Phiên phân tích đã vượt quá thời gian xử lý tối đa. |
| `LLM_COST_CAP_EXCEEDED` | `NON_RETRYABLE` | `429` / `503` | Hard-stop gọi LLM thật khi chạm trần ngân sách đợt chạy | Hệ thống đã đạt giới hạn ngân sách xử lý mô hình ngôn ngữ. |
| `NO_PLAN_FOUND` | `NON_RETRYABLE` | `200` (`PARTIAL`) / `500` (`FAILED`) | Không tìm được chuỗi hành động đạt Goal trong ngân sách | Không tìm được kế hoạch truy vấn khả thi với giới hạn hiện tại. |
| `PLANNER_LIMIT_EXCEEDED` | `NON_RETRYABLE` | `200` (`PARTIAL`) / `500` (`FAILED`) | Vượt `max_expanded_nodes` hoặc `planner_timeout_ms` | Quá trình lập kế hoạch phân tích vượt giới hạn xử lý cho phép. |
| `NO_FEASIBLE_CANDIDATE` | `NON_RETRYABLE` | `200` (`PARTIAL`) | Utility AI không còn hướng phân tích khả thi; tổng hợp phần đã có | Không còn hướng phân tích bổ sung phù hợp trong ngân sách còn lại. |
| `INTERNAL_ERROR` | `NON_RETRYABLE` | `500` | Fallback cho ngoại lệ không lường trước; ghi chi tiết vào log nội bộ | Đã xảy ra lỗi hệ thống nội bộ, vui lòng thử lại sau. |

---

## 4. Quy tắc lọc thông tin nhạy cảm (Error Redaction)

Mọi thông báo lỗi trước khi lưu vào `error_message` hoặc trả qua HTTP/RabbitMQ phải đi qua bộ lọc chuẩn hóa:
1. **Không truyền trực tiếp `str(exc)` của ngoại lệ database/HTTP/SDK** ra ngoài — luôn ánh xạ qua bảng thông báo tiếng Việt cố định ở Mục 3.
2. **Ẩn toàn bộ dữ liệu nhạy cảm** khỏi cả `error_message` và log cấu trúc: `OPENAI_API_KEY`, mật khẩu/URI PostgreSQL & RabbitMQ, JWT/Bearer token, câu SQL thô, tên bảng nội bộ `app.*` và stack trace Python.
3. Chi tiết kỹ thuật (như stack trace đã redact secrets) chỉ ghi vào log nội bộ gắn với `correlation_id`, `analysis_id`, `query_id`, `message_id` để phục vụ điều tra sự cố.

---

## 5. Kiểm thử bắt buộc

- **`@pytest.mark.unit`:** Mọi mã lỗi đều có mặt trong enum trung tâm, khai báo đúng cờ `retryable` (`True`/`False`), ánh xạ đúng HTTP status code và có thông báo tiếng Việt hợp lệ.
- **`@pytest.mark.security`:** Khi giả lập ngoại lệ chứa chuỗi nhạy cảm (`postgresql://user:secret@...`, `sk-...`, `SELECT * FROM app.analysis_sessions`), phản hồi API và payload `QueryFailed`/`AnalysisFailed` **không** được chứa bất kỳ chuỗi nhạy cảm nào.
- **`@pytest.mark.failure`:** Kiểm tra Query Worker retry đúng lỗi `RETRYABLE` (`QUERY_TIMEOUT`, `DB_CONNECTION_ERROR`) và **0 retry** với lỗi `NON_RETRYABLE` (`UNKNOWN_MEASURE`, `INCOMPATIBLE_FACT_TABLES`).
