# Đặc tả chức năng tối thiểu và giới hạn hệ thống

## 1. Phạm vi

Agentic BI tiếp nhận câu hỏi tiếng Việt về dữ liệu RPG giả lập, truy vấn qua Semantic Layer và trả báo cáo có bằng chứng. V1/V2/V3 dùng chung dữ liệu, công cụ và cơ chế kiểm soát. Xem [phạm vi đề tài](../../project-scope.md) và [trạng thái phiên](analysis-session-state.md).

## 2. Chức năng tối thiểu

| ID | Chức năng | Điều kiện kiểm tra |
|---|---|---|
| F01 | Nhận câu hỏi, phiên bản Agent và tạo phiên phân tích. | Câu hỏi hợp lệ trả `analysis_id` và `PENDING`; câu hỏi rỗng hoặc sai kiểu bị từ chối. |
| F02 | Hiểu câu hỏi tiếng Việt và xác định mục tiêu, Measure, Dimension, bộ lọc, thời gian. | Hỗ trợ câu một bước, nhiều bước, so sánh thời gian và đa chiều. Câu mơ hồ được yêu cầu làm rõ hoặc nêu giả định. |
| F03 | Truy vấn qua Semantic Layer. | Chỉ dùng danh mục cho phép, kiểm tra tổ hợp và quyền, sinh SQL có tham số, chạy bằng quyền đọc BI và trả kết quả có `query_id`. |
| F04 | Điều phối bất đồng bộ qua RabbitMQ. | API gửi `AnalysisRequested`, Agent gửi `QueryRequested`, Worker trả `QueryCompleted` hoặc `QueryFailed`. Message trùng không tạo kết quả trùng. |
| F05 | Chọn cơ chế xử lý V1/V2/V3. | V1 để LLM chọn công cụ. V2 dùng GOAP lập kế hoạch. V3 thêm Utility AI để ưu tiên hướng phân tích trước khi lập kế hoạch. |
| F06 | Cập nhật kế hoạch theo kết quả thực tế. | V2/V3 lưu World State cho GOAP, kiểm tra lại hành động và lập kế hoạch lại khi cần. V3 ghi điểm và lý do lựa chọn. |
| F07 | Kiểm soát thực thi. | Kiểm tra ngân sách trước khi gọi công cụ hoặc LLM, tính cả retry, tái sử dụng truy vấn tương đương khi phù hợp và dừng có lý do khi hết giới hạn. |
| F08 | Tổng hợp báo cáo tiếng Việt. | Báo cáo có số liệu, bộ lọc và `query_id` hợp lệ; nêu rõ dữ liệu thiếu hoặc KPI không xác định. Không suy diễn số liệu khi thiếu bằng chứng. |
| F09 | Theo dõi và xem lại phiên. | Người có quyền xem trạng thái, báo cáo, truy vấn, bằng chứng, kế hoạch và lịch sử qua API và giao diện. |
| F10 | Xử lý lỗi và phục hồi. | Retry có giới hạn với lỗi tạm thời. Từ chối lỗi dữ liệu hoặc quyền. Trả `PARTIAL` khi còn kết quả hữu ích, `FAILED` khi không thể tạo báo cáo hữu ích. |
| F11 | Đánh giá ba phiên bản. | Chạy cùng bộ câu hỏi, dữ liệu, LLM và ngân sách. Lưu metric, lỗi, trace và xuất kết quả CSV/JSON để so sánh. |

## 3. Giới hạn dữ liệu và truy vấn

- Dữ liệu gồm `players`, `items`, `transactions`, `sessions` giả lập và tái lập được bằng seed.
- Danh mục ban đầu gồm 5 Measure, 5 Dimension và 4 KPI theo mục 6 của phạm vi đề tài.
- Chỉ cho phép tổ hợp Measure/Dimension có ý nghĩa và không gây cộng trùng khi JOIN. Từ chối tên trường, toán tử và bộ lọc ngoài danh mục.
- LLM chỉ gửi Semantic Query có cấu trúc. Mọi giá trị lọc được tham số hóa. Giới hạn số dòng, khoảng thời gian và thời gian chạy SQL được kiểm tra phía server.
- Với mẫu số bằng 0 hoặc thiếu kỳ trước, trả trạng thái KPI không xác định kèm lý do. Kết quả rỗng được phân biệt với lỗi truy vấn.

## 4. Giới hạn thực thi

| Giới hạn | Giá trị khởi đầu đề xuất | Hành vi khi chạm giới hạn |
|---|---|---|
| Truy vấn mỗi phiên | 8 lần thực thi, gồm retry | Dừng gửi truy vấn mới, tổng hợp phần có bằng chứng nếu có. |
| Bước lập kế hoạch | 15 bước | Dừng lập kế hoạch và ghi lý do. |
| Thời gian phiên | 90 giây | Kết thúc `PARTIAL` hoặc `FAILED` theo bằng chứng hiện có. |
| Retry truy vấn | Tối đa 2 lần thử thêm với lỗi tạm thời | Gửi `QueryFailed` khi hết số lần thử hoặc thời hạn. |
| Lần gọi và chi phí LLM | Cấu hình theo ngân sách chung của đợt chạy | Dừng gọi khi không còn ngân sách. Ghi token, chi phí và lý do dừng. |

Các giá trị khởi đầu cần được kiểm chứng bằng test và benchmark. Ghi phiên bản cấu hình khi chạy thực nghiệm và áp dụng cùng giới hạn cho cả ba phiên bản. Hạn mức SQL, request và phiên đồng thời cần được cấu hình theo kết quả đo tải.

## 5. Bảo mật và vận hành

- API xác thực và kiểm tra quyền xem từng phiên, bằng chứng và dữ liệu. Giới hạn request và số phiên đồng thời phía server.
- Không gửi secrets hoặc dữ liệu ngoài quyền truy cập đến LLM. Kiểm tra đầu ra LLM theo schema và coi câu hỏi, dữ liệu trả về là nội dung không đáng tin cậy.
- Tách quyền đọc BI khỏi quyền ghi trạng thái và migration. Không public PostgreSQL hoặc RabbitMQ Management UI.
- Ghi log theo `analysis_id`, `query_id`, `message_id`, loại lỗi, độ trễ và số lần thử. Lọc secrets khỏi log.
- Mục tiêu tải, độ trễ và phục hồi được ghi ở mục 10 của [phạm vi đề tài](../../project-scope.md). Năng lực thực tế cần được đo trên hạ tầng triển khai.

## 6. Ngoài phạm vi

- Kết nối dữ liệu game thật, tự động phát hiện bất thường và huấn luyện mô hình AI riêng.
- Cho phép LLM thực thi SQL tùy ý hoặc ghi dữ liệu nghiệp vụ.
- So sánh Direct Database với Semantic Layer trong thực nghiệm hiện tại.
- Cam kết production quy mô lớn trước khi kiểm thử tải và phục hồi, chốt hạ tầng và ngân sách.

## 7. Kiểm chứng

- Đối chiếu kết quả Semantic Layer với SQL độc lập trên fixture, gồm giao dịch thất bại, dữ liệu rỗng và mẫu số 0.
- Kiểm thử câu hỏi một bước, nhiều bước, mơ hồ, thiếu dữ liệu, hết ngân sách và message trùng hoặc đến muộn.
- Kiểm tra quyền dữ liệu, SQL injection, prompt injection và giới hạn khi có retry.
- Chạy E2E với LLM giả lập trong CI, sau đó chạy thực nghiệm V1/V2/V3 theo cấu hình cố định. Báo cáo metric theo tiêu chí ở mục 9 của phạm vi đề tài.
