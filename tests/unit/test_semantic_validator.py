"""Unit test cho SemanticCatalog, Pydantic models và QueryValidator.

Phủ đầy đủ ma trận kiểm duyệt của Semantic Layer (không cần PostgreSQL):
- Whitelist 5 Measure, 5 Dimension, 4 KPI và ma trận tương thích.
- Chặn raw SQL (`RAW_SQL_REJECTED`) và field lạ (`extra="forbid"`).
- Chống cộng trùng Anti-Fanout (`INCOMPATIBLE_FACT_TABLES`, `INCOMPATIBLE_DIMENSION`).
- Kiểm tra 6 toán tử lọc, kiểu giá trị (chặn `bool`, `datetime`, `player_level < 1`),
  khoảng thời gian tối đa (`BETWEEN` và cặp `>=`/`<=` rời rạc), `period_comparison`,
  `order_by` và mọi giới hạn số lượng phía server.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from src.semantic_layer.catalog import (
    DIMENSIONS,
    MAX_IN_VALUES,
    MAX_LIMIT,
    MEASURES,
    KPIs,
    SemanticCatalog,
)
from src.semantic_layer.models import (
    KPIStatus,
    OrderBy,
    PeriodComparison,
    QueryFilter,
    SemanticQuery,
)
from src.semantic_layer.validator import QueryValidator, SemanticValidationError

pytestmark = pytest.mark.unit


# --- 1. Kiểm thử SemanticCatalog ---


def test_catalog_contains_exact_5_measures_5_dimensions_4_kpis() -> None:
    """Xác nhận danh mục tĩnh có đủ 5 Measure, 5 Dimension và 4 KPI theo spec."""
    assert set(MEASURES.keys()) == {
        "total_revenue",
        "buyer_count",
        "transaction_count",
        "total_playtime",
        "session_count",
    }
    assert set(DIMENSIONS.keys()) == {
        "date",
        "month",
        "item_category",
        "player_group",
        "player_level",
    }
    assert set(KPIs.keys()) == {
        "revenue_per_buyer",
        "average_transaction_value",
        "average_session_duration",
        "revenue_growth",
    }


def test_catalog_compatibility_matrix() -> None:
    """Xác nhận ma trận tương thích: `item_category` chỉ hợp lệ trên `transactions`, không hợp lệ trên `sessions`."""
    catalog = SemanticCatalog()

    for dim in ("date", "month", "item_category", "player_group", "player_level"):
        assert catalog.is_dimension_compatible(dim, "transactions") is True

    for dim in ("date", "month", "player_group", "player_level"):
        assert catalog.is_dimension_compatible(dim, "sessions") is True

    assert catalog.is_dimension_compatible("item_category", "sessions") is False
    assert catalog.is_dimension_compatible("unknown_dim", "transactions") is False
    assert catalog.get_metric_fact_table("total_revenue") == "transactions"
    assert catalog.get_metric_fact_table("average_session_duration") == "sessions"
    assert catalog.get_metric_fact_table("non_existent_metric") is None


def test_kpi_status_enum_serializes_to_expected_strings() -> None:
    """Xác nhận StrEnum KPIStatus khớp đúng 4 chuỗi chuẩn trong spec."""
    assert KPIStatus.OK == "OK"
    assert KPIStatus.UNDEFINED_ZERO_DENOMINATOR == "UNDEFINED_ZERO_DENOMINATOR"
    assert KPIStatus.UNDEFINED_ZERO_PRIOR_PERIOD == "UNDEFINED_ZERO_PRIOR_PERIOD"
    assert KPIStatus.UNDEFINED_MISSING_PRIOR_PERIOD == "UNDEFINED_MISSING_PRIOR_PERIOD"


# --- 2. Kiểm thử QueryValidator: các truy vấn hợp lệ ---


def test_validator_accepts_valid_transactions_query() -> None:
    """Truy vấn hợp lệ trên `transactions` kèm KPI, nhiều filter, order_by và limit."""
    validator = QueryValidator()
    query = SemanticQuery(
        measures=["total_revenue", "buyer_count"],
        kpis=["revenue_per_buyer"],
        dimensions=["item_category", "player_group"],
        filters=[
            QueryFilter(field="month", op="=", value="2025-11"),
            QueryFilter(field="player_group", op="IN", value=["whale", "casual"]),
            QueryFilter(field="player_level", op=">=", value=10),
        ],
        order_by=[OrderBy(field="total_revenue", direction="DESC")],
        limit=100,
    )

    validated = validator.validate(query)
    assert validated.fact_table == "transactions"
    assert validated.query == query


def test_validator_accepts_valid_sessions_query() -> None:
    """Truy vấn hợp lệ trên `sessions` với 2 measure + 1 KPI + filter khoảng ngày hợp lệ."""
    validator = QueryValidator()
    query = SemanticQuery(
        measures=["total_playtime", "session_count"],
        kpis=["average_session_duration"],
        dimensions=["date", "player_group"],
        filters=[QueryFilter(field="date", op="BETWEEN", value=["2025-11-01", "2025-11-30"])],
        order_by=[OrderBy(field="date", direction="ASC")],
        limit=50,
    )

    validated = validator.validate(query)
    assert validated.fact_table == "sessions"


def test_validator_accepts_valid_revenue_growth_with_period_comparison() -> None:
    """KPI `revenue_growth` hợp lệ khi có `period_comparison` và không đặt filter trùng chiều."""
    validator = QueryValidator()
    query = SemanticQuery(
        measures=["total_revenue"],
        kpis=["revenue_growth"],
        dimensions=["item_category"],
        filters=[QueryFilter(field="player_group", op="=", value="whale")],
        period_comparison=PeriodComparison(dimension="month", current="2025-12", prior="2025-11"),
    )

    validated = validator.validate(query)
    assert validated.fact_table == "transactions"


# --- 3. Kiểm thử chặn raw SQL & lỗi cấu trúc đầu vào ---


@pytest.mark.parametrize(
    "raw_payload",
    [
        "SELECT * FROM rpg.transactions",
        {"raw_sql": "SELECT 1"},
        {"sql": "DROP TABLE rpg.players"},
        {"query_sql": "SELECT * FROM app.analysis_sessions"},
    ],
)
def test_validate_raw_rejects_raw_sql(raw_payload: object) -> None:
    """Mọi chuỗi SQL hoặc dict chứa khóa raw SQL đều bị chặn ngay với `RAW_SQL_REJECTED`."""
    validator = QueryValidator()
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate_raw(raw_payload)
    assert exc_info.value.error_code == "RAW_SQL_REJECTED"


def test_validate_raw_rejects_extra_unknown_fields_and_non_dict() -> None:
    """Pydantic `extra="forbid"` chặn trường lạ và ánh xạ về mã `INVALID_REQUEST`."""
    validator = QueryValidator()
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate_raw({"measures": ["total_revenue"], "unexpected_field": 123})
    assert exc_info.value.error_code == "INVALID_REQUEST"

    with pytest.raises(SemanticValidationError) as exc_info2:
        validator.validate_raw(["not", "a", "dict"])
    assert exc_info2.value.error_code == "INVALID_REQUEST"


# --- 4. Kiểm thử Anti-Fanout & Whitelist ---


def test_validator_rejects_mixing_transactions_and_sessions() -> None:
    """Luật Single-Fact-Per-Query: cấm trộn `transactions` + `sessions` (`INCOMPATIBLE_FACT_TABLES`)."""
    validator = QueryValidator()
    query = SemanticQuery(measures=["total_revenue", "total_playtime"])

    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate(query)
    assert exc_info.value.error_code == "INCOMPATIBLE_FACT_TABLES"


def test_validator_rejects_item_category_on_sessions_in_dimensions_and_filters() -> None:
    """Cấm dùng `item_category` trên bảng fact `sessions` ở cả `dimensions` lẫn `filters`."""
    validator = QueryValidator()

    with pytest.raises(SemanticValidationError) as exc_dim:
        validator.validate(SemanticQuery(measures=["total_playtime"], dimensions=["item_category"]))
    assert exc_dim.value.error_code == "INCOMPATIBLE_DIMENSION"

    with pytest.raises(SemanticValidationError) as exc_flt:
        validator.validate(
            SemanticQuery(
                measures=["session_count"],
                filters=[QueryFilter(field="item_category", op="=", value="Weapon")],
            )
        )
    assert exc_flt.value.error_code == "INCOMPATIBLE_DIMENSION"


@pytest.mark.parametrize(
    ("query", "expected_code"),
    [
        (SemanticQuery(), "INVALID_REQUEST"),
        (SemanticQuery(measures=["fake_measure"]), "UNKNOWN_MEASURE"),
        (SemanticQuery(kpis=["fake_kpi"]), "UNKNOWN_KPI"),
        (SemanticQuery(measures=["total_revenue"], dimensions=["fake_dim"]), "UNKNOWN_DIMENSION"),
        (
            SemanticQuery(
                measures=["total_revenue"],
                filters=[QueryFilter(field="fake_dim", op="=", value="x")],
            ),
            "UNKNOWN_DIMENSION",
        ),
    ],
)
def test_validator_rejects_unknown_identifiers(query: SemanticQuery, expected_code: str) -> None:
    """Từ chối mọi tên measure, KPI và dimension nằm ngoài whitelist catalog."""
    validator = QueryValidator()
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate(query)
    assert exc_info.value.error_code == expected_code


# --- 5. Kiểm thử toán tử, kiểu dữ liệu & bẫy Python (`bool`, `datetime`) ---


@pytest.mark.parametrize(
    ("field", "op", "value"),
    [
        ("item_category", "LIKE", "%Weapon%"),
        ("item_category", "ILIKE", "weapon"),
        ("item_category", ">=", "Armor"),  # chiều string chỉ cho =, !=, IN
        ("player_group", "BETWEEN", ["casual", "whale"]),
        ("month", "REGEX", "2025-.*"),
    ],
)
def test_validator_rejects_disallowed_operators(field: str, op: str, value: object) -> None:
    """Chặn toán tử ngoài whitelist hoặc không tương thích với kiểu của dimension."""
    validator = QueryValidator()
    query = SemanticQuery(
        measures=["total_revenue"],
        filters=[QueryFilter(field=field, op=op, value=value)],  # type: ignore[arg-type]
    )
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate(query)
    assert exc_info.value.error_code == "INVALID_FILTER_OPERATOR"


@pytest.mark.parametrize(
    ("flt", "expected_code"),
    [
        # Bẫy Python: bool là lớp con của int -> dùng model_construct để kiểm tra lớp phòng thủ của validator.py
        (QueryFilter.model_construct(field="player_level", op="=", value=True), "INVALID_FILTER_VALUE"),
        (QueryFilter(field="player_level", op="=", value=0), "INVALID_FILTER_VALUE"),
        (QueryFilter(field="player_level", op="=", value=-5), "INVALID_FILTER_VALUE"),
        # Sai định dạng ngày & tháng
        (QueryFilter(field="date", op="=", value="2025-02-30"), "INVALID_FILTER_VALUE"),
        (QueryFilter(field="month", op="=", value="2025-13"), "INVALID_FILTER_VALUE"),
        (QueryFilter(field="month", op="=", value="2025-00"), "INVALID_FILTER_VALUE"),
        # Chuỗi rỗng hoặc toàn dấu cách
        (QueryFilter(field="item_category", op="=", value="   "), "INVALID_FILTER_VALUE"),
        # IN rỗng hoặc quá 50 phần tử
        (QueryFilter(field="player_group", op="IN", value=[]), "INVALID_FILTER_VALUE"),
        (
            QueryFilter(field="player_level", op="IN", value=list(range(1, MAX_IN_VALUES + 2))),
            "FILTER_VALUE_TOO_LARGE",
        ),
        # BETWEEN sai số lượng phần tử hoặc khoảng ngược low > high
        (QueryFilter(field="player_level", op="BETWEEN", value=[10]), "INVALID_FILTER_VALUE"),
        (QueryFilter(field="player_level", op="BETWEEN", value=[50, 10]), "INVALID_FILTER_VALUE"),
        (QueryFilter(field="date", op="BETWEEN", value=["2025-12-01", "2025-11-01"]), "INVALID_FILTER_VALUE"),
    ],
)
def test_validator_rejects_invalid_filter_values(flt: QueryFilter, expected_code: str) -> None:
    """Chặn giá trị lọc sai kiểu, sai lịch, rỗng, đảo ngược hoặc vượt `MAX_IN_VALUES`."""
    validator = QueryValidator()
    query = SemanticQuery(measures=["total_revenue"], filters=[flt])
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate(query)
    assert exc_info.value.error_code == expected_code


def test_validator_rejects_datetime_in_date_filter_and_accepts_date() -> None:
    """Bẫy `datetime` là lớp con của `date`: chỉ chấp nhận `datetime.date`, chặn `datetime.datetime`."""
    validator = QueryValidator()
    ok_query = SemanticQuery(
        measures=["total_revenue"],
        filters=[QueryFilter(field="date", op="=", value=date(2025, 11, 5))],
    )
    assert validator.validate(ok_query).fact_table == "transactions"

    # Kiểm tra qua validate_raw (Pydantic chặn datetime có giờ → INVALID_REQUEST)
    with pytest.raises(SemanticValidationError) as exc_raw:
        validator.validate_raw(
            {
                "measures": ["total_revenue"],
                "filters": [{"field": "date", "op": "=", "value": datetime(2025, 11, 5, 10, 0)}],
            }
        )
    assert exc_raw.value.error_code == "INVALID_REQUEST"

    # Kiểm tra trực tiếp phòng thủ `type(value) is date` trong validator.py (bỏ qua bước parse Pydantic)
    bad_query = SemanticQuery(
        measures=["total_revenue"],
        filters=[QueryFilter.model_construct(field="date", op="=", value=datetime(2025, 11, 5, 10, 0))],
    )
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate(bad_query)
    assert exc_info.value.error_code == "INVALID_FILTER_VALUE"


# --- 6. Kiểm thử giới hạn khoảng thời gian, server limits, period_comparison và order_by ---


def test_validator_enforces_date_and_month_range_for_between_and_separate_bounds() -> None:
    """Chặn khoảng > 366 ngày hoặc > 12 tháng ở cả `BETWEEN` lẫn cặp `>=` + `<=` rời rạc."""
    validator = QueryValidator()

    # BETWEEN vượt 366 ngày
    with pytest.raises(SemanticValidationError) as exc1:
        validator.validate(
            SemanticQuery(
                measures=["total_revenue"],
                filters=[QueryFilter(field="date", op="BETWEEN", value=["2024-01-01", "2025-01-03"])],
            )
        )
    assert exc1.value.error_code == "DATE_RANGE_EXCEEDED"

    # Cặp >= và <= rời rạc vượt 366 ngày
    with pytest.raises(SemanticValidationError) as exc2:
        validator.validate(
            SemanticQuery(
                measures=["total_revenue"],
                filters=[
                    QueryFilter(field="date", op=">=", value="2024-01-01"),
                    QueryFilter(field="date", op="<=", value="2025-12-31"),
                ],
            )
        )
    assert exc2.value.error_code == "DATE_RANGE_EXCEEDED"

    # Cặp >= và <= tháng vượt 12 tháng (13 tháng tính cả 2 đầu)
    with pytest.raises(SemanticValidationError) as exc3:
        validator.validate(
            SemanticQuery(
                measures=["total_revenue"],
                filters=[
                    QueryFilter(field="month", op=">=", value="2025-01"),
                    QueryFilter(field="month", op="<=", value="2026-01"),
                ],
            )
        )
    assert exc3.value.error_code == "DATE_RANGE_EXCEEDED"


def test_validator_enforces_server_limits() -> None:
    """Chặn vượt `MAX_METRICS (5)`, `MAX_DIMENSIONS (3)`, `MAX_FILTERS (10)` và `MAX_LIMIT (500)`."""
    validator = QueryValidator()

    # Quá 5 metrics
    with pytest.raises(SemanticValidationError) as exc_m:
        validator.validate(
            SemanticQuery(
                measures=["total_revenue", "buyer_count", "transaction_count"],
                kpis=["revenue_per_buyer", "average_transaction_value", "revenue_growth"],
                period_comparison=PeriodComparison(dimension="month", current="2025-12", prior="2025-11"),
            )
        )
    assert exc_m.value.error_code == "TOO_MANY_METRICS"

    # Quá 3 dimensions
    with pytest.raises(SemanticValidationError) as exc_d:
        validator.validate(
            SemanticQuery(
                measures=["total_revenue"],
                dimensions=["date", "month", "item_category", "player_group"],
            )
        )
    assert exc_d.value.error_code == "TOO_MANY_DIMENSIONS"

    # Quá 10 filters
    with pytest.raises(SemanticValidationError) as exc_f:
        validator.validate(
            SemanticQuery(
                measures=["total_revenue"],
                filters=[QueryFilter(field="player_level", op=">=", value=i) for i in range(1, 12)],
            )
        )
    assert exc_f.value.error_code == "TOO_MANY_FILTERS"

    # Limit <= 0 và > MAX_LIMIT
    with pytest.raises(SemanticValidationError) as exc_l0:
        validator.validate(SemanticQuery(measures=["total_revenue"], limit=0))
    assert exc_l0.value.error_code == "INVALID_REQUEST"

    with pytest.raises(SemanticValidationError) as exc_lmax:
        validator.validate(SemanticQuery(measures=["total_revenue"], limit=MAX_LIMIT + 1))
    assert exc_lmax.value.error_code == "LIMIT_EXCEEDED"


def test_validator_enforces_period_comparison_and_order_by_rules() -> None:
    """Kiểm tra `revenue_growth` bắt buộc `period_comparison` hợp lệ và `order_by` phải nằm trong truy vấn."""
    validator = QueryValidator()

    # Thiếu period_comparison khi gọi revenue_growth
    with pytest.raises(SemanticValidationError) as exc_pc1:
        validator.validate(SemanticQuery(kpis=["revenue_growth"]))
    assert exc_pc1.value.error_code == "INVALID_FILTER_VALUE"

    # current == prior vô nghĩa
    with pytest.raises(SemanticValidationError) as exc_pc2:
        validator.validate(
            SemanticQuery(
                kpis=["revenue_growth"],
                period_comparison=PeriodComparison(dimension="month", current="2025-11", prior="2025-11"),
            )
        )
    assert exc_pc2.value.error_code == "INVALID_FILTER_VALUE"

    # Filter trùng chiều mâu thuẫn với period_comparison
    with pytest.raises(SemanticValidationError) as exc_pc3:
        validator.validate(
            SemanticQuery(
                kpis=["revenue_growth"],
                filters=[QueryFilter(field="month", op="=", value="2025-11")],
                period_comparison=PeriodComparison(dimension="month", current="2025-12", prior="2025-11"),
            )
        )
    assert exc_pc3.value.error_code == "INVALID_FILTER_VALUE"

    # order_by trỏ tới cột không có trong SELECT
    with pytest.raises(SemanticValidationError) as exc_ord:
        validator.validate(
            SemanticQuery(
                measures=["total_revenue"],
                order_by=[OrderBy(field="buyer_count", direction="DESC")],
            )
        )
    assert exc_ord.value.error_code == "INVALID_REQUEST"
