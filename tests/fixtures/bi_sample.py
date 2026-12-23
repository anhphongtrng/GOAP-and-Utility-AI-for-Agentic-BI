"""Hand-calculated mini RPG dataset fixture for BI unit tests.

Covers:
- Both SUCCESS and FAILED transactions (revenue only counts SUCCESS).
- Multiple periods, including a prior period (2025-10) with zero revenue.
- Non-buying player (p3) and repeat buyer (p1).
"""

from __future__ import annotations

from typing import Any

SAMPLE_TRANSACTIONS: list[dict[str, Any]] = [
    # 2025-10: only a FAILED transaction -> SUCCESS revenue = 0
    {
        "transaction_id": "tx-001",
        "player_id": "p1",
        "item_id": "item-sword",
        "month": "2025-10",
        "quantity": 1,
        "total_amount": 500.0,
        "status": "FAILED",
    },
    # 2025-11: 3 SUCCESS (p1 x2, p2 x1) + 1 FAILED -> revenue = 100 + 200 + 300 = 600
    {
        "transaction_id": "tx-002",
        "player_id": "p1",
        "item_id": "item-potion",
        "month": "2025-11",
        "quantity": 2,
        "total_amount": 100.0,
        "status": "SUCCESS",
    },
    {
        "transaction_id": "tx-003",
        "player_id": "p1",
        "item_id": "item-shield",
        "month": "2025-11",
        "quantity": 1,
        "total_amount": 200.0,
        "status": "SUCCESS",
    },
    {
        "transaction_id": "tx-004",
        "player_id": "p2",
        "item_id": "item-sword",
        "month": "2025-11",
        "quantity": 1,
        "total_amount": 300.0,
        "status": "SUCCESS",
    },
    {
        "transaction_id": "tx-005",
        "player_id": "p3",
        "item_id": "item-armor",
        "month": "2025-11",
        "quantity": 1,
        "total_amount": 999.0,
        "status": "FAILED",
    },
    # 2025-12: 2 SUCCESS -> revenue = 450 + 300 = 750 (growth vs Nov = +25%)
    {
        "transaction_id": "tx-006",
        "player_id": "p1",
        "item_id": "item-armor",
        "month": "2025-12",
        "quantity": 1,
        "total_amount": 450.0,
        "status": "SUCCESS",
    },
    {
        "transaction_id": "tx-007",
        "player_id": "p2",
        "item_id": "item-sword",
        "month": "2025-12",
        "quantity": 1,
        "total_amount": 300.0,
        "status": "SUCCESS",
    },
]

SAMPLE_SESSIONS: list[dict[str, Any]] = [
    {"session_id": "s-001", "player_id": "p1", "month": "2025-11", "duration_seconds": 1800},
    {"session_id": "s-002", "player_id": "p2", "month": "2025-11", "duration_seconds": 3600},
    {"session_id": "s-003", "player_id": "p3", "month": "2025-11", "duration_seconds": 900},
]

# Hand-calculated expected metrics for 2025-11:
# - total_revenue = 100 + 200 + 300 = 600.0 (tx-005 FAILED excluded)
# - buyer_count = 2 (p1, p2)
# - transaction_count = 3 (tx-002, tx-003, tx-004)
# - revenue_per_buyer = 600.0 / 2 = 300.0
# - average_transaction_value = 600.0 / 3 = 200.0
# - total_playtime = 1800 + 3600 + 900 = 6300
# - session_count = 3
# - average_session_duration = 6300 / 3 = 2100.0
# - revenue_growth (2025-12 vs 2025-11) = (750 - 600) / 600 = 0.25
EXPECTED_NOV_2025 = {
    "total_revenue": 600.0,
    "buyer_count": 2,
    "transaction_count": 3,
    "revenue_per_buyer": 300.0,
    "average_transaction_value": 200.0,
    "total_playtime": 6300.0,
    "session_count": 3,
    "average_session_duration": 2100.0,
}
