"""Unit test cho Synthetic RPG Data Generator (`src/database/seed.py`).

Kiểm chứng trên RAM (không cần PostgreSQL):
- Profile `mini` khớp 100% số dòng và giá trị với `tests/fixtures/bi_sample.py`.
- Profile `dev` tái lập tất định theo `seed=42` và thỏa toàn bộ bất biến DB/BI + kịch bản G5/G7.
- Từ chối profile không hợp lệ và chuẩn hóa DSN cho `psycopg2`.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.database.seed import (
    _normalize_psycopg2_dsn,
    generate_dataset,
    verify_and_summarize,
)
from tests.fixtures.bi_sample import (
    SAMPLE_ITEMS,
    SAMPLE_PLAYERS,
    SAMPLE_SESSIONS,
    SAMPLE_TRANSACTIONS,
)

pytestmark = pytest.mark.unit


def test_mini_profile_matches_bi_sample_fixture_exactly() -> None:
    """Profile `mini` trả chính xác tập dữ liệu tính tay từ `bi_sample.py`."""
    dataset = generate_dataset("mini", seed=42)
    stats = verify_and_summarize(dataset)

    assert stats.player_count == len(SAMPLE_PLAYERS) == 3
    assert stats.item_count == len(SAMPLE_ITEMS) == 4
    assert stats.transaction_count == len(SAMPLE_TRANSACTIONS) == 7
    assert stats.session_count == len(SAMPLE_SESSIONS) == 4
    assert dataset.players == SAMPLE_PLAYERS
    assert dataset.sessions == SAMPLE_SESSIONS
    assert all(isinstance(item["price"], Decimal) for item in dataset.items)
    assert all(isinstance(tx["total_amount"], Decimal) for tx in dataset.transactions)


def test_dev_profile_is_deterministic_and_satisfies_g5_g7_invariants() -> None:
    """Hai lần sinh `dev` cùng `seed=42` cho kết quả giống hệt nhau và đạt đủ chỉ số G5/G7."""
    ds1 = generate_dataset("dev", seed=42)
    ds2 = generate_dataset("dev", seed=42)

    assert ds1 == ds2

    stats = verify_and_summarize(ds1)
    assert stats.player_count == 500
    assert stats.item_count == 50
    assert stats.transaction_count == 5_000
    assert stats.session_count == 10_000
    assert stats.mount_july_revenue == Decimal("0.00")
    assert stats.whale_revenue_share >= 0.45
    assert 0.08 <= stats.failed_tx_ratio <= 0.10
    assert stats.nov_vs_oct_revenue_change is not None and -0.28 <= stats.nov_vs_oct_revenue_change <= -0.17
    assert stats.weapon_nov_vs_oct_change is not None and -0.53 <= stats.weapon_nov_vs_oct_change <= -0.37
    assert stats.whale_nov_buyers < stats.whale_oct_buyers
    assert stats.weapon_and_whale_drop_share is not None and stats.weapon_and_whale_drop_share > 0.80
    assert stats.max_daily_playtime_seconds <= 86400


def test_invalid_profile_and_dsn_normalization() -> None:
    """Từ chối profile lạ và chuẩn hóa đúng DSN cho `psycopg2`."""
    with pytest.raises(ValueError):
        generate_dataset("unknown_profile")  # type: ignore[arg-type]

    assert (
        _normalize_psycopg2_dsn("postgresql+asyncpg://migrator:pw@localhost:5432/agentic_bi")
        == "postgresql://migrator:pw@localhost:5432/agentic_bi"
    )
    assert (
        _normalize_psycopg2_dsn("postgresql+psycopg2://migrator:pw@localhost:5432/agentic_bi")
        == "postgresql://migrator:pw@localhost:5432/agentic_bi"
    )
    with pytest.raises(ValueError):
        _normalize_psycopg2_dsn("")
