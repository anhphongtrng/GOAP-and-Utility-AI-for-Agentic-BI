"""Unit test cho bộ sinh SQL tham số hóa (`SQLGenerator`).

Kiểm tra mọi quy tắc sinh SQL PostgreSQL (`asyncpg` `$1, $2, ...`) không cần DB:
- 100% tham số hóa: giá trị bộ lọc nằm trong `params`, không bao giờ nội suy vào chuỗi SQL.
- Tự động chèn `t.status = 'SUCCESS'` cho `rpg.transactions` và không chèn cho `rpg.sessions`.
- Chỉ `INNER JOIN` bảng dimension khi cần và không lặp bảng khi dùng chung `player_group` + `player_level`.
- 3 KPI đơn kỳ dùng `::NUMERIC / NULLIF(..., 0)` chống chia 0; `revenue_growth` dùng `FILTER (WHERE ...)`
  và trả kèm `curr_revenue`, `prev_revenue`.
- Chèn `HAVING COUNT(*) > 0` khi không có `GROUP BY`, `ORDER BY ... NULLS LAST`, `LIMIT query.limit + 1`,
  và chuyển chuỗi `date` sang `datetime.date` cho `asyncpg`.
"""

from __future__ import annotations

from datetime import date

import pytest

from src.semantic_layer.models import OrderBy, PeriodComparison, QueryFilter, SemanticQuery
from src.semantic_layer.sql_generator import SQLGenerator
from src.semantic_layer.validator import QueryValidator

pytestmark = pytest.mark.unit


def _generate(query: SemanticQuery) -> tuple[str, list[object], int]:
    """Hàm tiện ích chạy tuần tự `QueryValidator` → `SQLGenerator`."""
    validated = QueryValidator().validate(query)
    generated = SQLGenerator().generate(validated)
    return generated.sql, generated.params, generated.limit_applied


def test_transactions_always_injects_success_filter_and_having_when_no_group_by() -> None:
    """Truy vấn tổng hợp không chiều trên `transactions` luôn có `t.status = 'SUCCESS'` và `HAVING COUNT(*) > 0`."""
    sql, params, limit_applied = _generate(
        SemanticQuery(
            measures=["total_revenue", "buyer_count"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
            limit=50,
        )
    )

    assert "FROM rpg.transactions t" in sql
    assert "INNER JOIN" not in sql
    assert "t.status = 'SUCCESS'" in sql
    assert "t.month = $1" in sql
    assert "2025-11" not in sql  # 100% tham số hóa, không nội suy vào SQL
    assert "GROUP BY" not in sql
    assert "HAVING COUNT(*) > 0" in sql
    assert "LIMIT $2" in sql
    assert params == ["2025-11", 51]  # limit + 1 để phát hiện truncated
    assert limit_applied == 50


def test_sessions_has_no_status_filter_and_supports_average_session_duration() -> None:
    """Truy vấn `sessions` không chèn `status = 'SUCCESS'` và bọc `NULLIF` cho `average_session_duration`."""
    sql, params, _ = _generate(
        SemanticQuery(
            measures=["total_playtime", "session_count"],
            kpis=["average_session_duration"],
            dimensions=["player_group"],
            filters=[QueryFilter(field="date", op="BETWEEN", value=["2025-11-01", "2025-11-30"])],
            order_by=[OrderBy(field="average_session_duration", direction="DESC")],
            limit=20,
        )
    )

    assert "FROM rpg.sessions s" in sql
    assert "status = 'SUCCESS'" not in sql
    assert "INNER JOIN rpg.players p ON p.player_id = s.player_id" in sql
    assert "s.session_date BETWEEN $1 AND $2" in sql
    assert (
        "(COALESCE(SUM(s.duration_seconds), 0))::NUMERIC / NULLIF(COUNT(s.session_id), 0) AS average_session_duration"
        in sql
    )
    assert "GROUP BY p.player_group" in sql
    assert "HAVING COUNT(*) > 0" not in sql
    assert "ORDER BY average_session_duration DESC NULLS LAST" in sql
    # asyncpg bắt buộc tham số cột DATE phải là đối tượng datetime.date
    assert params == [date(2025, 11, 1), date(2025, 11, 30), 21]


def test_joins_are_deduplicated_when_using_player_group_and_player_level() -> None:
    """Dùng đồng thời `player_group` và `player_level` vẫn chỉ `INNER JOIN rpg.players p` đúng 1 lần."""
    sql, params, _ = _generate(
        SemanticQuery(
            measures=["total_revenue"],
            dimensions=["player_group", "player_level", "item_category"],
            filters=[QueryFilter(field="player_group", op="IN", value=["whale", "casual"])],
        )
    )

    assert sql.count("INNER JOIN rpg.players p ON p.player_id = t.player_id") == 1
    assert sql.count("INNER JOIN rpg.items i ON i.item_id = t.item_id") == 1
    assert "p.player_group = ANY($1)" in sql
    assert params == [["whale", "casual"], 101]


def test_revenue_growth_generates_period_filter_with_curr_and_prev_revenue() -> None:
    """`revenue_growth` sinh `FILTER (WHERE ...)` cho cả `curr_revenue`, `prev_revenue` và measure đi kèm."""
    sql, params, _ = _generate(
        SemanticQuery(
            measures=["buyer_count"],
            kpis=["revenue_growth"],
            dimensions=["item_category"],
            period_comparison=PeriodComparison(dimension="month", current="2025-12", prior="2025-11"),
            order_by=[OrderBy(field="revenue_growth", direction="DESC")],
            limit=10,
        )
    )

    assert "t.month IN ($1, $2)" in sql
    assert "COUNT(DISTINCT t.player_id) FILTER (WHERE t.month = $1) AS buyer_count" in sql
    assert "COALESCE(SUM(t.total_amount) FILTER (WHERE t.month = $1), 0) AS curr_revenue" in sql
    assert "COALESCE(SUM(t.total_amount) FILTER (WHERE t.month = $2), 0) AS prev_revenue" in sql
    assert "NULLIF(COALESCE(SUM(t.total_amount) FILTER (WHERE t.month = $2), 0), 0) AS revenue_growth" in sql
    assert "ORDER BY revenue_growth DESC NULLS LAST" in sql
    assert params == ["2025-12", "2025-11", 11]


def test_period_comparison_with_date_dimension_converts_to_date_objects() -> None:
    """`period_comparison` theo `date` chuyển cả `current` và `prior` sang `datetime.date` cho `asyncpg`."""
    sql, params, _ = _generate(
        SemanticQuery(
            kpis=["revenue_growth"],
            period_comparison=PeriodComparison(dimension="date", current="2025-11-12", prior="2025-11-05"),
        )
    )

    assert "t.tx_date IN ($1, $2)" in sql
    assert params == [date(2025, 11, 12), date(2025, 11, 5), 101]


def test_single_period_kpi_with_period_comparison_filters_to_current_period() -> None:
    """Khi hỏi đồng thời KPI đơn kỳ và `revenue_growth`, KPI đơn kỳ chỉ tính cho kỳ `current`."""
    sql, _, _ = _generate(
        SemanticQuery(
            kpis=["revenue_per_buyer", "revenue_growth"],
            period_comparison=PeriodComparison(dimension="month", current="2025-12", prior="2025-11"),
        )
    )

    assert (
        "(COALESCE(SUM(t.total_amount) FILTER (WHERE t.month = $1), 0))::NUMERIC "
        "/ NULLIF(COUNT(DISTINCT t.player_id) FILTER (WHERE t.month = $1), 0) AS revenue_per_buyer"
    ) in sql
