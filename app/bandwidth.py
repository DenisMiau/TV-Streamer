"""Built-in torrent download manager, streaming priority ('turtle mode'), and .torrent helpers."""
import ctypes
import json
import logging
import os
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

from . import config, torrent_engine

log = logging.getLogger(__name__)

_PASSKEY_RE = re.compile(r"(passkey=)[^&\s\"']+", re.IGNORECASE)


def scrub_secrets(text: str) -> str:
    """Redact sensitive query tokens like passkey=... before logging or showing errors."""
    return _PASSKEY_RE.sub(r"\1***", str(text or ""))


def _bdecode(data: bytes, idx: int = 0, _depth: int = 0):
    """Minimal safe bencode decoder for reading file lengths from .torrent files."""
    if _depth > 32 or idx < 0 or idx >= len(data):
        raise ValueError("Invalid or deeply nested bencode data.")
    c = data[idx:idx + 1]
    if c == b"i":
        end = data.index(b"e", idx + 1)
        return int(data[idx + 1:end]), end + 1
    if c == b"l":
        out, idx = [], idx + 1
        while idx < len(data) and data[idx:idx + 1] != b"e":
            v, idx = _bdecode(data, idx, _depth + 1)
            out.append(v)
        if idx >= len(data):
            raise ValueError("Unterminated bencode list.")
        return out, idx + 1
    if c == b"d":
        out, idx = {}, idx + 1
        while idx < len(data) and data[idx:idx + 1] != b"e":
            k, idx = _bdecode(data, idx, _depth + 1)
            v, idx = _bdecode(data, idx, _depth + 1)
            out[k] = v
        if idx >= len(data):
            raise ValueError("Unterminated bencode dict.")
        return out, idx + 1
    colon = data.index(b":", idx)
    length = int(data[idx:colon])
    start = colon + 1
    if length < 0 or start + length > len(data):
        raise ValueError("Invalid bencode string length.")
    return data[start:start + length], start + length


def expected_torrent_file_sizes(torrents_dir: str) -> dict:
    """Return {lowercase_filename: expected_bytes} from cached .torrent files."""
    sizes = {}
    if not os.path.isdir(torrents_dir):
        return sizes
    try:
        entries = sorted(
            (os.path.join(torrents_dir, n) for n in os.listdir(torrents_dir) if n.lower().endswith(".torrent")),
            key=lambda p: os.path.getmtime(p),
        )
    except OSError:
        return sizes
    for tp in entries[-40:]:
        try:
            with open(tp, "rb") as f:
                meta, _ = _bdecode(f.read(), 0)
            info = meta.get(b"info") if isinstance(meta, dict) else None
            if not isinstance(info, dict):
                continue
            if b"files" in info:
                for fe in info[b"files"]:
                    length = int(fe.get(b"length") or 0)
                    parts = [p.decode("utf-8", "replace") for p in (fe.get(b"path") or [])]
                    if parts and length > 0:
                        sizes[parts[-1].lower()] = length
            elif b"length" in info and b"name" in info:
                name = info[b"name"].decode("utf-8", "replace")
                length = int(info[b"length"] or 0)
                if name and length > 0:
                    sizes[name.lower()] = length
        except Exception:  # noqa: BLE001
            continue
    return sizes


def written_bytes_on_disk(path: str) -> int:
    """Return actual bytes written on disk (handles Windows NTFS sparse pre-allocation)."""
    try:
        logical = os.path.getsize(path)
    except OSError:
        return 0
    if sys.platform == "win32":
        try:
            high = ctypes.c_ulong(0)
            low = ctypes.windll.kernel32.GetCompressedFileSizeW(ctypes.c_wchar_p(path), ctypes.byref(high))
            if low != 0xFFFFFFFF:
                allocated = (high.value << 32) | low
                return min(logical, allocated) if allocated > 0 else logical
        except Exception:  # noqa: BLE001
            pass
    return logical


def open_torrent_file(path: str, save_dir: str = "", settings: dict | None = None):
    """Add a .torrent file directly to the built-in BitTorrent engine."""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Torrent file not found: {path}")
    target_dir = save_dir
    if settings is not None and not (target_dir or "").strip():
        target_dir = torrent_engine._default_download_dir("", settings)
        folders = settings.setdefault("folders", [])
        if target_dir and not any(os.path.normcase(f) == os.path.normcase(target_dir) for f in folders):
            folders.append(target_dir)
            try:
                config.save_settings(settings)
            except OSError:
                pass
    torrent_engine.get_engine().add_torrent_file(path, save_dir=target_dir, settings=settings)


def open_magnet_link(url: str, save_dir: str = "", settings: dict | None = None):
    """Add a magnet: URI directly to the built-in BitTorrent engine."""
    url = (url or "").strip()
    if not url.lower().startswith("magnet:?"):
        raise ValueError("Invalid magnet URI.")
    torrent_engine.get_engine().add_magnet(url, save_dir=save_dir, settings=settings)


def _extract_filename(url: str, headers) -> str:
    cd = headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*=UTF-8''([^;\r\n]+)", cd, re.IGNORECASE)
    if m:
        name = urllib.parse.unquote(m.group(1).strip(' "\''))
    else:
        m = re.search(r'filename="?([^";\r\n]+)"?', cd, re.IGNORECASE)
        if m:
            name = m.group(1).strip(' "\'')
        else:
            path = urllib.parse.urlparse(url).path
            name = urllib.parse.unquote(os.path.basename(path))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(". ")
    ctype = (headers.get("Content-Type") or "").lower()
    if not name:
        name = "download.torrent" if "bittorrent" in ctype else "download.bin"
    elif "bittorrent" in ctype and not name.lower().endswith(".torrent"):
        name += ".torrent"
    return name


def _unique_path(directory: str, filename: str) -> str:
    dest = os.path.join(directory, filename)
    if not os.path.exists(dest):
        return dest
    stem, ext = os.path.splitext(filename)
    for i in range(1, 1000):
        cand = os.path.join(directory, f"{stem} ({i}){ext}")
        if not os.path.exists(cand):
            return cand
    return dest


def _looks_like_torrent(head: bytes) -> bool:
    return head.startswith(b"d") and (
        b"8:announce" in head or b"13:announce-list" in head or b"4:info" in head
    )


def _looks_like_html(head: bytes, content_type: str) -> bool:
    if "text/html" in (content_type or "").lower():
        return True
    s = head.lstrip()[:64].lower()
    return s.startswith(b"<!doctype html") or s.startswith(b"<html")


def download_from_url(url: str, dest_dir: str, progress=None, cancel_event=None, torrent_save_dir: str = "", settings: dict | None = None):
    """Download a .torrent (or file) from http(s) URL into dest_dir, or add a magnet: link directly."""
    url = (url or "").strip()
    if not url:
        raise ValueError("Empty URL.")
    lower = url.lower()
    if lower.startswith("magnet:"):
        open_magnet_link(url, save_dir=torrent_save_dir, settings=settings)
        return "magnet", url
    if not (lower.startswith("http://") or lower.startswith("https://")):
        raise ValueError("URL must start with http://, https://, or magnet:")

    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
        "Accept": "*/*",
    })
    os.makedirs(dest_dir, exist_ok=True)
    tmp_path = None
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            ctype = r.headers.get("Content-Type") or ""
            filename = _extract_filename(r.geturl() or url, r.headers)
            total = int(r.headers.get("Content-Length") or 0)
            max_bytes = 25 * 1024 * 1024  # 25 MB safety cap for .torrent downloads
            if total > max_bytes:
                raise RuntimeError("Fișierul depășește limita de siguranță (25 MB).")
            first_chunk = r.read(256 * 1024)
            if not first_chunk:
                raise RuntimeError("Server returned an empty file.")
            if _looks_like_html(first_chunk, ctype):
                raise RuntimeError("Link-ul duce către o pagină web (sau cere autentificare), nu către un fișier .torrent.")
            is_tor = _looks_like_torrent(first_chunk) or filename.lower().endswith(".torrent") or "bittorrent" in ctype.lower()
            if is_tor and not filename.lower().endswith(".torrent"):
                filename = os.path.splitext(filename)[0] + ".torrent"
            dest = _unique_path(dest_dir, filename)
            tmp_path = dest + ".part"
            done = len(first_chunk)
            with open(tmp_path, "wb") as fh:
                fh.write(first_chunk)
                if progress and total > 0:
                    progress(min(0.99, done / total))
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Download cancelled.")
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > max_bytes:
                        raise RuntimeError("Fișierul depășește limita de siguranță (25 MB).")
                    fh.write(chunk)
                    if progress and total > 0:
                        progress(min(0.99, done / total))
        os.replace(tmp_path, dest)
        tmp_path = None
    except Exception as exc:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        if "passkey=" in str(exc).lower():
            raise RuntimeError(scrub_secrets(str(exc))) from None
        raise

    if progress:
        progress(1.0)
    log.info("Downloaded URL -> %s", dest)
    if dest.lower().endswith(".torrent"):
        open_torrent_file(dest, save_dir=torrent_save_dir, settings=settings)
        return "torrent", dest
    return "file", dest


class BandwidthManager:
    """Controls the built-in BitTorrent engine's speed limits ('turtle mode') and active downloads.

    - Preserves user's manual alt-speed limit (never turns it off if it was already enabled).
    - Uses a cooldown delay (default 120s) before lifting the limit after pause/stop.
    - Exposes torrent listing and pause/resume/alt-speed controls for Desktop & Web Remote.
    """

    def __init__(self, cooldown_seconds=15):
        self._lock = threading.Lock()
        self._active = False
        self._was_manual = False
        self._trans_sid = ""
        self._cooldown = cooldown_seconds
        self._timer = None

    @staticmethod
    def _builtin_url(settings: dict | None = None, start: bool = False) -> str:
        eng = torrent_engine.get_engine()
        if not eng.is_running():
            if start and torrent_engine.is_available():
                eng.ensure_started(settings=settings)
            else:
                return ""
        return eng.base_url

    # ---------------------------------------------------------- streaming priority
    def set_streaming(self, streaming: bool, settings: dict, immediate: bool = False):
        url = self._builtin_url(settings, start=False)
        if not url:
            with self._lock:
                self._cancel_timer_locked()
                self._active = False
                self._was_manual = False
            return

        with self._lock:
            self._cancel_timer_locked()
            if streaming:
                if self._active:
                    return
                self._active = True
            else:
                if not self._active:
                    return
                if not immediate and self._cooldown > 0:
                    snap = dict(settings)
                    self._timer = threading.Timer(self._cooldown, self._delayed_disable, args=(snap,))
                    self._timer.daemon = True
                    self._timer.start()
                    log.info("Streaming priority: will restore speed in %ss", self._cooldown)
                    return
                self._active = False

        self._apply_streaming(streaming, settings)

    def _cancel_timer_locked(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _delayed_disable(self, settings: dict):
        with self._lock:
            self._timer = None
            if not self._active:
                return
            self._active = False
        self._apply_streaming(False, settings)

    def _apply_streaming(self, enable: bool, settings: dict):
        url = self._builtin_url(settings, start=False)
        if not url:
            return
        try:
            if enable:
                already_on = self._get_alt_speed_raw(url)
                with self._lock:
                    self._was_manual = bool(already_on)
                if not already_on:
                    self._set_alt_speed_raw(url, True)
                    log.info("Streaming priority: alt-speed enabled")
                else:
                    log.info("Streaming priority: alt-speed already enabled manually")
            else:
                with self._lock:
                    was_manual = self._was_manual
                    self._was_manual = False
                if was_manual:
                    log.info("Streaming priority: keeping user's manual alt-speed")
                else:
                    self._set_alt_speed_raw(url, False)
                    log.info("Streaming priority: alt-speed disabled")
        except Exception as e:  # noqa: BLE001
            log.warning("Could not toggle built-in speed limit: %s", e)

    # ---------------------------------------------------------- download status & controls
    def status_and_torrents(self, settings: dict):
        """Return {'configured': bool, 'client': 'builtin', 'alt_speed': bool, 'torrents': [...]}."""
        url = self._builtin_url(settings, start=False)
        if not url:
            return {"configured": False, "client": "builtin", "alt_speed": False, "torrents": []}
        alt = self._get_alt_speed_raw(url)
        torrents = self._transmission_list(url)
        return {"configured": True, "client": "builtin", "alt_speed": alt, "torrents": torrents}

    def toggle_alt_speed(self, settings: dict):
        url = self._builtin_url(settings, start=True)
        if not url:
            raise RuntimeError("Motorul BitTorrent integrat nu este disponibil.")
        current = self._get_alt_speed_raw(url)
        new_val = not current
        self._set_alt_speed_raw(url, new_val)
        with self._lock:
            self._was_manual = new_val
        return new_val

    def control_torrent(self, settings: dict, tid: str, action: str):
        """Pause or resume a torrent by id/hash (action in {'pause', 'resume'})."""
        if action not in ("pause", "resume"):
            raise ValueError(f"Invalid torrent action: {action!r}")
        url = self._builtin_url(settings, start=True)
        if not url:
            raise RuntimeError("Motorul BitTorrent integrat nu este disponibil.")
        method = "torrent-stop" if action == "pause" else "torrent-start"
        tid_val = int(tid) if str(tid).isdigit() else tid
        self._transmission_rpc(url, method, {"ids": [tid_val]})

    def remove_torrent(self, settings: dict, tid: str, delete_data: bool = True):
        """Remove a torrent from the built-in engine (optionally deleting partial files)."""
        url = self._builtin_url(settings, start=True)
        if not url:
            raise RuntimeError("Motorul BitTorrent integrat nu este disponibil.")
        tid_val = int(tid) if str(tid).isdigit() else tid
        self._transmission_rpc(url, "torrent-remove", {"ids": [tid_val], "delete-local-data": bool(delete_data)})

    # ---------------------------------------------------------- Transmission RPC helpers
    def _get_alt_speed_raw(self, url: str) -> bool:
        resp = self._transmission_rpc(url, "session-get", {"fields": ["alt-speed-enabled"]})
        return bool((resp.get("arguments") or {}).get("alt-speed-enabled"))

    def _set_alt_speed_raw(self, url: str, enable: bool):
        self._transmission_rpc(url, "session-set", {"alt-speed-enabled": bool(enable)})

    def set_download_limit(self, settings: dict, mbps: float) -> float:
        """Set manual download speed limit in MB/s (0 = unlimited) on the built-in Transmission daemon."""
        mb = max(0.0, float(mbps or 0.0))
        url = self._builtin_url(settings, start=False)
        if not url:
            return mb
        kbps = int(round(mb * 1000))
        with self._lock:
            self._transmission_rpc(url, "session-set", {
                "speed-limit-down-enabled": kbps > 0,
                "speed-limit-down": kbps if kbps > 0 else 0,
            })
        return mb

    def _transmission_rpc(self, base_url: str, method: str, arguments=None):
        rpc_url = base_url if base_url.endswith("/transmission/rpc") else base_url + "/transmission/rpc"
        body = {"method": method}
        if arguments is not None:
            body["arguments"] = arguments
        payload = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        for _ in range(2):
            if self._trans_sid:
                headers["X-Transmission-Session-Id"] = self._trans_sid
            req = urllib.request.Request(rpc_url, data=payload, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 409:
                    self._trans_sid = e.headers.get("X-Transmission-Session-Id", "")
                    continue
                raise
        return {}

    def _transmission_list(self, base_url: str):
        fields = ["id", "name", "percentDone", "rateDownload", "rateUpload", "status", "eta", "errorString", "trackerStats"]
        resp = self._transmission_rpc(base_url, "torrent-get", {"fields": fields})
        # Transmission status: 0=stopped, 4=downloading, 6=seeding
        out = []
        for t in (resp.get("arguments") or {}).get("torrents") or []:
            st = int(t.get("status", 0))
            paused = st == 0
            pct = round(float(t.get("percentDone") or 0) * 100, 1)
            dl = int(t.get("rateDownload") or 0)
            ul = int(t.get("rateUpload") or 0)
            if pct >= 100 and dl == 0 and ul == 0:
                continue
            err = scrub_secrets((t.get("errorString") or "").strip())
            if not err and pct < 100 and dl == 0:
                for ts in (t.get("trackerStats") or []):
                    if ts.get("hasAnnounced") and not ts.get("lastAnnounceSucceeded"):
                        res_msg = scrub_secrets((ts.get("lastAnnounceResult") or "").strip())
                        if res_msg and res_msg.lower() != "success":
                            err = res_msg
                            break
            out.append({
                "id": str(t.get("id", "")),
                "name": t.get("name", ""),
                "progress": pct,
                "dl_kbs": round(dl / 1024, 1),
                "ul_kbs": round(ul / 1024, 1),
                "eta": int(t.get("eta") or -1),
                "paused": paused,
                "error": err,
            })
        out.sort(key=lambda x: (x["progress"] >= 100, -x["dl_kbs"], x["name"].lower()))
        return out[:20]
