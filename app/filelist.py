"""Official FileList API client: search movies/series and auto-download .torrent files."""
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from . import config
from .bandwidth import download_from_url, scrub_secrets

log = logging.getLogger(__name__)

BASE_URL = "https://filelist.io"

# Common FileList video category IDs
CATEGORIES = {
    "video": "4,6,19,20,21,24,26,27",  # Movies + TV Series (HD 1080p+, 4K, BluRay, Animation — no SD)
    "movies_hd": "4,19,20",            # Filme HD, HD-RO, Blu-Ray
    "movies_4k": "6,26",               # Filme 4K, 4K Blu-Ray
    "series_hd": "21",                 # Seriale HD
    "series_4k": "27",                 # Seriale 4K
    "all": "",                         # All categories (720p/SD still filtered out)
}

_FL_ID_RE = re.compile(
    r"^https?://(?:www\.)?filelist\.io/(?:details|download)\.php\?.*?\bid=(\d+)",
    re.IGNORECASE,
)


def is_configured(settings: dict) -> bool:
    return bool((settings.get("fl_user") or "").strip() and (settings.get("fl_passkey") or "").strip())


def rewrite_filelist_url(url: str, passkey: str) -> str:
    """If url is a FileList details/download link without passkey, rewrite it to a direct download link."""
    url = (url or "").strip()
    passkey = (passkey or "").strip()
    if not passkey or "passkey=" in url.lower():
        return url
    m = _FL_ID_RE.match(url)
    if m:
        tid = m.group(1)
        return f"{BASE_URL}/download.php?id={tid}&passkey={urllib.parse.quote(passkey)}"
    return url


def _api_query(params: dict):
    url = f"{BASE_URL}/api.php?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "TVStreamer/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = scrub_secrets(e.read()[:250].decode("utf-8", "replace"))
        if e.code == 403:
            raise RuntimeError("FileList a refuzat autentificarea (verifică Username și Passkey).") from None
        if e.code == 429:
            raise RuntimeError("Prea multe cereri către FileList (rate limit). Încearcă peste câteva secunde.") from None
        raise RuntimeError(f"FileList HTTP {e.code}: {body}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"FileList connection error: {scrub_secrets(e.reason)}") from None

    try:
        data = json.loads(raw)
    except ValueError:
        raise RuntimeError("FileList returned an invalid response (site may be temporarily unavailable).") from None
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"FileList: {scrub_secrets(data['error'])}")
    return data if isinstance(data, list) else []


def search(query: str, username: str, passkey: str, category: str = "video", limit: int = 250):
    """Search FileList via official api.php (or fetch latest torrents when query is empty)."""
    username = (username or "").strip()
    passkey = (passkey or "").strip()
    if not username or not passkey:
        raise RuntimeError("Configurează FileList Username și Passkey în Setări.")

    query = (query or "").strip()
    params = {
        "username": username,
        "passkey": passkey,
        "action": "search-torrents" if query else "latest-torrents",
    }
    cat_ids = CATEGORIES.get(category, category)
    if cat_ids:
        params["category"] = cat_ids

    is_imdb = bool(re.match(r"^tt\d{5,}$", query, re.IGNORECASE))
    if query:
        params["type"] = "imdb" if is_imdb else "name"
        params["query"] = query

    data = _api_query(params)

    # Smart fallback for strict FileList name matching (colons, punctuation, subtitles)
    if not data and query and not is_imdb:
        cleaned = re.sub(r"[:'\"!?.,&–—]+", " ", query)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        fallbacks = []
        if cleaned and cleaned.lower() != query.lower():
            fallbacks.append(cleaned)
        if ":" in query:
            main_part = query.split(":", 1)[0].strip()
            if len(main_part) >= 3 and main_part.lower() not in (query.lower(), cleaned.lower()):
                fallbacks.append(main_part)
        for fb in fallbacks:
            params["query"] = fb
            data = _api_query(params)
            if data:
                break

    out = []
    for item in data:
        tid = item.get("id")
        if not tid:
            continue
        name = item.get("name") or f"torrent_{tid}"
        cat = item.get("category") or ""
        if is_low_quality(name, cat):
            continue
        size_b = int(item.get("size") or 0)
        out.append({
            "id": int(tid),
            "name": name,
            "category": cat,
            "size_gb": round(size_b / (1024**3), 2),
            "seeders": int(item.get("seeders") or 0),
            "leechers": int(item.get("leechers") or 0),
            "times_completed": int(item.get("times_completed") or 0),
            "freeleech": bool(int(item.get("freeleech") or 0)),
            "doubleup": bool(int(item.get("doubleup") or 0)),
            "internal": bool(int(item.get("internal") or 0)),
            "dovi_no_hdr": is_dovi_no_hdr(name),
            "small_description": (item.get("small_description") or "").strip(),
            "imdb": item.get("imdb") or "",
            "upload_date": item.get("upload_date") or "",
        })
        if len(out) >= limit:
            break
    return out


_TV_RE = re.compile(r"serial|tv|series|\bS\d{1,2}E\d{1,3}\b|\bS\d{2}\b", re.IGNORECASE)
_4K_RE = re.compile(r"\b(2160p|4k|uhd)\b", re.IGNORECASE)
_1080_RE = re.compile(r"\b(1080p|bluray|blu-ray|remux)\b", re.IGNORECASE)
_LOW_RE = re.compile(
    r"\b(720p|576p|480p|360p|sd|dvd|dvdrip|dvdr|dvd-r|dvdscr|xvid|divx|cam|hdcam|hdts|telesync|ts|r5|screener)\b",
    re.IGNORECASE,
)
_SD_CAT_RE = re.compile(r"\b(sd|dvd|dvd-ro)\b", re.IGNORECASE)
_CAM_RE = re.compile(r"\b(cam|hdcam|hdts|telesync)\b", re.IGNORECASE)
_DOVI_RE = re.compile(r"(?:^|[.\s_-])(dovi|dv|dolby[.\s_-]?vision)(?:$|[.\s_-])", re.IGNORECASE)
_HDR_RE = re.compile(r"(?:^|[.\s_-])(hdr10\+?|hdr10plus|hdr|hlg)(?:$|[.\s_-])", re.IGNORECASE)


def is_dovi_no_hdr(name: str) -> bool:
    """Return True for Dolby Vision Profile 5 releases (DoVi/DV without HDR10 fallback)."""
    s = name or ""
    return bool(_DOVI_RE.search(s) and not _HDR_RE.search(s))


def is_low_quality(name: str, category: str = "") -> bool:
    """Return True for 720p, SD, DVD, CAM, or other low-resolution releases."""
    return bool(_LOW_RE.search(name or "") or _SD_CAT_RE.search(category or ""))


def is_series(name: str, category: str = "") -> bool:
    return bool(_TV_RE.search(f"{category} {name}"))


def resolve_save_dir(name: str, category: str, settings: dict) -> str:
    """Route TV series to bt_series_dir (when set) and movies to bt_download_dir."""
    if is_series(name, category):
        ser = (settings.get("bt_series_dir") or "").strip()
        if ser:
            return ser
    return (settings.get("bt_download_dir") or "").strip()


def filter_results(results: list, quality: str = "all", freeleech_only: bool = False) -> list:
    """Filter FileList results by quality ('all', '1080p+', '4k') and FreeLeech (720p/SD always excluded)."""
    out = [r for r in (results or []) if not is_low_quality(r.get("name", ""), r.get("category", ""))]
    if freeleech_only:
        out = [r for r in out if r.get("freeleech")]
    if quality == "4k":
        out = [r for r in out if _4K_RE.search(r.get("name", "") + " " + r.get("category", ""))]
    elif quality == "1080p+":
        out = [
            r for r in out
            if (_4K_RE.search(r.get("name", "") + " " + r.get("category", ""))
                or _1080_RE.search(r.get("name", "") + " " + r.get("category", "")))
            and not _CAM_RE.search(r.get("name", ""))
        ]
    return out


def pick_recommended_id(results: list):
    """Return the torrent ID of the best parent-friendly release (good quality, high seeders, reasonable size)."""
    if not results:
        return None
    best_id, best_score = None, -1e9
    for r in results:
        name = r.get("name", "")
        cat = r.get("category", "")
        if _CAM_RE.search(name):
            continue
        score = 0.0
        seeds = int(r.get("seeders") or 0)
        sz = float(r.get("size_gb") or 0)
        if seeds <= 0:
            score -= 50
        else:
            score += min(seeds, 200) * 0.4
        if _1080_RE.search(name + " " + cat):
            score += 35
        if _4K_RE.search(name + " " + cat):
            score += 25
        if _LOW_RE.search(name):
            score -= 25
        if "remux" in name.lower() or sz > 40:
            score -= 20
        elif 1.2 <= sz <= 25:
            score += 15
        if r.get("freeleech"):
            score += 12
        if is_dovi_no_hdr(name):
            score -= 55  # Avoid Profile 5 DoVi without HDR10 fallback (purple/green on Samsung/Vortex)
        if score > best_score:
            best_score = score
            best_id = r.get("id")
    return best_id


_AVAIL_LOCK = __import__("threading").Lock()


def is_available_on_filelist(title: str, imdb_id: str, media_type: str, settings: dict) -> bool:
    """Return True if a 1080p/4K torrent exists on FileList (cached 12h on disk to respect rate limits)."""
    user = (settings.get("fl_user") or "").strip()
    passkey = (settings.get("fl_passkey") or "").strip()
    if not user or not passkey:
        return False
    query = (imdb_id or title or "").strip()
    if not query:
        return False
    cache_key = f"{media_type}|{query.lower()}"
    cache_file = os.path.join(config.CACHE_DIR, "fl_avail_cache.json")
    now = __import__("time").time()

    with _AVAIL_LOCK:
        cache = {}
        if os.path.isfile(cache_file):
            try:
                with open(cache_file, encoding="utf-8") as f:
                    cache = json.load(f)
            except (OSError, ValueError):
                cache = {}
        hit = cache.get(cache_key)
        if isinstance(hit, dict) and now - float(hit.get("ts") or 0) < 12 * 3600:
            return bool(hit.get("ok"))

    cat = "video"
    try:
        res = search(query, user, passkey, category=cat, limit=5)
        ok = bool(res)
    except Exception:  # noqa: BLE001
        return True  # fail-open on transient network/rate-limit error

    with _AVAIL_LOCK:
        try:
            os.makedirs(config.CACHE_DIR, exist_ok=True)
            if os.path.isfile(cache_file):
                with open(cache_file, encoding="utf-8") as f:
                    cache = json.load(f)
            cache[cache_key] = {"ok": ok, "ts": now}
            # Keep cache compact (max 1000 entries)
            if len(cache) > 1000:
                oldest = sorted(cache.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0))[:200]
                for k, _ in oldest:
                    cache.pop(k, None)
            tmp = f"{cache_file}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cache, f)
            os.replace(tmp, cache_file)
        except OSError:
            pass
    return ok


def check_tracked_series(settings: dict) -> list:
    """Check all tracked series on FileList for new episodes. Optionally auto-downloads them."""
    tracked = settings.get("tracked_series") or []
    user = (settings.get("fl_user") or "").strip()
    passkey = (settings.get("fl_passkey") or "").strip()
    if not tracked or not user or not passkey:
        return []
    found_new = []
    changed = False
    for entry in list(tracked):
        query = (entry.get("imdb") or entry.get("name") or "").strip()
        if not query:
            continue
        qual = entry.get("quality") or "1080p+"
        cat = "series_4k" if qual == "4k" else "video"
        try:
            res = search(query, user, passkey, category=cat, limit=40)
        except Exception:  # noqa: BLE001
            continue
        res = [r for r in res if is_series(r.get("name", ""), r.get("category", ""))]
        res = filter_results(res, quality=qual if qual in ("1080p+", "4k") else "all")
        seen = set(entry.get("last_seen_ids") or [])
        if not seen:
            # First run: baseline existing episodes so we only notify on genuinely NEW ones
            entry["last_seen_ids"] = [r["id"] for r in res[:50]]
            changed = True
            continue
        new_eps = [r for r in res if r["id"] not in seen]
        if not new_eps:
            continue
        # Pick the best new release (highest seeders)
        new_eps.sort(key=lambda r: r.get("seeders", 0), reverse=True)
        top = new_eps[0]
        auto_dl = False
        if entry.get("auto_download"):
            try:
                save_dir = resolve_save_dir(top["name"], top.get("category", ""), settings)
                download_torrent_by_id(top["id"], passkey, save_dir=save_dir, settings=settings)
                auto_dl = True
            except Exception as e:  # noqa: BLE001
                log.warning("Auto-download failed for %s: %s", top["name"], scrub_secrets(e))
        for r in new_eps:
            seen.add(r["id"])
        entry["last_seen_ids"] = list(seen)[-80:]
        changed = True
        found_new.append({"series": entry.get("name") or query, "torrent": top, "auto_downloaded": auto_dl})
    if changed:
        try:
            config.save_settings(settings)
        except OSError:
            pass
    return found_new


def popular(username: str, passkey: str, category: str = "video", limit: int = 250):
    """Fetch popular/trending FileList torrents sorted by seeders and completions."""
    items = search("", username, passkey, category=category, limit=limit)
    items.sort(key=lambda r: (r["seeders"], r.get("times_completed", 0)), reverse=True)
    return items[:limit]


def download_torrent_by_id(tid: int, passkey: str, progress=None, cancel_event=None, save_dir: str = "", settings: dict | None = None):
    """Download a .torrent file from FileList by ID and launch it in the built-in or installed torrent client."""
    passkey = (passkey or "").strip()
    if not passkey:
        raise RuntimeError("Lipsește FileList Passkey în Setări.")
    url = f"{BASE_URL}/download.php?id={int(tid)}&passkey={urllib.parse.quote(passkey)}"
    dest_dir = os.path.join(config.CACHE_DIR, "torrents")
    return download_from_url(url, dest_dir, progress=progress, cancel_event=cancel_event, torrent_save_dir=save_dir, settings=settings)
