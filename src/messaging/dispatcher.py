"""Interface `QueryDispatcher` và các mô hình dữ liệu chuẩn cho tầng gửi truy vấn.

Tách biệt hoàn toàn Agent Orchestrator khỏi cơ chế truyền tải (in-memory hay RabbitMQ):
- Unit test dùng `DirectDispatcher` (không cần RabbitMQ).
- Runtime / Integration test dùng `RabbitMQDispatcher` (gửi qua RabbitMQ thật).
"""

from __future__ import annotations

import hashlib  # thư viện hỗ trợ thuật toán băm
import json
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.semantic_layer.models import QueryResult, SemanticQuery

# Hằng số topology RabbitMQ cho luồng truy vấn BI (khớp docs/specs/agent/messaging-contract.md)
EVENTS_EXCHANGE = "bi.events"  # Tên Exchange chính (topic, durable) trên RabbitMQ
DLX_EXCHANGE = "bi.dlx"  # Dead Letter Exchange (direct, durable) chuyển message lỗi bị NACK sang q.bi.dlq
QUERY_REQUESTED_ROUTING_KEY = "query.requested"  # Routing key của QueryRequested bind từ exchange sang queue
QUERY_WORKER_QUEUE = "q.query_worker.requests"  # Queue chứa các yêu cầu truy vấn chờ QueryWorker xử lý
QUERY_DLQ_ROUTING_KEY = "dlq.query_worker"  # Dead-letter routing key gắn cho q.query_worker.requests khi đẩy qua bi.dlx
DLQ_QUEUE = "q.bi.dlq"  # Queue lưu message hỏng
CURRENT_SCHEMA_VERSION = "1.0"  # Phiên bản hợp đồng EventEnvelope (MAJOR.MINOR): khác MAJOR bị từ chối và đẩy sang DLQ


class DispatchStatus(StrEnum):
    """Trạng thái kết quả trả về từ `QueryDispatcher.dispatch()`."""

    QUEUED = "QUEUED"  # Đẩy message vào RabbitMQ thành công
    COMPLETED = "COMPLETED"  # DirectDispatcher đã thực thi và trả về QueryResult
    FAILED = "FAILED"  # DirectDispatcher thực thi thất bại


class QueryDispatchError(Exception):
    """Ngoại lệ chuẩn của tầng QueryDispatcher (che giấu lỗi riêng của broker/driver)."""

    def __init__(self, error_code: str, message: str, *, retryable: bool) -> None:
        self.error_code = error_code
        self.message = message
        self.retryable = retryable
        super().__init__(f"{error_code}: {message}")


def build_query_hash(semantic_query: SemanticQuery) -> str:
    """Tính mã băm SHA-256 ổn định (64 ký tự hex) đại diện cho một SemanticQuery.

    Dùng để gán trường `query_hash` trong sự kiện `QueryRequested` và hỗ trợ chống
    gửi trùng truy vấn giống hệt nhau trong cùng một phiên phân tích.
    """
    canonical_payload = semantic_query.model_dump(mode="json")
    serialized = json.dumps(
        canonical_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class QueryDispatchRequest(BaseModel):
    """Yêu cầu gửi một truy vấn BI có cấu trúc qua `QueryDispatcher`."""

    model_config = ConfigDict(extra="forbid")

    # Dữ liệu nghiệp vụ của payload QueryRequested
    analysis_id: UUID
    query_id: UUID = Field(default_factory=uuid4)
    owner_id: str = Field(min_length=1)
    query_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_query: SemanticQuery
    deadline_at: datetime
    max_retries: int = Field(default=2, ge=0, le=5)

    # Metadata lớp vỏ EventEnvelope phục vụ truy vết & idempotency
    message_id: UUID = Field(default_factory=uuid4)
    correlation_id: UUID | None = None
    causation_id: UUID | None = None
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    attempt: int = Field(default=1, ge=1, le=10)

    @field_validator("deadline_at", "occurred_at")
    @classmethod
    def _require_timezone_aware(cls, value: datetime) -> datetime:
        """Bắt buộc mốc thời gian có timezone và chuẩn hóa về UTC."""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timestamp must include timezone information (UTC).")
        return value.astimezone(UTC)

    @property
    def effective_correlation_id(self) -> UUID:
        """Trả về correlation_id hợp lệ (mặc định bằng analysis_id theo spec)."""
        return self.correlation_id if self.correlation_id is not None else self.analysis_id

    @classmethod
    def create(
        cls,
        *,
        analysis_id: UUID,
        owner_id: str,
        semantic_query: SemanticQuery,
        deadline_at: datetime,
        query_id: UUID | None = None,
        max_retries: int = 2,
        correlation_id: UUID | None = None,
        causation_id: UUID | None = None,
        attempt: int = 1,
    ) -> QueryDispatchRequest:
        """Hàm tiện ích khởi tạo request kèm tự động tính `query_hash` từ `semantic_query`."""
        return cls(
            analysis_id=analysis_id,
            query_id=query_id if query_id is not None else uuid4(),
            owner_id=owner_id,
            query_hash=build_query_hash(semantic_query),
            semantic_query=semantic_query,
            deadline_at=deadline_at,
            max_retries=max_retries,
            correlation_id=correlation_id,
            causation_id=causation_id,
            attempt=attempt,
        )

    def to_envelope_dict(self) -> dict[str, Any]:
        """Chuyển đổi request sang dict đúng chuẩn `EventEnvelope` cho sự kiện `QueryRequested`."""
        occurred_iso = self.occurred_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
        deadline_iso = self.deadline_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return {
            "message_id": str(self.message_id),
            "event_type": "QueryRequested",
            "schema_version": CURRENT_SCHEMA_VERSION,
            "correlation_id": str(self.effective_correlation_id),
            "causation_id": str(self.causation_id) if self.causation_id is not None else None,
            "analysis_id": str(self.analysis_id),
            "query_id": str(self.query_id),
            "producer": "agent_orchestrator",
            "occurred_at": occurred_iso,
            "attempt": self.attempt,
            "payload": {
                "analysis_id": str(self.analysis_id),
                "query_id": str(self.query_id),
                "owner_id": self.owner_id,
                "query_hash": self.query_hash,
                "semantic_query": self.semantic_query.model_dump(mode="json"),
                "deadline_at": deadline_iso,
                "max_retries": self.max_retries,
            },
        }


class QueryDispatchResult(BaseModel):
    """Kết quả chuẩn trả về từ `QueryDispatcher.dispatch()`.

    Dùng chung cho cả 2 chế độ:
    - `QUEUED`: `RabbitMQDispatcher` đã publish lên broker thành công (kết quả thực tế trả bất đồng bộ).
    - `COMPLETED`: `DirectDispatcher` thực thi xong và trả kèm `query_result`.
    - `FAILED`: `DirectDispatcher` gặp lỗi nghiệp vụ/thực thi hoặc quá hạn `deadline_at`.
    """

    model_config = ConfigDict(extra="forbid")

    analysis_id: UUID
    query_id: UUID
    message_id: UUID
    status: DispatchStatus
    attempt_count: int = Field(default=1, ge=1)
    query_result: QueryResult | None = None
    error_code: str | None = None
    error_message: str | None = Field(default=None, max_length=500)
    retryable: bool = False

    @classmethod
    def queued(cls, request: QueryDispatchRequest) -> QueryDispatchResult:
        """Tạo kết quả `QUEUED` sau khi message đã được đưa lên broker thành công."""
        return cls(
            analysis_id=request.analysis_id,
            query_id=request.query_id,
            message_id=request.message_id,
            status=DispatchStatus.QUEUED,
            attempt_count=request.attempt,
        )

    @classmethod
    def completed(
        cls,
        request: QueryDispatchRequest,
        query_result: QueryResult,
        *,
        attempt_count: int = 1,
    ) -> QueryDispatchResult:
        """Tạo kết quả `COMPLETED` kèm dữ liệu chuẩn hóa `QueryResult`."""
        return cls(
            analysis_id=request.analysis_id,
            query_id=request.query_id,
            message_id=request.message_id,
            status=DispatchStatus.COMPLETED,
            attempt_count=attempt_count,
            query_result=query_result,
        )

    @classmethod
    def failed(
        cls,
        request: QueryDispatchRequest,
        *,
        error_code: str,
        error_message: str,
        retryable: bool,
        attempt_count: int = 1,
    ) -> QueryDispatchResult:
        """Tạo kết quả `FAILED` kèm mã lỗi chuẩn và thông báo tiếng Việt an toàn."""
        return cls(
            analysis_id=request.analysis_id,
            query_id=request.query_id,
            message_id=request.message_id,
            status=DispatchStatus.FAILED,
            attempt_count=attempt_count,
            error_code=error_code,
            error_message=error_message[:500],
            retryable=retryable,
        )


class QueryDispatcher(ABC):
    """Interface trừu tượng cho tầng gửi truy vấn BI (bọc sau 2 bản cài đặt).

    - `DirectDispatcher`: chạy in-memory phục vụ unit test nhanh, không cần RabbitMQ.
    - `RabbitMQDispatcher`: publish sự kiện `QueryRequested` lên RabbitMQ cho runtime/integration.
    """

    @abstractmethod
    async def dispatch(self, request: QueryDispatchRequest) -> QueryDispatchResult:
        """Gửi một yêu cầu truy vấn BI và trả về kết quả ở dạng `QueryDispatchResult`."""

    @abstractmethod
    async def close(self) -> None:
        """Giải phóng tài nguyên kết nối (nếu có) khi dừng ứng dụng hoặc kết thúc test."""

    async def __aenter__(self) -> QueryDispatcher:
        """Hỗ trợ dùng `async with dispatcher:` để tự động quản lý vòng đời."""
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Tự động đóng tài nguyên khi thoát khối `async with`."""
        await self.close()
