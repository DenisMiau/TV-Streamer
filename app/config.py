"""Settings persistence and library scanning."""
import hashlib
import json
import os
import threading

from .media_server import VIDEO_EXTENSIONS

_SETTINGS_LOCK = threading.Lock()

APP_NAME = "TV Streamer"
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "TVStreamer")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")

DEFAULTS = {
    "folders": [],
    "last_tv_ip": "",
    "manual_tv_ips": [],
    "preferred_subtitle": "rum",
    "ui_language": "en",
    "ui_theme": "default",
    "auto_play_next": False,
    "start_with_windows": False,
    "minimize_to_tray": False,
    "web_remote_enabled": False,
    "web_remote_port": 8780,
    "embed_subtitles": False,  # Remux chosen subtitle directly into MKV (for Vortex / older TVs)
    "onboarding_done": False,  # First-run Quick Setup & Tour completed/dismissed
    "bug_report_key": "",      # Optional Web3Forms access key or Formspree https:// endpoint
    "auto_delete_watched_days": 0,  # 0 = disabled; otherwise send to Recycle Bin after N days
    "tmdb_api_key": "",
    "metadata_provider": "tmdb",  # "tmdb", "omdb", "cinemeta"
    "omdb_api_key": "",
    "opensubtitles_api_key": "",
    "subtitle_provider": "opensubtitles",  # "opensubtitles", "subdl"
    "subdl_api_key": "",
    "torrent_provider": "filelist",  # "filelist", "speedapp", "1337x", "torznab", "yts"
    "speedapp_token": "",
    "torznab_url": "",
    "torznab_api_key": "",
    "fl_user": "",
    "fl_passkey": "",
    "bt_download_dir": "",
    "bt_series_dir": "",
    "tracked_series": [],
    "watchlist": [],        # list of {key, title, year, media_type, imdb_id, tmdb_id, available}
    "auto_sub_ro": False,   # Auto-fetch/translate Romanian subtitles when none exist locally
    "active_profile": "",   # "" = Default/Principal profile, or custom profile name
    "profiles": {},         # profile_name -> {positions, watched, watched_at, recent}
    "iptv_playlists": [],   # list of {name, source}
    "iptv_favorites": [],   # list of favorite channel URLs
    "collections": {},      # collection_name -> list of video file paths
    "dl_speed_limit_mbps": 0.0,  # 0 = unlimited; manual download speed limit in MB/s
    "discord_webhook_url": "",
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "vlc_path": "",
    "library_sort": "name",
    "library_view": "grid",
    "unwatched_only": False,
    "folder_expanded": {},  # normcase(folder_path) or "__continue_watching__" -> bool
    "dialog_sizes": {},     # dialog_key -> [width, height]
    "positions": {},  # path -> seconds (resume)
    "watched": [],    # list of paths marked as watched
    "watched_at": {}, # path -> unix timestamp when marked watched
    "recent": [],     # most recently played paths (newest first)
}


def _bundled_defaults_path():
    import sys
    candidates = []
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            candidates.append(os.path.join(sys._MEIPASS, "default_settings.json"))
        candidates.append(os.path.join(os.path.dirname(sys.executable), "default_settings.json"))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def load_settings():
    data = dict(DEFAULTS)
    bundled = _bundled_defaults_path()
    if bundled:
        try:
            with open(bundled, encoding="utf-8") as f:
                data.update(json.load(f))
        except (OSError, ValueError):
            pass
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            user_data = json.load(f)
        if isinstance(user_data, dict):
            if not (user_data.get("bug_report_key") or "").strip() and data.get("bug_report_key"):
                user_data.pop("bug_report_key", None)
            data.update(user_data)
    except (OSError, ValueError):
        pass
    return data


def save_settings(settings):
    with _SETTINGS_LOCK:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = f"{SETTINGS_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2, ensure_ascii=False)
            if os.name != "nt":
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            os.replace(tmp, SETTINGS_FILE)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise


def scan_folder(folder):
    """Return sorted list of video file paths under folder (recursive)."""
    found = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in ("sample", "samples")]
        for name in files:
            if name.lower().endswith(VIDEO_EXTENSIONS) and "sample" not in name.lower():
                found.append(os.path.join(root, name))
    found.sort(key=lambda p: p.lower())
    return found


def external_subtitles(video_path):
    """Find .srt files next to the video that share its base name (or in a Subs folder)."""
    folder = os.path.dirname(video_path)
    stem = os.path.splitext(os.path.basename(video_path))[0]
    base = stem.lower()
    results = []

    def srts(d):
        try:
            return [os.path.join(d, n) for n in os.listdir(d) if n.lower().endswith(".srt")]
        except OSError:
            return []

    try:
        entries = os.listdir(folder)
    except OSError:
        return []
    results += [p for p in srts(folder) if os.path.basename(p).lower().startswith(base)]
    single_video = sum(1 for n in entries if n.lower().endswith(VIDEO_EXTENSIONS)) == 1
    for n in entries:
        d = os.path.join(folder, n)
        if n.lower() in ("subs", "subtitles") and os.path.isdir(d):
            for p in srts(d):
                if single_video or os.path.basename(p).lower().startswith(base):
                    results.append(p)
            results += srts(os.path.join(d, stem))
    return sorted(set(results))


def guess_srt_language(path):
    """Guess language code from names like movie.ro.srt / movie.Romanian.srt / 3_Romanian.srt."""
    name = os.path.basename(path).lower()
    tokens = name.replace("_", ".").replace("-", ".").replace(" ", ".").split(".")
    table = {
        "ro": "rum", "rum": "rum", "ron": "rum", "romanian": "rum", "romana": "rum",
        "en": "eng", "eng": "eng", "english": "eng", "fr": "fre", "french": "fre",
        "de": "ger", "german": "ger", "it": "ita", "italian": "ita", "es": "spa",
        "spanish": "spa", "hu": "hun", "hungarian": "hun",
    }
    for t in reversed(tokens):
        if t in table:
            return table[t]
    return ""


def read_srt_bytes(path):
    """Read an .srt file and return UTF-8 bytes (handles cp1250 Romanian files)."""
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    for enc in ("utf-8", "cp1250", "iso-8859-2", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    return text.encode("utf-8")


def cache_path(video_path, track_no):
    st = os.stat(video_path)
    key = f"{video_path}|{st.st_size}|{int(st.st_mtime)}|{track_no}"
    return os.path.join(CACHE_DIR, hashlib.sha1(key.encode("utf-8")).hexdigest() + ".srt")


def clear_cache(extra_folders=()):
    """Delete cached subtitles, transcoded files and posters. Returns (files_removed, bytes_freed)."""
    dirs = [CACHE_DIR]
    for folder in extra_folders:
        drive = os.path.splitdrive(os.path.abspath(folder))[0]
        if drive:
            alt = os.path.join(drive + os.sep, ".tvstreamer_cache")
            if os.path.isdir(alt) and alt not in dirs:
                dirs.append(alt)
    count = freed = 0
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for root, _, files in os.walk(d):
            for name in files:
                p = os.path.join(root, name)
                try:
                    sz = os.path.getsize(p)
                    os.remove(p)
                    count += 1
                    freed += sz
                except OSError:
                    pass
    return count, freed


def send_to_trash(path):
    """Safely send a file to the Windows Recycle Bin (or unlink on Linux/macOS)."""
    import sys
    if not os.path.isfile(path):
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", ctypes.c_uint),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_uint16),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]
        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400
        op = SHFILEOPSTRUCTW(
            None, FO_DELETE, os.path.abspath(path) + "\0\0", None,
            FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI, False, None, None,
        )
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def cleanup_old_watched(settings):
    """Send watched videos older than auto_delete_watched_days to Recycle Bin. Returns count removed."""
    import time
    days = int(settings.get("auto_delete_watched_days") or 0)
    if days <= 0:
        return 0
    cutoff = time.time() - days * 86400
    watched_at = settings.get("watched_at") or {}
    removed = []
    for path, ts in list(watched_at.items()):
        if ts and ts < cutoff and os.path.isfile(path):
            if send_to_trash(path):
                removed.append(path)
                watched_at.pop(path, None)
    if removed:
        rm_norm = {os.path.normcase(p) for p in removed}
        settings["watched"] = [w for w in settings.get("watched", []) if os.path.normcase(w) not in rm_norm]
        settings["recent"] = [r for r in settings.get("recent", []) if os.path.normcase(r) not in rm_norm]
        save_settings(settings)
    return len(removed)


def media_badges(path: str) -> list[str]:
    """Fast filename + sidecar subtitle badge detection: e.g. ['4K', 'HDR', 'RO'] or ['1080p', 'RO']."""
    import re
    name = os.path.basename(path or "")
    badges = []
    if re.search(r"(?:^|[.\s_-])(2160p|4k|uhd)(?:$|[.\s_-])", name, re.I):
        badges.append("4K")
    elif re.search(r"(?:^|[.\s_-])1080p(?:$|[.\s_-])", name, re.I):
        badges.append("1080p")
    if re.search(r"(?:^|[.\s_-])(hdr10\+?|hdr10plus|hdr)(?:$|[.\s_-])", name, re.I):
        badges.append("HDR")
    elif re.search(r"(?:^|[.\s_-])(dovi|dv)(?:$|[.\s_-])", name, re.I):
        badges.append("DoVi")
    # Check if a Romanian external subtitle already sits alongside the video
    try:
        for ext in external_subtitles(path):
            if guess_srt_language(ext) in ("rum", "ron", "ro"):
                badges.append("RO")
                break
    except OSError:
        pass
    return badges


# ------------------------------------------------------------ profiles & disk space
_PROFILE_KEYS = ("positions", "watched", "watched_at", "recent")


def list_profiles(settings: dict) -> list[str]:
    """Return sorted list of custom profile names ('' represents the Default profile)."""
    profs = settings.get("profiles")
    if not isinstance(profs, dict):
        return []
    return sorted(k for k in profs.keys() if k)


def _snapshot_profile_state(settings: dict) -> dict:
    return {
        "positions": dict(settings.get("positions") or {}),
        "watched": list(settings.get("watched") or []),
        "watched_at": dict(settings.get("watched_at") or {}),
        "recent": list(settings.get("recent") or []),
    }


def switch_profile(settings: dict, target_name: str) -> str:
    """Save current profile's watch state and switch to target_name ('' = Default)."""
    target = (target_name or "").strip()
    current = (settings.get("active_profile") or "").strip()
    profs = settings.setdefault("profiles", {})
    if not isinstance(profs, dict):
        profs = {}
        settings["profiles"] = profs
    if target == current:
        return current
    profs[current] = _snapshot_profile_state(settings)
    nxt = profs.get(target) or {}
    settings["positions"] = dict(nxt.get("positions") or {})
    settings["watched"] = list(nxt.get("watched") or [])
    settings["watched_at"] = dict(nxt.get("watched_at") or {})
    settings["recent"] = list(nxt.get("recent") or [])
    settings["active_profile"] = target
    return target


def create_profile(settings: dict, name: str) -> str:
    """Create a new empty profile and switch to it."""
    clean = (name or "").strip()[:32]
    if not clean:
        raise ValueError("Empty profile name.")
    profs = settings.setdefault("profiles", {})
    if clean not in profs:
        profs[clean] = {"positions": {}, "watched": [], "watched_at": {}, "recent": []}
    return switch_profile(settings, clean)


def delete_profile(settings: dict, name: str) -> bool:
    """Delete a custom profile (cannot delete Default ''). Switches to Default if active."""
    clean = (name or "").strip()
    if not clean:
        return False
    if (settings.get("active_profile") or "").strip() == clean:
        switch_profile(settings, "")
    profs = settings.get("profiles")
    if isinstance(profs, dict) and clean in profs:
        profs.pop(clean, None)
        return True
    return False


def check_disk_space(target_dir: str, required_gb: float, margin_gb: float = 2.0) -> tuple[bool, float]:
    """Return (has_enough_space, free_gb) for target_dir."""
    import shutil
    path = (target_dir or "").strip() or os.path.expanduser("~")
    while path and not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    try:
        usage = shutil.disk_usage(path or os.path.expanduser("~"))
        free_gb = round(usage.free / (1024 ** 3), 2)
    except OSError:
        return True, 0.0
    if required_gb <= 0:
        return True, free_gb
    return (free_gb >= float(required_gb) + float(margin_gb)), free_gb


def add_to_collection(settings: dict, col_name: str, path: str) -> str:
    clean = (col_name or "").strip()[:40]
    if not clean or not path:
        return ""
    cols = settings.setdefault("collections", {})
    if not isinstance(cols, dict):
        cols = {}
        settings["collections"] = cols
    items = list(cols.get(clean) or [])
    norm = os.path.normcase(path)
    if not any(os.path.normcase(x) == norm for x in items):
        items.append(path)
    cols[clean] = items
    return clean


def remove_from_collection(settings: dict, col_name: str, path: str) -> bool:
    cols = settings.get("collections")
    if not isinstance(cols, dict) or col_name not in cols:
        return False
    norm = os.path.normcase(path)
    new_items = [x for x in (cols.get(col_name) or []) if os.path.normcase(x) != norm]
    if len(new_items) == len(cols.get(col_name) or []):
        return False
    if new_items:
        cols[col_name] = new_items
    else:
        cols.pop(col_name, None)
    return True


def collections_for_path(settings: dict, path: str) -> list[str]:
    cols = settings.get("collections")
    if not isinstance(cols, dict) or not path:
        return []
    norm = os.path.normcase(path)
    return sorted(k for k, v in cols.items() if any(os.path.normcase(x) == norm for x in (v or [])))
