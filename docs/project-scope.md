# Phạm vi đề tài Agentic BI

## 1. Mục tiêu

Xây dựng hệ thống Agentic BI theo kiến trúc Event-driven, ứng dụng GOAP và Utility AI để tự động truy vấn và phân tích dữ liệu đa chiều trên dữ liệu game RPG giả lập. Người dùng đặt câu hỏi bằng tiếng Việt và nhận báo cáo có số liệu, bằng chứng truy vấn và lịch sử thực thi.

Mục tiêu nghiên cứu là đo ảnh hưởng của GOAP và Utility AI đến độ chính xác, hiệu quả truy vấn, thời gian phản hồi, chi phí LLM và khả năng giải thích. Kết luận dựa trên kết quả thực nghiệm của ba phiên bản Agent.

## 2. Đối tượng sử dụng

- Người phân tích dữ liệu và người quan tâm đến doanh thu, vật phẩm, hành vi người chơi trong game RPG giả lập.
- Nhóm nghiên cứu dùng lịch sử thực thi và kết quả thực nghiệm để đánh giá các phiên bản Agent.

## 3. Câu hỏi BI cần hỗ trợ

| Nhóm | Ví dụ |
|---|---|
| Một bước | Doanh thu theo nhóm vật phẩm tháng 11 là bao nhiêu? |
| Nhiều bước | Nhóm vật phẩm có doanh thu cao nhất tháng 11 tăng trưởng thế nào so với tháng 10? |
| So sánh thời gian | Doanh thu tháng 11 thay đổi bao nhiêu so với tháng 10? |
| Đa chiều | Người chơi cấp cao chi tiêu nhiều nhất vào nhóm vật phẩm nào theo tháng? |
| Thiếu dữ liệu | Doanh thu kỳ trước là bao nhiêu khi dữ liệu kỳ đó chưa có? |
| Mơ hồ | Doanh thu gần đây có tốt không? |
| Phân tích mở / Chẩn đoán (giới hạn ngân sách) | Doanh thu tháng 11 giảm — những yếu tố nào đóng góp chính (trong giới hạn 2–3 truy vấn)? |

Với câu hỏi mơ hồ, hệ thống yêu cầu làm rõ hoặc nêu giả định. Khi thiếu dữ liệu, báo cáo nêu phần còn thiếu. Với câu hỏi phân tích mở dưới giới hạn ngân sách, Utility AI chấm điểm để chọn hướng phân tích có lợi ích/chi phí cao nhất trước khi GOAP lập kế hoạch. Với dữ liệu quan sát, hệ thống không khẳng định quan hệ nhân quả nếu chưa có bằng chứng.

## 4. Chức năng tối thiểu của Agent

1. Nhận câu hỏi, nhận diện mục tiêu, chỉ số, chiều phân tích và khoảng thời gian.
2. Chọn công cụ và gửi yêu cầu truy vấn có cấu trúc qua RabbitMQ đến Query Worker và Semantic Layer.
3. Với V2 và V3, lập kế hoạch nhiều bước, cập nhật trạng thái từ kết quả thực tế và lập lại kế hoạch khi cần. Với V3, chấm điểm các hướng phân tích khả thi.
4. Kiểm soát số truy vấn, bước lập kế hoạch, thời gian và chi phí; tái sử dụng kết quả tương đương khi phù hợp.
5. Tổng hợp câu trả lời tiếng Việt có số liệu, bộ lọc, nguồn bằng query ID và giới hạn dữ liệu. Trả kết quả một phần hoặc lỗi rõ ràng khi không thể hoàn tất.
6. Lưu trạng thái phiên, kế hoạch, lựa chọn và kết quả truy vấn để giao diện hiển thị tiến trình, bằng chứng và lịch sử.

## 5. Vai trò các thành phần

| Thành phần | Trách nhiệm |
|---|---|
| LLM | Hiểu câu hỏi, hỗ trợ chọn công cụ ở V1 và tổng hợp báo cáo từ bằng chứng. Đầu ra có cấu trúc được kiểm tra trước khi sử dụng. |
| GOAP | Tìm chuỗi hành động tham số hóa (Parameterized Actions) đạt Goal từ World State, Preconditions, Effects và Action Cost. Cập nhật trạng thái và lập lại kế hoạch khi kết quả thay đổi. |
| Utility AI | Chấm điểm, xếp hạng hướng phân tích theo mức liên quan, nhu cầu bằng chứng, lợi ích và chi phí. Loại hướng không khả thi, lưu điểm và lý do lựa chọn. |
| Semantic Layer | Cung cấp Measure, Dimension, KPI và bộ lọc thống nhất. Kiểm tra yêu cầu, sinh SQL có tham số, truy vấn PostgreSQL và chuẩn hóa kết quả. |
| RabbitMQ | Truyền sự kiện yêu cầu phân tích, yêu cầu và kết quả truy vấn, hoàn tất hoặc thất bại. Hỗ trợ ACK, publisher confirms, retry có giới hạn và xử lý trùng. |

## 6. Phạm vi dữ liệu và Semantic Layer

- Dữ liệu giả lập RPG gồm `players`, `items`, `transactions`, `sessions`, sinh bằng seed cố định và trải dài nhiều tháng.
- Measure gồm `total_revenue`, `buyer_count`, `transaction_count`, `total_playtime`, `session_count`. Doanh thu và các chỉ số giao dịch tính trên giao dịch thành công.
- Dimension gồm `date`, `month`, `item_category`, `player_group`, `player_level`.
- KPI gồm Revenue per Buyer, Average Transaction Value, Average Session Duration và Revenue Growth. Xử lý rõ mẫu số bằng 0 và kỳ trước thiếu dữ liệu.
- Chỉ nhận tên và bộ lọc trong danh mục cho phép, kiểm tra khả năng kết hợp Measure với Dimension, giới hạn thời gian và số dòng. Dùng tài khoản chỉ đọc cho truy vấn BI và tránh cộng trùng khi JOIN.
- Semantic Layer là phương thức truy vấn duy nhất của cả ba phiên bản. LLM không gửi SQL tùy ý.

## 7. Ngoài phạm vi

- Kết nối dữ liệu game thật và tự động phát hiện bất thường.
- Huấn luyện mô hình AI riêng.
- So sánh truy vấn trực tiếp database với Semantic Layer trong thực nghiệm hiện tại.
- Triển khai production quy mô lớn khi chưa xác định tải, hạ tầng và ngân sách. Phạm vi phát hành thực tế cần được thống nhất theo mục 9.

## 8. Thiết kế so sánh Agent

| Phiên bản | Thành phần | Cách hoạt động |
|---|---|---|
| V1 | LLM | LLM tự chọn công cụ và quyết định tiếp tục hoặc dừng. |
| V2 | LLM + GOAP | GOAP lập kế hoạch hành động dựa trên trạng thái và mục tiêu. |
| V3 | LLM + GOAP + Utility AI | Utility AI ưu tiên hướng phân tích, GOAP lập kế hoạch thực hiện. |

Ba phiên bản dùng cùng database, Semantic Layer, RabbitMQ, công cụ truy vấn, mô hình LLM, bộ câu hỏi, cách tính metric và giới hạn ngân sách. Bộ câu hỏi được tách thành **Dev set** (tinh chỉnh prompt/trọng số) và **Final Test set** (chạy chốt số liệu ở giai đoạn thực nghiệm). CI trên mỗi push/PR dùng **Mock LLM** (không cần API key thật); LLM thật chỉ chạy trong workflow riêng (thủ công/Staging) hoặc khi chạy Evaluation chính thức. Ghi nhận cả lần chạy thất bại và kết quả một phần. Đánh giá độ chính xác câu trả lời và bằng chứng, tỷ lệ hoàn thành, số truy vấn và truy vấn trùng, bước lập kế hoạch, độ trễ, token và chi phí LLM.

## 9. Tiêu chí hoàn thành

Các ngưỡng dưới đây là **mục tiêu nghiệm thu đề xuất**, chưa phải kết quả đo hay cam kết năng lực production. Chốt lại sau benchmark và trao đổi với mentor.

| Tiêu chí | Ngưỡng hoặc điều kiện đề xuất | Lý do |
|---|---|---|
| Chức năng | 6 nhóm câu hỏi ở mục 3 có ca kiểm thử; giao diện hiển thị báo cáo, bằng chứng và trace | Bao phủ luồng sử dụng và các trường hợp khó. |
| Tính đúng của Semantic Layer | 100% fixture đối chiếu SQL độc lập khớp; KPI chia 0 trả trạng thái rõ ràng | Sai số liệu nền sẽ làm sai mọi phiên bản Agent. |
| Chất lượng Agent | Mục tiêu ≥ 85% câu trả lời đúng trên bộ đánh giá cuối; báo cáo riêng từng phiên bản và nhóm câu hỏi | Mốc khởi đầu đủ để phát hiện lỗi đáng kể, cần hiệu chỉnh theo độ khó bộ câu hỏi. |
| Bằng chứng | 100% kết luận định lượng được kiểm tra có query ID hợp lệ và số liệu khớp trong dung sai đã chốt | Giúp truy vết và phát hiện số liệu bị bịa. |
| GOAP và Utility AI | Test kế hoạch nhiều bước, replanning, giới hạn và xếp hạng đều đạt; trace ghi trạng thái, điểm và lý do | Kiểm tra thuật toán thực sự ảnh hưởng quyết định. |
| Độ tin cậy | Test message trùng, timeout, kết quả muộn, hết ngân sách đều đạt; không tạo kết quả trùng | Bảo vệ tính nhất quán khi xử lý bất đồng bộ. |
| CI và bảo mật | Lint, type check, unit, integration và E2E quan trọng đạt; không còn lỗi bảo mật nghiêm trọng đã biết | Giảm lỗi hồi quy và rủi ro phát hành. |
| Thực nghiệm | Có kết quả V1/V2/V3 cùng điều kiện, ít nhất 3 lần chạy mỗi câu với LLM thật nếu ngân sách cho phép | Quan sát biến động; ghi rõ số lần thực tế và giới hạn ngân sách. |
| Vận hành | Có hướng dẫn dựng từ đầu, backup/restore và rollback được diễn tập trên Staging trước khi phát hành | Kiểm tra khả năng phục hồi trong phạm vi hạ tầng đã chốt. |

## 10. Mục tiêu tải, hạ tầng và ngân sách

### 10.1. Tải và ngưỡng hiệu năng

| Thông số | Mục tiêu đề xuất | Lý do và cách hiểu |
|---|---|---|
| Người dùng đồng thời | 3.000 phiên người dùng đang hoạt động | Cụ thể hóa yêu cầu vài nghìn người cùng lúc. Phiên hoạt động có thể đọc kết quả hoặc gửi câu hỏi. |
| Tần suất gửi câu hỏi | Trung bình 1 câu/người/5 phút, tương đương 10 câu/giây ở 3.000 người | Giả định thao tác phân tích có thời gian đọc kết quả. Cần xác nhận bằng kịch bản sử dụng. |
| Tải đột biến | Thử 30 câu/giây trong 5 phút và 3.000 lượt gửi gần đồng thời | Gấp 3 tải trung bình và kiểm tra tình huống dồn hàng đợi. Đo backlog, thời gian chờ và tỷ lệ từ chối có kiểm soát. |
| Độ trễ p95 | ≤ 30 giây cho câu một bước, ≤ 60 giây cho câu nhiều bước ở tải ổn định | Phù hợp luồng báo cáo bất đồng bộ. Đo từ lúc nhận câu hỏi đến khi có báo cáo, gồm cả thời gian chờ queue. |
| Tỷ lệ lỗi | < 1% yêu cầu ở tải ổn định | Cho phép phát hiện lỗi vận hành; ghi riêng timeout, từ chối do quá tải và kết quả PARTIAL. |
| Thời gian tối đa mỗi phiên | 90 giây, sau đó trả PARTIAL hoặc FAILED có lý do | Giới hạn tài nguyên khi truy vấn hay LLM chậm. |
| Dữ liệu benchmark | 10.000 players, 100–200 items, 100.000 transactions, 200.000 sessions | Đủ nhiều kỳ và nhóm để thử phân tích đa chiều theo quy mô khởi đầu của checklist. |

3.000 phiên đang hoạt động khác với 3.000 truy vấn LLM đang chạy cùng lúc. Nếu yêu cầu thực sự là 3.000 truy vấn đồng thời, cần chốt lại SLO, hạn mức LLM và hạ tầng. Kịch bản gửi dồn dùng hàng đợi, giới hạn tốc độ và phản hồi quá tải rõ ràng. Mục tiêu của Load Test là **đo ngưỡng chịu tải tối đa thực tế của hạ tầng triển khai** (p95, error rate, queue backlog), **chứng minh khả năng mở rộng ngang Query Worker**, và ghi rõ giới hạn tải hỗ trợ tại cổng kiểm tra trước Production. Chưa xác nhận hệ thống đạt các ngưỡng 3.000 phiên trên một hạ tầng đơn lẻ.

### 10.2. Hạ tầng dự kiến

| Môi trường | Cấu hình khởi đầu | Lý do |
|---|---|---|
| Development | Máy 4–8 core, RAM 16 GB, Docker Compose | Phù hợp dựng API, PostgreSQL, RabbitMQ và chạy test nhỏ trên máy cá nhân. |
| Staging | 8 vCPU, RAM 16–32 GB, SSD 100 GB | Dùng kiểm thử tích hợp và benchmark ban đầu trên môi trường cách ly. |
| Production thử nghiệm | Bắt đầu đánh giá với API và Worker có thể tăng replica, PostgreSQL và RabbitMQ tách tài nguyên khi cần | Cho phép mở rộng từng thành phần theo kết quả đo; chưa đủ cơ sở cam kết phục vụ 3.000 người. |
| Phục hồi | Mục tiêu RTO ≤ 4 giờ, RPO ≤ 24 giờ | Phù hợp dữ liệu RPG tái lập và quy mô đồ án. Cần kiểm thử restore và xem lại nếu dữ liệu phiên quan trọng hơn. |
| Lưu trữ | Log 14 ngày, phiên và bằng chứng 30 ngày | Đủ thời gian điều tra lỗi và demo; điều chỉnh theo dung lượng và yêu cầu riêng tư. |

RTO là thời gian phục hồi tối đa mục tiêu, RPO là khoảng dữ liệu tối đa có thể mất. Đo CPU, RAM, kết nối DB, queue backlog và hạn mức LLM trước khi chọn số Worker hoặc cấu hình production cuối cùng. Không public PostgreSQL và RabbitMQ Management UI.

### 10.3. Ngân sách đề xuất

| Khoản | Trần dự kiến | Lý do |
|---|---|---|
| LLM cho 6 tuần | 100 USD tổng, trong đó 20 USD cho thử nghiệm nhỏ và 80 USD cho thực nghiệm | Giới hạn chi phí đồ án; dùng LLM giả lập cho CI và load test, chỉ chạy thật khi cần đo chất lượng. |
| Hosting | 0 USD nếu dùng máy sẵn có; tối đa 50 USD/tháng cho Staging khi cần | Ưu tiên tận dụng máy có sẵn. Chi phí thực tế phụ thuộc nhà cung cấp và tài nguyên. |
| Production | Chưa duyệt chi phí | Ước lượng sau benchmark, hạn mức LLM và báo giá hạ tầng. |

Đây là trần chi tiêu đề xuất cần phê duyệt. Ghi token và chi phí theo đơn giá thực tế, đặt cảnh báo ở 80% ngân sách và dừng gọi LLM thật khi đạt trần. Ví dụ tải 10 câu/giây trong 8 giờ/ngày tạo 288.000 câu/ngày, cần tính chi phí mỗi câu trước khi quyết định vận hành. Ngân sách thực nghiệm không bảo đảm đủ cho tải production này.

## 11. Các điểm cần xác nhận

| Nội dung | Đề xuất hiện tại | Trạng thái |
|---|---|---|
| Tải | 3.000 phiên hoạt động, 10 câu/giây trung bình theo giả định trên | Cần xác nhận mô hình tải và phân biệt phiên với truy vấn đang chạy |
| Ngưỡng chất lượng và hiệu năng | Các mục tiêu ở mục 9–10 | Cần xác nhận sau benchmark ban đầu |
| Hạ tầng và ngân sách | Docker Compose cho máy cá nhân, Staging thử nghiệm và trần chi phí đề xuất | Cần xác nhận tài nguyên, đơn giá và người duyệt |
| Production | Chỉ phát hành sau kiểm thử tải, bảo mật, phục hồi và phê duyệt | Chờ chốt hạ tầng và phạm vi vận hành |

Sau buổi trao đổi, cập nhật bảng với quyết định, ngày và người xác nhận.
