"""Checks for the .actor definition files, the README copy and the dataset schema."""

import asyncio
import json
import re
from pathlib import Path

import pytest

from conftest import FakeSink
from src import pricing
from src.main import parse_options, process_video

REPO_ROOT = Path(__file__).resolve().parents[1]
ACTOR_DIR = REPO_ROOT / ".actor"


def load_json(name: str) -> dict:
    return json.loads((ACTOR_DIR / name).read_text(encoding="utf-8"))


def test_actor_json_points_at_existing_files():
    actor = load_json("actor.json")
    assert actor["actorSpecification"] == 1
    assert actor["name"] == "video-frame-extractor"
    assert actor["version"].count(".") >= 1
    for key in ("inputSchema", "outputSchema", "readme", "dockerfile"):
        path = (ACTOR_DIR / actor[key]).resolve()
        assert path.is_file(), f"{key} -> {path}"
    dataset_path = (ACTOR_DIR / actor["storages"]["dataset"]).resolve()
    assert dataset_path.is_file()
    assert actor["defaultMemoryMbytes"] == 2048


def test_actor_title_and_description_fit_store_limits():
    actor = load_json("actor.json")
    assert len(actor["title"]) <= 80, len(actor["title"])
    assert len(actor["description"]) <= 200, len(actor["description"])
    assert "YouTube" not in actor["title"] and "TikTok" not in actor["title"]
    lowered = (actor["title"] + " " + actor["description"]).lower()
    for banned in ("best", "#1", "guaranteed"):
        assert banned not in lowered


def test_input_schema_shape_and_prefill():
    schema = load_json("input_schema.json")
    assert schema["schemaVersion"] == 1
    assert schema["required"] == ["videoUrls"]
    props = schema["properties"]
    expected = {
        "videoUrls",
        "mode",
        "frameCount",
        "intervalSeconds",
        "timestamps",
        "captionsText",
        "startTimeSec",
        "endTimeSec",
        "sceneThreshold",
        "maxFramesPerVideo",
        "imageFormat",
        "maxWidth",
        "jpegQuality",
        "contactSheet",
        "maxSourceSizeMb",
    }
    assert set(props) == expected
    assert props["mode"]["enum"] == ["auto", "keyframes", "count", "interval", "timestamps", "captions"]
    assert props["videoUrls"]["prefill"] == [
        "https://raw.githubusercontent.com/eilseok/video-frame-extractor/main/samples/sample.mp4"
    ]
    assert props["mode"]["prefill"] == "auto"
    assert props["frameCount"]["prefill"] == 6
    assert props["timestamps"]["prefill"] == ["0", "1:30", "00:02:15.500"]
    assert "-->" in props["captionsText"]["prefill"]
    # Apify requires a title and a description on every property.
    for name, prop in props.items():
        assert prop.get("title"), name
        assert prop.get("description"), name
    # The prefilled sample URL must be a direct .mp4 file link, not a platform page.
    assert props["videoUrls"]["prefill"][0].endswith("/samples/sample.mp4")


def test_output_schema_templates():
    schema = load_json("output_schema.json")
    assert schema["actorOutputSchemaVersion"] == 1
    props = schema["properties"]
    assert props["videos"]["template"] == "{{links.apiDefaultDatasetUrl}}/items"
    assert "apiDefaultKeyValueStoreUrl" in props["frames"]["template"]
    assert "apiDefaultKeyValueStoreUrl" in props["contactSheets"]["template"]


def test_pay_per_event_draft_matches_pricing_constants():
    draft = load_json("pay_per_event.json")
    assert set(draft) == {"frame-extracted", "video-mb"}
    assert draft["frame-extracted"]["eventPriceUsd"] == pricing.FRAME_PRICE_USD["FREE"]
    assert draft["video-mb"]["eventPriceUsd"] == pricing.SOURCE_MB_PRICE_USD["FREE"]
    for event in draft.values():
        assert event["eventTitle"] and event["eventDescription"] and event["eventPriceUsd"] > 0


def test_readme_first_screen_mentions_scope_price_and_unsupported_links():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    head = readme[:4000]
    assert "Direct file links only" in head
    assert "not supported" in head
    assert "$1.50 per 1,000 frames" in head
    assert "$0.30 per GB" in head
    assert "Failed videos are free" in head
    for amount in ("$0.021", "$0.036", "$0.120", "$0.216"):
        assert amount in head


def test_readme_numbers_match_pricing_module():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for row in pricing.example_rows():
        assert f"${row['revenueUsd']:.3f}" in readme
        assert f"{round(row['margin'] * 100)}%" in readme


def test_readme_has_no_banned_words_or_hype():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    lowered = readme.lower()
    assert not re.search(r"\bbest\b", lowered)
    assert not re.search(r"\bguaranteed\b", lowered)
    assert "#1" not in readme
    for keyword in ("video frame extractor", "contact sheet", "srt frames", "caption frames", "video rag"):
        assert keyword in lowered


def test_readme_contains_no_private_markers():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    lowered = readme.lower()
    assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", readme)
    assert not re.search(r"\b01\d[ .-]?\d{3,4}[ .-]?\d{4}\b", readme)
    assert ".ts.net" not in lowered
    assert "tailscale" not in lowered
    for marker in ("password", "api_key", "api-key", "bearer "):
        assert marker not in lowered, marker


def _validate_against_dataset_schema(row: dict) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    schema = load_json("dataset_schema.json")["fields"]
    validator = jsonschema.Draft7Validator(schema)
    errors = sorted(validator.iter_errors(row), key=lambda error: error.path)
    assert not errors, [error.message for error in errors]


def test_dataset_schema_accepts_real_success_and_error_rows(http_base):
    sink = FakeSink()
    options = parse_options({"mode": "count", "frameCount": 2})
    outcome = asyncio.run(process_video(0, f"{http_base}/video.mp4", options, sink))
    _validate_against_dataset_schema(outcome.row)

    error_sink = FakeSink()
    error_outcome = asyncio.run(process_video(1, f"{http_base}/missing.mp4", options, error_sink))
    _validate_against_dataset_schema(error_outcome.row)

    youtube_outcome = asyncio.run(process_video(2, "https://youtu.be/abc", options, FakeSink()))
    _validate_against_dataset_schema(youtube_outcome.row)


def test_dockerfile_uses_python_312_base_and_ffmpeg():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM apify/actor-python:3.12" in dockerfile
    assert "apt-get install" in dockerfile and "ffmpeg" in dockerfile
    assert 'CMD ["python", "-m", "src"]' in dockerfile
    requirements = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "apify" in requirements and "Pillow" in requirements
