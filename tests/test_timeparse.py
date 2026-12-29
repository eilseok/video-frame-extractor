import pytest

from src.timeparse import (
    format_key_timestamp,
    format_timestamp,
    parse_timestamp,
    parse_timestamps,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("90", 90.0),
        ("90.5", 90.5),
        ("0", 0.0),
        ("0.25", 0.25),
        ("1:30", 90.0),
        ("01:30.5", 90.5),
        ("00:01:30.500", 90.5),
        ("00:01:30,500", 90.5),
        ("1:02:03", 3723.0),
        (" 00:02:15.500 ", 135.5),
        ("100:00:00", 360000.0),
    ],
)
def test_parse_timestamp_accepts_seconds_mmss_and_hhmmss(raw, expected):
    assert parse_timestamp(raw) == pytest.approx(expected)


@pytest.mark.parametrize(
    "raw",
    [None, "", "   ", "abc", "-5", "1:60", "1:60:00", "1:2:3:4", "1::2", "1.2.3", "01:30s", "::", True, False, [1], "1:30:70.5"],
)
def test_parse_timestamp_rejects_invalid_values(raw):
    assert parse_timestamp(raw) is None


def test_parse_timestamp_accepts_numbers():
    assert parse_timestamp(0) == 0.0
    assert parse_timestamp(12) == 12.0
    assert parse_timestamp(12.5) == 12.5
    assert parse_timestamp(-1) is None
    assert parse_timestamp(float("nan")) is None
    assert parse_timestamp(float("inf")) is None


def test_format_timestamp_basic():
    assert format_timestamp(0) == "00:00:00.000"
    assert format_timestamp(16.5) == "00:00:16.500"
    assert format_timestamp(90.5) == "00:01:30.500"
    assert format_timestamp(3661.007) == "01:01:01.007"


def test_format_timestamp_rounds_milliseconds_and_clamps_negative():
    assert format_timestamp(59.9996) == "00:01:00.000"
    assert format_timestamp(-3) == "00:00:00.000"
    assert format_timestamp(None) == "00:00:00.000"


def test_format_key_timestamp_is_key_safe():
    assert format_key_timestamp(16.5) == "00-00-16.500"
    assert "/" not in format_key_timestamp(3723.25)
    assert ":" not in format_key_timestamp(3723.25)


def test_parse_timestamps_splits_valid_and_invalid():
    parsed, invalid = parse_timestamps(["0", "bad", "1:30", "3:99"])
    assert parsed == [0.0, 90.0]
    assert invalid == ["bad", "3:99"]


def test_parse_timestamps_handles_empty_input():
    assert parse_timestamps([]) == ([], [])
    assert parse_timestamps(None) == ([], [])
