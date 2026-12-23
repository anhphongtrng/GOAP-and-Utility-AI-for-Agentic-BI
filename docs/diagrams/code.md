# Code Diagram — Thiết kế sơ bộ

Các Class Diagram dưới đây mô tả interface Python dự kiến. Tên lớp, kiểu dữ liệu và phương thức có thể điều chỉnh khi triển khai. Sơ đồ mô tả quan hệ sử dụng giữa các lớp, chưa phải API đã có trong code.

## 1. GOAP

```mermaid
classDiagram
    direction LR
    class WorldState {
        +facts
        +queries_used
        +update(result)
        +satisfies(goal) bool
    }
    class Goal {
        +conditions
    }
    class Action {
        +name
        +preconditions
        +effects
        +cost
        +is_applicable(state) bool
    }
    class GOAPPlanner {
        +plan(state, goal, actions) Plan
    }
    class Plan {
        +actions
        +total_cost
    }
    GOAPPlanner ..> WorldState : reads
    GOAPPlanner ..> Goal : targets
    GOAPPlanner ..> Action : evaluates
    GOAPPlanner ..> Plan : returns
    Plan --> Action : contains
```

Planner tìm chuỗi Action đạt Goal với chi phí thấp theo thuật toán đã chọn. Effects dùng khi mô phỏng kế hoạch. World State thực tế chỉ cập nhật sau khi nhận kết quả hành động. Orchestrator quyết định thời điểm lập lại kế hoạch.

## 2. Utility AI

```mermaid
classDiagram
    direction LR
    class AnalysisCandidate {
        +name
        +goal
        +estimated_cost
    }
    class UtilityConfig {
        +weights
        +normalize(value) float
    }
    class UtilityScorer {
        +score(candidate, state) UtilityScore
        +select(candidates, state) UtilityScore
    }
    class UtilityScore {
        +candidate
        +components
        +value
        +reason
    }
    UtilityScorer --> UtilityConfig : uses
    UtilityScorer ..> AnalysisCandidate : ranks
    UtilityScorer ..> UtilityScore : returns
    UtilityScore --> AnalysisCandidate : identifies
```

V3 lọc ứng viên không khả thi theo ngân sách và dữ liệu trước khi xếp hạng. UtilityScore lưu các điểm thành phần và lý do lựa chọn. Mục tiêu bắt buộc của câu hỏi được giữ nguyên khi chọn hướng bổ sung.

## 3. Semantic Layer

```mermaid
classDiagram
    direction LR
    class SemanticQuery {
        +measures
        +dimensions
        +filters
        +order_by
        +limit
    }
    class SemanticCatalog {
        +get_measure(name)
        +get_dimension(name)
        +get_kpi(name)
    }
    class QueryValidator {
        +validate(query, access) bool
    }
    class SQLGenerator {
        +generate(query) SQLStatement
    }
    class QueryEngine {
        +execute(query, access) QueryResult
    }
    class QueryResult {
        +query_id
        +rows
        +metadata
    }
    QueryEngine --> QueryValidator : validates via
    QueryValidator --> SemanticCatalog : checks against
    QueryEngine --> SQLGenerator : generates via
    SQLGenerator --> SemanticCatalog : resolves via
    QueryEngine ..> SemanticQuery : accepts
    QueryEngine ..> QueryResult : returns
```

Query Engine kiểm tra yêu cầu trước khi sinh và thực thi SQL có tham số bằng quyền đọc BI. SQLGenerator dùng danh mục tin cậy để ánh xạ trường. Lỗi validation hoặc timeout được trả về có cấu trúc qua Query Worker.

## 4. Agent Orchestrator

```mermaid
classDiagram
    direction LR
    class SessionCoordinator {
        +start(request)
        +on_query_result(event)
        +next_step(session)
    }
    class LLMAdapter {
        +interpret(question)
        +select_tool(context)
        +summarize(evidence)
    }
    class BudgetController {
        +check(session) bool
        +record_usage(usage)
    }
    class SessionStore {
        +load(analysis_id)
        +save(session)
    }
    class EventPublisher {
        +publish(event)
    }
    SessionCoordinator --> LLMAdapter : uses
    SessionCoordinator --> BudgetController : checks
    SessionCoordinator --> SessionStore : persists via
    SessionCoordinator --> EventPublisher : sends via
```

SessionCoordinator dùng LLM chọn công cụ ở V1, GOAP ở V2 và Utility AI kết hợp GOAP ở V3. Khi nhận kết quả truy vấn, Coordinator cập nhật trạng thái, kiểm tra ngân sách và quyết định tiếp tục hoặc tổng hợp báo cáo. Các lớp GOAP và Utility AI được mô tả ở mục 1–2.

## 5. Khi triển khai

- Giữ interface chung cho V1/V2/V3 và Semantic Layer.
- Bổ sung kiểu dữ liệu, exception và quan hệ sở hữu khi chốt code.
- Cập nhật sơ đồ theo class và test thực tế khi từng module hoàn thành.

Xem thêm [Component Diagram](component.md), [Container Diagram](container.md) và [trách nhiệm thành phần](../architecture.md).
