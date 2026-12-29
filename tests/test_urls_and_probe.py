import pytest

from src import extract
from src.extract import ExtractionError, probe_source, validate_url
from src.timeparse import format_timestamp


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=abc123",
        "https://youtu.be/abc123",
        "https://m.youtube.com/watch?v=abc",
        "https://www.tiktok.com/@user/video/123",
        "https://vm.tiktok.com/ZMabc/",
        "https://www.instagram.com/reel/abc/",
        "https://www.facebook.com/watch/?v=123",
        "https://x.com/user/status/123",
        "https://twitter.com/user/status/123",
        "https://vimeo.com/123456",
        "https://www.twitch.tv/videos/123",
        "https://www.netflix.com/watch/123",
        "https://YOUTUBE.COM/watch?v=abc",
    ],
)
def test_platform_page_links_are_rejected(url):
    assert validate_url(url) == "UNSUPPORTED_PLATFORM_PAGE"
    assert extract.platform_host(url) is not None


@pytest.mark.parametrize(
    "url",
    [
        "notyoutube.com/clip.mp4",
        "https://youtube.com.example.net/clip.mp4",
        "https://example.com/video.mp4",
        "http://cdn.example.org/archive/clip.mov?sig=abc",
        "https://storage.googleapis.com/bucket/clip.webm",
    ],
)
def test_direct_file_hosts_and_lookalike_hosts_are_allowed(url):
    result = validate_url(url)
    if "://" in url:
        assert result is None
    else:
        assert result == "INVALID_URL"  # no scheme


@pytest.mark.parametrize(
    "url",
    [None, "", "   ", "ftp://example.com/clip.mp4", "file:///tmp/clip.mp4", "example.com/clip.mp4", "https://", "javascript:alert(1)"],
)
def test_invalid_urls_are_rejected(url):
    assert validate_url(url) == "INVALID_URL"


def test_probe_source_reads_head_headers(http_base, sample_path):
    probe = probe_source(f"{http_base}/video.mp4")
    assert probe.status == 200
    assert probe.content_type == "video/mp4"
    assert probe.content_length == sample_path.stat().st_size
    assert probe.accept_ranges is True


def test_probe_source_404_is_head_failed(http_base):
    with pytest.raises(ExtractionError) as excinfo:
        probe_source(f"{http_base}/missing.mp4")
    assert excinfo.value.code == "HEAD_FAILED"
    assert excinfo.value.retryable is False


def test_probe_source_html_page_is_not_video(http_base):
    with pytest.raises(ExtractionError) as excinfo:
        probe_source(f"{http_base}/page.html")
    assert excinfo.value.code == "NOT_VIDEO"


def test_probe_source_too_large_is_skipped_without_download(http_base):
    with pytest.raises(ExtractionError) as excinfo:
        probe_source(f"{http_base}/huge.mp4", max_bytes=500 * 1_000_000)
    assert excinfo.value.code == "TOO_LARGE"
    assert excinfo.value.status == "skipped"


def test_probe_source_falls_back_to_range_get_when_head_is_rejected(http_base, sample_path):
    probe = probe_source(f"{http_base}/nohead.mp4")
    assert probe.status == 206
    assert probe.content_length == sample_path.stat().st_size
    assert probe.accept_ranges is True


def test_probe_source_retries_once_on_server_error(http_base):
    probe = probe_source(f"{http_base}/flaky.mp4")
    assert probe.status == 200
    assert probe.content_type == "video/mp4"


def test_probe_source_accepts_missing_content_type(http_base, sample_path):
    probe = probe_source(f"{http_base}/nocontenttype.mp4")
    assert probe.content_type == ""
    assert probe.content_length == sample_path.stat().st_size


def test_run_ffprobe_reads_video_metadata(http_base, sample_path):
    meta = extract.run_ffprobe(f"{http_base}/video.mp4")
    assert meta.duration_sec == pytest.approx(7.0, abs=0.05)
    assert (meta.width, meta.height) == (640, 360)
    assert meta.fps == pytest.approx(24.0, abs=0.01)
    assert meta.codec == "h264"
    assert meta.size_bytes == sample_path.stat().st_size
    assert meta.bit_rate and meta.bit_rate > 0


def test_run_ffprobe_on_html_body_is_decode_failed(http_base):
    with pytest.raises(ExtractionError) as excinfo:
        extract.run_ffprobe(f"{http_base}/fake-video.mp4")
    assert excinfo.value.code == "DECODE_FAILED"


def test_run_ffprobe_missing_tool_raises_internal(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ExtractionError) as excinfo:
        extract.run_ffprobe("unused.mp4")
    assert excinfo.value.code == "INTERNAL"


def test_parse_scene_scan_output_pairs_times_and_scores():
    stderr = (
        "[Parsed_metadata_1 @ 0x1] frame:0    pts:24576   pts_time:2\n"
        "[Parsed_metadata_1 @ 0x1] lavfi.scene_score=0.603728\n"
        "[Parsed_metadata_1 @ 0x1] frame:1    pts:55296   pts_time:4.5\n"
        "[Parsed_metadata_1 @ 0x1] lavfi.scene_score=0.780615\n"
    )
    assert extract.parse_scene_scan_output(stderr) == [(2.0, 0.603728), (4.5, 0.780615)]
    assert extract.parse_scene_scan_output("") == []


def test_scan_scenes_finds_hard_cuts_in_sample(http_base):
    cuts = extract.scan_scenes(f"{http_base}/video.mp4", 0.30)
    times = [round(t, 2) for t, _ in cuts]
    assert 2.0 in times
    assert 4.5 in times
    assert len(cuts) == 2
    assert all(score is not None and score > 0.3 for _, score in cuts)


def test_scan_scenes_threshold_too_high_returns_no_cuts(http_base):
    assert extract.scan_scenes(f"{http_base}/video.mp4", 0.9) == []


def test_grab_frame_respects_max_width_and_format(http_base, tmp_path):
    from PIL import Image

    out = tmp_path / "frame.jpg"
    assert extract.grab_frame(f"{http_base}/video.mp4", 2.5, str(out), max_width=320, image_format="jpg", quality=4)
    with Image.open(out) as image:
        assert image.size == (320, 180)
        assert image.format == "JPEG"


def test_grab_frame_zero_max_width_keeps_original_size(http_base, tmp_path):
    from PIL import Image

    out = tmp_path / "orig.png"
    assert extract.grab_frame(f"{http_base}/video.mp4", 1.0, str(out), max_width=0, image_format="png")
    with Image.open(out) as image:
        assert image.size == (640, 360)
        assert image.format == "PNG"


def test_grab_frame_webp_output(http_base, tmp_path):
    from PIL import Image

    out = tmp_path / "frame.webp"
    assert extract.grab_frame(f"{http_base}/video.mp4", 5.5, str(out), max_width=160, image_format="webp")
    with Image.open(out) as image:
        assert image.size == (160, 90)
        assert image.format == "WEBP"


def test_grab_frame_retries_at_end_of_video(http_base, tmp_path):
    out = tmp_path / "end.jpg"
    assert extract.grab_frame(f"{http_base}/video.mp4", 7.0, str(out), duration_sec=7.0)
    assert out.stat().st_size > 0


def test_format_timestamp_matches_frame_naming(http_base):
    assert format_timestamp(0) == "00:00:00.000"
    assert format_timestamp(16.5) == "00:00:16.500"
