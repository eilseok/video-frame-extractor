"""End-to-end pipeline tests: real HTTP server, real ffmpeg, real ffprobe."""

import asyncio

import pytest

from conftest import FakeSink
from src.main import Options, parse_options, process_video


def run_video(url, raw_options=None, *, sink=None, index=0):
    sink = sink or FakeSink()
    options = parse_options(raw_options or {})
    outcome = asyncio.run(process_video(index, url, options, sink))
    return outcome, sink


SRT_THREE = """1
00:00:00,500 --> 00:00:01,500
Opening shot

2
00:00:02,000 --> 00:00:03,000
Color bars

3
00:00:04,500 --> 00:00:05,500
Test pattern
"""


def test_auto_mode_end_to_end(http_base, sample_path):
    outcome, sink = run_video(f"{http_base}/video.mp4", {"mode": "auto", "frameCount": 6})
    row = outcome.row
    assert row["status"] == "succeeded"
    assert row["error"] is None and row["errorCode"] is None
    assert row["mode"] == "auto"
    assert row["frameCount"] == 6 == len(row["frames"]) == row["framesRequested"]
    assert row["durationSec"] == pytest.approx(7.0, abs=0.05)
    assert (row["width"], row["height"]) == (640, 360)
    assert row["video"]["codec"] == "h264"
    assert row["video"]["fps"] == pytest.approx(24.0, abs=0.01)
    assert row["video"]["sizeBytes"] == sample_path.stat().st_size
    assert row["video"]["bitRate"] > 0

    frames = row["frames"]
    assert [frame["index"] for frame in frames] == list(range(6))
    assert [frame["timestamp"] for frame in frames] == sorted(frame["timestamp"] for frame in frames)
    assert frames[0]["timestamp"] == "00:00:00.000"
    assert frames[0]["sceneScore"] is None
    scene_frames = [frame for frame in frames if frame["sceneScore"] is not None]
    assert len(scene_frames) >= 2
    assert all(frame["sceneScore"] > 0.3 for frame in scene_frames)
    for frame in frames:
        assert frame["sharpness"] > 0
        assert (frame["width"], frame["height"]) == (640, 360)
        assert frame["bytes"] > 0
        assert frame["caption"] is None
        assert frame["url"].startswith("https://kv.test/")
        assert frame["key"].startswith("frames/0/")
        assert frame["key"].endswith(".jpg")
    assert frames[0]["key"] == "frames/0/0001-00-00-00.000.jpg"

    # Every frame plus the contact sheet was stored in the key-value store.
    expected_keys = [frame["key"] for frame in frames] + ["contact-sheet-0.png"]
    assert sorted(sink.saved) == sorted(expected_keys)
    assert all(sink.saved[frame["key"]][1] == "image/jpeg" for frame in frames)
    assert sink.saved["contact-sheet-0.png"][1] == "image/png"
    assert sink.saved["contact-sheet-0.png"][0][:8] == b"\x89PNG\r\n\x1a\n"

    sheet = row["contactSheet"]
    assert sheet is not None
    assert sheet["key"] == "contact-sheet-0.png"
    assert sheet["columns"] == 3 and sheet["rows"] == 2
    assert sheet["bytes"] == len(sink.saved["contact-sheet-0.png"][0])
    assert row["contactSheetUrl"] == sheet["url"]

    billed = row["billed"]
    assert billed["frames"] == 6
    assert billed["sourceMb"] == 1
    assert billed["started"] is True
    assert billed["estimatedUsd"] == pytest.approx(6 * 0.0015 + 1 * 0.00030)
    assert sink.charges == [("frame-extracted", 6), ("video-mb", 1)]
    assert sink.rows == [row]
    assert outcome.limit_reached is False


def test_keyframes_mode_returns_scene_cuts(http_base):
    outcome, sink = run_video(f"{http_base}/video.mp4", {"mode": "keyframes"})
    row = outcome.row
    assert row["status"] == "succeeded"
    times = [frame["timestampSec"] for frame in row["frames"]]
    assert len(times) == 2
    assert times[0] == pytest.approx(2.0, abs=0.1)
    assert times[1] == pytest.approx(4.5, abs=0.1)
    assert all(frame["sceneScore"] > 0.3 for frame in row["frames"])
    assert row["contactSheet"]["columns"] == 2 and row["contactSheet"]["rows"] == 1
    assert sink.charges[0] == ("frame-extracted", 2)


def test_keyframes_mode_with_no_cuts_is_no_frames(http_base):
    outcome, sink = run_video(f"{http_base}/video.mp4", {"mode": "keyframes", "sceneThreshold": 0.9})
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "NO_FRAMES"
    assert row["frames"] == []
    assert sink.charges == []


def test_count_mode_spacing(http_base):
    outcome, _ = run_video(f"{http_base}/video.mp4", {"mode": "count", "frameCount": 4})
    row = outcome.row
    assert row["status"] == "succeeded"
    times = [frame["timestampSec"] for frame in row["frames"]]
    assert times == pytest.approx([0.875, 2.625, 4.375, 6.125], abs=0.01)
    assert all(frame["sceneScore"] is None for frame in row["frames"])


def test_interval_mode(http_base):
    outcome, sink = run_video(
        f"{http_base}/video.mp4", {"mode": "interval", "intervalSeconds": 2}
    )
    row = outcome.row
    assert row["status"] == "succeeded"
    times = [frame["timestampSec"] for frame in row["frames"]]
    assert times == pytest.approx([0.0, 2.0, 4.0, 6.0], abs=0.01)
    assert sink.charges[0] == ("frame-extracted", 4)


def test_timestamps_mode(http_base):
    outcome, _ = run_video(
        f"{http_base}/video.mp4",
        {"mode": "timestamps", "timestamps": ["0", "2.5", "00:00:06.900", "99"]},
    )
    row = outcome.row
    assert row["status"] == "succeeded"
    times = [frame["timestampSec"] for frame in row["frames"]]
    assert times == pytest.approx([0.0, 2.5, 6.9], abs=0.01)
    assert [frame["timestamp"] for frame in row["frames"]] == ["00:00:00.000", "00:00:02.500", "00:00:06.900"]
    assert any("99" in warning for warning in row["warnings"])


def test_timestamps_mode_all_out_of_range_fails_without_charge(http_base):
    outcome, sink = run_video(
        f"{http_base}/video.mp4", {"mode": "timestamps", "timestamps": ["60", "1:30"]}
    )
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "NO_FRAMES"
    assert sink.charges == []


def test_captions_mode_attaches_cue_text(http_base):
    outcome, sink = run_video(
        f"{http_base}/video.mp4", {"mode": "captions", "captionsText": SRT_THREE}
    )
    row = outcome.row
    assert row["status"] == "succeeded"
    assert row["frameCount"] == 3
    frames = row["frames"]
    assert [frame["timestampSec"] for frame in frames] == pytest.approx([1.0, 2.5, 5.0], abs=0.01)
    assert [frame["caption"]["text"] for frame in frames] == ["Opening shot", "Color bars", "Test pattern"]
    assert frames[0]["caption"] == {"startSec": 0.5, "endSec": 1.5, "text": "Opening shot"}
    assert row["contactSheet"]["columns"] == 2 and row["contactSheet"]["rows"] == 2
    assert sink.charges[0] == ("frame-extracted", 3)


def test_captions_mode_without_text_fails_without_charge(http_base):
    outcome, sink = run_video(f"{http_base}/video.mp4", {"mode": "captions", "captionsText": ""})
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "NO_FRAMES"
    assert sink.charges == []


def test_png_format_and_max_width(http_base):
    outcome, sink = run_video(
        f"{http_base}/video.mp4",
        {"mode": "count", "frameCount": 1, "imageFormat": "png", "maxWidth": 320},
    )
    row = outcome.row
    assert row["status"] == "succeeded"
    frame = row["frames"][0]
    assert (frame["width"], frame["height"]) == (320, 180)
    assert frame["key"].endswith(".png")
    data, content_type = sink.saved[frame["key"]]
    assert content_type == "image/png"
    assert data[:8] == b"\x89PNG\r\n\x1a\n"


def test_webp_format(http_base):
    outcome, sink = run_video(
        f"{http_base}/video.mp4",
        {"mode": "count", "frameCount": 1, "imageFormat": "webp", "maxWidth": 160},
    )
    row = outcome.row
    frame = row["frames"][0]
    assert frame["key"].endswith(".webp")
    assert (frame["width"], frame["height"]) == (160, 90)
    data, content_type = sink.saved[frame["key"]]
    assert content_type == "image/webp"
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def test_original_resolution_when_max_width_is_zero(http_base):
    outcome, _ = run_video(
        f"{http_base}/video.mp4", {"mode": "count", "frameCount": 1, "maxWidth": 0}
    )
    frame = outcome.row["frames"][0]
    assert (frame["width"], frame["height"]) == (640, 360)


def test_contact_sheet_can_be_disabled(http_base):
    outcome, sink = run_video(
        f"{http_base}/video.mp4", {"mode": "count", "frameCount": 2, "contactSheet": False}
    )
    row = outcome.row
    assert row["status"] == "succeeded"
    assert row["contactSheet"] is None
    assert row["contactSheetUrl"] is None
    assert "contact-sheet-0.png" not in sink.saved
    assert len(sink.saved) == 2


def test_window_limits_frames(http_base):
    outcome, _ = run_video(
        f"{http_base}/video.mp4",
        {"mode": "count", "frameCount": 4, "startTimeSec": 2.0, "endTimeSec": 5.0},
    )
    row = outcome.row
    times = [frame["timestampSec"] for frame in row["frames"]]
    assert times == pytest.approx([2.375, 3.125, 3.875, 4.625], abs=0.01)


def test_404_url_is_head_failed_and_free(http_base):
    outcome, sink = run_video(f"{http_base}/missing.mp4")
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "HEAD_FAILED"
    assert row["error"]["code"] == "HEAD_FAILED"
    assert row["frames"] == [] and row["frameCount"] == 0
    assert row["billed"]["frames"] == 0 and row["billed"]["started"] is False
    assert sink.charges == []
    assert len(sink.saved) == 0
    assert sink.rows == [row]


def test_html_page_is_not_video_and_free(http_base):
    outcome, sink = run_video(f"{http_base}/page.html")
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "NOT_VIDEO"
    assert sink.charges == []


def test_video_content_type_with_html_body_is_decode_failed(http_base):
    outcome, sink = run_video(f"{http_base}/fake-video.mp4")
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "DECODE_FAILED"
    assert sink.charges == []


def test_too_large_source_is_skipped_and_free(http_base):
    outcome, sink = run_video(f"{http_base}/huge.mp4")
    row = outcome.row
    assert row["status"] == "skipped"
    assert row["errorCode"] == "TOO_LARGE"
    assert sink.charges == []


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=abc123",
        "https://youtu.be/abc123",
        "https://www.tiktok.com/@someone/video/123",
        "https://vimeo.com/12345",
    ],
)
def test_platform_links_are_rejected_without_any_charge(http_base, url):
    outcome, sink = run_video(url)
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "UNSUPPORTED_PLATFORM_PAGE"
    assert "not supported" in row["errorMessage"]
    assert sink.charges == []
    assert sink.saved == {}


@pytest.mark.parametrize("url", ["ftp://example.com/a.mp4", "example.com/a.mp4", "", "https://"])
def test_invalid_urls_are_rejected_without_charge(http_base, url):
    outcome, sink = run_video(url)
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "INVALID_URL"
    assert sink.charges == []


def test_limit_reached_flag_is_returned(http_base):
    sink = FakeSink(limit_after_charge=True)
    outcome, _ = run_video(
        f"{http_base}/video.mp4", {"mode": "count", "frameCount": 2}, sink=sink
    )
    assert outcome.row["status"] == "succeeded"
    assert outcome.limit_reached is True
    assert sink.charges == [("frame-extracted", 2), ("video-mb", 1)]


def test_unexpected_exception_becomes_internal_error_row(http_base, monkeypatch):
    from src import extract

    original = extract.run_ffprobe

    def boom(src, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(extract, "run_ffprobe", boom)
    outcome, sink = run_video(f"{http_base}/video.mp4")
    row = outcome.row
    assert row["status"] == "failed"
    assert row["errorCode"] == "INTERNAL"
    assert "boom" in row["errorMessage"]
    assert sink.charges == []
    monkeypatch.setattr(extract, "run_ffprobe", original)


def test_direct_options_object_can_be_used_with_custom_limit(http_base):
    # Options built directly (not from parse_options) still work.
    sink = FakeSink()
    options = Options(mode="count", frame_count=1, contact_sheet=False)
    outcome = asyncio.run(process_video(3, f"{http_base}/video.mp4", options, sink))
    row = outcome.row
    assert row["status"] == "succeeded"
    assert row["frames"][0]["key"].startswith("frames/3/")
    assert sink.charges[0] == ("frame-extracted", 1)
