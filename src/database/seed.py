"""Bộ sinh dữ liệu giả lập game RPG (Synthetic RPG Data Generator) theo seed cố định.

Sinh và nạp dữ liệu tái lập cho 4 bảng trong schema `rpg` (`players`, `items`, `transactions`,
`sessions`) khớp 100% ràng buộc PostgreSQL trong `docs/specs/data-layer/database-schema.md` và
phân phối / kịch bản Evaluation trong `docs/specs/quality/benchmark-plan.md`:
- 3 profile: `mini` (khớp 100% `tests/fixtures/bi_sample.py`), `dev` (500/50/5k/10k) và
  `benchmark` (10k/150/100k/200k).
- Hỗ trợ `--dry-run` để sinh trên RAM và kiểm chứng toàn bộ bất biến thống kê mà chưa cần DB.
- Nạp hàng loạt siêu nhanh vào PostgreSQL bằng `COPY ... FROM STDIN WITH (FORMAT CSV)` dưới
  quyền role `migrator` (`DATABASE_URL_MIGRATOR`).
"""

from __future__ import annotations

import argparse
import bisect
import calendar
import csv
import io
import math
import os
import random
import time
from collections import defaultdict  # kieu tu dien, tranh loi KeyError khi gap key chua ton tai
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import psycopg2  # type: ignore[import-untyped]
from dotenv import load_dotenv

from tests.fixtures.bi_sample import (
    SAMPLE_ITEMS,
    SAMPLE_PLAYERS,
    SAMPLE_SESSIONS,
    SAMPLE_TRANSACTIONS,
)

ProfileName = Literal["mini", "dev", "benchmark"]

# Khoảng thời gian 6 tháng chuẩn cho profile `dev` và `benchmark` (tháng 2025-06 cố ý để rỗng)
DATA_MONTHS: tuple[tuple[int, int], ...] = (
    (2025, 7),
    (2025, 8),
    (2025, 9),
    (2025, 10),
    (2025, 11),
    (2025, 12),
)

# 5 nhóm vật phẩm chuẩn cùng khung giá (đơn vị tiền game)
ITEM_CATEGORIES: tuple[str, ...] = ("Weapon", "Armor", "Consumable", "Cosmetic", "Mount")
CATEGORY_PRICE_RANGES: dict[str, tuple[int, int]] = {
    "Weapon": (600, 1800),
    "Mount": (800, 2000),
    "Armor": (250, 750),
    "Cosmetic": (150, 500),
    "Consumable": (50, 180),
}

# Tỷ lệ phân nhóm người chơi chuẩn (`5%` whale, `35%` casual, `60%` new)
PLAYER_GROUP_RATIOS: dict[str, float] = {
    "whale": 0.05,
    "casual": 0.35,
    "new": 0.60,
}

# Giới hạn thời lượng phiên chơi theo `database-schema.md` mục 3.5
MIN_SESSION_SECONDS = 300  # 5 phút
MAX_SESSION_SECONDS = 14400  # 4 giờ
MAX_DAILY_PLAYTIME_SECONDS = 86400  # 24 giờ / người chơi / ngày

# Tỷ lệ giao dịch thất bại nền (cộng thêm toàn bộ Mount tháng 2025-07 để tổng nằm gọn trong 8%–10%)
BASE_FAILED_RATE = 0.080

# Hệ số trọng số ngày cuối tuần (Thứ 7 & Chủ nhật cao hơn ngày thường)
WEEKEND_WEIGHT = 1.4


@dataclass(frozen=True)
class DatasetProfile:
    """Cấu hình quy mô 4 bảng cho một profile sinh dữ liệu."""

    name: ProfileName
    players: int
    items: int
    transactions: int
    sessions: int


PROFILES: dict[ProfileName, DatasetProfile] = {
    "mini": DatasetProfile(name="mini", players=3, items=4, transactions=7, sessions=4),
    "dev": DatasetProfile(name="dev", players=500, items=50, transactions=5_000, sessions=10_000),
    "benchmark": DatasetProfile(
        name="benchmark",
        players=10_000,
        items=150,
        transactions=100_000,
        sessions=200_000,
    ),
}


@dataclass(frozen=True)
class _PlayerMeta:
    """Thông tin nội bộ của từng người chơi phục vụ sinh giao dịch & phiên chơi nhất quán."""

    player_id: str
    player_group: str
    player_level: int
    created_at: datetime
    activity_weight: float
    can_buy_success: bool
    churned_in_nov: bool


@dataclass(frozen=True)
class _ItemMeta:
    """Thông tin nội bộ của từng vật phẩm."""

    item_id: str
    item_name: str
    item_category: str
    price: Decimal


@dataclass(frozen=True)
class GeneratedDataset:
    """Toàn bộ dữ liệu 4 bảng `rpg.*` sẵn sàng kiểm chứng thống kê hoặc nạp PostgreSQL."""

    profile: ProfileName
    seed: int
    players: list[dict[str, Any]]
    items: list[dict[str, Any]]
    transactions: list[dict[str, Any]]
    sessions: list[dict[str, Any]]


@dataclass(frozen=True)
class DatasetStats:
    """Bản tổng hợp các chỉ số phân phối và kịch bản biên dùng để kiểm chứng dữ liệu sinh ra."""

    player_count: int
    item_count: int
    transaction_count: int
    session_count: int
    group_ratios: dict[str, float]
    whale_revenue_share: float
    new_non_buyer_ratio: float
    failed_tx_ratio: float
    mount_july_revenue: Decimal
    oct_revenue: Decimal
    nov_revenue: Decimal
    nov_vs_oct_revenue_change: float | None
    weapon_nov_vs_oct_change: float | None
    whale_nov_vs_oct_revenue_change: float | None
    whale_oct_buyers: int
    whale_nov_buyers: int
    weapon_and_whale_drop_share: float | None
    casual_playtime_nov_vs_oct_change: float | None
    playtime_spend_correlation: float | None
    max_daily_playtime_seconds: int


def _parse_iso_utc(ts: str) -> datetime:
    """Chuyển chuỗi thời gian ISO-8601 sang `datetime` múi giờ UTC."""
    normalized = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
    return datetime.fromisoformat(normalized).astimezone(UTC)


def _format_iso_utc(dt: datetime) -> str:
    """Định dạng `datetime` UTC sang chuỗi ISO-8601 kết thúc bằng `Z`."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_psycopg2_dsn(database_url: str) -> str:
    """Đổi prefix `postgresql+asyncpg://` hoặc `postgresql+psycopg2://` sang DSN chuẩn của `psycopg2`."""
    cleaned = database_url.strip()
    if not cleaned:
        raise ValueError("Chuỗi kết nối DATABASE_URL_MIGRATOR không được để trống.")
    if cleaned.startswith("postgresql+asyncpg://"):
        return "postgresql://" + cleaned[len("postgresql+asyncpg://") :]
    if cleaned.startswith("postgresql+psycopg2://"):
        return "postgresql://" + cleaned[len("postgresql+psycopg2://") :]
    return cleaned


def _build_cumulative_weights(weights: list[float]) -> list[float]:
    """Tạo mảng tổng tích lũy để chọn phần tử có trọng số bằng `bisect` trong O(log N)."""
    cum: list[float] = []
    running = 0.0
    for w in weights:
        running += w
        cum.append(running)
    return cum


def _weighted_pick(rng: random.Random, items: list[Any], cum_weights: list[float]) -> Any:
    """Chọn nhanh 1 phần tử theo trọng số tích lũy (nhanh hơn `rng.choices` trong vòng lặp lớn)."""
    target = rng.random() * cum_weights[-1]
    idx = bisect.bisect_right(cum_weights, target)
    if idx >= len(items):
        idx = len(items) - 1
    return items[idx]


def _month_days_with_weights(year: int, month: int) -> tuple[list[date], list[float]]:
    """Trả về danh sách ngày trong tháng kèm trọng số tích lũy (cuối tuần cao hơn ngày thường)."""
    _, num_days = calendar.monthrange(year, month)
    days = [date(year, month, d) for d in range(1, num_days + 1)]
    raw_weights = [WEEKEND_WEIGHT if d.weekday() >= 5 else 1.0 for d in days]
    return days, _build_cumulative_weights(raw_weights)


def _random_timestamp_on_date(
    rng: random.Random,
    target_date: date,
    min_dt: datetime,
) -> datetime:
    """Sinh mốc thời gian UTC trên đúng `target_date` và bảo đảm `>= min_dt`."""
    day_start = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=UTC)
    day_end = day_start + timedelta(seconds=86399)
    effective_start = max(day_start, min_dt)
    if effective_start >= day_end:
        return day_end
    span = int((day_end - effective_start).total_seconds())
    return effective_start + timedelta(seconds=rng.randint(0, span))


def _generate_mini_dataset(seed: int) -> GeneratedDataset:
    """Trả về chính xác bộ dữ liệu mẫu tính tay từ `tests/fixtures/bi_sample.py`."""
    players = [dict(row) for row in SAMPLE_PLAYERS]
    items = [{**row, "price": Decimal(str(row["price"])).quantize(Decimal("0.01"))} for row in SAMPLE_ITEMS]
    transactions = [
        {**row, "total_amount": Decimal(str(row["total_amount"])).quantize(Decimal("0.01"))}
        for row in SAMPLE_TRANSACTIONS
    ]
    sessions = [dict(row) for row in SAMPLE_SESSIONS]
    return GeneratedDataset(
        profile="mini",
        seed=seed,
        players=players,
        items=items,
        transactions=transactions,
        sessions=sessions,
    )


def _generate_players(rng: random.Random, count: int) -> list[_PlayerMeta]:
    """Sinh danh sách người chơi theo đúng tỷ lệ `5%` whale / `35%` casual / `60%` new."""
    whale_count = max(1, round(count * PLAYER_GROUP_RATIOS["whale"]))
    casual_count = max(1, round(count * PLAYER_GROUP_RATIOS["casual"]))
    new_count = count - whale_count - casual_count

    players: list[_PlayerMeta] = []
    # Chọn trước tập 35% whale tạm ngưng mua trong tháng 2025-11 để phục vụ kịch bản G7
    nov_churned_whales = max(1, round(whale_count * 0.35))
    # Chỉ 28% người chơi `new` có giao dịch SUCCESS → đảm bảo ~70% `new` không mua hàng
    new_buyer_limit = round(new_count * 0.28)

    player_idx = 0
    for idx in range(whale_count):
        player_idx += 1
        # Whale đăng ký sớm từ đầu tháng 7/2025 để hiện diện xuyên suốt 6 tháng
        reg_day = date(2025, 7, rng.randint(1, 5))
        created_at = datetime(
            reg_day.year, reg_day.month, reg_day.day, rng.randint(0, 23), rng.randint(0, 59), 0, tzinfo=UTC
        )
        players.append(
            _PlayerMeta(
                player_id=f"p{player_idx:05d}",
                player_group="whale",
                player_level=rng.randint(40, 60),
                created_at=created_at,
                activity_weight=rng.lognormvariate(0.35, 0.45),
                can_buy_success=True,
                churned_in_nov=idx < nov_churned_whales,
            )
        )

    casual_reg_start = date(2025, 7, 1)
    for _ in range(casual_count):
        player_idx += 1
        # Casual đăng ký rải đều trong 3 tháng đầu (07–09/2025) để ổn định giai đoạn 10–11/2025
        reg_day = casual_reg_start + timedelta(days=rng.randint(0, 85))
        created_at = datetime(
            reg_day.year, reg_day.month, reg_day.day, rng.randint(0, 23), rng.randint(0, 59), 0, tzinfo=UTC
        )
        players.append(
            _PlayerMeta(
                player_id=f"p{player_idx:05d}",
                player_group="casual",
                player_level=rng.randint(15, 39),
                created_at=created_at,
                activity_weight=rng.lognormvariate(0.0, 0.45),
                can_buy_success=True,
                churned_in_nov=False,
            )
        )

    new_reg_start = date(2025, 9, 1)
    for idx in range(new_count):
        player_idx += 1
        # New đăng ký tập trung ở nửa sau (09–12/2025)
        reg_day = new_reg_start + timedelta(days=rng.randint(0, 110))
        created_at = datetime(
            reg_day.year, reg_day.month, reg_day.day, rng.randint(0, 23), rng.randint(0, 59), 0, tzinfo=UTC
        )
        players.append(
            _PlayerMeta(
                player_id=f"p{player_idx:05d}",
                player_group="new",
                player_level=rng.randint(1, 14),
                created_at=created_at,
                activity_weight=rng.lognormvariate(-0.35, 0.40),
                can_buy_success=idx < new_buyer_limit,
                churned_in_nov=False,
            )
        )

    return players


def _generate_items(rng: random.Random, count: int) -> list[_ItemMeta]:
    """Sinh danh mục vật phẩm trải đều trên 5 `item_category` với giá `Decimal` chuẩn."""
    items: list[_ItemMeta] = []
    for idx in range(1, count + 1):
        category = ITEM_CATEGORIES[(idx - 1) % len(ITEM_CATEGORIES)]
        low, high = CATEGORY_PRICE_RANGES[category]
        # Làm tròn đơn giá theo bội số 5.00 cho tự nhiên như cửa hàng game RPG
        step_price = rng.randint(low // 5, high // 5) * 5
        price = Decimal(step_price).quantize(Decimal("0.01"))
        items.append(
            _ItemMeta(
                item_id=f"item-{idx:04d}",
                item_name=f"{category} Tier {((idx - 1) // len(ITEM_CATEGORIES)) + 1} #{idx}",
                item_category=category,
                price=price,
            )
        )
    return items


def _allocate_counts(total: int, ratios: list[float]) -> list[int]:
    """Chia số nguyên `total` theo danh sách tỷ lệ sao cho tổng bằng chính xác `total`."""
    weight_sum = sum(ratios)
    raw = [total * (r / weight_sum) for r in ratios]
    floored = [int(math.floor(x)) for x in raw]
    remainder = total - sum(floored)
    # Phân bổ phần dư vào các vị trí có phần thập phân lớn nhất
    order = sorted(range(len(raw)), key=lambda i: raw[i] - floored[i], reverse=True)
    for i in range(remainder):
        floored[order[i]] += 1
    return floored


def _generate_transactions(
    rng: random.Random,
    players: list[_PlayerMeta],
    items: list[_ItemMeta],
    target_count: int,
) -> list[dict[str, Any]]:
    """Sinh bảng `rpg.transactions` thỏa phân phối thực tế, 2 kịch bản G5/G7 và mọi CHECK DB."""
    items_by_cat: dict[str, list[_ItemMeta]] = defaultdict(list)
    for item in items:
        items_by_cat[item.item_category].append(item)

    # Phân bổ số giao dịch theo từng tháng (tháng 2025-11 giảm lượng giao dịch do biến cố G7)
    month_ratios = [0.96, 1.00, 1.04, 1.05, 0.96, 1.09]
    tx_per_month = _allocate_counts(target_count, month_ratios)

    # Trọng số danh mục vật phẩm theo từng nhóm người chơi ở tháng bình thường
    normal_cat_weights: dict[str, list[float]] = {
        "whale": [0.46, 0.20, 0.04, 0.10, 0.20],  # Weapon, Armor, Consumable, Cosmetic, Mount
        "casual": [0.10, 0.25, 0.40, 0.20, 0.05],
        "new": [0.00, 0.15, 0.60, 0.25, 0.00],
    }
    # Tháng 2025-11: giảm mạnh Weapon ở cả whale lẫn casual để doanh thu Weapon giảm ~45%
    nov_cat_weights: dict[str, list[float]] = {
        "whale": [0.33, 0.25, 0.05, 0.12, 0.25],
        "casual": [0.055, 0.265, 0.42, 0.21, 0.05],
        "new": [0.00, 0.15, 0.60, 0.25, 0.00],
    }

    transactions: list[dict[str, Any]] = []
    tx_counter = 0

    for (year, month), month_tx_count in zip(DATA_MONTHS, tx_per_month, strict=True):
        days, day_cum_weights = _month_days_with_weights(year, month)
        month_end_dt = datetime(year, month, days[-1].day, 23, 59, 59, tzinfo=UTC)
        month_str = f"{year:04d}-{month:02d}"
        is_nov = year == 2025 and month == 11
        is_july = year == 2025 and month == 7

        # Lọc người chơi đã đăng ký trước cuối tháng (riêng whale bị churn tháng 11 không mua)
        eligible_by_group: dict[str, list[_PlayerMeta]] = {"whale": [], "casual": [], "new": []}
        for p in players:
            if p.created_at > month_end_dt:
                continue
            if p.player_group == "whale" and is_nov and p.churned_in_nov:
                continue
            if p.player_group == "new" and not p.can_buy_success:
                continue
            eligible_by_group[p.player_group].append(p)

        # Tỷ lệ giao dịch theo nhóm người chơi trong tháng
        # Tháng 11 giảm tỷ trọng giao dịch từ `whale` (0.30 -> 0.24) trong khi giữ `casual` & `new` ổn định
        if not eligible_by_group["new"]:
            group_shares = [0.34, 0.66, 0.0] if not is_nov else [0.26, 0.74, 0.0]
        elif is_nov:
            group_shares = [0.24, 0.60, 0.16]
        else:
            group_shares = [0.30, 0.55, 0.15]

        group_tx_counts = _allocate_counts(month_tx_count, group_shares)
        cat_weights_map = nov_cat_weights if is_nov else normal_cat_weights

        for group_name, group_tx_count in zip(("whale", "casual", "new"), group_tx_counts, strict=True):
            if group_tx_count == 0:
                continue
            group_players = eligible_by_group[group_name]
            player_cum_weights = _build_cumulative_weights([p.activity_weight for p in group_players])
            cat_cum_weights = _build_cumulative_weights(cat_weights_map[group_name])

            for _ in range(group_tx_count):
                tx_counter += 1
                player: _PlayerMeta = _weighted_pick(rng, group_players, player_cum_weights)
                category: str = _weighted_pick(rng, list(ITEM_CATEGORIES), cat_cum_weights)
                item = rng.choice(items_by_cat[category])

                # Chọn ngày giao dịch >= ngày đăng ký của người chơi
                min_day = player.created_at.date()
                if min_day <= days[0]:
                    chosen_day: date = _weighted_pick(rng, days, day_cum_weights)
                else:
                    valid_days = [d for d in days if d >= min_day]
                    valid_cum = _build_cumulative_weights(
                        [WEEKEND_WEIGHT if d.weekday() >= 5 else 1.0 for d in valid_days]
                    )
                    chosen_day = _weighted_pick(rng, valid_days, valid_cum)

                created_at = _random_timestamp_on_date(rng, chosen_day, player.created_at)

                if group_name == "whale":
                    quantity = rng.choices((1, 2, 3), weights=(0.45, 0.35, 0.20), k=1)[0]
                elif group_name == "casual":
                    quantity = rng.choices((1, 2), weights=(0.80, 0.20), k=1)[0]
                else:
                    quantity = 1

                total_amount = (item.price * Decimal(quantity)).quantize(Decimal("0.01"))

                # Kịch bản G5: toàn bộ giao dịch `Mount` trong tháng 2025-07 đều FAILED (doanh thu = 0)
                if is_july and category == "Mount":
                    status = "FAILED"
                else:
                    status = "FAILED" if rng.random() < BASE_FAILED_RATE else "SUCCESS"

                transactions.append(
                    {
                        "transaction_id": f"tx-{tx_counter:07d}",
                        "player_id": player.player_id,
                        "item_id": item.item_id,
                        "tx_date": chosen_day.isoformat(),
                        "month": month_str,
                        "quantity": quantity,
                        "total_amount": total_amount,
                        "status": status,
                        "created_at": _format_iso_utc(created_at),
                    }
                )

    return transactions


def _generate_sessions(
    rng: random.Random,
    players: list[_PlayerMeta],
    target_count: int,
) -> list[dict[str, Any]]:
    """Sinh bảng `rpg.sessions` bảo đảm `<= 86400s`/ngày, tương quan dương với chi tiêu và casual ổn định tháng 11."""
    # Chia số phiên theo 6 tháng (tháng 10 và tháng 11 giữ gần bằng nhau để casual playtime ổn định)
    month_ratios = [0.95, 0.98, 1.00, 1.03, 1.02, 1.05]
    sessions_per_month = _allocate_counts(target_count, month_ratios)

    sessions: list[dict[str, Any]] = []
    daily_playtime: dict[tuple[str, date], int] = defaultdict(int)
    session_counter = 0

    for (year, month), month_session_count in zip(DATA_MONTHS, sessions_per_month, strict=True):
        days, day_cum_weights = _month_days_with_weights(year, month)
        month_end_dt = datetime(year, month, days[-1].day, 23, 59, 59, tzinfo=UTC)
        month_str = f"{year:04d}-{month:02d}"

        eligible_by_group: dict[str, list[_PlayerMeta]] = {"whale": [], "casual": [], "new": []}
        for p in players:
            if p.created_at <= month_end_dt:
                eligible_by_group[p.player_group].append(p)

        if not eligible_by_group["new"]:
            group_shares = [0.22, 0.78, 0.0]
        else:
            group_shares = [0.16, 0.52, 0.32]

        group_session_counts = _allocate_counts(month_session_count, group_shares)

        for group_name, group_sess_count in zip(("whale", "casual", "new"), group_session_counts, strict=True):
            if group_sess_count == 0:
                continue
            group_players = eligible_by_group[group_name]
            # Dùng chung `activity_weight` để người chơi hoạt động nhiều vừa chơi lâu vừa chi tiêu cao
            player_cum_weights = _build_cumulative_weights([p.activity_weight for p in group_players])

            for _ in range(group_sess_count):
                session_counter += 1
                if group_name == "whale":
                    duration = rng.randint(1800, MAX_SESSION_SECONDS)
                elif group_name == "casual":
                    duration = rng.randint(900, 7200)
                else:
                    duration = rng.randint(MIN_SESSION_SECONDS, 3600)

                # Chọn cặp (player, ngày) không vượt trần 86.400 giây/ngày
                chosen_player: _PlayerMeta | None = None
                chosen_day: date | None = None
                for _attempt in range(20):
                    cand_player: _PlayerMeta = _weighted_pick(rng, group_players, player_cum_weights)
                    min_day = cand_player.created_at.date()
                    if min_day <= days[0]:
                        cand_day: date = _weighted_pick(rng, days, day_cum_weights)
                    else:
                        valid_days = [d for d in days if d >= min_day]
                        cand_day = rng.choice(valid_days)

                    if daily_playtime[(cand_player.player_id, cand_day)] + duration <= MAX_DAILY_PLAYTIME_SECONDS:
                        chosen_player = cand_player
                        chosen_day = cand_day
                        break

                if chosen_player is None or chosen_day is None:
                    # Fallback an toàn: giảm thời lượng xuống tối thiểu để luôn thỏa <= 86400s
                    chosen_player = group_players[0]
                    chosen_day = days[-1]
                    remaining = MAX_DAILY_PLAYTIME_SECONDS - daily_playtime[(chosen_player.player_id, chosen_day)]
                    duration = max(MIN_SESSION_SECONDS, min(duration, remaining))

                daily_playtime[(chosen_player.player_id, chosen_day)] += duration
                started_at = _random_timestamp_on_date(rng, chosen_day, chosen_player.created_at)

                sessions.append(
                    {
                        "session_id": f"s-{session_counter:07d}",
                        "player_id": chosen_player.player_id,
                        "session_date": chosen_day.isoformat(),
                        "month": month_str,
                        "duration_seconds": duration,
                        "started_at": _format_iso_utc(started_at),
                    }
                )

    return sessions


def generate_dataset(profile_name: ProfileName, seed: int = 42) -> GeneratedDataset:
    """Sinh toàn bộ bộ dữ liệu 4 bảng `rpg.*` theo profile và seed cố định."""
    if profile_name not in PROFILES:
        raise ValueError(f"Profile không hợp lệ: {profile_name}. Hỗ trợ: {list(PROFILES)}")

    if profile_name == "mini":
        return _generate_mini_dataset(seed)

    profile = PROFILES[profile_name]
    rng = random.Random(seed)

    player_metas = _generate_players(rng, profile.players)
    item_metas = _generate_items(rng, profile.items)
    transactions = _generate_transactions(rng, player_metas, item_metas, profile.transactions)
    sessions = _generate_sessions(rng, player_metas, profile.sessions)

    players = [
        {
            "player_id": p.player_id,
            "player_group": p.player_group,
            "player_level": p.player_level,
            "created_at": _format_iso_utc(p.created_at),
        }
        for p in player_metas
    ]
    items = [
        {
            "item_id": i.item_id,
            "item_name": i.item_name,
            "item_category": i.item_category,
            "price": i.price,
        }
        for i in item_metas
    ]

    return GeneratedDataset(
        profile=profile_name,
        seed=seed,
        players=players,
        items=items,
        transactions=transactions,
        sessions=sessions,
    )


def _pearson_correlation(xs: list[float], ys: list[float]) -> float | None:
    """Tính hệ số tương quan Pearson giữa 2 dãy số (dùng kiểm tra tương quan playtime vs spend)."""
    n = len(xs)
    if n < 2:
        return None
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    den_x = math.sqrt(sum((x - mean_x) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - mean_y) ** 2 for y in ys))
    if den_x == 0 or den_y == 0:
        return None
    return num / (den_x * den_y)


def verify_and_summarize(dataset: GeneratedDataset) -> DatasetStats:
    """Kiểm chứng toàn bộ bất biến DB/BI và trả về thống kê phân phối của bộ dữ liệu vừa sinh."""
    players_by_id = {p["player_id"]: p for p in dataset.players}
    player_created_dt = {pid: _parse_iso_utc(p["created_at"]) for pid, p in players_by_id.items()}
    items_by_id = {i["item_id"]: i for i in dataset.items}

    group_counts: dict[str, int] = defaultdict(int)
    for p in dataset.players:
        group_counts[p["player_group"]] += 1

    total_success_rev = Decimal("0.00")
    rev_by_group: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    rev_by_month: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    rev_by_month_cat: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0.00"))
    rev_by_month_group: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0.00"))
    rev_by_month_cat_group: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0.00"))
    buyers_by_month_group: dict[tuple[str, str], set[str]] = defaultdict(set)
    spend_by_player: dict[str, float] = defaultdict(float)
    new_success_buyers: set[str] = set()
    failed_count = 0

    # Kiểm tra từng dòng giao dịch theo đúng ràng buộc PostgreSQL & mục 3.5 database-schema.md
    for tx in dataset.transactions:
        pid = tx["player_id"]
        iid = tx["item_id"]
        assert pid in players_by_id, f"Thiếu player FK: {pid}"
        assert iid in items_by_id, f"Thiếu item FK: {iid}"

        tx_dt = _parse_iso_utc(tx["created_at"])
        assert tx_dt >= player_created_dt[pid], f"Giao dịch trước ngày tạo tài khoản: {tx['transaction_id']}"
        assert tx["tx_date"] == tx_dt.date().isoformat(), f"Lệch tx_date và created_at: {tx['transaction_id']}"
        assert tx["month"] == tx["tx_date"][:7], f"Lệch month và tx_date: {tx['transaction_id']}"

        expected_amount = (Decimal(tx["quantity"]) * items_by_id[iid]["price"]).quantize(Decimal("0.01"))
        assert tx["total_amount"] == expected_amount, f"Sai bất biến giá: {tx['transaction_id']}"

        if tx["status"] == "FAILED":
            failed_count += 1
            continue

        group = players_by_id[pid]["player_group"]
        cat = items_by_id[iid]["item_category"]
        amount: Decimal = tx["total_amount"]
        month = tx["month"]

        total_success_rev += amount
        rev_by_group[group] += amount
        rev_by_month[month] += amount
        rev_by_month_cat[(month, cat)] += amount
        rev_by_month_group[(month, group)] += amount
        rev_by_month_cat_group[(month, cat, group)] += amount
        buyers_by_month_group[(month, group)].add(pid)
        spend_by_player[pid] += float(amount)
        if group == "new":
            new_success_buyers.add(pid)

    # Kiểm tra từng dòng phiên chơi và bất biến tổng thời lượng <= 86.400s/ngày
    daily_playtime: dict[tuple[str, str], int] = defaultdict(int)
    playtime_by_player: dict[str, float] = defaultdict(float)
    playtime_by_month_group: dict[tuple[str, str], int] = defaultdict(int)

    for sess in dataset.sessions:
        pid = sess["player_id"]
        assert pid in players_by_id, f"Thiếu player FK ở session: {pid}"

        sess_dt = _parse_iso_utc(sess["started_at"])
        assert sess_dt >= player_created_dt[pid], f"Session trước ngày tạo tài khoản: {sess['session_id']}"
        assert sess["session_date"] == sess_dt.date().isoformat(), f"Lệch session_date: {sess['session_id']}"
        assert sess["month"] == sess["session_date"][:7], f"Lệch month session: {sess['session_id']}"
        assert 0 < sess["duration_seconds"] <= MAX_DAILY_PLAYTIME_SECONDS

        daily_playtime[(pid, sess["session_date"])] += sess["duration_seconds"]
        playtime_by_player[pid] += float(sess["duration_seconds"])
        playtime_by_month_group[(sess["month"], players_by_id[pid]["player_group"])] += sess["duration_seconds"]

    max_daily = max(daily_playtime.values(), default=0)
    assert max_daily <= MAX_DAILY_PLAYTIME_SECONDS, f"Vượt 86400s/ngày: {max_daily}"

    # Tổng hợp chỉ số thống kê
    n_players = len(dataset.players)
    n_tx = len(dataset.transactions)
    group_ratios = {g: group_counts[g] / n_players for g in ("whale", "casual", "new")}
    whale_rev_share = float(rev_by_group["whale"] / total_success_rev) if total_success_rev > 0 else 0.0
    new_total = group_counts["new"]
    new_non_buyer_ratio = (new_total - len(new_success_buyers)) / new_total if new_total > 0 else 0.0
    failed_ratio = failed_count / n_tx if n_tx > 0 else 0.0

    oct_rev = rev_by_month["2025-10"]
    nov_rev = rev_by_month["2025-11"]
    nov_vs_oct = float((nov_rev - oct_rev) / oct_rev) if oct_rev > 0 else None

    oct_weapon = rev_by_month_cat[("2025-10", "Weapon")]
    nov_weapon = rev_by_month_cat[("2025-11", "Weapon")]
    weapon_change = float((nov_weapon - oct_weapon) / oct_weapon) if oct_weapon > 0 else None

    oct_whale = rev_by_month_group[("2025-10", "whale")]
    nov_whale = rev_by_month_group[("2025-11", "whale")]
    whale_change = float((nov_whale - oct_whale) / oct_whale) if oct_whale > 0 else None

    # Tỷ trọng mức giảm tháng 11 đến từ hợp của (Weapon ∪ whale) — tránh đếm trùng phần giao (Weapon ∩ whale)
    total_drop = oct_rev - nov_rev
    if total_drop > 0:
        oct_union = oct_weapon + oct_whale - rev_by_month_cat_group[("2025-10", "Weapon", "whale")]
        nov_union = nov_weapon + nov_whale - rev_by_month_cat_group[("2025-11", "Weapon", "whale")]
        drop_share: float | None = float((oct_union - nov_union) / total_drop)
    else:
        drop_share = None

    oct_casual_pt = playtime_by_month_group[("2025-10", "casual")]
    nov_casual_pt = playtime_by_month_group[("2025-11", "casual")]
    casual_pt_change = (nov_casual_pt - oct_casual_pt) / oct_casual_pt if oct_casual_pt > 0 else None

    all_pids = list(players_by_id.keys())
    corr = _pearson_correlation(
        [playtime_by_player[pid] for pid in all_pids],
        [spend_by_player[pid] for pid in all_pids],
    )

    stats = DatasetStats(
        player_count=n_players,
        item_count=len(dataset.items),
        transaction_count=n_tx,
        session_count=len(dataset.sessions),
        group_ratios=group_ratios,
        whale_revenue_share=whale_rev_share,
        new_non_buyer_ratio=new_non_buyer_ratio,
        failed_tx_ratio=failed_ratio,
        mount_july_revenue=rev_by_month_cat[("2025-07", "Mount")],
        oct_revenue=oct_rev,
        nov_revenue=nov_rev,
        nov_vs_oct_revenue_change=nov_vs_oct,
        weapon_nov_vs_oct_change=weapon_change,
        whale_nov_vs_oct_revenue_change=whale_change,
        whale_oct_buyers=len(buyers_by_month_group[("2025-10", "whale")]),
        whale_nov_buyers=len(buyers_by_month_group[("2025-11", "whale")]),
        weapon_and_whale_drop_share=drop_share,
        casual_playtime_nov_vs_oct_change=casual_pt_change,
        playtime_spend_correlation=corr,
        max_daily_playtime_seconds=max_daily,
    )

    # Xác nhận các bất biến phân phối bắt buộc cho profile `dev` và `benchmark`
    if dataset.profile != "mini":
        assert stats.whale_revenue_share >= 0.45, f"Tỷ trọng whale < 45%: {stats.whale_revenue_share:.2%}"
        assert 0.65 <= stats.new_non_buyer_ratio <= 0.80, f"Tỷ lệ new không mua lệch: {stats.new_non_buyer_ratio:.2%}"
        assert 0.08 <= stats.failed_tx_ratio <= 0.10, f"Tỷ lệ FAILED ngoài 8–10%: {stats.failed_tx_ratio:.2%}"
        assert stats.mount_july_revenue == Decimal("0.00"), (
            f"Mount 2025-07 phải = 0, thực tế {stats.mount_july_revenue}"
        )
        assert stats.nov_vs_oct_revenue_change is not None and -0.28 <= stats.nov_vs_oct_revenue_change <= -0.17
        assert stats.weapon_nov_vs_oct_change is not None and -0.53 <= stats.weapon_nov_vs_oct_change <= -0.37
        assert stats.whale_nov_buyers < stats.whale_oct_buyers
        assert stats.weapon_and_whale_drop_share is not None and stats.weapon_and_whale_drop_share > 0.80
        assert (
            stats.casual_playtime_nov_vs_oct_change is not None and abs(stats.casual_playtime_nov_vs_oct_change) <= 0.10
        )
        assert stats.playtime_spend_correlation is not None and stats.playtime_spend_correlation > 0.0

    return stats


def _copy_rows(
    cursor: Any,
    table_name: str,
    columns: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> None:
    """Nạp hàng loạt danh sách dict vào 1 bảng PostgreSQL bằng lệnh `COPY ... FROM STDIN`."""
    if not rows:
        return
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    for row in rows:
        writer.writerow([row[col] for col in columns])
    buffer.seek(0)

    cols_sql = ", ".join(columns)
    cursor.copy_expert(f"COPY {table_name} ({cols_sql}) FROM STDIN WITH (FORMAT CSV)", buffer)


def load_to_postgres(
    dataset: GeneratedDataset,
    database_url: str,
    *,
    truncate: bool = False,
) -> None:
    """Nạp toàn bộ 4 bảng `rpg.*` vào PostgreSQL trong 1 transaction dưới quyền role `migrator`."""
    dsn = _normalize_psycopg2_dsn(database_url)
    conn = psycopg2.connect(dsn)
    try:
        with conn:
            with conn.cursor() as cur:
                if truncate:
                    # Xóa bảng con trước bảng cha (hoặc ghi rõ cả 4 bảng trong 1 lệnh TRUNCATE)
                    cur.execute("TRUNCATE TABLE rpg.sessions, rpg.transactions, rpg.items, rpg.players")

                _copy_rows(
                    cur,
                    "rpg.players",
                    ("player_id", "player_group", "player_level", "created_at"),
                    dataset.players,
                )
                _copy_rows(
                    cur,
                    "rpg.items",
                    ("item_id", "item_name", "item_category", "price"),
                    dataset.items,
                )
                _copy_rows(
                    cur,
                    "rpg.transactions",
                    (
                        "transaction_id",
                        "player_id",
                        "item_id",
                        "tx_date",
                        "month",
                        "quantity",
                        "total_amount",
                        "status",
                        "created_at",
                    ),
                    dataset.transactions,
                )
                _copy_rows(
                    cur,
                    "rpg.sessions",
                    (
                        "session_id",
                        "player_id",
                        "session_date",
                        "month",
                        "duration_seconds",
                        "started_at",
                    ),
                    dataset.sessions,
                )
    finally:
        conn.close()


def _print_stats_report(dataset: GeneratedDataset, stats: DatasetStats, elapsed_s: float) -> None:
    """In tóm tắt thống kê kiểm chứng dữ liệu vừa sinh ra màn hình console."""
    print(f"=== Synthetic RPG Data Generator | profile={dataset.profile} | seed={dataset.seed} ({elapsed_s:.2f}s) ===")
    print(
        f"Rows: players={stats.player_count:,} | items={stats.item_count:,} "
        f"| transactions={stats.transaction_count:,} | sessions={stats.session_count:,}"
    )
    print(
        f"Groups: whale={stats.group_ratios['whale']:.1%} | "
        f"casual={stats.group_ratios['casual']:.1%} | new={stats.group_ratios['new']:.1%}"
    )
    print(
        f"Revenue share (whale)={stats.whale_revenue_share:.1%} | "
        f"new non-buyer={stats.new_non_buyer_ratio:.1%} | FAILED tx={stats.failed_tx_ratio:.2%}"
    )
    print(
        f"G5 Edge Case: Mount 2025-07 revenue={stats.mount_july_revenue} | max_daily_playtime={stats.max_daily_playtime_seconds}s"
    )
    if stats.nov_vs_oct_revenue_change is not None:
        print(
            f"G7 Nov vs Oct: total={stats.nov_vs_oct_revenue_change:+.1%} "
            f"(Oct={stats.oct_revenue:,.2f} -> Nov={stats.nov_revenue:,.2f}) | "
            f"Weapon={stats.weapon_nov_vs_oct_change:+.1%} | "
            f"whale_rev={stats.whale_nov_vs_oct_revenue_change:+.1%} "
            f"(buyers {stats.whale_oct_buyers} -> {stats.whale_nov_buyers})"
        )
        print(
            f"G7 Attribution: (Weapon U whale) drop share={stats.weapon_and_whale_drop_share:.1%} | "
            f"casual playtime={stats.casual_playtime_nov_vs_oct_change:+.1%} | "
            f"corr(playtime, spend)={stats.playtime_spend_correlation:.3f}"
        )


def _build_arg_parser() -> argparse.ArgumentParser:
    """Khởi tạo bộ phân tích tham số dòng lệnh CLI."""
    parser = argparse.ArgumentParser(
        description="Synthetic RPG Data Generator cho Agentic BI (schema `rpg`).",
    )
    parser.add_argument(
        "--profile",
        choices=("mini", "dev", "benchmark"),
        default="dev",
        help="Chọn quy mô dữ liệu: mini, dev hoặc benchmark (mặc định: dev).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Seed cố định để sinh dữ liệu tái lập (mặc định: 42).",
    )
    parser.add_argument(
        "--truncate",
        action="store_true",
        help="Xóa sạch 4 bảng `rpg.*` trước khi nạp lại dữ liệu mới.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chỉ sinh trên RAM và kiểm chứng thống kê, không kết nối PostgreSQL.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Điểm vào CLI của Synthetic RPG Data Generator."""
    args = _build_arg_parser().parse_args(argv)

    start = time.perf_counter()
    dataset = generate_dataset(args.profile, seed=args.seed)
    stats = verify_and_summarize(dataset)
    elapsed = time.perf_counter() - start
    _print_stats_report(dataset, stats, elapsed)

    if args.dry_run:
        print("Dry-run hoàn tất: 100% bất biến dữ liệu và phân phối đã đạt chuẩn.")
        return 0

    load_dotenv()
    db_url = os.environ.get("DATABASE_URL_MIGRATOR", "").strip()
    if not db_url:
        raise RuntimeError(
            "Thiếu biến môi trường DATABASE_URL_MIGRATOR để nạp vào PostgreSQL "
            "(hoặc dùng cờ `--dry-run` để kiểm tra trên RAM)."
        )

    load_start = time.perf_counter()
    load_to_postgres(dataset, db_url, truncate=args.truncate)
    print(f"Đã nạp thành công profile `{args.profile}` vào PostgreSQL trong {time.perf_counter() - load_start:.2f}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
