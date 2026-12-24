# Worklog & ADR — Agentic BI (GOAP & Utility AI)

> Ghi lại các quyết định kiến trúc quan trọng (ADR) và nhật ký công việc của dự án.

---

## Architecture Decision Records (ADR)

### [ADR-001] Semantic Layer là cổng truy vấn dữ liệu duy nhất
- **Context:** Cần đảm bảo độ chính xác số liệu BI (lọc `status = 'SUCCESS'`, tránh cộng trùng khi JOIN `transactions` và `sessions`, xử lý mẫu số `0`), ngăn SQL injection và đảm bảo so sánh công bằng giữa V1, V2, V3.
- **Options:**
  1. Cho LLM sinh trực tiếp SQL (Text-to-SQL) chạy vào PostgreSQL.
  2. Xây dựng Semantic Layer với danh mục tĩnh (5 Measure, 5 Dimension, 4 KPI), whitelist toán tử và sinh SQL tham số hóa 100%.
- **Decision:** Chọn phương án 2 — mọi truy vấn của V1/V2/V3 bắt buộc đi qua Semantic Layer theo [semantic-catalog.md](docs/specs/data-layer/semantic-catalog.md), thực thi bằng role `bi_readonly` trên schema `rpg`.
- **Consequences:** Loại bỏ rủi ro raw SQL / SQL injection / fan-out JOIN và giữ công thức KPI đồng nhất giữa 3 phiên bản Agent; đổi lại, các câu hỏi ngoài danh mục 5 Measure × 5 Dimension chưa được hỗ trợ tự do.

### [ADR-002] Bọc điều phối truy vấn sau interface `QueryDispatcher`
- **Context:** Hệ thống vận hành bất đồng bộ qua RabbitMQ, nhưng unit test cần chạy cực nhanh (vài mili-giây) mà không phụ thuộc broker bên ngoài.
- **Options:**
  1. Gọi thẳng thư viện RabbitMQ trong Orchestrator và mock sâu ở tầng socket/channel.
  2. Tách interface `QueryDispatcher` với 2 implementation: `DirectDispatcher` (in-memory) và `RabbitMQDispatcher` (runtime/integration).
- **Decision:** Chọn phương án 2 — giữ chung hợp đồng `EventEnvelope` và 6 Payload Schema ở [messaging-contract.md](docs/specs/agent/messaging-contract.md) cho cả hai implementation.
- **Consequences:** Unit test chạy nhanh, ổn định trên mọi máy và CI; integration/failure test vẫn kiểm chứng đầy đủ RabbitMQ thật mà không phải sửa code Orchestrator.

### [ADR-003] Transactional Outbox + Optimistic Locking + Consumer Idempotency
- **Context:** Giao tiếp bất đồng bộ giữa Analysis API, Orchestrator, Query Worker và RabbitMQ dễ gặp lỗi dual-write (ghi DB xong thì rớt broker), giao trùng message (at-least-once) và kết quả đến muộn ghi đè trạng thái phiên đã đóng.
- **Options:**
  1. Publish trực tiếp sang RabbitMQ sau khi commit DB và dùng `auto_ack = True`.
  2. Ghi sự kiện vào bảng `app.outbox_events` trong cùng transaction PostgreSQL, phát qua Outbox Relay với Publisher Confirms, bật Manual ACK, kiểm tra trùng qua `app.processed_messages` và cập nhật phiên bằng `state_version` (optimistic locking).
- **Decision:** Chọn phương án 2 theo [database-schema.md](docs/specs/data-layer/database-schema.md) và [messaging-contract.md](docs/specs/agent/messaging-contract.md).
- **Consequences:** Đảm bảo không mất sự kiện khi broker gián đoạn, không xử lý lặp truy vấn và không ghi đè kết quả muộn; đổi lại tăng thêm một bảng outbox và tiến trình relay nhẹ.

### [ADR-004] Tách tầng Parameterized GOAP (V2) và Utility AI (V3)
- **Context:** Mục tiêu nghiên cứu là đo định lượng tác động của GOAP và Utility AI so với LLM thuần (V1) trên cùng hạ tầng, dữ liệu và ngân sách. GOAP mệnh đề thuần (chỉ cờ boolean) không xử lý được truy vấn phụ thuộc thực thể trung gian như "nhóm vật phẩm đứng đầu tháng 11".
- **Options:**
  1. Dùng GOAP mệnh đề đơn giản hoặc gộp toàn bộ quyết định vào prompt LLM.
  2. Thiết kế Parameterized GOAP (`WorldState` tách `facts`/`budget`/`artifacts`, Forward A\* tất định, Replanning) cho V2, và bổ sung tầng `UtilityScorer` (lọc khả thi cứng + 4 tiêu chí chuẩn hóa `[0, 1]`) đứng trước GOAP cho V3.
- **Decision:** Chọn phương án 2 theo [goap-utility-design.md](docs/specs/agent/goap-utility-design.md), ghi đầy đủ trace `GOAP_PLANNED`/`GOAP_REPLANNED`/`UTILITY_SCORED` vào `app.analysis_traces`.
- **Consequences:** Ranh giới thực nghiệm V1/V2/V3 rõ ràng, có thể giải thích và kiểm thử tất định; chi phí Action và trọng số Utility AI cần tinh chỉnh trên Dev Set trước khi đóng băng cho Final Test Set.

### [ADR-005] Mock LLM trên CI và Trần chi phí LLM (Spend Cap)
- **Context:** Ngân sách LLM cho toàn dự án bị giới hạn (100 USD: 20 USD thử nghiệm + 80 USD thực nghiệm chính thức); chạy LLM thật trên mỗi push/PR hoặc load test sẽ nhanh chóng cạn ngân sách và làm CI không ổn định (flaky).
- **Options:**
  1. Chạy LLM thật trực tiếp trong GitHub Actions CI và load test.
  2. Chạy Deterministic `MockLLMAdapter` cho toàn bộ CI (`pytest -m "not live_llm"`) và load test; chỉ dùng LLM thật trong workflow thủ công/Staging và đợt Evaluation chính thức, kèm cảnh báo ở 80% và hard-stop khi chạm trần (`LLM_COST_CAP_EXCEEDED`).
- **Decision:** Chọn phương án 2.
- **Consequences:** CI chạy miễn phí, nhanh, tái lập 100% và an toàn ngân sách; vẫn đảm bảo đo chất lượng thực tế trên Final Test Set bằng LLM thật.

---

## Nhật ký công việc (Worklog)

### 2026-12-24

| Task | Status | Output |
|---|---|---|
| Mở rộng bộ dữ liệu mẫu BI (4 bảng RPG, 5 Measure × 5 Dimension × 4 KPI, chia 0, bẫy fan-out JOIN) + 9 unit test | ✅ Done | `tests/fixtures/bi_sample.py`, `tests/unit/test_bi_fixture.py` |
| Đặc tả Database Schema PostgreSQL (`rpg`/`app`, ERD, index, RBAC 3 role) | ✅ Done | `docs/specs/data-layer/database-schema.md` |
| Đặc tả Semantic Layer Catalog (SQL mapping, ma trận chống cộng trùng, whitelist filter, KPI status) | ✅ Done | `docs/specs/data-layer/semantic-catalog.md` |
| Đặc tả Hợp đồng Messaging & Outbox (6 event JSON schema, Envelope, RabbitMQ Topology, Retry/DLQ, Idempotency) | ✅ Done | `docs/specs/agent/messaging-contract.md` |
| Đặc tả Thuật toán GOAP & Utility AI (Parameterized Actions, Forward A\*, Replanning, UtilityScore) | ✅ Done | `docs/specs/agent/goap-utility-design.md` |
| Đặc tả Bảng mã lỗi chuẩn (`RETRYABLE` vs `NON_RETRYABLE`, HTTP mapping, redaction) | ✅ Done | `docs/specs/system/error-codes.md` |
| Ghi nhận 5 ADR nền tảng (`ADR-001`..`ADR-005`) | ✅ Done | `WORKLOG.md` |

**Tổng kết:** Hoàn tất toàn bộ bộ hợp đồng thiết kế nền tảng (Pre-Code Contracts), sẵn sàng chuyển sang thiết kế Test Plan, Guardrails, Evaluation và Benchmark.
