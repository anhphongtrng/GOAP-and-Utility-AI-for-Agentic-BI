"""Cài đặt `DirectDispatcher` (chạy in-memory) phục vụ `@pytest.mark.unit`.

Bỏ qua RabbitMQ và Query Worker để kiểm thử Agent Orchestrator cực nhanh:
- Vẫn giữ nguyên hợp đồng `QueryDispatchRequest` → `QueryDispatchResult`.
- Kiểm tra `deadline_at`, chạy `QueryValidator`, thực thi `executor` và mô phỏng
  chính sách retry theo `max_retries` (0 retry với lỗi `NON_RETRYABLE`).
- Không bao giờ để lộ exception thô ra ngoài; mọi lỗi được chuẩn hóa thành `FAILED`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from src.messaging.dispatcher import (
    QueryDispatcher,
    QueryDispatchError,
    QueryDispatchRequest,
    QueryDispatchResult,
)
from src.semantic_layer.engine import (
    QueryEngine,
    SemanticExecutionError,
)
from src.semantic_layer.formatter import ResultFormatter
from src.semantic_layer.models import QueryResult, SemanticQuery
from src.semantic_layer.validator import (
    QueryValidator,
    SemanticValidationError,
)

# Hàm thực thi truy vấn in-memory (nhận SemanticQuery + query_id, hỗ trợ cả def lẫn async def)
DirectQueryExecutor = Callable[[SemanticQuery, str], QueryResult | Awaitable[QueryResult]]

ClockFn = Callable[[], datetime]


class DirectDispatcher(QueryDispatcher):
    """Triển khai `QueryDispatcher` chạy in-memory cho `@pytest.mark.unit` (không cần RabbitMQ)."""

    def __init__(
        self,
        executor: DirectQueryExecutor,
        *,
        validator: QueryValidator | None = None,
        validate_before_execute: bool = True,
        clock: ClockFn | None = None,
    ) -> None:
        self._executor = executor
        self._validator = validator if validator is not None else QueryValidator()
        self._validate_before_execute = validate_before_execute
        self._clock: ClockFn = clock if clock is not None else (lambda: datetime.now(UTC))
        self.dispatched_requests: list[QueryDispatchRequest] = []
        self.is_closed: bool = False

    def _now(self) -> datetime:
        """Lấy thời điểm hiện tại theo UTC (hỗ trợ tiêm đồng hồ giả khi unit test)."""
        current = self._clock()
        if current.tzinfo is None or current.utcoffset() is None:
            return current.replace(tzinfo=UTC)
        return current.astimezone(UTC)

    @classmethod
    def from_engine(
        cls,
        engine: QueryEngine,
        formatter: ResultFormatter | None = None,
        *,
        clock: ClockFn | None = None,
    ) -> DirectDispatcher:
        """Tạo `DirectDispatcher` chạy trực tiếp qua `QueryEngine` + `ResultFormatter` thật.

        `validate_before_execute=False` vì `engine.execute_raw()` đã tự gọi `QueryValidator`
        bên trong, tránh kiểm duyệt lặp 2 lần cho cùng một truy vấn.
        """
        active_formatter = formatter if formatter is not None else ResultFormatter()

        async def _execute_with_engine(semantic_query: SemanticQuery, query_id: str) -> QueryResult:
            raw_output = await engine.execute_raw(semantic_query)
            return active_formatter.format(raw_output, query_id=query_id)

        return cls(
            executor=_execute_with_engine,
            validator=engine.validator,
            validate_before_execute=False,
            clock=clock,
        )

    async def dispatch(self, request: QueryDispatchRequest) -> QueryDispatchResult:
        """Thực thi truy vấn BI in-memory theo đúng chính sách deadline và retry của spec."""

        if self.is_closed:
            raise QueryDispatchError(
                "SERVICE_UNAVAILABLE",
                "Dịch vụ tạm thời chưa sẵn sàng, vui lòng thử lại sau.",
                retryable=True,
            )

        self.dispatched_requests.append(request)

        if self._now() >= request.deadline_at:
            return QueryDispatchResult.failed(
                request,
                error_code="QUERY_TIMEOUT",
                error_message="Truy vấn dữ liệu quá thời gian cho phép.",
                retryable=True,
                attempt_count=request.attempt,
            )

        if self._validate_before_execute:
            try:
                self._validator.validate_raw(request.semantic_query)
            except SemanticValidationError as exc:
                return QueryDispatchResult.failed(
                    request,
                    error_code=exc.error_code,
                    error_message=exc.message,
                    retryable=False,
                    attempt_count=request.attempt,
                )

        max_attempts = 1 + request.max_retries
        query_id_str = str(request.query_id)

        for attempt in range(1, max_attempts + 1):
            if self._now() >= request.deadline_at:
                return QueryDispatchResult.failed(
                    request,
                    error_code="QUERY_TIMEOUT",
                    error_message="Truy vấn dữ liệu quá thời gian cho phép.",
                    retryable=True,
                    attempt_count=attempt,
                )

            try:
                query_result = await self._invoke_executor(request.semantic_query, query_id_str)
            except SemanticValidationError as exc:
                # Lỗi nghiệp vụ/whitelist không bao giờ retry (0 lần thử lại)
                return QueryDispatchResult.failed(
                    request,
                    error_code=exc.error_code,
                    error_message=exc.message,
                    retryable=False,
                    attempt_count=attempt,
                )
            except SemanticExecutionError as exc:
                # Chỉ retry lỗi tạm thời khi vẫn còn lượt thử và chưa vượt deadline_at
                can_retry = exc.retryable and attempt < max_attempts and self._now() < request.deadline_at
                if can_retry:
                    continue
                return QueryDispatchResult.failed(
                    request,
                    error_code=exc.error_code,
                    error_message=exc.message,
                    retryable=exc.retryable,
                    attempt_count=attempt,
                )
            except Exception:
                # Chặn mọi ngoại lệ bất ngờ để không lộ SQL, DSN hay stack trace
                return QueryDispatchResult.failed(
                    request,
                    error_code="INTERNAL_ERROR",
                    error_message="Đã xảy ra lỗi hệ thống nội bộ, vui lòng thử lại sau.",
                    retryable=False,
                    attempt_count=attempt,
                )

            return QueryDispatchResult.completed(request, query_result, attempt_count=attempt)

        return QueryDispatchResult.failed(
            request,
            error_code="INTERNAL_ERROR",
            error_message="Đã xảy ra lỗi hệ thống nội bộ, vui lòng thử lại sau.",
            retryable=False,
            attempt_count=max_attempts,
        )

    async def _invoke_executor(self, semantic_query: SemanticQuery, query_id: str) -> QueryResult:
        """Gọi `executor` theo cả 2 kiểu đồng bộ (`def`) lẫn bất đồng bộ (`async def`)."""
        result = self._executor(semantic_query, query_id)
        if isinstance(result, QueryResult):
            return result
        return await result

    async def close(self) -> None:
        """Đánh dấu đã đóng dispatcher để khớp hợp đồng vòng đời `QueryDispatcher`."""
        self.is_closed = True
