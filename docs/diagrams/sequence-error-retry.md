# Sequence Diagram — Xử lý lỗi và retry cơ bản

## 1. Phạm vi

Sơ đồ mô tả một truy vấn từ Agent Orchestrator qua RabbitMQ đến Query Worker và PostgreSQL. Chính sách retry dưới đây là thiết kế ban đầu để kiểm thử.

## 2. Lỗi tạm thời và giới hạn retry

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent Orchestrator
    participant MQ as RabbitMQ
    participant W as Query Worker
    participant SL as Semantic Layer
    participant DB as PostgreSQL

    A->>MQ: QueryRequested (analysis_id, query_id)
    MQ->>W: Giao message
    W->>W: Kiểm tra schema và query_id
    W->>SL: Thực thi Semantic Query
    SL->>DB: SQL có tham số
    DB-->>SL: Timeout tạm thời
    SL-->>W: Lỗi có thể retry

    loop Tối đa 2 lần thử thêm trong thời hạn phiên
        W->>W: Chờ backoff có jitter
        W->>SL: Thử lại nếu còn ngân sách
        SL->>DB: SQL có tham số
        DB-->>SL: Kết quả hoặc lỗi
        SL-->>W: Kết quả hoặc lỗi
    end

    alt Truy vấn thành công
        W->>DB: Ghi kết quả và sự kiện chờ gửi
        W->>MQ: Publish QueryCompleted
        MQ-->>W: Publisher confirm
        W->>MQ: ACK message gốc
        MQ->>A: QueryCompleted
    else Hết retry hoặc hết thời hạn
        W->>DB: Ghi lỗi cuối và sự kiện chờ gửi
        W->>MQ: Publish QueryFailed
        MQ-->>W: Publisher confirm
        W->>MQ: ACK message gốc
        MQ->>A: QueryFailed
        A->>A: Lập lại kế hoạch hoặc trả PARTIAL / FAILED
    end
```

Vòng lặp dừng ngay khi thành công, gặp lỗi không thể retry hoặc hết thời hạn. Hai lần thử thêm là giá trị khởi đầu đề xuất, cần điều chỉnh theo timeout và ngân sách chung. Retry được tính vào ngân sách phiên.

## 3. Lỗi không thể retry

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent Orchestrator
    participant MQ as RabbitMQ
    participant W as Query Worker
    participant SL as Semantic Layer
    participant DB as PostgreSQL

    A->>MQ: QueryRequested
    MQ->>W: Giao message
    W->>SL: Semantic Query
    SL-->>W: Dimension không hợp lệ
    W->>DB: Ghi lỗi và sự kiện chờ gửi
    W->>MQ: Publish QueryFailed (không retry)
    MQ-->>W: Publisher confirm
    W->>MQ: ACK message gốc
    MQ->>A: QueryFailed
    A->>A: Chọn yêu cầu hợp lệ khác hoặc kết thúc
```

Truy vấn sai schema, trường không hợp lệ hoặc thiếu quyền cần được từ chối ngay. Message hỏng không xác định được phiên được lưu ở DLQ để kiểm tra theo chính sách messaging.

## 4. Worker dừng hoặc message gửi trùng

```mermaid
sequenceDiagram
    autonumber
    participant MQ as RabbitMQ
    participant W as Query Worker
    participant DB as PostgreSQL
    participant A as Agent Orchestrator

    MQ->>W: QueryRequested (query_id)
    W->>DB: Ghi kết quả và sự kiện chờ gửi
    Note over W,MQ: Worker dừng trước khi ACK
    MQ->>W: Giao lại message chưa ACK
    W->>DB: Kiểm tra query_id và trạng thái
    DB-->>W: Kết quả đã lưu
    W->>MQ: Gửi sự kiện chưa xác nhận nếu cần
    MQ-->>W: Publisher confirm
    W->>MQ: ACK message gốc
    MQ->>A: QueryCompleted
    A->>A: Bỏ qua sự kiện trùng hoặc phiên đã kết thúc
```

Lưu kết quả và bản ghi sự kiện chờ gửi trong cùng giao dịch (transactional outbox). Tiến trình gửi có thể gửi lại khi chưa biết chắc broker đã nhận, vì vậy consumer cần xử lý idempotent theo ID. Nếu Worker dừng trước khi lưu kết quả, message được xử lý lại trong giới hạn ngân sách. Khi publish thất bại, giữ sự kiện để gửi lại theo chính sách outbox.

## 5. Quy tắc cơ bản

- Phân loại lỗi tạm thời như mất kết nối hoặc timeout và lỗi dữ liệu không thể retry.
- Giới hạn số lần thử, thời gian chờ và ngân sách; tránh vòng lặp requeue vô hạn.
- ACK sau khi đã lưu trạng thái đủ để phục hồi và xử lý việc phát sự kiện theo chính sách đã chọn.
- Kiểm tra `analysis_id`, `query_id`, `message_id` để tránh cập nhật trùng và bỏ qua kết quả đến sau khi phiên kết thúc.
- Phân biệt `QueryFailed` với `AnalysisFailed`. Agent có thể tiếp tục với kế hoạch khác hoặc trả kết quả một phần.
- Ghi log loại lỗi, số lần thử, thời gian và ID liên quan. Không ghi secrets.

Xem thêm [luồng một bước](sequence-single-step.md), [luồng nhiều bước](sequence-multi-step.md) và [Container Diagram](container.md).
