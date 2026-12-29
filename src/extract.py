"""HTTP source probing and ffmpeg / ffprobe wrappers.

Only user-provided direct video file URLs are fetched. This module never
touches platform pages (YouTube, TikTok, ...): those hosts are rejected before
any network request is made.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

logger = logging.getLogger(__name__)

USER_AGENT = "ApifyVideoFrames/1.0"

# Public blocklist of platform page hosts (never supported).
PLATFORM_HOSTS = (
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "x.com",
    "twitter.com",
    "vimeo.com",
    "twitch.tv",
    "netflix.com",
)

# Direct video file extensions the Actor is designed for (informational only;
# the Content-Type and ffprobe decide what is really a video).
SUPPORTED_EXTENSIONS = ("mp4", "mov", "webm", "mkv", "m4v", "ts")

_ACCEPTED_CONTENT_TYPES = {
    "application/octet-stream",
    "binary/octet-stream",
    "application/mp4",
    "application/x-matroska",
    "application/webm",
}


class ExtractionError(Exception):
    """A handled failure that becomes an error row in the dataset."""

    def __init__(self, code: str, message: str, *, status: str = "failed", retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable


def _tail(text: str | None, limit: int = 500) -> str:
    value = (text or "").strip().replace("\r", "")
    return value[-limit:] if len(value) > limit else value


# --------------------------------------------------------------------------- #
# URL validation
# --------------------------------------------------------------------------- #


def is_platform_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    host = hostname.strip().lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in PLATFORM_HOSTS)


def platform_host(url: str) -> str | None:
    """Return the host name when `url` points at a blocked platform, else None."""
    try:
        host = urllib.parse.urlsplit(url).hostname
    except ValueError:
        return None
    return host if is_platform_host(host) else None


def url_host(url: str) -> str | None:
    try:
        return urllib.parse.urlsplit(url).hostname
    except ValueError:
        return None


def validate_url(url: str | None) -> str | None:
    """Return an error code for an unusable URL, or None when it is acceptable."""
    if not url or not isinstance(url, str):
        return "INVALID_URL"
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return "INVALID_URL"
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return "INVALID_URL"
    if is_platform_host(parsed.hostname):
        return "UNSUPPORTED_PLATFORM_PAGE"
    return None


# --------------------------------------------------------------------------- #
# HTTP probing
# --------------------------------------------------------------------------- #


@dataclass
class SourceProbe:
    url: str
    final_url: str
    status: int
    content_type: str
    content_length: int | None
    accept_ranges: bool = False


def _content_type_allowed(content_type: str) -> bool:
    if not content_type:
        return True  # no header: let ffprobe decide
    if content_type.startswith("video/"):
        return True
    return content_type in _ACCEPTED_CONTENT_TYPES


def _parse_content_range_total(value: str | None) -> int | None:
    if not value:
        return None
    match = re.search(r"/(\d+)\s*$", value)
    return int(match.group(1)) if match else None


def _header_content_type(headers) -> str:
    raw = headers.get("Content-Type")
    return raw.split(";")[0].strip().lower() if raw else ""


def _header_int(headers, name: str) -> int | None:
    raw = headers.get(name)
    if raw is None:
        return None
    text = str(raw).strip()
    return int(text) if text.isdigit() else None


def _check_probe_limits(content_type: str, size: int | None, max_bytes: int | None) -> None:
    if not _content_type_allowed(content_type):
        raise ExtractionError(
            "NOT_VIDEO",
            f"The URL returned Content-Type '{content_type}', which is not a video file. "
            "Use a direct link to an MP4, MOV, WEBM, MKV, M4V or TS file.",
        )
    if max_bytes is not None and size is not None and size > max_bytes:
        raise ExtractionError(
            "TOO_LARGE",
            f"The source file is {size / 1_000_000:.1f} MB, above the maxSourceSizeMb limit of {max_bytes // 1_000_000} MB.",
            status="skipped",
        )


def _probe_with_range_get(url: str, *, timeout: float, max_bytes: int | None) -> SourceProbe:
    """Fallback for servers that reject HEAD (400/403/405/501) with a 1-byte range GET."""
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            headers = response.headers
            final_url = response.geturl()
            response.read(1)
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        exc.close()
        raise ExtractionError("HEAD_FAILED", f"HEAD was rejected and a range GET returned HTTP {status_code}.", retryable=status_code >= 500)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ExtractionError("HEAD_FAILED", f"Range GET failed: {exc}", retryable=True)
    content_type = _header_content_type(headers)
    size = None
    if status == 206:
        size = _parse_content_range_total(headers.get("Content-Range"))
    if size is None and status == 200:
        size = _header_int(headers, "Content-Length")
    _check_probe_limits(content_type, size, max_bytes)
    return SourceProbe(
        url=url,
        final_url=final_url,
        status=status,
        content_type=content_type,
        content_length=size,
        accept_ranges=status == 206,
    )


def _probe_once(url: str, *, max_bytes: int | None, timeout: float) -> SourceProbe:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            headers = response.headers
            final_url = response.geturl()
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        exc.close()
        if status_code in (400, 403, 405, 501):
            return _probe_with_range_get(url, timeout=timeout, max_bytes=max_bytes)
        raise ExtractionError(
            "HEAD_FAILED",
            f"HEAD {url} returned HTTP {status_code}.",
            retryable=status_code >= 500 or status_code == 429,
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ExtractionError("HEAD_FAILED", f"HEAD {url} failed: {exc}", retryable=True)
    if status not in (200, 206):
        raise ExtractionError("HEAD_FAILED", f"HEAD {url} returned HTTP {status}.")
    content_type = _header_content_type(headers)
    size = _header_int(headers, "Content-Length")
    _check_probe_limits(content_type, size, max_bytes)
    return SourceProbe(
        url=url,
        final_url=final_url,
        status=status,
        content_type=content_type,
        content_length=size,
        accept_ranges=status == 206 or "bytes" in (headers.get("Accept-Ranges") or "").lower(),
    )


def probe_source(url: str, *, max_bytes: int | None = None, timeout: float = 30.0, retries: int = 1) -> SourceProbe:
    """Check that `url` is a reachable direct video file (HEAD, with 1 retry on network errors)."""
    last_error: ExtractionError | None = None
    for _ in range(max(0, retries) + 1):
        try:
            return _probe_once(url, max_bytes=max_bytes, timeout=timeout)
        except ExtractionError as exc:
            if exc.code != "HEAD_FAILED" or not exc.retryable:
                raise
            last_error = exc
    assert last_error is not None
    raise last_error


# --------------------------------------------------------------------------- #
# ffprobe / ffmpeg
# --------------------------------------------------------------------------- #


@dataclass
class VideoMeta:
    duration_sec: float
    width: int
    height: int
    fps: float | None
    codec: str | None
    size_bytes: int | None
    bit_rate: int | None


def _to_float(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _to_int(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _parse_rate(value: str | None) -> float | None:
    if not value:
        return None
    text = str(value).strip()
    if "/" in text:
        numerator, _, denominator = text.partition("/")
        top, bottom = _to_float(numerator), _to_float(denominator)
        if top is None or bottom is None or bottom == 0 or top <= 0:
            return None
        return round(top / bottom, 3)
    parsed = _to_float(text)
    return round(parsed, 3) if parsed is not None and parsed > 0 else None


def run_ffprobe(src: str, *, timeout: float = 120.0) -> VideoMeta:
    """Read duration, dimensions, fps and codec of `src` (URL or local path)."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        src,
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise ExtractionError("INTERNAL", "ffprobe is not installed in this environment.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError("DOWNLOAD_STALL", f"ffprobe timed out after {timeout:.0f}s.") from exc
    if proc.returncode != 0:
        raise ExtractionError("DECODE_FAILED", f"ffprobe could not read the video: {_tail(proc.stderr)}")
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ExtractionError("DECODE_FAILED", "ffprobe returned invalid JSON.") from exc

    video_stream = None
    for stream in data.get("streams") or []:
        if stream.get("codec_type") != "video":
            continue
        if (stream.get("disposition") or {}).get("attached_pic"):
            continue  # cover art in an audio file
        video_stream = stream
        break
    if video_stream is None:
        raise ExtractionError("NOT_VIDEO", "No video stream was found. The file is not a supported video.")

    width = _to_int(video_stream.get("width")) or 0
    height = _to_int(video_stream.get("height")) or 0
    if width <= 0 or height <= 0:
        raise ExtractionError("NOT_VIDEO", "The video stream has no usable width or height.")

    fmt = data.get("format") or {}
    duration = _to_float(fmt.get("duration"))
    if duration is None:
        duration = _to_float(video_stream.get("duration"))
    if duration is None or duration <= 0:
        raise ExtractionError("DURATION_INVALID", "Could not determine a positive video duration.")

    return VideoMeta(
        duration_sec=round(duration, 3),
        width=width,
        height=height,
        fps=_parse_rate(video_stream.get("avg_frame_rate")) or _parse_rate(video_stream.get("r_frame_rate")),
        codec=video_stream.get("codec_name"),
        size_bytes=_to_int(fmt.get("size")),
        bit_rate=_to_int(fmt.get("bit_rate")) or _to_int(video_stream.get("bit_rate")),
    )


_PTS_TIME_RE = re.compile(r"pts_time:\s*([0-9]+(?:\.[0-9]+)?)")
_SCENE_SCORE_RE = re.compile(r"lavfi\.scene_score=([0-9]*\.?[0-9]+)")


def parse_scene_scan_output(text: str) -> list[tuple[float, float | None]]:
    """Parse `select + metadata=print` stderr into [(seconds, scene score)]."""
    cuts: list[tuple[float, float | None]] = []
    pending_time: float | None = None
    for line in (text or "").splitlines():
        time_match = _PTS_TIME_RE.search(line)
        if time_match:
            pending_time = float(time_match.group(1))
            continue
        score_match = _SCENE_SCORE_RE.search(line)
        if score_match and pending_time is not None:
            cuts.append((pending_time, float(score_match.group(1))))
            pending_time = None
    return cuts


def scan_scenes(
    src: str,
    threshold: float = 0.30,
    *,
    timeout: float = 600.0,
) -> list[tuple[float, float | None]]:
    """Return scene cuts whose score is above `threshold` as [(seconds, score)].

    One decoding pass: ffmpeg's `select` filter keeps frames whose scene score
    exceeds the threshold and `metadata=print` prints their pts_time and score.
    """
    filter_expr = f"select='gt(scene,{float(threshold):.4f})',metadata=print"
    command = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-i",
        src,
        "-an",
        "-sn",
        "-vf",
        filter_expr,
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise ExtractionError("INTERNAL", "ffmpeg is not installed in this environment.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError("DOWNLOAD_STALL", f"Scene scan timed out after {timeout:.0f}s.") from exc
    if proc.returncode != 0:
        raise ExtractionError("DECODE_FAILED", f"Scene scan failed: {_tail(proc.stderr)}")

    best: dict[float, float | None] = {}
    for seconds, score in parse_scene_scan_output(proc.stderr or ""):
        key = round(seconds, 3)
        if key not in best or (score or 0.0) > (best[key] or 0.0):
            best[key] = score
    return sorted(best.items())


def _output_args(image_format: str, quality: int) -> list[str]:
    fmt = (image_format or "jpg").lower()
    if fmt == "png":
        return []
    if fmt == "webp":
        # jpegQuality is 2 (best) .. 12 (smallest); map it to a WebP 10..100 quality.
        webp_quality = max(10, min(100, 100 - (int(quality) - 2) * 8))
        return ["-c:v", "libwebp", "-quality", str(webp_quality)]
    return ["-q:v", str(int(quality))]


def grab_frame(
    src: str,
    time_sec: float,
    out_path: str,
    *,
    max_width: int = 1280,
    image_format: str = "jpg",
    quality: int = 3,
    timeout: float = 120.0,
    duration_sec: float | None = None,
) -> bool:
    """Extract one frame at `time_sec` into `out_path`. Returns True on success.

    Tries a fast input seek (`-ss` before `-i`, which uses HTTP range requests),
    then an accurate seek, then a fast seek at (duration - 0.1s) for timestamps
    that land on or past the last frame.
    """
    scale_filter = f"scale='min(iw,{int(max_width)})':-2" if max_width and max_width > 0 else None
    attempts: list[tuple[str, float]] = [("fast", time_sec), ("accurate", time_sec)]
    if duration_sec and duration_sec > 0.2:
        attempts.append(("fast", max(0.0, duration_sec - 0.1)))

    for mode, target in attempts:
        if os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass
        command = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error", "-y"]
        if mode == "fast":
            command += ["-ss", f"{max(0.0, target):.3f}"]
        command += ["-i", src]
        if mode == "accurate":
            command += ["-ss", f"{max(0.0, target):.3f}"]
        command += ["-frames:v", "1", "-an", "-sn", "-dn"]
        if scale_filter:
            command += ["-vf", scale_filter]
        command += _output_args(image_format, quality)
        command.append(out_path)
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        except FileNotFoundError as exc:
            raise ExtractionError("INTERNAL", "ffmpeg is not installed in this environment.") from exc
        except subprocess.TimeoutExpired as exc:
            raise ExtractionError("DOWNLOAD_STALL", f"Frame extraction timed out after {timeout:.0f}s at {target:.3f}s.") from exc
        if proc.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            return True
        logger.debug("grab_frame (%s) at %.3fs failed: %s", mode, target, _tail(proc.stderr, 200))
    return False
