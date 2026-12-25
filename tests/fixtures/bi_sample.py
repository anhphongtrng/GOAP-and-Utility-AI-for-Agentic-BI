"""Hand-calculated mini RPG dataset fixture for BI unit and integration tests.

Covers all 4 RPG tables (`players`, `items`, `transactions`, `sessions`),
5 Measures, 5 Dimensions, and 4 KPIs, plus key BI edge cases:
- Both SUCCESS and FAILED transactions (revenue & buyer metrics only count SUCCESS).
- Multiple periods, including a prior period (`2025-10`) with zero revenue and zero sessions.
- Non-buying player (`p3`, group `new`) and repeat buyer (`p1`, group `whale`).
- Zero-denominator KPIs (`revenue_per_buyer`, `average_transaction_value`,
  `average_session_duration`, `revenue_growth`).
- Fan-out JOIN double-counting trap (`p1` has 2 SUCCESS transactions and 2 sessions in `2025-11`).
"""

from __future__ import annotations

from typing import Any

SAMPLE_PLAYERS: list[dict[str, Any]] = [
    {"player_id": "p1", "player_group": "whale", "player_level": 50, "created_at": "2025-07-01T00:00:00Z"},
    {"player_id": "p2", "player_group": "casual", "player_level": 25, "created_at": "2025-08-15T00:00:00Z"},
    {"player_id": "p3", "player_group": "new", "player_level": 5, "created_at": "2025-11-01T00:00:00Z"},
]

SAMPLE_ITEMS: list[dict[str, Any]] = [
    {"item_id": "item-sword", "item_name": "Dragon Sword", "item_category": "Weapon", "price": 300.0},
    {"item_id": "item-potion", "item_name": "Health Potion", "item_category": "Consumable", "price": 50.0},
    {"item_id": "item-shield", "item_name": "Iron Shield", "item_category": "Armor", "price": 200.0},
    {"item_id": "item-armor", "item_name": "Knight Armor", "item_category": "Armor", "price": 450.0},
]

SAMPLE_TRANSACTIONS: list[dict[str, Any]] = [
    # 2025-10: only a FAILED transaction -> SUCCESS revenue = 0
    {
        "transaction_id": "tx-001",
        "player_id": "p1",
        "item_id": "item-sword",
        "tx_date": "2025-10-15",
        "month": "2025-10",
        "quantity": 1,
        "total_amount": 300.0,
        "status": "FAILED",
        "created_at": "2025-10-15T10:00:00Z",
    },
    # 2025-11: 3 SUCCESS (p1 x2, p2 x1) + 1 FAILED (p3) -> revenue = 100 + 200 + 300 = 600
    {
        "transaction_id": "tx-002",
        "player_id": "p1",
        "item_id": "item-potion",
        "tx_date": "2025-11-05",
        "month": "2025-11",
        "quantity": 2,
        "total_amount": 100.0,
        "status": "SUCCESS",
        "created_at": "2025-11-05T14:30:00Z",
    },
    {
        "transaction_id": "tx-003",
        "player_id": "p1",
        "item_id": "item-shield",
        "tx_date": "2025-11-12",
        "month": "2025-11",
        "quantity": 1,
        "total_amount": 200.0,
        "status": "SUCCESS",
        "created_at": "2025-11-12T09:15:00Z",
    },
    {
        "transaction_id": "tx-004",
        "player_id": "p2",
        "item_id": "item-sword",
        "tx_date": "2025-11-12",
        "month": "2025-11",
        "quantity": 1,
        "total_amount": 300.0,
        "status": "SUCCESS",
        "created_at": "2025-11-12T18:45:00Z",
    },
    {
        "transaction_id": "tx-005",
        "player_id": "p3",
        "item_id": "item-armor",
        "tx_date": "2025-11-15",
        "month": "2025-11",
        "quantity": 1,
        "total_amount": 450.0,
        "status": "FAILED",
        "created_at": "2025-11-15T11:20:00Z",
    },
    # 2025-12: 2 SUCCESS -> revenue = 450 + 300 = 750 (growth vs Nov = +25%)
    {
        "transaction_id": "tx-006",
        "player_id": "p1",
        "item_id": "item-armor",
        "tx_date": "2025-12-03",
        "month": "2025-12",
        "quantity": 1,
        "total_amount": 450.0,
        "status": "SUCCESS",
        "created_at": "2025-12-03T16:00:00Z",
    },
    {
        "transaction_id": "tx-007",
        "player_id": "p2",
        "item_id": "item-sword",
        "tx_date": "2025-12-10",
        "month": "2025-12",
        "quantity": 1,
        "total_amount": 300.0,
        "status": "SUCCESS",
        "created_at": "2025-12-10T20:10:00Z",
    },
]

SAMPLE_SESSIONS: list[dict[str, Any]] = [
    # 2025-11: p1 has 2 sessions (creates 2x2 fan-out trap if naively joined with transactions)
    {
        "session_id": "s-001",
        "player_id": "p1",
        "session_date": "2025-11-05",
        "month": "2025-11",
        "duration_seconds": 1800,
        "started_at": "2025-11-05T14:00:00Z",
    },
    {
        "session_id": "s-002",
        "player_id": "p2",
        "session_date": "2025-11-12",
        "month": "2025-11",
        "duration_seconds": 3600,
        "started_at": "2025-11-12T18:00:00Z",
    },
    {
        "session_id": "s-003",
        "player_id": "p3",
        "session_date": "2025-11-15",
        "month": "2025-11",
        "duration_seconds": 900,
        "started_at": "2025-11-15T11:00:00Z",
    },
    {
        "session_id": "s-004",
        "player_id": "p1",
        "session_date": "2025-11-20",
        "month": "2025-11",
        "duration_seconds": 1200,
        "started_at": "2025-11-20T19:30:00Z",
    },
]

# Hand-calculated expected overall metrics for 2025-11:
# - total_revenue = 100 + 200 + 300 = 600.0 (tx-005 FAILED excluded)
# - buyer_count = 2 (p1, p2)
# - transaction_count = 3 (tx-002, tx-003, tx-004)
# - revenue_per_buyer = 600.0 / 2 = 300.0
# - average_transaction_value = 600.0 / 3 = 200.0
# - total_playtime = 1800 + 3600 + 900 + 1200 = 7500.0
# - session_count = 4
# - average_session_duration = 7500.0 / 4 = 1875.0
EXPECTED_NOV_2025: dict[str, float | int] = {
    "total_revenue": 600.0,
    "buyer_count": 2,
    "transaction_count": 3,
    "revenue_per_buyer": 300.0,
    "average_transaction_value": 200.0,
    "total_playtime": 7500.0,
    "session_count": 4,
    "average_session_duration": 1875.0,
}

# Hand-calculated expected 2025-11 transaction metrics grouped by `item_category`
EXPECTED_NOV_2025_BY_ITEM_CATEGORY: dict[str, dict[str, float | int]] = {
    "Weapon": {"total_revenue": 300.0, "buyer_count": 1, "transaction_count": 1},
    "Armor": {"total_revenue": 200.0, "buyer_count": 1, "transaction_count": 1},
    "Consumable": {"total_revenue": 100.0, "buyer_count": 1, "transaction_count": 1},
}

# Hand-calculated expected 2025-11 metrics grouped by `player_group` (and corresponding `player_level`)
EXPECTED_NOV_2025_BY_PLAYER_GROUP: dict[str, dict[str, float | int | None]] = {
    "whale": {
        "player_level": 50,
        "total_revenue": 300.0,
        "buyer_count": 1,
        "transaction_count": 2,
        "revenue_per_buyer": 300.0,
        "average_transaction_value": 150.0,
        "total_playtime": 3000.0,
        "session_count": 2,
        "average_session_duration": 1500.0,
    },
    "casual": {
        "player_level": 25,
        "total_revenue": 300.0,
        "buyer_count": 1,
        "transaction_count": 1,
        "revenue_per_buyer": 300.0,
        "average_transaction_value": 300.0,
        "total_playtime": 3600.0,
        "session_count": 1,
        "average_session_duration": 3600.0,
    },
    "new": {
        "player_level": 5,
        "total_revenue": 0.0,
        "buyer_count": 0,
        "transaction_count": 0,
        "revenue_per_buyer": None,
        "average_transaction_value": None,
        "total_playtime": 900.0,
        "session_count": 1,
        "average_session_duration": 900.0,
    },
}

# Hand-calculated expected 2025-11 metrics grouped by `date`
EXPECTED_NOV_2025_BY_DATE: dict[str, dict[str, float | int]] = {
    "2025-11-05": {"total_revenue": 100.0, "transaction_count": 1, "total_playtime": 1800.0, "session_count": 1},
    "2025-11-12": {"total_revenue": 500.0, "transaction_count": 2, "total_playtime": 3600.0, "session_count": 1},
    "2025-11-15": {"total_revenue": 0.0, "transaction_count": 0, "total_playtime": 900.0, "session_count": 1},
    "2025-11-20": {"total_revenue": 0.0, "transaction_count": 0, "total_playtime": 1200.0, "session_count": 1},
}

# Hand-calculated expected revenue growth ratios (`None` means undefined due to 0 or missing prior period)
EXPECTED_REVENUE_GROWTH: dict[str, float | None] = {
    "2025-12_vs_2025-11": 0.25,
    "2025-11_vs_2025-10": None,
    "2025-10_vs_2025-09": None,
    "Armor_2025-12_vs_2025-11": 1.25,
    "Weapon_2025-12_vs_2025-11": 0.0,
    "Consumable_2025-12_vs_2025-11": -1.0,
}
