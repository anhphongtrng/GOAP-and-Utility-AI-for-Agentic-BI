# Container Diagram

## 1. Sơ đồ

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 180, "rankSpacing": 220, "padding": 40}, "themeVariables": {"fontSize": "20px"}}}%%
flowchart LR
    user([Người phân tích])
    researcher([Nhóm nghiên cứu])
    llm["Dịch vụ LLM"]

    subgraph bi[Hệ thống Agentic BI]
        web["Web Application<br/>React"]
        api["Analysis API<br/>FastAPI"]
        agent["Agent Orchestrator<br/>Python · LLM / GOAP / Utility AI"]
        broker["Message Broker<br/>RabbitMQ"]
        worker["Query Worker<br/>Python · Semantic Layer"]
        db[("PostgreSQL<br/>RPG và phiên phân tích")]
        eval["Evaluation Runner<br/>Python · chạy theo đợt"]
    end

    user --> web
    web -->|HTTPS / REST| api
    api -->|Lưu và đọc phiên| db
    api -->|AnalysisRequested| broker
    broker -->|AnalysisRequested / QueryCompleted / QueryFailed| agent
    agent -->|QueryRequested / trạng thái hoàn tất| broker
    broker -->|QueryRequested| worker
    worker -->|QueryCompleted / QueryFailed| broker
    agent -->|Lưu trạng thái và trace| db
    worker -->|Đọc BI, lưu kết quả truy vấn| db
    agent -->|Prompt và ngữ cảnh được phép| llm
    researcher --> eval
    eval -->|Tạo phiên và lấy kết quả| api
```

## 2. Trách nhiệm và công nghệ

| Container | Công nghệ | Trách nhiệm |
|---|---|---|
| Web Application | React | Nhập câu hỏi, theo dõi trạng thái, xem báo cáo và bằng chứng. |
| Analysis API | FastAPI | Kiểm tra quyền, tạo phiên, phát yêu cầu và cung cấp trạng thái, kết quả, trace. |
| Agent Orchestrator | Python | Điều phối phiên, gọi LLM, quản lý ngân sách và thực thi theo V1/V2/V3. GOAP và Utility AI là module nội bộ. |
| Message Broker | RabbitMQ | Định tuyến message giữa API, Orchestrator và Worker. |
| Query Worker | Python | Xử lý yêu cầu truy vấn. Semantic Layer nội bộ kiểm tra yêu cầu, sinh SQL và trả kết quả. |
| Database | PostgreSQL | Lưu dữ liệu RPG, phiên, truy vấn và trace. Tách quyền đọc BI khỏi quyền ghi trạng thái. |
| Evaluation Runner | Python | Chạy bộ câu hỏi qua API, so sánh ba phiên bản và xuất kết quả CSV/JSON. |
| Dịch vụ LLM | API mô hình hoặc mô hình local | Hiểu câu hỏi, hỗ trợ chọn công cụ và tổng hợp báo cáo. Vị trí triển khai tùy cấu hình mô hình. |

## 3. Luồng trao đổi

1. Người dùng gửi câu hỏi từ React đến FastAPI. API tạo `analysis_id`, lưu phiên và phát `AnalysisRequested`.
2. Orchestrator nhận yêu cầu, chọn cơ chế V1/V2/V3 và phát `QueryRequested` khi cần dữ liệu.
3. Worker nhận message, gọi Semantic Layer và đọc PostgreSQL bằng quyền BI. Kết quả được lưu theo `query_id`.
4. Worker phát `QueryCompleted` hoặc `QueryFailed`. Orchestrator cập nhật trạng thái, tiếp tục truy vấn hoặc lưu báo cáo và phát `AnalysisCompleted` hay `AnalysisFailed`.
5. Giao diện lấy trạng thái và báo cáo qua API. Evaluation Runner dùng cùng API để chạy các phiên so sánh.

## 4. Ranh giới và triển khai

- V1, V2 và V3 dùng chung các container và hợp đồng truy vấn. GOAP chỉ chạy ở V2/V3, Utility AI chỉ chạy ở V3.
- Sơ đồ thể hiện đơn vị ứng dụng và kho dữ liệu theo C4. Một container C4 có thể chạy nhiều replica hoặc dùng chung image với tiến trình khác.
- Số replica, tài nguyên, kết nối mạng và vị trí triển khai Production sẽ được xác định qua benchmark và yêu cầu vận hành.
- Hợp đồng message, retry, ACK và idempotency sẽ được chi tiết hóa khi thiết kế messaging.

Xem thêm [System Context](system-context.md) và [trách nhiệm thành phần](../architecture.md).
