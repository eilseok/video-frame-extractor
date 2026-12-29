import pytest

from src import pricing


def test_source_mb_count_rounds_up_to_started_megabytes():
    assert pricing.source_mb_count(0) == 0
    assert pricing.source_mb_count(None) == 0
    assert pricing.source_mb_count(-10) == 0
    assert pricing.source_mb_count(1) == 1
    assert pricing.source_mb_count(1_000_000) == 1
    assert pricing.source_mb_count(1_000_001) == 2
    assert pricing.source_mb_count(4_372_373) == 5
    assert pricing.source_mb_count(600_000_000) == 600


def test_source_mb_price_equals_030_per_gb():
    assert pricing.SOURCE_MB_PRICE_USD["FREE"] * 1000 == pytest.approx(0.30)
    assert pricing.FRAME_PRICE_USD["FREE"] * 1000 == pytest.approx(1.50)


def test_build_charge_plan_charges_nothing_without_frames():
    assert pricing.build_charge_plan(0, 60_000_000) == []
    assert pricing.build_charge_plan(-3, 60_000_000) == []


def test_build_charge_plan_frames_then_source_mb():
    plan = pricing.build_charge_plan(12, 60_000_000)
    assert plan == [("frame-extracted", 12), ("video-mb", 60)]
    assert all(isinstance(count, int) for _, count in plan)


def test_build_charge_plan_uses_received_bytes_when_size_unknown():
    assert pricing.build_charge_plan(2, None, received_bytes=2_500_000) == [
        ("frame-extracted", 2),
        ("video-mb", 3),
    ]


def test_build_charge_plan_skips_source_event_when_size_is_zero():
    assert pricing.build_charge_plan(2, 0) == [("frame-extracted", 2)]


def test_estimate_user_cost_matches_documented_examples():
    assert pricing.estimate_user_cost_usd(8, 30_000_000) == pytest.approx(0.021)
    assert pricing.estimate_user_cost_usd(12, 60_000_000) == pytest.approx(0.036)
    assert pricing.estimate_user_cost_usd(20, 300_000_000) == pytest.approx(0.120)
    assert pricing.estimate_user_cost_usd(24, 600_000_000) == pytest.approx(0.216)
    assert pricing.estimate_user_cost_usd(0, 60_000_000) == 0.0


def test_estimate_user_cost_applies_tier_discounts():
    free = pricing.estimate_user_cost_usd(100, 100_000_000, tier="FREE")
    gold = pricing.estimate_user_cost_usd(100, 100_000_000, tier="GOLD")
    assert gold < free
    assert pricing.estimate_user_cost_usd(100, 100_000_000, tier="gold") == gold
    assert pricing.estimate_user_cost_usd(100, 100_000_000, tier="unknown") == free


def test_platform_cost_dominated_by_data_transfer():
    cost = pricing.estimate_platform_cost_usd(
        600_000_000, frames_delivered=24, duration_seconds=600, memory_gb=4.0
    )
    data = 0.6 * 0.20
    assert cost == pytest.approx(data + 4.0 * (20.0 / 3600.0) * 0.20 + 25 / 1000 * 0.05 + 0.005 / 1000)
    assert cost > 0.12


def test_default_memory_matches_actor_definition():
    assert pricing.DEFAULT_MEMORY_GB == 2.0


def test_profit_formula_is_80_percent_revenue_minus_platform_cost():
    revenue = 0.036
    cost = 0.013
    assert pricing.estimate_profit_usd(revenue, cost) == pytest.approx(0.8 * revenue - cost)


def test_all_example_rows_are_profitable():
    rows = pricing.example_rows()
    assert len(rows) == 4
    for row in rows:
        assert row["revenueUsd"] == pytest.approx(row["frames"] * 0.0015 + row["sourceMb"] * 0.00030)
        assert row["profitUsd"] > 0, row
        assert row["margin"] > 0.2, row
        assert 0 < row["margin"] < 1
        assert row["margin"] == pytest.approx(pricing.estimate_margin(row["revenueUsd"], row["platformCostUsd"]), abs=1e-4)


def test_frames_only_pricing_would_lose_money_on_long_video():
    # Shows why the source MB event is required: 24 frames alone cannot pay for 600 MB.
    revenue_frames_only = 24 * 0.0015
    platform_cost = pricing.estimate_platform_cost_usd(600_000_000, frames_delivered=24, duration_seconds=600)
    assert pricing.estimate_profit_usd(revenue_frames_only, platform_cost) < 0
    with_source = pricing.estimate_billing(24, 600_000_000, duration_seconds=600)
    assert with_source["profitUsd"] > 0


def test_smallest_charged_video_is_profitable():
    billing = pricing.estimate_billing(1, 1_000_000, duration_seconds=1)
    assert billing["revenueUsd"] == pytest.approx(0.0015 + 0.0003)
    assert billing["profitUsd"] > 0


def test_no_negative_profit_across_realistic_scenarios():
    # Sweep realistic bitrates (4, 8 and 16 Mbps, i.e. 0.5, 1.0 and 2.0 MB per second)
    # for every tier, duration, frame count and a typical set of file sizes.
    tiers = ["FREE", "BRONZE", "SILVER", "GOLD"]
    for tier in tiers:
        for duration in (5, 30, 120, 600, 1800):
            for megabytes_per_second in (0.5, 1.0, 2.0):
                size_mb = max(1, round(duration * megabytes_per_second))
                for frames in (1, 6, 12, 24, 40):
                    billing = pricing.estimate_billing(
                        frames, size_mb * 1_000_000, duration_seconds=duration, tier=tier
                    )
                    assert billing["profitUsd"] > 0, (tier, duration, size_mb, frames, billing)
