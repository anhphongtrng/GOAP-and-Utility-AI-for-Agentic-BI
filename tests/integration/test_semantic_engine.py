"""Integration test cho Semantic Layer trên PostgreSQL thật (`@pytest.mark.integration`).

Nạp bộ dữ liệu chuẩn `mini` (`tests/fixtures/bi_sample.py`) bằng tài khoản `migrator`,
sau đó chạy trọn luồng `QueryValidator → SQLGenerator → QueryEngine (bi_readonly) → ResultFormatter`
và đối chiếu 100% khớp với toàn bộ đáp án tính tay `EXPECTED_NOV_2025*` và `EXPECTED_REVENUE_GROWTH`:
- Loại bỏ giao dịch `FAILED` (`tx-001`, `tx-005`).
- Anti-Fanout tách riêng `transactions` và `sessions` (`p1` có 2 tx × 2 sessions).
- Kết quả rỗng hợp lệ (`2025-09` → `COMPLETED`, `is_empty=True`, `rows=[]`).
- KPI chia 0 (`new` / `2025-10`), kỳ trước = 0 (`UNDEFINED_ZERO_PRIOR_PERIOD`),
  thiếu kỳ trước (`UNDEFINED_MISSING_PRIOR_PERIOD`) và phát hiện `truncated=True`.

Lưu ý: Nếu PostgreSQL chưa chạy ở môi trường hiện tại (chưa bật Docker), bộ test tự động
`pytest.skip(...)` với hướng dẫn rõ ràng để không làm gãy CI không có service PostgreSQL.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from dotenv import load_dotenv

from src.database.seed import generate_dataset, load_to_postgres
from src.semantic_layer.engine import QueryEngine
from src.semantic_layer.formatter import ResultFormatter
from src.semantic_layer.models import KPIStatus, OrderBy, PeriodComparison, QueryFilter, QueryResult, SemanticQuery
from tests.fixtures.bi_sample import (
    EXPECTED_NOV_2025,
    EXPECTED_NOV_2025_BY_DATE,
    EXPECTED_NOV_2025_BY_ITEM_CATEGORY,
    EXPECTED_NOV_2025_BY_PLAYER_GROUP,
    EXPECTED_REVENUE_GROWTH,
)

pytestmark = pytest.mark.integration


def _get_required_urls() -> tuple[str, str]:
    """Đọc 2 URL DB (`migrator` và `bi_readonly`); skip nếu môi trường chưa cấu hình."""
    load_dotenv()
    migrator_url = os.environ.get("DATABASE_URL_MIGRATOR", "").strip()
    readonly_url = os.environ.get("DATABASE_URL_BI_READONLY", "").strip()
    if not migrator_url or not readonly_url:
        pytest.skip(
            "Thiếu DATABASE_URL_MIGRATOR hoặc DATABASE_URL_BI_READONLY — "
            "hãy tạo `.env` và chạy `docker compose up -d postgres` + `alembic upgrade head`."
        )
    return migrator_url, readonly_url


@pytest.fixture(scope="module")
def seeded_readonly_url() -> str:
    """Nạp profile `mini` (`bi_sample.py`) đúng 1 lần cho cả module; skip ngay nếu Postgres chưa chạy."""
    migrator_url, readonly_url = _get_required_urls()
    dataset = generate_dataset("mini", seed=42)

    try:
        load_to_postgres(dataset, migrator_url, truncate=True)
    except Exception as exc:
        pytest.skip(
            "PostgreSQL chưa sẵn sàng cho integration test "
            f"(hãy chạy `docker compose up -d postgres` và `alembic upgrade head`): {exc}"
        )

    return readonly_url


@pytest.fixture
async def seeded_engine(seeded_readonly_url: str) -> AsyncIterator[QueryEngine]:
    """Mở `QueryEngine(bi_readonly)` sạch trên dữ liệu `mini` đã nạp."""
    async with QueryEngine(seeded_readonly_url) as engine:
        yield engine


async def _run_query(engine: QueryEngine, query: SemanticQuery, query_id: str) -> QueryResult:
    """Chạy trọn đường ống `QueryEngine.execute_raw()` → `ResultFormatter.format()`."""
    raw = await engine.execute_raw(query)
    return ResultFormatter().format(raw, query_id)


async def test_nov_2025_overall_matches_expected_without_fanout_or_failed(seeded_engine: QueryEngine) -> None:
    """Đối chiếu tổng tháng `2025-11` trên cả `transactions` và `sessions` khớp 100% `EXPECTED_NOV_2025`."""
    tx_res = await _run_query(
        seeded_engine,
        SemanticQuery(
            measures=["total_revenue", "buyer_count", "transaction_count"],
            kpis=["revenue_per_buyer", "average_transaction_value"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
        ),
        "int-nov-tx",
    )
    assert tx_res.status == "COMPLETED"
    assert tx_res.metadata.row_count == 1
    assert tx_res.metadata.is_empty is False
    row = tx_res.rows[0]
    assert row["total_revenue"] == EXPECTED_NOV_2025["total_revenue"]
    assert row["buyer_count"] == EXPECTED_NOV_2025["buyer_count"]
    assert row["transaction_count"] == EXPECTED_NOV_2025["transaction_count"]
    assert row["revenue_per_buyer"] == EXPECTED_NOV_2025["revenue_per_buyer"]
    assert row["average_transaction_value"] == EXPECTED_NOV_2025["average_transaction_value"]
    assert tx_res.metadata.kpi_statuses == {
        "revenue_per_buyer": KPIStatus.OK,
        "average_transaction_value": KPIStatus.OK,
    }

    sess_res = await _run_query(
        seeded_engine,
        SemanticQuery(
            measures=["total_playtime", "session_count"],
            kpis=["average_session_duration"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
        ),
        "int-nov-sess",
    )
    assert sess_res.metadata.row_count == 1
    srow = sess_res.rows[0]
    assert srow["total_playtime"] == EXPECTED_NOV_2025["total_playtime"]
    assert srow["session_count"] == EXPECTED_NOV_2025["session_count"]
    assert srow["average_session_duration"] == EXPECTED_NOV_2025["average_session_duration"]
    assert sess_res.metadata.kpi_statuses == {"average_session_duration": KPIStatus.OK}


async def test_nov_2025_by_item_category_and_truncation(seeded_engine: QueryEngine) -> None:
    """Đối chiếu doanh thu theo `item_category` (loại `tx-005 FAILED`) và kiểm tra cờ `truncated=True`."""
    res = await _run_query(
        seeded_engine,
        SemanticQuery(
            measures=["total_revenue", "buyer_count", "transaction_count"],
            dimensions=["item_category"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
            order_by=[OrderBy(field="total_revenue", direction="DESC")],
        ),
        "int-by-cat",
    )
    assert res.metadata.row_count == 3
    assert res.metadata.truncated is False
    by_cat = {str(r["item_category"]): r for r in res.rows}
    for cat, expected in EXPECTED_NOV_2025_BY_ITEM_CATEGORY.items():
        assert by_cat[cat]["total_revenue"] == expected["total_revenue"]
        assert by_cat[cat]["buyer_count"] == expected["buyer_count"]
        assert by_cat[cat]["transaction_count"] == expected["transaction_count"]

    # Yêu cầu limit=2 trên 3 nhóm → phải trả đúng 2 dòng và truncated=True
    top2 = await _run_query(
        seeded_engine,
        SemanticQuery(
            measures=["total_revenue"],
            dimensions=["item_category"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
            order_by=[OrderBy(field="total_revenue", direction="DESC")],
            limit=2,
        ),
        "int-by-cat-top2",
    )
    assert top2.metadata.row_count == 2
    assert top2.metadata.truncated is True
    assert [r["item_category"] for r in top2.rows] == ["Weapon", "Armor"]


async def test_nov_2025_by_player_group_and_date(seeded_engine: QueryEngine) -> None:
    """Đối chiếu theo `player_group`, `player_level` và `date` khớp `bi_sample.py`."""
    pg_res = await _run_query(
        seeded_engine,
        SemanticQuery(
            measures=["total_revenue", "buyer_count", "transaction_count"],
            kpis=["revenue_per_buyer", "average_transaction_value"],
            dimensions=["player_group", "player_level"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
        ),
        "int-by-pg",
    )
    # Nhóm `new` chỉ có giao dịch FAILED nên không xuất hiện trong INNER JOIN transactions SUCCESS
    by_group = {str(r["player_group"]): r for r in pg_res.rows}
    assert set(by_group.keys()) == {"whale", "casual"}
    for group in ("whale", "casual"):
        exp = EXPECTED_NOV_2025_BY_PLAYER_GROUP[group]
        assert by_group[group]["player_level"] == exp["player_level"]
        assert by_group[group]["total_revenue"] == exp["total_revenue"]
        assert by_group[group]["revenue_per_buyer"] == exp["revenue_per_buyer"]
        assert by_group[group]["average_transaction_value"] == exp["average_transaction_value"]

    date_res = await _run_query(
        seeded_engine,
        SemanticQuery(
            measures=["total_revenue", "transaction_count"],
            dimensions=["date"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
            order_by=[OrderBy(field="date", direction="ASC")],
        ),
        "int-by-date",
    )
    assert [r["date"] for r in date_res.rows] == ["2025-11-05", "2025-11-12"]
    for r in date_res.rows:
        exp_date = EXPECTED_NOV_2025_BY_DATE[str(r["date"])]
        assert r["total_revenue"] == exp_date["total_revenue"]
        assert r["transaction_count"] == exp_date["transaction_count"]


async def test_revenue_growth_and_empty_or_zero_prior_cases(seeded_engine: QueryEngine) -> None:
    """Đối chiếu `revenue_growth` (+25%, +125%, 0%, -100%), kỳ trước=0 và tháng rỗng `2025-09`."""
    # 1. Toàn hệ thống 2025-12 vs 2025-11 → +0.25
    overall = await _run_query(
        seeded_engine,
        SemanticQuery(
            kpis=["revenue_growth"],
            period_comparison=PeriodComparison(dimension="month", current="2025-12", prior="2025-11"),
        ),
        "int-growth-overall",
    )
    assert overall.rows[0]["revenue_growth"] == EXPECTED_REVENUE_GROWTH["2025-12_vs_2025-11"]
    assert overall.rows[0]["curr_revenue"] == 750.0
    assert overall.rows[0]["prev_revenue"] == 600.0
    assert overall.metadata.kpi_statuses["revenue_growth"] == KPIStatus.OK

    # 2. Theo item_category 2025-12 vs 2025-11 → Armor +1.25, Weapon 0.0, Consumable -1.0
    by_cat = await _run_query(
        seeded_engine,
        SemanticQuery(
            kpis=["revenue_growth"],
            dimensions=["item_category"],
            period_comparison=PeriodComparison(dimension="month", current="2025-12", prior="2025-11"),
        ),
        "int-growth-cat",
    )
    cat_map = {str(r["item_category"]): r["revenue_growth"] for r in by_cat.rows}
    assert cat_map["Armor"] == EXPECTED_REVENUE_GROWTH["Armor_2025-12_vs_2025-11"]
    assert cat_map["Weapon"] == EXPECTED_REVENUE_GROWTH["Weapon_2025-12_vs_2025-11"]
    assert cat_map["Consumable"] == EXPECTED_REVENUE_GROWTH["Consumable_2025-12_vs_2025-11"]

    # 3. 2025-11 vs 2025-10 (tháng 10 chỉ có tx-001 FAILED → prev_revenue = 0) → UNDEFINED_ZERO_PRIOR_PERIOD
    zero_prior = await _run_query(
        seeded_engine,
        SemanticQuery(
            kpis=["revenue_growth"],
            period_comparison=PeriodComparison(dimension="month", current="2025-11", prior="2025-10"),
        ),
        "int-growth-zero-prior",
    )
    assert zero_prior.rows[0]["revenue_growth"] is None
    assert zero_prior.rows[0]["prev_revenue"] == 0.0
    assert zero_prior.metadata.kpi_statuses["revenue_growth"] == KPIStatus.UNDEFINED_ZERO_PRIOR_PERIOD

    # 4. 2025-10 vs 2025-09 (cả 2 tháng không có giao dịch SUCCESS → rỗng) → COMPLETED, is_empty=True
    missing = await _run_query(
        seeded_engine,
        SemanticQuery(
            kpis=["revenue_growth"],
            period_comparison=PeriodComparison(dimension="month", current="2025-10", prior="2025-09"),
        ),
        "int-growth-missing",
    )
    assert missing.status == "COMPLETED"
    assert missing.rows == []
    assert missing.metadata.is_empty is True
    assert missing.metadata.kpi_statuses["revenue_growth"] == KPIStatus.UNDEFINED_MISSING_PRIOR_PERIOD

    # 5. Truy vấn đơn kỳ tháng rỗng 2025-09 → COMPLETED, is_empty=True, UNDEFINED_ZERO_DENOMINATOR
    empty_single = await _run_query(
        seeded_engine,
        SemanticQuery(
            measures=["total_revenue"],
            kpis=["revenue_per_buyer"],
            filters=[QueryFilter(field="month", op="=", value="2025-09")],
        ),
        "int-empty-single",
    )
    assert empty_single.status == "COMPLETED"
    assert empty_single.rows == []
    assert empty_single.metadata.row_count == 0
    assert empty_single.metadata.is_empty is True
    assert empty_single.metadata.kpi_statuses["revenue_per_buyer"] == KPIStatus.UNDEFINED_ZERO_DENOMINATOR
