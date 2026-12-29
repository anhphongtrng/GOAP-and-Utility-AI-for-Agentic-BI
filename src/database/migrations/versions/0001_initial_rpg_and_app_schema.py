"""Khởi tạo toàn bộ schema `rpg` (4 bảng), schema `app` (6 bảng) và 14 index.

Revision ID: 0001
Revises:
Create Date: 2026-12-28 14:55:24.403238

Tuân thủ 100% đặc tả tại `docs/specs/data-layer/database-schema.md`:
- Schema `rpg`: players, items, transactions, sessions (đầy đủ FK, CHECK bất biến ngày/tháng UTC).
- Schema `app`: analysis_sessions, analysis_queries, analysis_traces, outbox_events,
  processed_messages, idempotency_keys (optimistic locking, outbox, consumer & API idempotency).
- 14 index (7 trên `rpg.*`, 7 trên `app.*`), gồm partial index và `INCLUDE` columns cho PostgreSQL.
- `downgrade()` chỉ xóa index và bảng theo thứ tự ngược FK, KHÔNG `DROP SCHEMA` để bảo toàn RBAC.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# Mã định danh revision do Alembic quản lý
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _create_rpg_tables() -> None:
    """Tạo 4 bảng dữ liệu nghiệp vụ game RPG trong schema `rpg` (bảng cha trước, bảng con sau)."""
    # 1. rpg.players
    op.create_table(
        "players",
        sa.Column("player_id", sa.Text(), nullable=False),
        sa.Column("player_group", sa.Text(), nullable=False),
        sa.Column("player_level", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("player_id", name="pk_rpg_players"),
        sa.CheckConstraint(
            "player_group IN ('whale', 'casual', 'new')",
            name="ck_rpg_players_player_group",
        ),
        sa.CheckConstraint("player_level >= 1", name="ck_rpg_players_player_level"),
        schema="rpg",
    )

    # 2. rpg.items
    op.create_table(
        "items",
        sa.Column("item_id", sa.Text(), nullable=False),
        sa.Column("item_name", sa.Text(), nullable=False),
        sa.Column("item_category", sa.Text(), nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.PrimaryKeyConstraint("item_id", name="pk_rpg_items"),
        sa.CheckConstraint("length(trim(item_name)) > 0", name="ck_rpg_items_item_name"),
        sa.CheckConstraint("length(trim(item_category)) > 0", name="ck_rpg_items_item_category"),
        sa.CheckConstraint("price > 0", name="ck_rpg_items_price"),
        schema="rpg",
    )

    # 3. rpg.transactions
    op.create_table(
        "transactions",
        sa.Column("transaction_id", sa.Text(), nullable=False),
        sa.Column("player_id", sa.Text(), nullable=False),
        sa.Column("item_id", sa.Text(), nullable=False),
        sa.Column("tx_date", sa.Date(), nullable=False),
        sa.Column("month", sa.CHAR(7), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("transaction_id", name="pk_rpg_transactions"),
        sa.ForeignKeyConstraint(
            ["player_id"],
            ["rpg.players.player_id"],
            name="fk_rpg_transactions_player_id",
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["rpg.items.item_id"],
            name="fk_rpg_transactions_item_id",
        ),
        sa.CheckConstraint(
            "month ~ '^[0-9]{4}-[0-9]{2}$'",
            name="ck_rpg_transactions_month_format",
        ),
        sa.CheckConstraint("quantity > 0", name="ck_rpg_transactions_quantity"),
        sa.CheckConstraint("total_amount >= 0", name="ck_rpg_transactions_total_amount"),
        sa.CheckConstraint(
            "status IN ('SUCCESS', 'FAILED')",
            name="ck_rpg_transactions_status",
        ),
        # Đảm bảo `month` luôn khớp `tx_date` (dùng EXTRACT để immutable trên DATE)
        sa.CheckConstraint(
            "month = lpad(EXTRACT(YEAR FROM tx_date)::int::text, 4, '0') || '-' "
            "|| lpad(EXTRACT(MONTH FROM tx_date)::int::text, 2, '0')",
            name="ck_rpg_transactions_month_matches_date",
        ),
        # Đảm bảo `tx_date` luôn khớp ngày UTC của `created_at`
        sa.CheckConstraint(
            "tx_date = (created_at AT TIME ZONE 'UTC')::date",
            name="ck_rpg_transactions_date_matches_created_at",
        ),
        schema="rpg",
    )

    # 4. rpg.sessions
    op.create_table(
        "sessions",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("player_id", sa.Text(), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("month", sa.CHAR(7), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("session_id", name="pk_rpg_sessions"),
        sa.ForeignKeyConstraint(
            ["player_id"],
            ["rpg.players.player_id"],
            name="fk_rpg_sessions_player_id",
        ),
        sa.CheckConstraint(
            "month ~ '^[0-9]{4}-[0-9]{2}$'",
            name="ck_rpg_sessions_month_format",
        ),
        sa.CheckConstraint(
            "duration_seconds > 0 AND duration_seconds <= 86400",
            name="ck_rpg_sessions_duration_seconds",
        ),
        # Đảm bảo `month` luôn khớp `session_date`
        sa.CheckConstraint(
            "month = lpad(EXTRACT(YEAR FROM session_date)::int::text, 4, '0') || '-' "
            "|| lpad(EXTRACT(MONTH FROM session_date)::int::text, 2, '0')",
            name="ck_rpg_sessions_month_matches_date",
        ),
        # Đảm bảo `session_date` luôn khớp ngày UTC của `started_at`
        sa.CheckConstraint(
            "session_date = (started_at AT TIME ZONE 'UTC')::date",
            name="ck_rpg_sessions_date_matches_started_at",
        ),
        schema="rpg",
    )


def _create_app_tables() -> None:
    """Tạo 6 bảng trạng thái phiên, truy vấn, trace, outbox và idempotency trong schema `app`."""
    # 5. app.analysis_sessions
    op.create_table(
        "analysis_sessions",
        sa.Column(
            "analysis_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("agent_version", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
        sa.Column(
            "state_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "agent_state",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("world_state", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "budget_usage",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("locked_by", sa.Text(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("analysis_id", name="pk_app_analysis_sessions"),
        sa.CheckConstraint(
            "length(trim(question)) > 0",
            name="ck_app_analysis_sessions_question",
        ),
        sa.CheckConstraint(
            "agent_version IN ('v1', 'v2', 'v3')",
            name="ck_app_analysis_sessions_agent_version",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'PARTIAL', 'FAILED')",
            name="ck_app_analysis_sessions_status",
        ),
        sa.CheckConstraint(
            "state_version >= 1",
            name="ck_app_analysis_sessions_state_version",
        ),
        schema="app",
    )

    # 6. app.analysis_queries
    op.create_table(
        "analysis_queries",
        sa.Column("query_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("analysis_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("query_hash", sa.CHAR(64), nullable=False),
        sa.Column("semantic_query", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("result_rows", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("result_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("query_id", name="pk_app_analysis_queries"),
        sa.ForeignKeyConstraint(
            ["analysis_id"],
            ["app.analysis_sessions.analysis_id"],
            name="fk_app_analysis_queries_analysis_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED')",
            name="ck_app_analysis_queries_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="ck_app_analysis_queries_attempt_count",
        ),
        schema="app",
    )

    # 7. app.analysis_traces (`BigInteger` + `autoincrement=True` sinh `BIGSERIAL` trên PostgreSQL)
    op.create_table(
        "analysis_traces",
        sa.Column("trace_id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("analysis_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("trace_id", name="pk_app_analysis_traces"),
        sa.ForeignKeyConstraint(
            ["analysis_id"],
            ["app.analysis_sessions.analysis_id"],
            name="fk_app_analysis_traces_analysis_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("step_index >= 0", name="ck_app_analysis_traces_step_index"),
        schema="app",
    )

    # 8. app.outbox_events
    op.create_table(
        "outbox_events",
        sa.Column(
            "event_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("aggregate_type", sa.Text(), nullable=False),
        sa.Column("aggregate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("routing_key", sa.Text(), nullable=False),
        sa.Column(
            "schema_version",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'1.0'"),
        ),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
        sa.Column(
            "retry_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("event_id", name="pk_app_outbox_events"),
        sa.CheckConstraint(
            "aggregate_type IN ('analysis', 'query')",
            name="ck_app_outbox_events_aggregate_type",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PUBLISHED', 'DEAD_LETTER')",
            name="ck_app_outbox_events_status",
        ),
        sa.CheckConstraint(
            "retry_count >= 0",
            name="ck_app_outbox_events_retry_count",
        ),
        schema="app",
    )

    # 9. app.processed_messages
    op.create_table(
        "processed_messages",
        sa.Column("consumer_name", sa.Text(), nullable=False),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "processed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint(
            "consumer_name",
            "message_id",
            name="pk_app_processed_messages",
        ),
        schema="app",
    )

    # 10. app.idempotency_keys
    op.create_table(
        "idempotency_keys",
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("request_hash", sa.CHAR(64), nullable=False),
        sa.Column("analysis_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "owner_id",
            "idempotency_key",
            name="pk_app_idempotency_keys",
        ),
        sa.ForeignKeyConstraint(
            ["analysis_id"],
            ["app.analysis_sessions.analysis_id"],
            name="fk_app_idempotency_keys_analysis_id",
            ondelete="CASCADE",
        ),
        schema="app",
    )


def _create_rpg_indexes() -> None:
    """Tạo 7 index tối ưu truy vấn BI trên schema `rpg` (ưu tiên giao dịch SUCCESS và index-only scan)."""
    op.create_index(
        "idx_tx_success_month_item",
        "transactions",
        ["month", "item_id"],
        unique=False,
        schema="rpg",
        postgresql_include=["player_id", "total_amount"],
        postgresql_where=sa.text("status = 'SUCCESS'"),
    )
    op.create_index(
        "idx_tx_success_month_player",
        "transactions",
        ["month", "player_id"],
        unique=False,
        schema="rpg",
        postgresql_include=["total_amount"],
        postgresql_where=sa.text("status = 'SUCCESS'"),
    )
    op.create_index(
        "idx_tx_success_date",
        "transactions",
        ["tx_date"],
        unique=False,
        schema="rpg",
        postgresql_include=["player_id", "item_id", "total_amount"],
        postgresql_where=sa.text("status = 'SUCCESS'"),
    )
    op.create_index(
        "idx_sessions_month_player",
        "sessions",
        ["month", "player_id"],
        unique=False,
        schema="rpg",
        postgresql_include=["duration_seconds"],
    )
    op.create_index(
        "idx_sessions_date",
        "sessions",
        ["session_date"],
        unique=False,
        schema="rpg",
        postgresql_include=["player_id", "duration_seconds"],
    )
    op.create_index(
        "idx_players_group_level",
        "players",
        ["player_group", "player_level"],
        unique=False,
        schema="rpg",
    )
    op.create_index(
        "idx_items_category",
        "items",
        ["item_category"],
        unique=False,
        schema="rpg",
    )


def _create_app_indexes() -> None:
    """Tạo 7 index vận hành hệ thống trên schema `app` (pagination, lease recovery, dedup, outbox)."""
    op.create_index(
        "idx_analysis_sessions_owner_cursor",
        "analysis_sessions",
        ["owner_id", sa.text("created_at DESC"), sa.text("analysis_id DESC")],
        unique=False,
        schema="app",
    )
    op.create_index(
        "idx_analysis_sessions_active_lease",
        "analysis_sessions",
        ["status", "lease_expires_at"],
        unique=False,
        schema="app",
        postgresql_where=sa.text("status IN ('PENDING', 'RUNNING')"),
    )
    op.create_index(
        "idx_analysis_queries_session",
        "analysis_queries",
        ["analysis_id", "created_at"],
        unique=False,
        schema="app",
    )
    op.create_index(
        "idx_analysis_queries_dedup",
        "analysis_queries",
        ["analysis_id", "query_hash"],
        unique=False,
        schema="app",
        postgresql_where=sa.text("status = 'COMPLETED'"),
    )
    op.create_index(
        "idx_analysis_traces_session",
        "analysis_traces",
        ["analysis_id", "trace_id"],
        unique=False,
        schema="app",
    )
    op.create_index(
        "idx_outbox_pending",
        "outbox_events",
        ["next_attempt_at", "created_at"],
        unique=False,
        schema="app",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "idx_idempotency_expires",
        "idempotency_keys",
        ["expires_at"],
        unique=False,
        schema="app",
    )


def _drop_indexes() -> None:
    """Xóa tường minh 14 index theo thứ tự ngược lại trước khi xóa bảng."""
    # 7 index của schema `app`
    op.drop_index("idx_idempotency_expires", table_name="idempotency_keys", schema="app")
    op.drop_index("idx_outbox_pending", table_name="outbox_events", schema="app")
    op.drop_index("idx_analysis_traces_session", table_name="analysis_traces", schema="app")
    op.drop_index("idx_analysis_queries_dedup", table_name="analysis_queries", schema="app")
    op.drop_index("idx_analysis_queries_session", table_name="analysis_queries", schema="app")
    op.drop_index("idx_analysis_sessions_active_lease", table_name="analysis_sessions", schema="app")
    op.drop_index("idx_analysis_sessions_owner_cursor", table_name="analysis_sessions", schema="app")

    # 7 index của schema `rpg`
    op.drop_index("idx_items_category", table_name="items", schema="rpg")
    op.drop_index("idx_players_group_level", table_name="players", schema="rpg")
    op.drop_index("idx_sessions_date", table_name="sessions", schema="rpg")
    op.drop_index("idx_sessions_month_player", table_name="sessions", schema="rpg")
    op.drop_index("idx_tx_success_date", table_name="transactions", schema="rpg")
    op.drop_index("idx_tx_success_month_player", table_name="transactions", schema="rpg")
    op.drop_index("idx_tx_success_month_item", table_name="transactions", schema="rpg")


def _drop_tables() -> None:
    """Xóa 10 bảng theo thứ tự ngược khóa ngoại (bảng con trước, bảng cha sau); giữ nguyên 2 schema."""
    # Schema `app` (bảng con trước)
    op.drop_table("idempotency_keys", schema="app")
    op.drop_table("processed_messages", schema="app")
    op.drop_table("outbox_events", schema="app")
    op.drop_table("analysis_traces", schema="app")
    op.drop_table("analysis_queries", schema="app")
    op.drop_table("analysis_sessions", schema="app")

    # Schema `rpg` (bảng con trước)
    op.drop_table("sessions", schema="rpg")
    op.drop_table("transactions", schema="rpg")
    op.drop_table("items", schema="rpg")
    op.drop_table("players", schema="rpg")


def upgrade() -> None:
    """Áp dụng migration: tạo toàn bộ 10 bảng và 14 index cho schema `rpg` và `app`."""
    _create_rpg_tables()
    _create_app_tables()
    _create_rpg_indexes()
    _create_app_indexes()


def downgrade() -> None:
    """Hoàn tác migration: xóa 14 index và 10 bảng (KHÔNG xóa schema `rpg`/`app` để giữ RBAC)."""
    _drop_indexes()
    _drop_tables()
