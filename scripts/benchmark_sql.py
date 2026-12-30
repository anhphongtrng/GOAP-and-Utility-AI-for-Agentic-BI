"""Script benchmark SQL (`EXPLAIN ANALYZE`) cho Semantic Layer trên profile `benchmark`.

Triển khai kịch bản B0 trong `docs/specs/quality/benchmark-plan.md` mục 3.1 & 4.2:
- Định nghĩa đúng 6 truy vấn Semantic Layer tiêu biểu (`B0-Q1` → `B0-Q6`) đi qua trọn luồng
  `QueryValidator → SQLGenerator`.
- Bọc mỗi truy vấn trong `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` và thực thi bằng role
  `bi_readonly` (`transaction(readonly=True)` + `SET LOCAL statement_timeout = 5000`).
- Phân tích cây thực thi PostgreSQL để xác nhận:
  1. Dùng đúng các partial/composite index đã thiết kế trong `database-schema.md`.
  2. Không có `Seq Scan` toàn bảng trên 2 bảng fact lớn (`transactions`, `sessions`).
  3. Độ trễ SQL `p95 < 300 ms` (dưới ngưỡng `statement_timeout = 5000 ms`).
- Hỗ trợ `--dry-run` để xem trước toàn bộ 6 câu `EXPLAIN ANALYZE` + `params` mà chưa cần Docker,
  và xuất báo cáo chuẩn sang `eval/results/benchmark/<run_id>/sql_benchmark.json`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg  # type: ignore[import-untyped]
from dotenv import load_dotenv

from src.database.seed import generate_dataset, load_to_postgres
from src.semantic_layer.catalog import STATEMENT_TIMEOUT_MS
from src.semantic_layer.engine import normalize_asyncpg_dsn
from src.semantic_layer.models import OrderBy, PeriodComparison, QueryFilter, SemanticQuery
from src.semantic_layer.sql_generator import GeneratedSQL, SQLGenerator
from src.semantic_layer.validator import QueryValidator

# Ngưỡng độ trễ p95 mục tiêu theo `docs/specs/quality/benchmark-plan.md` mục 3.1
MAX_P95_LATENCY_MS = 300.0

# Hai bảng fact lớn không được phép xuất hiện `Seq Scan` ngoài dự kiến
FACT_RELATION_NAMES = frozenset({"transactions", "sessions"})


@dataclass(frozen=True)
class BenchmarkQueryCase:
    """Một ca truy vấn tiêu biểu trong bộ benchmark SQL B0."""

    case_id: str
    description: str
    query: SemanticQuery
    # False cho các truy vấn quét tỷ lệ lớn bảng (vd 6/6 tháng hoặc không lọc thời gian)
    # nơi PostgreSQL Cost-Based Optimizer chủ động chọn Seq Scan nhanh hơn duyệt B-Tree.
    expect_index_scan: bool = True


@dataclass(frozen=True)
class PlanInspection:
    """Kết quả bóc tách cây kế hoạch thực thi từ `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`."""

    execution_time_ms: float
    planning_time_ms: float
    indexes_used: list[str]
    fact_seq_scans: list[str]
    node_types: list[str]


@dataclass(frozen=True)
class BenchmarkQueryResult:
    """Kết quả tổng hợp nhiều lần chạy của 1 ca truy vấn B0."""

    case_id: str
    description: str
    fact_table: str
    runs: int
    p50_ms: float
    p95_ms: float
    min_ms: float
    max_ms: float
    indexes_used: list[str]
    fact_seq_scans: list[str]
    expect_index_scan: bool
    passed: bool
    sql: str


# Đủ 6 truy vấn Semantic Layer tiêu biểu theo `docs/specs/quality/benchmark-plan.md` mục 3.1
BENCHMARK_QUERIES: tuple[BenchmarkQueryCase, ...] = (
    BenchmarkQueryCase(
        case_id="B0-Q1",
        description="Tổng doanh thu & buyer theo item_category trong 1 tháng (2025-11)",
        query=SemanticQuery(
            measures=["total_revenue", "buyer_count"],
            dimensions=["item_category"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
            order_by=[OrderBy(field="total_revenue", direction="DESC")],
        ),
    ),
    BenchmarkQueryCase(
        case_id="B0-Q2",
        description="Doanh thu theo player_group và month trong 6 tháng (2025-07 đến 2025-12)",
        query=SemanticQuery(
            measures=["total_revenue"],
            dimensions=["player_group", "month"],
            filters=[QueryFilter(field="month", op="BETWEEN", value=["2025-07", "2025-12"])],
            order_by=[OrderBy(field="month", direction="ASC")],
        ),
        # Phủ toàn bộ 6/6 tháng (~90.6% bảng transactions) → Seq Scan là kế hoạch tối ưu có dự kiến
        expect_index_scan=False,
    ),
    BenchmarkQueryCase(
        case_id="B0-Q3",
        description="Doanh thu theo date trong 1 tháng (2025-11)",
        query=SemanticQuery(
            measures=["total_revenue"],
            dimensions=["date"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
            order_by=[OrderBy(field="date", direction="ASC")],
        ),
    ),
    BenchmarkQueryCase(
        case_id="B0-Q4",
        description="Doanh thu lọc player_level >= 40 nhóm theo item_category",
        query=SemanticQuery(
            measures=["total_revenue", "buyer_count"],
            dimensions=["item_category"],
            filters=[QueryFilter(field="player_level", op=">=", value=40)],
            order_by=[OrderBy(field="total_revenue", direction="DESC")],
        ),
        # Không lọc thời gian, phủ ~27% bảng transactions qua JOIN players → Seq Scan + Hash Join là kế hoạch dự kiến
        expect_index_scan=False,
    ),
    BenchmarkQueryCase(
        case_id="B0-Q5",
        description="total_playtime và session_count theo player_group trong 1 tháng (2025-11)",
        query=SemanticQuery(
            measures=["total_playtime", "session_count"],
            kpis=["average_session_duration"],
            dimensions=["player_group"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
            order_by=[OrderBy(field="total_playtime", direction="DESC")],
        ),
    ),
    BenchmarkQueryCase(
        case_id="B0-Q6",
        description="So sánh doanh thu 2 tháng liên tiếp (2025-11 vs 2025-10) theo item_category",
        query=SemanticQuery(
            measures=["total_revenue"],
            kpis=["revenue_growth"],
            dimensions=["item_category"],
            period_comparison=PeriodComparison(dimension="month", current="2025-11", prior="2025-10"),
            order_by=[OrderBy(field="revenue_growth", direction="ASC")],
        ),
    ),
)


def build_explain_sql(generated: GeneratedSQL) -> str:
    """Bọc câu lệnh SQL tham số hóa thành `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`."""
    return f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)\n{generated.sql}"


def compile_benchmark_cases() -> list[tuple[BenchmarkQueryCase, GeneratedSQL]]:
    """Chạy `QueryValidator` → `SQLGenerator` cho toàn bộ 6 ca B0 để kiểm tra & chuẩn bị SQL."""
    validator = QueryValidator()
    generator = SQLGenerator()
    compiled: list[tuple[BenchmarkQueryCase, GeneratedSQL]] = []
    for case in BENCHMARK_QUERIES:
        validated = validator.validate(case.query)
        generated = generator.generate(validated)
        compiled.append((case, generated))
    return compiled


def collect_plan_nodes(plan_node: dict[str, Any]) -> list[dict[str, Any]]:
    """Duyệt đệ quy toàn bộ cây node trong kết quả JSON của `EXPLAIN`."""
    nodes = [plan_node]
    for child in plan_node.get("Plans", []):
        if isinstance(child, dict):
            nodes.extend(collect_plan_nodes(child))
    return nodes


def analyze_explain_plan(plan_payload: list[dict[str, Any]] | str) -> PlanInspection:
    """Bóc tách thời gian thực thi, index đã dùng và phát hiện `Seq Scan` trên 2 bảng fact."""
    parsed = json.loads(plan_payload) if isinstance(plan_payload, str) else plan_payload
    if not parsed or not isinstance(parsed, list) or not isinstance(parsed[0], dict):
        raise ValueError("Payload JSON của EXPLAIN ANALYZE không hợp lệ.")

    root = parsed[0]
    root_plan = root.get("Plan")
    if not isinstance(root_plan, dict):
        raise ValueError("Thiếu trường `Plan` trong kết quả EXPLAIN ANALYZE.")

    nodes = collect_plan_nodes(root_plan)
    indexes_used: list[str] = []
    fact_seq_scans: list[str] = []
    node_types: list[str] = []

    for node in nodes:
        node_type = str(node.get("Node Type", ""))
        if node_type:
            node_types.append(node_type)

        index_name = node.get("Index Name")
        if isinstance(index_name, str) and index_name not in indexes_used:
            indexes_used.append(index_name)

        relation_name = node.get("Relation Name")
        if node_type == "Seq Scan" and isinstance(relation_name, str) and relation_name in FACT_RELATION_NAMES:
            if relation_name not in fact_seq_scans:
                fact_seq_scans.append(relation_name)

    return PlanInspection(
        execution_time_ms=float(root.get("Execution Time", 0.0)),
        planning_time_ms=float(root.get("Planning Time", 0.0)),
        indexes_used=indexes_used,
        fact_seq_scans=fact_seq_scans,
        node_types=node_types,
    )


def compute_percentile(values: list[float], percentile: float) -> float:
    """Tính phân vị `percentile` (0..100) bằng nội suy tuyến tính trên danh sách thời gian chạy."""
    if not values:
        raise ValueError("Danh sách giá trị đo không được để trống.")
    if not 0.0 <= percentile <= 100.0:
        raise ValueError("Percentile phải nằm trong khoảng [0, 100].")

    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)

    rank = (percentile / 100.0) * (len(ordered) - 1)
    low_idx = math.floor(rank)
    high_idx = math.ceil(rank)
    if low_idx == high_idx:
        return round(ordered[low_idx], 3)
    weight = rank - low_idx
    interpolated = ordered[low_idx] + weight * (ordered[high_idx] - ordered[low_idx])
    return round(interpolated, 3)


async def run_sql_benchmark(
    readonly_dsn: str,
    *,
    runs: int = 5,
    warmup: int = 1,
    max_p95_ms: float = MAX_P95_LATENCY_MS,
    statement_timeout_ms: int = STATEMENT_TIMEOUT_MS,
) -> list[BenchmarkQueryResult]:
    """Chạy `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` cho cả 6 ca B0 trên PostgreSQL bằng `bi_readonly`."""
    if runs < 1:
        raise ValueError("Số lần chạy đo (`runs`) phải >= 1.")

    compiled = compile_benchmark_cases()
    dsn = normalize_asyncpg_dsn(readonly_dsn)
    conn = await asyncpg.connect(dsn)
    results: list[BenchmarkQueryResult] = []

    try:
        for case, generated in compiled:
            explain_sql = build_explain_sql(generated)

            # Warmup để nạp buffer cache thực tế trước khi đo p50/p95
            for _ in range(max(0, warmup)):
                async with conn.transaction(readonly=True):
                    await conn.execute(f"SET LOCAL statement_timeout = {statement_timeout_ms}")
                    await conn.fetchval(explain_sql, *generated.params)

            timings_ms: list[float] = []
            last_inspection: PlanInspection | None = None

            for _ in range(runs):
                async with conn.transaction(readonly=True):
                    await conn.execute(f"SET LOCAL statement_timeout = {statement_timeout_ms}")
                    raw_plan = await conn.fetchval(explain_sql, *generated.params)
                inspection = analyze_explain_plan(raw_plan)
                timings_ms.append(inspection.execution_time_ms)
                last_inspection = inspection

            assert last_inspection is not None
            p50 = compute_percentile(timings_ms, 50.0)
            p95 = compute_percentile(timings_ms, 95.0)
            index_ok = (
                (len(last_inspection.fact_seq_scans) == 0 and bool(last_inspection.indexes_used))
                if case.expect_index_scan
                else True
            )
            passed = index_ok and (p95 < max_p95_ms)

            results.append(
                BenchmarkQueryResult(
                    case_id=case.case_id,
                    description=case.description,
                    fact_table=generated.fact_table,
                    runs=runs,
                    p50_ms=p50,
                    p95_ms=p95,
                    min_ms=round(min(timings_ms), 3),
                    max_ms=round(max(timings_ms), 3),
                    indexes_used=last_inspection.indexes_used,
                    fact_seq_scans=last_inspection.fact_seq_scans,
                    expect_index_scan=case.expect_index_scan,
                    passed=passed,
                    sql=generated.sql,
                )
            )
    finally:
        await conn.close()

    return results


def save_benchmark_report(results: list[BenchmarkQueryResult], output_path: Path) -> None:
    """Lưu kết quả `sql_benchmark.json` theo quy ước mục 4.2 của `benchmark-plan.md`."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "max_p95_ms_threshold": MAX_P95_LATENCY_MS,
        "all_passed": all(item.passed for item in results),
        "queries": [asdict(item) for item in results],
    }
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _build_arg_parser() -> argparse.ArgumentParser:
    """Khởi tạo CLI parser cho script benchmark SQL B0."""
    parser = argparse.ArgumentParser(
        description="SQL Index Benchmark (EXPLAIN ANALYZE) cho 6 truy vấn B0 của Semantic Layer.",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=5,
        help="Số lần đo thực tế mỗi truy vấn sau warmup (mặc định: 5).",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=1,
        help="Số lần chạy làm nóng buffer cache trước khi đo (mặc định: 1).",
    )
    parser.add_argument(
        "--seed-benchmark",
        action="store_true",
        help="Tự động nạp lại profile `benchmark` (10k/150/100k/200k) bằng `migrator` trước khi đo.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Seed dùng khi bật `--seed-benchmark` (mặc định: 42).",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="",
        help="Đường dẫn lưu JSON kết quả (vd: eval/results/benchmark/local/sql_benchmark.json).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chỉ biên dịch và in 6 câu `EXPLAIN ANALYZE` SQL + `params`, không kết nối PostgreSQL.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Điểm vào CLI của SQL Index Benchmark B0."""
    args = _build_arg_parser().parse_args(argv)

    if args.dry_run:
        compiled = compile_benchmark_cases()
        print(f"=== SQL Index Benchmark B0 Dry-Run ({len(compiled)} queries) ===")
        for case, generated in compiled:
            print(f"\n--- {case.case_id}: {case.description} [fact={generated.fact_table}] ---")
            print(build_explain_sql(generated))
            print(f"Params: {generated.params}")
        print("\nDry-run hoàn tất: 6/6 truy vấn B0 hợp lệ qua QueryValidator & SQLGenerator.")
        return 0

    load_dotenv()
    readonly_url = os.environ.get("DATABASE_URL_BI_READONLY", "").strip()
    if not readonly_url:
        raise RuntimeError(
            "Thiếu biến môi trường DATABASE_URL_BI_READONLY (hoặc chạy kèm `--dry-run` để xem trước 6 câu SQL)."
        )

    if args.seed_benchmark:
        migrator_url = os.environ.get("DATABASE_URL_MIGRATOR", "").strip()
        if not migrator_url:
            raise RuntimeError("Thiếu DATABASE_URL_MIGRATOR khi bật cờ `--seed-benchmark`.")
        dataset = generate_dataset("benchmark", seed=args.seed)
        load_to_postgres(dataset, migrator_url, truncate=True)

    results = asyncio.run(run_sql_benchmark(readonly_url, runs=args.runs, warmup=args.warmup))

    print("=== Kết quả SQL Index Benchmark B0 (EXPLAIN ANALYZE) ===")
    for item in results:
        status_label = "PASS" if item.passed else "FAIL"
        print(
            f"[{status_label}] {item.case_id} ({item.fact_table}): "
            f"p50={item.p50_ms:.2f}ms | p95={item.p95_ms:.2f}ms | "
            f"expect_index={item.expect_index_scan} | "
            f"indexes={item.indexes_used} | fact_seq_scans={item.fact_seq_scans}"
        )

    if args.output:
        out_path = Path(args.output)
        save_benchmark_report(results, out_path)
        print(f"Đã xuất báo cáo JSON tại: {out_path}")

    return 0 if all(item.passed for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
