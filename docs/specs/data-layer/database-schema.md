# Đặc tả Database Schema (PostgreSQL)

## 1. Phạm vi và nguyên tắc thiết kế

Tài liệu này định nghĩa hợp đồng cơ sở dữ liệu PostgreSQL (phiên bản 15+) cho toàn bộ hệ thống Agentic BI (dùng chung cho V1, V2 và V3), căn cứ theo [phạm vi đề tài](../../project-scope.md), [trạng thái phiên](../system/analysis-session-state.md) và [hợp đồng API](../system/api-endpoints.md).

Các nguyên tắc thiết kế:
- **Tách namespace theo trách nhiệm:** Schema `rpg` chứa dữ liệu nghiệp vụ BI; schema `app` chứa trạng thái phiên, truy vấn, trace, outbox và idempotency.
- **Tách quyền tối thiểu (Least Privilege):** Tài khoản truy vấn BI (`bi_readonly`) chỉ có quyền `SELECT` trên schema `rpg`, không có quyền truy cập schema `app` và không có quyền ghi dữ liệu.
- **Chính xác số liệu tài chính:** Dùng `NUMERIC` thay cho `FLOAT`/`DOUBLE PRECISION` cho giá và doanh thu để tránh sai số làm tròn.
- **Nhất quán bất đồng bộ:** Dùng `state_version` cho optimistic locking, bảng `outbox_events` cho Transactional Outbox và `processed_messages` cho consumer idempotency.
- **Thời gian chuẩn UTC:** Mọi cột thời điểm dùng `TIMESTAMPTZ`.

---

## 2. Sơ đồ quan hệ thực thể (ERD)

```mermaid
erDiagram
    RPG_PLAYERS ||--o{ RPG_TRANSACTIONS : "makes"
    RPG_ITEMS ||--o{ RPG_TRANSACTIONS : "purchased_in"
    RPG_PLAYERS ||--o{ RPG_SESSIONS : "plays"

    APP_ANALYSIS_SESSIONS ||--o{ APP_ANALYSIS_QUERIES : "executes"
    APP_ANALYSIS_SESSIONS ||--o{ APP_ANALYSIS_TRACES : "records"
    APP_ANALYSIS_SESSIONS ||--o{ APP_IDEMPOTENCY_KEYS : "deduplicates"

    RPG_PLAYERS {
        text player_id PK
        text player_group
        integer player_level
        timestamptz created_at
    }

    RPG_ITEMS {
        text item_id PK
        text item_name
        text item_category
        numeric price
    }

    RPG_TRANSACTIONS {
        text transaction_id PK
        text player_id FK
        text item_id FK
        date tx_date
        char month
        integer quantity
        numeric total_amount
        text status
        timestamptz created_at
    }

    RPG_SESSIONS {
        text session_id PK
        text player_id FK
        date session_date
        char month
        integer duration_seconds
        timestamptz started_at
    }

    APP_ANALYSIS_SESSIONS {
        uuid analysis_id PK
        text owner_id
        text question
        text agent_version
        text status
        integer state_version
        jsonb agent_state
        jsonb world_state
        jsonb budget_usage
        jsonb report
        text error_code
        text error_message
        text locked_by
        timestamptz lease_expires_at
        timestamptz created_at
        timestamptz started_at
        timestamptz finished_at
        timestamptz updated_at
    }

    APP_ANALYSIS_QUERIES {
        uuid query_id PK
        uuid analysis_id FK
        char query_hash
        jsonb semantic_query
        text status
        integer attempt_count
        jsonb result_rows
        jsonb result_metadata
        text error_code
        text error_message
        timestamptz created_at
        timestamptz completed_at
    }

    APP_ANALYSIS_TRACES {
        bigserial trace_id PK
        uuid analysis_id FK
        integer step_index
        text event_type
        jsonb payload
        timestamptz created_at
    }

    APP_OUTBOX_EVENTS {
        uuid event_id PK
        text aggregate_type
        uuid aggregate_id
        text event_type
        text routing_key
        text schema_version
        jsonb payload
        text status
        integer retry_count
        timestamptz next_attempt_at
        timestamptz published_at
        timestamptz created_at
    }

    APP_PROCESSED_MESSAGES {
        text consumer_name PK
        uuid message_id PK
        timestamptz processed_at
    }

    APP_IDEMPOTENCY_KEYS {
        text owner_id PK
        text idempotency_key PK
        char request_hash
        uuid analysis_id FK
        timestamptz created_at
        timestamptz expires_at
    }
```

---

## 3. Schema `rpg` — Dữ liệu nghiệp vụ game RPG giả lập

Quy mô mục tiêu cho bộ `benchmark`: 10.000 `players`, 100–200 `items`, 100.000 `transactions`, 200.000 `sessions` (sinh tái lập bằng seed cố định). Quy mô dữ liệu giả lập có thể điều chỉnh theo môi trường nhưng cần tuân thủ các ràng buộc dưới đây và các quy tắc tại mục 3.5.

### 3.1. `rpg.players`

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `player_id` | `TEXT` | `PRIMARY KEY` | Định danh người chơi (vd: `p1`, `p00001`). |
| `player_group` | `TEXT` | `NOT NULL CHECK (player_group IN ('whale', 'casual', 'new'))` | Dimension `player_group`, đồng bộ với `player_level`, `created_at` và hành vi chi tiêu (xem mục 3.5). |
| `player_level` | `INTEGER` | `NOT NULL CHECK (player_level >= 1)` | Dimension `player_level`. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm tạo tài khoản giả lập (UTC). Giao dịch và phiên chơi của người chơi phát sinh từ thời điểm này trở về sau. |

### 3.2. `rpg.items`

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `item_id` | `TEXT` | `PRIMARY KEY` | Định danh vật phẩm (vd: `item-sword`). |
| `item_name` | `TEXT` | `NOT NULL CHECK (length(trim(item_name)) > 0)` | Tên hiển thị của vật phẩm. |
| `item_category` | `TEXT` | `NOT NULL CHECK (length(trim(item_category)) > 0)` | Dimension `item_category` (nhóm cốt lõi: `Weapon`, `Armor`, `Consumable`). |
| `price` | `NUMERIC(12, 2)` | `NOT NULL CHECK (price > 0)` | Đơn giá vật phẩm bán trong cửa hàng. |

### 3.3. `rpg.transactions`

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `transaction_id` | `TEXT` | `PRIMARY KEY` | Định danh giao dịch. |
| `player_id` | `TEXT` | `NOT NULL REFERENCES rpg.players(player_id)` | Khóa ngoại người mua. |
| `item_id` | `TEXT` | `NOT NULL REFERENCES rpg.items(item_id)` | Khóa ngoại vật phẩm. |
| `tx_date` | `DATE` | `NOT NULL` | Ánh xạ sang Dimension `date` trong Semantic Layer. |
| `month` | `CHAR(7)` | `NOT NULL CHECK (month ~ '^[0-9]{4}-[0-9]{2}$')` | Ánh xạ sang Dimension `month` (`YYYY-MM`), ràng buộc khớp với `tx_date`. |
| `quantity` | `INTEGER` | `NOT NULL CHECK (quantity > 0)` | Số lượng vật phẩm mua. |
| `total_amount` | `NUMERIC(14, 2)` | `NOT NULL CHECK (total_amount >= 0)` | Giá trị giao dịch. Chỉ cộng vào `total_revenue` khi `status = 'SUCCESS'`. Trong dữ liệu giả lập, mặc định bằng `quantity * items.price`. |
| `status` | `TEXT` | `NOT NULL CHECK (status IN ('SUCCESS', 'FAILED'))` | Trạng thái giao dịch. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm phát sinh giao dịch (UTC). |

Ràng buộc nhất quán cấp bảng cho `rpg.transactions`:
- `CHECK (month = lpad(EXTRACT(YEAR FROM tx_date)::int::text, 4, '0') || '-' || lpad(EXTRACT(MONTH FROM tx_date)::int::text, 2, '0'))` — đảm bảo `month` khớp với `tx_date` (dùng `EXTRACT` vì biểu thức này có tính immutable trên kiểu `DATE` trong PostgreSQL).
- `CHECK (tx_date = (created_at AT TIME ZONE 'UTC')::date)` — đảm bảo `tx_date` khớp ngày UTC của `created_at`.

> **Lưu ý:** Dùng tên cột `tx_date` (và `session_date` ở bảng `sessions`) để tránh trùng từ khóa kiểu `DATE` trong SQL; Semantic Layer ánh xạ Dimension `date` sang cột tương ứng của từng bảng fact.

### 3.4. `rpg.sessions`

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `session_id` | `TEXT` | `PRIMARY KEY` | Định danh phiên chơi game. |
| `player_id` | `TEXT` | `NOT NULL REFERENCES rpg.players(player_id)` | Khóa ngoại người chơi. |
| `session_date` | `DATE` | `NOT NULL` | Ánh xạ sang Dimension `date` trong Semantic Layer. |
| `month` | `CHAR(7)` | `NOT NULL CHECK (month ~ '^[0-9]{4}-[0-9]{2}$')` | Ánh xạ sang Dimension `month` (`YYYY-MM`), ràng buộc khớp với `session_date`. |
| `duration_seconds` | `INTEGER` | `NOT NULL CHECK (duration_seconds > 0 AND duration_seconds <= 86400)` | Thời lượng phiên tính bằng giây (nguồn của `total_playtime`), dương và không vượt quá 24 giờ mỗi phiên. |
| `started_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm bắt đầu phiên chơi (UTC). |

Ràng buộc nhất quán cấp bảng cho `rpg.sessions`:
- `CHECK (month = lpad(EXTRACT(YEAR FROM session_date)::int::text, 4, '0') || '-' || lpad(EXTRACT(MONTH FROM session_date)::int::text, 2, '0'))` — đảm bảo `month` khớp với `session_date`.
- `CHECK (session_date = (started_at AT TIME ZONE 'UTC')::date)` — đảm bảo `session_date` khớp ngày UTC của `started_at`.

### 3.5. Quy tắc hợp lý cho dữ liệu giả lập

Do `CHECK` constraint của PostgreSQL không kiểm tra quan hệ liên bảng, Synthetic Data Generator và bộ kiểm thử dữ liệu cần tuân thủ các quy tắc sau:

1. **Nhất quán thời gian:**
   - Giao dịch và phiên chơi phát sinh từ thời điểm tạo tài khoản trở về sau: `transactions.created_at >= players.created_at` và `sessions.started_at >= players.created_at`.
   - Tổng `duration_seconds` của một người chơi trong cùng một ngày `session_date` không vượt quá `86.400` giây (24 giờ); thời lượng mỗi phiên nằm trong khoảng `300..14.400` giây (5 phút – 4 giờ).
2. **Nhất quán giá trị và phân nhóm người chơi:**
   - `transactions.total_amount = quantity * items.price`; nếu áp dụng khuyến mãi thì cần khai báo rõ quy luật giảm giá.
   - Nhãn `player_group` đồng bộ với `created_at`, `player_level` và hành vi (tỷ lệ cụ thể theo từng profile xem tại [benchmark-plan.md](../quality/benchmark-plan.md)):
     - `whale` (~5% tổng người chơi): đăng ký sớm, level cao (`40–60`), đóng góp tỷ trọng doanh thu lớn (~45% trở lên theo phân phối lệch phải), tập trung mua vật phẩm giá cao.
     - `casual` (~35%): đăng ký rải đều, level trung bình (`15–39`), nạp rải rác, chủ yếu mua `Consumable` hoặc vật phẩm giá thấp đến trung bình.
     - `new` (~60%): đăng ký gần cuối dải thời gian dữ liệu, level thấp (`1–14`), đa số không có giao dịch `SUCCESS` (~70%), phiên chơi ngắn.
   - Tỷ lệ giao dịch `FAILED` nằm trong khoảng 8%–10% tổng giao dịch, ngoại trừ giai đoạn có biến cố cài sẵn.
3. **Phân phối dữ liệu và kịch bản kiểm thử BI:**
   - Không dùng phân phối đều: cuối tuần có số phiên chơi và giao dịch cao hơn ngày thường; người chơi có `total_playtime` cao có xu hướng chi tiêu cao hơn (tương quan dương vừa phải).
   - Cài sẵn xu hướng và biến cố tái lập bằng seed cố định theo [benchmark-plan.md](../quality/benchmark-plan.md) để phục vụ 7 nhóm câu hỏi BI (như suy giảm doanh thu tháng `2025-11` tập trung ở nhóm `Weapon` và `whale`, cùng kỳ thiếu dữ liệu hoặc chỉ có giao dịch `FAILED` để kiểm thử mẫu số `0`).

---

## 4. Schema `app` — Trạng thái phiên, Truy vấn, Trace & Messaging

### 4.1. `app.analysis_sessions`

Lưu vòng đời phiên phân tích theo [đặc tả trạng thái phiên](../system/analysis-session-state.md).

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `analysis_id` | `UUID` | `PRIMARY KEY DEFAULT gen_random_uuid()` | Định danh duy nhất của phiên. |
| `owner_id` | `TEXT` | `NOT NULL` | Chủ phiên để kiểm tra quyền truy cập trên mọi API đọc. |
| `question` | `TEXT` | `NOT NULL CHECK (length(trim(question)) > 0)` | Câu hỏi tiếng Việt đã qua validate đầu vào. |
| `agent_version` | `TEXT` | `NOT NULL CHECK (agent_version IN ('v1', 'v2', 'v3'))` | Phiên bản Agent xử lý phiên. |
| `status` | `TEXT` | `NOT NULL CHECK (status IN ('PENDING', 'RUNNING', 'COMPLETED', 'PARTIAL', 'FAILED')) DEFAULT 'PENDING'` | Trạng thái vòng đời hiện tại. |
| `state_version` | `INTEGER` | `NOT NULL DEFAULT 1 CHECK (state_version >= 1)` | Optimistic locking: mọi lệnh `UPDATE` phải kèm `WHERE state_version = :expected` và tăng `+ 1`. |
| `agent_state` | `JSONB` | `NOT NULL DEFAULT '{}'::jsonb` | Mục tiêu, bằng chứng đã thu thập và tiến độ chung (V1/V2/V3). |
| `world_state` | `JSONB` | `NULL` | Các dữ kiện GOAP dùng khi lập kế hoạch (V2/V3; `NULL` ở V1). |
| `budget_usage` | `JSONB` | `NOT NULL DEFAULT '{}'::jsonb` | Số liệu sử dụng: `queries_used`, `llm_calls`, `plan_steps`, `elapsed_ms`, `tokens_in`, `tokens_out`, `cost_usd`. |
| `report` | `JSONB` | `NULL` | Báo cáo cuối (`answer`, `evidence[]`, `limitations[]`). |
| `error_code` | `TEXT` | `NULL` | Mã lỗi chuẩn khi `FAILED` hoặc `PARTIAL`. |
| `error_message` | `TEXT` | `NULL` | Thông báo lỗi đã lọc secrets/SQL nội bộ. |
| `locked_by` | `TEXT` | `NULL` | ID tiến trình Orchestrator đang giữ quyền xử lý phiên (phục vụ crash recovery). |
| `lease_expires_at` | `TIMESTAMPTZ` | `NULL` | Thời hạn lease xử lý phiên; quá hạn thì tiến trình phục hồi có thể tiếp quản hoặc kết thúc phiên. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm tạo phiên (UTC). |
| `started_at` | `TIMESTAMPTZ` | `NULL` | Thời điểm chuyển sang `RUNNING`. |
| `finished_at` | `TIMESTAMPTZ` | `NULL` | Thời điểm chuyển sang trạng thái cuối (`COMPLETED`/`PARTIAL`/`FAILED`). |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm cập nhật gần nhất. |

### 4.2. `app.analysis_queries`

Lưu từng Semantic Query thuộc một phiên; hỗ trợ idempotency tại Query Worker, tái sử dụng truy vấn tương đương trong phiên và đối chiếu bằng chứng (`query_id`).

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `query_id` | `UUID` | `PRIMARY KEY` | ID duy nhất của truy vấn (do Orchestrator cấp trước khi phát `QueryRequested`). |
| `analysis_id` | `UUID` | `NOT NULL REFERENCES app.analysis_sessions(analysis_id) ON DELETE CASCADE` | Phiên sở hữu truy vấn. API kiểm tra `query_id` phải thuộc đúng `analysis_id`. |
| `query_hash` | `CHAR(64)` | `NOT NULL` | SHA-256 của `semantic_query` chuẩn hóa để phát hiện & tái sử dụng truy vấn trùng trong cùng phiên. |
| `semantic_query` | `JSONB` | `NOT NULL` | Nội dung Semantic Query có cấu trúc (measures, dimensions, filters, order_by, limit). |
| `status` | `TEXT` | `NOT NULL CHECK (status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED')) DEFAULT 'PENDING'` | Trạng thái thực thi truy vấn. |
| `attempt_count` | `INTEGER` | `NOT NULL DEFAULT 0 CHECK (attempt_count >= 0)` | Số lần thực thi thực tế (bao gồm retry). |
| `result_rows` | `JSONB` | `NULL` | Dữ liệu kết quả đã chuẩn hóa (trả `[]` nếu rỗng, phân biệt rõ với `FAILED`). |
| `result_metadata` | `JSONB` | `NULL` | Metadata bằng chứng (`row_count`, `kpi_status`, `truncated`, `execution_ms`, `filters_applied`). |
| `error_code` | `TEXT` | `NULL` | Mã lỗi chuẩn nếu `FAILED`. |
| `error_message` | `TEXT` | `NULL` | Lý do lỗi đã lọc thông tin nhạy cảm. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm tạo yêu cầu truy vấn. |
| `completed_at` | `TIMESTAMPTZ` | `NULL` | Thời điểm hoàn tất hoặc thất bại cuối cùng. |

### 4.3. `app.analysis_traces`

Lưu lịch sử quyết định theo thứ tự thời gian phục vụ màn hình Trace và Evaluation Runner (`GET /api/v1/analyses/{id}/trace`).

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `trace_id` | `BIGSERIAL` | `PRIMARY KEY` | Khóa tăng dần hỗ trợ cursor pagination ổn định. |
| `analysis_id` | `UUID` | `NOT NULL REFERENCES app.analysis_sessions(analysis_id) ON DELETE CASCADE` | Phiên liên quan. |
| `step_index` | `INTEGER` | `NOT NULL CHECK (step_index >= 0)` | Thứ tự bước trong phiên. |
| `event_type` | `TEXT` | `NOT NULL` | Loại sự kiện trace (vd: `INTENT_PARSED`, `UTILITY_SCORED`, `GOAP_PLANNED`, `GOAP_REPLANNED`, `REPLAN_LIMIT_REACHED`, `TOOL_SELECTED`, `QUERY_DISPATCHED`, `QUERY_DEDUPLICATED`, `QUERY_RECEIVED`, `BUDGET_CHECK`, `EVIDENCE_VERIFIED`, `REPORT_SYNTHESIZED`, `ERROR`). |
| `payload` | `JSONB` | `NOT NULL` | Dữ liệu có cấu trúc (kế hoạch GOAP, điểm thành phần & lý do Utility AI, lý do replan, chi phí...). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm ghi trace (UTC). |

### 4.4. `app.outbox_events`

Triển khai mẫu **Transactional Outbox**: ghi trạng thái nghiệp vụ và bản ghi sự kiện chờ gửi trong **cùng một transaction PostgreSQL**, đảm bảo không mất sự kiện khi RabbitMQ tạm gián đoạn.

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `event_id` | `UUID` | `PRIMARY KEY DEFAULT gen_random_uuid()` | Dùng làm `message_id` trong envelope RabbitMQ. |
| `aggregate_type` | `TEXT` | `NOT NULL CHECK (aggregate_type IN ('analysis', 'query'))` | Loại đối tượng phát sinh sự kiện. |
| `aggregate_id` | `UUID` | `NOT NULL` | `analysis_id` hoặc `query_id`. |
| `event_type` | `TEXT` | `NOT NULL` | Tên sự kiện (`AnalysisRequested`, `QueryRequested`, `QueryCompleted`, `QueryFailed`, `AnalysisCompleted`, `AnalysisFailed`). |
| `routing_key` | `TEXT` | `NOT NULL` | Routing key đích trên RabbitMQ. |
| `schema_version` | `TEXT` | `NOT NULL DEFAULT '1.0'` | Phiên bản schema payload. |
| `payload` | `JSONB` | `NOT NULL` | Toàn bộ nội dung sự kiện. |
| `status` | `TEXT` | `NOT NULL CHECK (status IN ('PENDING', 'PUBLISHED', 'DEAD_LETTER')) DEFAULT 'PENDING'` | Trạng thái phát sự kiện. |
| `retry_count` | `INTEGER` | `NOT NULL DEFAULT 0 CHECK (retry_count >= 0)` | Số lần thử publish sang RabbitMQ. |
| `next_attempt_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm thử gửi kế tiếp (hỗ trợ backoff). |
| `published_at` | `TIMESTAMPTZ` | `NULL` | Thời điểm nhận publisher confirm từ RabbitMQ. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm tạo bản ghi. |

### 4.5. `app.processed_messages`

Đảm bảo **consumer idempotency** ở cả Agent Orchestrator và Query Worker khi RabbitMQ giao trùng message (at-least-once delivery).

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `consumer_name` | `TEXT` | `NOT NULL` | Tên consumer (vd: `orchestrator`, `query_worker`). |
| `message_id` | `UUID` | `NOT NULL` | ID message từ envelope RabbitMQ. |
| `processed_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm xử lý thành công. |
| *(Khóa chính)* | `PRIMARY KEY (consumer_name, message_id)` | — | Chèn trùng sẽ xung đột và bỏ qua an toàn. |

### 4.6. `app.idempotency_keys`

Hỗ trợ header `Idempotency-Key` cho `POST /api/v1/analyses` theo [đặc tả API](../system/api-endpoints.md).

| Cột | Kiểu dữ liệu | Ràng buộc | Ghi chú |
|---|---|---|---|
| `owner_id` | `TEXT` | `NOT NULL` | Người gọi API. |
| `idempotency_key` | `TEXT` | `NOT NULL` | Giá trị header `Idempotency-Key`. |
| `request_hash` | `CHAR(64)` | `NOT NULL` | SHA-256 nội dung request (`question` + `agent_version`). Trùng khóa nhưng khác hash → trả `409 Conflict`. |
| `analysis_id` | `UUID` | `NOT NULL REFERENCES app.analysis_sessions(analysis_id) ON DELETE CASCADE` | Phiên đã tạo từ yêu cầu gốc. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm tạo khóa. |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` | Hạn hiệu lực của khóa (mặc định 24 giờ). |
| *(Khóa chính)* | `PRIMARY KEY (owner_id, idempotency_key)` | — | Gắn khóa theo từng người gọi. |

---

## 5. Chiến lược Index

### 5.1. Index phục vụ truy vấn BI (`rpg.*`)

Thiết kế ưu tiên các truy vấn tổng hợp trên giao dịch `SUCCESS` và lọc theo `month`, `date`, `item_category`, `player_group`, `player_level`:

```sql
-- Transactions: partial composite indexes cho giao dịch SUCCESS
CREATE INDEX idx_tx_success_month_item
    ON rpg.transactions (month, item_id)
    INCLUDE (player_id, total_amount)
    WHERE status = 'SUCCESS';

CREATE INDEX idx_tx_success_month_player
    ON rpg.transactions (month, player_id)
    INCLUDE (total_amount)
    WHERE status = 'SUCCESS';

CREATE INDEX idx_tx_success_date
    ON rpg.transactions (tx_date)
    INCLUDE (player_id, item_id, total_amount)
    WHERE status = 'SUCCESS';

-- Sessions: composite indexes theo month và session_date
CREATE INDEX idx_sessions_month_player
    ON rpg.sessions (month, player_id)
    INCLUDE (duration_seconds);

CREATE INDEX idx_sessions_date
    ON rpg.sessions (session_date)
    INCLUDE (player_id, duration_seconds);

-- Dimension lookup indexes
CREATE INDEX idx_players_group_level ON rpg.players (player_group, player_level);
CREATE INDEX idx_items_category ON rpg.items (item_category);
```

### 5.2. Index phục vụ vận hành hệ thống (`app.*`)

```sql
-- Danh sách phiên theo owner_id (cursor pagination)
CREATE INDEX idx_analysis_sessions_owner_cursor
    ON app.analysis_sessions (owner_id, created_at DESC, analysis_id DESC);

-- Quét phiên PENDING/RUNNING quá hạn lease để phục hồi
CREATE INDEX idx_analysis_sessions_active_lease
    ON app.analysis_sessions (status, lease_expires_at)
    WHERE status IN ('PENDING', 'RUNNING');

-- Tra cứu truy vấn thuộc phiên và chống lặp truy vấn tương đương trong phiên
CREATE INDEX idx_analysis_queries_session
    ON app.analysis_queries (analysis_id, created_at);

CREATE INDEX idx_analysis_queries_dedup
    ON app.analysis_queries (analysis_id, query_hash)
    WHERE status = 'COMPLETED';

-- Phân trang trace theo phiên
CREATE INDEX idx_analysis_traces_session
    ON app.analysis_traces (analysis_id, trace_id);

-- Outbox relay chỉ quét bản ghi PENDING đến hạn gửi
CREATE INDEX idx_outbox_pending
    ON app.outbox_events (next_attempt_at, created_at)
    WHERE status = 'PENDING';

-- Dọn khóa idempotency hết hạn
CREATE INDEX idx_idempotency_expires
    ON app.idempotency_keys (expires_at);
```

---

## 6. Mô hình phân quyền Database (RBAC)

Phân tách 3 role PostgreSQL theo phạm vi quyền để giới hạn ảnh hưởng khi xảy ra lỗi truy vấn hoặc lỗi ứng dụng:

| Role | Phạm vi quyền | Thành phần sử dụng | Ràng buộc an toàn bổ sung |
|---|---|---|---|
| `migrator` | Chủ sở hữu (`OWNER`) schema `rpg` và `app`; quyền DDL (`CREATE`, `ALTER`, `DROP`) và seed dữ liệu `rpg`. | Alembic migrations, Synthetic Data Generator. | Không dùng trong tiến trình runtime API/Worker/Orchestrator. |
| `bi_readonly` | Chỉ `USAGE` trên schema `rpg` và `SELECT` trên 4 bảng `rpg.*`. **Không có quyền** trên schema `app`. | Semantic Layer (`QueryEngine`) trong Query Worker. | `ALTER ROLE bi_readonly SET default_transaction_read_only = on;` và `SET statement_timeout = '5s';`. |
| `app_readwrite` | `USAGE` + `SELECT, INSERT, UPDATE, DELETE` trên toàn bộ bảng/sequence trong schema `app`. Không có quyền ghi `rpg.*`, không có quyền DDL. | Analysis API, Agent Orchestrator, Query Worker (lưu kết quả & outbox), Outbox Relay. | Không thể chỉnh sửa dữ liệu nghiệp vụ RPG hay thay đổi cấu trúc bảng. |

```sql
-- Khung cấp quyền tham chiếu (chi tiết chạy trong init script / migration)
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA IF NOT EXISTS rpg AUTHORIZATION migrator;
CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION migrator;

-- Quyền cho bi_readonly
GRANT USAGE ON SCHEMA rpg TO bi_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA rpg TO bi_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA rpg
    GRANT SELECT ON TABLES TO bi_readonly;
ALTER ROLE bi_readonly SET default_transaction_read_only = on;
ALTER ROLE bi_readonly SET statement_timeout = '5s';

-- Quyền cho app_readwrite
GRANT USAGE ON SCHEMA app TO app_readwrite;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO app_readwrite;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO app_readwrite;
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA app
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_readwrite;
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA app
    GRANT USAGE, SELECT ON SEQUENCES TO app_readwrite;
```

---

## 7. Quy tắc đồng thời, lưu trữ & kiểm thử

1. **Chống cập nhật đè:**
   Mọi thay đổi trạng thái trên `app.analysis_sessions` phải thực hiện có điều kiện:
   ```sql
   UPDATE app.analysis_sessions
   SET status = :new_status, ..., state_version = state_version + 1, updated_at = NOW()
   WHERE analysis_id = :analysis_id
     AND state_version = :expected_version
     AND status NOT IN ('COMPLETED', 'PARTIAL', 'FAILED');
   ```
   Nếu `rowcount == 0`, bỏ qua hoặc đọc lại trạng thái mới nhất (ngăn ghi đè kết quả muộn lên phiên đã kết thúc).
2. **Chính sách lưu trữ:**
   - `app.analysis_sessions` (cascade sang `analysis_queries`, `analysis_traces`): lưu tối thiểu 30 ngày theo mục 10.2 của [phạm vi đề tài](../../project-scope.md).
   - `app.outbox_events` đã `PUBLISHED`, `app.processed_messages` và `app.idempotency_keys` quá hạn: dọn định kỳ bằng job bảo trì.
3. **Kiểm thử bắt buộc (`@pytest.mark.integration` & `@pytest.mark.security`):**
   - Chạy migration từ đầu (`alembic upgrade head`) và kiểm tra rollback (`downgrade`).
   - Nạp bộ dữ liệu mẫu `tests/fixtures/bi_sample.py` vào `rpg.*`, kiểm tra ràng buộc `CHECK` / `FK` (bao gồm từ chối `month` lệch `tx_date`/`session_date`, `duration_seconds <= 0` hoặc `> 86400`, và `player_group` ngoài danh sách cho phép).
   - Kiểm tra các bất biến dữ liệu trên bộ dữ liệu sinh bởi Synthetic Data Generator: `created_at`/`started_at >= players.created_at`, `total_amount = quantity * items.price`, tổng thời lượng chơi mỗi ngày `<= 86.400s`, phân phối Pareto theo `player_group` và kịch bản biến cố giữa các tháng.
   - Kiểm tra kết nối bằng `bi_readonly`: `SELECT` trên `rpg.*` thành công; `INSERT`/`UPDATE`/`DELETE` trên `rpg.*` và `SELECT` trên `app.analysis_sessions` bị PostgreSQL từ chối (`InsufficientPrivilege`).
   - Kiểm tra `EXPLAIN ANALYZE` trên bộ dữ liệu `benchmark` (100k tx / 200k sessions) xác nhận truy vấn dùng đúng index và không xuất hiện `Seq Scan` toàn bảng ngoài dự kiến.
