"""Shared fixtures: a tiny local HTTP video server and in-memory sink."""

from __future__ import annotations

import asyncio
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SAMPLE_PATH = REPO_ROOT / "samples" / "sample.mp4"

HTML_PAGE = b"<!doctype html><html><body><h1>This is a web page, not a video</h1></body></html>"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TestVideoServer/1.0"

    def log_message(self, fmt, *args):  # noqa: A003 - silence request logs
        pass

    # -- helpers -----------------------------------------------------------

    def _send(self, status: int, headers: dict[str, str] | None = None, body: bytes = b"", head_only: bool = False) -> None:
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and not head_only:
            self.wfile.write(body)

    def _not_found(self, head_only: bool) -> None:
        self._send(404, {"Content-Type": "text/plain"}, b"not found", head_only)

    def _serve_sample(self, head_only: bool, content_type: str | None = "video/mp4") -> None:
        data = self.server.sample_bytes
        total = len(data)
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            spec = range_header[len("bytes=") :]
            start_text, _, end_text = spec.partition("-")
            start = int(start_text) if start_text else 0
            end = int(end_text) if end_text else total - 1
            end = min(end, total - 1)
            if start > end or start >= total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            chunk = data[start : end + 1]
            headers = {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{total}"}
            if content_type:
                headers["Content-Type"] = content_type
            self.send_response(206)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            if not head_only:
                self.wfile.write(chunk)
            return
        headers = {"Accept-Ranges": "bytes"}
        if content_type:
            headers["Content-Type"] = content_type
        self.send_response(200)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(total))
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    # -- routes ------------------------------------------------------------

    def do_HEAD(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path == "/video.mp4":
            self._serve_sample(head_only=True)
        elif path == "/nocontenttype.mp4":
            self._serve_sample(head_only=True, content_type=None)
        elif path == "/nohead.mp4":
            self._send(405, {"Content-Type": "text/plain"}, b"", head_only=True)
        elif path == "/flaky.mp4":
            self.server.flaky_count += 1
            if self.server.flaky_count == 1:
                self._send(503, {"Content-Type": "text/plain"}, b"", head_only=True)
            else:
                self._serve_sample(head_only=True)
        elif path == "/page.html":
            self._send(200, {"Content-Type": "text/html; charset=utf-8"}, HTML_PAGE, head_only=True)
        elif path == "/fake-video.mp4":
            self._send(200, {"Content-Type": "video/mp4"}, HTML_PAGE, head_only=True)
        elif path == "/huge.mp4":
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", "999999999")
            self.end_headers()
        elif path == "/missing.mp4":
            self._not_found(head_only=True)
        else:
            self._not_found(head_only=True)

    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path == "/video.mp4":
            self._serve_sample(head_only=False)
        elif path == "/nocontenttype.mp4":
            self._serve_sample(head_only=False, content_type=None)
        elif path == "/nohead.mp4":
            self._serve_sample(head_only=False)
        elif path == "/flaky.mp4":
            self._serve_sample(head_only=False)
        elif path == "/huge.mp4":
            self.send_response(206)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Range", "bytes 0-0/999999999")
            self.send_header("Content-Length", "1")
            self.end_headers()
            self.wfile.write(b"\x00")
        elif path == "/page.html":
            self._send(200, {"Content-Type": "text/html"}, HTML_PAGE)
        elif path == "/fake-video.mp4":
            self._send(200, {"Content-Type": "video/mp4"}, HTML_PAGE)
        else:
            self._not_found(head_only=False)


class FakeSink:
    """In-memory sink: records frames, rows and charge calls."""

    def __init__(self, limit_after_charge: bool = False):
        self.saved: dict[str, tuple[bytes, str]] = {}
        self.rows: list[dict] = []
        self.charges: list[tuple[str, int]] = []
        self.limit_after_charge = limit_after_charge

    async def save_bytes(self, key: str, data: bytes, content_type: str) -> str:
        self.saved[key] = (bytes(data), content_type)
        return f"https://kv.test/{key}"

    async def push_row(self, row: dict) -> None:
        self.rows.append(row)

    async def charge_events(self, charges: list[tuple[str, int]]) -> bool:
        self.charges.extend(charges)
        return self.limit_after_charge


@pytest.fixture(scope="session")
def sample_path() -> Path:
    assert SAMPLE_PATH.exists(), f"missing sample video: {SAMPLE_PATH}"
    return SAMPLE_PATH


@pytest.fixture(scope="session")
def http_base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    server.sample_bytes = SAMPLE_PATH.read_bytes()
    server.flaky_count = 0
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def run(coro):
    """Run a coroutine from a sync test."""
    return asyncio.run(coro)
