# Sequence Diagram — Hỏi đáp nhiều bước

## 1. Kịch bản

Người dùng hỏi “Nhóm vật phẩm có doanh thu cao nhất tháng 11/2025 tăng trưởng bao nhiêu so với tháng 10/2025?”. Agent cần xác định nhóm đứng đầu tháng 11, lấy doanh thu tháng 10 của chính nhóm đó, rồi tính tăng trưởng.

Sơ đồ minh họa hai Semantic Query phụ thuộc nhau. Trong thực tế có thể lấy dữ liệu hai kỳ trong một truy vấn nếu phù hợp và đủ bằng chứng.

## 2. Luồng thành công

```mermaid
sequenceDiagram
    autonumber
    actor User as Người phân tích
    participant UI as React
    participant API as Analysis API
    participant MQ as RabbitMQ
    participant Agent as Agent Orchestrator
    participant LLM as LLM Adapter / dịch vụ LLM
    participant Decision as GOAP / Utility AI
    participant Worker as Query Worker
    participant SL as Semantic Layer
    participant DB as PostgreSQL

    User->>UI: Nhập câu hỏi so sánh hai kỳ
    UI->>API: POST /analyses
    API->>API: Kiểm tra quyền và đầu vào
    API->>DB: Lưu phiên PENDING
    API->>MQ: AnalysisRequested
    API-->>UI: analysis_id, PENDING
    MQ->>Agent: AnalysisRequested
    Agent->>DB: Cập nhật RUNNING
    Agent->>LLM: Hiểu câu hỏi và mục tiêu
    LLM-->>Agent: Mục tiêu, hai kỳ và chỉ số
    Agent->>Decision: Lập kế hoạch theo phiên bản
    Decision-->>Agent: Bước lấy doanh thu tháng 11
    Agent->>Agent: Kiểm tra ngân sách
    Agent->>MQ: QueryRequested (query_id Q1)
    MQ->>Worker: QueryRequested Q1
    Worker->>SL: Doanh thu theo nhóm, tháng 11
    SL->>DB: SQL tham số hóa, quyền đọc BI
    DB-->>SL: Doanh thu từng nhóm
    SL-->>Worker: Kết quả Q1
    Worker->>DB: Lưu kết quả Q1
    Worker->>MQ: QueryCompleted Q1
    MQ->>Agent: QueryCompleted Q1

    Agent->>Agent: Cập nhật trạng thái, tìm nhóm đứng đầu
    Agent->>Decision: Xác định bước tiếp theo từ kết quả Q1
    Decision-->>Agent: Lấy doanh thu tháng 10 của nhóm đứng đầu
    Agent->>Agent: Kiểm tra ngân sách và truy vấn trùng
    Agent->>MQ: QueryRequested (query_id Q2)
    MQ->>Worker: QueryRequested Q2
    Worker->>SL: Doanh thu tháng 10, lọc nhóm từ Q1
    SL->>DB: SQL tham số hóa, quyền đọc BI
    DB-->>SL: Doanh thu kỳ trước
    SL-->>Worker: Kết quả Q2
    Worker->>DB: Lưu kết quả Q2
    Worker->>MQ: QueryCompleted Q2
    MQ->>Agent: QueryCompleted Q2

    Agent->>Agent: Tính tăng trưởng và kiểm tra bằng chứng
    Agent->>LLM: Tổng hợp báo cáo từ Q1 và Q2
    LLM-->>Agent: Báo cáo có nguồn query_id
    Agent->>Agent: Kiểm tra số liệu và nguồn
    Agent->>DB: Lưu báo cáo, trace, trạng thái COMPLETED
    Agent->>MQ: AnalysisCompleted
    UI->>API: GET /analyses/{id} và /result
    API->>DB: Đọc kết quả theo quyền
    DB-->>API: Trạng thái và báo cáo
    API-->>UI: COMPLETED, báo cáo và bằng chứng
    UI-->>User: Hiển thị kết quả
```

## 3. Vai trò của Agent

- V1 dùng LLM chọn công cụ sau mỗi kết quả truy vấn.
- V2 dùng GOAP tìm kế hoạch theo trạng thái và mục tiêu, cập nhật trạng thái sau Q1.
- V3 dùng Utility AI ưu tiên hướng phân tích khả thi và GOAP lập kế hoạch thực hiện.
- Khối GOAP / Utility AI trong sơ đồ biểu diễn cơ chế quyết định theo phiên bản. V1 không gọi GOAP hoặc Utility AI.

## 4. Khi thiếu dữ liệu hoặc truy vấn lỗi

```mermaid
sequenceDiagram
    participant Agent as Agent Orchestrator
    participant MQ as RabbitMQ
    participant Worker as Query Worker
    participant DB as PostgreSQL

    Agent->>MQ: QueryRequested Q2
    MQ->>Worker: QueryRequested Q2
    alt Truy vấn thất bại sau chính sách retry
        Worker->>MQ: QueryFailed Q2
        MQ->>Agent: QueryFailed Q2
        Agent->>Agent: Kiểm tra lỗi và ngân sách, cân nhắc lập lại kế hoạch
    else Truy vấn thành công nhưng thiếu kỳ trước
        Worker->>MQ: QueryCompleted Q2 (không có dữ liệu)
        MQ->>Agent: QueryCompleted Q2
        Agent->>Agent: Đánh dấu thiếu bằng chứng hoặc không tính được tăng trưởng
    end
    Agent->>DB: Lưu trạng thái PARTIAL hoặc FAILED và lý do nếu không thể tiếp tục
    Agent->>MQ: AnalysisCompleted (PARTIAL) hoặc AnalysisFailed
```

Nếu doanh thu kỳ trước bằng 0, tỷ lệ tăng trưởng không xác định. Báo cáo cần nêu rõ tình trạng này. Truy vấn thành công nhưng rỗng được phân biệt với lỗi thực thi truy vấn.

## 5. Ghi chú

- `analysis_id` liên kết toàn bộ phiên. Q1 và Q2 có `query_id` riêng.
- Mỗi `QueryCompleted` chỉ hoàn tất một truy vấn. `AnalysisCompleted` đánh dấu phiên đã kết thúc theo trạng thái lưu trong database.
- Giao diện có thể polling trạng thái qua API trong lúc Agent chạy. API kiểm tra quyền xem phiên khi trả kết quả.
- Retry, idempotency và phục hồi khi lưu kết quả hoặc publish lỗi sẽ được đặc tả trong hợp đồng message.

Xem thêm [luồng một bước](sequence-single-step.md), [Container Diagram](container.md) và [Component Diagram](component.md).
