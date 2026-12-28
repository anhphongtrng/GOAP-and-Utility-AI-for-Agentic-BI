"""Bộ tính KPI dùng chung (KPICalculator) và chuẩn hóa kết quả (ResultFormatter) cho Semantic Layer.

File này đứng cuối đường ống của Semantic Layer (ngay sau `engine.py`):
- Nhận `RawQueryOutput` (dữ liệu thô từ PostgreSQL qua `asyncpg`) và `query_id`.
- Phát hiện và cắt dòng dư từ kỹ thuật `LIMIT + 1` để gán cờ `metadata.truncated`.
- Chuẩn hóa kiểu dữ liệu từng ô (Decimal → float với độ chính xác cố định, date → ISO string)
  để an toàn khi serialize JSON và đối chiếu bằng chứng ở `EvidenceVerifier`.
- Xác định chính xác `kpi_statuses` cho từng KPI (kể cả khi chia 0, thiếu kỳ trước hoặc kết quả rỗng).
- Cung cấp `KPICalculator` (công thức thuần Python) để Orchestrator dùng chung trong bước
  `ComputeDerivedKPI` ở các truy vấn đa bước, đảm bảo 100% nhất quán công thức với Semantic Layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from src.semantic_layer.catalog import SemanticCatalog
from src.semantic_layer.engine import RawQueryOutput
from src.semantic_layer.models import (
    KPIStatus,
    QueryResult,
    QueryResultMetadata,
    RowValue,
    SemanticQuery,
)

# Số chữ số thập phân chuẩn hóa cho từng nhóm giá trị
MONEY_DECIMAL_PLACES = 2  # Khớp kiểu NUMERIC(14, 2) của cột doanh thu trong PostgreSQL
KPI_DECIMAL_PLACES = 4  # Theo spec semantic-catalog.md: tối thiểu 4 chữ số thập phân cho KPI

# Kiểu số chấp nhận đầu vào cho KPICalculator
NumericInput = int | float | Decimal | None

# Độ ưu tiên khi gộp trạng thái KPI trên nhiều dòng (GROUP BY):
# Trạng thái lỗi/không xác định luôn ưu tiên cao hơn OK để không che giấu dòng chia 0 hoặc thiếu kỳ trước.
_KPI_STATUS_PRIORITY: dict[KPIStatus, int] = {
    KPIStatus.OK: 0,
    KPIStatus.UNDEFINED_ZERO_DENOMINATOR: 1,
    KPIStatus.UNDEFINED_ZERO_PRIOR_PERIOD: 2,
    KPIStatus.UNDEFINED_MISSING_PRIOR_PERIOD: 3,
}


@dataclass(frozen=True)
class KPIValue:
    """Giá trị KPI kèm mã trạng thái chuẩn (dùng chung cho formatter và Orchestrator)."""

    value: float | None
    status: KPIStatus


def _to_decimal(value: NumericInput) -> Decimal | None:
    """Chuyển đổi an toàn int / float / Decimal sang Decimal để tính toán chính xác."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise TypeError("Không chấp nhận giá trị boolean làm đầu vào số học cho KPI.")
    if isinstance(value, Decimal):
        return value
    # Chuyển qua str(value) với float để tránh sai số nhị phân (vd: Decimal(0.1) != Decimal("0.1"))
    return Decimal(str(value))


def _round_decimal_to_float(value: Decimal, decimal_places: int) -> float:
    """Làm tròn Decimal theo ROUND_HALF_UP rồi đổi sang float sạch (loại bỏ -0.0)."""
    quantizer = Decimal("1").scaleb(-decimal_places)
    rounded = value.quantize(quantizer, rounding=ROUND_HALF_UP)
    result = float(rounded)
    # Tránh trả về -0.0 khi làm tròn số âm rất nhỏ gần 0
    return 0.0 if result == 0.0 else result


class KPICalculator:
    """Bộ công thức tính 4 KPI chuẩn dùng chung giữa Semantic Layer và Orchestrator.

    Tất cả phép chia đều dùng `Decimal` để tránh sai số dấu phẩy động, làm tròn 4 chữ số thập phân
    và luôn trả về `KPIValue(value, status)` thay vì ném `ZeroDivisionError`.
    """

    @staticmethod
    def safe_ratio(numerator: NumericInput, denominator: NumericInput) -> KPIValue:
        """Tính tỷ số `numerator / denominator` an toàn, trả về UNDEFINED_ZERO_DENOMINATOR nếu mẫu = 0."""
        num = _to_decimal(numerator)
        den = _to_decimal(denominator)

        if num is None or den is None or den == 0:
            return KPIValue(value=None, status=KPIStatus.UNDEFINED_ZERO_DENOMINATOR)

        ratio = num / den
        return KPIValue(
            value=_round_decimal_to_float(ratio, KPI_DECIMAL_PLACES),
            status=KPIStatus.OK,
        )

    @classmethod
    def revenue_per_buyer(cls, total_revenue: NumericInput, buyer_count: NumericInput) -> KPIValue:
        """Tính doanh thu trung bình trên mỗi người mua (`total_revenue / buyer_count`)."""
        return cls.safe_ratio(total_revenue, buyer_count)

    @classmethod
    def average_transaction_value(
        cls,
        total_revenue: NumericInput,
        transaction_count: NumericInput,
    ) -> KPIValue:
        """Tính giá trị trung bình trên mỗi giao dịch thành công (`total_revenue / transaction_count`)."""
        return cls.safe_ratio(total_revenue, transaction_count)

    @classmethod
    def average_session_duration(
        cls,
        total_playtime: NumericInput,
        session_count: NumericInput,
    ) -> KPIValue:
        """Tính thời gian chơi trung bình mỗi phiên, đơn vị giây (`total_playtime / session_count`)."""
        return cls.safe_ratio(total_playtime, session_count)

    @staticmethod
    def revenue_growth(curr_revenue: NumericInput, prior_revenue: NumericInput) -> KPIValue:
        """Tính tỷ lệ tăng trưởng doanh thu `(curr_revenue - prior_revenue) / prior_revenue`.

        Quy ước trạng thái theo `docs/specs/data-layer/semantic-catalog.md`:
        - `prior_revenue is None` → `UNDEFINED_MISSING_PRIOR_PERIOD` (thiếu dữ liệu kỳ trước).
        - `prior_revenue == 0` → `UNDEFINED_ZERO_PRIOR_PERIOD` (doanh thu kỳ trước bằng 0).
        - `curr_revenue is None` nhưng `prior_revenue > 0` → coi kỳ hiện tại là 0 (tăng trưởng `-1.0`).
        """
        prior = _to_decimal(prior_revenue)
        if prior is None:
            return KPIValue(value=None, status=KPIStatus.UNDEFINED_MISSING_PRIOR_PERIOD)
        if prior == 0:
            return KPIValue(value=None, status=KPIStatus.UNDEFINED_ZERO_PRIOR_PERIOD)

        curr = _to_decimal(curr_revenue)
        if curr is None:
            curr = Decimal("0")

        growth = (curr - prior) / prior
        return KPIValue(
            value=_round_decimal_to_float(growth, KPI_DECIMAL_PLACES),
            status=KPIStatus.OK,
        )


class ResultFormatter:
    """Chuẩn hóa kết quả thô từ PostgreSQL (`RawQueryOutput`) thành `QueryResult` thống nhất."""

    def __init__(self, catalog: SemanticCatalog | None = None) -> None:
        self.catalog = catalog if catalog is not None else SemanticCatalog()

    def format(self, raw_output: RawQueryOutput, query_id: str) -> QueryResult:
        """Chuyển đổi `RawQueryOutput` sang `QueryResult` chuẩn.

        Lưu ý quy tắc phân biệt Rỗng vs Lỗi:
        - Nếu `raw_output.rows` rỗng → vẫn trả `status="COMPLETED"`, `rows=[]`,
          `metadata.row_count=0`, `metadata.is_empty=True` (KHÔNG phải `QueryFailed`).
        """
        cleaned_query_id = query_id.strip()
        if not cleaned_query_id:
            raise ValueError("query_id không được để trống.")

        limit_applied = raw_output.generated.limit_applied
        raw_rows = raw_output.rows

        # SQLGenerator luôn dùng `LIMIT limit + 1`: nếu trả về nhiều hơn `limit_applied` dòng
        # thì chắc chắn dữ liệu bị cắt bớt và phải bỏ dòng dư thứ (limit + 1) trước khi format.
        truncated = len(raw_rows) > limit_applied
        effective_rows = raw_rows[:limit_applied]

        formatted_rows = [
            self._normalize_row(row, raw_output.query)
            for row in effective_rows
        ]
        kpi_statuses = self._compute_kpi_statuses(formatted_rows, raw_output.query)

        metadata = QueryResultMetadata(
            fact_table=raw_output.generated.fact_table,
            row_count=len(formatted_rows),
            is_empty=len(formatted_rows) == 0,
            truncated=truncated,
            limit_applied=limit_applied,
            filters_applied=list(raw_output.query.filters),
            kpi_statuses=kpi_statuses,
            execution_ms=max(0, raw_output.execution_ms),
        )

        return QueryResult(
            query_id=cleaned_query_id,
            status="COMPLETED",
            rows=formatted_rows,
            metadata=metadata,
        )

    def _normalize_row(self, raw_row: dict[str, Any], query: SemanticQuery) -> dict[str, RowValue]:
        """Chuẩn hóa kiểu dữ liệu cho từng cột trong một dòng kết quả."""
        normalized: dict[str, RowValue] = {}
        for col_name, value in raw_row.items():
            normalized[col_name] = self._normalize_cell(col_name, value, query)
        return normalized

    def _normalize_cell(self, col_name: str, value: Any, query: SemanticQuery) -> RowValue:
        """Chuyển đổi giá trị 1 ô từ kiểu `asyncpg`/PostgreSQL sang kiểu `RowValue` nhất quán."""
        if value is None:
            return None

        # Ngày / datetime từ PostgreSQL → chuỗi ISO YYYY-MM-DD (khớp bi_sample và JSON)
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()

        # Giá trị KPI: làm tròn 4 chữ số thập phân
        if col_name in query.kpis or self.catalog.get_kpi(col_name) is not None:
            dec = _to_decimal(value)
            assert dec is not None
            return _round_decimal_to_float(dec, KPI_DECIMAL_PLACES)

        # Cột phụ trợ bằng chứng của revenue_growth (curr_revenue, prev_revenue): làm tròn 2 chữ số
        if col_name in ("curr_revenue", "prev_revenue"):
            dec = _to_decimal(value)
            assert dec is not None
            return _round_decimal_to_float(dec, MONEY_DECIMAL_PLACES)

        # Các Measure khai báo trong catalog: phân biệt rõ numeric vs integer
        measure_spec = self.catalog.get_measure(col_name)
        if measure_spec is not None:
            if measure_spec.value_type == "integer":
                return int(value)
            dec = _to_decimal(value)
            assert dec is not None
            return _round_decimal_to_float(dec, MONEY_DECIMAL_PLACES)

        # Các Dimension khai báo trong catalog (vd: player_level là int, month/item_category là str)
        dim_spec = self.catalog.get_dimension(col_name)
        if dim_spec is not None and dim_spec.data_type == "integer":
            return int(value)

        # Fallback an toàn cho kiểu Decimal / int / float / str khác
        if isinstance(value, Decimal):
            return _round_decimal_to_float(value, KPI_DECIMAL_PLACES)
        if isinstance(value, (int, float, str)):
            return value

        return str(value)

    def _compute_kpi_statuses(
        self,
        formatted_rows: list[dict[str, RowValue]],
        query: SemanticQuery,
    ) -> dict[str, KPIStatus]:
        """Xác định `KPIStatus` tổng hợp cho từng KPI được yêu cầu trong truy vấn."""
        statuses: dict[str, KPIStatus] = {}

        for kpi_name in query.kpis:
            kpi_spec = self.catalog.get_kpi(kpi_name)
            if kpi_spec is None:
                continue

            # Trường hợp kết quả rỗng hoàn toàn (không có dòng nào khớp bộ lọc)
            if not formatted_rows:
                if kpi_spec.requires_prior_period == 1:
                    statuses[kpi_name] = KPIStatus.UNDEFINED_MISSING_PRIOR_PERIOD
                else:
                    statuses[kpi_name] = KPIStatus.UNDEFINED_ZERO_DENOMINATOR
                continue

            # Gộp trạng thái trên tất cả các dòng (ưu tiên báo lỗi không xác định nếu có ít nhất 1 dòng lỗi)
            merged_status = KPIStatus.OK
            for row in formatted_rows:
                row_status = self._determine_row_kpi_status(row, kpi_name, kpi_spec.requires_prior_period)
                if _KPI_STATUS_PRIORITY[row_status] > _KPI_STATUS_PRIORITY[merged_status]:
                    merged_status = row_status
            statuses[kpi_name] = merged_status

        return statuses

    @staticmethod
    def _determine_row_kpi_status(
        row: dict[str, RowValue],
        kpi_name: str,
        requires_prior_period: int,
    ) -> KPIStatus:
        """Xác định `KPIStatus` cho 1 KPI trên 1 dòng kết quả cụ thể."""
        kpi_value = row.get(kpi_name)
        if kpi_value is not None:
            return KPIStatus.OK

        # Khi giá trị KPI là None, phân loại đúng nguyên nhân không xác định
        if requires_prior_period == 1:
            prev_revenue = row.get("prev_revenue")
            if prev_revenue is None:
                return KPIStatus.UNDEFINED_MISSING_PRIOR_PERIOD
            return KPIStatus.UNDEFINED_ZERO_PRIOR_PERIOD

        return KPIStatus.UNDEFINED_ZERO_DENOMINATOR
