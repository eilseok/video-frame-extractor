import asyncio
from types import SimpleNamespace

from src import pricing
from src.main import ApifySink


class FakeChargeResult:
    def __init__(self, limit_reached: bool):
        self.event_charge_limit_reached = limit_reached
        self.charged_count = 0
        self.chargeable_within_limit = {}


class FakeActor:
    def __init__(self, limit_on: str | None = None):
        self.values: dict[str, tuple] = {}
        self.rows: list[dict] = []
        self.charge_calls: list[tuple[str, int]] = []
        self.limit_on = limit_on
        self.configuration = SimpleNamespace(
            default_key_value_store_id="STORE123",
            api_public_base_url="https://api.apify.com",
        )

    async def set_value(self, key, value, content_type=None):
        self.values[key] = (value, content_type)

    async def push_data(self, row):
        self.rows.append(row)
        return FakeChargeResult(False)

    async def charge(self, event_name, count=1):
        self.charge_calls.append((event_name, count))
        return FakeChargeResult(self.limit_on == event_name)


def test_apify_sink_uses_signed_public_url_when_store_supports_it():
    class FakeStore:
        async def get_public_url(self, key):
            return f"https://api.apify.com/v2/key-value-stores/STORE123/records/{key}?signature=sig123"

    actor = FakeActor()

    async def open_key_value_store():
        return FakeStore()

    actor.open_key_value_store = open_key_value_store
    sink = ApifySink(actor)
    url = asyncio.run(sink.save_bytes("frames_0_0001-00-00-00.000.jpg", b"\xff\xd8\xff", "image/jpeg"))
    assert url == "https://api.apify.com/v2/key-value-stores/STORE123/records/frames_0_0001-00-00-00.000.jpg?signature=sig123"
    assert actor.values["frames_0_0001-00-00-00.000.jpg"] == (b"\xff\xd8\xff", "image/jpeg")


def test_apify_sink_saves_frames_and_builds_public_urls():
    actor = FakeActor()
    sink = ApifySink(actor)
    url = asyncio.run(sink.save_bytes("frames_0_0001-00-00-00.000.jpg", b"\xff\xd8\xff", "image/jpeg"))
    assert url == "https://api.apify.com/v2/key-value-stores/STORE123/records/frames_0_0001-00-00-00.000.jpg"
    assert actor.values["frames_0_0001-00-00-00.000.jpg"] == (b"\xff\xd8\xff", "image/jpeg")


def test_apify_sink_pushes_rows():
    actor = FakeActor()
    sink = ApifySink(actor)
    asyncio.run(sink.push_row({"status": "succeeded"}))
    assert actor.rows == [{"status": "succeeded"}]


def test_apify_sink_charges_in_order_and_skips_zero_counts():
    actor = FakeActor()
    sink = ApifySink(actor)
    plan = pricing.build_charge_plan(6, 4_372_373) + [("video-mb", 0)]
    assert asyncio.run(sink.charge_events(plan)) is False
    assert actor.charge_calls == [("frame-extracted", 6), ("video-mb", 5)]
    assert all(isinstance(count, int) for _, count in actor.charge_calls)


def test_apify_sink_stops_charging_when_limit_is_reached():
    actor = FakeActor(limit_on="frame-extracted")
    sink = ApifySink(actor)
    plan = pricing.build_charge_plan(6, 4_372_373)
    assert asyncio.run(sink.charge_events(plan)) is True
    assert actor.charge_calls == [("frame-extracted", 6)]


def test_apify_sink_reports_limit_after_second_event():
    actor = FakeActor(limit_on="video-mb")
    sink = ApifySink(actor)
    plan = pricing.build_charge_plan(6, 4_372_373)
    assert asyncio.run(sink.charge_events(plan)) is True
    assert actor.charge_calls == [("frame-extracted", 6), ("video-mb", 5)]
