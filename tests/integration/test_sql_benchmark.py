"""Kiểm thử SQL Index Benchmark B0 (`EXPLAIN ANALYZE`) theo `docs/specs/quality/benchmark-plan.md`.

Gồm 2 phần tách biệt bằng pytest markers:
- `@pytest.mark.unit` (chạy xanh ngay trên CI không cần PostgreSQL):
  - Xác nhận đủ 6 ca truy vấn `B0-Q1` → `B0-Q6` đều pass `QueryValidator` + `SQLGenerator`
    với SQL tham số hóa 100%.
  - Kiểm thử `analyze_explain_plan()` (phát hiện đúng `Seq Scan` trên 2 bảng fact lớn
    `transactions`/`sessions`, bỏ qua `Seq Scan` trên bảng dimension nhỏ `items`) và `compute_percentile()`.
- `@pytest.mark.slow` + `@pytest.mark.integration` (chạy trên PostgreSQL thật đã nạp `benchmark`):
  - Chạy `run_sql_benchmark()` bằng role `bi_readonly` cho đủ 6 ca B0.
  - Khẳng định không có `Seq Scan` trên `transactions`/`sessions` và `p95 < 300 ms`.
  - Tự động `pytest.skip(...)` gọn gàng nếu PostgreSQL chưa bật hoặc chưa nạp bộ `benchmark`.
"""

from __future__ import annotations

import os

import asyncpg  # type: ignore[import-untyped]
import pytest
from dotenv import load_dotenv

from scripts.benchmark_sql import (
    BENCHMARK_QUERIES,
    MAX_P95_LATENCY_MS,
    analyze_explain_plan,
    build_explain_sql,
    compile_benchmark_cases,
    compute_percentile,
    run_sql_benchmark,
)
from src.semantic_layer.engine import normalize_asyncpg_dsn

# --- PHẦN 1: UNIT TEST CHO KHUNG BENCHMARK (CHẠY NGAY KHÔNG CẦN DOCKER) ---


@pytest.mark.unit
def test_all_six_b0_benchmark_queries_compile_cleanly() -> None:
    """Xác nhận đủ 6 truy vấn B0-Q1..B0-Q6 pass `QueryValidator` và sinh `EXPLAIN ANALYZE` hợp lệ."""
    compiled = compile_benchmark_cases()
    assert len(compiled) == 6
    assert [case.case_id for case, _ in compiled] == [
        "B0-Q1",
        "B0-Q2",
        "B0-Q3",
        "B0-Q4",
        "B0-Q5",
        "B0-Q6",
    ]

    for case, generated in compiled:
        explain_sql = build_explain_sql(generated)
        assert explain_sql.startswith("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)\nSELECT")
        assert generated.params  # Luôn có ít nhất tham số LIMIT
        if generated.fact_table == "transactions":
            assert "t.status = 'SUCCESS'" in generated.sql
        assert case.description


@pytest.mark.unit
def test_analyze_explain_plan_detects_indexes_and_fact_seq_scans() -> None:
    """`analyze_explain_plan()` bóc đúng index đã dùng và chỉ cảnh báo `Seq Scan` trên bảng fact lớn."""
    # Plan chuẩn: Index Only Scan trên transactions + Seq Scan trên bảng nhỏ items → KHÔNG tính là lỗi fact_seq_scans
    good_plan = [
        {
            "Planning Time": 0.42,
            "Execution Time": 18.75,
            "Plan": {
                "Node Type": "Hash Join",
                "Plans": [
                    {
                        "Node Type": "Index Only Scan",
                        "Index Name": "idx_tx_success_month_item",
                        "Relation Name": "transactions",
                    },
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": "items",
                    },
                ],
            },
        }
    ]
    good = analyze_explain_plan(good_plan)
    assert good.execution_time_ms == pytest.approx(18.75)
    assert good.planning_time_ms == pytest.approx(0.42)
    assert good.indexes_used == ["idx_tx_success_month_item"]
    assert good.fact_seq_scans == []

    # Plan xấu: xuất hiện Seq Scan trên bảng fact `sessions` → phải bắt được ngay
    bad_plan = [
        {
            "Planning Time": 0.25,
            "Execution Time": 412.5,
            "Plan": {
                "Node Type": "Aggregate",
                "Plans": [
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": "sessions",
                    }
                ],
            },
        }
    ]
    bad = analyze_explain_plan(bad_plan)
    assert bad.indexes_used == []
    assert bad.fact_seq_scans == ["sessions"]


@pytest.mark.unit
def test_compute_percentile_handles_single_and_multiple_values() -> None:
    """Kiểm tra tính `p50` và `p95` chính xác và chặn đầu vào rỗng / ngoài biên."""
    assert compute_percentile([42.5], 95.0) == 42.5
    assert compute_percentile([10.0, 20.0, 30.0, 40.0, 50.0], 50.0) == 30.0
    assert compute_percentile([10.0, 20.0, 30.0, 40.0, 50.0], 95.0) == 48.0

    with pytest.raises(ValueError):
        compute_percentile([], 50.0)
    with pytest.raises(ValueError):
        compute_percentile([1.0], 101.0)


# --- PHẦN 2: BENCHMARK THẬT TRÊN POSTGRESQL PROFILE `benchmark` (`@pytest.mark.slow`) ---


@pytest.mark.slow
@pytest.mark.integration
async def test_b0_sql_index_benchmark_on_live_postgres() -> None:
    """Chạy `EXPLAIN ANALYZE` 6 truy vấn B0 trên bộ `benchmark` (100k tx / 200k sessions) bằng `bi_readonly`."""
    load_dotenv()
    readonly_url = os.environ.get("DATABASE_URL_BI_READONLY", "").strip()
    if not readonly_url:
        pytest.skip("Thiếu DATABASE_URL_BI_READONLY để chạy SQL Index Benchmark B0.")

    # Kiểm tra kết nối PostgreSQL và xác nhận đã nạp dữ liệu quy mô `benchmark`
    try:
        conn = await asyncpg.connect(normalize_asyncpg_dsn(readonly_url))
        try:
            tx_count = int(await conn.fetchval("SELECT COUNT(*) FROM rpg.transactions"))
            sess_count = int(await conn.fetchval("SELECT COUNT(*) FROM rpg.sessions"))
        finally:
            await conn.close()
    except Exception as exc:
        pytest.skip(
            "PostgreSQL chưa sẵn sàng cho SQL Index Benchmark B0 "
            f"(hãy bật Docker, chạy `alembic upgrade head` và `seed --profile benchmark`): {exc}"
        )

    if tx_count < 100_000 or sess_count < 200_000:
        pytest.skip(
            f"DB hiện có {tx_count:,} transactions / {sess_count:,} sessions — "
            "cần nạp profile `benchmark` (`python -m src.database.seed --profile benchmark --truncate`) trước khi chạy B0."
        )

    results = await run_sql_benchmark(readonly_url, runs=5, warmup=1)
    assert len(results) == len(BENCHMARK_QUERIES) == 6

    for item in results:
        if item.expect_index_scan:
            assert item.fact_seq_scans == [], (
                f"{item.case_id} xuất hiện Seq Scan ngoài dự kiến trên fact: {item.fact_seq_scans}"
            )
            assert item.indexes_used, f"{item.case_id} không dùng index nào trên bộ benchmark"
        assert item.p95_ms < MAX_P95_LATENCY_MS, (
            f"{item.case_id} có p95={item.p95_ms:.2f}ms vượt ngưỡng {MAX_P95_LATENCY_MS}ms"
        )
        assert item.passed is True
