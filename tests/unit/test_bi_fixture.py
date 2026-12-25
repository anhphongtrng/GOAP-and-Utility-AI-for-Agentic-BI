"""Unit tests validating the hand-calculated BI sample fixture.

Verifies referential integrity across all 4 RPG tables, all 5 Measures,
5 Dimensions, 4 KPIs, zero-denominator handling, and anti-fanout JOIN behavior.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

import pytest

from tests.fixtures.bi_sample import (
    EXPECTED_NOV_2025,
    EXPECTED_NOV_2025_BY_DATE,
    EXPECTED_NOV_2025_BY_ITEM_CATEGORY,
    EXPECTED_NOV_2025_BY_PLAYER_GROUP,
    EXPECTED_REVENUE_GROWTH,
    SAMPLE_ITEMS,
    SAMPLE_PLAYERS,
    SAMPLE_SESSIONS,
    SAMPLE_TRANSACTIONS,
)

pytestmark = pytest.mark.unit

PLAYERS_BY_ID = {p["player_id"]: p for p in SAMPLE_PLAYERS}
ITEMS_BY_ID = {i["item_id"]: i for i in SAMPLE_ITEMS}


def _safe_div(numerator: float, denominator: float) -> float | None:
    """Divide numerator by denominator, returning None when denominator is zero."""
    if denominator == 0:
        return None
    return numerator / denominator


def _revenue_growth(current_revenue: float, prior_revenue: float | None) -> float | None:
    """Compute revenue growth ratio, returning None if prior period is missing or zero."""
    if prior_revenue is None or prior_revenue == 0:
        return None
    return (current_revenue - prior_revenue) / prior_revenue


def _aggregate_transactions(
    *,
    month: str | None = None,
    date: str | None = None,
    item_category: str | None = None,
    player_group: str | None = None,
    player_level: int | None = None,
) -> tuple[float, int, int]:
    """Aggregate SUCCESS-only revenue, distinct buyers, and tx count."""
    successful = [
        tx
        for tx in SAMPLE_TRANSACTIONS
        if tx["status"] == "SUCCESS"
        and (month is None or tx["month"] == month)
        and (date is None or tx["tx_date"] == date)
        and (item_category is None or ITEMS_BY_ID[tx["item_id"]]["item_category"] == item_category)
        and (player_group is None or PLAYERS_BY_ID[tx["player_id"]]["player_group"] == player_group)
        and (player_level is None or PLAYERS_BY_ID[tx["player_id"]]["player_level"] == player_level)
    ]
    total_revenue = float(sum(tx["total_amount"] for tx in successful))
    buyer_count = len({tx["player_id"] for tx in successful})
    transaction_count = len(successful)
    return total_revenue, buyer_count, transaction_count


def _aggregate_sessions(
    *,
    month: str | None = None,
    date: str | None = None,
    player_group: str | None = None,
    player_level: int | None = None,
) -> tuple[float, int]:
    """Aggregate total playtime (seconds) and session count."""
    matched = [
        s
        for s in SAMPLE_SESSIONS
        if (month is None or s["month"] == month)
        and (date is None or s["session_date"] == date)
        and (player_group is None or PLAYERS_BY_ID[s["player_id"]]["player_group"] == player_group)
        and (player_level is None or PLAYERS_BY_ID[s["player_id"]]["player_level"] == player_level)
    ]
    total_playtime = float(sum(s["duration_seconds"] for s in matched))
    session_count = len(matched)
    return total_playtime, session_count


def _parse_utc(ts: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp ending in 'Z'."""
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC)


def test_fixture_referential_integrity() -> None:
    """Every row must satisfy FK, CHECK, temporal, and pricing invariants from database-schema.md."""
    for player in SAMPLE_PLAYERS:
        assert player["player_group"] in {"whale", "casual", "new"}
        assert player["player_level"] >= 1
        _parse_utc(player["created_at"])

    for item in SAMPLE_ITEMS:
        assert item["item_name"].strip() != ""
        assert item["item_category"].strip() != ""
        assert item["price"] > 0

    for tx in SAMPLE_TRANSACTIONS:
        assert tx["player_id"] in PLAYERS_BY_ID
        assert tx["item_id"] in ITEMS_BY_ID
        assert tx["tx_date"].startswith(tx["month"])
        tx_ts = _parse_utc(tx["created_at"])
        player_ts = _parse_utc(PLAYERS_BY_ID[tx["player_id"]]["created_at"])
        assert tx_ts.date().isoformat() == tx["tx_date"]
        assert tx_ts >= player_ts
        assert tx["quantity"] > 0
        expected_amount = tx["quantity"] * ITEMS_BY_ID[tx["item_id"]]["price"]
        assert tx["total_amount"] == pytest.approx(expected_amount)

    daily_playtime: dict[tuple[str, str], int] = defaultdict(int)
    for session in SAMPLE_SESSIONS:
        assert session["player_id"] in PLAYERS_BY_ID
        assert session["session_date"].startswith(session["month"])
        session_ts = _parse_utc(session["started_at"])
        player_ts = _parse_utc(PLAYERS_BY_ID[session["player_id"]]["created_at"])
        assert session_ts.date().isoformat() == session["session_date"]
        assert session_ts >= player_ts
        assert 0 < session["duration_seconds"] <= 86400
        daily_playtime[(session["player_id"], session["session_date"])] += session["duration_seconds"]

    assert all(total <= 86400 for total in daily_playtime.values())


def test_fixture_contains_success_and_failed_transactions() -> None:
    statuses = {tx["status"] for tx in SAMPLE_TRANSACTIONS}
    assert statuses == {"SUCCESS", "FAILED"}


def test_fixture_prior_period_has_zero_revenue_and_zero_sessions() -> None:
    oct_revenue, oct_buyers, oct_txs = _aggregate_transactions(month="2025-10")
    oct_playtime, oct_sessions = _aggregate_sessions(month="2025-10")

    assert oct_revenue == 0.0
    assert oct_buyers == 0
    assert oct_txs == 0
    assert oct_playtime == 0.0
    assert oct_sessions == 0
    assert _safe_div(oct_revenue, oct_buyers) is None
    assert _safe_div(oct_revenue, oct_txs) is None
    assert _safe_div(oct_playtime, oct_sessions) is None


def test_fixture_nov_2025_matches_hand_calculated_metrics() -> None:
    total_revenue, buyer_count, tx_count = _aggregate_transactions(month="2025-11")
    total_playtime, session_count = _aggregate_sessions(month="2025-11")

    assert total_revenue == pytest.approx(EXPECTED_NOV_2025["total_revenue"])
    assert buyer_count == EXPECTED_NOV_2025["buyer_count"]
    assert tx_count == EXPECTED_NOV_2025["transaction_count"]
    assert _safe_div(total_revenue, buyer_count) == pytest.approx(EXPECTED_NOV_2025["revenue_per_buyer"])
    assert _safe_div(total_revenue, tx_count) == pytest.approx(EXPECTED_NOV_2025["average_transaction_value"])
    assert total_playtime == pytest.approx(EXPECTED_NOV_2025["total_playtime"])
    assert session_count == EXPECTED_NOV_2025["session_count"]
    assert _safe_div(total_playtime, session_count) == pytest.approx(EXPECTED_NOV_2025["average_session_duration"])


def test_fixture_nov_2025_by_item_category() -> None:
    for category, expected in EXPECTED_NOV_2025_BY_ITEM_CATEGORY.items():
        revenue, buyers, txs = _aggregate_transactions(month="2025-11", item_category=category)
        assert revenue == pytest.approx(expected["total_revenue"])
        assert buyers == expected["buyer_count"]
        assert txs == expected["transaction_count"]


def test_fixture_nov_2025_by_player_group_and_level() -> None:
    for group, expected in EXPECTED_NOV_2025_BY_PLAYER_GROUP.items():
        level = int(expected["player_level"])  # type: ignore[arg-type]
        revenue, buyers, txs = _aggregate_transactions(month="2025-11", player_group=group)
        playtime, sessions = _aggregate_sessions(month="2025-11", player_group=group)

        # Filtering by player_level yields the same slice for this mini fixture
        assert _aggregate_transactions(month="2025-11", player_level=level) == (revenue, buyers, txs)
        assert _aggregate_sessions(month="2025-11", player_level=level) == (playtime, sessions)

        assert revenue == pytest.approx(expected["total_revenue"])
        assert buyers == expected["buyer_count"]
        assert txs == expected["transaction_count"]
        assert _safe_div(revenue, buyers) == (
            pytest.approx(expected["revenue_per_buyer"]) if expected["revenue_per_buyer"] is not None else None
        )
        assert _safe_div(revenue, txs) == (
            pytest.approx(expected["average_transaction_value"])
            if expected["average_transaction_value"] is not None
            else None
        )
        assert playtime == pytest.approx(expected["total_playtime"])
        assert sessions == expected["session_count"]
        assert _safe_div(playtime, sessions) == pytest.approx(expected["average_session_duration"])


def test_fixture_nov_2025_by_date() -> None:
    for date_str, expected in EXPECTED_NOV_2025_BY_DATE.items():
        revenue, _, txs = _aggregate_transactions(date=date_str)
        playtime, sessions = _aggregate_sessions(date=date_str)
        assert revenue == pytest.approx(expected["total_revenue"])
        assert txs == expected["transaction_count"]
        assert playtime == pytest.approx(expected["total_playtime"])
        assert sessions == expected["session_count"]


def test_fixture_revenue_growth_and_undefined_cases() -> None:
    oct_revenue, _, _ = _aggregate_transactions(month="2025-10")
    nov_revenue, _, _ = _aggregate_transactions(month="2025-11")
    dec_revenue, _, _ = _aggregate_transactions(month="2025-12")

    assert _revenue_growth(dec_revenue, nov_revenue) == pytest.approx(EXPECTED_REVENUE_GROWTH["2025-12_vs_2025-11"])
    assert _revenue_growth(nov_revenue, oct_revenue) is None
    assert _revenue_growth(oct_revenue, None) is None

    for category in ("Armor", "Weapon", "Consumable"):
        nov_cat, _, _ = _aggregate_transactions(month="2025-11", item_category=category)
        dec_cat, _, _ = _aggregate_transactions(month="2025-12", item_category=category)
        expected_growth = EXPECTED_REVENUE_GROWTH[f"{category}_2025-12_vs_2025-11"]
        assert _revenue_growth(dec_cat, nov_cat) == pytest.approx(expected_growth)


def test_fixture_exposes_fanout_join_double_counting_trap() -> None:
    """Verify naive transactions JOIN sessions inflates revenue and playtime in 2025-11."""
    true_revenue, _, _ = _aggregate_transactions(month="2025-11")
    true_playtime, _ = _aggregate_sessions(month="2025-11")

    # Simulate naive SQL: SELECT SUM(t.total_amount), SUM(s.duration_seconds)
    # FROM transactions t JOIN sessions s ON t.player_id = s.player_id AND t.month = s.month
    # WHERE t.status = 'SUCCESS' AND t.month = '2025-11'
    naive_joined_rows = [
        (tx, s)
        for tx in SAMPLE_TRANSACTIONS
        for s in SAMPLE_SESSIONS
        if tx["status"] == "SUCCESS"
        and tx["month"] == "2025-11"
        and s["month"] == "2025-11"
        and tx["player_id"] == s["player_id"]
    ]
    naive_revenue = float(sum(tx["total_amount"] for tx, _ in naive_joined_rows))
    naive_playtime = float(sum(s["duration_seconds"] for _, s in naive_joined_rows))

    # p1 has 2 SUCCESS tx x 2 sessions = 4 rows -> revenue inflated by +300, playtime inflated & p3 dropped
    assert len(naive_joined_rows) == 5
    assert naive_revenue == pytest.approx(900.0)
    assert naive_revenue != pytest.approx(true_revenue)
    assert naive_playtime == pytest.approx(9600.0)
    assert naive_playtime != pytest.approx(true_playtime)
