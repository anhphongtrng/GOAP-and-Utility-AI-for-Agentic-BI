"""Cấu hình môi trường chạy Alembic migration cho dự án Agentic BI.

File này kết nối Alembic với PostgreSQL bằng tài khoản `migrator` (`DATABASE_URL_MIGRATOR`):
- Tự động nạp file `.env` (nếu có) và đổi prefix `postgresql+asyncpg://` sang `postgresql+psycopg2://`
  để chạy đồng bộ bằng `psycopg2-binary`.
- Lưu bảng theo dõi phiên bản `alembic_version` trong schema `app` (`version_table_schema="app"`)
  vì schema `public` đã bị khóa quyền trong `infra/postgres/01-init-roles.sh`.
- Hỗ trợ chạy xem trước SQL ở chế độ offline (`alembic upgrade head --sql`) ngay cả khi chưa có `.env`.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import create_engine, pool

# Schema chứa bảng `alembic_version` (migrator là OWNER của `app`, còn `public` đã bị REVOKE)
ALEMBIC_VERSION_SCHEMA = "app"

# URL giả không chứa mật khẩu, chỉ dùng cho chế độ offline (`--sql`) khi chưa tạo file `.env`
OFFLINE_FALLBACK_URL = "postgresql+psycopg2://migrator@localhost:5432/agentic_bi"

# Đối tượng cấu hình đọc từ `alembic.ini`
config = context.config

# Khởi tạo logger theo cấu hình trong `alembic.ini`
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Để None khi viết migration thủ công; có thể gán `metadata` từ `src.database.tables` nếu bật autogenerate
target_metadata = None


def _normalize_sync_database_url(database_url: str) -> str:
    """Chuyển chuỗi kết nối sang chuẩn đồng bộ `postgresql+psycopg2://` cho Alembic CLI."""
    cleaned = database_url.strip()
    if not cleaned:
        raise ValueError("Chuỗi kết nối DATABASE_URL_MIGRATOR không được để trống.")
    if cleaned.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg2://" + cleaned[len("postgresql+asyncpg://") :]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg2://" + cleaned[len("postgresql://") :]
    return cleaned


def _get_database_url(*, allow_offline_fallback: bool) -> str:
    """Đọc `DATABASE_URL_MIGRATOR` từ biến môi trường / `.env` và chuẩn hóa driver."""
    load_dotenv()
    raw_url = os.environ.get("DATABASE_URL_MIGRATOR", "").strip()
    if raw_url:
        return _normalize_sync_database_url(raw_url)
    if allow_offline_fallback:
        return OFFLINE_FALLBACK_URL
    raise RuntimeError(
        "Thiếu biến môi trường DATABASE_URL_MIGRATOR. "
        "Hãy tạo file `.env` từ `.env.example` hoặc export biến này trước khi chạy migration."
    )


def run_migrations_offline() -> None:
    """Chạy migration ở chế độ offline (`--sql`): chỉ xuất DDL SQL ra stdout, không cần kết nối DB."""
    url = _get_database_url(allow_offline_fallback=True)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
        version_table_schema=ALEMBIC_VERSION_SCHEMA,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Chạy migration ở chế độ online: kết nối trực tiếp tới PostgreSQL bằng role `migrator`."""
    url = _get_database_url(allow_offline_fallback=False)
    # Dùng `create_engine` trực tiếp để tránh lỗi nội suy ký tự `%` của configparser khi mật khẩu có URL-encode
    connectable = create_engine(url, poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_schemas=True,
            version_table_schema=ALEMBIC_VERSION_SCHEMA,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
