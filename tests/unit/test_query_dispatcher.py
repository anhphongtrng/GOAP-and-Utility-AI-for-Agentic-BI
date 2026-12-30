"""Unit test cho tầng `QueryDispatcher` (`dispatcher.py`, `direct_dispatcher.py`, `rabbitmq_dispatcher.py`).

Toàn bộ test trong file này chạy thuần trên RAM (`@pytest.mark.unit`), không cần Docker/RabbitMQ:
- Kiểm tra `build_query_hash()` và hợp đồng `QueryDispatchRequest` / `to_envelope_dict()`.
- Kiểm tra `DirectDispatcher` (executor đồng bộ/bất đồng bộ, `from_engine()`, deadline,
  0 retry với lỗi validation/non-retryable, retry theo `max_retries` với lỗi tạm thời,
  lọc thông tin nhạy cảm khi gặp exception bất ngờ, và từ chối gọi sau khi `close()`).
- Kiểm tra `build_amqp_message()` và `RabbitMQDispatcher` bằng mock connection
  (Publisher Confirms, khai báo topology, routing key, `mandatory=True`, che giấu mật khẩu AMQP).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import aio_pika
import pytest
from pydantic import ValidationError

from src.messaging import (
    CURRENT_SCHEMA_VERSION,
    DLQ_QUEUE,
    DLX_EXCHANGE,
    EVENTS_EXCHANGE,
    QUERY_DLQ_ROUTING_KEY,
    QUERY_REQUESTED_ROUTING_KEY,
    QUERY_WORKER_QUEUE,
    DirectDispatcher,
    DispatchStatus,
    QueryDispatcher,
    QueryDispatchError,
    QueryDispatchRequest,
    RabbitMQDispatcher,
    build_amqp_message,
    build_query_hash,
)
from src.semantic_layer.engine import RawQueryOutput, SemanticExecutionError
from src.semantic_layer.models import QueryFilter, QueryResult, QueryResultMetadata, SemanticQuery
from src.semantic_layer.sql_generator import GeneratedSQL
from src.semantic_layer.validator import QueryValidator

pytestmark = pytest.mark.unit


def _sample_query() -> SemanticQuery:
    """Tạo một `SemanticQuery` hợp lệ chuẩn để dùng chung giữa các test."""
    return SemanticQuery(
        measures=["total_revenue"],
        dimensions=["item_category"],
        filters=[QueryFilter(field="month", op="=", value="2025-11")],
    )


def _sample_result(query_id: str, *, rows: list[dict[str, Any]] | None = None) -> QueryResult:
    """Tạo `QueryResult` hợp lệ mẫu để trả về từ mock executor."""
    effective_rows = rows if rows is not None else [{"item_category": "Weapon", "total_revenue": 1500.0}]
    return QueryResult(
        query_id=query_id,
        status="COMPLETED",
        rows=effective_rows,
        metadata=QueryResultMetadata(
            fact_table="transactions",
            row_count=len(effective_rows),
            is_empty=len(effective_rows) == 0,
            truncated=False,
            limit_applied=100,
            filters_applied=[],
            kpi_statuses={},
            execution_ms=12,
        ),
    )


def _sample_request(
    *,
    semantic_query: SemanticQuery | None = None,
    deadline_offset_s: int = 90,
    max_retries: int = 2,
    base_now: datetime | None = None,
) -> QueryDispatchRequest:
    """Tạo `QueryDispatchRequest` chuẩn UTC bằng hàm factory `create()`."""
    now = base_now if base_now is not None else datetime.now(UTC)
    return QueryDispatchRequest.create(
        analysis_id=uuid4(),
        owner_id="user-001",
        semantic_query=semantic_query if semantic_query is not None else _sample_query(),
        deadline_at=now + timedelta(seconds=deadline_offset_s),
        max_retries=max_retries,
    )


# --- 1. KIỂM THỬ `build_query_hash` & `QueryDispatchRequest` ---


def test_build_query_hash_is_deterministic_sha256() -> None:
    """Hai truy vấn giống hệt nội dung luôn sinh cùng SHA-256 (64 ký tự hex), khác nội dung sẽ khác hash."""
    q1 = SemanticQuery.model_validate(
        {
            "limit": 100,
            "measures": ["total_revenue"],
            "dimensions": ["item_category"],
            "filters": [{"value": "2025-11", "op": "=", "field": "month"}],
        }
    )
    q2 = SemanticQuery(
        measures=["total_revenue"],
        dimensions=["item_category"],
        filters=[QueryFilter(field="month", op="=", value="2025-11")],
        limit=100,
    )
    q3 = SemanticQuery(
        measures=["total_revenue"],
        dimensions=["player_group"],
        filters=[QueryFilter(field="month", op="=", value="2025-11")],
    )

    h1 = build_query_hash(q1)
    h2 = build_query_hash(q2)
    h3 = build_query_hash(q3)

    assert len(h1) == 64
    assert h1 == h2
    assert h1 != h3


def test_dispatch_request_validates_timezone_and_builds_contract_envelope() -> None:
    """`QueryDispatchRequest` chặn naive datetime, chuẩn hóa UTC+7 sang UTC và dựng đúng `EventEnvelope`."""
    # Chặn naive datetime (không có tzinfo)
    with pytest.raises(ValidationError):
        QueryDispatchRequest.create(
            analysis_id=uuid4(),
            owner_id="user-001",
            semantic_query=_sample_query(),
            deadline_at=datetime(2026, 12, 30, 15, 0, 0),  # naive datetime
        )

    # Quy đổi UTC+7 sang UTC và kiểm tra toàn bộ cấu trúc EventEnvelope
    vn_tz = timezone(timedelta(hours=7))
    deadline_vn = datetime(2026, 12, 30, 14, 1, 30, tzinfo=vn_tz)
    causation_id = uuid4()
    request = QueryDispatchRequest.create(
        analysis_id=uuid4(),
        owner_id="user-001",
        semantic_query=_sample_query(),
        deadline_at=deadline_vn,
        causation_id=causation_id,
    )

    assert request.deadline_at.tzinfo == UTC
    assert request.deadline_at.hour == 7
    assert request.effective_correlation_id == request.analysis_id

    envelope = request.to_envelope_dict()
    assert envelope["message_id"] == str(request.message_id)
    assert envelope["event_type"] == "QueryRequested"
    assert envelope["schema_version"] == CURRENT_SCHEMA_VERSION
    assert envelope["correlation_id"] == str(request.analysis_id)
    assert envelope["causation_id"] == str(causation_id)
    assert envelope["analysis_id"] == str(request.analysis_id)
    assert envelope["query_id"] == str(request.query_id)
    assert envelope["producer"] == "agent_orchestrator"
    assert envelope["occurred_at"].endswith("Z")
    assert envelope["attempt"] == 1

    payload = envelope["payload"]
    assert payload["analysis_id"] == str(request.analysis_id)
    assert payload["query_id"] == str(request.query_id)
    assert payload["owner_id"] == "user-001"
    assert payload["query_hash"] == request.query_hash
    assert payload["deadline_at"] == "2026-12-30T07:01:30Z"
    assert payload["max_retries"] == 2
    assert payload["semantic_query"]["measures"] == ["total_revenue"]


# --- 2. KIỂM THỬ `DirectDispatcher` (IN-MEMORY) ---


async def test_direct_dispatcher_supports_sync_and_async_executors_and_empty_rows() -> None:
    """`DirectDispatcher` hỗ trợ cả `def` và `async def`, giữ `COMPLETED` kể cả khi `rows=[]`."""
    # Executor đồng bộ trả về kết quả có dữ liệu
    sync_dispatcher = DirectDispatcher(lambda _q, qid: _sample_result(qid))
    assert isinstance(sync_dispatcher, QueryDispatcher)

    req_1 = _sample_request()
    res_1 = await sync_dispatcher.dispatch(req_1)
    assert res_1.status == DispatchStatus.COMPLETED
    assert res_1.attempt_count == 1
    assert res_1.query_result is not None
    assert res_1.query_result.query_id == str(req_1.query_id)
    assert len(sync_dispatcher.dispatched_requests) == 1

    # Executor bất đồng bộ trả về kết quả rỗng hợp lệ (rows=[])
    async def _empty_async_executor(_q: SemanticQuery, qid: str) -> QueryResult:
        return _sample_result(qid, rows=[])

    async with DirectDispatcher(_empty_async_executor) as async_dispatcher:
        req_2 = _sample_request()
        res_2 = await async_dispatcher.dispatch(req_2)
        assert res_2.status == DispatchStatus.COMPLETED
        assert res_2.query_result is not None
        assert res_2.query_result.rows == []
        assert res_2.query_result.metadata.is_empty is True

    assert async_dispatcher.is_closed is True


async def test_direct_dispatcher_from_engine_runs_engine_and_formatter() -> None:
    """`DirectDispatcher.from_engine()` gọi `engine.execute_raw()` → `ResultFormatter.format()` không validate lặp."""

    class _FakeEngine:
        def __init__(self) -> None:
            self.validator = QueryValidator()
            self.calls = 0

        async def execute_raw(self, raw_query: SemanticQuery | dict[str, Any]) -> RawQueryOutput:
            self.calls += 1
            validated = self.validator.validate_raw(raw_query)
            return RawQueryOutput(
                rows=[{"item_category": "Weapon", "total_revenue": 2500}],
                execution_ms=9,
                generated=GeneratedSQL(
                    sql="SELECT 1",
                    params=[],
                    fact_table=validated.fact_table,
                    limit_applied=100,
                ),
                query=validated.query,
            )

    fake_engine = _FakeEngine()
    dispatcher = DirectDispatcher.from_engine(fake_engine)  # type: ignore[arg-type]
    request = _sample_request()
    result = await dispatcher.dispatch(request)

    assert fake_engine.calls == 1
    assert result.status == DispatchStatus.COMPLETED
    assert result.query_result is not None
    assert result.query_result.rows == [{"item_category": "Weapon", "total_revenue": 2500.0}]


async def test_direct_dispatcher_rejects_validation_error_with_zero_retries() -> None:
    """Lỗi Semantic Layer (`UNKNOWN_MEASURE`) trả `FAILED`, `retryable=False` và không gọi executor."""
    calls = 0

    def _never_called(_q: SemanticQuery, qid: str) -> QueryResult:
        nonlocal calls
        calls += 1
        return _sample_result(qid)

    dispatcher = DirectDispatcher(_never_called)
    bad_query = SemanticQuery(measures=["non_existent_metric"])
    request = _sample_request(semantic_query=bad_query, max_retries=2)

    result = await dispatcher.dispatch(request)
    assert calls == 0
    assert result.status == DispatchStatus.FAILED
    assert result.error_code == "UNKNOWN_MEASURE"
    assert result.retryable is False
    assert result.attempt_count == 1


async def test_direct_dispatcher_enforces_deadline_before_execution() -> None:
    """Nếu đồng hồ đã chạm/vượt `deadline_at`, trả ngay `QUERY_TIMEOUT` mà không gọi executor."""
    fixed_now = datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC)
    calls = 0

    def _executor(_q: SemanticQuery, qid: str) -> QueryResult:
        nonlocal calls
        calls += 1
        return _sample_result(qid)

    dispatcher = DirectDispatcher(_executor, clock=lambda: fixed_now)
    expired_req = _sample_request(base_now=fixed_now, deadline_offset_s=0)

    result = await dispatcher.dispatch(expired_req)
    assert calls == 0
    assert result.status == DispatchStatus.FAILED
    assert result.error_code == "QUERY_TIMEOUT"
    assert result.retryable is True


async def test_direct_dispatcher_retries_retryable_db_errors_and_stops_on_non_retryable() -> None:
    """Chỉ retry lỗi `retryable=True` tối đa `max_retries` lần; 0 retry với lỗi `retryable=False`."""
    # Ca 1: Lỗi tạm thời lần 1, thành công ở lần 2 → COMPLETED với attempt_count = 2
    attempts_case_1 = 0

    async def _flaky_then_ok(_q: SemanticQuery, qid: str) -> QueryResult:
        nonlocal attempts_case_1
        attempts_case_1 += 1
        if attempts_case_1 == 1:
            raise SemanticExecutionError("DB_CONNECTION_ERROR", "Mất kết nối tạm thời.", retryable=True)
        return _sample_result(qid)

    res_1 = await DirectDispatcher(_flaky_then_ok).dispatch(_sample_request(max_retries=2))
    assert attempts_case_1 == 2
    assert res_1.status == DispatchStatus.COMPLETED
    assert res_1.attempt_count == 2

    # Ca 2: Luôn lỗi tạm thời với max_retries=2 → chạy đúng 3 lần (1 + 2) rồi FAILED
    attempts_case_2 = 0

    async def _always_timeout(_q: SemanticQuery, _qid: str) -> QueryResult:
        nonlocal attempts_case_2
        attempts_case_2 += 1
        raise SemanticExecutionError("QUERY_TIMEOUT", "Truy vấn dữ liệu quá thời gian cho phép.", retryable=True)

    res_2 = await DirectDispatcher(_always_timeout).dispatch(_sample_request(max_retries=2))
    assert attempts_case_2 == 3
    assert res_2.status == DispatchStatus.FAILED
    assert res_2.error_code == "QUERY_TIMEOUT"
    assert res_2.retryable is True
    assert res_2.attempt_count == 3

    # Ca 3: Lỗi phân quyền (`retryable=False`) → 0 retry (chỉ chạy đúng 1 lần)
    attempts_case_3 = 0

    async def _access_denied(_q: SemanticQuery, _qid: str) -> QueryResult:
        nonlocal attempts_case_3
        attempts_case_3 += 1
        raise SemanticExecutionError(
            "DATA_ACCESS_DENIED",
            "Không có quyền truy cập phạm vi dữ liệu được yêu cầu.",
            retryable=False,
        )

    res_3 = await DirectDispatcher(_access_denied).dispatch(_sample_request(max_retries=2))
    assert attempts_case_3 == 1
    assert res_3.status == DispatchStatus.FAILED
    assert res_3.error_code == "DATA_ACCESS_DENIED"
    assert res_3.retryable is False
    assert res_3.attempt_count == 1


async def test_direct_dispatcher_redacts_unexpected_exceptions_and_blocks_after_close() -> None:
    """Ngoại lệ bất ngờ chứa bí mật bị ẩn về `INTERNAL_ERROR`; gọi sau `close()` ném `SERVICE_UNAVAILABLE`."""

    def _boom(_q: SemanticQuery, _qid: str) -> QueryResult:
        raise RuntimeError("postgresql://migrator:SUPER_SECRET_PASSWORD@localhost:5432/agentic_bi")

    dispatcher = DirectDispatcher(_boom)
    result = await dispatcher.dispatch(_sample_request())

    assert result.status == DispatchStatus.FAILED
    assert result.error_code == "INTERNAL_ERROR"
    assert result.retryable is False
    assert result.error_message is not None
    assert "SUPER_SECRET_PASSWORD" not in result.error_message
    assert "postgresql://" not in result.error_message

    await dispatcher.close()
    with pytest.raises(QueryDispatchError) as exc_info:
        await dispatcher.dispatch(_sample_request())
    assert exc_info.value.error_code == "SERVICE_UNAVAILABLE"
    assert exc_info.value.retryable is True


# --- 3. KIỂM THỬ `build_amqp_message` & `RabbitMQDispatcher` (MOCK KHÔNG CẦN DOCKER) ---


def test_build_amqp_message_sets_persistent_properties_headers_and_json_body() -> None:
    """`build_amqp_message()` gắn đủ AMQP properties, 4 headers và JSON body chuẩn `EventEnvelope`."""
    request = _sample_request()
    msg = build_amqp_message(request)

    assert msg.content_type == "application/json"
    assert msg.content_encoding == "utf-8"
    assert msg.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert msg.message_id == str(request.message_id)
    assert msg.correlation_id == str(request.effective_correlation_id)
    assert msg.type == "QueryRequested"
    assert msg.headers == {
        "x-schema-version": CURRENT_SCHEMA_VERSION,
        "x-analysis-id": str(request.analysis_id),
        "x-query-id": str(request.query_id),
        "x-attempt": request.attempt,
    }

    parsed_body = json.loads(msg.body.decode("utf-8"))
    assert parsed_body == request.to_envelope_dict()


def test_rabbitmq_dispatcher_validates_init_arguments() -> None:
    """`RabbitMQDispatcher` từ chối URL rỗng và timeout không dương ngay lúc khởi tạo."""
    with pytest.raises(ValueError):
        RabbitMQDispatcher("   ")
    with pytest.raises(ValueError):
        RabbitMQDispatcher("amqp://guest:guest@localhost:5672/", connect_timeout_seconds=0)
    with pytest.raises(ValueError):
        RabbitMQDispatcher("amqp://guest:guest@localhost:5672/", publish_timeout_seconds=-1)


class _FakeQueue:
    """Queue giả lập để ghi nhận lệnh `bind()` trong unit test không cần RabbitMQ."""

    def __init__(self, name: str, durable: bool, arguments: dict[str, Any] | None = None) -> None:
        self.name = name
        self.durable = durable
        self.arguments = arguments
        self.bindings: list[tuple[str, str]] = []

    async def bind(self, exchange: _FakeExchange, routing_key: str) -> None:
        self.bindings.append((exchange.name, routing_key))


class _FakeExchange:
    """Exchange giả lập để kiểm tra các lệnh `publish()` của `RabbitMQDispatcher`."""

    def __init__(self, name: str, exchange_type: aio_pika.ExchangeType, durable: bool) -> None:
        self.name = name
        self.exchange_type = exchange_type
        self.durable = durable
        self.published: list[dict[str, Any]] = []
        self.fail_on_publish: Exception | None = None

    async def publish(
        self,
        message: aio_pika.Message,
        routing_key: str,
        *,
        mandatory: bool = True,
        timeout: float | None = None,
    ) -> None:
        if self.fail_on_publish is not None:
            raise self.fail_on_publish
        self.published.append(
            {
                "message": message,
                "routing_key": routing_key,
                "mandatory": mandatory,
                "timeout": timeout,
            }
        )


class _FakeChannel:
    """Channel giả lập để kiểm tra khai báo topology và vòng đời đóng channel."""

    def __init__(self) -> None:
        self.is_closed = False
        self.exchanges: dict[str, _FakeExchange] = {}
        self.queues: dict[str, _FakeQueue] = {}
        self.fail_on_declare: Exception | None = None

    async def declare_exchange(
        self,
        name: str,
        exchange_type: aio_pika.ExchangeType,
        *,
        durable: bool = False,
    ) -> _FakeExchange:
        if self.fail_on_declare is not None:
            raise self.fail_on_declare
        exchange = _FakeExchange(name, exchange_type, durable)
        self.exchanges[name] = exchange
        return exchange

    async def declare_queue(
        self,
        name: str,
        *,
        durable: bool = False,
        arguments: dict[str, Any] | None = None,
    ) -> _FakeQueue:
        queue = _FakeQueue(name, durable, arguments)
        self.queues[name] = queue
        return queue

    async def close(self) -> None:
        self.is_closed = True


class _FakeConnection:
    """Connection giả lập ghi nhận cờ `publisher_confirms` và đóng kết nối."""

    def __init__(self, channel: _FakeChannel) -> None:
        self._channel = channel
        self.is_closed = False
        self.publisher_confirms_requested: list[bool] = []

    async def channel(self, *, publisher_confirms: bool = True) -> _FakeChannel:
        self.publisher_confirms_requested.append(publisher_confirms)
        return self._channel

    async def close(self) -> None:
        self.is_closed = True


async def test_rabbitmq_dispatcher_declares_topology_publishes_and_closes_cleanly() -> None:
    """`RabbitMQDispatcher` bật Publisher Confirms, dựng đúng topology, publish `mandatory=True` và trả `QUEUED`."""
    fake_channel = _FakeChannel()
    fake_connection = _FakeConnection(fake_channel)

    async def _factory(_url: str) -> Any:
        return fake_connection

    request = _sample_request()
    async with RabbitMQDispatcher(
        "amqp://agentic_bi:secret-local@localhost:5672/",
        publish_timeout_seconds=3.5,
        connection_factory=_factory,
    ) as dispatcher:
        result = await dispatcher.dispatch(request)

    assert result.status == DispatchStatus.QUEUED
    assert result.query_result is None
    assert result.analysis_id == request.analysis_id
    assert result.query_id == request.query_id
    assert result.message_id == request.message_id

    # Kiểm tra Publisher Confirms & Topology
    assert fake_connection.publisher_confirms_requested == [True]
    assert fake_channel.exchanges[EVENTS_EXCHANGE].exchange_type == aio_pika.ExchangeType.TOPIC
    assert fake_channel.exchanges[EVENTS_EXCHANGE].durable is True
    assert fake_channel.exchanges[DLX_EXCHANGE].exchange_type == aio_pika.ExchangeType.DIRECT
    assert fake_channel.exchanges[DLX_EXCHANGE].durable is True

    assert fake_channel.queues[DLQ_QUEUE].durable is True
    assert fake_channel.queues[DLQ_QUEUE].bindings == [(DLX_EXCHANGE, QUERY_DLQ_ROUTING_KEY)]

    worker_queue = fake_channel.queues[QUERY_WORKER_QUEUE]
    assert worker_queue.durable is True
    assert worker_queue.arguments == {
        "x-dead-letter-exchange": DLX_EXCHANGE,
        "x-dead-letter-routing-key": QUERY_DLQ_ROUTING_KEY,
    }
    assert worker_queue.bindings == [(EVENTS_EXCHANGE, QUERY_REQUESTED_ROUTING_KEY)]

    # Kiểm tra lệnh publish
    published_calls = fake_channel.exchanges[EVENTS_EXCHANGE].published
    assert len(published_calls) == 1
    assert published_calls[0]["routing_key"] == QUERY_REQUESTED_ROUTING_KEY
    assert published_calls[0]["mandatory"] is True
    assert published_calls[0]["timeout"] == 3.5

    # Đã đóng sạch channel & connection sau khi thoát async with
    assert fake_channel.is_closed is True
    assert fake_connection.is_closed is True


async def test_rabbitmq_dispatcher_maps_broker_errors_safely_and_cleans_up_connection() -> None:
    """Lỗi kết nối/topology/publish đều ánh xạ `BROKER_PUBLISH_ERROR`, không lộ mật khẩu AMQP và dọn connection."""
    # Ca 1: Lỗi khi khai báo topology → phải đóng connection dở dang và không lộ mật khẩu
    failing_channel = _FakeChannel()
    failing_channel.fail_on_declare = RuntimeError("ACCESS_REFUSED on amqp://agentic_bi:TOP_SECRET_PASS@localhost/")
    partial_connection = _FakeConnection(failing_channel)

    async def _partial_factory(_url: str) -> Any:
        return partial_connection

    dispatcher = RabbitMQDispatcher(
        "amqp://agentic_bi:TOP_SECRET_PASS@localhost:5672/",
        connection_factory=_partial_factory,
    )
    with pytest.raises(QueryDispatchError) as exc_info:
        await dispatcher.dispatch(_sample_request())

    assert exc_info.value.error_code == "BROKER_PUBLISH_ERROR"
    assert exc_info.value.retryable is True
    assert "TOP_SECRET_PASS" not in exc_info.value.message
    assert "amqp://" not in exc_info.value.message
    assert partial_connection.is_closed is True

    # Ca 2: Lỗi lúc publish → ánh xạ `BROKER_PUBLISH_ERROR`
    publish_channel = _FakeChannel()
    publish_connection = _FakeConnection(publish_channel)

    async def _publish_factory(_url: str) -> Any:
        return publish_connection

    dispatcher_2 = RabbitMQDispatcher(
        "amqp://agentic_bi:TOP_SECRET_PASS@localhost:5672/",
        connection_factory=_publish_factory,
    )
    await dispatcher_2.connect()
    publish_channel.exchanges[EVENTS_EXCHANGE].fail_on_publish = TimeoutError("publish confirm timed out")

    with pytest.raises(QueryDispatchError) as pub_exc:
        await dispatcher_2.dispatch(_sample_request())
    assert pub_exc.value.error_code == "BROKER_PUBLISH_ERROR"
    assert pub_exc.value.retryable is True

    # Ca 3: Gọi dispatch sau khi đã close() → SERVICE_UNAVAILABLE
    await dispatcher_2.close()
    with pytest.raises(QueryDispatchError) as closed_exc:
        await dispatcher_2.dispatch(_sample_request())
    assert closed_exc.value.error_code == "SERVICE_UNAVAILABLE"
    assert closed_exc.value.retryable is True
