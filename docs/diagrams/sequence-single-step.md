# Sequence Diagram — Hỏi đáp một bước

## 1. Luồng thành công

Ví dụ câu hỏi “Doanh thu theo nhóm vật phẩm tháng 11/2025 là bao nhiêu?”. Một Semantic Query trả đủ số liệu theo nhóm, không cần truy vấn bổ sung.

```mermaid
sequenceDiagram
    autonumber
    actor User as Người phân tích
    participant UI as React
    participant API as Analysis API
    participant MQ as RabbitMQ
    participant Agent as Agent Orchestrator
    participant LLM as LLM Adapter / dịch vụ LLM
    participant Worker as Query Worker
    participant SL as Semantic Layer
    participant DB as PostgreSQL

    User->>UI: Nhập câu hỏi
    UI->>API: POST /analyses
    API->>API: Kiểm tra quyền và dữ liệu đầu vào
    API->>DB: Lưu phiên PENDING
    API->>MQ: AnalysisRequested (analysis_id)
    API-->>UI: analysis_id và trạng thái PENDING

    MQ->>Agent: AnalysisRequested
    Agent->>DB: Cập nhật phiên RUNNING
    Agent->>LLM: Hiểu câu hỏi và mục tiêu
    LLM-->>Agent: Intent và tham số có cấu trúc
    Agent->>Agent: Chọn hành động và kiểm tra ngân sách
    Agent->>MQ: QueryRequested (analysis_id, query_id)
    MQ->>Worker: QueryRequested
    Worker->>SL: Semantic Query
    SL->>SL: Kiểm tra quyền, Measure, Dimension, bộ lọc
    SL->>DB: SQL tham số hóa, quyền đọc BI
    DB-->>SL: Dữ liệu tổng hợp
    SL-->>Worker: Kết quả và metadata
    Worker->>DB: Lưu kết quả theo query_id
    Worker->>MQ: QueryCompleted
    MQ->>Agent: QueryCompleted

    Agent->>Agent: Cập nhật trạng thái và kiểm tra đủ bằng chứng
    Agent->>LLM: Tổng hợp báo cáo từ kết quả
    LLM-->>Agent: Báo cáo có tham chiếu query_id
    Agent->>Agent: Kiểm tra số liệu và nguồn
    Agent->>DB: Lưu báo cáo, trace và trạng thái COMPLETED
    Agent->>MQ: AnalysisCompleted

    UI->>API: GET /analyses/{id} và /result
    API->>DB: Đọc trạng thái và báo cáo theo quyền
    DB-->>API: Kết quả phiên
    API-->>UI: COMPLETED và báo cáo
    UI-->>User: Hiển thị câu trả lời và bằng chứng
```

## 2. Giải thích

1. API tạo phiên và trả `analysis_id` để giao diện theo dõi. Giao diện có thể đọc trạng thái định kỳ trong lúc xử lý.
2. Orchestrator hiểu câu hỏi và chọn hành động theo phiên bản. V1 dùng LLM chọn công cụ, V2 dùng GOAP, V3 dùng Utility AI kết hợp GOAP.
3. Orchestrator gửi một `QueryRequested`. Worker gọi Semantic Layer để kiểm tra và truy vấn PostgreSQL.
4. `QueryCompleted` trả kết quả của truy vấn về Orchestrator qua RabbitMQ. Agent cập nhật trạng thái và kiểm tra bằng chứng.
5. Agent tổng hợp, kiểm tra và lưu báo cáo. `AnalysisCompleted` đánh dấu kết thúc phiên. API đọc kết quả từ PostgreSQL để trả cho giao diện.

## 3. Ghi chú thiết kế

- Các mũi tên thể hiện thứ tự dự kiến. Thời điểm giao diện đọc trạng thái có thể xen kẽ với quá trình xử lý.
- Sơ đồ giả định truy vấn thành công và kết quả đủ để trả lời. Nếu truy vấn lỗi, Worker phát `QueryFailed` và Agent xử lý theo chính sách retry, ngân sách hoặc trả kết quả một phần.
- V2/V3 có thể lập kế hoạch cho một hành động truy vấn. Với câu hỏi nhiều bước, vòng `QueryRequested` → `QueryCompleted` có thể lặp lại.
- API cần kiểm tra quyền xem phiên khi đọc trạng thái, báo cáo và bằng chứng. Hợp đồng message và cơ chế phục hồi publish sẽ được đặc tả khi thiết kế messaging.

Xem thêm [Architecture Diagram](architecture_diagram.md), [Container Diagram](container.md) và [Component Diagram](component.md).
