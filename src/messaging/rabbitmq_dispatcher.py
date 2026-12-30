"""Cài đặt `RabbitMQDispatcher` (dùng `aio-pika`) cho runtime và `@pytest.mark.integration`.

Đẩy sự kiện `QueryRequested` lên Exchange `bi.events` theo đúng hợp đồng trong
`docs/specs/agent/messaging-contract.md`:
- Bật Publisher Confirms (`publisher_confirms=True`) và `DeliveryMode.PERSISTENT` (2).
- Gắn đầy đủ AMQP Properties và Headers (`x-schema-version`, `x-analysis-id`, `x-query-id`, `x-attempt`).
- Tự khai báo topology chuẩn (`bi.events`, `bi.dlx`, `q.query_worker.requests`, `q.bi.dlq`).
- Che giấu mọi lỗi driver/URL kết nối và ánh xạ sang `QueryDispatchError("BROKER_PUBLISH_ERROR")`.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractExchange, AbstractRobustConnection, FieldValue

from src.messaging.dispatcher import (
    CURRENT_SCHEMA_VERSION,
    DLQ_QUEUE,
    DLX_EXCHANGE,
    EVENTS_EXCHANGE,
    QUERY_DLQ_ROUTING_KEY,
    QUERY_REQUESTED_ROUTING_KEY,
    QUERY_WORKER_QUEUE,
    QueryDispatcher,
    QueryDispatchError,
    QueryDispatchRequest,
    QueryDispatchResult,
)

# Hàm tạo kết nối RabbitMQ (cho phép tiêm mock connection khi chạy unit test không có Docker)
ConnectionFactory = Callable[[str], Awaitable[AbstractRobustConnection]]

# Thời gian chờ tối đa (giây) cho kết nối broker và xác nhận Publisher Confirm
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_PUBLISH_TIMEOUT_SECONDS = 5.0


def build_amqp_message(request: QueryDispatchRequest) -> aio_pika.Message:
    """Đóng gói `QueryDispatchRequest` thành `aio_pika.Message` chuẩn AMQP của spec.

    Ánh xạ đủ JSON body (`EventEnvelope`), AMQP properties (`PERSISTENT`, `message_id`,
    `correlation_id`, `type`) và 4 AMQP headers phục vụ giám sát/routing mà không cần parse body.
    """
    envelope = request.to_envelope_dict()
    body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
    headers: dict[str, FieldValue] = {
        "x-schema-version": CURRENT_SCHEMA_VERSION,
        "x-analysis-id": str(request.analysis_id),
        "x-query-id": str(request.query_id),
        "x-attempt": request.attempt,
    }
    return aio_pika.Message(
        body=body,
        content_type="application/json",
        content_encoding="utf-8",
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=str(request.message_id),
        correlation_id=str(request.effective_correlation_id),
        type="QueryRequested",
        headers=headers,
    )


class RabbitMQDispatcher(QueryDispatcher):
    """Triển khai `QueryDispatcher` gửi sự kiện `QueryRequested` lên RabbitMQ qua `aio-pika`."""

    def __init__(
        self,
        amqp_url: str,
        *,
        declare_topology: bool = True,
        connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        publish_timeout_seconds: float = DEFAULT_PUBLISH_TIMEOUT_SECONDS,
        connection_factory: ConnectionFactory | None = None,
    ) -> None:
        cleaned_url = amqp_url.strip()
        if not cleaned_url:
            raise ValueError("Chuỗi kết nối RabbitMQ (amqp_url) không được để trống.")
        if connect_timeout_seconds <= 0:
            raise ValueError("connect_timeout_seconds phải lớn hơn 0.")
        if publish_timeout_seconds <= 0:
            raise ValueError("publish_timeout_seconds phải lớn hơn 0.")

        self._amqp_url = cleaned_url
        self._declare_topology_on_connect = declare_topology
        self._connect_timeout_seconds = float(connect_timeout_seconds)
        self._publish_timeout_seconds = float(publish_timeout_seconds)
        self._connection_factory = connection_factory
        self._connection: AbstractRobustConnection | None = None
        self._channel: AbstractChannel | None = None
        self._exchange: AbstractExchange | None = None
        self.is_closed: bool = False

    async def connect(self) -> None:
        """Mở kết nối RabbitMQ, bật Publisher Confirms và đảm bảo topology sẵn sàng."""
        if self.is_closed:
            raise QueryDispatchError(
                "SERVICE_UNAVAILABLE",
                "Dịch vụ tạm thời chưa sẵn sàng, vui lòng thử lại sau.",
                retryable=True,
            )

        if self._connection is not None and not self._connection.is_closed and self._exchange is not None:
            return

        connection: AbstractRobustConnection | None = None
        try:
            if self._connection_factory is not None:
                connection = await self._connection_factory(self._amqp_url)
            else:
                connection = await aio_pika.connect_robust(
                    self._amqp_url,
                    timeout=self._connect_timeout_seconds,
                )

            channel = await connection.channel(publisher_confirms=True)
            if self._declare_topology_on_connect:
                exchange = await self._declare_topology(channel)
            else:
                exchange = await channel.get_exchange(EVENTS_EXCHANGE, ensure=True)
        except Exception as exc:
            if connection is not None and not connection.is_closed:
                try:
                    await connection.close()
                except Exception:
                    pass
            raise QueryDispatchError(
                "BROKER_PUBLISH_ERROR",
                "Hệ thống đang xử lý hàng đợi chậm hơn dự kiến.",
                retryable=True,
            ) from exc

        self._connection = connection
        self._channel = channel
        self._exchange = exchange

    async def _declare_topology(self, channel: AbstractChannel) -> AbstractExchange:
        """Khai báo Exchange/Queue/DLX chuẩn theo `docs/specs/agent/messaging-contract.md`."""
        events_exchange = await channel.declare_exchange(
            EVENTS_EXCHANGE,
            aio_pika.ExchangeType.TOPIC,
            durable=True,
        )
        dlx_exchange = await channel.declare_exchange(
            DLX_EXCHANGE,
            aio_pika.ExchangeType.DIRECT,
            durable=True,
        )

        dlq_queue = await channel.declare_queue(DLQ_QUEUE, durable=True)
        await dlq_queue.bind(dlx_exchange, routing_key=QUERY_DLQ_ROUTING_KEY)

        worker_queue = await channel.declare_queue(
            QUERY_WORKER_QUEUE,
            durable=True,
            arguments={
                "x-dead-letter-exchange": DLX_EXCHANGE,
                "x-dead-letter-routing-key": QUERY_DLQ_ROUTING_KEY,
            },
        )
        await worker_queue.bind(events_exchange, routing_key=QUERY_REQUESTED_ROUTING_KEY)
        return events_exchange

    async def dispatch(self, request: QueryDispatchRequest) -> QueryDispatchResult:
        """Đẩy sự kiện `QueryRequested` lên Exchange `bi.events` và trả về `QUEUED`."""
        if self.is_closed:
            raise QueryDispatchError(
                "SERVICE_UNAVAILABLE",
                "Dịch vụ tạm thời chưa sẵn sàng, vui lòng thử lại sau.",
                retryable=True,
            )

        if self._exchange is None or self._connection is None or self._connection.is_closed:
            await self.connect()

        assert self._exchange is not None
        message = build_amqp_message(request)

        try:
            await self._exchange.publish(
                message,
                routing_key=QUERY_REQUESTED_ROUTING_KEY,
                mandatory=True,
                timeout=self._publish_timeout_seconds,
            )
        except Exception as exc:
            raise QueryDispatchError(
                "BROKER_PUBLISH_ERROR",
                "Hệ thống đang xử lý hàng đợi chậm hơn dự kiến.",
                retryable=True,
            ) from exc

        return QueryDispatchResult.queued(request)

    async def close(self) -> None:
        """Đóng channel và connection RabbitMQ gọn gàng (an toàn khi gọi nhiều lần)."""
        self.is_closed = True
        channel = self._channel
        connection = self._connection
        self._exchange = None
        self._channel = None
        self._connection = None

        try:
            if channel is not None and not channel.is_closed:
                await channel.close()
        finally:
            if connection is not None and not connection.is_closed:
                await connection.close()
