"""Integration test cho `RabbitMQDispatcher` trên RabbitMQ thật (`@pytest.mark.integration`).

Kiểm chứng toàn bộ hợp đồng truyền tải với container RabbitMQ thật trong Docker:
1. Khai báo topology bền vững (`bi.events`, `bi.dlx`, `q.query_worker.requests`, `q.bi.dlq`).
2. Publish sự kiện `QueryRequested` với Publisher Confirms và `DeliveryMode.PERSISTENT`,
   nhận lại đúng bản tin trên `q.query_worker.requests`, kiểm tra đủ AMQP properties,
   4 headers (`x-schema-version`, `x-analysis-id`, `x-query-id`, `x-attempt`) và JSON body.
3. Kiểm chứng định tuyến Dead Letter: khi consumer gọi `NACK(requeue=False)` trên
   `q.query_worker.requests`, RabbitMQ tự động đẩy bản tin qua `bi.dlx` vào `q.bi.dlq`.

Lưu ý: Nếu RabbitMQ chưa chạy (chưa bật Docker hoặc thiếu `RABBITMQ_URL`), bộ test tự động
`pytest.skip(...)` gọn gàng để không làm gãy CI không có service RabbitMQ.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import aio_pika
import pytest
from dotenv import load_dotenv

from src.messaging import (
    CURRENT_SCHEMA_VERSION,
    DLQ_QUEUE,
    QUERY_WORKER_QUEUE,
    DispatchStatus,
    QueryDispatchRequest,
    RabbitMQDispatcher,
)
from src.semantic_layer.models import QueryFilter, SemanticQuery

pytestmark = pytest.mark.integration


def _get_rabbitmq_url() -> str:
    """Đọc `RABBITMQ_URL` từ biến môi trường / `.env`; skip nếu chưa cấu hình."""
    load_dotenv()
    url = os.environ.get("RABBITMQ_URL", "").strip()
    if not url:
        pytest.skip("Thiếu biến môi trường RABBITMQ_URL — hãy tạo `.env` và chạy `docker compose up -d rabbitmq`.")
    return url


async def _connect_or_skip(amqp_url: str) -> aio_pika.abc.AbstractRobustConnection:
    """Mở kết nối kiểm chứng tới RabbitMQ thật; tự skip nếu broker chưa khởi động."""
    try:
        return await aio_pika.connect_robust(amqp_url, timeout=3.0)
    except Exception as exc:
        pytest.skip(f"RabbitMQ chưa sẵn sàng cho integration test (hãy chạy `docker compose up -d rabbitmq`): {exc}")


async def _pop_message_by_id(
    queue: aio_pika.abc.AbstractQueue,
    expected_message_id: str,
    *,
    timeout_seconds: float = 5.0,
) -> aio_pika.abc.AbstractIncomingMessage:
    """Lấy đúng message theo `message_id` từ queue (chờ tối đa `timeout_seconds`), tránh lẫn tin cũ."""
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        incoming = await queue.get(no_ack=False, fail=False)
        if incoming is None:
            await asyncio.sleep(0.05)
            continue
        if incoming.message_id == expected_message_id:
            return incoming
        # Không phải message của test này → trả lại hàng đợi để không làm mất dữ liệu khác
        await incoming.nack(requeue=True)
        await asyncio.sleep(0.05)
    raise AssertionError(
        f"Không nhận được message_id={expected_message_id} trên queue `{queue.name}` trong {timeout_seconds}s."
    )


def _make_live_request() -> QueryDispatchRequest:
    """Tạo `QueryDispatchRequest` mẫu chuẩn UTC cho integration test."""
    return QueryDispatchRequest.create(
        analysis_id=uuid4(),
        owner_id="integration-user",
        semantic_query=SemanticQuery(
            measures=["total_revenue", "buyer_count"],
            dimensions=["item_category"],
            filters=[QueryFilter(field="month", op="=", value="2025-11")],
        ),
        deadline_at=datetime.now(UTC) + timedelta(seconds=90),
    )


async def test_rabbitmq_dispatcher_publishes_persistent_envelope_to_live_broker() -> None:
    """Publish `QueryRequested` lên RabbitMQ thật và đối chiếu 100% AMQP properties, headers, JSON body."""
    amqp_url = _get_rabbitmq_url()
    inspector_conn = await _connect_or_skip(amqp_url)

    request = _make_live_request()
    try:
        async with RabbitMQDispatcher(amqp_url) as dispatcher:
            dispatch_result = await dispatcher.dispatch(request)

        assert dispatch_result.status == DispatchStatus.QUEUED
        assert dispatch_result.analysis_id == request.analysis_id
        assert dispatch_result.query_id == request.query_id
        assert dispatch_result.message_id == request.message_id
        assert dispatch_result.query_result is None

        channel = await inspector_conn.channel()
        worker_queue = await channel.declare_queue(QUERY_WORKER_QUEUE, passive=True)
        incoming = await _pop_message_by_id(worker_queue, str(request.message_id))

        try:
            assert incoming.content_type == "application/json"
            assert incoming.content_encoding == "utf-8"
            assert incoming.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
            assert incoming.message_id == str(request.message_id)
            assert incoming.correlation_id == str(request.effective_correlation_id)
            assert incoming.type == "QueryRequested"

            assert incoming.headers["x-schema-version"] == CURRENT_SCHEMA_VERSION
            assert incoming.headers["x-analysis-id"] == str(request.analysis_id)
            assert incoming.headers["x-query-id"] == str(request.query_id)
            assert incoming.headers["x-attempt"] == request.attempt

            body = json.loads(incoming.body.decode("utf-8"))
            assert body == request.to_envelope_dict()
        finally:
            await incoming.ack()
    finally:
        await inspector_conn.close()


async def test_rabbitmq_nack_without_requeue_routes_message_to_dlq() -> None:
    """Khi consumer `NACK(requeue=False)` trên `q.query_worker.requests`, RabbitMQ đẩy thẳng vào `q.bi.dlq`."""
    amqp_url = _get_rabbitmq_url()
    inspector_conn = await _connect_or_skip(amqp_url)

    request = _make_live_request()
    try:
        async with RabbitMQDispatcher(amqp_url) as dispatcher:
            await dispatcher.dispatch(request)

        channel = await inspector_conn.channel()
        worker_queue = await channel.declare_queue(QUERY_WORKER_QUEUE, passive=True)
        dlq_queue = await channel.declare_queue(DLQ_QUEUE, passive=True)

        # Giả lập consumer từ chối poison message bằng NACK(requeue=False)
        worker_msg = await _pop_message_by_id(worker_queue, str(request.message_id))
        await worker_msg.nack(requeue=False)

        # Xác nhận RabbitMQ định tuyến qua bi.dlx → q.bi.dlq và giữ nguyên message_id + body
        dlq_msg = await _pop_message_by_id(dlq_queue, str(request.message_id))
        try:
            assert dlq_msg.message_id == str(request.message_id)
            assert dlq_msg.headers["x-analysis-id"] == str(request.analysis_id)
            assert json.loads(dlq_msg.body.decode("utf-8")) == request.to_envelope_dict()
        finally:
            await dlq_msg.ack()
    finally:
        await inspector_conn.close()
