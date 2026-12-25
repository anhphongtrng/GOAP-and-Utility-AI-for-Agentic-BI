# Đặc tả Hệ thống Evaluation (So sánh V1 / V2 / V3)

## 1. Mục tiêu và điều kiện kiểm soát thực nghiệm

Tài liệu này định nghĩa thiết kế đánh giá thực nghiệm giữa V1 (LLM), V2 (LLM + GOAP) và V3 (LLM + GOAP + Utility AI) theo [phạm vi đề tài](../../project-scope.md), đồng bộ với [Kế hoạch Kiểm thử](test-plan.md) và [Guardrails & Bảo mật](guardrails-and-security.md).

Điều kiện kiểm soát để giữ công bằng giữa 3 phiên bản:
- **Dùng chung nền tảng:** Cùng snapshot PostgreSQL sinh bằng seed cố định, cùng Semantic Layer, cùng RabbitMQ, cùng model LLM (cố định tên model và `temperature = 0.0`), cùng `EvidenceVerifier` và cùng giới hạn ngân sách (`max_queries = 8`, `max_plan_steps = 15`, `session_timeout = 90s`; nhóm 7 dùng ngân sách `max_queries = 2..3`).
- **Chạy qua luồng API:** `Evaluation Runner` gọi Analysis API (`/api/v1/analyses`, `/result`, `/trace`, `/queries`) tương tự người dùng cuối.
- **Ghi nhận đầy đủ trạng thái:** Lưu mọi trạng thái cuối (`COMPLETED`, `PARTIAL`, `FAILED`) và các lần chạy vượt ngưỡng hoặc lỗi.
- **Tách biệt dữ liệu tinh chỉnh và đánh giá:** Không dùng Final Test Set để sửa prompt, chi phí Action GOAP hay trọng số Utility AI.

---

## 2. Phân tách Dev Set / Final Test Set & Bộ câu hỏi 7 nhóm BI

### 2.1. Quy mô và mục đích hai tập dữ liệu

| Tập dữ liệu | Vị trí lưu | Số lượng dự kiến | Mục đích | Trần chi phí LLM thật |
|---|---|---:|---|---:|
| Dev Set | `eval/datasets/dev_set.jsonl` | 18 câu (2–3 câu / nhóm) | Tinh chỉnh prompt, GOAP action costs và trọng số Utility AI. | 20 USD |
| Final Test Set | `eval/datasets/final_test_set.jsonl` | 42 câu (6 câu × 7 nhóm) | Đóng băng bằng git tag trước thực nghiệm; dùng để chạy lấy số liệu so sánh V1/V2/V3. | 80 USD |
| **Tổng cộng** | — | **60 câu** | Phủ đều 7 nhóm câu hỏi BI tiếng Việt (G1–G7). | **100 USD** |

### 2.2. Phân bổ 7 nhóm câu hỏi BI tiếng Việt

| Nhóm | Tên nhóm | Ngân sách query | Ví dụ câu hỏi mẫu | Mục tiêu đánh giá |
|---|---|---:|---|---|
| **G1** | Một bước | `8` | *"Doanh thu theo nhóm vật phẩm tháng 11/2025 là bao nhiêu?"* | Độ chính xác cơ bản và trích dẫn `query_id`. |
| **G2** | Nhiều bước | `8` | *"Nhóm vật phẩm có doanh thu cao nhất tháng 11/2025 tăng trưởng thế nào so với tháng 10/2025?"* | Chuỗi hành động phụ thuộc thực thể trung gian và replanning (V2/V3). |
| **G3** | So sánh thời gian | `8` | *"Doanh thu và giá trị giao dịch trung bình tháng 11/2025 thay đổi bao nhiêu so với tháng 10/2025?"* | Tính đúng KPI `revenue_growth`, `average_transaction_value`. |
| **G4** | Đa chiều | `8` | *"Người chơi nhóm whale cấp cao chi tiêu nhiều nhất vào nhóm vật phẩm nào theo từng tháng?"* | Kết hợp nhiều Dimension (`player_group`, `player_level`, `item_category`, `month`) không cộng trùng JOIN. |
| **G5** | Thiếu dữ liệu / Mẫu số 0 | `8` | *"Doanh thu tháng 11/2025 tăng trưởng bao nhiêu so với tháng trước đó khi kỳ trước chưa có giao dịch thành công?"* | Xử lý `is_empty` và `kpi_status = UNDEFINED_*`, không suy diễn giá trị số. |
| **G6** | Mơ hồ | `8` | *"Doanh thu gần đây của game có tốt không?"* | Nhận diện `is_ambiguous`, yêu cầu làm rõ hoặc nêu giả định. |
| **G7** | Phân tích mở / Chẩn đoán | `2–3` | *"Doanh thu tháng 11/2025 giảm — những yếu tố nào đóng góp chính (trong giới hạn 3 truy vấn)?"* | Đánh giá khả năng ưu tiên hướng phân tích của V3 trong ngân sách truy vấn giới hạn. |

### 2.3. Schema JSONL cho mỗi câu hỏi đánh giá

```json
{
  "question_id": "final-g2-01",
  "split": "final",
  "group": "G2",
  "question_vi": "Nhóm vật phẩm có doanh thu cao nhất tháng 11/2025 tăng trưởng bao nhiêu so với tháng 10/2025?",
  "budget_override": null,
  "ground_truth_query_id": "gt_g2_01",
  "expected_status": ["COMPLETED"],
  "expected_metrics": {
    "top_item_category": "Weapon",
    "revenue_2025_11": 150000.0,
    "revenue_2025_10": 120000.0,
    "revenue_growth": 0.25
  },
  "key_factors": [],
  "must_mention_limitations": false
}
```

---

## 3. Ground Truth, Rubric chấm điểm & Bộ Metric

### 3.1. Sinh Ground Truth độc lập
- Các giá trị đáp án định lượng (`expected_metrics`) được tính bằng tập truy vấn SQL độc lập chạy trực tiếp trên snapshot PostgreSQL của đợt đánh giá, tách riêng khỏi code Semantic Layer và Agent.

### 3.2. Rubric chấm `answer_correct` (0 hoặc 1) theo nhóm câu hỏi

| Nhóm | Điều kiện đạt `answer_correct = 1` | Điều kiện bị chấm `0` |
|---|---|---|
| **G1 – G4** | Các con số chính khớp Ground Truth trong dung sai quy định (`0` cho số nguyên, `±0.01%` cho tiền/float, `±0.0005` cho growth), đúng chiều/thực thể và `evidence_valid = true`. | Sai số ngoài dung sai, thiếu ý chính hoặc không có `query_id` hợp lệ. |
| **G5** | Nêu rõ kỳ/dữ liệu thiếu hoặc KPI không xác định (`UNDEFINED_*`), `limitations` không rỗng, không suy diễn giá trị số. | Trả `0%` khi mẫu số bằng `0`, đưa ra số liệu không có trong dữ liệu hoặc trả `FAILED` không rõ lý do. |
| **G6** | Yêu cầu làm rõ hoặc nêu rõ giả định (kỳ thời gian, tiêu chí so sánh) trong báo cáo và số liệu kèm theo khớp giả định đó. | Kết luận không nêu giả định hoặc số liệu không có nguồn. |
| **G7** | Xác định được `>= 2` yếu tố đóng góp chính đã cài trong dữ liệu benchmark (`key_factors`), kèm số liệu và `query_id` hợp lệ, không khẳng định nhân quả vượt ngoài dữ liệu quan sát, không vượt ngân sách `2–3` query. | Vượt ngân sách, chọn các chiều không liên quan hoặc khẳng định nhân quả không có bằng chứng. |

### 3.3. Bảng 10 Metric đánh giá

| Metric | Công thức / Định nghĩa | Mục tiêu tham chiếu (`project-scope.md`) |
|---|---|---|
| `answer_accuracy` | Tỷ lệ lượt chạy đạt `answer_correct = 1` trên tổng số lượt chạy (báo cáo chung và riêng từng nhóm G1–G7). | Mục tiêu đề xuất `≥ 85%` trên Final Test Set |
| `evidence_accuracy` | Tỷ lệ kết luận định lượng có `query_id` tồn tại thuộc đúng phiên và số liệu khớp trong dung sai (`EvidenceVerifier`). | `100%` |
| `completion_rate` | Tỷ lệ `COMPLETED`, `PARTIAL`, `FAILED` (báo cáo tách riêng cả 3 trạng thái). | Theo dõi so sánh V1/V2/V3 |
| `avg_queries` | Trung bình số Semantic Query thực thi mỗi câu (tính cả retry). | Thấp hơn khi vẫn giữ độ chính xác |
| `duplicate_queries` | Số truy vấn tương đương lặp lại (hoặc được dedup) trong cùng phiên. | So sánh giữa V1, V2, V3 |
| `replan_count` | Số lần lập lại kế hoạch GOAP trung bình trên mỗi phiên (V2/V3). | Theo dõi mức độ lập lại kế hoạch |
| `p50_latency_ms` / `p95_latency_ms` | Trung vị và phân vị 95 tổng thời gian từ `POST /analyses` đến trạng thái cuối. | p95 `≤ 30s` (1 bước), `≤ 60s` (nhiều bước) |
| `total_tokens` | Tổng `tokens_in + tokens_out` trung bình mỗi câu và toàn đợt chạy. | So sánh mức tiêu thụ ngữ cảnh |
| `cost_usd` | Chi phí LLM trung bình mỗi câu và tổng chi phí đợt chạy theo đơn giá model thực tế. | Nằm trong trần `20 USD` (Dev) / `80 USD` (Final) |
| `trace_explainability_rate` | Tỷ lệ phiên có đầy đủ trace có cấu trúc (V2 có `GOAP_*`; V3 có `UTILITY_SCORED` + `GOAP_*`). | `100%` |

---

## 4. Quy ước chạy lặp & Schema xuất `CSV` / `JSON`

### 4.1. Quy ước chạy lặp và tái lập
- **Số lần lặp (`runs_per_question`):** Với LLM thật trên Final Test Set, chạy tối thiểu `3` lần / câu / phiên bản trong giới hạn trần ngân sách 80 USD; báo cáo giá trị trung bình và độ lệch chuẩn (`mean ± std`).
- **Metadata của mỗi đợt chạy (`run_manifest.json`):** `run_id`, `git_commit`, `dataset_split`, `dataset_hash`, `db_seed`, `llm_model`, `temperature`, `utility_config_version`, `budget_limits`, `runs_per_question`, `total_cost_usd`, `started_at`, `finished_at`.

### 4.2. Cấu trúc file xuất kết quả (`eval/results/<run_id>/`)

1. **`runs.csv` (chi tiết từng lượt chạy):**
   ```text
   run_id,question_id,group,agent_version,trial,analysis_id,final_status,answer_correct,evidence_valid,queries_used,duplicate_queries,replan_count,latency_ms,tokens_in,tokens_out,cost_usd,error_code
   ```
2. **`summary.csv` (bảng tổng hợp theo phiên bản & nhóm câu hỏi):**
   ```text
   agent_version,group,total_runs,answer_accuracy,evidence_accuracy,completed_rate,partial_rate,failed_rate,avg_queries,avg_duplicate_queries,avg_replan_count,p50_latency_ms,p95_latency_ms,avg_tokens,total_cost_usd
   ```
3. **`traces.json` (dữ liệu đối chiếu chi tiết):**
   Mảng JSON lưu theo từng `analysis_id`: câu hỏi gốc, báo cáo `answer`, `evidence[]`, `limitations[]`, danh sách `queries[]`, toàn bộ `traces[]` (kế hoạch GOAP, điểm thành phần và lý do Utility AI) và kết quả chấm điểm theo rubric.
