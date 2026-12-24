# Đặc tả Hợp đồng Messaging & Outbox

## 1. Phạm vi và quy tắc phiên bản (`schema_version`)

Tài liệu này định nghĩa hợp đồng sự kiện bất đồng bộ qua RabbitMQ giữa **Analysis API**, **Agent Orchestrator** và **Query Worker**, đồng bộ với [trạng thái phiên](../system/analysis-session-state.md), [Database Schema](../data-layer/database-schema.md), [Semantic Layer Catalog](../data-layer/semantic-catalog.md) và [luồng xử lý lỗi/retry](../../diagrams/sequence-error-retry.md).

### Quy tắc `schema_version`
- Định dạng: `MAJOR.MINOR` (phiên bản khởi đầu: `"1.0"`).
- **Tương thích ngược (`MINOR` tăng, vd `1.0` → `1.1`):** Chỉ thêm trường tùy chọn (`optional`); consumer giữ nguyên hành vi và bỏ qua trường mới chưa biết.
- **Thay đổi phá vỡ (`MAJOR` tăng, vd `1.0` → `2.0`):** Đổi tên, xóa hoặc đổi kiểu trường bắt buộc. Consumer gặp `MAJOR` không được hỗ trợ phải từ chối ngay (`UNSUPPORTED_SCHEMA_VERSION`) và đẩy message sang DLQ, không retry.
- Mọi payload đều được validate bằng Pydantic strict schema (trước khi ghi `app.outbox_events` ở Producer và ngay khi nhận ở Consumer).

---

## 2. Danh mục & JSON Schema của 6 sự kiện (`schema_version = "1.0"`)

| Sự kiện (`event_type`) | Producer | Consumer chính | Mục đích |
|---|---|---|---|
| `AnalysisRequested` | Analysis API | Agent Orchestrator | Yêu cầu bắt đầu phiên phân tích mới (`PENDING` → `RUNNING`). |
| `QueryRequested` | Agent Orchestrator | Query Worker | Gửi một `SemanticQuery` có cấu trúc để thực thi qua Semantic Layer. |
| `QueryCompleted` | Query Worker | Agent Orchestrator | Trả kết quả truy vấn chuẩn hóa (bao gồm cả trường hợp rỗng hợp lệ `rows = []`). |
| `QueryFailed` | Query Worker | Agent Orchestrator | Báo truy vấn thất bại sau khi hết retry hoặc gặp lỗi không thể retry. |
| `AnalysisCompleted` | Agent Orchestrator | Observability / Evaluation | Báo phiên kết thúc ở trạng thái `COMPLETED` hoặc `PARTIAL`. |
| `AnalysisFailed` | Agent Orchestrator / Recovery | Observability / Evaluation | Báo phiên kết thúc ở trạng thái `FAILED` cùng mã lỗi an toàn. |

---

### 2.1. `AnalysisRequested`

Phát khi `POST /api/v1/analyses` lưu phiên `PENDING` thành công (ghi vào `app.outbox_events` trong cùng transaction).

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "AnalysisRequestedPayload",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "analysis_id",
    "owner_id",
    "question",
    "agent_version",
    "budget_limits",
    "requested_at"
  ],
  "properties": {
    "analysis_id": { "type": "string", "format": "uuid" },
    "owner_id": { "type": "string", "minLength": 1 },
    "question": { "type": "string", "minLength": 1, "maxLength": 1000 },
    "agent_version": { "type": "string", "enum": ["v1", "v2", "v3"] },
    "budget_limits": {
      "type": "object",
      "additionalProperties": false,
      "required": ["max_queries", "max_plan_steps", "session_timeout_seconds", "max_llm_cost_usd"],
      "properties": {
        "max_queries": { "type": "integer", "minimum": 1, "maximum": 20 },
        "max_plan_steps": { "type": "integer", "minimum": 1, "maximum": 50 },
        "session_timeout_seconds": { "type": "integer", "minimum": 5, "maximum": 300 },
        "max_llm_cost_usd": { "type": "number", "exclusiveMinimum": 0 }
      }
    },
    "requested_at": { "type": "string", "format": "date-time" }
  }
}
```

---

### 2.2. `QueryRequested`

Phát khi Orchestrator đã kiểm tra ngân sách (`BudgetController`), cấp `query_id`, lưu `app.analysis_queries` (`PENDING`) và ghi `app.outbox_events` trong cùng transaction.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "QueryRequestedPayload",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "analysis_id",
    "query_id",
    "owner_id",
    "query_hash",
    "semantic_query",
    "deadline_at",
    "max_retries"
  ],
  "properties": {
    "analysis_id": { "type": "string", "format": "uuid" },
    "query_id": { "type": "string", "format": "uuid" },
    "owner_id": { "type": "string", "minLength": 1 },
    "query_hash": { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "semantic_query": {
      "type": "object",
      "additionalProperties": false,
      "required": ["measures", "kpis", "dimensions", "filters", "order_by", "limit"],
      "properties": {
        "measures": { "type": "array", "items": { "type": "string" } },
        "kpis": { "type": "array", "items": { "type": "string" } },
        "dimensions": { "type": "array", "items": { "type": "string" }, "maxItems": 3 },
        "filters": {
          "type": "array",
          "maxItems": 10,
          "items": {
            "type": "object",
            "additionalProperties": false,
            "required": ["field", "op", "value"],
            "properties": {
              "field": { "type": "string" },
              "op": { "type": "string", "enum": ["=", "!=", "IN", "BETWEEN", ">=", "<="] },
              "value": {}
            }
          }
        },
        "period_comparison": {
          "type": ["object", "null"],
          "additionalProperties": false,
          "required": ["dimension", "current", "prior"],
          "properties": {
            "dimension": { "type": "string", "enum": ["month", "date"] },
            "current": { "type": "string", "minLength": 1 },
            "prior": { "type": "string", "minLength": 1 }
          }
        },
        "order_by": {
          "type": "array",
          "items": {
            "type": "object",
            "additionalProperties": false,
            "required": ["field", "direction"],
            "properties": {
              "field": { "type": "string" },
              "direction": { "type": "string", "enum": ["ASC", "DESC"] }
            }
          }
        },
        "limit": { "type": "integer", "minimum": 1, "maximum": 500 }
      }
    },
    "deadline_at": { "type": "string", "format": "date-time" },
    "max_retries": { "type": "integer", "minimum": 0, "maximum": 5 }
  }
}
```

> **Lưu ý về `deadline_at`:** Worker kiểm tra `now() >= deadline_at` trước khi thực thi hoặc trước mỗi lần retry để tránh chạy truy vấn đã quá hạn phiên (90 giây).

---

### 2.3. `QueryCompleted`

Phát khi Query Worker thực thi Semantic Query thành công (kể cả kết quả rỗng `result_rows = []`), đã lưu kết quả vào `app.analysis_queries` và ghi `app.outbox_events` trong cùng transaction.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "QueryCompletedPayload",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "analysis_id",
    "query_id",
    "status",
    "attempt_count",
    "result_rows",
    "result_metadata",
    "completed_at"
  ],
  "properties": {
    "analysis_id": { "type": "string", "format": "uuid" },
    "query_id": { "type": "string", "format": "uuid" },
    "status": { "type": "string", "const": "COMPLETED" },
    "attempt_count": { "type": "integer", "minimum": 1 },
    "result_rows": {
      "type": "array",
      "items": { "type": "object" }
    },
    "result_metadata": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "fact_table",
        "row_count",
        "is_empty",
        "truncated",
        "limit_applied",
        "filters_applied",
        "kpi_statuses",
        "execution_ms"
      ],
      "properties": {
        "fact_table": { "type": "string", "enum": ["transactions", "sessions"] },
        "row_count": { "type": "integer", "minimum": 0 },
        "is_empty": { "type": "boolean" },
        "truncated": { "type": "boolean" },
        "limit_applied": { "type": "integer", "minimum": 1, "maximum": 500 },
        "filters_applied": { "type": "array", "items": { "type": "object" } },
        "kpi_statuses": {
          "type": "object",
          "additionalProperties": {
            "type": "string",
            "enum": [
              "OK",
              "UNDEFINED_ZERO_DENOMINATOR",
              "UNDEFINED_ZERO_PRIOR_PERIOD",
              "UNDEFINED_MISSING_PRIOR_PERIOD"
            ]
          }
        },
        "execution_ms": { "type": "integer", "minimum": 0 }
      }
    },
    "completed_at": { "type": "string", "format": "date-time" }
  }
}
```

---

### 2.4. `QueryFailed`

Phát khi truy vấn thất bại do lỗi không thể retry (validation/quyền) hoặc đã hết `max_retries` / quá `deadline_at` với lỗi tạm thời. `QueryFailed` **không** tự động làm phiên `FAILED` — Orchestrator quyết định replan, trả `PARTIAL` hoặc dừng `FAILED`.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "QueryFailedPayload",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "analysis_id",
    "query_id",
    "status",
    "attempt_count",
    "error_code",
    "error_message",
    "retryable",
    "failed_at"
  ],
  "properties": {
    "analysis_id": { "type": "string", "format": "uuid" },
    "query_id": { "type": "string", "format": "uuid" },
    "status": { "type": "string", "const": "FAILED" },
    "attempt_count": { "type": "integer", "minimum": 1 },
    "error_code": { "type": "string", "minLength": 1 },
    "error_message": { "type": "string", "minLength": 1, "maxLength": 500 },
    "retryable": { "type": "boolean" },
    "failed_at": { "type": "string", "format": "date-time" }
  }
}
```

---

### 2.5. `AnalysisCompleted`

Phát khi Orchestrator đã lưu báo cáo và chốt trạng thái cuối `COMPLETED` hoặc `PARTIAL` vào `app.analysis_sessions`.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "AnalysisCompletedPayload",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "analysis_id",
    "owner_id",
    "agent_version",
    "final_status",
    "report_summary",
    "budget_usage",
    "finished_at"
  ],
  "properties": {
    "analysis_id": { "type": "string", "format": "uuid" },
    "owner_id": { "type": "string", "minLength": 1 },
    "agent_version": { "type": "string", "enum": ["v1", "v2", "v3"] },
    "final_status": { "type": "string", "enum": ["COMPLETED", "PARTIAL"] },
    "report_summary": {
      "type": "object",
      "additionalProperties": false,
      "required": ["evidence_query_ids", "has_limitations"],
      "properties": {
        "evidence_query_ids": {
          "type": "array",
          "items": { "type": "string", "format": "uuid" }
        },
        "has_limitations": { "type": "boolean" }
      }
    },
    "budget_usage": {
      "type": "object",
      "additionalProperties": false,
      "required": ["queries_used", "llm_calls", "plan_steps", "elapsed_ms", "tokens_in", "tokens_out", "cost_usd"],
      "properties": {
        "queries_used": { "type": "integer", "minimum": 0 },
        "llm_calls": { "type": "integer", "minimum": 0 },
        "plan_steps": { "type": "integer", "minimum": 0 },
        "elapsed_ms": { "type": "integer", "minimum": 0 },
        "tokens_in": { "type": "integer", "minimum": 0 },
        "tokens_out": { "type": "integer", "minimum": 0 },
        "cost_usd": { "type": "number", "minimum": 0 }
      }
    },
    "finished_at": { "type": "string", "format": "date-time" }
  }
}
```

---

### 2.6. `AnalysisFailed`

Phát khi phiên không thể tạo báo cáo hữu ích và đã chốt trạng thái cuối `FAILED` trong `app.analysis_sessions`.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "AnalysisFailedPayload",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "analysis_id",
    "owner_id",
    "agent_version",
    "final_status",
    "error_code",
    "error_message",
    "budget_usage",
    "finished_at"
  ],
  "properties": {
    "analysis_id": { "type": "string", "format": "uuid" },
    "owner_id": { "type": "string", "minLength": 1 },
    "agent_version": { "type": "string", "enum": ["v1", "v2", "v3"] },
    "final_status": { "type": "string", "const": "FAILED" },
    "error_code": { "type": "string", "minLength": 1 },
    "error_message": { "type": "string", "minLength": 1, "maxLength": 500 },
    "budget_usage": {
      "type": "object",
      "additionalProperties": false,
      "required": ["queries_used", "llm_calls", "plan_steps", "elapsed_ms", "tokens_in", "tokens_out", "cost_usd"],
      "properties": {
        "queries_used": { "type": "integer", "minimum": 0 },
        "llm_calls": { "type": "integer", "minimum": 0 },
        "plan_steps": { "type": "integer", "minimum": 0 },
        "elapsed_ms": { "type": "integer", "minimum": 0 },
        "tokens_in": { "type": "integer", "minimum": 0 },
        "tokens_out": { "type": "integer", "minimum": 0 },
        "cost_usd": { "type": "number", "minimum": 0 }
      }
    },
    "finished_at": { "type": "string", "format": "date-time" }
  }
}
```

---

## 3. Chuẩn hóa Message Envelope

Mọi message truyền qua RabbitMQ (và qua `DirectDispatcher` trong unit test) đều được bọc trong một **Envelope thống nhất** để đảm bảo truy vết xuyên suốt (`analysis_id`, `query_id`, `message_id`, `correlation_id`), kiểm tra phiên bản schema và hỗ trợ idempotency/retry mà không phụ thuộc vào nội dung `payload`.

### 3.1. Bảng trường chuẩn của Envelope

| Trường | Kiểu dữ liệu | Bắt buộc | Quy tắc & Ý nghĩa |
|---|---|---|---|
| `message_id` | `UUID` | Có | ID duy nhất của message, lấy trực tiếp từ `app.outbox_events.event_id`. Dùng làm khóa idempotency trong `app.processed_messages`. |
| `event_type` | `string` (enum) | Có | Một trong 6 sự kiện: `AnalysisRequested`, `QueryRequested`, `QueryCompleted`, `QueryFailed`, `AnalysisCompleted`, `AnalysisFailed`. |
| `schema_version` | `string` | Có | Phiên bản schema của `payload` theo định dạng `MAJOR.MINOR` (hiện tại `"1.0"`). |
| `correlation_id` | `UUID` | Có | ID liên kết xuyên suốt toàn bộ chuỗi sự kiện và log của một phiên (mặc định gán bằng `analysis_id`). |
| `causation_id` | `UUID \| null` | Có | `message_id` của sự kiện trực tiếp kích hoạt sự kiện này (`null` ở sự kiện gốc `AnalysisRequested`). |
| `analysis_id` | `UUID` | Có | ID phiên phân tích; luôn khớp tuyệt đối với `payload.analysis_id`. |
| `query_id` | `UUID \| null` | Có | Bắt buộc là `UUID` (khớp `payload.query_id`) với `QueryRequested`, `QueryCompleted`, `QueryFailed`; luôn là `null` với 3 sự kiện cấp phiên `Analysis*`. |
| `producer` | `string` (enum) | Có | Dịch vụ phát sinh sự kiện: `analysis_api`, `agent_orchestrator`, `query_worker`, `recovery_worker`. |
| `occurred_at` | `date-time` (UTC) | Có | Thời điểm phát sinh sự kiện theo chuẩn ISO-8601 UTC (vd: `"2026-12-24T07:00:00Z"`). |
| `attempt` | `integer` (`>= 1`) | Có | Số thứ tự lần thử hiện tại; khởi đầu là `1` và tăng `+1` mỗi lần qua Retry Queue. |
| `payload` | `object` | Có | Nội dung sự kiện tuân thủ đúng JSON Schema tương ứng ở Mục 2. |

### 3.2. JSON Schema của Envelope

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "EventEnvelope",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "message_id",
    "event_type",
    "schema_version",
    "correlation_id",
    "causation_id",
    "analysis_id",
    "query_id",
    "producer",
    "occurred_at",
    "attempt",
    "payload"
  ],
  "properties": {
    "message_id": { "type": "string", "format": "uuid" },
    "event_type": {
      "type": "string",
      "enum": [
        "AnalysisRequested",
        "QueryRequested",
        "QueryCompleted",
        "QueryFailed",
        "AnalysisCompleted",
        "AnalysisFailed"
      ]
    },
    "schema_version": { "type": "string", "pattern": "^[0-9]+\\.[0-9]+$" },
    "correlation_id": { "type": "string", "format": "uuid" },
    "causation_id": { "type": ["string", "null"], "format": "uuid" },
    "analysis_id": { "type": "string", "format": "uuid" },
    "query_id": { "type": ["string", "null"], "format": "uuid" },
    "producer": {
      "type": "string",
      "enum": ["analysis_api", "agent_orchestrator", "query_worker", "recovery_worker"]
    },
    "occurred_at": { "type": "string", "format": "date-time" },
    "attempt": { "type": "integer", "minimum": 1, "maximum": 10 },
    "payload": { "type": "object" }
  }
}
```

### 3.3. Ánh xạ sang AMQP Properties & Headers (RabbitMQ)

Khi Outbox Relay publish message lên RabbitMQ, ngoài JSON body (chứa toàn bộ `EventEnvelope`), bắt buộc gắn các thuộc tính AMQP sau để broker và công cụ giám sát đọc được metadata mà không cần parse body:

| Thuộc tính AMQP / Header | Giá trị ánh xạ |
|---|---|
| `content_type` | `"application/json"` |
| `content_encoding` | `"utf-8"` |
| `delivery_mode` | `2` (`PERSISTENT` — lưu đĩa tránh mất message khi broker restart) |
| `message_id` | `envelope.message_id` |
| `correlation_id` | `envelope.correlation_id` |
| `type` | `envelope.event_type` |
| `headers["x-schema-version"]` | `envelope.schema_version` |
| `headers["x-analysis-id"]` | `envelope.analysis_id` |
| `headers["x-query-id"]` | `envelope.query_id` (bỏ qua nếu `null`) |
| `headers["x-attempt"]` | `envelope.attempt` |

### 3.4. Quy tắc kiểm tra nhất quán tại Consumer

1. Kiểm tra JSON hợp lệ và đúng `EventEnvelope` schema; nếu hỏng cấu trúc → đẩy thẳng DLQ (không retry).
2. Kiểm tra `schema_version` thuộc phiên bản `MAJOR` hỗ trợ (`"1.x"`); nếu không hỗ trợ → `UNSUPPORTED_SCHEMA_VERSION` → đẩy DLQ.
3. Kiểm tra khớp định danh giữa Envelope và Payload:
   - `envelope.analysis_id == payload.analysis_id`
   - Với `Query*`: `envelope.query_id is not None` và `envelope.query_id == payload.query_id`
   - Với `Analysis*`: `envelope.query_id is None`
4. Kiểm tra `message_id` trong `app.processed_messages` trước khi thực thi logic nghiệp vụ.

### 3.5. Ví dụ hoàn chỉnh (`QueryRequested`)

```json
{
  "message_id": "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",
  "event_type": "QueryRequested",
  "schema_version": "1.0",
  "correlation_id": "11111111-2222-4333-8444-555555555555",
  "causation_id": "00000000-1111-4222-8333-444444444444",
  "analysis_id": "11111111-2222-4333-8444-555555555555",
  "query_id": "99999999-8888-4777-8666-555555555555",
  "producer": "agent_orchestrator",
  "occurred_at": "2026-12-24T07:00:00Z",
  "attempt": 1,
  "payload": {
    "analysis_id": "11111111-2222-4333-8444-555555555555",
    "query_id": "99999999-8888-4777-8666-555555555555",
    "owner_id": "user-001",
    "query_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "semantic_query": {
      "measures": ["total_revenue"],
      "kpis": [],
      "dimensions": ["item_category"],
      "filters": [{"field": "month", "op": "=", "value": "2025-11"}],
      "period_comparison": null,
      "order_by": [{"field": "total_revenue", "direction": "DESC"}],
      "limit": 100
    },
    "deadline_at": "2026-12-24T07:01:30Z",
    "max_retries": 2
  }
}
```

---

## 4. Topology RabbitMQ (Exchange, Queue, Routing Key & DLQ)

```mermaid
flowchart LR
    relay["Outbox Relay<br/>(Publisher Confirms)"] -->|topic| ex["Exchange: bi.events<br/>(topic, durable)"]

    ex -->|analysis.requested<br/>query.completed<br/>query.failed| q_orch["Queue: q.orchestrator.events"]
    ex -->|query.requested| q_worker["Queue: q.query_worker.requests"]
    ex -->|analysis.completed<br/>analysis.failed| q_audit["Queue: q.audit.events"]

    q_orch --> orch["Agent Orchestrator"]
    q_worker --> worker["Query Worker (1..N replicas)"]
    q_audit --> audit["Audit / Metrics Consumer"]

    q_orch -.->|NACK requeue=false| dlx["Exchange: bi.dlx<br/>(direct, durable)"]
    q_worker -.->|NACK requeue=false| dlx
    q_audit -.->|NACK requeue=false| dlx
    dlx --> dlq["Queue: q.bi.dlq"]
```

### 4.1. Danh sách Exchange

| Tên Exchange | Loại | Durable | Mục đích |
|---|---|---|---|
| `bi.events` | `topic` | `true` | Exchange chính định tuyến toàn bộ 6 sự kiện nghiệp vụ. |
| `bi.dlx` | `direct` | `true` | Dead Letter Exchange tiếp nhận message hỏng (poison message) hoặc vượt ngưỡng retry hạ tầng. |

### 4.2. Bảng Routing Key & Queue

| Queue (tất cả `durable=true`) | Routing Key bind từ `bi.events` | Consumer | Prefetch (`qos`) | Dead-Letter Routing Key (`bi.dlx`) |
|---|---|---|---|---|
| `q.orchestrator.events` | `analysis.requested`, `query.completed`, `query.failed` | Agent Orchestrator | `10` | `dlq.orchestrator` |
| `q.query_worker.requests` | `query.requested` | Query Worker (hỗ trợ scale ngang) | `5` | `dlq.query_worker` |
| `q.audit.events` | `analysis.completed`, `analysis.failed` | Observability / Evaluation | `20` | `dlq.audit` |
| `q.bi.dlq` | *(bind từ `bi.dlx` với `dlq.*`)* | Vận hành / kiểm tra thủ công | — | — |

> **Lưu ý:**
> - Toàn bộ Queue cấu hình `x-dead-letter-exchange = bi.dlx` và `x-dead-letter-routing-key` tương ứng.
> - Trên môi trường Staging/Production nhiều node, ưu tiên dùng **Quorum Queue** (`x-queue-type = quorum`) cho `q.orchestrator.events` và `q.query_worker.requests` để tăng độ bền vững.

---

## 5. Chính sách Retry, Backoff + Jitter & DLQ

Hệ thống tách biệt rõ **2 loại lỗi** để không gây vòng lặp requeue vô hạn và không làm mất tín hiệu cho Orchestrator:

### 5.1. Lỗi truy vấn tại Query Worker (có `analysis_id` & `query_id` hợp lệ)
- **Lỗi không thể retry** (sai danh mục Measure/Dimension, vi phạm Anti-Fanout, thiếu quyền, vượt `max_limit`): **0 lần retry** → lưu `FAILED` vào `app.analysis_queries` + ghi `QueryFailed` vào `app.outbox_events` → `basic_ack` message gốc.
- **Lỗi tạm thời** (`QUERY_TIMEOUT`, `DB_CONNECTION_ERROR`):
  - Thử lại tối đa `max_retries = 2` (tổng tối đa 3 lần thực thi, tính vào ngân sách 8 truy vấn/phiên).
  - Trước mỗi lần thử lại, bắt buộc kiểm tra `now() < payload.deadline_at`.
  - Độ trễ chờ áp dụng **Exponential Backoff + Jitter**:
    - Lần retry 1: $1.0\text{s} \pm 25\%$ (`0.75s – 1.25s`)
    - Lần retry 2: $3.0\text{s} \pm 25\%$ (`2.25s – 3.75s`)
  - Khi hết số lần thử hoặc chạm `deadline_at`: **không** đẩy DLQ; ghi `FAILED` + phát `QueryFailed` (với `retryable: true`, `attempt_count`) để Orchestrator chủ động replan hoặc kết thúc `PARTIAL`/`FAILED`, sau đó `basic_ack`.

### 5.2. Poison Message & Lỗi hạ tầng không đọc được phiên
- Message sai định dạng JSON, sai `EventEnvelope` schema, `schema_version` không hỗ trợ (`UNSUPPORTED_SCHEMA_VERSION`), hoặc không xác định được `analysis_id`:
  - **Không** `requeue=True` (tránh poison-message loop làm treo worker).
  - Ghi log lỗi (đã lọc secrets) và gọi `basic_nack(requeue=False)` để RabbitMQ chuyển thẳng sang `bi.dlx` → `q.bi.dlq`.

---

## 6. Transactional Outbox, Publisher Confirms, Manual ACK & Idempotency

### 6.1. Transactional Outbox & Publisher Confirms
1. **Ghi nguyên tử (Atomic Write):** Producer (API, Orchestrator, Worker) luôn ghi trạng thái nghiệp vụ (`app.analysis_sessions` / `app.analysis_queries`) và chèn sự kiện chờ gửi (`status = 'PENDING'`) vào `app.outbox_events` trong **cùng một transaction PostgreSQL**.
2. **Outbox Relay:** Tiến trình nền quét định kỳ (mặc định mỗi `200ms`, batch `50` dòng) các bản ghi `status = 'PENDING' AND next_attempt_at <= NOW()` với `FOR UPDATE SKIP LOCKED` để nhiều instance relay không gửi trùng cùng dòng.
3. **Publisher Confirms:** Kênh publish bật chế độ `confirm_delivery`. Chỉ khi nhận xác nhận từ RabbitMQ mới cập nhật `status = 'PUBLISHED', published_at = NOW()`.
4. **Phục hồi khi RabbitMQ gián đoạn:** Nếu publish thất bại hoặc timeout confirm, tăng `retry_count` và đặt `next_attempt_at = NOW() + backoff`. Quá `10` lần thất bại liên tiếp thì chuyển `status = 'DEAD_LETTER'` và phát cảnh báo vận hành.

### 6.2. Manual ACK (`auto_ack = False`)
- Mọi Consumer tắt `auto_ack`.
- Chỉ gửi `basic_ack` **sau khi** transaction PostgreSQL (lưu kết quả nghiệp vụ + ghi outbox sự kiện tiếp theo + ghi `app.processed_messages`) đã `COMMIT` thành công.
- Nếu Worker crash trước khi `basic_ack`, RabbitMQ sẽ tự giao lại message cho Worker khác; cơ chế idempotency bên dưới đảm bảo không xử lý trùng.

### 6.3. Consumer Idempotency & Xử lý kết quả đến muộn
1. **Idempotency theo `message_id`:** Trong cùng transaction xử lý, Consumer thực hiện:
   ```sql
   INSERT INTO app.processed_messages (consumer_name, message_id)
   VALUES (:consumer_name, :message_id)
   ON CONFLICT (consumer_name, message_id) DO NOTHING;
   ```
   Nếu không chèn được dòng mới (`rowcount == 0`), message đã từng xử lý → bỏ qua an toàn và `basic_ack`.
2. **Idempotency theo `query_id` tại Query Worker:** Trước khi chạy SQL, kiểm tra `app.analysis_queries.status`. Nếu `query_id` đã ở `COMPLETED` hoặc `FAILED` (trường hợp Worker trước đã lưu kết quả rồi mới crash trước khi ACK) → **không chạy lại SQL**, đảm bảo sự kiện kết quả đã tồn tại trong `app.outbox_events` rồi `basic_ack`.
3. **Kết quả đến muộn tại Orchestrator:** Nếu nhận `QueryCompleted` hoặc `QueryFailed` khi `app.analysis_sessions.status` đã thuộc trạng thái cuối (`COMPLETED`, `PARTIAL`, `FAILED`) → ghi log `late_result_ignored` (kèm `analysis_id`, `query_id`, `message_id`), **không** thay đổi trạng thái phiên và `basic_ack` để giải phóng queue.

---

## 7. Abstraction `QueryDispatcher` & Kiểm thử bắt buộc

### 7.1. Bọc giao tiếp sau `QueryDispatcher`
Theo [PROJECT_CONTEXT.md](../../../PROJECT_CONTEXT.md), lớp gọi messaging được bọc sau interface `QueryDispatcher` với 2 bản triển khai:
- `DirectDispatcher`: thực thi trong tiến trình (in-memory) dùng cho `@pytest.mark.unit` chạy nhanh không cần RabbitMQ, vẫn validate đúng `EventEnvelope` và 6 Payload Schema.
- `RabbitMQDispatcher`: dùng Outbox Relay + RabbitMQ thật cho runtime, `@pytest.mark.integration`, `@pytest.mark.failure` và `@pytest.mark.e2e`.

### 7.2. Kiểm thử bắt buộc
- **`@pytest.mark.unit` (Contract Tests):** Validate Pydantic/JSON Schema cho `EventEnvelope` và cả 6 sự kiện; kiểm tra từ chối thiếu trường bắt buộc, sai `MAJOR` version, lệch `analysis_id`/`query_id` giữa Envelope và Payload.
- **`@pytest.mark.integration`:** Kiểm tra khai báo Exchange/Queue/DLX, Publisher Confirms, Outbox Relay chuyển `PENDING` → `PUBLISHED`, và luồng end-to-end `QueryRequested` → `QueryCompleted`/`QueryFailed` trên RabbitMQ thật.
- **`@pytest.mark.failure`:**
  - Giao trùng `AnalysisRequested`, `QueryRequested`, `QueryCompleted` → chỉ xử lý đúng 1 lần, không trừ trùng ngân sách.
  - Giả lập Worker crash sau khi `COMMIT` DB nhưng trước `basic_ack` → lần giao lại không chạy lại SQL.
  - Giả lập `QueryCompleted` đến sau khi phiên đã `COMPLETED`/`FAILED` → bị bỏ qua an toàn, không đổi trạng thái phiên.
  - Giả lập poison message (JSON hỏng / `schema_version = "2.0"`) → rơi vào `q.bi.dlq`, không lặp vô hạn.
  - Giả lập RabbitMQ tạm ngắt khi API tạo phiên → bản ghi giữ ở `app.outbox_events` (`PENDING`) và tự gửi thành công khi RabbitMQ hoạt động lại.
