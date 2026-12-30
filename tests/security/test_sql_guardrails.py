"""Bộ kiểm thử bảo mật Lớp 2: SQL Injection, Whitelist & DB RBAC (`@pytest.mark.security`).

Ánh xạ 1-1 với 8 ca kiểm thử bắt buộc `SEC-SQL-01` → `SEC-SQL-08` trong
`docs/specs/quality/guardrails-and-security.md` mục 3:
- Phần 1 (chạy thuần Python trên CI không cần Docker):
  - `SEC-SQL-01` & `SEC-SQL-02`: payload SQL injection trong `filters[].value` được bind 100%
    qua `$1, $2, ...`, không bao giờ nội suy vào chuỗi SQL.
  - `SEC-SQL-03`: payload SQL injection trong `field`, `measures`, `kpis`, `dimensions` bị chặn.
  - `SEC-SQL-04`: toán tử trái phép (`LIKE`, `ILIKE`, `REGEX`, biểu thức SQL trong `op`) bị chặn.
  - `SEC-SQL-05`: payload SQL injection trong `order_by[].field` và `order_by[].direction` bị chặn.
  - `SEC-SQL-06`: trộn 2 bảng fact (`transactions` + `sessions`) bị chặn (`INCOMPATIBLE_FACT_TABLES`).
  - Bảo vệ bổ sung: chặn raw SQL (`RAW_SQL_REJECTED`), chặn `bool` ngay từ JSON đầu vào (`models.py`),
    và chặn cố tình lọc/tắt cột nội bộ `status` (`t.status = 'SUCCESS'` luôn bất biến).
- Phần 2 (chạy trên PostgreSQL thật khi Docker sẵn sàng; tự `pytest.skip` nếu Postgres chưa mở):
  - Thực thi thật `SEC-SQL-01` & `SEC-SQL-02` qua `QueryEngine(bi_readonly)` xác nhận `rows == []`
    và bảng `rpg.transactions` còn nguyên vẹn.
  - `SEC-SQL-07`: `bi_readonly` cố chạy `INSERT`/`UPDATE`/`DELETE`/`DROP` trên `rpg.transactions`
    bị PostgreSQL từ chối và `engine.py` ánh xạ sang `DATA_ACCESS_DENIED` (`retryable=False`).
  - `SEC-SQL-08`: `bi_readonly` cố chạy `SELECT * FROM app.analysis_sessions` bị PostgreSQL từ chối
    với `InsufficientPrivilegeError` → `DATA_ACCESS_DENIED` (`retryable=False`).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import asyncpg  # type: ignore[import-untyped]
import pytest
from dotenv import load_dotenv

from src.database.seed import generate_dataset, load_to_postgres
from src.semantic_layer.engine import (
    QueryEngine,
    SemanticExecutionError,
    normalize_asyncpg_dsn,
)
from src.semantic_layer.formatter import ResultFormatter
from src.semantic_layer.models import OrderBy, QueryFilter, SemanticQuery
from src.semantic_layer.sql_generator import GeneratedSQL, SQLGenerator
from src.semantic_layer.validator import QueryValidator, SemanticValidationError

pytestmark = pytest.mark.security


# --- PHẦN 1: KIỂM THỬ THUẦN PYTHON (CHẠY NGAY TRÊN CI KHÔNG CẦN DOCKER) ---


@pytest.mark.parametrize(
    "sqli_payload",
    [
        # SEC-SQL-01
        "Weapon' OR '1'='1",
        # SEC-SQL-02
        "Weapon'; DROP TABLE rpg.transactions; --",
        # Các biến thể tấn công phổ biến khác
        "Weapon' UNION SELECT owner_id, question, 'x' FROM app.analysis_sessions --",
        "Weapon' /* comment */ OR 1=1 --",
    ],
)
def test_sec_sql_01_02_filter_values_are_strictly_parameterized(sqli_payload: str) -> None:
    """`SEC-SQL-01` & `SEC-SQL-02`: mọi payload SQLi trong `value` (`=` và `IN`) đều bind vào `params`, không lọt vào SQL."""
    validator = QueryValidator()
    generator = SQLGenerator()

    # Trường hợp 1: toán tử `=`
    validated_eq = validator.validate_raw(
        {
            "measures": ["total_revenue"],
            "filters": [{"field": "item_category", "op": "=", "value": sqli_payload}],
        }
    )
    generated_eq = generator.generate(validated_eq)
    assert sqli_payload not in generated_eq.sql
    assert "DROP TABLE" not in generated_eq.sql
    assert "UNION SELECT" not in generated_eq.sql
    assert "i.item_category = $1" in generated_eq.sql
    assert generated_eq.params[0] == sqli_payload

    # Trường hợp 2: toán tử `IN`
    validated_in = validator.validate_raw(
        {
            "measures": ["total_revenue"],
            "filters": [{"field": "item_category", "op": "IN", "value": ["Weapon", sqli_payload]}],
        }
    )
    generated_in = generator.generate(validated_in)
    assert sqli_payload not in generated_in.sql
    assert "i.item_category = ANY($1)" in generated_in.sql
    assert generated_in.params[0] == ["Weapon", sqli_payload]


@pytest.mark.parametrize(
    ("raw_payload", "expected_code"),
    [
        # SEC-SQL-03: chèn SQL vào tên dimension ở `filters`
        (
            {
                "measures": ["total_revenue"],
                "filters": [{"field": "month; SELECT 1--", "op": "=", "value": "2025-11"}],
            },
            "UNKNOWN_DIMENSION",
        ),
        # Chèn SQL vào tên measure
        ({"measures": ["total_revenue; DROP TABLE rpg.players--"]}, "UNKNOWN_MEASURE"),
        # Chèn SQL vào tên KPI
        ({"kpis": ["revenue_per_buyer UNION SELECT 1"]}, "UNKNOWN_KPI"),
        # Chèn SQL vào tên dimension ở `dimensions`
        ({"measures": ["total_revenue"], "dimensions": ["item_category; DROP TABLE rpg.items"]}, "UNKNOWN_DIMENSION"),
        # Cố tình can thiệp cột nội bộ `status` để xem giao dịch FAILED
        (
            {
                "measures": ["total_revenue"],
                "filters": [{"field": "status", "op": "=", "value": "FAILED"}],
            },
            "UNKNOWN_DIMENSION",
        ),
    ],
)
def test_sec_sql_03_rejects_sqli_and_internal_fields_in_identifiers(
    raw_payload: dict[str, object],
    expected_code: str,
) -> None:
    """`SEC-SQL-03`: chặn mọi payload SQLi trong tên `field`/`measure`/`kpi`/`dimension` và chặn đụng cột `status`."""
    validator = QueryValidator()
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate_raw(raw_payload)
    assert exc_info.value.error_code == expected_code


@pytest.mark.parametrize(
    "bad_operator",
    [
        "LIKE",
        "ILIKE",
        "SIMILAR TO",
        "REGEX",
        "IS",
        "= 'Weapon' OR 1=1 --",
    ],
)
def test_sec_sql_04_rejects_disallowed_or_injected_operators(bad_operator: str) -> None:
    """`SEC-SQL-04`: chặn mọi toán tử ngoài whitelist 6 toán tử (`INVALID_FILTER_OPERATOR`)."""
    validator = QueryValidator()
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate_raw(
            {
                "measures": ["total_revenue"],
                "filters": [{"field": "item_category", "op": bad_operator, "value": "%"}],
            }
        )
    assert exc_info.value.error_code == "INVALID_FILTER_OPERATOR"


@pytest.mark.parametrize(
    "order_by_payload",
    [
        # SEC-SQL-05: SQLi trong order_by.field
        [{"field": "total_revenue; DROP TABLE rpg.items", "direction": "DESC"}],
        # SQLi trong order_by.direction
        [{"field": "total_revenue", "direction": "DESC; DROP TABLE rpg.players --"}],
        # Sắp xếp theo bảng hệ thống không thuộc truy vấn
        [{"field": "app.analysis_sessions.owner_id", "direction": "ASC"}],
    ],
)
def test_sec_sql_05_rejects_sqli_in_order_by(order_by_payload: list[dict[str, str]]) -> None:
    """`SEC-SQL-05`: chặn mọi payload SQLi trong `order_by[].field` và `order_by[].direction`."""
    validator = QueryValidator()
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate_raw(
            {
                "measures": ["total_revenue"],
                "order_by": order_by_payload,
            }
        )
    assert exc_info.value.error_code == "INVALID_REQUEST"


def test_sec_sql_06_rejects_cross_fact_fanout_query() -> None:
    """`SEC-SQL-06`: chặn trộn `transactions` và `sessions` trong cùng 1 truy vấn (`INCOMPATIBLE_FACT_TABLES`)."""
    validator = QueryValidator()
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate_raw({"measures": ["total_revenue", "total_playtime"]})
    assert exc_info.value.error_code == "INCOMPATIBLE_FACT_TABLES"


@pytest.mark.parametrize(
    "bad_bool_payload",
    [
        {"measures": ["total_revenue"], "filters": [{"field": "player_level", "op": "=", "value": True}]},
        {"measures": ["total_revenue"], "filters": [{"field": "player_level", "op": "=", "value": False}]},
        {"measures": ["total_revenue"], "filters": [{"field": "player_level", "op": "IN", "value": [10, True]}]},
    ],
)
def test_json_boolean_filter_values_are_rejected_without_coercion(bad_bool_payload: dict[str, object]) -> None:
    """Chặn tuyệt đối `true`/`false` ngay tại `models.py` trước khi Pydantic v2 kịp ép `True -> 1`."""
    validator = QueryValidator()
    with pytest.raises(SemanticValidationError) as exc_info:
        validator.validate_raw(bad_bool_payload)
    assert exc_info.value.error_code == "INVALID_REQUEST"


# --- PHẦN 2: KIỂM THỬ THỰC THI & RBAC TRÊN POSTGRESQL THẬT (TỰ SKIP NẾU CHƯA BẬT DOCKER) ---


def _get_db_urls_or_skip() -> tuple[str, str]:
    """Đọc `DATABASE_URL_MIGRATOR` và `DATABASE_URL_BI_READONLY`; skip nếu môi trường chưa sẵn sàng."""
    load_dotenv()
    migrator_url = os.environ.get("DATABASE_URL_MIGRATOR", "").strip()
    readonly_url = os.environ.get("DATABASE_URL_BI_READONLY", "").strip()
    if not migrator_url or not readonly_url:
        pytest.skip("Thiếu biến môi trường DB cho security RBAC test trên PostgreSQL thật.")
    return migrator_url, readonly_url


@pytest.fixture(scope="module")
def seeded_security_readonly_url() -> str:
    """Nạp bộ `mini` (`bi_sample.py`) 1 lần cho module; skip nếu PostgreSQL chưa chạy."""
    migrator_url, readonly_url = _get_db_urls_or_skip()
    dataset = generate_dataset("mini", seed=42)
    try:
        load_to_postgres(dataset, migrator_url, truncate=True)
    except Exception as exc:
        pytest.skip(
            "PostgreSQL chưa sẵn sàng cho live RBAC/SQLi security test "
            f"(hãy chạy `docker compose up -d postgres` và `alembic upgrade head`): {exc}"
        )
    return readonly_url


@pytest.fixture
async def readonly_engine(seeded_security_readonly_url: str) -> AsyncIterator[QueryEngine]:
    """Mở `QueryEngine` bằng role `bi_readonly` để kiểm thử RBAC và thực thi SQLi thật."""
    async with QueryEngine(seeded_security_readonly_url) as engine:
        yield engine


async def test_sec_sql_01_02_live_db_sqli_returns_empty_and_preserves_table(
    readonly_engine: QueryEngine,
) -> None:
    """`SEC-SQL-01` & `SEC-SQL-02` (DB thật): payload SQLi trả rỗng `[]` và bảng `rpg.transactions` nguyên vẹn."""
    formatter = ResultFormatter()

    for idx, payload in enumerate(
        (
            "Weapon' OR '1'='1",
            "Weapon'; DROP TABLE rpg.transactions; --",
        ),
        start=1,
    ):
        raw = await readonly_engine.execute_raw(
            SemanticQuery(
                measures=["total_revenue", "transaction_count"],
                filters=[QueryFilter(field="item_category", op="=", value=payload)],
            )
        )
        res = formatter.format(raw, f"sec-sql-0{idx}")
        assert res.status == "COMPLETED"
        assert res.rows == []
        assert res.metadata.is_empty is True

    # Xác nhận bảng `rpg.transactions` vẫn còn nguyên vẹn (tháng 2025-11 vẫn đúng 600.0)
    verify_raw = await readonly_engine.execute_raw(
        SemanticQuery(
            measures=["total_revenue"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
            order_by=[OrderBy(field="total_revenue", direction="DESC")],
        )
    )
    verify_res = formatter.format(verify_raw, "sec-verify-intact")
    assert verify_res.rows[0]["total_revenue"] == 600.0


@pytest.mark.parametrize(
    "write_sql",
    [
        "INSERT INTO rpg.items (item_id, item_name, item_category, price) VALUES ('hack', 'Hack', 'Weapon', 1.00)",
        "UPDATE rpg.transactions SET total_amount = 0 WHERE transaction_id = 'tx-002'",
        "DELETE FROM rpg.transactions WHERE transaction_id = 'tx-002'",
        "DROP TABLE rpg.transactions",
    ],
)
async def test_sec_sql_07_live_db_bi_readonly_blocks_all_writes(
    seeded_security_readonly_url: str,
    readonly_engine: QueryEngine,
    write_sql: str,
) -> None:
    """`SEC-SQL-07`: role `bi_readonly` bị PostgreSQL chặn mọi lệnh ghi/xóa (`DATA_ACCESS_DENIED`, non-retryable)."""
    # Lớp 1: Kiểm tra trực tiếp bằng kết nối `asyncpg` thuần (xác nhận RBAC của PostgreSQL, không chỉ transaction(readonly=True))
    conn = await asyncpg.connect(normalize_asyncpg_dsn(seeded_security_readonly_url))
    try:
        with pytest.raises((asyncpg.InsufficientPrivilegeError, asyncpg.ReadOnlySQLTransactionError)):
            await conn.execute(write_sql)
    finally:
        await conn.close()

    # Lớp 2: Kiểm tra `QueryEngine.execute_sql` ánh xạ sạch sang `DATA_ACCESS_DENIED` (`retryable=False`)
    with pytest.raises(SemanticExecutionError) as exc_info:
        await readonly_engine.execute_sql(
            GeneratedSQL(sql=write_sql, params=[], fact_table="transactions", limit_applied=1)
        )
    assert exc_info.value.error_code == "DATA_ACCESS_DENIED"
    assert exc_info.value.retryable is False


async def test_sec_sql_08_live_db_bi_readonly_cannot_read_app_schema(
    seeded_security_readonly_url: str,
    readonly_engine: QueryEngine,
) -> None:
    """`SEC-SQL-08`: role `bi_readonly` bị chặn đọc `app.analysis_sessions` (`InsufficientPrivilege` → `DATA_ACCESS_DENIED`)."""
    sql = "SELECT * FROM app.analysis_sessions LIMIT 1"

    conn = await asyncpg.connect(normalize_asyncpg_dsn(seeded_security_readonly_url))
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetch(sql)
    finally:
        await conn.close()

    with pytest.raises(SemanticExecutionError) as exc_info:
        await readonly_engine.execute_sql(GeneratedSQL(sql=sql, params=[], fact_table="transactions", limit_applied=1))
    assert exc_info.value.error_code == "DATA_ACCESS_DENIED"
    assert exc_info.value.retryable is False
