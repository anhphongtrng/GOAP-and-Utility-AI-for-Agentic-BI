"""Bộ sinh SQL tham số hóa (SQLGenerator) cho Semantic Layer.

Chuyển đổi ValidatedQuery thành câu lệnh SQL PostgreSQL (asyncpg $1, $2, ...) an toàn:
- Tra cứu 100% tên bảng, cột, biểu thức từ SemanticCatalog (không nội suy chuỗi từ input).
- Tự động chèn t.status = 'SUCCESS' cho mọi truy vấn trên bảng transactions.
- Chỉ sinh INNER JOIN many-to-one theo chiều sử dụng, không lặp bảng JOIN.
- Hỗ trợ 3 KPI đơn kỳ (NULLIF chống chia 0) và revenue_growth (so sánh 2 kỳ).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from src.semantic_layer.catalog import (
    FACT_TABLE_SQL,
    MANDATORY_FACT_WHERE,
    DimensionDataType,
    FactTable,
    SemanticCatalog,
)
from src.semantic_layer.models import SemanticQuery
from src.semantic_layer.validator import ValidatedQuery


@dataclass(frozen=True)
class GeneratedSQL:
    """Câu lệnh SQL tham số hóa và danh sách tham số bind sẵn sàng cho asyncpg."""

    sql: str
    params: list[Any]
    fact_table: FactTable
    limit_applied: int  # Giới hạn dòng người dùng yêu cầu (SQL dùng limit + 1 để phát hiện truncated)


# --- Các hàm phụ trợ nhỏ cho tham số bind ---
def _to_sql_value(value: Any, data_type: DimensionDataType) -> Any:
    """Chuyển giá trị lọc sang kiểu Python mà asyncpg yêu cầu (cột DATE phải là datetime.date)."""
    if data_type == "date" and isinstance(value, str):
        return date.fromisoformat(value)
    return value


def _add_param(params: list[Any], value: Any) -> str:
    """Thêm 1 giá trị vào danh sách params và trả về placeholder dạng $1, $2, ..."""
    params.append(value)
    return f"${len(params)}"


def _apply_period_filter(sql_expression: str, period_col: str, period_placeholder: str) -> str:
    """Gắn FILTER (WHERE ...) cho measure của bảng transactions khi đang so sánh 2 kỳ."""
    filter_clause = f" FILTER (WHERE {period_col} = {period_placeholder})"
    # Các biểu thức trong catalog là COALESCE(SUM(...), 0) hoặc COUNT(...)
    if sql_expression.startswith("COALESCE(") and sql_expression.endswith(", 0)"):
        inner_agg = sql_expression[len("COALESCE(") : -len(", 0)")]
        return f"COALESCE({inner_agg}{filter_clause}, 0)"
    return f"{sql_expression}{filter_clause}"


# --- Lớp chính sinh SQL ---
class SQLGenerator:
    """Sinh SQL tham số hóa 100% từ ValidatedQuery"""

    def __init__(self, catalog: SemanticCatalog | None = None) -> None:
        if catalog is not None:
            self.catalog = catalog
        else:
            self.catalog = SemanticCatalog()

    def generate(self, validated: ValidatedQuery) -> GeneratedSQL:
        """Sinh đầy đủ câu SQL SELECT và danh sách bind params."""
        query = validated.query
        fact_table = validated.fact_table
        params: list[Any] = []

        table_name, table_alias = FACT_TABLE_SQL[fact_table]

        # Bước 1: Thu thập các INNER JOIN cần thiết (không lặp)
        join_clauses = self._build_joins(query, fact_table)

        # Bước 2: Xây dựng WHERE (luôn có điều kiện bắt buộc của fact + filters + period_comparison)
        where_clauses, period_col, curr_ph, prior_ph = self._build_where(query, fact_table, params)

        # Bước 3: Xây dựng SELECT và GROUP BY
        select_clauses, group_by_clauses = self._build_select_and_group_by(
            query=query,
            fact_table=fact_table,
            period_col=period_col,
            curr_ph=curr_ph,
            prior_ph=prior_ph,
        )

        # Bước 4: Xây dựng ORDER BY an toàn
        order_by_clauses = self._build_order_by(query)

        # Bước 5: Thêm LIMIT (lấy dư 1 dòng để formatter biết kết quả có bị cắt bớt hay không)
        limit_ph = _add_param(params, query.limit + 1)

        # Ghép toàn bộ câu SQL
        lines: list[str] = [
            "SELECT",
            "    " + ",\n    ".join(select_clauses),
            f"FROM {table_name} {table_alias}",
        ]
        lines.extend(join_clauses)

        if where_clauses:
            lines.append("WHERE " + "\n  AND ".join(where_clauses))

        if group_by_clauses:
            lines.append("GROUP BY " + ", ".join(group_by_clauses))
        else:
            # Chặn trả về 1 dòng giả toàn số 0 khi không có bản ghi nào khớp WHERE
            lines.append("HAVING COUNT(*) > 0")

        if order_by_clauses:
            lines.append("ORDER BY " + ", ".join(order_by_clauses))

        lines.append(f"LIMIT {limit_ph}")

        return GeneratedSQL(
            sql="\n".join(lines),
            params=params,
            fact_table=fact_table,
            limit_applied=query.limit,
        )

    def _build_joins(self, query: SemanticQuery, fact_table: FactTable) -> list[str]:
        """Bước 1: Gom các câu INNER JOIN many-to-one theo mọi dimension xuất hiện trong truy vấn."""
        used_dimensions: list[str] = list(query.dimensions)
        for flt in query.filters:
            used_dimensions.append(flt.field)

        joins: list[str] = []
        for dim_name in used_dimensions:
            dim_spec = self.catalog.get_dimension(dim_name)
            if dim_spec is None:
                continue
            join_sql = dim_spec.join_by_fact.get(fact_table)
            if join_sql is not None and join_sql not in joins:
                joins.append(join_sql)
        return joins

    def _build_where(
        self,
        query: SemanticQuery,
        fact_table: FactTable,
        params: list[Any],
    ) -> tuple[list[str], str | None, str | None, str | None]:
        """Bước 2: Tạo danh sách mệnh đề WHERE tham số hóa."""
        where_clauses: list[str] = []

        # Luôn chèn điều kiện bắt buộc của bảng fact (ví dụ: t.status = 'SUCCESS')
        mandatory_where = MANDATORY_FACT_WHERE[fact_table]
        if mandatory_where is not None:
            where_clauses.append(mandatory_where)

        # Chuyển từng QueryFilter sang SQL tham số hóa
        for flt in query.filters:
            dim_spec = self.catalog.get_dimension(flt.field)
            assert dim_spec is not None  # Đã được QueryValidator kiểm tra
            col_sql = dim_spec.sql_by_fact[fact_table]

            if flt.op == "IN":
                assert isinstance(flt.value, list)
                sql_values = [_to_sql_value(item, dim_spec.data_type) for item in flt.value]
                placeholder = _add_param(params, sql_values)
                where_clauses.append(f"{col_sql} = ANY({placeholder})")
            elif flt.op == "BETWEEN":
                assert isinstance(flt.value, list)
                low_ph = _add_param(params, _to_sql_value(flt.value[0], dim_spec.data_type))
                high_ph = _add_param(params, _to_sql_value(flt.value[1], dim_spec.data_type))
                where_clauses.append(f"{col_sql} BETWEEN {low_ph} AND {high_ph}")
            else:
                # Toán tử đơn: =, !=, >=, <=
                placeholder = _add_param(params, _to_sql_value(flt.value, dim_spec.data_type))
                where_clauses.append(f"{col_sql} {flt.op} {placeholder}")

        # Nếu có period_comparison, lọc dữ liệu trong đúng 2 kỳ (current và prior)
        period_col: str | None = None
        curr_ph: str | None = None
        prior_ph: str | None = None

        if query.period_comparison is not None:
            comp = query.period_comparison
            comp_dim = self.catalog.get_dimension(comp.dimension)
            assert comp_dim is not None
            period_col = comp_dim.sql_by_fact[fact_table]
            curr_ph = _add_param(params, _to_sql_value(comp.current, comp_dim.data_type))
            prior_ph = _add_param(params, _to_sql_value(comp.prior, comp_dim.data_type))
            where_clauses.append(f"{period_col} IN ({curr_ph}, {prior_ph})")

        return where_clauses, period_col, curr_ph, prior_ph

    def _build_select_and_group_by(
        self,
        query: SemanticQuery,
        fact_table: FactTable,
        period_col: str | None,
        curr_ph: str | None,
        prior_ph: str | None,
    ) -> tuple[list[str], list[str]]:
        """Bước 3: Tạo danh sách cột SELECT (dimensions, measures, kpis) và GROUP BY."""
        select_clauses: list[str] = []
        group_by_clauses: list[str] = []
        seen_aliases: set[str] = set()

        # 3.1. Các chiều (dimensions) — đưa vào cả SELECT và GROUP BY
        for dim_name in query.dimensions:
            if dim_name in seen_aliases:
                continue
            dim_spec = self.catalog.get_dimension(dim_name)
            assert dim_spec is not None
            col_sql = dim_spec.sql_by_fact[fact_table]
            select_clauses.append(f"{col_sql} AS {dim_spec.name}")
            group_by_clauses.append(col_sql)
            seen_aliases.add(dim_spec.name)

        # 3.2. Các chỉ số (measures)
        for measure_name in query.measures:
            if measure_name in seen_aliases:
                continue
            measure_spec = self.catalog.get_measure(measure_name)
            assert measure_spec is not None
            expr = measure_spec.sql_expression
            if period_col is not None and curr_ph is not None:
                expr = _apply_period_filter(expr, period_col, curr_ph)
            select_clauses.append(f"{expr} AS {measure_spec.name}")
            seen_aliases.add(measure_spec.name)

        # 3.3. Các KPI
        for kpi_name in query.kpis:
            if kpi_name in seen_aliases:
                continue
            kpi_spec = self.catalog.get_kpi(kpi_name)
            assert kpi_spec is not None

            if kpi_spec.requires_prior_period == 1:
                # KPI so sánh 2 kỳ: revenue_growth (luôn kèm curr_revenue và prev_revenue để đối chiếu bằng chứng)
                assert period_col is not None and curr_ph is not None and prior_ph is not None
                curr_expr = f"COALESCE(SUM(t.total_amount) FILTER (WHERE {period_col} = {curr_ph}), 0)"
                prev_expr = f"COALESCE(SUM(t.total_amount) FILTER (WHERE {period_col} = {prior_ph}), 0)"

                if "curr_revenue" not in seen_aliases:
                    select_clauses.append(f"{curr_expr} AS curr_revenue")
                    seen_aliases.add("curr_revenue")
                if "prev_revenue" not in seen_aliases:
                    select_clauses.append(f"{prev_expr} AS prev_revenue")
                    seen_aliases.add("prev_revenue")

                growth_expr = f"({curr_expr} - {prev_expr})::NUMERIC / NULLIF({prev_expr}, 0)"
                select_clauses.append(f"{growth_expr} AS {kpi_spec.name}")
                seen_aliases.add(kpi_spec.name)
            else:
                # 3 KPI đơn kỳ: tra cứu biểu thức tử số và mẫu số từ catalog
                nume_spec = self.catalog.get_measure(kpi_spec.nume)
                deno_spec = self.catalog.get_measure(kpi_spec.deno)
                assert nume_spec is not None and deno_spec is not None

                nume_expr = nume_spec.sql_expression
                deno_expr = deno_spec.sql_expression
                if period_col is not None and curr_ph is not None:
                    nume_expr = _apply_period_filter(nume_expr, period_col, curr_ph)
                    deno_expr = _apply_period_filter(deno_expr, period_col, curr_ph)

                kpi_expr = f"({nume_expr})::NUMERIC / NULLIF({deno_expr}, 0)"
                select_clauses.append(f"{kpi_expr} AS {kpi_spec.name}")
                seen_aliases.add(kpi_spec.name)

        return select_clauses, group_by_clauses

    def _build_order_by(self, query: SemanticQuery) -> list[str]:
        """Bước 4: Sinh ORDER BY bằng tên chuẩn tra từ catalog kèm NULLS LAST."""
        order_clauses: list[str] = []
        for item in query.order_by:
            # Tra lại tên tĩnh trong catalog để tăng chiều sâu phòng thủ
            safe_alias = self._resolve_safe_alias(item.field)
            order_clauses.append(f"{safe_alias} {item.direction} NULLS LAST")
        return order_clauses

    def _resolve_safe_alias(self, field_name: str) -> str:
        """Lấy tên alias an toàn từ danh mục tĩnh (measure / kpi / dimension)."""
        measure = self.catalog.get_measure(field_name)
        if measure is not None:
            return measure.name
        kpi = self.catalog.get_kpi(field_name)
        if kpi is not None:
            return kpi.name
        dimension = self.catalog.get_dimension(field_name)
        if dimension is not None:
            return dimension.name
        raise ValueError(f"Trường sắp xếp không hợp lệ: {field_name}")
