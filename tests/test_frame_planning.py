import pytest

from src.captions import Cue
from src.extract import ExtractionError
from src.main import (
    Options,
    _safe_time,
    compute_window,
    parse_options,
    parse_video_urls,
    plan_frames,
)

CUTS = [(2.0, 0.60), (4.5, 0.78), (5.9, 0.31)]


def plan(mode, **kwargs):
    params = dict(
        duration=7.0,
        win_start=0.0,
        win_end=7.0,
        frame_count=6,
        interval_seconds=10.0,
        timestamps=[],
        cues=[],
        scene_cuts=[],
        max_frames=40,
    )
    params.update(kwargs)
    return plan_frames(mode, **params)


def test_count_mode_even_spacing_midpoints():
    frames, warnings = plan("count", frame_count=4)
    assert warnings == []
    assert [frame.source for frame in frames] == ["even"] * 4
    assert [frame.time_sec for frame in frames] == pytest.approx([0.875, 2.625, 4.375, 6.125])


def test_count_mode_single_frame_is_window_midpoint():
    frames, _ = plan("count", frame_count=1, win_start=2.0, win_end=6.0)
    assert len(frames) == 1
    assert frames[0].time_sec == pytest.approx(4.0)


def test_count_mode_respects_max_frames():
    frames, _ = plan("count", frame_count=100, max_frames=5)
    assert len(frames) == 5


def test_interval_mode_times_and_cap():
    frames, _ = plan("interval", interval_seconds=2.0, duration=7.0, win_end=7.0)
    assert [frame.time_sec for frame in frames] == pytest.approx([0.0, 2.0, 4.0, 6.0])
    capped, warnings = plan("interval", interval_seconds=1.0, duration=7.0, win_end=7.0, max_frames=3)
    assert len(capped) == 3
    assert warnings


def test_interval_mode_on_52_second_video_gives_six_frames():
    frames, _ = plan("interval", interval_seconds=10.0, duration=52.208, win_end=52.208)
    assert [frame.time_sec for frame in frames] == pytest.approx([0.0, 10.0, 20.0, 30.0, 40.0, 50.0])


def test_interval_mode_rejects_non_positive_step():
    with pytest.raises(ExtractionError) as excinfo:
        plan("interval", interval_seconds=0)
    assert excinfo.value.code == "NO_FRAMES"


def test_timestamps_mode_parses_sorts_and_dedupes():
    frames, warnings = plan(
        "timestamps",
        duration=200.0,
        win_end=200.0,
        timestamps=["1:30", "0", "00:01:30.500", "00:02:15.500", " 0 "],
    )
    assert [frame.time_sec for frame in frames] == pytest.approx([0.0, 90.0, 90.5, 135.5])
    assert warnings == []


def test_timestamps_mode_skips_out_of_range_and_invalid_with_warnings():
    frames, warnings = plan("timestamps", timestamps=["0", "99", "bad", "6.5"])
    assert [frame.time_sec for frame in frames] == pytest.approx([0.0, 6.5])
    assert any("99" in text for text in warnings)
    assert any("bad" in text for text in warnings)


def test_timestamps_mode_all_invalid_raises_no_frames():
    with pytest.raises(ExtractionError) as excinfo:
        plan("timestamps", timestamps=["bad", "200"])
    assert excinfo.value.code == "NO_FRAMES"
    with pytest.raises(ExtractionError):
        plan("timestamps", timestamps=[])


def test_keyframes_mode_picks_strongest_cuts_chronologically():
    frames, _ = plan("keyframes", scene_cuts=CUTS)
    assert [frame.time_sec for frame in frames] == pytest.approx([2.0, 4.5, 5.9])
    assert [frame.scene_score for frame in frames] == pytest.approx([0.60, 0.78, 0.31])
    assert all(frame.source == "scene" for frame in frames)


def test_keyframes_mode_caps_to_max_frames_with_strongest():
    frames, warnings = plan("keyframes", scene_cuts=CUTS, max_frames=1)
    assert [frame.time_sec for frame in frames] == pytest.approx([4.5])
    assert warnings


def test_keyframes_mode_filters_window_and_raises_when_empty():
    frames, _ = plan("keyframes", scene_cuts=CUTS, win_start=3.0, win_end=5.0)
    assert [frame.time_sec for frame in frames] == pytest.approx([4.5])
    with pytest.raises(ExtractionError) as excinfo:
        plan("keyframes", scene_cuts=CUTS, win_start=0.2, win_end=1.5)
    assert excinfo.value.code == "NO_FRAMES"


def test_auto_mode_starts_at_zero_adds_scenes_and_tops_up_evenly():
    frames, _ = plan("auto", frame_count=6, scene_cuts=CUTS)
    assert len(frames) == 6
    times = [frame.time_sec for frame in frames]
    assert times == sorted(times)
    assert frames[0].source == "start"
    assert frames[0].time_sec == 0.0
    scene_times = {round(frame.time_sec, 3) for frame in frames if frame.source == "scene"}
    assert {2.0, 4.5, 5.9} <= scene_times
    assert any(frame.source == "even" for frame in frames)


def test_auto_mode_without_scenes_is_evenly_spaced_from_zero():
    frames, _ = plan("auto", frame_count=4, scene_cuts=[])
    assert len(frames) == 4
    assert frames[0].time_sec == 0.0
    assert [frame.source for frame in frames[1:]] == ["even"] * 3


def test_auto_mode_target_one_returns_start_frame():
    frames, _ = plan("auto", frame_count=1, scene_cuts=CUTS)
    assert len(frames) == 1
    assert frames[0].time_sec == 0.0
    assert frames[0].source == "start"


def test_auto_mode_on_short_video_never_duplicates_timestamps():
    frames, _ = plan("auto", frame_count=10, duration=0.4, win_end=0.4, scene_cuts=[])
    times = [frame.time_sec for frame in frames]
    assert 1 <= len(frames) <= 10
    assert len(times) == len(set(times))
    assert all(0.0 <= value < 0.4 for value in times)


def test_captions_mode_one_frame_per_cue_midpoint_with_caption():
    cues = [
        Cue(index=1, start_sec=1.0, end_sec=4.0, text="First caption"),
        Cue(index=2, start_sec=4.5, end_sec=8.0, text="Second caption"),
        Cue(index=3, start_sec=9.0, end_sec=12.0, text="Beyond the clip"),
    ]
    frames, warnings = plan("captions", cues=cues)
    assert [frame.time_sec for frame in frames] == pytest.approx([2.5, 6.25])
    assert frames[0].caption == {"startSec": 1.0, "endSec": 4.0, "text": "First caption"}
    assert frames[1].caption["text"] == "Second caption"
    assert all(frame.source == "caption" for frame in frames)
    assert warnings == []


def test_captions_mode_caps_and_window_filters():
    cues = [Cue(index=i + 1, start_sec=i, end_sec=i + 1, text=f"cue {i}") for i in range(10)]
    frames, warnings = plan("captions", cues=cues, duration=10.0, win_end=10.0, max_frames=4)
    assert len(frames) == 4
    assert warnings
    windowed, _ = plan("captions", cues=cues, duration=10.0, win_start=4.0, win_end=6.0)
    assert [frame.time_sec for frame in windowed] == pytest.approx([4.5, 5.5])


def test_captions_mode_without_cues_raises_no_frames():
    with pytest.raises(ExtractionError) as excinfo:
        plan("captions", cues=[])
    assert excinfo.value.code == "NO_FRAMES"


def test_compute_window_clamps_to_duration():
    assert compute_window(52.2, None, None) == (0.0, 52.2)
    assert compute_window(52.2, 5.0, 999.0) == (5.0, 52.2)
    assert compute_window(52.2, -3.0, 10.0) == (0.0, 10.0)


def test_compute_window_raises_for_empty_window():
    with pytest.raises(ExtractionError) as excinfo:
        compute_window(10.0, 10.0, 10.0)
    assert excinfo.value.code == "NO_FRAMES"
    with pytest.raises(ExtractionError):
        compute_window(10.0, 12.0, None)


def test_safe_time_keeps_timestamps_off_the_very_end():
    assert _safe_time(7.0, 0.0, 7.0) == pytest.approx(6.95)
    assert _safe_time(-1.0, 0.0, 7.0) == 0.0
    assert _safe_time(3.0, 0.0, 7.0) == 3.0


def test_parse_options_clamps_and_defaults():
    opts = parse_options(
        {
            "mode": "COUNT",
            "frameCount": 9999,
            "intervalSeconds": -5,
            "timestamps": "0, 1:30",
            "captionsText": 123,
            "startTimeSec": -1,
            "endTimeSec": "abc",
            "sceneThreshold": 5,
            "maxFramesPerVideo": 0,
            "imageFormat": "gif",
            "maxWidth": 99999,
            "jpegQuality": 1,
            "contactSheet": "yes",
            "maxSourceSizeMb": 1,
        }
    )
    assert isinstance(opts, Options)
    assert opts.mode == "count"
    assert opts.frame_count == 100
    assert opts.interval_seconds == 0.1
    assert opts.timestamps == ["0", "1:30"]
    assert opts.captions_text == ""
    assert opts.start_time_sec is None
    assert opts.end_time_sec is None
    assert opts.scene_threshold == 0.9
    assert opts.max_frames_per_video == 1
    assert opts.image_format == "jpg"
    assert opts.max_width == 4096
    assert opts.jpeg_quality == 2
    assert opts.contact_sheet is True
    assert opts.max_source_size_mb == 10


def test_parse_options_falls_back_for_bad_mode_and_non_dict():
    assert parse_options({"mode": "nope"}).mode == "auto"
    assert parse_options(None).mode == "auto"
    assert parse_options({"mode": "captions"}).mode == "captions"


def test_parse_video_urls_strips_empty_and_caps_at_50():
    urls = parse_video_urls({"videoUrls": [" https://a.test/1.mp4 ", "", None, "https://b.test/2.mp4"]})
    assert urls == ["https://a.test/1.mp4", "https://b.test/2.mp4"]
    many = parse_video_urls({"videoUrls": [f"https://a.test/{i}.mp4" for i in range(70)]})
    assert len(many) == 50
    assert parse_video_urls({"videoUrls": "https://a.test/1.mp4"}) == ["https://a.test/1.mp4"]
    assert parse_video_urls({}) == []
