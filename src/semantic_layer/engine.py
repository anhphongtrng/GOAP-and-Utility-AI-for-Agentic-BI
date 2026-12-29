"""Bộ thực thi truy vấn PostgreSQL (QueryEngine) cho Semantic Layer.

Chạy câu lệnh SQL tham số hóa từ SQLGenerator trên PostgreSQL bằng role `bi_readonly`:
- Dùng connection pool của `asyncpg` (bất đồng bộ, hiệu năng cao).
- Tự động chuẩn hóa chuỗi kết nối `postgresql+asyncpg://` sang `postgresql://`.
- Bọc mỗi truy vấn trong transaction chỉ đọc (`readonly=True`) kèm `SET LOCAL statement_timeout`.
- Ánh xạ mọi lỗi PostgreSQL/mạng sang `SemanticExecutionError` với cờ `retryable` chuẩn
  và thông báo tiếng Việt an toàn (không bao giờ lộ SQL, DSN hay stack trace).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import asyncpg  # type: ignore[import-untyped]

from src.semantic_layer.catalog import STATEMENT_TIMEOUT_MS
from src.semantic_layer.models import SemanticQuery
from src.semantic_layer.sql_generator import GeneratedSQL, SQLGenerator
from src.semantic_layer.validator import QueryValidator


class SemanticExecutionError(Exception):
    """Lỗi thực thi tầng DB kèm mã lỗi chuẩn, cờ retryable và thông báo tiếng Việt an toàn."""

    def __init__(self, error_code: str, message: str, *, retryable: bool) -> None:
        self.error_code = error_code
        self.message = message
        self.retryable = retryable
        super().__init__(f"{error_code}: {message}")


@dataclass(frozen=True)
class RawQueryOutput:
    """Kết quả thô sau khi chạy PostgreSQL, làm đầu vào cho ResultFormatter."""

    rows: list[dict[str, Any]]  # Danh sách dòng thô (có thể dư 1 dòng so với limit để phát hiện truncated)
    execution_ms: int  # Thời gian thực thi truy vấn tính bằng mili giây
    generated: GeneratedSQL  # Thông tin SQL/fact_table/limit_applied đã chạy
    query: SemanticQuery  # Truy vấn gốc đã qua kiểm duyệt


def normalize_asyncpg_dsn(database_url: str) -> str:
    """Chuyển chuỗi kết nối SQLAlchemy (`postgresql+asyncpg://`) sang DSN chuẩn của `asyncpg`."""
    cleaned = database_url.strip()
    if not cleaned:
        raise ValueError("Chuỗi kết nối cơ sở dữ liệu (DSN) không được để trống.")
    if cleaned.startswith("postgresql+asyncpg://"):
        return "postgresql://" + cleaned[len("postgresql+asyncpg://") :]
    return cleaned


def _map_db_error(exc: Exception) -> SemanticExecutionError:
    """Ánh xạ ngoại lệ của asyncpg/OS sang mã lỗi chuẩn an toàn (không lộ chi tiết DB)."""
    # Quá thời gian thực thi (statement_timeout phía PostgreSQL hoặc timeout phía client)
    if isinstance(exc, (asyncpg.QueryCanceledError, TimeoutError)):
        return SemanticExecutionError(
            "QUERY_TIMEOUT",
            "Truy vấn dữ liệu quá thời gian cho phép.",
            retryable=True,
        )

    # Vi phạm phân quyền đọc hoặc cố ghi dữ liệu bằng role bi_readonly
    if isinstance(exc, (asyncpg.InsufficientPrivilegeError, asyncpg.ReadOnlySQLTransactionError)):
        return SemanticExecutionError(
            "DATA_ACCESS_DENIED",
            "Không có quyền truy cập phạm vi dữ liệu được yêu cầu.",
            retryable=False,
        )

    # Lỗi kết nối / mạng tạm thời tới PostgreSQL
    if isinstance(
        exc,
        (
            asyncpg.PostgresConnectionError,
            asyncpg.CannotConnectNowError,
            asyncpg.TooManyConnectionsError,
            asyncpg.InterfaceError,
            OSError,
        ),
    ):
        return SemanticExecutionError(
            "DB_CONNECTION_ERROR",
            "Tạm thời không thể kết nối tới cơ sở dữ liệu.",
            retryable=True,
        )

    # Lỗi không lường trước khác — ẩn toàn bộ chi tiết kỹ thuật ra ngoài
    return SemanticExecutionError(
        "INTERNAL_ERROR",
        "Đã xảy ra lỗi hệ thống nội bộ, vui lòng thử lại sau.",
        retryable=False,
    )


class QueryEngine:
    """Thực thi SemanticQuery trên PostgreSQL bằng tài khoản chỉ đọc `bi_readonly`."""

    def __init__(
        self,
        dsn: str,
        validator: QueryValidator | None = None,
        generator: SQLGenerator | None = None,
        statement_timeout_ms: int = STATEMENT_TIMEOUT_MS,
        min_pool_size: int = 1,
        max_pool_size: int = 10,
    ) -> None:
        if statement_timeout_ms < 1:
            raise ValueError("statement_timeout_ms phải là số nguyên dương.")

        self._dsn = normalize_asyncpg_dsn(dsn)
        self.validator = validator if validator is not None else QueryValidator()
        self.generator = generator if generator is not None else SQLGenerator()
        self.statement_timeout_ms = int(statement_timeout_ms)
        self._min_pool_size = min_pool_size
        self._max_pool_size = max_pool_size
        self._pool: Any = None

    async def connect(self) -> None:
        """Khởi tạo connection pool `asyncpg` nếu chưa mở."""
        if self._pool is not None:
            return
        try:
            self._pool = await asyncpg.create_pool(
                dsn=self._dsn,
                min_size=self._min_pool_size,
                max_size=self._max_pool_size,
                command_timeout=(self.statement_timeout_ms / 1000) + 1.0,
            )
        except Exception as exc:
            raise _map_db_error(exc) from exc

    async def close(self) -> None:
        """Đóng connection pool gọn gàng khi tắt dịch vụ hoặc kết thúc test."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def __aenter__(self) -> QueryEngine:
        """Hỗ trợ dùng `async with QueryEngine(dsn) as engine:`."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Tự động đóng pool khi thoát khối `async with`."""
        await self.close()

    async def execute_raw(self, raw_query: SemanticQuery | dict[str, Any]) -> RawQueryOutput:
        """Chạy trọn luồng: kiểm duyệt → sinh SQL → thực thi PostgreSQL và trả kết quả thô."""
        validated = self.validator.validate_raw(raw_query)
        generated = self.generator.generate(validated)
        rows, execution_ms = await self.execute_sql(generated)
        return RawQueryOutput(
            rows=rows,
            execution_ms=execution_ms,
            generated=generated,
            query=validated.query,
        )

    async def execute_sql(self, generated: GeneratedSQL) -> tuple[list[dict[str, Any]], int]:
        """Thực thi một GeneratedSQL trong transaction chỉ đọc kèm statement_timeout."""
        if self._pool is None:
            await self.connect()

        client_timeout_s = (self.statement_timeout_ms / 1000) + 1.0
        start_time = time.perf_counter()

        try:
            async with self._pool.acquire() as conn:
                async with conn.transaction(readonly=True):
                    # Ép giới hạn thời gian chạy ngay trong giao dịch hiện tại (tính bằng mili giây)
                    await conn.execute(f"SET LOCAL statement_timeout = {self.statement_timeout_ms}")
                    records = await conn.fetch(
                        generated.sql,
                        *generated.params,
                        timeout=client_timeout_s,
                    )
        except Exception as exc:
            raise _map_db_error(exc) from exc

        elapsed_ms = int((time.perf_counter() - start_time) * 1000)
        rows = [dict(record) for record in records]
        return rows, elapsed_ms
