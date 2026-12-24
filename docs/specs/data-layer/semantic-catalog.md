# Đặc tả Semantic Layer Catalog

## 1. Phạm vi và nguyên tắc thiết kế

Semantic Layer là **cổng truy vấn dữ liệu duy nhất** cho cả ba phiên bản Agent (V1, V2, V3), hoạt động bên trong Query Worker và truy vấn trực tiếp trên schema `rpg` của PostgreSQL theo [đặc tả Database Schema](database-schema.md).

Các nguyên tắc bắt buộc:
- **Từ chối SQL tùy ý:** LLM và Agent chỉ được gửi cấu trúc `SemanticQuery` (JSON); mọi yêu cầu chứa raw SQL bị từ chối ngay tại `QueryValidator`.
- **Whitelist tuyệt đối:** Mọi tên Measure, Dimension, KPI, toán tử lọc và cột `order_by` phải nằm trong danh mục tĩnh dưới đây. Không bao giờ nội suy chuỗi từ input người dùng/LLM vào tên cột hay tên bảng SQL.
- **100% SQL tham số hóa:** Mọi giá trị trong mệnh đề `WHERE` được truyền qua bind parameters (`$1`, `$2`, ...).
- **Chống cộng trùng khi JOIN (Anti-Fanout):** Một truy vấn chỉ được chạy trên **một bảng Fact duy nhất** (`rpg.transactions` hoặc `rpg.sessions`), chỉ JOIN theo quan hệ many-to-one sang bảng Dimension (`rpg.players`, `rpg.items`).
- **Quyền đọc tối thiểu:** Mọi truy vấn chạy bằng role `bi_readonly` với `default_transaction_read_only = on` và `statement_timeout = 5s`.

---

## 2. Danh mục 5 Measure

| Tên Measure | Bảng Fact | Biểu thức SQL chuẩn | Điều kiện bắt buộc | Kiểu trả về | Mô tả |
|---|---|---|---|---|---|
| `total_revenue` | `rpg.transactions` (`t`) | `COALESCE(SUM(t.total_amount), 0)` | `t.status = 'SUCCESS'` | `NUMERIC(14, 2)` | Tổng doanh thu từ giao dịch thành công. |
| `buyer_count` | `rpg.transactions` (`t`) | `COUNT(DISTINCT t.player_id)` | `t.status = 'SUCCESS'` | `INTEGER` | Số người chơi duy nhất có giao dịch thành công. |
| `transaction_count` | `rpg.transactions` (`t`) | `COUNT(t.transaction_id)` | `t.status = 'SUCCESS'` | `INTEGER` | Số lượng giao dịch thành công. |
| `total_playtime` | `rpg.sessions` (`s`) | `COALESCE(SUM(s.duration_seconds), 0)` | *(không)* | `BIGINT` | Tổng thời gian chơi (đơn vị: giây). |
| `session_count` | `rpg.sessions` (`s`) | `COUNT(s.session_id)` | *(không)* | `INTEGER` | Tổng số phiên chơi game. |

> **Quy ước bắt buộc cho fact `transactions`:** `SQLGenerator` **luôn tự động chèn** điều kiện `t.status = 'SUCCESS'` cho mọi truy vấn trên `rpg.transactions`, bất kể bộ lọc đầu vào có nhắc đến `status` hay không. Cột `status` không được mở ra để LLM tự thay đổi.

---

## 3. Danh mục 5 Dimension

| Tên Dimension | Ánh xạ SQL (`transactions`) | Ánh xạ SQL (`sessions`) | Bảng JOIN (many-to-one) | Kiểu dữ liệu | Định dạng / Ràng buộc |
|---|---|---|---|---|---|
| `date` | `t.tx_date` | `s.session_date` | *(không cần JOIN)* | `DATE` | ISO `YYYY-MM-DD`. |
| `month` | `t.month` | `s.month` | *(không cần JOIN)* | `TEXT` | `YYYY-MM` (`^[0-9]{4}-[0-9]{2}$`). |
| `item_category` | `i.item_category` | ❌ *(không hỗ trợ)* | `INNER JOIN rpg.items i ON i.item_id = t.item_id` | `TEXT` | Chuỗi tên nhóm vật phẩm (vd: `Weapon`, `Armor`, `Consumable`). |
| `player_group` | `p.player_group` | `p.player_group` | `INNER JOIN rpg.players p ON p.player_id = <fact>.player_id` | `TEXT` | Chuỗi nhóm người chơi (vd: `whale`, `casual`, `new`). |
| `player_level` | `p.player_level` | `p.player_level` | `INNER JOIN rpg.players p ON p.player_id = <fact>.player_id` | `INTEGER` | Số nguyên dương (`>= 1`). |

---

## 4. Danh mục 4 KPI và quy tắc chia 0 / thiếu kỳ trước

Các KPI được tính an toàn (tại SQL với `NULLIF` hoặc tại `ResultFormatter` trên các Measure thành phần) và **bắt buộc** trả kèm mã trạng thái `kpi_status` để Agent/Report Builder giải thích rõ khi không xác định.

| Tên KPI | Fact nguồn | Công thức | Điều kiện không xác định | Giá trị trả về & `kpi_status` |
|---|---|---|---|---|
| `revenue_per_buyer` | `transactions` | `total_revenue / buyer_count` | `buyer_count = 0` | `value: null`, `status: "UNDEFINED_ZERO_DENOMINATOR"` |
| `average_transaction_value` | `transactions` | `total_revenue / transaction_count` | `transaction_count = 0` | `value: null`, `status: "UNDEFINED_ZERO_DENOMINATOR"` |
| `average_session_duration` | `sessions` | `total_playtime / session_count` | `session_count = 0` | `value: null`, `status: "UNDEFINED_ZERO_DENOMINATOR"` (đơn vị giây) |
| `revenue_growth` | `transactions` | `(curr_revenue - prev_revenue) / prev_revenue` | `prev_revenue = 0` hoặc thiếu dữ liệu kỳ trước | `value: null`, `status: "UNDEFINED_ZERO_PRIOR_PERIOD"` hoặc `"UNDEFINED_MISSING_PRIOR_PERIOD"` |

### Quy ước tính `revenue_growth`
- Semantic Layer sở hữu đầy đủ cả **4 KPI**, trong đó `revenue_growth` là KPI so sánh giữa 2 kỳ (`current` và `prior`) trên cùng tập bộ lọc chiều (ví dụ cùng `item_category` hoặc toàn hệ thống), hỗ trợ 2 cách thực thi dùng chung một công thức `KPICalculator`:
  1. **Trong một `SemanticQuery` đơn:** truyền trường tùy chọn `period_comparison` (`{"dimension": "month" | "date", "current": "2025-11", "prior": "2025-10"}`) khi cả 2 kỳ đã biết trước (phù hợp câu so sánh thời gian trực tiếp).
  2. **Đa bước qua `ComputeDerivedKPI`:** khi kỳ trước phụ thuộc thực thể trung gian từ truy vấn đầu (vd tìm nhóm đứng đầu tháng 11 rồi mới truy vấn tháng 10 của nhóm đó), Orchestrator gọi hàm chuẩn hóa `KPICalculator.revenue_growth(curr_revenue, prior_revenue)` dùng chung từ Semantic Layer.
- Khi tính thành công: trả tỷ lệ thập phân (`status: "OK"`, ví dụ `0.25` tương đương `+25%`, `-1.0` tương đương `-100%`), giữ độ chính xác tối thiểu 4 chữ số thập phân.
- `ResultFormatter` luôn đính kèm `curr_revenue` và `prev_revenue` trong metadata/row để `EvidenceVerifier` đối chiếu được đầy đủ tử số và mẫu số.

---

## 5. Ma trận tương thích & Luật chống cộng trùng (Anti-Fanout)

### 5.1. Ma trận tương thích Measure / KPI × Dimension

| Measure / KPI | Fact | `date` | `month` | `item_category` | `player_group` | `player_level` |
|---|---|:---:|:---:|:---:|:---:|:---:|
| `total_revenue` | `transactions` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `buyer_count` | `transactions` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `transaction_count` | `transactions` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `revenue_per_buyer` | `transactions` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `average_transaction_value` | `transactions` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `revenue_growth` | `transactions` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `total_playtime` | `sessions` | ✅ | ✅ | ❌ | ✅ | ✅ |
| `session_count` | `sessions` | ✅ | ✅ | ❌ | ✅ | ✅ |
| `average_session_duration` | `sessions` | ✅ | ✅ | ❌ | ✅ | ✅ |

### 5.2. Ba quy tắc chống cộng trùng bắt buộc

1. **Single-Fact-Per-Query:** Một `SemanticQuery` **không được** chứa đồng thời Measure/KPI thuộc `transactions` và Measure/KPI thuộc `sessions`. Nếu vi phạm, `QueryValidator` từ chối ngay với mã lỗi không retry (`INCOMPATIBLE_FACT_TABLES`). Khi câu hỏi cần cả doanh thu và thời gian chơi, Agent phải gửi 2 `SemanticQuery` độc lập rồi tổng hợp từ bằng chứng.
2. **Dimension thuộc đúng Fact:** Mọi Dimension xuất hiện trong `dimensions`, `filters` hoặc `order_by` đều phải hợp lệ với Fact của truy vấn. Cụ thể, dùng `item_category` với fact `sessions` bị từ chối ngay (`INCOMPATIBLE_DIMENSION`).
3. **Chỉ JOIN Many-to-One theo khóa chính:** `SQLGenerator` chỉ sinh `INNER JOIN` từ Fact sang khóa chính của `rpg.players(player_id)` hoặc `rpg.items(item_id)` khi có Dimension tương ứng trong `dimensions`, `filters` hoặc `order_by`. Không bao giờ JOIN Fact với Fact.

---

## 6. Hợp đồng `SemanticQuery`, Whitelist Filter & Giới hạn

### 6.1. Cấu trúc đầu vào `SemanticQuery`

```json
{
  "measures": ["total_revenue", "buyer_count"],
  "kpis": ["revenue_per_buyer"],
  "dimensions": ["item_category"],
  "filters": [
    {"field": "month", "op": "=", "value": "2025-11"},
    {"field": "player_group", "op": "IN", "value": ["whale", "casual"]}
  ],
  "period_comparison": null,
  "order_by": [
    {"field": "total_revenue", "direction": "DESC"}
  ],
  "limit": 100
}
```

Yêu cầu tối thiểu:
- Phải có ít nhất 1 phần tử trong `measures` hoặc `kpis`.
- Nếu `kpis` chứa `"revenue_growth"`, bắt buộc truyền `period_comparison` dạng `{"dimension": "month" | "date", "current": "<kỳ hiện tại>", "prior": "<kỳ trước>"}` (và không đặt bộ lọc trùng mâu thuẫn trên cùng `dimension` đó). Nếu thiếu `period_comparison`, `QueryValidator` từ chối với `INVALID_FILTER_VALUE`.
- Trường trong `order_by` chỉ được trỏ tới tên đã khai báo trong `measures`, `kpis` hoặc `dimensions` của chính truy vấn đó; `direction` chỉ nhận `"ASC"` hoặc `"DESC"`.

### 6.2. Whitelist toán tử lọc (Filter Operators)

| Toán tử (`op`) | Kiểu `value` hợp lệ | Áp dụng cho Dimension | SQL tham số hóa sinh ra |
|---|---|---|---|
| `=` | Giá trị đơn đúng kiểu | Tất cả 5 Dimension | `<col> = $1` |
| `!=` | Giá trị đơn đúng kiểu | Tất cả 5 Dimension | `<col> != $1` |
| `IN` | Mảng giá trị (1..50 phần tử, cùng kiểu) | Tất cả 5 Dimension | `<col> = ANY($1)` |
| `BETWEEN` | Mảng đúng 2 phần tử `[low, high]` (`low <= high`) | `date`, `month`, `player_level` | `<col> BETWEEN $1 AND $2` |
| `>=` | Giá trị đơn đúng kiểu | `date`, `month`, `player_level` | `<col> >= $1` |
| `<=` | Giá trị đơn đúng kiểu | `date`, `month`, `player_level` | `<col> <= $1` |

Mọi toán tử ngoài danh sách trên (`LIKE`, `ILIKE`, `REGEX`, `IS`, biểu thức SQL...) bị `QueryValidator` từ chối ngay (`INVALID_FILTER_OPERATOR`).

### 6.3. Giới hạn truy vấn phía server

| Tham số giới hạn | Giá trị khởi đầu | Hành vi khi vi phạm |
|---|---|---|
| `default_limit` | `100` dòng | Tự động áp dụng nếu request không truyền `limit`. |
| `max_limit` | `500` dòng | Từ chối ngay (`LIMIT_EXCEEDED`). |
| `max_date_range_days` | `366` ngày (tối đa 12 tháng) | Từ chối ngay (`DATE_RANGE_EXCEEDED`). |
| `max_dimensions` | `3` chiều / truy vấn | Từ chối ngay (`TOO_MANY_DIMENSIONS`). |
| `max_filters` | `10` bộ lọc / truy vấn | Từ chối ngay (`TOO_MANY_FILTERS`). |
| `max_in_values` | `50` giá trị / bộ lọc `IN` | Từ chối ngay (`FILTER_VALUE_TOO_LARGE`). |
| `max_metrics` | `5` (tổng `measures` + `kpis`) | Từ chối ngay (`TOO_MANY_METRICS`). |
| `statement_timeout` | `5000` ms (5 giây) | PostgreSQL hủy truy vấn; Worker phân loại lỗi tạm thời (`QUERY_TIMEOUT`, có thể retry trong ngân sách). |

---

## 7. Chuẩn hóa kết quả (`QueryResult`) & Phân biệt Rỗng vs Lỗi

Mọi truy vấn thành công được `ResultFormatter` chuẩn hóa theo cấu trúc thống nhất:

```json
{
  "query_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "COMPLETED",
  "rows": [
    {
      "item_category": "Weapon",
      "total_revenue": 300.0,
      "buyer_count": 1,
      "revenue_per_buyer": 300.0
    }
  ],
  "metadata": {
    "fact_table": "transactions",
    "row_count": 1,
    "is_empty": false,
    "truncated": false,
    "limit_applied": 100,
    "filters_applied": [
      {"field": "month", "op": "=", "value": "2025-11"}
    ],
    "kpi_statuses": {
      "revenue_per_buyer": "OK"
    },
    "execution_ms": 14
  }
}
```

Quy tắc phân biệt bắt buộc:
- **Kết quả rỗng hợp lệ:** Khi bộ lọc không khớp bản ghi nào (ví dụ truy vấn tháng `2025-09` chưa có dữ liệu), trả `status: "COMPLETED"`, `rows: []`, `metadata.row_count: 0`, `metadata.is_empty: true`. Đây **không phải** `QueryFailed`.
- **Lỗi validation / quyền / cấu trúc:** Trả `QueryFailed` với mã lỗi không retry (ví dụ `UNKNOWN_MEASURE`, `INCOMPATIBLE_FACT_TABLES`, `INVALID_FILTER_OPERATOR`, `LIMIT_EXCEEDED`).
- **Lỗi hạ tầng tạm thời:** Mất kết nối hoặc `statement_timeout` trả mã lỗi có thể retry (`QUERY_TIMEOUT`, `DB_CONNECTION_ERROR`).

---

## 8. Kiểm thử bắt buộc

- **`@pytest.mark.unit`:**
  - `QueryValidator` chấp nhận mọi tổ hợp hợp lệ trong ma trận và từ chối mọi tên Measure/Dimension/KPI/toán tử ngoài whitelist, trộn 2 fact (`transactions` + `sessions`), `item_category` trên `sessions`, vượt `max_limit`/`max_date_range_days`.
  - `SQLGenerator` sinh đúng SQL tham số hóa (không chứa giá trị filter dạng chuỗi nối trực tiếp), luôn có `t.status = 'SUCCESS'` cho `transactions`, chỉ JOIN bảng Dimension khi cần.
- **`@pytest.mark.integration`:**
  - Nạp `tests/fixtures/bi_sample.py` vào PostgreSQL thật và đối chiếu **100% khớp** với toàn bộ `EXPECTED_NOV_2025*` và `EXPECTED_REVENUE_GROWTH`, gồm ca giao dịch `FAILED`, tháng `2025-10` doanh thu = 0, kết quả rỗng và KPI chia 0 trả đúng `kpi_status`.
- **`@pytest.mark.security`:**
  - Thử các payload SQL injection (`' OR '1'='1`, `; DROP TABLE rpg.transactions; --`, comment `--`, `UNION SELECT`) trong mọi trường `value`, `field`, `order_by` → bị chặn hoặc bind an toàn như chuỗi literal, không ảnh hưởng dữ liệu.
  - Thử truy cập bằng role `bi_readonly` vào `app.analysis_sessions` hoặc chạy câu lệnh ghi → bị PostgreSQL từ chối.
