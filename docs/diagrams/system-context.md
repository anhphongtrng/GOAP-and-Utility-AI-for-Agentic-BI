# System Context Diagram

## 1. Sơ đồ

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 180, "rankSpacing": 220, "padding": 40}, "themeVariables": {"fontSize": "20px"}}}%%
flowchart LR
    analyst([Người phân tích])
    researcher([Nhóm nghiên cứu])
    system["Hệ thống Agentic BI<br/>Phân tích dữ liệu RPG giả lập"]
    llm["Dịch vụ LLM bên ngoài<br/>hoặc mô hình local"]

    analyst -->|Câu hỏi tiếng Việt, yêu cầu xem kết quả| system
    system -->|Báo cáo, số liệu, bằng chứng, lịch sử| analyst
    researcher -->|Bộ câu hỏi, phiên bản Agent, cấu hình thực nghiệm| system
    system -->|Kết quả V1/V2/V3, metric và trace| researcher
    system -->|Prompt và ngữ cảnh được phép| llm
    llm -->|Kết quả có cấu trúc, báo cáo, thông tin sử dụng nếu có| system
```

## 2. Ranh giới hệ thống

Agentic BI tiếp nhận câu hỏi, lập và thực thi phân tích qua Semantic Layer, rồi trả báo cáo có bằng chứng. Hệ thống sử dụng dữ liệu game RPG giả lập và hỗ trợ so sánh ba phiên bản Agent.

Frontend, Analysis API, Orchestrator, GOAP, Utility AI, Budget Controller, RabbitMQ, Query Worker, Semantic Layer và PostgreSQL nằm trong ranh giới hệ thống. Chi tiết kết nối giữa các thành phần được mô tả tại [kiến trúc](../architecture.md).

## 3. Tác nhân và luồng trao đổi

| Tác nhân | Gửi vào | Nhận lại |
|---|---|---|
| Người phân tích | Câu hỏi BI bằng tiếng Việt, yêu cầu xem phiên | Câu trả lời, số liệu, bộ lọc, bằng chứng truy vấn và lịch sử được phép xem |
| Nhóm nghiên cứu | Bộ câu hỏi, cấu hình chạy và lựa chọn V1/V2/V3 | Metric, trace và kết quả so sánh để phân tích thực nghiệm |
| Dịch vụ LLM | Kết quả hiểu câu hỏi, lựa chọn công cụ hoặc báo cáo, thông tin token nếu có | Prompt, danh mục và ngữ cảnh cần thiết đã được lọc |

Hai vai trò người dùng có thể do cùng một người đảm nhiệm. Khi dùng mô hình local trong cùng môi trường triển khai, có thể đặt dịch vụ mô hình trong ranh giới triển khai nội bộ. Sơ đồ thể hiện interface LLM như một hệ thống hỗ trợ riêng để làm rõ dữ liệu trao đổi.

## 4. Giới hạn và bảo mật

- Chỉ sử dụng dữ liệu RPG giả lập trong phạm vi đề tài.
- LLM yêu cầu truy vấn bằng cấu trúc Semantic Query, không truy cập trực tiếp PostgreSQL.
- Chỉ gửi ngữ cảnh cần thiết và được phép đến LLM. Không gửi secrets hoặc dữ liệu ngoài quyền truy cập.
- API kiểm tra quyền xem phiên và bằng chứng. Ba phiên bản dùng chung Semantic Layer và công cụ truy vấn.

## 5. Cách đọc sơ đồ

Mỗi mũi tên biểu diễn dữ liệu trao đổi qua ranh giới hệ thống. Luồng giữa các module nội bộ được mô tả trong Architecture Diagram và Sequence Diagram khi thiết kế chi tiết.
