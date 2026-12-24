# Kế hoạch Kiểm thử (Test Plan)

## 1. Phạm vi, Cấu trúc thư mục & Chiến lược 7 Pytest Markers

Tài liệu này định nghĩa chiến lược kiểm thử cho toàn bộ hệ thống Agentic BI (dùng chung cho V1, V2, V3), ánh xạ trực tiếp tới [chức năng tối thiểu F01–F11](../system/system-functions-and-limits.md), [trạng thái phiên](../system/analysis-session-state.md), [hợp đồng API](../system/api-endpoints.md), [Database Schema](../data-layer/database-schema.md), [Semantic Layer Catalog](../data-layer/semantic-catalog.md), [Messaging Contract](../agent/messaging-contract.md), [GOAP & Utility AI](../agent/goap-utility-design.md) và [Bảng mã lỗi](../system/error-codes.md).

### 1.1. Bảy Pytest Markers chuẩn (theo `pytest.ini`)

| Marker | Môi trường yêu cầu | Dữ liệu sử dụng | Thời điểm chạy | Lệnh mẫu |
|---|---|---|---|---|
| `unit` | Thuần Python (RAM, `DirectDispatcher`, `MockLLMAdapter`) | `bi_sample.py`, payload mẫu | Liên tục khi dev local & mọi CI PR | `pytest -m unit` |
| `integration` | PostgreSQL thật + RabbitMQ thật | Nạp `bi_sample.py` / profile `dev` vào Postgres test | CI PR (có service container) & local Docker | `pytest -m integration` |
| `e2e` | Full stack (API + Orchestrator + Worker + Postgres + RabbitMQ + `MockLLMAdapter`) | `bi_sample.py` / profile `dev` | CI PR & trước khi merge `main` | `pytest -m e2e` |
| `failure` | PostgreSQL thật + RabbitMQ thật + fault injection | `bi_sample.py` | CI PR & kiểm thử độ tin cậy | `pytest -m failure` |
| `security` | Thuần Python + PostgreSQL (`bi_readonly` vs `app_readwrite`) | `bi_sample.py` + payload tấn công | CI PR & cổng release | `pytest -m security` |
| `live_llm` | Full stack + LLM API thật (có `LLM Spend Cap`) | `dev` / `Final Test Set` | **Thủ công / Staging** (tuyệt đối không chạy trên CI PR) | `pytest -m live_llm` |
| `slow` | Full stack + `MockLLMAdapter` | Profile `benchmark` (10k players / 100k tx / 200k sessions) | Chạy thủ công / benchmark & load test | `pytest -m slow` |

### 1.2. Cấu trúc thư mục `tests/`

```text
tests/
  fixtures/       # Dữ liệu mẫu tính tay (bi_sample.py), Mock LLM cases, DB/MQ fixtures
  unit/           # Unit test thuần logic (Semantic Validator, SQLGen, GOAP, Utility, Budget, Evidence)
  contract/       # Contract test schema (API, EventEnvelope, SemanticQuery, LLM output) — mark `unit`
  integration/    # Test chạy thật trên PostgreSQL & RabbitMQ (RBAC, migrations, Semantic Engine, Outbox)
  failure/        # Test lỗi bất đồng bộ (duplicate, crash trước/sau ACK, late result, timeout, DLQ)
  security/       # Test bảo mật (SQLi, prompt injection, phân quyền owner_id & bi_readonly, redaction)
  e2e/            # Test toàn luồng V1/V2/V3 với Deterministic Mock LLM
```

---

## 2. Test Matrix 1-1: Chức năng F01–F11 × 7 Pytest Markers

| ID | Chức năng cốt lõi | `unit` | `integration` | `e2e` | `failure` | `security` | `live_llm` | `slow` | File test mục tiêu & Tiêu chí đạt |
|---|---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|---|
| **F01** | Nhận câu hỏi, chọn `v1`/`v2`/`v3`, tạo phiên `PENDING`, `Idempotency-Key` | ✅ | ✅ | ✅ | — | ✅ | — | — | `tests/contract/test_api_contract.py`, `tests/integration/test_api_sessions.py`: trả `202 Accepted` + `analysis_id`; từ chối câu hỏi rỗng (`422`), phiên bản sai (`422`), xung đột `Idempotency-Key` (`409`), vượt rate limit (`429`). |
| **F02** | Hiểu câu hỏi tiếng Việt (7 nhóm BI, câu mơ hồ yêu cầu làm rõ/nêu giả định) | ✅ | — | ✅ | — | ✅ | ✅ | — | `tests/unit/test_llm_adapter.py`, `tests/e2e/test_bi_question_groups.py`: parse đúng intent, Measure, Dimension, kỳ thời gian cho đủ 7 nhóm; chặn prompt injection (`400`). |
| **F03** | Truy vấn qua Semantic Layer (whitelist, parameterized SQL, chống cộng trùng, `bi_readonly`) | ✅ | ✅ | ✅ | — | ✅ | — | ✅ | `tests/unit/test_semantic_validator.py`, `tests/unit/test_sql_generator.py`, `tests/integration/test_semantic_engine.py`, `tests/security/test_sql_guardrails.py`: 100% khớp `bi_sample.py`; chặn raw SQL & fan-out JOIN; `bi_readonly` không ghi `rpg.*` và không đọc `app.*`; `EXPLAIN ANALYZE` dùng index trên bộ `benchmark`. |
| **F04** | Điều phối bất đồng bộ qua RabbitMQ & Transactional Outbox | ✅ | ✅ | ✅ | ✅ | — | — | ✅ | `tests/contract/test_messaging_contract.py`, `tests/integration/test_rabbitmq_outbox.py`, `tests/failure/test_async_reliability.py`: đủ 6 event + Envelope; Outbox chuyển `PENDING`→`PUBLISHED`; message trùng xử lý 1 lần; poison message rơi vào `q.bi.dlq`. |
| **F05** | Chọn đúng cơ chế xử lý V1 / V2 / V3 trên cùng hạ tầng | ✅ | — | ✅ | — | — | ✅ | — | `tests/e2e/test_agent_versions.py`: V1 không gọi GOAP/Utility; V2 ghi `GOAP_PLANNED`; V3 ghi cả `UTILITY_SCORED` và `GOAP_PLANNED`. |
| **F06** | Cập nhật `WorldState` thật, Replanning (V2/V3) & Chấm điểm Utility AI (V3) | ✅ | — | ✅ | ✅ | — | ✅ | — | `tests/unit/test_goap_planner.py`, `tests/unit/test_utility_scorer.py`, `tests/e2e/test_replanning_and_utility.py`: Forward A\* tất định; replan khi giải `${entity}`, rỗng, chia 0, `QueryFailed`; Utility AI đổi hướng khi ngân sách còn 2–3 query. |
| **F07** | Kiểm soát ngân sách (8 query gồm retry, 15 step, 90s, dedup `query_hash`, LLM Spend Cap) | ✅ | ✅ | ✅ | ✅ | — | — | — | `tests/unit/test_budget_controller.py`, `tests/failure/test_budget_and_timeout.py`: pre-check chặn vượt ngưỡng; tái sử dụng truy vấn trùng `query_hash`; hard-stop `LLM_COST_CAP_EXCEEDED`. |
| **F08** | Tổng hợp báo cáo tiếng Việt có `query_id`, kiểm chứng bằng chứng, xử lý dữ liệu thiếu/chia 0 | ✅ | — | ✅ | — | ✅ | ✅ | — | `tests/unit/test_evidence_verifier.py`, `tests/unit/test_report_builder.py`, `tests/e2e/test_evidence_grounding.py`: 100% số liệu khớp `query_id` trong dung sai; chặn báo cáo bịa số (`EVIDENCE_VERIFICATION_FAILED`); nêu rõ `UNDEFINED_*` và thiếu dữ liệu. |
| **F09** | Theo dõi & xem lại phiên, kết quả, truy vấn, trace theo quyền `owner_id` | ✅ | ✅ | ✅ | — | ✅ | — | — | `tests/integration/test_api_read_endpoints.py`, `tests/security/test_authorization.py`: phân trang cursor; kiểm tra `query_id` thuộc đúng `analysis_id`; chặn đọc chéo phiên khác `owner_id` (`403`/`404`). |
| **F10** | Xử lý lỗi, retry có giới hạn, phục hồi phiên, trả `PARTIAL`/`FAILED` & redact secrets | ✅ | ✅ | ✅ | ✅ | ✅ | — | — | `tests/unit/test_error_codes.py`, `tests/failure/test_worker_retry_and_recovery.py`, `tests/security/test_error_redaction.py`: retry tối đa 2 lần cho `RETRYABLE`, 0 retry cho `NON_RETRYABLE`; không lộ SQL/secret trong `error_message` và log. |
| **F11** | Đánh giá so sánh V1 / V2 / V3 & xuất `CSV` / `JSON` trace | ✅ | — | ✅ | — | — | ✅ | ✅ | `tests/unit/test_eval_runner.py`, `tests/e2e/test_eval_pipeline.py`: chạy cùng cấu hình & ngân sách cho V1/V2/V3, ghi nhận cả `PARTIAL`/`FAILED`, xuất đúng schema `CSV` & `JSON`. |

---

## 3. Test Matrix: Vòng đời Trạng thái Phiên (`app.analysis_sessions`)

Ánh xạ trực tiếp từ [đặc tả trạng thái phiên](../system/analysis-session-state.md) để đảm bảo mọi chuyển trạng thái hợp lệ được hỗ trợ và mọi chuyển trạng thái bất hợp lệ bị từ chối ở tầng `SessionStore` (kèm optimistic locking `state_version`):

| # | Chuyển trạng thái | Hợp lệ? | Marker chính | Kịch bản kiểm thử & Kết quả kỳ vọng |
|---|---|:---:|---|---|
| S01 | `∅ → PENDING` | ✅ | `integration`, `e2e` | `POST /api/v1/analyses` hợp lệ tạo phiên `PENDING`, `state_version = 1`, đồng thời tạo bản ghi `AnalysisRequested` trong `app.outbox_events`. |
| S02 | `PENDING → RUNNING` | ✅ | `integration`, `e2e` | Orchestrator nhận `AnalysisRequested`, gán `started_at`, `locked_by`, `lease_expires_at`, tăng `state_version = 2`. |
| S03 | `PENDING → FAILED` | ✅ | `failure` | Quá hạn chờ không được tiêu thụ và cơ chế phục hồi không thể đưa vào xử lý → chốt `FAILED` kèm `error_code`. |
| S04 | `RUNNING → RUNNING` | ✅ | `integration`, `e2e` | Nhận `QueryCompleted` trung gian hoặc `QueryFailed` có thể replan → cập nhật `agent_state`/`world_state`/`budget_usage`, giữ `RUNNING`, tăng `state_version`. |
| S05 | `RUNNING → COMPLETED` | ✅ | `integration`, `e2e` | Đủ bằng chứng đã qua `EvidenceVerifier` → lưu `report`, `finished_at`, `status = 'COMPLETED'`, ghi `AnalysisCompleted` vào outbox. |
| S06 | `RUNNING → PARTIAL` | ✅ | `e2e`, `failure` | Hết ngân sách/timeout/thiếu dữ liệu nhưng còn bằng chứng hữu ích → lưu báo cáo kèm `limitations`, `status = 'PARTIAL'`, phát `AnalysisCompleted` (`final_status = "PARTIAL"`). |
| S07 | `RUNNING → FAILED` | ✅ | `e2e`, `failure` | Lỗi cuối không phục hồi được và không có bằng chứng hữu ích → lưu `error_code`/`error_message` đã redact, `status = 'FAILED'`, phát `AnalysisFailed`. |
| S08 | `COMPLETED \| PARTIAL \| FAILED → bất kỳ` | ❌ | `unit`, `failure` | Từ chối mọi lệnh chuyển từ trạng thái cuối (`rowcount == 0`); sự kiện `QueryCompleted`/`QueryFailed` đến muộn bị ghi log `late_result_ignored` và bỏ qua. |
| S09 | Xung đột đồng thời (`state_version` cũ) | ❌ | `integration`, `failure` | Hai consumer cùng cập nhật 1 phiên với cùng `state_version` → chỉ 1 giao dịch thành công, giao dịch thứ hai nhận xung đột optimistic locking và đọc lại trạng thái mới nhất. |

---

## 4. Đặc tả bộ Contract Test (`tests/contract/`, mark `@pytest.mark.unit`)

Contract Test kiểm tra **hình dạng dữ liệu (schema & bất biến cấu trúc)** tại toàn bộ ranh giới giao tiếp giữa các thành phần. Chạy thuần Python trong bộ nhớ để phát hiện sớm mọi lệch hợp đồng trước khi tích hợp.

### 4.1. API Contract (`tests/contract/test_api_contract.py`)

| Mã ca | Endpoint / Đối tượng | Đầu vào / Tình huống | Kết quả kỳ vọng |
|---|---|---|---|
| C-API-01 | `POST /api/v1/analyses` | `question` hợp lệ, `agent_version ∈ {v1, v2, v3}` | `202 Accepted`, body có `analysis_id` (UUID) và `status = "PENDING"`. |
| C-API-02 | `POST /api/v1/analyses` | `question` rỗng / chỉ khoảng trắng / `> 1000` ký tự / `agent_version = "v4"` | `422 Unprocessable Entity`, đúng JSON lỗi chuẩn `{error: {code, message, retryable, correlation_id}}`. |
| C-API-03 | `POST /api/v1/analyses` + `Idempotency-Key` | Gửi lại cùng khóa + cùng payload vs cùng khóa + khác payload | Cùng payload trả lại `analysis_id` cũ; khác payload trả `409 Conflict` (`IDEMPOTENCY_CONFLICT`). |
| C-API-04 | `GET /api/v1/analyses/{id}/result` | Phiên đang `PENDING`/`RUNNING` vs đã `COMPLETED`/`PARTIAL`/`FAILED` | Đang chạy trả `202 Accepted`; đã kết thúc trả `200 OK` kèm `answer`, `evidence[]`, `limitations[]` (hoặc `error_code`/`error_message`). |
| C-API-05 | `GET /api/v1/analyses`, `/trace`, `/queries` | Có tham số phân trang `limit` & `cursor` | Trả danh sách + `next_cursor`, mọi mốc thời gian chuẩn ISO-8601 UTC. |
| C-API-06 | `GET /health/live`, `/health/ready` | Phụ thuộc sống vs tạm ngắt | `/health/live` trả `200`; `/health/ready` trả `200` khi Postgres+RabbitMQ sẵn sàng và `503` khi phụ thuộc ngắt. |

### 4.2. Messaging Envelope & Payload Contract (`tests/contract/test_messaging_contract.py`)

| Mã ca | Đối tượng | Tình huống kiểm thử | Kết quả kỳ vọng |
|---|---|---|---|
| C-MSG-01 | `EventEnvelope` + 6 sự kiện | Serialize & deserialize đủ 6 sự kiện hợp lệ (`schema_version = "1.0"`) | Pass Pydantic strict schema, không mất trường. |
| C-MSG-02 | Versioning | `schema_version = "1.1"` (thêm field tùy chọn) vs `"2.0"` (`MAJOR` mới) | `"1.1"` chấp nhận tương thích ngược; `"2.0"` từ chối với `UNSUPPORTED_SCHEMA_VERSION`. |
| C-MSG-03 | Nhất quán ID | `envelope.analysis_id != payload.analysis_id`; `Query*` có `query_id = null`; `Analysis*` có `query_id != null` | Bị từ chối ngay với `INVALID_MESSAGE_ENVELOPE`. |
| C-MSG-04 | AMQP Properties & Headers | Kiểm tra builder đóng gói message gửi RabbitMQ | Đủ `delivery_mode = 2`, `content_type = "application/json"`, `x-schema-version`, `x-analysis-id`, `x-query-id`, `x-attempt`. |

### 4.3. Semantic Query & QueryResult Contract (`tests/contract/test_semantic_contract.py`)

| Mã ca | Đối tượng | Tình huống kiểm thử | Kết quả kỳ vọng |
|---|---|---|---|
| C-SEM-01 | `SemanticQuery` | Không có cả `measures` lẫn `kpis`; vượt `max_dimensions = 3`, `max_filters = 10`, `max_metrics = 5`, `limit > 500` | Từ chối với mã lỗi tương ứng (`TOO_MANY_*`, `LIMIT_EXCEEDED`). |
| C-SEM-02 | `QueryFilter` | Toán tử ngoài whitelist (`LIKE`, `REGEX`); `BETWEEN` sai số lượng phần tử hoặc `low > high`; `IN` > 50 phần tử; sai định dạng `month`/`date` | Từ chối (`INVALID_FILTER_OPERATOR`, `INVALID_FILTER_VALUE`, `FILTER_VALUE_TOO_LARGE`). |
| C-SEM-03 | `order_by` | `field` không nằm trong `measures`/`kpis`/`dimensions` của chính truy vấn đó; `direction` ngoài `ASC`/`DESC` | Từ chối ngay tại validator. |
| C-SEM-04 | `QueryResult` | Kết quả rỗng (`rows = []`) & kết quả có KPI chia 0 | Rỗng có `status = "COMPLETED"`, `is_empty = true`, `row_count = 0`; KPI chia 0 có `value = null` và `kpi_statuses[kpi] ∈ {UNDEFINED_*}`. |

### 4.4. LLM Structured Output Contract (`tests/contract/test_llm_output_contract.py`)

Mọi đầu ra từ `LLMAdapter` phải khớp 1 trong 3 Pydantic strict schema sau:

| Schema | Trường bắt buộc | Ca kiểm thử hợp đồng |
|---|---|---|
| `ParsedIntent` | `question_group` (`1..7`), `measures[]`, `kpis[]`, `dimensions[]`, `periods[]`, `filters[]`, `is_ambiguous`, `clarification_note` | Parse hợp lệ đủ 7 nhóm câu hỏi; từ chối tên Measure/Dimension bịa ngoài danh mục. |
| `V1ToolDecision` *(chỉ V1)* | `action` (`"query"` \| `"finish"`), `semantic_query` (bắt buộc khi `"query"`), `stop_reason` (bắt buộc khi `"finish"`) | Từ chối khi `action = "query"` nhưng thiếu `semantic_query` hoặc chứa raw SQL. |
| `SynthesizedReport` | `answer` (tiếng Việt không rỗng), `evidence[]` (`query_id` UUID, `metric`, `reported_value`), `limitations[]` | Từ chối báo cáo thiếu `evidence` khi có kết luận định lượng, sai định dạng `query_id` hoặc JSON hỏng → kích hoạt tối đa 1 lần repair rồi trả `LLM_SCHEMA_VALIDATION_FAILED`. |

---

## 5. Đặc tả bộ Failure & Async Reliability Test (`tests/failure/`, mark `@pytest.mark.failure`)

Bộ kiểm thử này dùng **fault injection** trên PostgreSQL và RabbitMQ thật để xác minh hệ thống giữ nguyên tính nhất quán khi gặp lỗi mạng, crash tiến trình, giao trùng message hoặc chạm giới hạn tài nguyên (khớp với [sequence-error-retry.md](../../diagrams/sequence-error-retry.md) và [messaging-contract.md](../agent/messaging-contract.md)).

| Mã ca | Tình huống lỗi (Fault Injection) | Thành phần kiểm thử | Kết quả kỳ vọng (Pass Criteria) |
|---|---|---|---|
| **F-01** | **Duplicate `AnalysisRequested`** (publish 2 lần cùng `message_id`) | Orchestrator + `app.processed_messages` | Phiên chỉ chuyển `PENDING → RUNNING` đúng 1 lần; không phát trùng `QueryRequested`. |
| **F-02** | **Duplicate `QueryRequested`** (giao lại cùng `message_id` / `query_id`) | Query Worker + `app.processed_messages` | SQL chỉ chạy đúng 1 lần; không trừ trùng `queries_used` trong ngân sách phiên. |
| **F-03** | **Duplicate `QueryCompleted`** (giao trùng kết quả về Orchestrator) | Orchestrator + `state_version` | Bỏ qua bản ghi trùng qua `app.processed_messages`; `state_version` và `budget_usage` chỉ cập nhật 1 lần. |
| **F-04** | **Worker crash trước `COMMIT` DB** (chưa `basic_ack`) | Query Worker + RabbitMQ | RabbitMQ tự giao lại message cho Worker khác; truy vấn hoàn tất bình thường và trả `QueryCompleted`. |
| **F-05** | **Worker crash sau `COMMIT` DB nhưng trước `basic_ack`** | Query Worker + `app.analysis_queries` | Khi nhận lại message, Worker phát hiện `query_id` đã `COMPLETED` → **không chạy lại SQL**, xác nhận outbox có sự kiện rồi `basic_ack`. |
| **F-06** | **Kết quả đến muộn (`QueryCompleted`/`QueryFailed`)** sau khi phiên đã ở trạng thái cuối (`COMPLETED`/`PARTIAL`/`FAILED`) | Orchestrator + `SessionStore` | Trạng thái và `report` trong `app.analysis_sessions` giữ nguyên bất biến; ghi log `late_result_ignored`; gửi `basic_ack` để dọn queue. |
| **F-07** | **Quá thời hạn phiên (90s — cấu hình rút gọn 2s trong test)** | Orchestrator + Query Worker (`deadline_at`) | Worker hủy retry nếu `now() >= deadline_at`; Orchestrator chốt `PARTIAL` (nếu đã có bằng chứng) hoặc `FAILED` (`SESSION_TIMEOUT`). |
| **F-08** | **Retry lỗi tạm thời vs Lỗi vĩnh viễn & Chạm trần 8 query** | Query Worker + `BudgetController` | `QUERY_TIMEOUT` (`RETRYABLE`) được retry tối đa 2 lần với backoff; `UNKNOWN_MEASURE` (`NON_RETRYABLE`) 0 retry; mọi lần retry tính vào `queries_used` — chạm trần 8 query thì dừng (`QUERY_BUDGET_EXCEEDED`) và tổng hợp `PARTIAL`. |
| **F-09** | **RabbitMQ tạm ngắt khi lưu phiên / lưu kết quả (Outbox Recovery)** | API / Worker + Outbox Relay | Giao dịch PostgreSQL vẫn `COMMIT` kèm `app.outbox_events.status = 'PENDING'`; khi broker hoạt động lại, Outbox Relay gửi thành công (`PUBLISHED`) không mất sự kiện. |
| **F-10** | **Poison Message & Orchestrator Crash (hết lease)** | RabbitMQ DLX + Recovery Job | JSON hỏng hoặc `schema_version = "2.0"` bị `basic_nack(requeue=False)` đẩy thẳng vào `q.bi.dlq` (không vòng lặp); phiên `RUNNING` quá hạn `lease_expires_at` được Recovery Job tiếp quản hoặc chốt `FAILED` có lý do. |

---

## 6. Thiết kế kịch bản Deterministic Mock LLM cho CI E2E (`tests/fixtures/mock_llm_cases.py`)

### 6.1. Nguyên tắc hoạt động của `MockLLMAdapter`

- **Kích hoạt tự động trên CI:** Khi `APP_ENV=test` hoặc `LLM_PROVIDER=mock`, `LLMAdapter` dùng `MockLLMAdapter` — không thực hiện bất kỳ lời gọi mạng nào ra OpenAI/LLM bên ngoài.
- **Triển khai đầy đủ 3 hàm hợp đồng:** `interpret(question) -> ParsedIntent`, `select_tool(context) -> V1ToolDecision` (chỉ V1) và `summarize(evidence) -> SynthesizedReport`.
- **Tất định 100%:** Tra cứu kịch bản theo chuẩn hóa câu hỏi (`case_id`), trả về số liệu `tokens_in`, `tokens_out`, `cost_usd` giả lập cố định để kiểm thử cả `BudgetController` và `LLM Spend Cap`.
- **Chế độ Fault Injection hỗ trợ test Guardrails:**
  - `mode="invalid_json_once"`: trả JSON hỏng lần 1, hợp lệ lần 2 → kiểm thử cơ chế repair tối đa 1 lần.
  - `mode="invalid_json_always"`: luôn hỏng → kiểm thử dừng với `LLM_SCHEMA_VALIDATION_FAILED`.
  - `mode="hallucinated_number"`: chèn số liệu bịa khác kết quả truy vấn → kiểm thử `EvidenceVerifier` chặn với `EVIDENCE_VERIFICATION_FAILED`.
  - `mode="rate_limit_429"`: giả lập lỗi tạm thời `LLM_RATE_LIMITED` để test retry.

### 6.2. Bảy kịch bản chuẩn phủ đủ 7 nhóm câu hỏi BI (đối chiếu trên `bi_sample.py`)

| Mã kịch bản | Nhóm câu hỏi BI | Câu hỏi mẫu (tiếng Việt) | Luồng truy vấn & Đáp án kỳ vọng (trên `bi_sample.py`) | Khác biệt V1 / V2 / V3 cần kiểm chứng |
|---|---|---|---|---|
| **MOCK-01** | 1. Một bước | *"Doanh thu theo nhóm vật phẩm tháng 11/2025 là bao nhiêu?"* | 1 query (`transactions`, `month=2025-11`, dim `item_category`) → `Weapon: 300`, `Armor: 200`, `Consumable: 100`; `COMPLETED`. | Cả V1/V2/V3 đều `COMPLETED` với 1 query và `evidence` khớp `query_id`. |
| **MOCK-02** | 2. Nhiều bước | *"Nhóm vật phẩm có doanh thu cao nhất tháng 12/2025 tăng trưởng thế nào so với tháng 11/2025?"* | Q1 (T12 theo `item_category`) → tìm ra `Armor = 450`; Q2 (T11 lọc `item_category=Armor`) → `200`; `revenue_growth = +125%`; `COMPLETED`. | V2/V3 ghi `GOAP_PLANNED` → `ExtractTopEntity` → `GOAP_REPLANNED` với `${top_item_category}=Armor`. |
| **MOCK-03** | 3. So sánh thời gian | *"Doanh thu tháng 12/2025 thay đổi bao nhiêu so với tháng 11/2025?"* | T12 = `750`, T11 = `600`, `revenue_growth = +25%`; `COMPLETED`. | Kiểm chứng `ComputeDerivedKPI` và đối chiếu cả 2 `query_id` trong `evidence`. |
| **MOCK-04** | 4. Đa chiều | *"Người chơi nhóm whale chi tiêu bao nhiêu vào từng nhóm vật phẩm trong tháng 11/2025?"* | 1 query lọc `player_group=whale`, `month=2025-11`, dim `item_category` → `Armor: 200`, `Consumable: 100`; `COMPLETED`. | Kiểm chứng JOIN đồng thời `rpg.players` + `rpg.items` đúng số liệu, không cộng trùng. |
| **MOCK-05** | 5. Thiếu dữ liệu / Mẫu số 0 | *"Doanh thu tháng 11/2025 tăng trưởng bao nhiêu so với tháng 10/2025?"* *(kèm `MOCK-05b` truy vấn tháng `2025-09` rỗng)* | T11 = `600`, T10 = `0` (`tx-001` là `FAILED`) → `kpi_status = UNDEFINED_ZERO_PRIOR_PERIOD`; `MOCK-05b` trả `is_empty = true`. | Báo cáo nêu rõ không xác định tăng trưởng do kỳ trước bằng 0 / thiếu dữ liệu, không suy diễn, `limitations` không rỗng. |
| **MOCK-06** | 6. Mơ hồ | *"Doanh thu gần đây có tốt không?"* | `ParsedIntent.is_ambiguous = true` → kích hoạt `HandleAmbiguity` (yêu cầu làm rõ hoặc nêu rõ giả định kỳ gần nhất). | Không kết luận cảm tính khi chưa rõ kỳ/tiêu chí; `limitations` ghi rõ giả định áp dụng. |
| **MOCK-07** | 7. Phân tích mở / Chẩn đoán (giới hạn 2 truy vấn) | *"Những yếu tố nào đóng góp chính vào doanh thu tháng 11/2025 (giới hạn tối đa 2 truy vấn)?"* | Giới hạn `max_queries = 2`: V3 loại ứng viên tốn > 2 query, chọn top chiều (`item_category`, `player_group`) → `COMPLETED` hoặc `PARTIAL` đúng ngân sách. | V1 không có `UTILITY_SCORED`; V2 chỉ có `GOAP_PLANNED`; V3 ghi đầy đủ `UTILITY_SCORED` (gồm ứng viên bị loại + điểm thành phần + lý do) rồi mới `GOAP_PLANNED`. |
