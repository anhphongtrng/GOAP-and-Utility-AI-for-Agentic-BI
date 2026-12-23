"""Unit tests validating the hand-calculated BI sample fixture."""

from __future__ import annotations

import pytest

from tests.fixtures.bi_sample import (
    EXPECTED_NOV_2025,
    SAMPLE_SESSIONS,
    SAMPLE_TRANSACTIONS,
)

pytestmark = pytest.mark.unit


def _aggregate_month_transactions(month: str) -> tuple[float, int, int]:
    """Aggregate SUCCESS-only revenue, distinct buyers, and tx count for a month."""
    successful = [tx for tx in SAMPLE_TRANSACTIONS if tx["month"] == month and tx["status"] == "SUCCESS"]
    total_revenue = float(sum(tx["total_amount"] for tx in successful))
    buyer_count = len({tx["player_id"] for tx in successful})
    transaction_count = len(successful)
    return total_revenue, buyer_count, transaction_count


def test_fixture_contains_success_and_failed_transactions() -> None:
    statuses = {tx["status"] for tx in SAMPLE_TRANSACTIONS}
    assert statuses == {"SUCCESS", "FAILED"}


def test_fixture_prior_period_has_zero_revenue() -> None:
    oct_revenue, oct_buyers, oct_txs = _aggregate_month_transactions("2025-10")
    assert oct_revenue == 0.0
    assert oct_buyers == 0
    assert oct_txs == 0


def test_fixture_nov_2025_matches_hand_calculated_metrics() -> None:
    total_revenue, buyer_count, tx_count = _aggregate_month_transactions("2025-11")
    total_playtime = float(sum(s["duration_seconds"] for s in SAMPLE_SESSIONS))
    session_count = len(SAMPLE_SESSIONS)

    assert total_revenue == pytest.approx(EXPECTED_NOV_2025["total_revenue"])
    assert buyer_count == EXPECTED_NOV_2025["buyer_count"]
    assert tx_count == EXPECTED_NOV_2025["transaction_count"]
    assert total_revenue / buyer_count == pytest.approx(EXPECTED_NOV_2025["revenue_per_buyer"])
    assert total_revenue / tx_count == pytest.approx(EXPECTED_NOV_2025["average_transaction_value"])
    assert total_playtime == pytest.approx(EXPECTED_NOV_2025["total_playtime"])
    assert session_count == EXPECTED_NOV_2025["session_count"]
    assert total_playtime / session_count == pytest.approx(EXPECTED_NOV_2025["average_session_duration"])


def test_fixture_dec_vs_nov_revenue_growth_is_25_percent() -> None:
    nov_revenue, _, _ = _aggregate_month_transactions("2025-11")
    dec_revenue, _, _ = _aggregate_month_transactions("2025-12")
    assert (dec_revenue - nov_revenue) / nov_revenue == pytest.approx(0.25)
