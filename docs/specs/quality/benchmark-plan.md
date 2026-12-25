# Đặc tả Benchmark & Load Test Plan

## 1. Phạm vi và mục tiêu

Tài liệu này định nghĩa đặc tả Synthetic RPG Data Generator, SQL Index Benchmark, 3 kịch bản Load Test và kịch bản mở rộng ngang Query Worker, đồng bộ với mục 10 của [phạm vi đề tài](../../project-scope.md), [Database Schema](../data-layer/database-schema.md) và [Kế hoạch Kiểm thử](test-plan.md).

Nguyên tắc thực hiện:
- **Đo ngưỡng thực tế:** Mục tiêu của Load Test là đo ngưỡng chịu tải tối đa trên hạ tầng triển khai, kiểm tra cơ chế xử lý quá tải có kiểm soát (backpressure, rate limit, queue) và đánh giá khả năng mở rộng ngang của Query Worker.
- **Không dùng LLM thật trong Load Test:** Toàn bộ kịch bản Load Test và Scaling chạy bằng `MockLLMAdapter` (cấu hình độ trễ giả lập có kiểm soát) để giữ chi phí LLM ở mức 0 USD.
- **Khả năng tái lập:** Dữ liệu benchmark được sinh bằng `seed` cố định (mặc định `seed = 42`), kèm cấu hình phần cứng (vCPU, RAM, số replica) trong mỗi báo cáo đo.

---

## 2. Đặc tả Synthetic RPG Data Generator

Script generator nạp dữ liệu vào schema `rpg` bằng tài khoản `migrator` (dùng bulk `COPY` / batch insert) và hỗ trợ 3 profile:

| Profile | `players` | `items` | `transactions` | `sessions` | Khoảng thời gian | Mục đích sử dụng |
|---|---:|---:|---:|---:|---|---|
| `mini` | `3` | `4` | `7` | `4` | `2025-10` – `2025-12` | Unit & Integration test khớp 100% `tests/fixtures/bi_sample.py`. |
| `dev` | `500` | `50` | `5.000` | `10.000` | `2025-07` – `2025-12` | Phát triển local, E2E nhanh và thử nghiệm Dev Set. |
| `benchmark` | `10.000` | `150` | `100.000` | `200.000` | `2025-07` – `2025-12` | SQL Index Benchmark, Evaluation Final Test Set và Load Test. |

### 2.1. Phân phối dữ liệu chuẩn (Profile `dev` & `benchmark`)
- `rpg.players`:
  - `player_group`: `whale` (`5%`, level `40–60`, đóng góp ~45% tổng doanh thu), `casual` (`35%`, level `15–39`), `new` (`60%`, level `1–14`, ~70% không có giao dịch `SUCCESS` để kiểm thử tách biệt người chơi và người mua).
- `rpg.items`:
  - 5 nhóm `item_category`: `Weapon`, `Armor`, `Consumable`, `Cosmetic`, `Mount`, đơn giá phân bố theo nhóm (`50` – `2.000` đơn vị tiền game).
- `rpg.transactions`:
  - Tỷ lệ `status = 'FAILED'` khoảng `8%–10%` rải đều các tháng để kiểm tra điều kiện lọc `t.status = 'SUCCESS'`.
- Kịch bản cạnh biên cài sẵn cho Evaluation:
  1. **Thiếu dữ liệu và mẫu số 0 (Nhóm G5):** Tháng `2025-06` không có bản ghi (`is_empty = true`); nhóm `Mount` trong tháng `2025-07` chỉ có giao dịch `FAILED` (`total_revenue = 0.0`, dùng để kiểm thử `UNDEFINED_ZERO_PRIOR_PERIOD`).
  2. **Suy giảm doanh thu tháng `2025-11` (Nhóm G7):** Tổng doanh thu tháng `2025-11` giảm khoảng `22%` so với tháng `2025-10`, trong đó trên `80%` mức giảm đến từ 2 nguyên nhân định lượng:
     - Nhóm vật phẩm `Weapon` giảm khoảng `45%` doanh thu do số lượng giao dịch giảm.
     - Nhóm người chơi `whale` giảm `buyer_count` và tổng chi tiêu trong tháng 11, trong khi `total_playtime` của nhóm `casual` giữ mức ổn định.
     - Kịch bản này dùng để đánh giá khả năng ưu tiên chiều `item_category` và `player_group` của V3 trong giới hạn 2–3 truy vấn.

---

## 3. Kịch bản SQL Index Benchmark, Load Test & Horizontal Scaling

### 3.1. B0 — SQL Index Benchmark (`EXPLAIN ANALYZE`, mark `@pytest.mark.slow`)
Chạy trên profile `benchmark` (`100k` transactions / `200k` sessions) bằng role `bi_readonly` với 6 truy vấn Semantic Layer tiêu biểu:
1. Tổng doanh thu & buyer theo `item_category` trong `1` tháng (`2025-11`).
2. Doanh thu theo `player_group` và `month` trong `6` tháng.
3. Doanh thu theo `date` trong `1` tháng (`2025-11`).
4. Doanh thu lọc `player_level >= 40` nhóm theo `item_category`.
5. `total_playtime` và `session_count` theo `player_group` trong `1` tháng (`2025-11`).
6. So sánh doanh thu 2 tháng liên tiếp (`2025-11` vs `2025-10`) theo `item_category`.

**Tiêu chí đạt B0:** Truy vấn sử dụng đúng các partial/composite index đã khai báo trong [database-schema.md](../data-layer/database-schema.md), không xuất hiện `Seq Scan` toàn bảng ngoài dự kiến trên `rpg.transactions`/`rpg.sessions`, độ trễ SQL p95 `< 300 ms` (dưới ngưỡng `statement_timeout = 5000 ms`).

### 3.2. Ba kịch bản Load Test (dùng `MockLLMAdapter`)

Tỷ lệ trộn câu hỏi mặc định cho L1/L2/L3: 60% câu 1 bước (`G1`) và 40% câu nhiều bước (`G2`/`G3`), dùng công cụ tạo tải chuẩn (`Locust` hoặc `k6`).

| Mã | Kịch bản | Mức tải & Thời lượng | Mục tiêu kiểm chứng |
|---|---|---|---|
| **L1** | Tải ổn định (`Steady Load`) | `10 req/s` liên tục trong `10 phút` (mô phỏng 3.000 phiên hoạt động với trung bình 1 câu/người/5 phút) | Đo p95 thực tế so với mục tiêu (`≤ 30s` 1 bước, `≤ 60s` nhiều bước), tỷ lệ lỗi `< 1%`, độ sâu queue không tăng tích lũy. |
| **L2** | Tải đột biến (`Spike Load`) | Tăng từ `10 req/s` lên `30 req/s` trong `5 phút`, sau đó hạ lại `10 req/s` trong `5 phút` | Đo backlog RabbitMQ tối đa, thời gian xả hàng đợi sau đỉnh tải, tỷ lệ `PARTIAL` và `429 RATE_LIMIT_EXCEEDED`. |
| **L3** | Gửi dồn (`Burst Test`) | Bắn dồn `300` → `3.000` yêu cầu trong cửa sổ ngắn (`10–30 giây`) | Xác nhận hệ thống không xảy ra OOM hay cạn DB connection pool, trả mã từ chối quá tải (`429`/`503`), không mất bản ghi outbox và phục hồi sau đợt tải. |

### 3.3. S1 — Kịch bản mở rộng ngang Query Worker (`1 → 2 → 4` replicas)
- Giữ cố định tải đầu vào (ví dụ `20 req/s` trong `5 phút`), giữ nguyên API, PostgreSQL và RabbitMQ.
- Chạy lần lượt 3 cấu hình: `1 replica`, `2 replicas` và `4 replicas` của `Query Worker` (cùng bind vào `q.query_worker.requests`, `prefetch = 5`).
- **Tiêu chí đánh giá:** Throughput truy vấn (queries/s) tăng theo số replica, độ sâu hàng đợi `q.query_worker.requests` và thời gian chờ trong queue giảm, đồng thời ghi nhận điểm nghẽn tại DB connection pool (nếu có) để xác định giới hạn mở rộng thực tế.

---

## 4. Danh sách chỉ số thu thập & Lưu trữ kết quả

### 4.1. Bốn nhóm chỉ số thu thập

| Nhóm | Chỉ số thu thập | Công cụ / Nguồn đo |
|---|---|---|
| Ứng dụng & SLO | `p50`, `p95`, `p99` end-to-end latency (tách riêng 1 bước & nhiều bước); throughput (`req/s`); `error_rate` (tách riêng `429`, `5xx`, `SESSION_TIMEOUT`); tỷ lệ `COMPLETED` / `PARTIAL` / `FAILED`. | Load generator (`Locust`/`k6`) + `app.analysis_sessions`. |
| Messaging & Outbox | Độ sâu queue tối đa & trung bình (`q.orchestrator.events`, `q.query_worker.requests`), số message rơi `q.bi.dlq`, độ trễ Outbox Relay (`published_at - created_at`). | RabbitMQ metrics + `app.outbox_events`. |
| PostgreSQL | Thời gian thực thi SQL (`p50`/`p95`), số kết nối đang hoạt động (`pg_stat_activity`), tỷ lệ sử dụng connection pool, số lần chạm `statement_timeout`. | PostgreSQL `pg_stat_*` + `QueryResult.metadata.execution_ms`. |
| Tài nguyên hạ tầng | `CPU %`, `RAM (MB / %)` và I/O của từng container (API, Orchestrator, Query Worker, PostgreSQL, RabbitMQ). | `docker stats` / Prometheus metrics. |

### 4.2. Quy ước lưu kết quả Benchmark
Mỗi đợt chạy xuất vào `eval/results/benchmark/<run_id>/`:
- `environment.json`: thông số phần cứng (CPU, RAM, OS), phiên bản git commit, `db_seed`, profile dữ liệu và số replica từng dịch vụ.
- `sql_benchmark.json`: kết quả `EXPLAIN ANALYZE` và thời gian thực thi của 6 truy vấn B0.
- `load_summary.csv` & `scaling_comparison.csv`: bảng tổng hợp chỉ số cho L1, L2, L3 và S1 (`1 / 2 / 4` replicas) kèm kết luận ngưỡng chịu tải thực tế trên hạ tầng đo.
