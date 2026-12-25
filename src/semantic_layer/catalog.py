"""Catalog của Semantic Layer.
5 Measures, 5 Dimensions, 4 KPIs, compability và limits.
5 Measures là total_revenue, buyer_count, session_count, transaction_count, total_playtime.
5 Dimensions là date, month, item_category, player_group, player_level.
4 KPIs là revenue_per_buyer, average_transaction_value, avarage_session_duration, revenue_growth.
Đây là nguồn sự thật duy nhất (whitelist) cho QueryValidator và SQLGenerator.
Mọi tên bảng, cột và biểu thức SQL đều khai báo tĩnh tại đây — không bao giờ nội suy
chuỗi từ người dùng hoặc LLM vào câu lệnh SQL.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

# Các kiểu định danh hợp lệ trong Semantic Layer
FactTable = Literal["transactions", "sessions"]
DimensionDataType = Literal["date", "month", "string", "integer"]
FilterOperator = Literal["=", "!=", ">=", "<=", "IN", "BETWEEN"]
KPIStatus = Literal["OK", "UNDEFINED_ZERO_DENOMINATOR", "UNDEFINED_ZERO_PRIOR_PERIOD", "UNDEFINED_MISSING_PRIOR_PERIOD"]

# Giới hạn cứng phía server (theo docs/specs/data-layer/semantic-catalog.md mục 6.3)
DEFAULT_LIMIT = 100  # Giới hạn mặc định cho số lượng bản ghi trả về
MAX_LIMIT = 500  # Giới hạn tối đa cho số lượng bản ghi trả về
MAX_DATE_RANGE_DAYS = 366  # Giới hạn tối đa cho khoảng thời gian truy vấn (tính bằng ngày)
MAX_DIMENSIONS = 3  # Giới hạn tối đa cho số lượng dimensions trong truy vấn
MAX_FILTERS = 10  # Giới hạn tối đa cho số lượng filters trong truy vấn
MAX_IN_VALUES = 50  # Giới hạn tối đa cho số lượng giá trị trong filter IN
MAX_METRICS = 5  # Giới hạn tối đa cho số lượng metrics trong truy vấn
STATEMENT_TIMEOUT_MS = 5000  # Giới hạn thời gian thực thi câu lệnh SQL (tính bằng mili giây)

# Tập toán tử lọc
ALL_OPERATORS: frozenset[FilterOperator] = frozenset(["=", "!=", ">=", "<=", "IN", "BETWEEN"])
EQUALITY_OPERATORS: frozenset[FilterOperator] = frozenset(["=", "!=", "IN"])

# Danh sách các bảng fact và alias tương ứng trong cơ sở dữ liệu
FACT_TABLE_SQL: dict[FactTable, tuple[str, str]] = {
    "transactions": ("rpg.transactions", "t"),
    "sessions": ("rpg.sessions", "s"),
}

# Danh sách các bảng fact và điều kiện WHERE bắt buộc (nếu có) để lọc dữ liệu
MANDATORY_FACT_WHERE: dict[FactTable, str | None] = {
    "transactions": "t.status = 'SUCCESS'",  # Chỉ tính các giao dịch thành công
    "sessions": None,  # Không có điều kiện bắt buộc cho bảng sessions
}


@dataclass(frozen=True)
class MeasureSpecification:
    """Định nghĩa cho một Measure trong Semantic Layer."""

    name: str
    fact_table: FactTable  # Xác định bảng fact mà measure này thuộc về, ngăn chặn việc trộn 2 bảng fact
    sql_expression: str  # Biểu thức SQL để tính toán measure này, có thể là cột hoặc biểu thức tổng hợp
    value_type: Literal[
        "integer", "numeric"
    ]  # Kiểu dữ liệu của giá trị measure, dùng để xác định cách xử lý và format kết quả
    description: str


@dataclass(frozen=True)
class DimensionSpecification:
    """Định nghĩa cho một Dimension trong Semantic Layer."""

    name: str
    sql_by_fact: dict[
        FactTable, str
    ]  # Biểu thức SQL để truy xuất dimension này từ từng bảng fact, có thể là cột hoặc biểu thức
    join_by_fact: dict[FactTable, str | None]  # Biểu thức SQL để JOIN bảng fact với bảng dimension này, nếu cần
    data_type: DimensionDataType  # Kiểu dữ liệu của dimension, dùng để xác định cách xử lý và format kết quả
    allowed_operators: frozenset[
        FilterOperator
    ]  # Tập hợp các toán tử lọc hợp lệ cho dimension này, dùng để validate truy vấn
    description: str


@dataclass(frozen=True)
class KPISpecification:
    """Định nghĩa cho một KPI trong Semantic Layer"""

    name: str
    fact_table: FactTable
    nume: str  # Biểu thức SQL cho tử số của KPI
    deno: str  # Biểu thức SQL cho mẫu số của KPI
    requires_prior_period: Literal[0, 1]  # Nếu bằng 1, KPI này yêu cầu có dữ liệu của kỳ trước để tính toán
    description: str


# Danh mục các Measure (tách riêng 2 bảng fact)
MEASURES: dict[str, MeasureSpecification] = {
    "total_revenue": MeasureSpecification(
        name="total_revenue",
        fact_table="transactions",
        sql_expression="COALESCE(SUM(t.total_amount), 0)",
        value_type="numeric",
        description="Tổng doanh thu từ các giao dịch thành công.",
    ),
    "buyer_count": MeasureSpecification(
        name="buyer_count",
        fact_table="transactions",
        sql_expression="COUNT(DISTINCT t.player_id)",
        value_type="integer",
        description="Số lượng người chơi duy nhất có giao dịch thành công.",
    ),
    "transaction_count": MeasureSpecification(
        name="transaction_count",
        fact_table="transactions",
        sql_expression="COUNT(t.transaction_id)",
        value_type="integer",
        description="Số lượng giao dịch thành công.",
    ),
    "total_playtime": MeasureSpecification(
        name="total_playtime",
        fact_table="sessions",
        sql_expression="COALESCE(SUM(s.duration_seconds), 0)",
        value_type="integer",
        description="Tổng thời gian chơi (đơn vị: giây).",
    ),
    "session_count": MeasureSpecification(
        name="session_count",
        fact_table="sessions",
        sql_expression="COUNT(s.session_id)",
        value_type="integer",
        description="Tổng số phiên chơi game.",
    ),
}

# Danh mục các Dimension
DIMENSIONS: dict[str, DimensionSpecification] = {
    "date": DimensionSpecification(
        name="date",
        sql_by_fact={
            "transactions": "t.tx_date",
            "sessions": "s.session_date",
        },
        join_by_fact={
            "transactions": None,
            "sessions": None,
        },
        data_type="date",
        allowed_operators=ALL_OPERATORS,
        description="Ngày phát sinh sự kiện (ISO YYYY-MM-DD).",
    ),
    "month": DimensionSpecification(
        name="month",
        sql_by_fact={
            "transactions": "t.month",
            "sessions": "s.month",
        },
        join_by_fact={
            "transactions": None,
            "sessions": None,
        },
        data_type="month",  # ở đây là month (YYYY-MM) khác với TEXT trong semantic-catalog vì month là kiểu ngữ nghĩa phục vụ cho QueryValidator, TEXT là kiểu dữ liệu vật lý trong db.
        allowed_operators=ALL_OPERATORS,
        description="Tháng phát sinh sự kiện (ISO YYYY-MM).",
    ),
    "item_category": DimensionSpecification(
        name="item_category",
        sql_by_fact={
            "transactions": "i.item_category",
        },
        join_by_fact={
            "transactions": "INNER JOIN rpg.items i ON i.item_id = t.item_id",
        },
        data_type="string",
        allowed_operators=EQUALITY_OPERATORS,
        description="Danh mục vật phẩm (ví dụ: Weapon, Armor, Consumable).",
    ),
    "player_group": DimensionSpecification(
        name="player_group",
        sql_by_fact={
            "transactions": "p.player_group",
            "sessions": "p.player_group",
        },
        join_by_fact={
            "transactions": "INNER JOIN rpg.players p ON p.player_id = t.player_id",
            "sessions": "INNER JOIN rpg.players p ON p.player_id = s.player_id",
        },
        data_type="string",
        allowed_operators=EQUALITY_OPERATORS,
        description="Phân nhóm người chơi (whale, casual, new).",
    ),
    "player_level": DimensionSpecification(
        name="player_level",
        sql_by_fact={
            "transactions": "p.player_level",
            "sessions": "p.player_level",
        },
        join_by_fact={
            "transactions": "INNER JOIN rpg.players p ON p.player_id = t.player_id",
            "sessions": "INNER JOIN rpg.players p ON p.player_id = s.player_id",
        },
        data_type="integer",
        allowed_operators=ALL_OPERATORS,
        description="Cấp độ của người chơi (là số nguyên dương >= 1).",
    ),
}

# Danh mục 4 KPIs - 3 KPI đơn kỳ và 1 KPI so sánh
KPIs: dict[str, KPISpecification] = {
    "revenue_per_buyer": KPISpecification(
        name="revenue_per_buyer",
        fact_table="transactions",
        nume="total_revenue",
        deno="buyer_count",
        requires_prior_period=0,
        description="Doanh thu trung bình trên mỗi đầu người (người mua).",
    ),
    "average_transaction_value": KPISpecification(
        name="average_transaction_value",
        fact_table="transactions",
        nume="total_revenue",
        deno="transaction_count",
        requires_prior_period=0,
        description="Doanh thu trung bình trên mỗi giao dịch thành công.",
    ),
    "average_session_duration": KPISpecification(
        name="average_session_duration",
        fact_table="sessions",
        nume="total_playtime",
        deno="session_count",
        requires_prior_period=0,
        description="Thời gian (giây) trung bình mỗi phiên chơi.",
    ),
    "revenue_growth": KPISpecification(
        name="revenue_growth",
        fact_table="transactions",
        nume="curr_revenue - prev_revenue",
        deno="prev_revenue",
        requires_prior_period=1,
        description="Tỉ lệ tăng trưởng doanh thu giữa hai kỳ.",
    ),
}


class SemanticCatalog:
    """Class Catalog"""

    def get_measure(self, name: str):
        """Lấy Measure theo tên"""
        return MEASURES.get(name)

    def get_dimension(self, name: str):
        """Lấy Dimension theo tên"""
        return DIMENSIONS.get(name)

    def get_kpi(self, name: str):
        """Lấy KPI theo tên"""
        return KPIs.get(name)

    # 2 Function phục vụ cho Ma trận tương thích và Anti - Fanout
    def is_dimension_compatible(self, dimension_name: str, fact_table: FactTable):
        """Check Dimension có hợp lệ khi kết hợp với bảng Fact k"""
        dimension = self.get_dimension(dimension_name)
        if dimension is not None and fact_table in dimension.sql_by_fact:
            return True
        return False

    def get_metric_fact_table(self, metric_name: str):
        """Metric là gọi chung cho cả Measure và KPI, hàm này xác định Measure và KPI thuộc Fact nào"""
        measure = self.get_measure(metric_name)
        if measure is not None:
            return measure.fact_table
        kpi = self.get_kpi(metric_name)
        if kpi is not None:
            return kpi.fact_table
        return None


# print(SemanticCatalog().get_measure("total_revenue"))
