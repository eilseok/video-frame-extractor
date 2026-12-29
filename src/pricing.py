"""Pay-per-event pricing, integer charge planning and margin arithmetic.

Money is in USD throughout.

Why `video-mb` and not `video-gb`:
    `Actor.charge(event_name, count=...)` in the Apify Python SDK (v4.x) declares
    `count: int` and the Charge events in Actor run API takes an integer count, so
    a fractional GB count (e.g. 0.0043) cannot be charged. We therefore price the
    source video per started megabyte (`video-mb`, $0.00030 per MB on the FREE
    tier), which is the same price as $0.30 per GB with an integer count.

Definitions:
    1 MB = 1,000,000 bytes, 1 GB = 1,000,000,000 bytes.
    Source MB billed = ceil(size_bytes / 1,000,000) for every video that returned
    at least one frame. Failed videos are never charged.
"""

from __future__ import annotations

import math

FRAME_EVENT = "frame-extracted"
SOURCE_EVENT = "video-mb"

TIERS = ("FREE", "BRONZE", "SILVER", "GOLD")

# Charge prices per discount tier.
# GOLD source price is $0.24/GB ($0.00024/MB): 80% of $0.22 would be $0.176, below the
# $0.18/GB GOLD data-transfer cost, so the GOLD tier would lose money on large videos.
FRAME_PRICE_USD = {"FREE": 0.0015, "BRONZE": 0.0014, "SILVER": 0.0012, "GOLD": 0.0010}
SOURCE_MB_PRICE_USD = {"FREE": 0.00030, "BRONZE": 0.00028, "SILVER": 0.00025, "GOLD": 0.00024}

# Platform cost table (Apify pricing-and-costs, 2026-12).
DATA_TRANSFER_EXTERNAL_USD_PER_GB = {"FREE": 0.20, "BRONZE": 0.20, "SILVER": 0.19, "GOLD": 0.18}
COMPUTE_UNIT_USD = {"FREE": 0.20, "BRONZE": 0.20, "SILVER": 0.16, "GOLD": 0.13}
KV_WRITES_USD_PER_1000 = {"FREE": 0.05, "BRONZE": 0.05, "SILVER": 0.045, "GOLD": 0.04}
DATASET_WRITES_USD_PER_1000 = {"FREE": 0.005, "BRONZE": 0.005, "SILVER": 0.0045, "GOLD": 0.004}

REVENUE_SHARE = 0.8  # the developer receives 80% of event revenue
MB_BYTES = 1_000_000
GB_BYTES = 1_000_000_000

# Suggested Console monetization values.
MINIMAL_MAX_TOTAL_CHARGE_USD = 0.01  # covers actor start + one frame
START_EVENT_PRICE_USD = 0.0002  # synthetic apify-actor-start at 4 GB memory

DEFAULT_MEMORY_GB = 2.0  # stands for the Actor's defaultMemoryMbytes (2048)
DEFAULT_DECODE_SPEED = 30.0  # conservative: seconds of 1080p video decoded per wall second

# Example videos used in the README pricing table and in the margin tests.
PRICING_EXAMPLES = (
    {"label": "30 s 1080p", "duration_seconds": 30, "size_mb": 30, "frames": 8},
    {"label": "1 min 1080p", "duration_seconds": 60, "size_mb": 60, "frames": 12},
    {"label": "5 min 1080p", "duration_seconds": 300, "size_mb": 300, "frames": 20},
    {"label": "10 min 1080p", "duration_seconds": 600, "size_mb": 600, "frames": 24},
)


def normalize_tier(tier: str | None) -> str:
    text = (tier or "FREE").strip().upper()
    return text if text in TIERS else "FREE"


def source_mb_count(size_bytes: int | float | None) -> int:
    """Number of started megabytes to bill for a source of `size_bytes` bytes."""
    try:
        size = float(size_bytes or 0)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(size) or size <= 0:
        return 0
    return int(math.ceil(size / MB_BYTES))


def build_charge_plan(
    frames_delivered: int,
    size_bytes: int | float | None,
    received_bytes: int | float | None = None,
) -> list[tuple[str, int]]:
    """Return [(event_name, integer_count)] to charge after delivery.

    Nothing is returned when no frame was delivered: failed videos are free.
    `received_bytes` is only used when the source size is unknown.
    """
    frames = int(frames_delivered or 0)
    if frames <= 0:
        return []
    plan: list[tuple[str, int]] = [(FRAME_EVENT, frames)]
    size = size_bytes if size_bytes and size_bytes > 0 else received_bytes
    megabytes = source_mb_count(size)
    if megabytes > 0:
        plan.append((SOURCE_EVENT, megabytes))
    return plan


def estimate_user_cost_usd(frames_delivered: int, size_bytes: int | float | None, tier: str = "FREE") -> float:
    """What the user is charged for one video (excluding the run-level start event)."""
    key = normalize_tier(tier)
    frames = max(0, int(frames_delivered or 0))
    if frames <= 0:
        return 0.0
    megabytes = source_mb_count(size_bytes)
    return round(frames * FRAME_PRICE_USD[key] + megabytes * SOURCE_MB_PRICE_USD[key], 6)


def _decode_seconds(duration_seconds: float | None, decode_seconds: float | None) -> float:
    if decode_seconds is not None:
        return max(0.0, float(decode_seconds))
    return max(0.0, float(duration_seconds or 0)) / DEFAULT_DECODE_SPEED


def estimate_platform_cost_usd(
    size_bytes: int | float | None,
    *,
    frames_delivered: int,
    duration_seconds: float | None = None,
    decode_seconds: float | None = None,
    memory_gb: float = DEFAULT_MEMORY_GB,
    tier: str = "FREE",
) -> float:
    """Estimated Apify platform cost for one successfully processed video."""
    key = normalize_tier(tier)
    gigabytes = max(0.0, float(size_bytes or 0)) / GB_BYTES
    data_cost = gigabytes * DATA_TRANSFER_EXTERNAL_USD_PER_GB[key]
    wall_seconds = _decode_seconds(duration_seconds, decode_seconds)
    compute_cost = memory_gb * (wall_seconds / 3600.0) * COMPUTE_UNIT_USD[key]
    stores = max(0, int(frames_delivered or 0)) + 1  # one contact sheet record
    kv_cost = (stores / 1000.0) * KV_WRITES_USD_PER_1000[key]
    dataset_cost = (1.0 / 1000.0) * DATASET_WRITES_USD_PER_1000[key]
    return data_cost + compute_cost + kv_cost + dataset_cost


def estimate_profit_usd(revenue_usd: float, platform_cost_usd: float) -> float:
    """profit = 0.8 * revenue - platform costs."""
    return REVENUE_SHARE * revenue_usd - platform_cost_usd


def estimate_margin(revenue_usd: float, platform_cost_usd: float) -> float:
    """Profit as a share of the 80% the developer receives from the revenue."""
    net_revenue = REVENUE_SHARE * revenue_usd
    if net_revenue <= 0:
        return 0.0
    return estimate_profit_usd(revenue_usd, platform_cost_usd) / net_revenue


def estimate_billing(
    frames_delivered: int,
    size_bytes: int | float | None,
    *,
    duration_seconds: float | None = None,
    decode_seconds: float | None = None,
    memory_gb: float = DEFAULT_MEMORY_GB,
    tier: str = "FREE",
) -> dict:
    """Return event counts, user price, platform cost, profit and margin for one video."""
    key = normalize_tier(tier)
    frames = max(0, int(frames_delivered or 0))
    megabytes = source_mb_count(size_bytes) if frames > 0 else 0
    revenue = round(
        frames * FRAME_PRICE_USD[key] + megabytes * SOURCE_MB_PRICE_USD[key],
        6,
    )
    platform_cost = estimate_platform_cost_usd(
        size_bytes,
        frames_delivered=frames,
        duration_seconds=duration_seconds,
        decode_seconds=decode_seconds,
        memory_gb=memory_gb,
        tier=key,
    )
    profit = estimate_profit_usd(revenue, platform_cost)
    return {
        "tier": key,
        "frames": frames,
        "sourceMb": megabytes,
        "revenueUsd": round(revenue, 6),
        "platformCostUsd": round(platform_cost, 6),
        "profitUsd": round(profit, 6),
        "margin": round(estimate_margin(revenue, platform_cost), 4),
    }


def example_rows(tier: str = "FREE") -> list[dict]:
    """Compute the README pricing table rows for the four example videos."""
    rows: list[dict] = []
    for example in PRICING_EXAMPLES:
        size_bytes = example["size_mb"] * MB_BYTES
        billing = estimate_billing(
            example["frames"],
            size_bytes,
            duration_seconds=example["duration_seconds"],
            tier=tier,
        )
        billing["label"] = example["label"]
        billing["durationSeconds"] = example["duration_seconds"]
        billing["sizeMb"] = example["size_mb"]
        rows.append(billing)
    return rows
