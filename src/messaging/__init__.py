"""Gói Messaging — giao diện `QueryDispatcher` và các cài đặt vận chuyển sự kiện BI."""

from __future__ import annotations

from src.messaging.direct_dispatcher import DirectDispatcher, DirectQueryExecutor
from src.messaging.dispatcher import (
    CURRENT_SCHEMA_VERSION,
    DLQ_QUEUE,
    DLX_EXCHANGE,
    EVENTS_EXCHANGE,
    QUERY_DLQ_ROUTING_KEY,
    QUERY_REQUESTED_ROUTING_KEY,
    QUERY_WORKER_QUEUE,
    DispatchStatus,
    QueryDispatcher,
    QueryDispatchError,
    QueryDispatchRequest,
    QueryDispatchResult,
    build_query_hash,
)
from src.messaging.rabbitmq_dispatcher import RabbitMQDispatcher, build_amqp_message

__all__ = [
    "CURRENT_SCHEMA_VERSION",
    "DLQ_QUEUE",
    "DLX_EXCHANGE",
    "DirectDispatcher",
    "DirectQueryExecutor",
    "DispatchStatus",
    "EVENTS_EXCHANGE",
    "QUERY_DLQ_ROUTING_KEY",
    "QUERY_REQUESTED_ROUTING_KEY",
    "QUERY_WORKER_QUEUE",
    "QueryDispatchError",
    "QueryDispatchRequest",
    "QueryDispatchResult",
    "QueryDispatcher",
    "RabbitMQDispatcher",
    "build_amqp_message",
    "build_query_hash",
]
