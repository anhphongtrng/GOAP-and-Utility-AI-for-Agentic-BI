# PROJECT_CONTEXT.md (C5)

> Inspire team 001 (Memio) — Quick Rehydrate + Current Invariants.
> Đây là file agent đọc ĐẦU TIÊN khi resume session. Giữ < 60 giây để đọc.

## 0. Quick Rehydrate (≤ 60s)

- **Project**: **Agentic BI** — Hệ thống Agentic BI theo kiến trúc Event-driven ứng dụng GOAP và Utility AI để tự động truy vấn và phân tích dữ liệu đa chiều (dữ liệu game RPG giả lập).
- **Stack**: Python 3.11 / FastAPI / PostgreSQL / RabbitMQ / Semantic Layer (Python) / LLM + GOAP + Utility AI / React / Docker Compose.
- **Dev**: `uvicorn src.main:app --reload` (backend), `docker compose up -d` (hạ tầng).
- **Test**: `make test` (dùng Mock LLM, không cần API key thật). **Eval**: `python eval/run_eval.py`.
- **Env**: copy `.env.example` → `.env`. CI chạy bằng `OPENAI_API_KEY=test-key` (Mock LLM); chỉ dùng API key thật qua GitHub Secrets cho workflow thủ công/Staging hoặc Evaluation chính thức.

## 0.1 Current Invariants (để không drift)

- **Source of truth kỹ thuật**: code trong `src/`. File `.md` chỉ tóm tắt — khi mâu thuẫn,
  **CODE WINS**.
- **Chiến lược chuyển đổi từ AI20K Template**: Dự án khởi tạo từ AI20K Agent Template (`src/agents/`). Các module mới của Agentic BI (`database/`, `semantic_layer/`, `messaging/`, `workers/`, `goap/`, `utility/`) được xây dựng song song theo kiến trúc mới trong `docs/architecture.md`; code mẫu cũ sẽ được dọn bỏ dần ở Giai đoạn 5–6 để giữ CI luôn xanh.
- **Truy vấn dữ liệu**: Semantic Layer là phương thức truy vấn duy nhất của cả V1/V2/V3; từ chối SQL tùy ý từ LLM.
- **Query Dispatch**: Bọc sau interface `QueryDispatcher` (`DirectDispatcher` cho unit test nhanh, `RabbitMQDispatcher` cho runtime/integration).
- **GOAP & Utility AI**: GOAP dùng Parameterized Actions; Utility AI chấm điểm hướng phân tích trước khi chuyển thành Goal cho GOAP.

## 0.2 Known Ambiguities / Mismatches (inspire team 011)

Liệt kê chỗ doc-vs-code lệch để agent không tin doc stale:
- `src/agents/graph.py` và các node trong `src/agents/nodes/` hiện là code mẫu LangGraph của AI20K template, chưa phản ánh kiến trúc Agentic BI (V1/V2/V3, RabbitMQ, Semantic Layer) trong `docs/architecture.md`. Sẽ thay thế và xóa dần từ Giai đoạn 3–6.
- `docker-compose.yml` và `requirements.in` chưa bật PostgreSQL và RabbitMQ (sẽ thêm ở Giai đoạn 2 và 4).

## 1. Quyết định kỹ thuật (link ADR)

Xem `WORKLOG.md` mục ADR. Mỗi quyết định lớn ghi theo format:
`[ADR-XXX] Context / Options / Decision / Consequences` (inspire team 010).

## 2. Cập nhật file này

Khi đổi stack/invariant → UPDATE FILE NÀY TRƯỚC, rồi mới sửa code. File này là contract
giữa các session agent.
