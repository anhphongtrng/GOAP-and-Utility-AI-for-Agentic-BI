# Đặc tả Thuật toán GOAP & Utility AI

## 1. Phạm vi và vai trò trong V1 / V2 / V3

Tài liệu này định nghĩa thiết kế thuật toán cho **GOAP Planner** (dùng ở **V2** và **V3**) và **Utility AI** (dùng ở **V3**), đồng bộ với [kiến trúc hệ thống](../../architecture.md), [sơ đồ lớp sơ bộ](../../diagrams/code.md), [Semantic Layer Catalog](../data-layer/semantic-catalog.md) và [trạng thái phiên](../system/analysis-session-state.md).

Ranh giới giữa ba phiên bản Agent:
- **V1 (LLM thuần):** Không dùng GOAP, không dùng Utility AI.
- **V2 (LLM + GOAP):** LLM phân tích câu hỏi thành `Goal`; GOAP lập kế hoạch bằng tập **Parameterized Actions** trên `WorldState` và lập lại kế hoạch (replanning) khi kết quả thực tế thay đổi.
- **V3 (LLM + GOAP + Utility AI):** Utility AI chấm điểm và xếp hạng các hướng phân tích khả thi trong ngân sách, chuyển hướng có điểm cao nhất thành `Goal` cho GOAP lập kế hoạch thực thi.

> **Lưu ý về tham số:** Các giá trị `cost` (GOAP) và trọng số `weights` (Utility AI) trong tài liệu này là **giá trị khởi đầu (baseline)** có đánh phiên bản cấu hình, dùng để tinh chỉnh trên **Dev Set** và đóng băng khi chạy thực nghiệm **Final Test Set**.

---

## 2. Schema `WorldState`, `Goal` và Tập Parameterized Actions

### 2.1. Tại sao dùng Parameterized GOAP?

GOAP mệnh đề thuần túy (chỉ dùng cờ boolean như `has_revenue = true`) không biểu diễn được các câu hỏi BI nhiều bước phụ thuộc giá trị trung gian (ví dụ: *"Nhóm vật phẩm có doanh thu cao nhất tháng 11 tăng trưởng bao nhiêu so với tháng 10?"* — chỉ sau khi truy vấn tháng 11 mới biết nhóm đứng đầu là `"Weapon"` để lọc tiếp tháng 10).

Vì vậy, `WorldState` được tách thành **3 vùng dữ liệu rõ ràng**:
1. **`facts` (Biểu diễn ký hiệu phục vụ lập kế hoạch):** Tập dữ kiện gọn, có thể hash để thuật toán tìm kiếm so sánh trạng thái và tránh duyệt lặp.
2. **`budget` (Tài nguyên còn lại):** Kiểm tra tính khả thi của từng hành động ngay trong `is_applicable(state)`.
3. **`artifacts` (Dữ liệu thực tế gắn `query_id`):** Chỉ được cập nhật từ kết quả thật (`QueryCompleted` / `QueryFailed`), **không** dùng làm khóa hash trong quá trình tìm kiếm kế hoạch.

### 2.2. Schema `WorldState` (lưu tại `app.analysis_sessions.world_state`)

```json
{
  "facts": {
    "intent_parsed": true,
    "ambiguous_question": false,
    "clarification_handled": false,
    "queried_slices": [
      "transactions|total_revenue|item_category|month=2025-11"
    ],
    "empty_slices": [],
    "failed_slices": [],
    "resolved_entities": {
      "top_item_category": "Weapon"
    },
    "computed_kpis": [],
    "diagnostic_dimensions_checked": [],
    "evidence_verified": false,
    "report_ready": false
  },
  "budget": {
    "queries_remaining": 7,
    "plan_steps_remaining": 14,
    "elapsed_ms": 1240,
    "session_timeout_ms": 90000
  },
  "artifacts": {
    "slice_to_query_id": {
      "transactions|total_revenue|item_category|month=2025-11": "99999999-8888-4777-8666-555555555555"
    },
    "slice_row_counts": {
      "transactions|total_revenue|item_category|month=2025-11": 3
    },
    "kpi_results": {}
  }
}
```

#### Quy ước khóa lát cắt (`SliceKey`)
Mỗi truy vấn Semantic Query được ánh xạ sang một chuỗi chuẩn hóa `SliceKey`:
```text
<fact_table>|<sorted_metrics>|<sorted_dimensions>|<sorted_canonical_filters>
```
Ví dụ: `transactions|total_revenue|item_category|month=2025-11`.
- Nếu `SliceKey` đã nằm trong `queried_slices`, Planner **không** sinh lại hành động truy vấn trùng (kết hợp với `query_hash` dedup trong `BudgetController`).
- `WorldState.effects` chỉ dùng để **mô phỏng** trong bộ lập kế hoạch; `WorldState` thật chỉ được cập nhật sau khi nhận sự kiện kết quả từ Worker hoặc bước tính cục bộ.

### 2.3. Schema `Goal`

`Goal` mô tả trạng thái đích mà `WorldState.satisfies(goal)` phải thỏa mãn:

```json
{
  "goal_id": "g_top_category_growth",
  "required_slices": [
    "transactions|total_revenue|item_category|month=2025-11",
    "transactions|total_revenue|none|item_category=${top_item_category}&month=2025-10"
  ],
  "required_kpis": [
    "revenue_growth:item_category=${top_item_category}:2025-11_vs_2025-10"
  ],
  "required_diagnostic_dimensions": [],
  "require_report_ready": true,
  "allow_partial_on_missing_data": true
}
```

- Các biến giữ chỗ dạng `${top_item_category}` được gắn giá trị động ngay khi `resolved_entities["top_item_category"]` có trong `WorldState` thật (kích hoạt replanning nếu cần).

---

### 2.4. Tập Parameterized Actions (7 hành động chuẩn)

Mọi hành động truy vấn dữ liệu đều phát `SemanticQuery` hợp lệ theo [Semantic Layer Catalog](../data-layer/semantic-catalog.md) (Single-Fact-Per-Query, không sinh SQL tùy ý).

| # | Tên Action & Tham số | Loại | Preconditions (`is_applicable`) | Effects (mô phỏng kế hoạch) | Cost khởi đầu |
|---|---|---|---|---|---|
| 1 | `QueryMetricSlice(fact, metrics, dims, filters)` | Truy vấn (MQ) | `intent_parsed == true`; `slice_key ∉ queried_slices ∪ failed_slices`; `queries_remaining >= 1`; tổ hợp hợp lệ theo Semantic Catalog. | Thêm `slice_key` vào `queried_slices`; `queries_remaining -= 1`. | `1.0` *(+`0.2` mỗi bảng Dimension JOIN)* |
| 2 | `ExtractTopEntity(source_slice, dimension, rank_metric, target_key)` | Cục bộ (0 query) | `source_slice ∈ queried_slices`; `source_slice ∉ empty_slices`; `target_key ∉ resolved_entities`. | Đặt `resolved_entities[target_key] = <resolved>`. | `0.1` |
| 3 | `QueryPriorPeriod(fact, metrics, prior_period, entity_key=None, base_filters=[])` | Truy vấn (MQ) | Nếu có `entity_key` thì `entity_key ∈ resolved_entities`; `prior_slice ∉ queried_slices ∪ failed_slices`; `queries_remaining >= 1`. | Thêm `prior_slice` vào `queried_slices`; `queries_remaining -= 1`. | `1.0` |
| 4 | `ComputeDerivedKPI(kpi_name, curr_slice, prior_slice=None)` | Cục bộ (0 query, dùng `KPICalculator` của Semantic Layer) | `curr_slice ∈ queried_slices`; nếu `kpi_name == "revenue_growth"` thì `prior_slice ∈ queried_slices`; `kpi_key ∉ computed_kpis`. | Thêm `kpi_key` vào `computed_kpis` (kèm `kpi_status` khi thực thi thật). | `0.1` |
| 5 | `DrillDownDimension(fact, metric, dimension, period, filters=[])` | Truy vấn (MQ) | `intent_parsed == true`; `dimension ∉ diagnostic_dimensions_checked`; `dimension` tương thích `fact`; `queries_remaining >= 1`. | Thêm `slice_key` vào `queried_slices`; thêm `dimension` vào `diagnostic_dimensions_checked`; `queries_remaining -= 1`. | `1.2` |
| 6 | `HandleAmbiguity(strategy)` *(strategy: `"clarify"` \| `"assume_latest_period"`)* | Cục bộ (0 query) | `ambiguous_question == true`; `clarification_handled == false`. | `clarification_handled = true`; `ambiguous_question = false`. | `0.2` |
| 7 | `VerifyAndSynthesizeReport(required_slices, required_kpis)` | Cục bộ + 1 LLM | Mọi `required_slices` thuộc `queried_slices` (hoặc `empty_slices` khi `allow_partial_on_missing_data == true`); mọi `required_kpis` thuộc `computed_kpis`; `ambiguous_question == false`. | `evidence_verified = true`; `report_ready = true`. | `0.5` |

### 2.5. Ánh xạ 7 nhóm câu hỏi BI sang chuỗi Action mẫu

| Nhóm câu hỏi BI | Chuỗi Action GOAP điển hình | Số query |
|---|---|---|
| 1. Một bước | `QueryMetricSlice` → `VerifyAndSynthesizeReport` | 1 |
| 2. Nhiều bước | `QueryMetricSlice(T11)` → `ExtractTopEntity` → `QueryPriorPeriod(T10, top)` → `ComputeDerivedKPI` → `VerifyAndSynthesizeReport` | 2 |
| 3. So sánh thời gian | `QueryMetricSlice(T11)` → `QueryPriorPeriod(T10)` → `ComputeDerivedKPI(revenue_growth)` → `VerifyAndSynthesizeReport` | 2 *(hoặc 1 nếu gom 2 tháng)* |
| 4. Đa chiều | `QueryMetricSlice(dims=[item_category, month], filter=player_level)` → `VerifyAndSynthesizeReport` | 1 |
| 5. Thiếu dữ liệu | `QueryMetricSlice(T10)` *(trả rỗng/0)* → `ComputeDerivedKPI` *(trả `UNDEFINED_*`)* → `VerifyAndSynthesizeReport` (`PARTIAL` / nêu thiếu dữ liệu) | 1 |
| 6. Mơ hồ | `HandleAmbiguity` → *(tùy chiến lược: trả yêu cầu làm rõ hoặc `QueryMetricSlice` với giả định minh bạch)* → `VerifyAndSynthesizeReport` | 0–1 |
| 7. Phân tích mở / Chẩn đoán (V3) | Utility AI chọn top chiều (vd `item_category`, `player_group`) → `DrillDownDimension(item_category)` → `DrillDownDimension(player_group)` → `VerifyAndSynthesizeReport` | 2–3 |

---

## 3. Thuật toán lập kế hoạch GOAP & Cơ chế Replanning

### 3.1. Thuật toán tìm kiếm: Forward A\* (A-Star)

GOAP Planner sử dụng **Forward A\*** tìm từ trạng thái hiện tại `WorldState` đến trạng thái thỏa mãn `Goal`. Chọn Forward A\* thay vì Backward Chaining vì mỗi bước mở rộng có thể kiểm tra ngay ràng buộc `budget.queries_remaining` và các thực thể đã giải (`resolved_entities`).

#### Hàm chi phí & Heuristic
Với mỗi node $n$ trong hàng đợi ưu tiên (`heapq`):
$$f(n) = g(n) + h(n)$$

- $g(n)$: tổng `cost` của các Action từ trạng thái bắt đầu đến $n$.
- $h(n)$ (**admissible heuristic** — không bao giờ vượt quá chi phí thực tế tối thiểu, đảm bảo A\* tìm được kế hoạch tối ưu chi phí):
  - $+1.0$ cho mỗi `required_slice` chưa có trong `queried_slices` (và chưa bị bỏ qua theo `empty_slices`).
  - $+1.0$ cho mỗi `required_diagnostic_dimension` chưa có trong `diagnostic_dimensions_checked`.
  - $+0.1$ cho mỗi `required_kpi` chưa có trong `computed_kpis`.
  - $+0.5$ nếu `require_report_ready == true` và `report_ready == false`.
- **Tie-breaking tất định (Deterministic):** Khi hai node có cùng $f(n)$, ưu tiên lần lượt theo: (1) $h(n)$ nhỏ hơn, (2) số Action ít hơn, (3) thứ tự từ điển của tên Action. Điều này đảm bảo kế hoạch sinh ra **tái lập 100%** giữa các lần chạy kiểm thử và thực nghiệm.
- **Tránh lặp trạng thái (Closed Set):** Khóa nhận diện node là hash bất biến của `(facts_canonical, queries_remaining)` — chỉ giữ đường đi có $g(n)$ nhỏ nhất đến mỗi trạng thái.

### 3.2. Giới hạn an toàn của Planner

| Tham số | Giá trị khởi đầu | Ý nghĩa & Hành vi khi chạm giới hạn |
|---|---|---|
| `max_plan_depth` | `10` actions | Độ dài tối đa của 1 kế hoạch đơn lẻ. |
| `max_expanded_nodes` | `256` nodes | Chặn bùng nổ tổ hợp tìm kiếm; chạm ngưỡng trả `PLANNER_LIMIT_EXCEEDED`. |
| `planner_timeout_ms` | `500` ms | Thời gian tối đa cho 1 lần gọi `GOAPPlanner.plan()`. |
| `max_replan_count` | `3` lần / phiên | Chống vòng lặp lập kế hoạch lại vô hạn trong một phiên. |
| `max_plan_steps` | `15` bước / phiên | Tổng số bước lập kế hoạch & thực thi tối đa theo [giới hạn hệ thống](../system/system-functions-and-limits.md). |

#### Kiểu trả về `PlanResult`
- `status`: `"FOUND"` | `"NO_PLAN_FOUND"` | `"PLANNER_LIMIT_EXCEEDED"`.
- `actions`: danh sách các Action có tham số đã gắn cụ thể.
- `total_cost`, `expanded_nodes`, `elapsed_ms`, `reason` (ghi khi không tìm thấy kế hoạch).

---

### 3.3. Vòng lặp thực thi và Replanning

```mermaid
flowchart TD
    S["WorldState hiện tại + Goal"] --> P["GOAPPlanner.plan()"]
    P -->|FOUND| E["Thực thi Action đầu tiên"]
    P -->|NO_PLAN_FOUND / LIMIT| F["Kiểm tra bằng chứng hiện có"]
    E --> R["Nhận kết quả thật<br/>(QueryCompleted / QueryFailed / Local)"]
    R --> U["Cập nhật WorldState thật & Budget"]
    U --> G{"Thỏa mãn Goal?"}
    G -->|Có| Done["Hoàn tất (COMPLETED)"]
    G -->|Chưa| RC{"Cần Replan?"}
    RC -->|Không| Next["Chạy Action tiếp theo trong kế hoạch"]
    Next --> E
    RC -->|Có & còn hạn mức replan| P
    RC -->|Hết hạn mức replan/ngân sách| F
    F -->|Có bằng chứng hữu ích| Partial["Tổng hợp báo cáo PARTIAL"]
    F -->|Không có bằng chứng| Failed["Kết thúc FAILED"]
```

### 3.4. Sáu điều kiện kích hoạt Replanning

Orchestrator chỉ cập nhật `WorldState` từ **kết quả thực tế** và kích hoạt `GOAP_REPLANNED` khi gặp một trong các tình huống sau:

| # | Sự kiện thực tế | Cập nhật `WorldState` | Hành động Replanning |
|---|---|---|---|
| 1 | **Giải được thực thể động** (sau `ExtractTopEntity`, vd `top_item_category = "Weapon"`) | Ghi vào `resolved_entities` | Thay thế biến giữ chỗ `${top_item_category}` vào `Goal` và lập kế hoạch bước truy vấn kỳ trước cụ thể. |
| 2 | **Kết quả truy vấn rỗng (`is_empty == true`)** | Thêm `slice_key` vào `empty_slices` | Bỏ qua các bước phụ thuộc (vd `ExtractTopEntity` / `QueryPriorPeriod` không còn khả thi), replan chuyển sang `VerifyAndSynthesizeReport` để báo cáo thiếu dữ liệu (`COMPLETED` hoặc `PARTIAL`). |
| 3 | **KPI không xác định (`UNDEFINED_*`, chia 0 / thiếu kỳ trước)** | Ghi `kpi_key` vào `computed_kpis` kèm `kpi_status` | Không retry vô ích; tiếp tục/replan sang tổng hợp báo cáo nêu rõ trạng thái KPI không xác định. |
| 4 | **Nhận `QueryFailed`** | Thêm `slice_key` vào `failed_slices`, cập nhật `queries_remaining` (tính cả retry) | Replan tìm đường thay thế né `failed_slices` (nếu có); nếu `NO_PLAN_FOUND` → chuyển sang `PARTIAL` (khi đã có bằng chứng) hoặc `FAILED`. |
| 5 | **Ngân sách bị hụt ngoài dự kiến** (do retry tiêu hao thêm query) | Giảm `queries_remaining` thực tế | Kiểm tra kế hoạch còn lại: nếu số query dự kiến > `queries_remaining` → replan chọn nhánh ngắn hơn hoặc dừng sớm tổng hợp `PARTIAL`. |
| 6 | **Chạm trần `max_replan_count = 3` hoặc `max_plan_steps = 15`** | Đánh dấu hết hạn mức lập kế hoạch | Dừng replanning, ghi trace `REPLAN_LIMIT_REACHED`, chuyển ngay sang `PARTIAL` hoặc `FAILED`. |

### 3.5. Schema Trace của GOAP (lưu tại `app.analysis_traces`)

Mỗi lần lập kế hoạch hoặc lập lại kế hoạch đều ghi bản ghi có cấu trúc (`event_type = "GOAP_PLANNED"` hoặc `"GOAP_REPLANNED"`):

```json
{
  "replan_index": 1,
  "trigger_reason": "ENTITY_RESOLVED:top_item_category=Weapon",
  "status": "FOUND",
  "total_cost": 1.6,
  "expanded_nodes": 6,
  "elapsed_ms": 2,
  "planned_actions": [
    {"name": "QueryPriorPeriod", "params": {"fact": "transactions", "prior_period": "2025-10", "item_category": "Weapon"}, "cost": 1.0},
    {"name": "ComputeDerivedKPI", "params": {"kpi_name": "revenue_growth"}, "cost": 0.1},
    {"name": "VerifyAndSynthesizeReport", "params": {}, "cost": 0.5}
  ]
}
```

---

## 4. Thiết kế Utility AI (dành cho Agent V3)

### 4.1. Vai trò và thời điểm kích hoạt

Trong V3, **Utility AI** đứng ngay trước **GOAP Planner**:
- Mục tiêu **bắt buộc** của câu hỏi luôn được giữ nguyên, không bị Utility AI loại bỏ.
- Khi câu hỏi có **nhiều hướng phân tích ứng viên (`AnalysisCandidate`)** nhưng ngân sách truy vấn/thời gian có hạn — đặc biệt là **câu hỏi phân tích mở / chẩn đoán** (vd: *"Doanh thu tháng 11 giảm — những yếu tố nào đóng góp chính trong giới hạn 2–3 truy vấn?"*) hoặc khi cần chọn nhánh thay thế sau `QueryFailed` — `UtilityScorer` lọc, chấm điểm, xếp hạng và chuyển hướng tối ưu thành `Goal` cho GOAP lập kế hoạch.

### 4.2. Bước 1 — Bộ lọc khả thi cứng (Hard Feasibility Filter)

Trước khi chấm điểm, `UtilityScorer` loại ngay các ứng viên vi phạm bất kỳ điều kiện cứng nào:

| Điều kiện loại | `rejection_reason` |
|---|---|
| `estimated_queries > state.budget.queries_remaining` | `INSUFFICIENT_QUERY_BUDGET` |
| `estimated_latency_ms > (session_timeout_ms - elapsed_ms)` | `INSUFFICIENT_TIME_BUDGET` |
| Tổ hợp Measure/Dimension không hợp lệ theo Semantic Catalog | `INVALID_SEMANTIC_COMBINATION` |
| Lát cắt đã nằm trong `queried_slices ∪ empty_slices ∪ failed_slices` | `ALREADY_CHECKED_OR_FAILED` |

> Mọi ứng viên bị loại vẫn được ghi vào trace với `feasible: false` và `rejection_reason` để phục vụ giải thích và kiểm thử.

### 4.3. Bước 2 — Bốn tiêu chí thành phần & Chuẩn hóa về $[0, 1]$

Mỗi ứng viên khả thi $c$ tại trạng thái $s$ được chấm 4 điểm thành phần chuẩn hóa về đoạn $[0, 1]$:

| Ký hiệu | Tiêu chí | Công thức / Quy tắc chuẩn hóa $[0, 1]$ |
|---|---|---|
| $u_{\text{rel}}(c, s)$ | **Mức liên quan** (*Relevance*) | Mức khớp giữa chỉ số/chiều của ứng viên với intent câu hỏi (vd: câu chẩn đoán doanh thu → phân rã `item_category`, `player_group`, tách `buyer_count` × `average_transaction_value` đạt `0.85–1.0`; chiều phụ như `total_playtime` đạt `0.5–0.65`). |
| $u_{\text{evid}}(c, s)$ | **Nhu cầu bằng chứng** (*Evidence Need*) | `1.0` nếu bổ sung góc nhìn hoàn toàn mới chưa có trong `diagnostic_dimensions_checked`; giảm theo hệ số suy giảm (diminishing returns, vd `0.4`) nếu nhóm bằng chứng tương tự đã được kiểm tra. |
| $u_{\text{cost}}(c, s)$ | **Hiệu quả chi phí** (*Cost Efficiency*) | $u_{\text{cost}}(c, s) = 1 - \operatorname{clamp}\!\left(\dfrac{\text{estimated\_queries}(c)}{\max(1,\; \text{queries\_remaining}(s))},\; 0,\; 1\right)$. Hướng tốn ít query so với ngân sách còn lại đạt điểm cao hơn. |
| $u_{\text{risk}}(c, s)$ | **Độ tin cậy / Rủi ro thấp** (*Low Risk*) | `1.0` nếu nguồn dữ liệu sạch; giảm xuống `0.5` nếu liên quan chiều có nhiều ô thưa/rỗng tiềm ẩn, và `0.2` nếu bảng fact tương ứng vừa gặp `QueryFailed` trong phiên. |

### 4.4. Bước 3 — Hàm tổng hợp, Trọng số khởi đầu & Chuyển thành `Goal`

$$U(c, s) = w_{\text{rel}} \cdot u_{\text{rel}} + w_{\text{evid}} \cdot u_{\text{evid}} + w_{\text{cost}} \cdot u_{\text{cost}} + w_{\text{risk}} \cdot u_{\text{risk}}$$

Với $\sum w_i = 1.0$, điểm tổng $U(c, s) \in [0, 1]$.

#### Bộ trọng số khởi đầu (`utility_config_version = "v1.0-baseline"`)

| Tham số | Giá trị khởi đầu | Lý do ưu tiên |
|---|---|---|
| `w_rel` | `0.35` | Đảm bảo hướng phân tích bám sát đúng câu hỏi người dùng. |
| `w_evid` | `0.30` | Ưu tiên thu thập bằng chứng mới có giá trị giải thích cao, tránh lặp góc nhìn. |
| `w_cost` | `0.25` | Tối ưu lợi ích trên từng truy vấn khi ngân sách bị giới hạn (2–3 query). |
| `w_risk` | `0.10` | Hạn chế chọn nhánh dễ trả rỗng hoặc lỗi lặp lại. |

#### Quy tắc chọn & Tie-breaking tất định
1. Xếp hạng các ứng viên `feasible == true` giảm dần theo $U(c, s)$.
2. Khi bằng điểm: ưu tiên (1) `estimated_queries` nhỏ hơn, (2) `u_rel` cao hơn, (3) thứ tự từ điển `candidate_id`.
3. Chuyển ứng viên hạng nhất `selected_candidate` thành `Goal` cụ thể và đưa cho `GOAPPlanner.plan()`. Nếu không còn ứng viên nào khả thi → Orchestrator dừng thu thập thêm và chuyển sang tổng hợp bằng chứng hiện có (`COMPLETED` hoặc `PARTIAL`).

### 4.5. Schema Trace của Utility AI (`event_type = "UTILITY_SCORED"`)

```json
{
  "utility_config_version": "v1.0-baseline",
  "weights": {
    "relevance": 0.35,
    "evidence_need": 0.30,
    "cost_efficiency": 0.25,
    "low_risk": 0.10
  },
  "queries_remaining": 3,
  "selected_candidate_id": "cand_breakdown_item_category",
  "selected_reason": "Điểm tổng cao nhất (0.8992): liên quan trực tiếp đến doanh thu, chưa kiểm tra chiều item_category và chỉ tốn 1/3 truy vấn còn lại.",
  "candidates": [
    {
      "candidate_id": "cand_breakdown_item_category",
      "name": "Phân rã doanh thu theo nhóm vật phẩm (T11 vs T10)",
      "estimated_queries": 1,
      "feasible": true,
      "rejection_reason": null,
      "components": {
        "relevance": 0.95,
        "evidence_need": 1.0,
        "cost_efficiency": 0.6667,
        "low_risk": 1.0
      },
      "total_score": 0.8992
    },
    {
      "candidate_id": "cand_full_multi_fact_deep_dive",
      "name": "Kiểm tra toàn bộ 4 chiều và cả sessions",
      "estimated_queries": 4,
      "feasible": false,
      "rejection_reason": "INSUFFICIENT_QUERY_BUDGET",
      "components": null,
      "total_score": null
    }
  ]
}
```

---

## 5. Kiểm thử bắt buộc

- **`@pytest.mark.unit` (GOAP):**
  - Tìm kế hoạch tối ưu chi phí cho đủ 7 nhóm câu hỏi BI; xác nhận tie-breaking tất định.
  - Cập nhật `WorldState` thật sau `ExtractTopEntity` → kích hoạt replan với giá trị `${top_item_category}` cụ thể.
  - Replanning khi nhận `is_empty == true`, KPI `UNDEFINED_*`, `QueryFailed`, hụt ngân sách do retry, và dừng an toàn khi chạm `max_replan_count = 3` / `max_plan_steps = 15` / `max_expanded_nodes = 256`.
- **`@pytest.mark.unit` (Utility AI):**
  - Bộ lọc cứng loại đúng ứng viên vượt `queries_remaining`, vượt `session_timeout_ms`, sai Semantic Catalog hoặc đã kiểm tra; vẫn ghi đầy đủ vào trace.
  - Chuẩn hóa điểm thành phần trong `[0, 1]`, tổng điểm khớp công thức và tie-breaking tất định.
  - Khi siết ngân sách xuống còn 2–3 truy vấn trên câu hỏi phân tích mở, `UtilityScorer` đổi ưu tiên sang hướng lợi ích/chi phí cao nhất (khác với thứ tự mù ngân sách).
- **`@pytest.mark.e2e`:**
  - So sánh cùng câu hỏi trên V1, V2, V3 với Mock LLM: V1 không ghi `GOAP_*`/`UTILITY_SCORED`, V2 ghi `GOAP_*`, V3 ghi cả `UTILITY_SCORED` và `GOAP_*` đầy đủ trong `GET /api/v1/analyses/{id}/trace`.
