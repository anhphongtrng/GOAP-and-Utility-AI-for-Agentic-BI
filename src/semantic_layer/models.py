"""Các Pydantic model đầu vào và đầu ra cho Semantic Layer.

File này chỉ định nghĩa cấu trúc dữ liệu (schema) và kiểu dữ liệu cơ bản:
- Đầu vào: QueryFilter, PeriodComparison, OrderBy, SemanticQuery
- Đầu ra: KPIStatus, QueryResultMetadata, QueryResult

Các quy tắc nghiệp vụ (whitelist catalog, chống trộn 2 fact, giới hạn số chiều/filter,
kiểm tra khoảng ngày...) sẽ nằm ở validator.py để trả về đúng mã lỗi chuẩn.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.semantic_layer.catalog import DEFAULT_LIMIT, MAX_LIMIT, FactTable

# Kiểu dữ liệu cho giá trị trong bộ lọc WHERE (1 giá trị đơn hoặc danh sách cho IN / BETWEEN)
FilterScalar = str | int | float | date
FilterValue = FilterScalar | list[FilterScalar]

# Kiểu dữ liệu cho từng ô trong bảng kết quả trả về từ PostgreSQL
RowValue = str | int | float | Decimal | date | None


# Trạng thái tính toán của KPI
class KPIStatus(StrEnum):
    OK = "OK"
    UNDEFINED_ZERO_DENOMINATOR = "UNDEFINED_ZERO_DENOMINATOR"
    UNDEFINED_ZERO_PRIOR_PERIOD = "UNDEFINED_ZERO_PRIOR_PERIOD"
    UNDEFINED_MISSING_PRIOR_PERIOD = "UNDEFINED_MISSING_PRIOR_PERIOD"


# Điều kiện lọc trong danh sách filter (month = "2025-11")
class QueryFilter(BaseModel):
    """Single filter condition on a semantic dimension."""

    model_config = ConfigDict(extra="forbid")  # forbid để cấm truyền thêm trường lạ

    field: str = Field(min_length=1)  # Tên dimension cần lọc (validator sẽ đối chiếu catalog)
    op: str = Field(min_length=1)  # Toán tử lọc (validator sẽ kiểm tra whitelist 6 toán tử)
    value: FilterValue  # Giá trị lọc (đơn hoặc list cho IN / BETWEEN)

    @field_validator("value", mode="before")
    @classmethod
    def _reject_boolean_value(cls, raw_value: Any) -> Any:
        """Chặn giá trị boolean trước khi Pydantic v2 tự ép kiểu `True -> 1` / `False -> 0`."""
        if isinstance(raw_value, bool):
            raise ValueError("Filter value must not be a boolean.")
        if isinstance(raw_value, list) and any(isinstance(item, bool) for item in raw_value):
            raise ValueError("Filter list values must not contain booleans.")
        return raw_value


# Thông tin so sánh 2 kỳ cho KPI revenue_growth ( tháng 2025-11 so với 2025-10)
class PeriodComparison(BaseModel):
    """Current and prior period definition for revenue_growth."""

    model_config = ConfigDict(extra="forbid")

    dimension: Literal["month", "date"]  # Chỉ hỗ trợ so sánh theo tháng hoặc ngày
    current: str = Field(min_length=1)  # Kỳ hiện tại (vd: "2025-11")
    prior: str = Field(min_length=1)  # Kỳ trước (vd: "2025-10")


# Quy tắc sắp xếp kết quả trong order_by
class OrderBy(BaseModel):
    """Sort rule for query results."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1)  # Tên measure, kpi hoặc dimension cần sắp xếp
    direction: Literal["ASC", "DESC"] = "DESC"  # Chiều sắp xếp mặc định giảm dần


# Cấu trúc truy vấn đầu vào duy nhất mà Agent / Worker gửi vào Semantic Layer
class SemanticQuery(BaseModel):
    """Structured BI query contract accepted by the Semantic Layer."""

    model_config = ConfigDict(extra="forbid")

    measures: list[str] = Field(default_factory=list)  # Danh sách measure muốn lấy
    kpis: list[str] = Field(default_factory=list)  # Danh sách KPI muốn tính
    dimensions: list[str] = Field(default_factory=list)  # Các chiều gom nhóm (GROUP BY)
    filters: list[QueryFilter] = Field(default_factory=list)  # Danh sách điều kiện lọc (WHERE)
    period_comparison: PeriodComparison | None = None  # Bắt buộc khi kpis có "revenue_growth"
    order_by: list[OrderBy] = Field(default_factory=list)  # Danh sách sắp xếp (ORDER BY)
    limit: int = DEFAULT_LIMIT  # Số dòng tối đa muốn lấy (validator sẽ chặn <= 0 hoặc > MAX_LIMIT)


# Metadata đi kèm mỗi kết quả truy vấn thành công
class QueryResultMetadata(BaseModel):
    """Metadata chuẩn hóa của một truy vấn đã thực thi thành công."""

    model_config = ConfigDict(extra="forbid")

    fact_table: FactTable  # Bảng fact đã truy vấn ("transactions" hoặc "sessions")
    row_count: int = Field(ge=0)  # Số dòng thực tế trong rows
    is_empty: bool  # True nếu không có dữ liệu khớp (vẫn là COMPLETED, không phải lỗi)
    truncated: bool = False  # True nếu dữ liệu bị cắt bớt bởi limit
    limit_applied: int = Field(ge=1, le=MAX_LIMIT)  # Giới hạn dòng thực tế đã áp dụng
    filters_applied: list[QueryFilter] = Field(default_factory=list)  # Các bộ lọc đã chạy
    kpi_statuses: dict[str, KPIStatus] = Field(default_factory=dict)  # Trạng thái từng KPI
    execution_ms: int = Field(ge=0)  # Thời gian thực thi truy vấn (ms)


# Kết quả chuẩn hóa trả về từ Semantic Layer (kể cả khi kết quả rỗng)
class QueryResult(BaseModel):
    """Kết quả đầu ra chuẩn hóa của Semantic Layer."""

    model_config = ConfigDict(extra="forbid")

    query_id: str = Field(min_length=1)  # Mã định danh truy vấn để đối chiếu bằng chứng
    status: Literal["COMPLETED"] = "COMPLETED"  # Thành công luôn là COMPLETED (lỗi đi luồng QueryFailed)
    rows: list[dict[str, RowValue]] = Field(default_factory=list)  # Dữ liệu từng dòng kết quả
    metadata: QueryResultMetadata  # Thông tin mô tả đi kèm
