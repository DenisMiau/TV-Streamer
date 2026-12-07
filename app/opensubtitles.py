"""OpenSubtitles REST API v1 client: search by movie hash/name and download .srt subtitles."""
import io
import json
import os
import re
import struct
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from . import dlna, tmdb

BASE_URL = "https://api.opensubtitles.com/api/v1"
SUBDL_API_URL = "https://api.subdl.com/api/v1/subtitles"
SUBDL_DL_BASE = "https://dl.subdl.com"
USER_AGENT = "TVStreamer v1.0"
_EP_RE = re.compile(r"\bS(\d{1,2})E(\d{1,3})\b", re.IGNORECASE)

# Map our 3-letter preferred codes to OpenSubtitles 2-letter ISO-639-1 codes
LANG_MAP = {
    "rum": "ro", "ron": "ro", "ro": "ro",
    "eng": "en", "en": "en",
    "fre": "fr", "fra": "fr", "fr": "fr",
    "ger": "de", "deu": "de", "de": "de",
    "ita": "it", "it": "it",
    "spa": "es", "es": "es",
    "hun": "hu", "hu": "hu",
}


def compute_movie_hash(path):
    """Standard OpenSubtitles 64-bit hash (file size + first & last 64KB)."""
    chunk_size = 65536
    filesize = os.path.getsize(path)
    if filesize < chunk_size * 2:
        return None
    h = filesize
    with open(path, "rb") as f:
        for _ in range(chunk_size // 8):
            h = (h + struct.unpack("<Q", f.read(8))[0]) & 0xFFFFFFFFFFFFFFFF
        f.seek(-chunk_size, os.SEEK_END)
        for _ in range(chunk_size // 8):
            h = (h + struct.unpack("<Q", f.read(8))[0]) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def _api(method, endpoint, api_key, params=None, payload=None):
    url = BASE_URL + endpoint
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Api-Key": api_key.strip(),
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode("utf-8", "replace")
        raise RuntimeError(f"OpenSubtitles HTTP {e.code}: {body}") from None


def active_credentials(settings: dict) -> tuple[str, str]:
    """Return (provider, api_key) for the currently selected subtitle provider."""
    prov = str((settings or {}).get("subtitle_provider") or "opensubtitles").strip().lower()
    if prov == "subdl":
        return "subdl", str((settings or {}).get("subdl_api_key") or "").strip()
    return "opensubtitles", str((settings or {}).get("opensubtitles_api_key") or "").strip()


def provider_label(settings: dict) -> str:
    prov, _ = active_credentials(settings)
    return "SubDL" if prov == "subdl" else "OpenSubtitles"


def _subdl_search(video_path, api_key, lang_code="rum"):
    api_key = (api_key or "").strip()
    if not api_key:
        raise RuntimeError("Missing SubDL API key.")
    lang = LANG_MAP.get((lang_code or "rum").lower(), "ro").upper()
    title, year, is_tv = tmdb.parse_media_query(video_path)
    params = {
        "api_key": api_key,
        "languages": lang,
        "subs_per_page": 25,
        "type": "tv" if is_tv else "movie",
    }
    if title:
        params["film_name"] = title
    if is_tv:
        m = _EP_RE.search(os.path.basename(video_path))
        if m:
            params["season_number"] = int(m.group(1))
            params["episode_number"] = int(m.group(2))
    elif year:
        params["year"] = year

    url = f"{SUBDL_API_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            resp = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode("utf-8", "replace")
        raise RuntimeError(f"SubDL HTTP {e.code}: {body}") from None

    if not resp.get("status"):
        err = resp.get("error") or "SubDL returned an error."
        raise RuntimeError(f"SubDL: {err}")

    out = []
    for item in resp.get("subtitles") or []:
        rel = (item.get("url") or "").strip()
        if not rel:
            continue
        name = item.get("release_name") or item.get("name") or os.path.basename(rel)
        out.append({
            "file_id": f"subdl:{rel}",
            "name": name,
            "lang": (item.get("lang") or lang).lower(),
            "downloads": int(item.get("download_count") or 0),
            "hash_match": False,
            "hi": bool(item.get("hi")),
            "provider": "subdl",
        })
    out.sort(key=lambda x: -x["downloads"])
    return out[:25]


def _subdl_download_srt(subdl_id, dest_path):
    rel = str(subdl_id)[len("subdl:"):].strip()
    if rel.startswith("https://"):
        link = rel
    else:
        if not rel.startswith("/"):
            rel = "/" + rel
        link = SUBDL_DL_BASE + rel
    parsed = urllib.parse.urlparse(link)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme != "https" or not host or dlna.is_lan_ip(host) or not (host == "subdl.com" or host.endswith(".subdl.com")):
        raise RuntimeError("SubDL returned an unsafe download host.")
    req = urllib.request.Request(link, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read(5 * 1024 * 1024)

    # SubDL delivers subtitles inside a .zip archive; extract the first subtitle file safely in memory
    if raw[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            members = [n for n in zf.namelist() if not n.endswith("/") and n.lower().endswith((".srt", ".vtt", ".ass", ".sub"))]
            if not members:
                raise RuntimeError("SubDL archive contained no subtitle files.")
            # Prefer .srt over other formats
            members.sort(key=lambda n: (0 if n.lower().endswith(".srt") else 1, len(n)))
            raw = zf.read(members[0])

    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    tmp = f"{dest_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, dest_path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise
    return dest_path


def search(video_path, api_key, lang_code="rum", provider="opensubtitles"):
    """Search subtitles for video_path via OpenSubtitles.com or SubDL."""
    if str(provider or "opensubtitles").strip().lower() == "subdl":
        return _subdl_search(video_path, api_key, lang_code=lang_code)
    api_key = (api_key or "").strip()
    if not api_key:
        raise RuntimeError("Missing OpenSubtitles API key.")
    lang = LANG_MAP.get((lang_code or "rum").lower(), "ro")
    title, year, is_tv = tmdb.parse_media_query(video_path)
    params = {"languages": lang, "order_by": "download_count", "order_direction": "desc"}
    mhash = compute_movie_hash(video_path)
    if mhash:
        params["moviehash"] = mhash
    if title:
        params["query"] = title
    if is_tv:
        m = _EP_RE.search(os.path.basename(video_path))
        if m:
            params["season_number"] = int(m.group(1))
            params["episode_number"] = int(m.group(2))
    elif year:
        params["year"] = year

    resp = _api("GET", "/subtitles", api_key, params=params)
    out = []
    for item in resp.get("data") or []:
        attrs = item.get("attributes") or {}
        files = attrs.get("files") or []
        if not files:
            continue
        f0 = files[0]
        fid = f0.get("file_id")
        if not fid:
            continue
        out.append({
            "file_id": fid,
            "name": f0.get("file_name") or attrs.get("release") or f"subtitle_{fid}.srt",
            "lang": attrs.get("language") or lang,
            "downloads": int(attrs.get("download_count") or 0),
            "hash_match": bool(attrs.get("moviehash_match")),
            "hi": bool(attrs.get("hearing_impaired")),
        })
    # Put exact moviehash matches first
    out.sort(key=lambda x: (not x["hash_match"], -x["downloads"]))
    return out[:25]


def download_srt(file_id, api_key, dest_path):
    """Download subtitle by file_id (OpenSubtitles int or 'subdl:...' id) and save to dest_path."""
    if str(file_id).startswith("subdl:"):
        return _subdl_download_srt(file_id, dest_path)
    resp = _api("POST", "/download", api_key, payload={"file_id": int(file_id)})
    link = (resp.get("link") or "").strip()
    if not link:
        raise RuntimeError("OpenSubtitles did not return a download link (daily quota may be reached).")
    if not link.startswith("https://"):
        raise RuntimeError("OpenSubtitles returned a non-HTTPS download link.")
    host = (urllib.parse.urlparse(link).hostname or "").strip()
    if not host or dlna.is_lan_ip(host):
        raise RuntimeError("OpenSubtitles returned an unsafe download host.")
    req = urllib.request.Request(link, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read(5 * 1024 * 1024)
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    tmp = f"{dest_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, dest_path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise
    return dest_path
