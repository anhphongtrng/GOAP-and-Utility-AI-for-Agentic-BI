"""Unit test cho `QueryEngine` (mock `asyncpg`), `KPICalculator` và `ResultFormatter`.

Kiểm thử hoàn toàn trên RAM (không cần PostgreSQL):
- `engine.py`: chuẩn hóa DSN `postgresql+asyncpg://` → `postgresql://`, ánh xạ toàn bộ lỗi
  PostgreSQL sang `SemanticExecutionError` với cờ `retryable` chuẩn và không lộ secrets/SQL,
  xác nhận `conn.transaction(readonly=True)` và `SET LOCAL statement_timeout`.
- `formatter.py`: đối chiếu 100% `KPICalculator` với `tests/fixtures/bi_sample.py`, kiểm tra
  cắt dòng dư `LIMIT + 1` trước khi tính `kpi_statuses`, kết quả rỗng `is_empty=True` vẫn là
  `COMPLETED`, chuẩn hóa `Decimal`/`date`/`datetime`/`-0.0`, và gộp `kpi_statuses` nhiều dòng.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import asyncpg  # type: ignore[import-untyped]
import pytest

from src.semantic_layer.engine import (
    QueryEngine,
    RawQueryOutput,
    SemanticExecutionError,
    _map_db_error,
    normalize_asyncpg_dsn,
)
from src.semantic_layer.formatter import KPICalculator, ResultFormatter
from src.semantic_layer.models import KPIStatus, PeriodComparison, QueryFilter, SemanticQuery
from src.semantic_layer.sql_generator import GeneratedSQL
from tests.fixtures.bi_sample import EXPECTED_NOV_2025, EXPECTED_REVENUE_GROWTH

pytestmark = pytest.mark.unit


# --- 1. Kiểm thử QueryEngine (DSN, Error Mapping, Readonly Transaction & Timeout) ---


def test_normalize_asyncpg_dsn_converts_sqlalchemy_prefix_and_rejects_empty() -> None:
    """Chuyển `postgresql+asyncpg://` sang `postgresql://` và chặn DSN rỗng."""
    assert (
        normalize_asyncpg_dsn("  postgresql+asyncpg://bi_readonly:pw@localhost:5432/agentic_bi ")
        == "postgresql://bi_readonly:pw@localhost:5432/agentic_bi"
    )
    assert (
        normalize_asyncpg_dsn("postgresql://bi_readonly:pw@localhost:5432/agentic_bi")
        == "postgresql://bi_readonly:pw@localhost:5432/agentic_bi"
    )
    with pytest.raises(ValueError):
        normalize_asyncpg_dsn("   ")


@pytest.mark.parametrize(
    ("exc", "expected_code", "expected_retryable"),
    [
        (asyncpg.QueryCanceledError("canceling statement due to statement timeout"), "QUERY_TIMEOUT", True),
        (TimeoutError("client timeout"), "QUERY_TIMEOUT", True),
        (
            asyncpg.InsufficientPrivilegeError("permission denied for table app.analysis_sessions"),
            "DATA_ACCESS_DENIED",
            False,
        ),
        (
            asyncpg.ReadOnlySQLTransactionError("cannot execute INSERT in a read-only transaction"),
            "DATA_ACCESS_DENIED",
            False,
        ),
        (asyncpg.PostgresConnectionError("connection reset"), "DB_CONNECTION_ERROR", True),
        (OSError("network unreachable"), "DB_CONNECTION_ERROR", True),
        (RuntimeError("secret_password_123 SELECT * FROM secret"), "INTERNAL_ERROR", False),
    ],
)
def test_map_db_error_classifies_retryable_and_hides_raw_details(
    exc: Exception,
    expected_code: str,
    expected_retryable: bool,
) -> None:
    """Ánh xạ đúng mã lỗi & `retryable`, tuyệt đối không lộ tên bảng, SQL hay mật khẩu."""
    mapped = _map_db_error(exc)
    assert isinstance(mapped, SemanticExecutionError)
    assert mapped.error_code == expected_code
    assert mapped.retryable is expected_retryable
    assert "secret_password_123" not in mapped.message
    assert "analysis_sessions" not in mapped.message
    assert "SELECT" not in mapped.message


class _FakeTransaction:
    """Mock async context manager cho `conn.transaction(readonly=True)`."""

    def __init__(self, readonly: bool, log: list[str]) -> None:
        self.readonly = readonly
        self.log = log

    async def __aenter__(self) -> _FakeTransaction:
        self.log.append(f"tx:readonly={self.readonly}")
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _FakeConnection:
    """Mock kết nối `asyncpg` ghi lại lệnh `execute` và `fetch` đã gọi."""

    def __init__(self, fake_rows: list[dict[str, Any]], log: list[str]) -> None:
        self.fake_rows = fake_rows
        self.log = log
        self.fetch_calls: list[tuple[str, tuple[Any, ...], float | None]] = []

    def transaction(self, *, readonly: bool = False) -> _FakeTransaction:
        return _FakeTransaction(readonly=readonly, log=self.log)

    async def execute(self, sql: str) -> None:
        self.log.append(f"exec:{sql}")

    async def fetch(self, sql: str, *params: Any, timeout: float | None = None) -> list[dict[str, Any]]:
        self.fetch_calls.append((sql, params, timeout))
        return self.fake_rows


class _FakeAcquire:
    """Mock async context manager cho `pool.acquire()`."""

    def __init__(self, conn: _FakeConnection) -> None:
        self.conn = conn

    async def __aenter__(self) -> _FakeConnection:
        return self.conn

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _FakePool:
    """Mock connection pool `asyncpg`."""

    def __init__(self, conn: _FakeConnection) -> None:
        self.conn = conn
        self.closed = False

    def acquire(self) -> _FakeAcquire:
        return _FakeAcquire(self.conn)

    async def close(self) -> None:
        self.closed = True


async def test_query_engine_execute_raw_enforces_readonly_and_statement_timeout() -> None:
    """`QueryEngine.execute_raw()` chạy trọn luồng trong `readonly=True` kèm `SET LOCAL statement_timeout`."""
    log: list[str] = []
    conn = _FakeConnection(
        fake_rows=[{"item_category": "Weapon", "total_revenue": Decimal("300.00")}],
        log=log,
    )
    engine = QueryEngine(
        dsn="postgresql+asyncpg://bi_readonly:pw@localhost:5432/agentic_bi",
        statement_timeout_ms=3500,
    )
    engine._pool = _FakePool(conn)

    raw_output = await engine.execute_raw(
        {
            "measures": ["total_revenue"],
            "dimensions": ["item_category"],
            "filters": [{"field": "month", "op": "=", "value": "2025-11"}],
            "limit": 10,
        }
    )

    assert log == ["tx:readonly=True", "exec:SET LOCAL statement_timeout = 3500"]
    assert len(conn.fetch_calls) == 1
    _, params, timeout = conn.fetch_calls[0]
    assert params == ("2025-11", 11)
    assert timeout == pytest.approx(4.5)
    assert raw_output.rows == [{"item_category": "Weapon", "total_revenue": Decimal("300.00")}]
    assert raw_output.generated.fact_table == "transactions"
    assert raw_output.execution_ms >= 0

    await engine.close()
    assert engine._pool is None


def test_query_engine_rejects_non_positive_timeout() -> None:
    """Chặn cấu hình `statement_timeout_ms <= 0` để tránh vô hiệu hóa timeout của PostgreSQL."""
    with pytest.raises(ValueError):
        QueryEngine("postgresql://bi_readonly:pw@localhost:5432/agentic_bi", statement_timeout_ms=0)


# --- 2. Kiểm thử KPICalculator đối chiếu với `bi_sample.py` ---


def test_kpi_calculator_matches_bi_sample_expected_values() -> None:
    """Đối chiếu 100% 4 công thức `KPICalculator` với đáp án tính tay trong `bi_sample.py`."""
    rpb = KPICalculator.revenue_per_buyer(EXPECTED_NOV_2025["total_revenue"], EXPECTED_NOV_2025["buyer_count"])
    assert rpb.status == KPIStatus.OK
    assert rpb.value == EXPECTED_NOV_2025["revenue_per_buyer"]

    atv = KPICalculator.average_transaction_value(
        EXPECTED_NOV_2025["total_revenue"],
        EXPECTED_NOV_2025["transaction_count"],
    )
    assert atv.status == KPIStatus.OK
    assert atv.value == EXPECTED_NOV_2025["average_transaction_value"]

    asd = KPICalculator.average_session_duration(
        EXPECTED_NOV_2025["total_playtime"],
        EXPECTED_NOV_2025["session_count"],
    )
    assert asd.status == KPIStatus.OK
    assert asd.value == EXPECTED_NOV_2025["average_session_duration"]

    # 6 ca tăng trưởng doanh thu trong EXPECTED_REVENUE_GROWTH
    assert KPICalculator.revenue_growth(750, 600).value == EXPECTED_REVENUE_GROWTH["2025-12_vs_2025-11"]
    assert KPICalculator.revenue_growth(450, 200).value == EXPECTED_REVENUE_GROWTH["Armor_2025-12_vs_2025-11"]
    assert KPICalculator.revenue_growth(300, 300).value == EXPECTED_REVENUE_GROWTH["Weapon_2025-12_vs_2025-11"]
    assert KPICalculator.revenue_growth(0, 100).value == EXPECTED_REVENUE_GROWTH["Consumable_2025-12_vs_2025-11"]
    assert KPICalculator.revenue_growth(None, 100).value == EXPECTED_REVENUE_GROWTH["Consumable_2025-12_vs_2025-11"]

    zero_prior = KPICalculator.revenue_growth(600, 0)
    assert zero_prior.value is None
    assert zero_prior.status == KPIStatus.UNDEFINED_ZERO_PRIOR_PERIOD

    missing_prior = KPICalculator.revenue_growth(0, None)
    assert missing_prior.value is None
    assert missing_prior.status == KPIStatus.UNDEFINED_MISSING_PRIOR_PERIOD


def test_kpi_calculator_edge_cases_rounding_bool_and_negative_zero() -> None:
    """Kiểm tra làm tròn `ROUND_HALF_UP` 4 chữ số, triệt tiêu `-0.0` và chặn `bool`."""
    # 1 / 3 = 0.3333; 2 / 3 = 0.6667 (ROUND_HALF_UP)
    assert KPICalculator.safe_ratio(1, 3).value == 0.3333
    assert KPICalculator.safe_ratio(2, 3).value == 0.6667

    # Triệt tiêu -0.0 khi làm tròn số âm rất nhỏ về 0
    near_zero = KPICalculator.safe_ratio(Decimal("-0.000001"), Decimal("1"))
    assert near_zero.value == 0.0
    assert str(near_zero.value) == "0.0"

    # Mẫu số 0 hoặc None trả UNDEFINED_ZERO_DENOMINATOR
    zero_den = KPICalculator.revenue_per_buyer(0, 0)
    assert zero_den.value is None
    assert zero_den.status == KPIStatus.UNDEFINED_ZERO_DENOMINATOR

    # Chặn bool (vốn là lớp con của int trong Python)
    with pytest.raises(TypeError):
        KPICalculator.safe_ratio(True, 1)


# --- 3. Kiểm thử ResultFormatter ---


def test_formatter_slices_limit_plus_one_before_computing_kpi_statuses() -> None:
    """Dòng dư thứ `(limit + 1)` phải bị cắt trước khi tính `kpi_statuses` và gán `truncated=True`."""
    query = SemanticQuery(
        measures=["total_revenue", "buyer_count"],
        kpis=["revenue_per_buyer"],
        dimensions=["date", "player_group"],
        filters=[QueryFilter(field="month", op="=", value="2025-11")],
        limit=2,
    )
    generated = GeneratedSQL(sql="SELECT ...", params=[], fact_table="transactions", limit_applied=2)
    raw = RawQueryOutput(
        rows=[
            {
                "date": date(2025, 11, 5),
                "player_group": "whale",
                "total_revenue": Decimal("300.00"),
                "buyer_count": 1,
                "revenue_per_buyer": Decimal("300.000000"),
            },
            {
                "date": datetime(2025, 11, 12, 18, 45),  # kiểm tra nhánh datetime → YYYY-MM-DD
                "player_group": "casual",
                "total_revenue": Decimal("300.00"),
                "buyer_count": 1,
                "revenue_per_buyer": Decimal("300.0000"),
            },
            {
                # Dòng dư thứ 3 có KPI=None — phải bị cắt bỏ nên kpi_statuses vẫn là OK!
                "date": date(2025, 11, 15),
                "player_group": "new",
                "total_revenue": Decimal("0.00"),
                "buyer_count": 0,
                "revenue_per_buyer": None,
            },
        ],
        execution_ms=14,
        generated=generated,
        query=query,
    )

    result = ResultFormatter().format(raw, "q-001")
    assert result.query_id == "q-001"
    assert result.status == "COMPLETED"
    assert result.metadata.truncated is True
    assert result.metadata.row_count == 2
    assert result.metadata.is_empty is False
    assert result.rows[0]["date"] == "2025-11-05"
    assert result.rows[1]["date"] == "2025-11-12"
    assert result.rows[0]["total_revenue"] == 300.0
    assert result.metadata.kpi_statuses == {"revenue_per_buyer": KPIStatus.OK}


def test_formatter_merges_mixed_kpi_statuses_and_handles_empty_results() -> None:
    """Khi `GROUP BY` có lẫn dòng `OK` và dòng chia 0, ưu tiên báo lỗi; kết quả rỗng vẫn là `COMPLETED`."""
    fmt = ResultFormatter()

    # Ca 1: GROUP BY có dòng `new` chia 0 → kpi_statuses phải là UNDEFINED_ZERO_DENOMINATOR
    q_mixed = SemanticQuery(kpis=["revenue_per_buyer"], dimensions=["player_group"], limit=10)
    gen_mixed = GeneratedSQL(sql="SELECT ...", params=[], fact_table="transactions", limit_applied=10)
    res_mixed = fmt.format(
        RawQueryOutput(
            rows=[
                {"player_group": "whale", "revenue_per_buyer": Decimal("300.0")},
                {"player_group": "new", "revenue_per_buyer": None},
            ],
            execution_ms=8,
            generated=gen_mixed,
            query=q_mixed,
        ),
        "q-mixed",
    )
    assert res_mixed.metadata.kpi_statuses["revenue_per_buyer"] == KPIStatus.UNDEFINED_ZERO_DENOMINATOR

    # Ca 2: Kết quả rỗng với revenue_growth → COMPLETED, is_empty=True, UNDEFINED_MISSING_PRIOR_PERIOD
    q_empty = SemanticQuery(
        kpis=["revenue_growth"],
        period_comparison=PeriodComparison(dimension="month", current="2025-10", prior="2025-09"),
    )
    gen_empty = GeneratedSQL(sql="SELECT ...", params=[], fact_table="transactions", limit_applied=100)
    res_empty = fmt.format(
        RawQueryOutput(rows=[], execution_ms=3, generated=gen_empty, query=q_empty),
        "q-empty",
    )
    assert res_empty.status == "COMPLETED"
    assert res_empty.rows == []
    assert res_empty.metadata.row_count == 0
    assert res_empty.metadata.is_empty is True
    assert res_empty.metadata.truncated is False
    assert res_empty.metadata.kpi_statuses["revenue_growth"] == KPIStatus.UNDEFINED_MISSING_PRIOR_PERIOD

    # Ca 3: revenue_growth có prev_revenue = 0 → UNDEFINED_ZERO_PRIOR_PERIOD
    res_zero_prior = fmt.format(
        RawQueryOutput(
            rows=[{"curr_revenue": Decimal("600.00"), "prev_revenue": Decimal("0.00"), "revenue_growth": None}],
            execution_ms=6,
            generated=gen_empty,
            query=q_empty,
        ),
        "q-zero-prior",
    )
    assert res_zero_prior.rows[0]["curr_revenue"] == 600.0
    assert res_zero_prior.rows[0]["prev_revenue"] == 0.0
    assert res_zero_prior.metadata.kpi_statuses["revenue_growth"] == KPIStatus.UNDEFINED_ZERO_PRIOR_PERIOD

    # Ca 4: query_id rỗng phải bị chặn
    with pytest.raises(ValueError):
        fmt.format(RawQueryOutput(rows=[], execution_ms=1, generated=gen_empty, query=q_empty), "   ")
