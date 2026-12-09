"""HTTP server that streams local media files (with Range support) and subtitles to the TV."""
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

from . import config, dlna, transcoder

log = logging.getLogger(__name__)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        conn, addr = super().get_request()
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        return conn, addr

DLNA_FLAGS = "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"
DLNA_LIVE_FLAGS = "DLNA.ORG_OP=00;DLNA.ORG_CI=1;DLNA.ORG_FLAGS=01500000000000000000000000000000"

MIME_TYPES = {
    ".mkv": "video/x-mkv", ".mp4": "video/mp4", ".m4v": "video/mp4",
    ".avi": "video/x-msvideo", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
    ".mov": "video/quicktime", ".webm": "video/webm", ".wmv": "video/x-ms-wmv",
    ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".flv": "video/x-flv",
}
VIDEO_EXTENSIONS = tuple(MIME_TYPES)


_SRT_TS_COMMA_RE = re.compile(r"(\d{1,2}:\d{2}:\d{2}),(\d{3})")


def srt_to_vtt(srt_bytes: bytes) -> bytes:
    """Convert UTF-8 SRT bytes to WebVTT (.vtt) for Google Chromecast."""
    if not srt_bytes:
        return b"WEBVTT\n\n"
    text = srt_bytes.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    vtt = "WEBVTT\n\n" + _SRT_TS_COMMA_RE.sub(r"\1.\2", text)
    return vtt.encode("utf-8")


class MediaEntry:
    def __init__(self, path, srt_bytes=None):
        self.path = path
        self.ext = os.path.splitext(path)[1].lower()
        self.mime = MIME_TYPES.get(self.ext, "video/mpeg")
        self.size = os.path.getsize(path)
        if srt_bytes:
            from . import subtitles
            srt_bytes = subtitles.clean_srt_for_tv(srt_bytes)
        self.srt_bytes = srt_bytes
        self.token = secrets.token_hex(12)


_MAX_TIMESHIFT_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB safety cap


def _align_ts_offset(fh, offset: int) -> int:
    """Align a byte offset to the nearest MPEG-TS 188-byte sync packet (0x47)."""
    offset = max(0, (int(offset) // 188) * 188)
    fh.seek(offset)
    probe = fh.read(188 * 4)
    for i in range(len(probe) - 188):
        if probe[i] == 0x47 and probe[i + 188] == 0x47:
            return offset + i
    return offset


class LiveEntry:
    """Live TV stream backed by a continuous rolling MPEG-TS timeshift file for instant rewind & LIVE jump."""

    def __init__(self, stream_url: str, title: str = "Live TV", fmt: str = "ts"):
        self.url = stream_url
        self.title = title or "Live TV"
        self.fmt = fmt if fmt in ("ts", "mp4", "hls") else "ts"
        self.mime = (
            "application/x-mpegURL" if self.fmt == "hls"
            else ("video/mp4" if self.fmt == "mp4" else "video/mp2t")
        )
        self.token = secrets.token_hex(12)
        ts_dir = os.path.join(config.CACHE_DIR, "timeshift")
        os.makedirs(ts_dir, exist_ok=True)
        self.file_path = os.path.join(ts_dir, f"{self.token}.{self.fmt}")
        self.hls_dir = os.path.join(config.CACHE_DIR, "hls", self.token) if self.fmt == "hls" else ""
        if self.hls_dir:
            os.makedirs(self.hls_dir, exist_ok=True)
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._proc = None
        self._writer_thread = None
        self.started_at = 0.0
        self.bytes_written = 0
        self.eof = False
        self.index: list[tuple[float, int]] = [(0.0, 0)]  # (elapsed_sec, byte_offset)

    def ensure_started(self, ffmpeg: str):
        with self._lock:
            if self._writer_thread is not None or self._stop_ev.is_set():
                return
            url_low = self.url.lower()
            is_http = url_low.startswith(("http://", "https://"))
            cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
            if is_http:
                cmd += [
                    "-user_agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                    "-http_persistent", "1",
                    "-rw_timeout", "15000000",
                    "-reconnect", "1",
                    "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "5",
                ]
                if "m3u8" in url_low:
                    cmd += ["-live_start_index", "-3"]
            cmd += [
                "-fflags", "+genpts+igndts+discardcorrupt",
                "-i", self.url,
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                "-af", "aresample=async=1:first_pts=0",
                "-avoid_negative_ts", "make_zero",
                "-max_interleave_delta", "0",
            ]
            if self.fmt == "hls":
                cmd += [
                    "-f", "hls",
                    "-hls_time", "2",
                    "-hls_list_size", "6",
                    "-hls_flags", "delete_segments",
                    "-hls_segment_filename", os.path.join(self.hls_dir, "seg_%05d.ts"),
                    os.path.join(self.hls_dir, "index.m3u8"),
                ]
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=_NO_WINDOW,
                )
                self.started_at = time.monotonic()
                return
            elif self.fmt == "mp4":
                cmd += ["-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"]
            else:
                cmd += ["-mpegts_flags", "+resend_headers", "-f", "mpegts", "pipe:1"]
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
            self.started_at = time.monotonic()
            self._writer_thread = threading.Thread(target=self._record_loop, daemon=True)
            self._writer_thread.start()

    def _record_loop(self):
        last_idx_t = 0.0
        try:
            with open(self.file_path, "wb") as out:
                while not self._stop_ev.is_set():
                    chunk = self._proc.stdout.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    out.flush()
                    now = time.monotonic()
                    elapsed = max(0.0, now - self.started_at)
                    with self._lock:
                        self.bytes_written += len(chunk)
                        if elapsed - last_idx_t >= 1.0:
                            self.index.append((elapsed, self.bytes_written))
                            last_idx_t = elapsed
                        if self.bytes_written >= _MAX_TIMESHIFT_BYTES:
                            break
        except OSError:
            pass
        finally:
            with self._lock:
                self.eof = True

    def buffered_seconds(self) -> float:
        with self._lock:
            if not self.started_at:
                return 0.0
            if self.eof and self.index:
                return self.index[-1][0]
            return max(0.0, time.monotonic() - self.started_at)

    def offset_for_second(self, target_sec: float) -> int:
        sec = max(0.0, float(target_sec))
        with self._lock:
            if not self.index:
                return 0
            best_off = 0
            for t, off in self.index:
                if t <= sec:
                    best_off = off
                else:
                    break
            return max(0, min(best_off, self.bytes_written))

    def live_edge_offset(self) -> int:
        buf = self.buffered_seconds()
        return self.offset_for_second(max(0.0, buf - 2.0))

    def stop(self):
        self._stop_ev.set()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except OSError:
                    pass
        try:
            if os.path.isfile(self.file_path):
                os.remove(self.file_path)
        except OSError:
            pass
        if self.hls_dir and os.path.isdir(self.hls_dir):
            shutil.rmtree(self.hls_dir, ignore_errors=True)


class MediaServer:
    def __init__(self, port=8765):
        self.entries = {}
        self.live_entries = {}
        self._live_procs = set()
        self._lock = threading.Lock()
        # Clean up orphaned timeshift / HLS cache files from any previous abrupt exit
        for sub in ("timeshift", "hls"):
            d = os.path.join(config.CACHE_DIR, sub)
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
        handler = self._make_handler()
        for p in (port, port + 1, port + 2, 0):
            try:
                self.httpd = _ExclusiveHTTPServer(("0.0.0.0", p), handler)
                break
            except OSError:
                continue
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        log.info("Media server listening on port %s", self.port)

    def shutdown(self):
        self.stop_live()
        self.httpd.shutdown()

    def stop_live(self):
        with self._lock:
            entries = list(self.live_entries.values())
            self.live_entries.clear()
        for e in entries:
            e.stop()

    # ---------------------------------------------------------- publishing
    def publish(self, path, srt_bytes=None):
        self.stop_live()
        entry = MediaEntry(path, srt_bytes)
        with self._lock:
            self.entries.clear()  # only one item is played at a time
            self.live_entries.clear()
            self.entries[entry.token] = entry
        return entry

    def publish_live(self, stream_url: str, title: str = "Live TV", fmt: str = "ts"):
        self.stop_live()
        entry = LiveEntry(stream_url, title, fmt=fmt)
        with self._lock:
            self.entries.clear()
            self.live_entries.clear()
            self.live_entries[entry.token] = entry
        return entry

    def didl_live(self, entry: LiveEntry, local_ip: str, offset: int | None = None):
        if entry.fmt == "hls":
            media_url = f"http://{local_ip}:{self.port}/hls/{entry.token}/index.m3u8"
        else:
            suffix = f"?offset={max(0, int(offset))}" if offset is not None else ""
            media_url = f"http://{local_ip}:{self.port}/live/{entry.token}.{entry.fmt}{suffix}"
        protocol_info = f"http-get:*:{entry.mime}:{DLNA_LIVE_FLAGS}"
        return media_url, (
            '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            '<item id="0" parentID="-1" restricted="1">'
            f"<dc:title>{escape(entry.title)}</dc:title>"
            "<upnp:class>object.item.videoItem.videoBroadcast</upnp:class>"
            f'<res protocolInfo="{protocol_info}">{escape(media_url)}</res>'
            "</item></DIDL-Lite>"
        )

    def urls(self, entry, local_ip):
        base = f"http://{local_ip}:{self.port}/media/{entry.token}"
        media = f"{base}/video{entry.ext}"
        sub = f"{base}/sub.srt" if entry.srt_bytes else None
        return media, sub

    def didl(self, entry, title, local_ip):
        media_url, sub_url = self.urls(entry, local_ip)
        protocol_info = f"http-get:*:{entry.mime}:{DLNA_FLAGS}"
        sub_xml = ""
        if sub_url:
            u = escape(sub_url)
            sub_xml = (
                f'<res protocolInfo="http-get:*:text/srt:*">{u}</res>'
                f'<sec:CaptionInfoEx sec:type="srt">{u}</sec:CaptionInfoEx>'
                f'<sec:CaptionInfo sec:type="srt">{u}</sec:CaptionInfo>'
            )
        return media_url, (
            '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
            'xmlns:sec="http://www.sec.co.kr/">'
            '<item id="0" parentID="-1" restricted="1">'
            f"<dc:title>{escape(title)}</dc:title>"
            "<upnp:class>object.item.videoItem.movie</upnp:class>"
            f'<res protocolInfo="{protocol_info}" size="{entry.size}">{escape(media_url)}</res>'
            f"{sub_xml}</item></DIDL-Lite>"
        )

    # ---------------------------------------------------------- HTTP handler
    def _make_handler(server_self):  # noqa: N805
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                log.debug("HTTP %s %s", self.client_address[0], fmt % args)

            def _lookup(self):
                m = re.match(r"^/media/([0-9a-f]+)/(video\.\w+|sub\.srt|sub\.vtt)$", self.path)
                if not m:
                    return None, None
                with server_self._lock:
                    entry = server_self.entries.get(m.group(1))
                return entry, m.group(2)

            def _handle(self, body):
                if not dlna.is_lan_ip(self.client_address[0]):
                    self.send_error(403, "Local network access only")
                    return
                parsed = urllib.parse.urlparse(self.path)
                m_hls = re.match(r"^/hls/([0-9a-f]+)/([A-Za-z0-9_.-]+)$", parsed.path)
                if m_hls:
                    with server_self._lock:
                        live_entry = server_self.live_entries.get(m_hls.group(1))
                    if live_entry is None or live_entry.fmt != "hls":
                        self.send_error(404)
                        return
                    self._send_hls_file(live_entry, m_hls.group(2), body)
                    return
                m_live = re.match(r"^/live/([0-9a-f]+)\.(ts|mp4)$", parsed.path)
                if m_live:
                    with server_self._lock:
                        live_entry = server_self.live_entries.get(m_live.group(1))
                    if live_entry is None:
                        self.send_error(404)
                        return
                    qs = urllib.parse.parse_qs(parsed.query)
                    try:
                        start_offset = max(0, int((qs.get("offset") or ["0"])[0]))
                    except ValueError:
                        start_offset = 0
                    self._send_live(live_entry, body, start_offset=start_offset)
                    return
                entry, kind = self._lookup()
                if entry is None:
                    self.send_error(404)
                    return
                if kind in ("sub.srt", "sub.vtt"):
                    if not entry.srt_bytes:
                        self.send_error(404)
                        return
                    is_vtt = (kind == "sub.vtt")
                    payload = srt_to_vtt(entry.srt_bytes) if is_vtt else entry.srt_bytes
                    self.send_response(200)
                    self.send_header("Content-Type", "text/vtt; charset=utf-8" if is_vtt else "text/srt; charset=utf-8")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if body:
                        self.wfile.write(payload)
                    return
                self._send_media(entry, body)

            def _send_media(self, entry, body):
                size = entry.size
                if size <= 0:
                    self.send_error(404)
                    return
                code, start, end = 200, 0, size - 1
                range_hdr = self.headers.get("Range")
                if range_hdr:
                    m = re.match(r"bytes=(\d*)-(\d*)$", range_hdr.strip())
                    if not m or (m.group(1) == "" and m.group(2) == ""):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    s, e = m.groups()
                    if s == "" and e:
                        suffix = int(e)
                        if suffix <= 0:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        start = max(0, size - suffix)
                    else:
                        start = int(s)
                        end = min(int(e), size - 1) if e else size - 1
                    if start >= size or end < start:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    code = 206
                self.send_response(code)
                self.send_header("Content-Type", entry.mime)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                if code == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("transferMode.dlna.org", "Streaming")
                self.send_header("contentFeatures.dlna.org", DLNA_FLAGS)
                if entry.srt_bytes:
                    raw_host = self.headers.get("Host") or f"{self.server.server_address[0]}:{server_self.port}"
                    safe_host = re.sub(r"[^A-Za-z0-9.:\[\]-]", "", raw_host) or f"{self.server.server_address[0]}:{server_self.port}"
                    self.send_header("CaptionInfo.sec", f"http://{safe_host}/media/{entry.token}/sub.srt")
                self.send_header("Connection", "close")
                self.end_headers()
                if not body:
                    return
                remaining = end - start + 1
                try:
                    with open(entry.path, "rb") as f:
                        f.seek(start)
                        while remaining > 0:
                            chunk = f.read(min(1024 * 1024, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    pass

            def _send_hls_file(self, live_entry: LiveEntry, filename: str, body: bool):
                ffmpeg = transcoder.ffmpeg_path()
                if not ffmpeg:
                    self.send_error(503, "FFmpeg not available")
                    return
                if "/" in filename or "\\" in filename or ".." in filename:
                    self.send_error(403)
                    return
                live_entry.ensure_started(ffmpeg)
                fpath = os.path.join(live_entry.hls_dir, filename)
                if filename == "index.m3u8":
                    deadline = time.monotonic() + 8.0
                    while not live_entry._stop_ev.is_set() and time.monotonic() < deadline:
                        if os.path.isfile(fpath) and os.path.getsize(fpath) > 20:
                            break
                        time.sleep(0.1)
                if not os.path.isfile(fpath):
                    self.send_error(404)
                    return
                try:
                    with open(fpath, "rb") as f:
                        data = f.read()
                except OSError:
                    self.send_error(404)
                    return
                ctype = "application/vnd.apple.mpegurl" if filename.endswith(".m3u8") else "video/mp2t"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                if body:
                    try:
                        self.wfile.write(data)
                    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError):
                        pass

            def _send_live(self, live_entry: LiveEntry, body: bool, start_offset: int = 0):
                ffmpeg = transcoder.ffmpeg_path()
                if not ffmpeg:
                    self.send_error(503, "FFmpeg not available")
                    return
                self.send_response(200)
                self.send_header("Content-Type", live_entry.mime)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("transferMode.dlna.org", "Streaming")
                self.send_header("contentFeatures.dlna.org", DLNA_LIVE_FLAGS)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                if not body:
                    return
                live_entry.ensure_started(ffmpeg)
                # Wait briefly for file creation & initial ~1.2 MB pre-buffer (only on initial tune-in)
                deadline = time.monotonic() + 4.0
                target_pre = 1200 * 1024 if start_offset == 0 else start_offset + 256 * 1024
                while not live_entry._stop_ev.is_set() and not live_entry.eof:
                    if os.path.isfile(live_entry.file_path) and live_entry.bytes_written >= target_pre:
                        break
                    if time.monotonic() >= deadline and os.path.isfile(live_entry.file_path) and live_entry.bytes_written > start_offset:
                        break
                    time.sleep(0.05)
                if not os.path.isfile(live_entry.file_path):
                    return
                try:
                    with open(live_entry.file_path, "rb") as fh:
                        aligned = _align_ts_offset(fh, start_offset) if (start_offset > 0 and live_entry.fmt == "ts") else start_offset
                        fh.seek(aligned)
                        while not live_entry._stop_ev.is_set():
                            chunk = fh.read(65536)
                            if chunk:
                                self.wfile.write(chunk)
                                continue
                            if live_entry.eof:
                                break
                            time.sleep(0.05)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError):
                    pass

            def do_OPTIONS(self):
                if not dlna.is_lan_ip(self.client_address[0]):
                    self.send_error(403, "Local network access only")
                    return
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Range, Content-Type")
                self.send_header("Connection", "close")
                self.end_headers()

            def do_HEAD(self):
                self._handle(body=False)

            def do_GET(self):
                self._handle(body=True)

        return Handler
