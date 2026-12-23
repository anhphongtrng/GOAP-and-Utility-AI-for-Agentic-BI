# Architecture Diagram

## 1. Kiến trúc tổng thể

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 100, "rankSpacing": 110, "padding": 28}, "themeVariables": {"fontSize": "18px"}}}%%
flowchart TB
    user([Người phân tích])
    researcher([Nhóm nghiên cứu])
    llm["Dịch vụ LLM"]

    subgraph bi[Hệ thống Agentic BI]
        web["Web Application · React"]
        api["Analysis API · FastAPI"]
        broker["RabbitMQ"]
        subgraph agent[Agent Orchestrator]
            coord["Điều phối phiên và ngân sách"]
            decision["V1: LLM<br/>V2: GOAP<br/>V3: Utility AI + GOAP"]
            coord --> decision
        end
        subgraph worker[Query Worker]
            handler["Xử lý message"]
            semantic["Semantic Layer<br/>Catalog · Validator · SQL Generator"]
            handler --> semantic
        end
        db[("PostgreSQL<br/>Dữ liệu RPG và phiên phân tích")]
        eval["Evaluation Runner"]
    end

    user --> web
    web -->|REST| api
    api -->|AnalysisRequested| broker
    broker -->|AnalysisRequested / kết quả query| coord
    coord -->|QueryRequested / kết quả phiên| broker
    broker -->|QueryRequested| handler
    handler -->|QueryCompleted / QueryFailed| broker
    semantic -->|SQL có tham số| db
    api <-->|Phiên và báo cáo| db
    coord <-->|Trạng thái và trace| db
    coord <-->|Prompt và kết quả| llm
    researcher --> eval
    eval <-->|Chạy và lấy kết quả| api
```

Sơ đồ thể hiện kiến trúc dự kiến. Semantic Layer nằm trong Query Worker. GOAP và Utility AI nằm trong Orchestrator theo phiên bản Agent. Cả ba phiên bản dùng chung dữ liệu, công cụ và hạ tầng truy vấn.

## 2. Luồng chính

1. React gửi câu hỏi đến FastAPI. API kiểm tra quyền, tạo phiên và phát `AnalysisRequested` qua RabbitMQ.
2. Orchestrator nhận phiên, hiểu câu hỏi và chọn bước tiếp theo theo V1, V2 hoặc V3 trong giới hạn ngân sách.
3. Orchestrator phát `QueryRequested`. Worker gọi Semantic Layer để kiểm tra và thực thi truy vấn trên PostgreSQL.
4. Worker gửi `QueryCompleted` hoặc `QueryFailed` qua RabbitMQ. Orchestrator cập nhật bằng chứng và quyết định truy vấn tiếp, lập lại kế hoạch hoặc kết thúc.
5. Orchestrator lưu báo cáo và trạng thái cuối, phát `AnalysisCompleted` hoặc `AnalysisFailed`. React đọc trạng thái và báo cáo qua API.
6. Evaluation Runner dùng API để chạy bộ câu hỏi trên các phiên bản và ghi kết quả so sánh.

## 3. Ranh giới thiết kế

- LLM chỉ nhận ngữ cảnh được phép. Mọi truy vấn BI đi qua Semantic Layer.
- Tách quyền đọc dữ liệu BI khỏi quyền ghi phiên và migration.
- RabbitMQ dùng ACK, publisher confirms, retry có giới hạn và xử lý trùng theo hợp đồng message.
- Theo dõi `analysis_id`, `query_id` và `message_id` xuyên suốt luồng xử lý.
- Số replica và cấu hình Production phụ thuộc kết quả benchmark và mục tiêu tải ở [phạm vi đề tài](../project-scope.md).

Xem [trách nhiệm thành phần](../architecture.md), [System Context](system-context.md), [Container](container.md) và [Component](component.md) để đọc chi tiết.
