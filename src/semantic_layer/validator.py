"""Bộ kiểm duyệt truy vấn (QueryValidator) cho Semantic Layer.

Kiểm tra toàn bộ luật nghiệp vụ và bảo mật trước khi sinh SQL:
- Whitelist Measure, KPI, Dimension, toán tử lọc.
- Chống cộng trùng (Single-Fact-Per-Query và ma trận tương thích).
- Kiểm tra kiểu/định dạng giá trị lọc, khoảng thời gian tối đa, period_comparison.
- Kiểm tra order_by và các giới hạn số lượng phía server.
"""

from __future__ import annotations

import re  # thư viện dùng để kiểm tra định dạng chuỗi, tìm kiếm, trích xuất hoặc thay thế văn bản theo một mẫu (pattern) định sẵn.
from dataclasses import dataclass
from datetime import date
from typing import Any

from pydantic import ValidationError

from src.semantic_layer.catalog import (
    MAX_DATE_RANGE_DAYS,
    MAX_DIMENSIONS,
    MAX_FILTERS,
    MAX_IN_VALUES,
    MAX_LIMIT,
    MAX_METRICS,
    DimensionDataType,
    FactTable,
    SemanticCatalog,
)
from src.semantic_layer.models import QueryFilter, SemanticQuery

# Định dạng tháng hợp lệ: YYYY - MM (01 -> 12)
MONTH_PATTERN = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")

# Các khóa gợi ý người dùng/LLM cố gửi raw SQL vào payload
RAW_SQL_KEYS = frozenset({"sql", "raw_sql", "query_sql"})


# Lớp lỗi validation (không retry) trả mã lỗi chuẩn cho Query Worker / Orchestrator
class SemanticValidationError(Exception):
    """Lỗi validation không retry kèm mã lỗi chuẩn và thông báo tiếng Việt an toàn."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"{error_code}: {message}")


@dataclass(frozen=True)
class ValidatedQuery:
    """Truy vấn đã vượt qua toàn bộ bước kiểm duyệt, sẵn sàng cho SQLGenerator."""

    query: SemanticQuery
    fact_table: FactTable  # Bảng fact duy nhất của truy vấn ("transactions" hoặc "sessions")


# --- Các hàm phụ trợ nhỏ để kiểm tra kiểu dữ liệu và khoảng thời gian ---
def _parse_date(value: Any) -> date:
    """Kiểm tra và chuyển giá trị ngày về kiểu date (hỗ trợ date hoặc chuỗi YYYY-MM-DD)."""
    if type(value) is date:
        return value
    if isinstance(value, str) and len(value) == 10:
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise SemanticValidationError(
        "INVALID_FILTER_VALUE",
        "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
    )


def _parse_month(value: Any) -> tuple[int, int]:
    """Kiểm tra chuỗi tháng YYYY-MM và trả về cặp (năm, tháng)."""
    if isinstance(value, str) and MONTH_PATTERN.match(value):
        year_str, month_str = value.split("-")
        return int(year_str), int(month_str)
    raise SemanticValidationError(
        "INVALID_FILTER_VALUE",
        "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
    )


def _check_scalar_value(value: Any, data_type: DimensionDataType) -> None:
    """Kiểm tra 1 giá trị đơn khớp với kiểu ngữ nghĩa của Dimension."""
    # Trong Python, bool là lớp con của int (isinstance(True, int) == True) nên phải chặn trước
    if isinstance(value, bool):
        raise SemanticValidationError(
            "INVALID_FILTER_VALUE",
            "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
        )

    if data_type == "date":
        _parse_date(value)
    elif data_type == "month":
        _parse_month(value)
    elif data_type == "string":
        if not isinstance(value, str) or not value.strip():
            raise SemanticValidationError(
                "INVALID_FILTER_VALUE",
                "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
            )
    elif data_type == "integer":
        if not isinstance(value, int) or value < 1:
            raise SemanticValidationError(
                "INVALID_FILTER_VALUE",
                "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
            )


def _check_date_range(low: date, high: date) -> None:
    """Đảm bảo low <= high và khoảng ngày không vượt quá MAX_DATE_RANGE_DAYS."""
    if low > high:
        raise SemanticValidationError(
            "INVALID_FILTER_VALUE",
            "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
        )
    if (high - low).days > MAX_DATE_RANGE_DAYS:
        raise SemanticValidationError(
            "DATE_RANGE_EXCEEDED",
            "Khoảng thời gian truy vấn vượt quá giới hạn tối đa cho phép.",
        )


def _check_month_range(low: tuple[int, int], high: tuple[int, int]) -> None:
    """Đảm bảo low <= high và tổng số tháng trong khoảng không vượt quá 12 tháng."""
    if low > high:
        raise SemanticValidationError(
            "INVALID_FILTER_VALUE",
            "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
        )
    months_count = (high[0] - low[0]) * 12 + (high[1] - low[1]) + 1
    if months_count > 12:
        raise SemanticValidationError(
            "DATE_RANGE_EXCEEDED",
            "Khoảng thời gian truy vấn vượt quá giới hạn tối đa cho phép.",
        )


# --- Lớp chính kiểm duyệt SemanticQuery ---
class QueryValidator:
    """Kiểm duyệt SemanticQuery dựa trên danh mục tĩnh SemanticCatalog."""

    def __init__(self, catalog: SemanticCatalog | None = None) -> None:
        if catalog is not None:
            self.catalog = catalog
        else:
            self.catalog = SemanticCatalog()

    def validate_raw(self, raw_data: Any) -> ValidatedQuery:
        """Kiểm duyệt đầu vào thô (dict / str / SemanticQuery), chặn raw SQL ngay từ cửa."""
        if isinstance(raw_data, str):
            raise SemanticValidationError(
                "RAW_SQL_REJECTED",
                "Hệ thống không cho phép thực thi truy vấn SQL tùy ý.",
            )

        if isinstance(raw_data, SemanticQuery):
            return self.validate(raw_data)

        if not isinstance(raw_data, dict):
            raise SemanticValidationError(
                "INVALID_REQUEST",
                "Yêu cầu không đúng định dạng hoặc thiếu trường bắt buộc.",
            )

        # Phát hiện khóa gợi ý raw SQL trước khi parse Pydantic
        if any(str(key).lower() in RAW_SQL_KEYS for key in raw_data):
            raise SemanticValidationError(
                "RAW_SQL_REJECTED",
                "Hệ thống không cho phép thực thi truy vấn SQL tùy ý.",
            )

        try:
            query = SemanticQuery.model_validate(raw_data)
        except ValidationError as exc:
            raise SemanticValidationError(
                "INVALID_REQUEST",
                "Yêu cầu không đúng định dạng hoặc thiếu trường bắt buộc.",
            ) from exc

        return self.validate(query)

    def validate(self, query: SemanticQuery) -> ValidatedQuery:
        """Kiểm duyệt toàn bộ 6 nhóm quy tắc của SemanticQuery."""
        fact_table = self._validate_metrics(query)
        self._validate_dimensions(query, fact_table)
        self._validate_filters(query, fact_table)
        self._validate_period_comparison(query)
        self._validate_order_by(query)
        self._validate_limit(query)
        return ValidatedQuery(query=query, fact_table=fact_table)

    def _validate_metrics(self, query: SemanticQuery) -> FactTable:
        """Bước 1: Kiểm tra measures, kpis và luật Single-Fact-Per-Query."""
        total_metrics = len(query.measures) + len(query.kpis)
        if total_metrics == 0:
            raise SemanticValidationError(
                "INVALID_REQUEST",
                "Yêu cầu không đúng định dạng hoặc thiếu trường bắt buộc.",
            )
        if total_metrics > MAX_METRICS:
            raise SemanticValidationError(
                "TOO_MANY_METRICS",
                "Số lượng chỉ số và KPI trong một truy vấn vượt quá giới hạn.",
            )

        fact_tables: set[FactTable] = set()

        for measure_name in query.measures:
            measure = self.catalog.get_measure(measure_name)
            if measure is None:
                raise SemanticValidationError(
                    "UNKNOWN_MEASURE",
                    "Chỉ số yêu cầu không nằm trong danh mục dữ liệu hỗ trợ.",
                )
            fact_tables.add(measure.fact_table)

        for kpi_name in query.kpis:
            kpi = self.catalog.get_kpi(kpi_name)
            if kpi is None:
                raise SemanticValidationError(
                    "UNKNOWN_KPI",
                    "KPI yêu cầu không nằm trong danh mục hỗ trợ.",
                )
            fact_tables.add(kpi.fact_table)

        if len(fact_tables) > 1:
            raise SemanticValidationError(
                "INCOMPATIBLE_FACT_TABLES",
                "Không thể kết hợp các chỉ số từ hai nguồn dữ liệu khác nhau trong cùng một truy vấn.",
            )

        return next(iter(fact_tables))

    def _validate_dimensions(self, query: SemanticQuery, fact_table: FactTable) -> None:
        """Bước 2: Kiểm tra danh sách dimensions và độ tương thích với bảng fact."""
        if len(query.dimensions) > MAX_DIMENSIONS:
            raise SemanticValidationError(
                "TOO_MANY_DIMENSIONS",
                "Số chiều phân tích trong một truy vấn vượt quá giới hạn.",
            )

        for dim_name in query.dimensions:
            if self.catalog.get_dimension(dim_name) is None:
                raise SemanticValidationError(
                    "UNKNOWN_DIMENSION",
                    "Chiều phân tích yêu cầu không nằm trong danh mục hỗ trợ.",
                )
            if not self.catalog.is_dimension_compatible(dim_name, fact_table):
                raise SemanticValidationError(
                    "INCOMPATIBLE_DIMENSION",
                    "Chiều phân tích không tương thích với chỉ số đã chọn.",
                )

    def _validate_filters(self, query: SemanticQuery, fact_table: FactTable) -> None:
        """Bước 3: Kiểm tra số lượng, whitelist chiều/toán tử, kiểu giá trị và khoảng thời gian."""
        if len(query.filters) > MAX_FILTERS:
            raise SemanticValidationError(
                "TOO_MANY_FILTERS",
                "Số lượng bộ lọc trong một truy vấn vượt quá giới hạn.",
            )

        # Ghi nhận biên >= và <= rời rạc trên date / month để kiểm tra khoảng thời gian
        date_low: date | None = None
        date_high: date | None = None
        month_low: tuple[int, int] | None = None
        month_high: tuple[int, int] | None = None

        for flt in query.filters:
            self._validate_single_filter(flt, fact_table)

            if flt.field == "date" and flt.op == ">=":
                current_date = _parse_date(flt.value)
                date_low = current_date if date_low is None else max(date_low, current_date)
            elif flt.field == "date" and flt.op == "<=":
                current_date = _parse_date(flt.value)
                date_high = current_date if date_high is None else min(date_high, current_date)
            elif flt.field == "month" and flt.op == ">=":
                current_month = _parse_month(flt.value)
                month_low = current_month if month_low is None else max(month_low, current_month)
            elif flt.field == "month" and flt.op == "<=":
                current_month = _parse_month(flt.value)
                month_high = current_month if month_high is None else min(month_high, current_month)

        if date_low is not None and date_high is not None:
            _check_date_range(date_low, date_high)
        if month_low is not None and month_high is not None:
            _check_month_range(month_low, month_high)

    def _validate_single_filter(self, flt: QueryFilter, fact_table: FactTable) -> None:
        """Kiểm duyệt chi tiết một bộ lọc đơn lẻ."""
        dim_spec = self.catalog.get_dimension(flt.field)
        if dim_spec is None:
            raise SemanticValidationError(
                "UNKNOWN_DIMENSION",
                "Chiều phân tích yêu cầu không nằm trong danh mục hỗ trợ.",
            )
        if not self.catalog.is_dimension_compatible(flt.field, fact_table):
            raise SemanticValidationError(
                "INCOMPATIBLE_DIMENSION",
                "Chiều phân tích không tương thích với chỉ số đã chọn.",
            )
        if flt.op not in dim_spec.allowed_operators:
            raise SemanticValidationError(
                "INVALID_FILTER_OPERATOR",
                "Toán tử lọc không được hỗ trợ.",
            )

        if flt.op == "IN":
            if not isinstance(flt.value, list) or len(flt.value) == 0:
                raise SemanticValidationError(
                    "INVALID_FILTER_VALUE",
                    "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
                )
            if len(flt.value) > MAX_IN_VALUES:
                raise SemanticValidationError(
                    "FILTER_VALUE_TOO_LARGE",
                    "Danh sách giá trị trong bộ lọc vượt quá giới hạn cho phép.",
                )
            for item in flt.value:
                _check_scalar_value(item, dim_spec.data_type)
            return

        if flt.op == "BETWEEN":
            if not isinstance(flt.value, list) or len(flt.value) != 2:
                raise SemanticValidationError(
                    "INVALID_FILTER_VALUE",
                    "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
                )
            low_val, high_val = flt.value
            _check_scalar_value(low_val, dim_spec.data_type)
            _check_scalar_value(high_val, dim_spec.data_type)

            if dim_spec.data_type == "date":
                _check_date_range(_parse_date(low_val), _parse_date(high_val))
            elif dim_spec.data_type == "month":
                _check_month_range(_parse_month(low_val), _parse_month(high_val))
            elif dim_spec.data_type == "integer":
                if isinstance(low_val, int) and isinstance(high_val, int) and low_val > high_val:
                    raise SemanticValidationError(
                        "INVALID_FILTER_VALUE",
                        "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
                    )
            return

        # Các toán tử giá trị đơn: =, !=, >=, <=
        if isinstance(flt.value, list):
            raise SemanticValidationError(
                "INVALID_FILTER_VALUE",
                "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
            )
        _check_scalar_value(flt.value, dim_spec.data_type)

    def _validate_period_comparison(self, query: SemanticQuery) -> None:
        """Bước 4: Kiểm tra period_comparison khi dùng KPI revenue_growth."""
        needs_prior = "revenue_growth" in query.kpis

        if needs_prior and query.period_comparison is None:
            raise SemanticValidationError(
                "INVALID_FILTER_VALUE",
                "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
            )

        if query.period_comparison is None:
            return

        comp = query.period_comparison
        if comp.dimension == "date":
            _parse_date(comp.current)
            _parse_date(comp.prior)
        else:
            _parse_month(comp.current)
            _parse_month(comp.prior)

        if comp.current == comp.prior:
            raise SemanticValidationError(
                "INVALID_FILTER_VALUE",
                "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
            )

        # Không đặt filter trùng mâu thuẫn trên cùng chiều thời gian của period_comparison
        for flt in query.filters:
            if flt.field == comp.dimension:
                raise SemanticValidationError(
                    "INVALID_FILTER_VALUE",
                    "Giá trị bộ lọc không đúng định dạng hoặc kiểu dữ liệu.",
                )

    def _validate_order_by(self, query: SemanticQuery) -> None:
        """Bước 5: Mọi trường trong order_by phải thuộc measures, kpis hoặc dimensions của truy vấn."""
        allowed_fields = set(query.measures) | set(query.kpis) | set(query.dimensions)
        for item in query.order_by:
            if item.field not in allowed_fields:
                raise SemanticValidationError(
                    "INVALID_REQUEST",
                    "Yêu cầu không đúng định dạng hoặc thiếu trường bắt buộc.",
                )

    def _validate_limit(self, query: SemanticQuery) -> None:
        """Bước 6: Kiểm tra limit nằm trong [1, MAX_LIMIT]."""
        if query.limit < 1:
            raise SemanticValidationError(
                "INVALID_REQUEST",
                "Yêu cầu không đúng định dạng hoặc thiếu trường bắt buộc.",
            )
        if query.limit > MAX_LIMIT:
            raise SemanticValidationError(
                "LIMIT_EXCEEDED",
                "Số dòng kết quả yêu cầu vượt quá giới hạn tối đa.",
            )
