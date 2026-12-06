"""OpenSubtitles REST API v1 client: search by movie hash/name and download .srt subtitles."""
import json
import os
import re
import struct
import threading
import urllib.error
import urllib.parse
import urllib.request

from . import dlna, tmdb

BASE_URL = "https://api.opensubtitles.com/api/v1"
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


def search(video_path, api_key, lang_code="rum"):
    """Search subtitles for video_path. Returns list of dicts: {file_id, name, lang, downloads, hash_match}."""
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
    """Download subtitle by file_id and save UTF-8 .srt to dest_path. Returns dest_path."""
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
