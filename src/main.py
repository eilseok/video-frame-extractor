"""Video Frame Extractor — Actor orchestration.

The pipeline (`process_video`) is independent of the Apify SDK: it talks to a
`sink` that saves images, pushes dataset rows and applies pay-per-event charges.
`main()` wires the Apify Actor to that pipeline. This keeps the whole pipeline
testable with a local fake sink and real ffmpeg.

Charging policy: nothing is charged unless at least one frame was delivered.
After a video's row is pushed, `frame-extracted` is charged for every saved
frame and `video-mb` for every started megabyte of the source video.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Protocol

from . import captions as captions_lib
from . import extract, pricing, sheet, timeparse

logger = logging.getLogger(__name__)

MODES = ("auto", "keyframes", "count", "interval", "timestamps", "captions")
IMAGE_FORMATS = ("jpg", "png", "webp")
MIME_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}

MAX_URLS = 50
MIN_FRAME_GAP_SEC = 0.15
MIN_WINDOW_SEC = 0.05


# --------------------------------------------------------------------------- #
# Input options
# --------------------------------------------------------------------------- #


@dataclass
class Options:
    mode: str = "auto"
    frame_count: int = 12
    interval_seconds: float = 10.0
    timestamps: list[Any] = field(default_factory=list)
    captions_text: str = ""
    start_time_sec: float | None = None
    end_time_sec: float | None = None
    scene_threshold: float = 0.30
    max_frames_per_video: int = 40
    image_format: str = "jpg"
    max_width: int = 1280
    jpeg_quality: int = 3
    contact_sheet: bool = True
    max_source_size_mb: int = 500


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(high, int(number)))


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(high, number))


def _optional_nonneg_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def parse_options(raw: dict | None) -> Options:
    """Coerce raw Actor input into Options; invalid numbers fall back to defaults."""
    raw = raw if isinstance(raw, dict) else {}
    options = Options()
    mode = raw.get("mode")
    if isinstance(mode, str) and mode.strip().lower() in MODES:
        options.mode = mode.strip().lower()
    options.frame_count = _clamp_int(raw.get("frameCount"), options.frame_count, 1, 100)
    options.interval_seconds = _clamp_float(raw.get("intervalSeconds"), options.interval_seconds, 0.1, 86400.0)
    raw_timestamps = raw.get("timestamps")
    if isinstance(raw_timestamps, (list, tuple)):
        options.timestamps = list(raw_timestamps)
    elif isinstance(raw_timestamps, str):
        options.timestamps = [part.strip() for part in raw_timestamps.split(",") if part.strip()]
    captions_text = raw.get("captionsText")
    options.captions_text = captions_text if isinstance(captions_text, str) else ""
    options.start_time_sec = _optional_nonneg_float(raw.get("startTimeSec"))
    options.end_time_sec = _optional_nonneg_float(raw.get("endTimeSec"))
    options.scene_threshold = _clamp_float(raw.get("sceneThreshold"), options.scene_threshold, 0.05, 0.9)
    options.max_frames_per_video = _clamp_int(raw.get("maxFramesPerVideo"), options.max_frames_per_video, 1, 300)
    image_format = raw.get("imageFormat")
    if isinstance(image_format, str) and image_format.strip().lower() in IMAGE_FORMATS:
        options.image_format = image_format.strip().lower()
    options.max_width = _clamp_int(raw.get("maxWidth"), options.max_width, 0, 4096)
    options.jpeg_quality = _clamp_int(raw.get("jpegQuality"), options.jpeg_quality, 2, 12)
    if isinstance(raw.get("contactSheet"), bool):
        options.contact_sheet = raw["contactSheet"]
    options.max_source_size_mb = _clamp_int(raw.get("maxSourceSizeMb"), options.max_source_size_mb, 10, 3000)
    return options


def parse_video_urls(raw: dict | None) -> list[str]:
    raw = raw if isinstance(raw, dict) else {}
    values = raw.get("videoUrls")
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return []
    urls = [str(value).strip() for value in values if value is not None and str(value).strip()]
    return urls[:MAX_URLS]


# --------------------------------------------------------------------------- #
# Frame planning (pure functions; unit tested)
# --------------------------------------------------------------------------- #


@dataclass
class PlannedFrame:
    time_sec: float
    source: str  # "start" | "scene" | "even" | "interval" | "timestamp" | "caption"
    scene_score: float | None = None
    caption: dict | None = None


def compute_window(duration: float, start: float | None, end: float | None) -> tuple[float, float]:
    """Clamp startTimeSec/endTimeSec to the video and return (win_start, win_end)."""
    win_start = 0.0 if start is None else max(0.0, min(float(start), duration))
    win_end = duration if end is None else max(0.0, min(float(end), duration))
    if win_end - win_start < MIN_WINDOW_SEC:
        raise extract.ExtractionError(
            "NO_FRAMES",
            f"The time window ({win_start:.3f}s - {win_end:.3f}s) is empty for a {duration:.3f}s video.",
        )
    return win_start, win_end


def _safe_time(value: float, win_start: float, win_end: float) -> float:
    """Keep a planned timestamp inside the window and at least 50 ms before its end."""
    value = min(max(value, win_start), win_end)
    if win_end - value < MIN_WINDOW_SEC:
        value = max(win_start, win_end - MIN_WINDOW_SEC)
    return round(max(0.0, value), 3)


def _plan_auto(
    scene_cuts: list[tuple[float, float | None]],
    win_start: float,
    win_end: float,
    target: int,
) -> list[PlannedFrame]:
    chosen: list[PlannedFrame] = [PlannedFrame(_safe_time(win_start, win_start, win_end), "start")]
    ranked = sorted(
        ((float(t), float(score) if score is not None else 0.0) for t, score in scene_cuts),
        key=lambda item: item[1],
        reverse=True,
    )
    for cut_time, score in ranked:
        if len(chosen) >= target:
            break
        if cut_time < win_start - 1e-3 or cut_time > win_end + 1e-3:
            continue
        if cut_time - win_start < MIN_WINDOW_SEC:
            continue
        if all(abs(cut_time - frame.time_sec) >= MIN_FRAME_GAP_SEC for frame in chosen):
            chosen.append(PlannedFrame(_safe_time(cut_time, win_start, win_end), "scene", scene_score=round(score, 4)))
    if len(chosen) < target:
        span = win_end - win_start
        grid = [win_start + (i + 0.5) * span / target for i in range(target)]
        for gap in (MIN_FRAME_GAP_SEC, MIN_FRAME_GAP_SEC / 2, 0.05, 0.02, 0.005):
            if len(chosen) >= target:
                break
            for candidate in grid:
                if len(chosen) >= target:
                    break
                if all(abs(candidate - frame.time_sec) >= gap for frame in chosen):
                    chosen.append(PlannedFrame(_safe_time(candidate, win_start, win_end), "even"))
    chosen.sort(key=lambda frame: frame.time_sec)
    deduped: list[PlannedFrame] = []
    for frame in chosen:
        if deduped and abs(frame.time_sec - deduped[-1].time_sec) < 0.001:
            continue
        deduped.append(frame)
    return deduped[:target]


def plan_frames(
    mode: str,
    *,
    duration: float,
    win_start: float,
    win_end: float,
    frame_count: int = 12,
    interval_seconds: float = 10.0,
    timestamps: list[Any] | None = None,
    cues: list[captions_lib.Cue] | None = None,
    scene_cuts: list[tuple[float, float | None]] | None = None,
    max_frames: int = 40,
) -> tuple[list[PlannedFrame], list[str]]:
    """Turn the mode and its inputs into the list of frame timestamps to extract.

    Raises ExtractionError(NO_FRAMES) when the mode produces 0 frames.
    Returns (planned_frames, warnings).
    """
    warnings: list[str] = []
    max_frames = max(1, int(max_frames))
    timestamps = list(timestamps or [])
    cues = list(cues or [])
    scene_cuts = list(scene_cuts or [])

    if mode == "count":
        count = max(1, min(int(frame_count), max_frames))
        span = win_end - win_start
        frames = [
            PlannedFrame(_safe_time(win_start + (i + 0.5) * span / count, win_start, win_end), "even")
            for i in range(count)
        ]
        return frames, warnings

    if mode == "interval":
        step = float(interval_seconds)
        if not math.isfinite(step) or step <= 0:
            raise extract.ExtractionError("NO_FRAMES", "intervalSeconds must be greater than 0.")
        times: list[float] = []
        current = win_start
        eps = 1e-6
        while current < win_end - eps and len(times) < max_frames:
            times.append(_safe_time(current, win_start, win_end))
            current += step
        if not times:
            raise extract.ExtractionError("NO_FRAMES", "No frame fits in the selected time window at this interval.")
        if current < win_end - eps:
            warnings.append(f"interval mode stopped at maxFramesPerVideo ({max_frames} frames).")
        return [PlannedFrame(value, "interval") for value in times], warnings

    if mode == "timestamps":
        parsed: list[float] = []
        invalid: list[str] = []
        for raw in timestamps:
            value = timeparse.parse_timestamp(raw)
            if value is None:
                invalid.append(str(raw))
                continue
            if value < win_start - 1e-3 or value > win_end + 1e-3:
                warnings.append(
                    f"Timestamp {raw!s} is outside the video range ({win_start:.2f}s - {win_end:.2f}s) and was skipped."
                )
                continue
            safe = _safe_time(value, win_start, win_end)
            if all(abs(safe - previous) >= 0.001 for previous in parsed):
                parsed.append(safe)
        if invalid:
            warnings.append("Invalid timestamps were skipped: " + ", ".join(invalid[:10]))
        if not parsed:
            reason = (
                "no timestamps were provided"
                if not timestamps
                else "none of the timestamps is valid and inside the video range"
            )
            raise extract.ExtractionError("NO_FRAMES", f"timestamps mode produced 0 frames: {reason}.")
        parsed.sort()
        if len(parsed) > max_frames:
            warnings.append(f"Only the first {max_frames} of {len(parsed)} timestamps were used (maxFramesPerVideo).")
            parsed = parsed[:max_frames]
        return [PlannedFrame(value, "timestamp") for value in parsed], warnings

    if mode == "keyframes":
        candidates = [
            (round(float(t), 3), score)
            for t, score in scene_cuts
            if win_start - 1e-3 <= float(t) <= win_end + 1e-3
        ]
        candidates.sort(key=lambda item: item[1] if item[1] is not None else 0.0, reverse=True)
        chosen: list[PlannedFrame] = []
        for cut_time, score in candidates:
            if len(chosen) >= max_frames:
                break
            if all(abs(cut_time - frame.time_sec) >= MIN_FRAME_GAP_SEC for frame in chosen):
                chosen.append(
                    PlannedFrame(
                        _safe_time(cut_time, win_start, win_end),
                        "scene",
                        scene_score=round(float(score), 4) if score is not None else None,
                    )
                )
        if not chosen:
            raise extract.ExtractionError(
                "NO_FRAMES",
                "No scene cuts crossed sceneThreshold in this video. Lower sceneThreshold or use mode auto or count.",
            )
        if len(chosen) >= max_frames and len(candidates) > max_frames:
            warnings.append(f"Only the {max_frames} strongest scene cuts were kept (maxFramesPerVideo).")
        chosen.sort(key=lambda frame: frame.time_sec)
        return chosen, warnings

    if mode == "auto":
        target = max(1, min(int(frame_count), max_frames))
        return _plan_auto(scene_cuts, win_start, win_end, target), warnings

    if mode == "captions":
        usable = [cue for cue in cues if win_start - 1e-6 <= cue.midpoint <= win_end + 1e-6]
        usable.sort(key=lambda cue: (cue.midpoint, cue.start_sec))
        if not usable:
            raise extract.ExtractionError(
                "NO_FRAMES",
                "captions mode produced 0 frames: no caption cue midpoint falls inside the video range. Check captionsText.",
            )
        if len(usable) > max_frames:
            warnings.append(f"Only the first {max_frames} of {len(usable)} caption cues were used (maxFramesPerVideo).")
            usable = usable[:max_frames]
        frames = [
            PlannedFrame(_safe_time(cue.midpoint, win_start, win_end), "caption", caption=cue.as_dict())
            for cue in usable
        ]
        return frames, warnings

    raise extract.ExtractionError("INTERNAL", f"Unknown extraction mode: {mode!r}.")


# --------------------------------------------------------------------------- #
# Dataset rows
# --------------------------------------------------------------------------- #


def _empty_billed() -> dict:
    return {"frames": 0, "sourceMb": 0, "sourceGb": 0.0, "started": False, "estimatedUsd": 0.0}


def error_row(
    url: str | None,
    mode: str,
    code: str,
    message: str,
    *,
    status: str = "failed",
    warnings: list[str] | None = None,
) -> dict:
    """One dataset row describing a URL that produced no frames (never charged)."""
    return {
        "videoUrl": url,
        "status": status,
        "mode": mode,
        "durationSec": None,
        "width": None,
        "height": None,
        "frameCount": 0,
        "framesRequested": 0,
        "frames": [],
        "contactSheetUrl": None,
        "contactSheet": None,
        "errorCode": code,
        "errorMessage": message,
        "error": {"code": code, "message": message},
        "video": None,
        "billed": _empty_billed(),
        "warnings": list(warnings or []),
    }


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #


class Sink(Protocol):
    """Where frames, rows and charges go (Apify in production, a fake in tests)."""

    async def save_bytes(self, key: str, data: bytes, content_type: str) -> str: ...

    async def push_row(self, row: dict) -> None: ...

    async def charge_events(self, charges: list[tuple[str, int]]) -> bool: ...


@dataclass
class ProcessOutcome:
    row: dict
    limit_reached: bool = False


def _io_timeout(size_mb_hint: float) -> float:
    """Timeout for one ffmpeg/ffprobe call, scaled with the source size."""
    return max(120.0, min(1800.0, float(size_mb_hint) * 2.0))


async def process_video(index: int, url: str, options: Options, sink: Sink) -> ProcessOutcome:
    """Process one URL end to end and push exactly one dataset row.

    Never raises for expected failures: the row carries status and error code.
    """
    mode = options.mode
    warnings: list[str] = []

    async def finish(row: dict, limit_reached: bool = False) -> ProcessOutcome:
        await sink.push_row(row)
        return ProcessOutcome(row=row, limit_reached=limit_reached)

    try:
        problem = extract.validate_url(url)
        if problem == "INVALID_URL":
            return await finish(
                error_row(
                    url,
                    mode,
                    "INVALID_URL",
                    "The URL must be an absolute http:// or https:// link to a video file.",
                )
            )
        if problem == "UNSUPPORTED_PLATFORM_PAGE":
            host = extract.platform_host(url) or "this platform"
            return await finish(
                error_row(
                    url,
                    mode,
                    "UNSUPPORTED_PLATFORM_PAGE",
                    f"Links from {host} are not supported: this Actor does not download or scrape platform pages. "
                    "Paste a direct video file link (MP4, MOV, WEBM, MKV, M4V, TS) that you are allowed to process.",
                )
            )

        max_bytes = options.max_source_size_mb * 1_000_000
        probe = extract.probe_source(url, max_bytes=max_bytes)
        size_mb_hint = (probe.content_length or 0) / 1_000_000
        io_timeout = _io_timeout(size_mb_hint)

        meta = extract.run_ffprobe(url, timeout=io_timeout)
        size_bytes = meta.size_bytes or probe.content_length

        win_start, win_end = compute_window(meta.duration_sec, options.start_time_sec, options.end_time_sec)

        scene_cuts: list[tuple[float, float | None]] = []
        cues: list[captions_lib.Cue] = []
        if mode in ("auto", "keyframes"):
            scene_timeout = max(io_timeout, min(1800.0, meta.duration_sec * 3.0 + 60.0))
            scene_cuts = extract.scan_scenes(url, options.scene_threshold, timeout=scene_timeout)
        elif mode == "captions":
            cues = captions_lib.parse_subtitles(options.captions_text)
            if not cues:
                raise extract.ExtractionError(
                    "NO_FRAMES",
                    "captions mode needs valid SRT or VTT text in captionsText (0 cues parsed).",
                )

        planned, plan_warnings = plan_frames(
            mode,
            duration=meta.duration_sec,
            win_start=win_start,
            win_end=win_end,
            frame_count=options.frame_count,
            interval_seconds=options.interval_seconds,
            timestamps=options.timestamps,
            cues=cues,
            scene_cuts=scene_cuts,
            max_frames=options.max_frames_per_video,
        )
        warnings.extend(plan_warnings)

        saved_frames: list[dict] = []
        frame_images: list[bytes] = []
        tmpdir = tempfile.mkdtemp(prefix="vfe-")
        try:
            for position, planned_frame in enumerate(planned):
                out_path = os.path.join(tmpdir, f"frame-{position:04d}.{options.image_format}")
                ok = extract.grab_frame(
                    url,
                    planned_frame.time_sec,
                    out_path,
                    max_width=options.max_width,
                    image_format=options.image_format,
                    quality=options.jpeg_quality,
                    timeout=io_timeout,
                    duration_sec=meta.duration_sec,
                )
                if not ok:
                    warnings.append(
                        f"Frame at {timeparse.format_timestamp(planned_frame.time_sec)} could not be extracted and was skipped."
                    )
                    continue
                try:
                    with open(out_path, "rb") as handle:
                        data = handle.read()
                finally:
                    try:
                        os.remove(out_path)
                    except OSError:
                        pass
                if not data:
                    continue
                stats = sheet.image_stats(data)
                stamp = timeparse.format_timestamp(planned_frame.time_sec)
                key = (
                    f"frames_{index}_{position + 1:04d}-{timeparse.format_key_timestamp(planned_frame.time_sec)}"
                    f".{options.image_format}"
                )
                public_url = await sink.save_bytes(key, data, MIME_TYPES[options.image_format])
                saved_frames.append(
                    {
                        "index": len(saved_frames),
                        "timestampSec": round(float(planned_frame.time_sec), 3),
                        "timestamp": stamp,
                        "sceneScore": planned_frame.scene_score,
                        "sharpness": stats["sharpness"],
                        "key": key,
                        "url": public_url,
                        "width": stats["width"],
                        "height": stats["height"],
                        "bytes": len(data),
                        "caption": planned_frame.caption,
                    }
                )
                frame_images.append(data)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

        if not saved_frames:
            raise extract.ExtractionError("NO_FRAMES", "No frame could be extracted from the video.")

        contact_sheet = None
        if options.contact_sheet:
            try:
                labels = [frame["timestamp"] for frame in saved_frames]
                sheet_bytes, sheet_meta = sheet.build_contact_sheet(frame_images, labels)
                sheet_key = f"contact-sheet-{index}.png"
                sheet_url = await sink.save_bytes(sheet_key, sheet_bytes, "image/png")
                contact_sheet = {
                    "key": sheet_key,
                    "url": sheet_url,
                    "columns": sheet_meta["columns"],
                    "rows": sheet_meta["rows"],
                    "width": sheet_meta["width"],
                    "height": sheet_meta["height"],
                    "bytes": sheet_meta["bytes"],
                }
            except Exception as exc:  # noqa: BLE001 - a sheet failure must not lose the frames
                logger.warning("Contact sheet failed for %s: %s", url, exc)
                warnings.append(f"Contact sheet could not be created: {exc}")

        frame_count = len(saved_frames)
        source_mb = pricing.source_mb_count(size_bytes)
        billed = {
            "frames": frame_count,
            "sourceMb": source_mb,
            "sourceGb": round((size_bytes or 0) / pricing.GB_BYTES, 4),
            "started": True,
            "estimatedUsd": pricing.estimate_user_cost_usd(frame_count, size_bytes or 0),
        }
        row = {
            "videoUrl": url,
            "status": "succeeded",
            "mode": mode,
            "durationSec": meta.duration_sec,
            "width": meta.width,
            "height": meta.height,
            "frameCount": frame_count,
            "framesRequested": len(planned),
            "frames": saved_frames,
            "contactSheetUrl": contact_sheet["url"] if contact_sheet else None,
            "contactSheet": contact_sheet,
            "errorCode": None,
            "errorMessage": None,
            "error": None,
            "video": {
                "durationSec": meta.duration_sec,
                "width": meta.width,
                "height": meta.height,
                "fps": meta.fps,
                "codec": meta.codec,
                "sizeBytes": size_bytes,
                "bitRate": meta.bit_rate,
            },
            "billed": billed,
            "warnings": warnings,
        }
        await sink.push_row(row)

        limit_reached = False
        charge_plan = pricing.build_charge_plan(frame_count, size_bytes)
        if charge_plan:
            try:
                limit_reached = await sink.charge_events(charge_plan)
            except Exception as exc:  # noqa: BLE001 - charging must not crash the run
                logger.warning("Charging failed for %s: %s", url, exc)
                warnings.append(f"Charging failed: {exc}")
        logger.info(
            "video %d succeeded: %d frame(s), %d MB source, est. $%.4f",
            index,
            frame_count,
            source_mb,
            billed["estimatedUsd"],
        )
        return ProcessOutcome(row=row, limit_reached=limit_reached)

    except asyncio.CancelledError:
        raise
    except extract.ExtractionError as exc:
        return await finish(error_row(url, mode, exc.code, exc.message, status=exc.status, warnings=warnings))
    except Exception as exc:  # noqa: BLE001 - unexpected failure becomes an error row
        logger.exception("Unexpected error while processing %s", url)
        message = f"Unexpected error: {type(exc).__name__}: {str(exc)[:300]}"
        return await finish(error_row(url, mode, "INTERNAL", message, warnings=warnings))


# --------------------------------------------------------------------------- #
# Apify wiring
# --------------------------------------------------------------------------- #


class ApifySink:
    """Sink backed by Apify's default key-value store, dataset and PPE charging."""

    def __init__(self, actor: Any) -> None:
        self._actor = actor
        self._store: Any = None

    async def save_bytes(self, key: str, data: bytes, content_type: str) -> str:
        await self._actor.set_value(key, data, content_type=content_type)
        open_store = getattr(self._actor, "open_key_value_store", None)
        if callable(open_store):
            if self._store is None:
                self._store = await open_store()
            get_public_url = getattr(self._store, "get_public_url", None)
            if callable(get_public_url):
                signed_url = await get_public_url(key)
                if signed_url:
                    return str(signed_url)
        configuration = getattr(self._actor, "configuration", None)
        store_id = (
            getattr(configuration, "default_key_value_store_id", None)
            or os.environ.get("ACTOR_DEFAULT_KEY_VALUE_STORE_ID")
            or "default"
        )
        base = (getattr(configuration, "api_public_base_url", None) or "https://api.apify.com").rstrip("/")
        return f"{base}/v2/key-value-stores/{store_id}/records/{urllib.parse.quote(key, safe='')}"

    async def push_row(self, row: dict) -> None:
        await self._actor.push_data(row)

    async def charge_events(self, charges: list[tuple[str, int]]) -> bool:
        limit_reached = False
        for event_name, count in charges:
            if not count or count <= 0:
                continue
            result = await self._actor.charge(event_name=event_name, count=int(count))
            if getattr(result, "event_charge_limit_reached", False):
                limit_reached = True
                break
        return limit_reached


async def main() -> None:
    from apify import Actor  # imported lazily so the pipeline can be tested without the SDK

    async with Actor:
        try:
            raw_input = await Actor.get_input()
        except Exception:  # noqa: BLE001
            raw_input = None
        raw = raw_input if isinstance(raw_input, dict) else {}
        options = parse_options(raw)
        urls = parse_video_urls(raw)
        sink = ApifySink(Actor)

        if not urls:
            row = error_row(
                None,
                options.mode,
                "INVALID_URL",
                "No videoUrls were provided. Paste at least one direct http(s) link to a video file.",
            )
            await sink.push_row(row)
            Actor.log.warning("No videoUrls in input; exiting.")
            return

        limit_reached = False
        stats = {"succeeded": 0, "failed": 0, "skipped": 0, "frames": 0}
        for index, url in enumerate(urls):
            if limit_reached:
                row = error_row(
                    url,
                    options.mode,
                    "USER_LIMIT_REACHED",
                    "Stopped: the run reached the maximum total charge limit (ACTOR_MAX_TOTAL_CHARGE_USD). "
                    "Start a new run to process the remaining URLs.",
                    status="skipped",
                )
                await sink.push_row(row)
                stats["skipped"] += 1
                Actor.log.info("[%d/%d] %s -> skipped (charge limit reached)", index + 1, len(urls), url)
                continue

            outcome = await process_video(index, url, options, sink)
            row = outcome.row
            limit_reached = outcome.limit_reached
            status = row["status"]
            stats[status] = stats.get(status, 0) + 1
            stats["frames"] += int(row.get("frameCount") or 0)
            if status == "succeeded":
                Actor.log.info(
                    "[%d/%d] %s -> succeeded: %d frame(s) requested %d, billed %d frame(s) + %d MB",
                    index + 1,
                    len(urls),
                    url,
                    row["frameCount"],
                    row["framesRequested"],
                    row["billed"]["frames"],
                    row["billed"]["sourceMb"],
                )
            else:
                Actor.log.warning(
                    "[%d/%d] %s -> %s: %s (%s)",
                    index + 1,
                    len(urls),
                    url,
                    status,
                    row.get("errorCode"),
                    row.get("errorMessage"),
                )

        Actor.log.info(
            "Done: %d succeeded, %d failed, %d skipped, %d frame(s) delivered.",
            stats["succeeded"],
            stats["failed"],
            stats["skipped"],
            stats["frames"],
        )


if __name__ == "__main__":
    asyncio.run(main())
