#!/bin/bash
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    -- 1. Tạo 3 role theo docs/specs/data-layer/database-schema.md
    CREATE ROLE migrator WITH LOGIN PASSWORD '${MIGRATOR_PASSWORD}';
    CREATE ROLE bi_readonly WITH LOGIN PASSWORD '${BI_READONLY_PASSWORD}';
    CREATE ROLE app_readwrite WITH LOGIN PASSWORD '${APP_READWRITE_PASSWORD}';

    -- 2. Khóa schema public, tạo 2 schema rpg và app do migrator sở hữu
    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    CREATE SCHEMA IF NOT EXISTS rpg AUTHORIZATION migrator;
    CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION migrator;

    -- 3. Cấp quyền tối thiểu cho bi_readonly (chỉ SELECT trên rpg.*, timeout 5s, read-only)
    GRANT USAGE ON SCHEMA rpg TO bi_readonly;
    GRANT SELECT ON ALL TABLES IN SCHEMA rpg TO bi_readonly;
    ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA rpg
        GRANT SELECT ON TABLES TO bi_readonly;
    ALTER ROLE bi_readonly SET default_transaction_read_only = on;
    ALTER ROLE bi_readonly SET statement_timeout = '5s';

    -- 4. Cấp quyền đọc/ghi dữ liệu hệ thống cho app_readwrite (chỉ trên app.*, không DDL)
    GRANT USAGE ON SCHEMA app TO app_readwrite;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO app_readwrite;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO app_readwrite;
    ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA app
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_readwrite;
    ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA app
        GRANT USAGE, SELECT ON SEQUENCES TO app_readwrite;
EOSQL
