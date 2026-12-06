"""HTTP server that streams local media files (with Range support) and subtitles to the TV."""
import logging
import os
import re
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

from . import dlna

log = logging.getLogger(__name__)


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

MIME_TYPES = {
    ".mkv": "video/x-mkv", ".mp4": "video/mp4", ".m4v": "video/mp4",
    ".avi": "video/x-msvideo", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
    ".mov": "video/quicktime", ".webm": "video/webm", ".wmv": "video/x-ms-wmv",
    ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".flv": "video/x-flv",
}
VIDEO_EXTENSIONS = tuple(MIME_TYPES)


class MediaEntry:
    def __init__(self, path, srt_bytes=None):
        self.path = path
        self.ext = os.path.splitext(path)[1].lower()
        self.mime = MIME_TYPES.get(self.ext, "video/mpeg")
        self.size = os.path.getsize(path)
        self.srt_bytes = srt_bytes
        self.token = secrets.token_hex(12)


class MediaServer:
    def __init__(self, port=8765):
        self.entries = {}
        self._lock = threading.Lock()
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
        self.httpd.shutdown()

    # ---------------------------------------------------------- publishing
    def publish(self, path, srt_bytes=None):
        entry = MediaEntry(path, srt_bytes)
        with self._lock:
            self.entries.clear()  # only one item is played at a time
            self.entries[entry.token] = entry
        return entry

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
                m = re.match(r"^/media/([0-9a-f]+)/(video\.\w+|sub\.srt)$", self.path)
                if not m:
                    return None, None
                with server_self._lock:
                    entry = server_self.entries.get(m.group(1))
                return entry, m.group(2)

            def _handle(self, body):
                if not dlna.is_lan_ip(self.client_address[0]):
                    self.send_error(403, "Local network access only")
                    return
                entry, kind = self._lookup()
                if entry is None:
                    self.send_error(404)
                    return
                if kind == "sub.srt":
                    if not entry.srt_bytes:
                        self.send_error(404)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/srt; charset=utf-8")
                    self.send_header("Content-Length", str(len(entry.srt_bytes)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if body:
                        self.wfile.write(entry.srt_bytes)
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

            def do_HEAD(self):
                self._handle(body=False)

            def do_GET(self):
                self._handle(body=True)

        return Handler
