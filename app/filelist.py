"""Official FileList API client: search movies/series and auto-download .torrent files."""
import hashlib
import html as _html
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import config, dlna
from .bandwidth import download_from_url, open_torrent_file, scrub_secrets

log = logging.getLogger(__name__)

BASE_URL = "https://filelist.io"

# Common FileList video category IDs
CATEGORIES = {
    "video": "4,6,19,20,21,24,26,27",  # Movies + TV Series (HD 1080p+, 4K, BluRay, Animation — no SD)
    "movies_hd": "4,19,20",            # Filme HD, HD-RO, Blu-Ray
    "movies_4k": "6,26",               # Filme 4K, 4K Blu-Ray
    "series_hd": "21",                 # Seriale HD
    "series_4k": "27",                 # Seriale 4K
    "sport": "13",                     # Sport
    "docs": "16",                      # Documentare (Docs)
    "shows": "21,27,18",               # Emisiuni / TV Shows (Seriale HD/4K + Diverse)
    "all": "",                         # All categories (720p/SD still filtered out)
}

_FL_ID_RE = re.compile(
    r"^https?://(?:www\.)?filelist\.io/(?:details|download)\.php\?.*?\bid=(\d+)",
    re.IGNORECASE,
)


def active_provider(settings: dict) -> str:
    prov = str((settings or {}).get("torrent_provider") or "filelist").strip().lower()
    return prov if prov in ("filelist", "speedapp", "1337x", "torznab", "yts") else "filelist"


def provider_label(settings: dict) -> str:
    return {
        "filelist": "FileList",
        "speedapp": "SpeedApp",
        "1337x": "1337x",
        "torznab": "Torznab",
        "yts": "YTS",
    }.get(active_provider(settings), "FileList")


def not_configured_hint(settings: dict, lang: str = "ro") -> str:
    prov = active_provider(settings)
    if prov == "speedapp":
        return (
            "Configurează mai întâi Token-ul API SpeedApp în Setări (speedapp.io → Profile → API Tokens)."
            if lang == "ro"
            else "Configure your SpeedApp API token in Settings first (speedapp.io → Profile → API Tokens)."
        )
    if prov == "torznab":
        return (
            "Configurează mai întâi URL-ul și cheia API Torznab în Setări."
            if lang == "ro"
            else "Configure your Torznab URL and API key in Settings first."
        )
    return (
        "Configurează mai întâi Utilizatorul și Passkey-ul FileList în Setări."
        if lang == "ro"
        else "Configure your FileList Username and Passkey in Settings first."
    )


def is_configured(settings: dict) -> bool:
    prov = active_provider(settings)
    if prov in ("yts", "1337x"):
        return True
    if prov == "speedapp":
        return bool((settings.get("speedapp_token") or "").strip())
    if prov == "torznab":
        return bool((settings.get("torznab_url") or "").strip() and (settings.get("torznab_api_key") or "").strip())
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


_SEASON_NUM_RE = re.compile(r"\bS(\d{1,2})(?:E\d{1,3}|\b)|\bSeason[ ._-]*(\d{1,2})\b", re.IGNORECASE)


def extract_season_number(name: str):
    """Return integer season number parsed from a torrent name (e.g. S02E05 -> 2, Season 3 -> 3), or None."""
    m = _SEASON_NUM_RE.search(name or "")
    if not m:
        return None
    try:
        return int(m.group(1) or m.group(2))
    except (TypeError, ValueError):
        return None


def filter_results(results: list, quality: str = "all", freeleech_only: bool = False) -> list:
    """Filter torrent results by quality ('all', '1080p+', '1080p', '4k') and FreeLeech (720p/SD always excluded)."""
    out = [r for r in (results or []) if not is_low_quality(r.get("name", ""), r.get("category", ""))]
    if freeleech_only:
        out = [r for r in out if r.get("freeleech")]
    if quality == "4k":
        out = [r for r in out if _4K_RE.search(r.get("name", "") + " " + r.get("category", ""))]
    elif quality == "1080p":
        out = [
            r for r in out
            if _1080_RE.search(r.get("name", "") + " " + r.get("category", ""))
            and not _4K_RE.search(r.get("name", "") + " " + r.get("category", ""))
            and not _CAM_RE.search(r.get("name", ""))
        ]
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
    """Return True if a 1080p/4K torrent exists on the active torrent provider (cached 12h on disk)."""
    if not is_configured(settings):
        return False
    prov = active_provider(settings)
    query = (imdb_id or title or "").strip()
    if not query:
        return False
    cache_key = f"{prov}|{media_type}|{query.lower()}"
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
        res = search_provider(query, settings, category=cat, limit=5)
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
    """Check all tracked series on the active torrent provider for new episodes."""
    tracked = settings.get("tracked_series") or []
    if not tracked or not is_configured(settings):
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
            res = search_provider(query, settings, category=cat, limit=40)
        except Exception:  # noqa: BLE001
            continue
        res = [r for r in res if is_series(r.get("name", ""), r.get("category", ""))]
        res = filter_results(
            res,
            quality=qual if qual in ("1080p+", "1080p", "4k") else "all",
            freeleech_only=bool(entry.get("only_freeleech")),
        )
        if entry.get("skip_dovi"):
            res = [r for r in res if not (r.get("dovi_no_hdr") or is_dovi_no_hdr(r.get("name", "")))]
        watched_seasons = set()
        for s in (entry.get("watched_seasons") or []):
            try:
                watched_seasons.add(int(s))
            except (TypeError, ValueError):
                pass
        if watched_seasons:
            res = [r for r in res if extract_season_number(r.get("name", "")) not in watched_seasons]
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
                download_result(top, settings, save_dir=save_dir)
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


def check_watchlist(settings: dict) -> list:
    """Check all watchlist items not yet marked available against the active torrent provider."""
    wl = settings.get("watchlist") or []
    if not wl or not is_configured(settings):
        return []
    newly_avail = []
    changed = False
    for entry in list(wl):
        if entry.get("available"):
            continue
        query = (entry.get("imdb_id") or entry.get("search_title") or entry.get("title") or "").strip()
        if not query:
            continue
        try:
            res = search_provider(query, settings, category="video", limit=10)
        except Exception:  # noqa: BLE001
            continue
        if res:
            entry["available"] = True
            changed = True
            newly_avail.append(entry)
    if changed:
        try:
            config.save_settings(settings)
        except OSError:
            pass
    return newly_avail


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


# ------------------------------------------------------------ multi-provider (Torznab & YTS)
TORZNAB_CATEGORIES = {
    "video": "2000,5000",
    "movies_hd": "2040",
    "movies_4k": "2045",
    "series_hd": "5040",
    "series_4k": "5045",
    "all": "",
}


def search_torznab(query: str, base_url: str, api_key: str, category: str = "video", limit: int = 250):
    """Search any Torznab-compatible endpoint (Jackett / Prowlarr) and return normalized results."""
    base_url = (base_url or "").strip()
    api_key = (api_key or "").strip()
    if not base_url or not api_key:
        raise RuntimeError("Configurează Torznab URL și API Key în Setări.")
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError("Torznab URL invalid (trebuie să înceapă cu http:// sau https://).")

    query = (query or "").strip()
    is_imdb = bool(re.match(r"^tt\d{5,}$", query, re.IGNORECASE))
    params = {"apikey": api_key, "t": "movie" if is_imdb else "search"}
    if is_imdb:
        params["imdbid"] = query.lower().lstrip("t")
    elif query:
        params["q"] = query
    cats = TORZNAB_CATEGORIES.get(category, "")
    if cats:
        params["cat"] = cats

    sep = "&" if "?" in base_url else "?"
    url = f"{base_url}{sep}{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/rss+xml, application/xml, text/xml", "User-Agent": "TVStreamer/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=18) as r:
            raw = r.read(8 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Torznab HTTP {e.code}: {scrub_secrets(e.read()[:250].decode('utf-8', 'replace'))}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Torznab connection error: {scrub_secrets(e.reason)}") from None

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise RuntimeError(f"Torznab returned invalid XML: {e}") from None

    if root.tag.lower().endswith("error"):
        desc = root.attrib.get("description") or root.attrib.get("code") or "error"
        raise RuntimeError(f"Torznab: {scrub_secrets(desc)}")

    out = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        if not title:
            continue
        enc = item.find("enclosure")
        dl_url = (enc.attrib.get("url") if enc is not None else "") or (item.findtext("link") or "").strip()
        if not dl_url:
            continue
        attrs = {}
        for child in item:
            if child.tag.endswith("attr") and "name" in child.attrib:
                attrs[child.attrib["name"].lower()] = child.attrib.get("value", "")
        size_b = 0
        try:
            size_b = int(item.findtext("size") or (enc.attrib.get("length") if enc is not None else 0) or attrs.get("size") or 0)
        except (TypeError, ValueError):
            size_b = 0
        cat_txt = (item.findtext("category") or "").strip() or ("Seriale" if is_series(title, "") else "Filme")
        if is_low_quality(title, cat_txt):
            continue
        seeders = int(attrs.get("seeders") or 0) if str(attrs.get("seeders") or "").isdigit() else 0
        peers = int(attrs.get("peers") or 0) if str(attrs.get("peers") or "").isdigit() else 0
        leechers = max(0, peers - seeders)
        imdb = (attrs.get("imdb") or attrs.get("imdbid") or "").strip()
        if imdb and imdb.isdigit():
            imdb = "tt" + imdb
        fl_flag = attrs.get("downloadvolumefactor") in ("0", "0.0")
        tid = "tz:" + hashlib.sha1(f"{title}|{dl_url}".encode("utf-8")).hexdigest()[:14]
        out.append({
            "id": tid,
            "name": title,
            "category": cat_txt,
            "size_bytes": size_b,
            "size_gb": round(size_b / (1024 ** 3), 2) if size_b else 0.0,
            "seeders": seeders,
            "leechers": leechers,
            "times_completed": int(attrs.get("grabs") or 0) if str(attrs.get("grabs") or "").isdigit() else 0,
            "freeleech": fl_flag,
            "imdb": imdb,
            "small_description": "",
            "upload_date": (item.findtext("pubDate") or "")[:22],
            "dovi_no_hdr": is_dovi_no_hdr(title),
            "download_url": dl_url,
            "details_url": (item.findtext("comments") or item.findtext("guid") or "").strip(),
            "provider": "torznab",
        })
    out.sort(key=lambda x: x["seeders"], reverse=True)
    return out[:limit]


def search_yts(query: str, category: str = "video", sort_by: str = "download_count", limit: int = 50):
    """Search YTS public movie API (free, no account/API key required)."""
    query = (query or "").strip()
    params = {"limit": min(50, max(10, int(limit))), "sort_by": sort_by}
    if query:
        params["query_term"] = query
    if category == "movies_4k":
        params["quality"] = "2160p"

    data = None
    last_err = None
    for host in ("https://yts.mx", "https://yts.lt"):
        url = f"{host}/api/v2/list_movies.json?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "TVStreamer/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=14) as r:
                data = json.loads(r.read().decode("utf-8"))
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    if data is None:
        raise RuntimeError(f"YTS connection error: {scrub_secrets(last_err)}")

    movies = (data.get("data") or {}).get("movies") or []
    out = []
    for mv in movies:
        title = (mv.get("title_english") or mv.get("title") or "").strip()
        year = str(mv.get("year") or "").strip()
        imdb = (mv.get("imdb_code") or "").strip()
        page_url = (mv.get("url") or "").strip()
        genres = ", ".join((mv.get("genres") or [])[:4])
        for tor in mv.get("torrents") or []:
            qual = (tor.get("quality") or "").strip()
            if qual.lower() in ("720p", "3d", ""):
                continue
            if category == "movies_4k" and "2160" not in qual:
                continue
            if category == "movies_hd" and "1080" not in qual:
                continue
            t_type = (tor.get("type") or "web").upper()
            codec = (tor.get("video_codec") or "x264").strip()
            safe_title = re.sub(r"[^\w\s.-]+", "", title).strip().replace(" ", ".")
            rel_name = f"{safe_title}.{year}.{qual}.{t_type}.{codec}-YTS"
            dl_url = (tor.get("url") or "").strip()
            if not dl_url and tor.get("hash"):
                dl_url = f"magnet:?xt=urn:btih:{tor['hash']}&dn={urllib.parse.quote(rel_name)}"
            if not dl_url:
                continue
            size_b = int(tor.get("size_bytes") or 0)
            cat_label = "Filme 4K" if "2160" in qual else "Filme HD"
            out.append({
                "id": f"yts:{mv.get('id')}:{tor.get('hash') or qual}",
                "name": rel_name,
                "category": cat_label,
                "size_bytes": size_b,
                "size_gb": round(size_b / (1024 ** 3), 2) if size_b else 0.0,
                "seeders": int(tor.get("seeds") or 0),
                "leechers": int(tor.get("peers") or 0),
                "times_completed": 0,
                "freeleech": True,
                "imdb": imdb,
                "small_description": genres,
                "upload_date": (tor.get("date_uploaded") or "")[:10],
                "dovi_no_hdr": False,
                "download_url": dl_url,
                "details_url": page_url,
                "provider": "yts",
            })
    out.sort(key=lambda x: x["seeders"], reverse=True)
    return out[:250]


def search_speedapp(query: str, token: str, category: str = "video", sort_by: str = "seeders", limit: int = 250):
    """Search SpeedApp.io via official Bearer token API and return normalized results."""
    token = (token or "").strip()
    if not token:
        raise RuntimeError("Configurează SpeedApp API Token în Setări.")
    query = (query or "").strip()
    params = [("itemsPerPage", str(min(100, max(20, int(limit))))), ("sort", sort_by), ("direction", "desc")]
    is_imdb = bool(re.match(r"^tt\d{5,}$", query, re.IGNORECASE))
    if is_imdb:
        params.append(("imdbId", query.lower()))
    elif query:
        params.append(("search", query))

    url = f"https://speedapp.io/api/torrent?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "TVStreamer/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=16) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise RuntimeError("SpeedApp a refuzat autentificarea (verifică API Token-ul în Setări).") from None
        raise RuntimeError(f"SpeedApp HTTP {e.code}: {scrub_secrets(e.read()[:250].decode('utf-8', 'replace'))}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"SpeedApp connection error: {scrub_secrets(e.reason)}") from None

    rows = data if isinstance(data, list) else (data.get("data") or data.get("items") or [])
    out = []
    for item in rows:
        tid = item.get("id")
        name = (item.get("name") or "").strip()
        if not tid or not name:
            continue
        cat_raw = item.get("category")
        cat = (cat_raw.get("name") if isinstance(cat_raw, dict) else str(cat_raw or "")).strip()
        if is_low_quality(name, cat):
            continue
        is_tv_item = is_series(name, cat)
        if category == "movies_hd" and (is_tv_item or "2160" in name or "4k" in name.lower()):
            continue
        if category == "movies_4k" and (is_tv_item or ("2160" not in name and "4k" not in name.lower())):
            continue
        if category == "series_hd" and (not is_tv_item or "2160" in name or "4k" in name.lower()):
            continue
        if category == "series_4k" and (not is_tv_item or ("2160" not in name and "4k" not in name.lower())):
            continue
        size_b = int(item.get("size") or 0)
        dvf = item.get("download_volume_factor")
        freeleech = bool(item.get("freeleech")) or (dvf is not None and float(dvf) == 0.0)
        imdb = str(item.get("imdb_id") or item.get("imdb") or "").strip()
        if imdb and imdb.isdigit():
            imdb = "tt" + imdb
        dl_url = (item.get("download_url") or item.get("url") or f"https://speedapp.io/api/torrent/{tid}/download").strip()
        det_url = (item.get("details_url") or f"https://speedapp.io/browse/{tid}").strip()
        out.append({
            "id": f"sa:{tid}",
            "name": name,
            "category": cat or ("Seriale" if is_tv_item else "Filme"),
            "size_bytes": size_b,
            "size_gb": round(size_b / (1024 ** 3), 2) if size_b else 0.0,
            "seeders": int(item.get("seeders") or 0),
            "leechers": int(item.get("leechers") or 0),
            "times_completed": int(item.get("times_completed") or item.get("completed") or 0),
            "freeleech": freeleech,
            "imdb": imdb,
            "small_description": str(item.get("short_description") or item.get("small_description") or ""),
            "upload_date": str(item.get("created_at") or item.get("upload_date") or "")[:19],
            "dovi_no_hdr": is_dovi_no_hdr(name),
            "download_url": dl_url,
            "details_url": det_url,
            "provider": "speedapp",
        })
    out.sort(key=lambda x: x["seeders"], reverse=True)
    return out[:limit]


_1337X_MIRRORS = ("https://1337x.to", "https://1337x.st", "https://x1337x.ws", "https://1337x.gd")
_1337X_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_1337X_LINK_RE = re.compile(r'href="(/torrent/\d+/[^"]+)"[^>]*>([^<]+)</a>', re.I)
_1337X_SEEDS_RE = re.compile(r'class="coll-2\s+seeds"[^>]*>(\d+)<', re.I)
_1337X_LEECH_RE = re.compile(r'class="coll-3\s+leeches"[^>]*>(\d+)<', re.I)
_1337X_SIZE_RE = re.compile(r'class="coll-4\s+size[^"]*"[^>]*>([\d.,]+)\s*(TB|GB|MB|KB)', re.I)
_1337X_DATE_RE = re.compile(r'class="coll-date"[^>]*>([^<]+)<', re.I)
_1337X_MAGNET_RE = re.compile(r'href="(magnet:\?xt=urn:btih:[^"]+)"', re.I)


def _parse_size_bytes(val_str: str, unit: str) -> int:
    try:
        v = float(val_str.replace(",", ""))
    except ValueError:
        return 0
    mult = {"TB": 1024 ** 4, "GB": 1024 ** 3, "MB": 1024 ** 2, "KB": 1024}.get(unit.upper(), 1)
    return int(v * mult)


def _parse_1337x_html(html_text: str, mirror: str, category: str = "video") -> list:
    out = []
    for row in _1337X_ROW_RE.findall(html_text):
        m_link = _1337X_LINK_RE.search(row)
        if not m_link:
            continue
        rel_path, raw_title = m_link.group(1), m_link.group(2)
        name = _html.unescape(raw_title).strip()
        if not name or is_low_quality(name, ""):
            continue
        is_tv_item = is_series(name, "")
        if category == "movies_hd" and (is_tv_item or "2160" in name or "4k" in name.lower()):
            continue
        if category == "movies_4k" and (is_tv_item or ("2160" not in name and "4k" not in name.lower())):
            continue
        if category == "series_hd" and (not is_tv_item or "2160" in name or "4k" in name.lower()):
            continue
        if category == "series_4k" and (not is_tv_item or ("2160" not in name and "4k" not in name.lower())):
            continue
        m_s = _1337X_SEEDS_RE.search(row)
        m_l = _1337X_LEECH_RE.search(row)
        m_sz = _1337X_SIZE_RE.search(row)
        m_dt = _1337X_DATE_RE.search(row)
        size_b = _parse_size_bytes(m_sz.group(1), m_sz.group(2)) if m_sz else 0
        det_url = mirror.rstrip("/") + rel_path
        tid = "1337x:" + hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:14]
        out.append({
            "id": tid,
            "name": name,
            "category": ("Seriale 4K" if ("2160" in name or "4k" in name.lower()) else "Seriale HD") if is_tv_item else ("Filme 4K" if ("2160" in name or "4k" in name.lower()) else "Filme HD"),
            "size_bytes": size_b,
            "size_gb": round(size_b / (1024 ** 3), 2) if size_b else 0.0,
            "seeders": int(m_s.group(1)) if m_s else 0,
            "leechers": int(m_l.group(1)) if m_l else 0,
            "times_completed": 0,
            "freeleech": True,
            "imdb": "",
            "small_description": "",
            "upload_date": _html.unescape(m_dt.group(1)).strip() if m_dt else "",
            "dovi_no_hdr": is_dovi_no_hdr(name),
            "download_url": "",
            "details_url": det_url,
            "provider": "1337x",
        })
    out.sort(key=lambda x: x["seeders"], reverse=True)
    return out


def search_1337x(query: str, category: str = "video", mode: str = "search", limit: int = 80):
    """Search public 1337x tracker (free, no account required)."""
    query = (query or "").strip()
    cat_seg = None
    if category in ("movies_hd", "movies_4k"):
        cat_seg = "Movies"
    elif category in ("series_hd", "series_4k", "shows"):
        cat_seg = "TV"
    elif category == "docs":
        cat_seg = "Documentaries"

    if query:
        q_enc = urllib.parse.quote(query)
        rel = f"/category-search/{q_enc}/{cat_seg}/1/" if cat_seg else f"/search/{q_enc}/1/"
    elif mode == "popular":
        rel = "/popular-tv" if cat_seg == "TV" else "/popular-movies"
    else:
        rel = "/cat/TV/1/" if cat_seg == "TV" else "/cat/Movies/1/"

    last_err = None
    for mirror in _1337X_MIRRORS:
        url = mirror + rel
        req = urllib.request.Request(url, headers={
            "Accept": "text/html,application/xhtml+xml",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        })
        try:
            with urllib.request.urlopen(req, timeout=14) as r:
                page = r.read(4 * 1024 * 1024).decode("utf-8", "replace")
            if "table-list" not in page and ("cf-browser-verification" in page or "Just a moment" in page):
                last_err = "Cloudflare protection active"
                continue
            return _parse_1337x_html(page, mirror, category=category)[:limit]
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    raise RuntimeError(
        f"1337x nu a răspuns sau este protejat de Cloudflare ({scrub_secrets(last_err)}). "
        "Poți folosi YTS sau Torznab (Jackett/Prowlarr) din Setări."
    )


_1337X_HOSTS = frozenset(urllib.parse.urlparse(m).hostname for m in _1337X_MIRRORS)


def _resolve_1337x_magnet(details_url: str) -> str:
    parsed = urllib.parse.urlparse((details_url or "").strip())
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme != "https" or not host or dlna.is_lan_ip(host) or host not in _1337X_HOSTS:
        raise RuntimeError("Link invalid sau nesigur pentru 1337x.")
    req = urllib.request.Request(details_url, headers={
        "Accept": "text/html,application/xhtml+xml",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    })
    with urllib.request.urlopen(req, timeout=14) as r:
        page = r.read(3 * 1024 * 1024).decode("utf-8", "replace")
    m = _1337X_MAGNET_RE.search(page)
    if not m:
        raise RuntimeError("Nu s-a găsit link-ul magnet pe pagina 1337x.")
    return _html.unescape(m.group(1))


def search_provider(query: str, settings: dict, category: str = "video", limit: int = 250):
    """Search using the active torrent provider configured in settings."""
    prov = active_provider(settings)
    if prov == "speedapp":
        return search_speedapp(query, settings.get("speedapp_token", ""), category=category, limit=limit)
    if prov == "1337x":
        return search_1337x(query, category=category, mode="search" if query else "latest", limit=limit)
    if prov == "torznab":
        return search_torznab(query, settings.get("torznab_url", ""), settings.get("torznab_api_key", ""), category=category, limit=limit)
    if prov == "yts":
        return search_yts(query, category=category, sort_by="seeds" if query else "date_added")
    return search(query, settings.get("fl_user", ""), settings.get("fl_passkey", ""), category=category, limit=limit)


def popular_provider(settings: dict, category: str = "video", limit: int = 250):
    """Fetch popular torrents using the active torrent provider configured in settings."""
    prov = active_provider(settings)
    if prov == "speedapp":
        return search_speedapp("", settings.get("speedapp_token", ""), category=category, sort_by="seeders", limit=limit)
    if prov == "1337x":
        return search_1337x("", category=category, mode="popular", limit=limit)
    if prov == "torznab":
        return search_torznab("", settings.get("torznab_url", ""), settings.get("torznab_api_key", ""), category=category, limit=limit)
    if prov == "yts":
        return search_yts("", category=category, sort_by="download_count")
    return popular(settings.get("fl_user", ""), settings.get("fl_passkey", ""), category=category, limit=limit)


def download_result(result: dict, settings: dict, progress=None, cancel_event=None, save_dir: str = ""):
    """Download a torrent result from FileList, SpeedApp, 1337x, Torznab, or YTS via the built-in client."""
    prov = str(result.get("provider") or active_provider(settings)).lower()
    dest_dir = os.path.join(config.CACHE_DIR, "torrents")

    if prov == "1337x":
        magnet = (result.get("download_url") or "").strip() or _resolve_1337x_magnet(result.get("details_url", ""))
        return download_from_url(magnet, dest_dir, progress=progress, cancel_event=cancel_event, torrent_save_dir=save_dir, settings=settings)

    if prov == "speedapp":
        dl_url = (result.get("download_url") or "").strip()
        token = (settings.get("speedapp_token") or "").strip()
        if not dl_url or not token:
            raise RuntimeError("Lipsește SpeedApp API Token în Setări.")
        parsed_sa = urllib.parse.urlparse(dl_url)
        sa_host = (parsed_sa.hostname or "").strip().lower()
        if parsed_sa.scheme != "https" or not sa_host or dlna.is_lan_ip(sa_host) or not (sa_host == "speedapp.io" or sa_host.endswith(".speedapp.io")):
            raise RuntimeError("SpeedApp returned an unsafe download host.")
        os.makedirs(dest_dir, exist_ok=True)
        req = urllib.request.Request(dl_url, headers={"Authorization": f"Bearer {token}", "User-Agent": "TVStreamer/1.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read(10 * 1024 * 1024)
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(result.get("id") or "speedapp"))[:32]
        out_path = os.path.join(dest_dir, f"{safe_id}.torrent")
        with open(out_path, "wb") as fh:
            fh.write(raw)
        open_torrent_file(out_path, save_dir=save_dir, settings=settings)
        return ("torrent", out_path)

    dl_url = (result.get("download_url") or "").strip()
    if dl_url:
        return download_from_url(dl_url, dest_dir, progress=progress, cancel_event=cancel_event, torrent_save_dir=save_dir, settings=settings)
    return download_torrent_by_id(
        int(result["id"]),
        settings.get("fl_passkey", ""),
        progress=progress,
        cancel_event=cancel_event,
        save_dir=save_dir,
        settings=settings,
    )
