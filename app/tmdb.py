"""Fetch and locally cache movie/TV posters and descriptions from TMDB."""
import datetime
import hashlib
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

from . import config, dlna, subtitles

TMDB_CACHE = os.path.join(config.CACHE_DIR, "tmdb")


def _write_json_atomic(path, obj):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
_EP_RE = re.compile(r"\bS(\d{1,2})E(\d{1,3})\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_JUNK_RE = re.compile(
    r"[ ._-](2160p|1080p|720p|576p|480p|4k|uhd|web[- .]?dl|webrip|bluray|blu-ray|brrip|bdrip|"
    r"hdrip|dvdrip|hdtv|x264|x265|h[ .]?264|h[ .]?265|hevc|amzn|nf|dsnp|hmax|atvp|remux|proper|repack)\b.*",
    re.IGNORECASE,
)


def parse_media_query(path):
    """Extract (query_title, year_or_none, is_tv) from a video filename."""
    stem = os.path.splitext(os.path.basename(path))[0]
    m_ep = _EP_RE.search(stem)
    is_tv = bool(m_ep)
    if m_ep:
        stem = stem[:m_ep.start()]
    else:
        stem = _JUNK_RE.sub("", stem)
    year = None
    m_yr = _YEAR_RE.search(stem)
    if m_yr:
        year = m_yr.group(1)
        stem = stem[:m_yr.start()]
    title = re.sub(r"[._()\[\]-]+", " ", stem).strip()
    return title, year, is_tv


def _request_json(url, api_key):
    headers = {"Accept": "application/json", "User-Agent": "TVStreamer/1.0"}
    # Support both TMDB v3 API key (~32 chars) and v4 Bearer Read Access Token (JWT, >60 chars)
    if len(api_key) > 50 or "." in api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    else:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}api_key={urllib.parse.quote(api_key)}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))


def _download_poster(img_url, poster_local):
    if not img_url:
        return ""
    parsed_img = urllib.parse.urlparse(img_url)
    if parsed_img.scheme != "https" or not parsed_img.hostname or dlna.is_lan_ip(parsed_img.hostname):
        return ""
    if os.path.isfile(poster_local) and os.path.getsize(poster_local) > 0:
        return poster_local
    tmp = f"{poster_local}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        req = urllib.request.Request(img_url, headers={"User-Agent": "TVStreamer/1.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = r.read(10 * 1024 * 1024)
        if data:
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, poster_local)
            return poster_local
    except Exception:  # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
    return ""


def _fetch_cinemeta(title, year, is_tv, key):
    """Free fallback using Stremio's public Cinemeta API (no API key required)."""
    kind = "series" if is_tv else "movie"
    url = f"https://v3-cinemeta.strem.io/catalog/{kind}/top/search={urllib.parse.quote(title)}.json"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "TVStreamer/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    metas = data.get("metas") or []
    if not metas:
        return None
    top = metas[0]
    if year:
        for m in metas[:8]:
            rel = str(m.get("releaseInfo") or m.get("year") or "")
            if rel.startswith(str(year)):
                top = m
                break
    poster_local = _download_poster(top.get("poster"), os.path.join(TMDB_CACHE, key + ".jpg"))
    rel_info = str(top.get("releaseInfo") or top.get("year") or "")
    try:
        rating = round(float(top.get("imdbRating") or 0), 1)
    except (ValueError, TypeError):
        rating = 0.0
    return {
        "title": top.get("name") or title,
        "year": rel_info[:4],
        "rating": rating,
        "overview": (top.get("description") or "").strip(),
        "poster_path": poster_local,
    }


def _translate_overview_ro(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    try:
        return subtitles._google_translate_text(text, "ro").strip() or text
    except Exception:  # noqa: BLE001
        return text


def _fetch_omdb(title, year, is_tv, api_key, cache_key, ui_lang="en", imdb_id=""):
    """Fetch movie/TV metadata from OMDb API (omdbapi.com) and cache poster locally."""
    api_key = (api_key or "").strip()
    if not api_key:
        return None
    params = {"apikey": api_key, "plot": "short"}
    if imdb_id:
        params["i"] = imdb_id
    else:
        params["t"] = title
        params["type"] = "series" if is_tv else "movie"
        if year:
            params["y"] = year
    url = f"https://www.omdbapi.com/?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "TVStreamer/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or str(data.get("Response")).lower() != "true":
        return None

    poster_url = (data.get("Poster") or "").strip()
    if poster_url.upper() == "N/A":
        poster_url = ""
    poster_local = _download_poster(poster_url, os.path.join(TMDB_CACHE, cache_key + ".jpg"))
    overview = (data.get("Plot") or "").strip()
    if overview.upper() == "N/A":
        overview = ""
    if overview and ui_lang == "ro":
        overview = _translate_overview_ro(overview)
    try:
        rating = round(float(data.get("imdbRating") or 0), 1)
    except (TypeError, ValueError):
        rating = 0.0
    split_csv = lambda s: [x.strip() for x in str(s or "").split(",") if x.strip() and x.strip().upper() != "N/A"]
    rt = (data.get("Runtime") or "").strip()
    if rt.upper() == "N/A":
        rt = ""
    return {
        "title": (data.get("Title") or title or "").strip(),
        "year": str(data.get("Year") or "")[:4],
        "rating": rating,
        "runtime": rt,
        "genres": split_csv(data.get("Genre"))[:5],
        "director": split_csv(data.get("Director"))[:3],
        "cast": split_csv(data.get("Actors"))[:6],
        "overview": overview,
        "poster_path": poster_local,
        "backdrop_path": "",
    }


def provider_label(settings: dict) -> str:
    prov = str((settings or {}).get("metadata_provider") or "tmdb").strip().lower()
    return {"tmdb": "TMDB", "omdb": "OMDb", "cinemeta": "Cinemeta"}.get(prov, "TMDB")


def _resolve_metadata_provider(provider=None, omdb_api_key=""):
    if provider is not None:
        return str(provider or "tmdb").strip().lower(), (omdb_api_key or "").strip()
    st = config.load_settings()
    return str(st.get("metadata_provider") or "tmdb").strip().lower(), (omdb_api_key or st.get("omdb_api_key") or "").strip()


def fetch_by_imdb(imdb_id: str, is_tv: bool = False, api_key: str = "", ui_lang: str = "en", provider: str | None = None, omdb_api_key: str = ""):
    """Fetch {title, year, rating, runtime, genres, director, cast, overview, poster_path} by IMDb ID (cached).

    Uses TMDB in ui_lang (ro-RO / en-US) when api_key is set, with automatic Romanian translation fallback
    and Cinemeta fallback when needed.
    """
    imdb_id = (imdb_id or "").strip().lower()
    if not imdb_id:
        return None
    if imdb_id.isdigit():
        imdb_id = "tt" + imdb_id
    if not re.match(r"^tt\d{5,}$", imdb_id):
        return None

    ui_lang = "ro" if ui_lang == "ro" else "en"
    lang_param = "ro-RO" if ui_lang == "ro" else "en-US"
    api_key = (api_key or "").strip()

    os.makedirs(TMDB_CACHE, exist_ok=True)
    prov, omdb_key = _resolve_metadata_provider(provider, omdb_api_key)
    meta_file = os.path.join(TMDB_CACHE, f"imdb_{prov}_{imdb_id}_{ui_lang}.json")
    poster_local = os.path.join(TMDB_CACHE, f"imdb_{imdb_id}.jpg")
    if os.path.isfile(meta_file):
        try:
            with open(meta_file, encoding="utf-8") as f:
                cached = json.load(f)
            if not cached or "genres" in cached:
                return cached or None
        except (OSError, ValueError):
            pass

    # 0. OMDb provider when explicitly selected
    if prov == "omdb" and omdb_key:
        info = _fetch_omdb("", None, is_tv, omdb_key, f"imdb_{imdb_id}", ui_lang=ui_lang, imdb_id=imdb_id)
        if info:
            _write_json_atomic(meta_file, info)
            return info

    # 1. Try TMDB first when provider is TMDB and API key is configured
    if prov == "tmdb" and api_key:
        try:
            find_url = f"https://api.themoviedb.org/3/find/{urllib.parse.quote(imdb_id)}?external_source=imdb_id&language={lang_param}"
            found = _request_json(find_url, api_key)
            m_res = found.get("movie_results") or []
            t_res = found.get("tv_results") or []
            if is_tv and t_res:
                kind, tid = "tv", t_res[0].get("id")
            elif not is_tv and m_res:
                kind, tid = "movie", m_res[0].get("id")
            elif m_res:
                kind, tid = "movie", m_res[0].get("id")
            elif t_res:
                kind, tid = "tv", t_res[0].get("id")
            else:
                kind, tid = None, None

            if tid:
                det_url = f"https://api.themoviedb.org/3/{kind}/{int(tid)}?language={lang_param}&append_to_response=credits"
                det = _request_json(det_url, api_key)
                overview = (det.get("overview") or "").strip()
                if not overview and ui_lang == "ro":
                    try:
                        en_det = _request_json(f"https://api.themoviedb.org/3/{kind}/{int(tid)}?language=en-US", api_key)
                        en_ov = (en_det.get("overview") or "").strip()
                        if en_ov:
                            overview = _translate_overview_ro(en_ov)
                    except Exception:  # noqa: BLE001
                        pass
                p_rel = det.get("poster_path") or ""
                poster_path = _download_poster(
                    f"https://image.tmdb.org/t/p/w342{p_rel}" if p_rel else "",
                    poster_local,
                )
                date_str = det.get("first_air_date") if kind == "tv" else det.get("release_date")
                rt = det.get("runtime")
                if not rt and kind == "tv":
                    epr = det.get("episode_run_time") or []
                    rt = epr[0] if epr else None
                runtime_str = f"{rt} min" if rt else ""
                credits = det.get("credits") or {}
                cast = [c.get("name") for c in (credits.get("cast") or [])[:6] if c.get("name")]
                directors = [
                    c.get("name") for c in (credits.get("crew") or [])
                    if c.get("job") == "Director" and c.get("name")
                ][:3]
                if not directors and kind == "tv":
                    directors = [c.get("name") for c in (det.get("created_by") or [])[:3] if c.get("name")]
                genres = [g.get("name") for g in (det.get("genres") or [])[:5] if g.get("name")]
                info = {
                    "title": (det.get("name") if kind == "tv" else det.get("title")) or "",
                    "year": (date_str or "")[:4],
                    "rating": round(float(det.get("vote_average") or 0), 1),
                    "runtime": runtime_str,
                    "genres": genres,
                    "director": directors,
                    "cast": cast,
                    "overview": overview,
                    "poster_path": poster_path,
                }
                _write_json_atomic(meta_file, info)
                return info
        except Exception:  # noqa: BLE001
            pass

    # 2. Fallback to Cinemeta (with automatic Romanian translation of overview when ui_lang == 'ro')
    kinds = ("series", "movie") if is_tv else ("movie", "series")
    meta = None
    for kind in kinds:
        url = f"https://v3-cinemeta.strem.io/meta/{kind}/{imdb_id}.json"
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "TVStreamer/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8"))
            cand = data.get("meta")
            if isinstance(cand, dict) and str(cand.get("id") or cand.get("imdb_id") or "").lower() == imdb_id:
                meta = cand
                break
        except Exception:  # noqa: BLE001
            continue

    if not meta:
        _write_json_atomic(meta_file, {})
        return None

    poster_path = _download_poster(meta.get("poster"), poster_local)
    rel = str(meta.get("releaseInfo") or meta.get("year") or "")
    try:
        rating = round(float(meta.get("imdbRating") or 0), 1)
    except (ValueError, TypeError):
        rating = 0.0
    overview = (meta.get("description") or "").strip()
    if ui_lang == "ro" and overview:
        overview = _translate_overview_ro(overview)
    info = {
        "title": meta.get("name") or "",
        "year": rel[:4],
        "rating": rating,
        "runtime": (meta.get("runtime") or "").strip(),
        "genres": list(meta.get("genres") or [])[:5],
        "director": list(meta.get("director") or [])[:3],
        "cast": list(meta.get("cast") or [])[:6],
        "overview": overview,
        "poster_path": poster_path,
    }
    _write_json_atomic(meta_file, info)
    return info


def fetch_reviews_by_imdb(imdb_id: str, api_key: str, is_tv: bool = False, limit: int = 6):
    """Fetch public viewer reviews from TMDB by IMDb ID (cached locally)."""
    api_key = (api_key or "").strip()
    imdb_id = (imdb_id or "").strip().lower()
    if not api_key or not imdb_id:
        return []
    if imdb_id.isdigit():
        imdb_id = "tt" + imdb_id
    if not re.match(r"^tt\d{5,}$", imdb_id):
        return []

    os.makedirs(TMDB_CACHE, exist_ok=True)
    rev_file = os.path.join(TMDB_CACHE, f"rev_{imdb_id}.json")
    if os.path.isfile(rev_file):
        try:
            with open(rev_file, encoding="utf-8") as f:
                cached = json.load(f)
            if isinstance(cached, list):
                return cached[:limit]
        except (OSError, ValueError):
            pass

    try:
        find_url = f"https://api.themoviedb.org/3/find/{urllib.parse.quote(imdb_id)}?external_source=imdb_id"
        found = _request_json(find_url, api_key)
    except Exception:  # noqa: BLE001
        return []

    movie_res = found.get("movie_results") or []
    tv_res = found.get("tv_results") or []
    if is_tv and tv_res:
        kind, tid = "tv", tv_res[0].get("id")
    elif not is_tv and movie_res:
        kind, tid = "movie", movie_res[0].get("id")
    elif movie_res:
        kind, tid = "movie", movie_res[0].get("id")
    elif tv_res:
        kind, tid = "tv", tv_res[0].get("id")
    else:
        return []

    if not tid:
        return []

    try:
        rev_url = f"https://api.themoviedb.org/3/{kind}/{tid}/reviews?language=en-US&page=1"
        data = _request_json(rev_url, api_key)
    except Exception:  # noqa: BLE001
        return []

    out = []
    for r in (data.get("results") or [])[:limit]:
        content = (r.get("content") or "").strip()
        if not content:
            continue
        if len(content) > 650:
            content = content[:647].rstrip() + "…"
        ad = r.get("author_details") or {}
        out.append({
            "author": r.get("author") or ad.get("username") or "User",
            "rating": ad.get("rating"),
            "content": content,
            "date": (r.get("created_at") or "")[:10],
        })
    _write_json_atomic(rev_file, out)
    return out


# Official TMDB watch provider IDs (watch_region=RO)
STREAMING_PROVIDERS = {
    "trending": ("All", None),
    "netflix": ("Netflix", "8"),
    "disney": ("Disney+", "337"),
    "max": ("Max (HBO)", "1899"),
    "prime": ("Prime Video", "119"),
    "apple": ("Apple TV+", "350"),
    "skyshowtime": ("SkyShowtime", "1773"),
}

# Popular genre filters: key -> (tmdb_movie_genre_id, tmdb_tv_genre_id)
POPULAR_GENRES = (
    ("", None, None),
    ("action", 28, 10759),
    ("comedy", 35, 35),
    ("horror", 27, 9648),
    ("thriller", 53, 80),
    ("drama", 18, 18),
    ("scifi", 878, 10765),
    ("animation", 16, 16),
    ("romance", 10749, 10749),
    ("adventure", 12, 10759),
    ("crime", 80, 80),
    ("fantasy", 14, 10765),
    ("family", 10751, 10751),
    ("documentary", 99, 99),
)
_GENRE_MAP = {k: (mid, tid) for k, mid, tid in POPULAR_GENRES}


def genre_id_for(genre_key: str, media_type: str = "movie"):
    pair = _GENRE_MAP.get((genre_key or "").lower())
    if not pair:
        return None
    return pair[1] if media_type == "tv" else pair[0]


def cached_tmdb_poster_path(poster_key: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "", str(poster_key or ""))
    if not safe:
        return ""
    p = os.path.join(TMDB_CACHE, f"pop_{safe}.jpg")
    return p if os.path.isfile(p) else ""


def download_popular_poster(poster_key: str, img_url: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "", str(poster_key or ""))
    if not safe or not img_url:
        return ""
    os.makedirs(TMDB_CACHE, exist_ok=True)
    return _download_poster(img_url, os.path.join(TMDB_CACHE, f"pop_{safe}.jpg"))


def fetch_trailer_url(tmdb_id=None, imdb_id: str = "", media_type: str = "movie", api_key: str = "", title: str = "", year: str = "") -> str:
    """Find official YouTube trailer URL via TMDB /videos (cached), with YouTube search fallback."""
    api_key = (api_key or "").strip()
    mtype = "tv" if media_type == "tv" else "movie"
    tid = int(tmdb_id) if tmdb_id and str(tmdb_id).isdigit() else 0
    imdb = (imdb_id or "").strip().lower()
    if imdb.isdigit():
        imdb = "tt" + imdb

    cache_key = f"{mtype}_{tid}" if tid else (f"imdb_{imdb}" if imdb else "")
    cache_file = ""
    if cache_key:
        os.makedirs(TMDB_CACHE, exist_ok=True)
        cache_file = os.path.join(TMDB_CACHE, f"trailer_{cache_key}.json")
        if os.path.isfile(cache_file):
            try:
                with open(cache_file, encoding="utf-8") as f:
                    cached = json.load(f)
                if isinstance(cached, dict) and cached.get("url"):
                    return cached["url"]
            except (OSError, ValueError):
                pass

    if api_key:
        if not tid and imdb and re.match(r"^tt\d{5,}$", imdb):
            try:
                found = _request_json(
                    f"https://api.themoviedb.org/3/find/{urllib.parse.quote(imdb)}?external_source=imdb_id",
                    api_key,
                )
                m_res = found.get("movie_results") or []
                t_res = found.get("tv_results") or []
                if mtype == "tv" and t_res:
                    tid = int(t_res[0].get("id") or 0)
                elif mtype == "movie" and m_res:
                    tid = int(m_res[0].get("id") or 0)
                elif m_res:
                    mtype, tid = "movie", int(m_res[0].get("id") or 0)
                elif t_res:
                    mtype, tid = "tv", int(t_res[0].get("id") or 0)
            except Exception:  # noqa: BLE001
                pass

        if tid:
            try:
                data = _request_json(f"https://api.themoviedb.org/3/{mtype}/{tid}/videos?language=en-US", api_key)
                vids = [
                    v for v in (data.get("results") or [])
                    if (v.get("site") or "").lower() == "youtube" and v.get("key")
                ]
                if vids:
                    def _rank(v):
                        vt = (v.get("type") or "").lower()
                        off = 0 if v.get("official") else 1
                        kind = 0 if vt == "trailer" else (1 if vt == "teaser" else 2)
                        return (kind, off)
                    vids.sort(key=_rank)
                    key = re.sub(r"[^A-Za-z0-9_-]", "", str(vids[0]["key"]))
                    if key:
                        yt_url = f"https://www.youtube.com/watch?v={key}"
                        if cache_file:
                            _write_json_atomic(cache_file, {"url": yt_url})
                        return yt_url
            except Exception:  # noqa: BLE001
                pass

    q = " ".join(x for x in (title, year, "official trailer") if x).strip()
    if q:
        return "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
    return ""


def fetch_imdb_id(tmdb_id, media_type: str = "movie", api_key: str = "") -> str:
    """Resolve a TMDB movie/tv ID to its exact IMDb ID (tt...) via /external_ids."""
    api_key = (api_key or "").strip()
    if not api_key or not tmdb_id:
        return ""
    mtype = "tv" if media_type == "tv" else "movie"
    url = f"https://api.themoviedb.org/3/{mtype}/{int(tmdb_id)}/external_ids"
    try:
        data = _request_json(url, api_key)
        imdb = (data.get("imdb_id") or "").strip()
        return imdb if re.match(r"^tt\d{5,}$", imdb, re.IGNORECASE) else ""
    except Exception:  # noqa: BLE001
        return ""


def fetch_release_status(tmdb_id, media_type: str = "movie", api_key: str = "", release_date: str = "", source: str = "trending") -> dict:
    """Determine if a title is on Streaming/Digital, In Cinemas only, or Upcoming (not released yet).

    Returns {'status': 'streaming'|'cinema'|'upcoming'|'', 'date': 'YYYY-MM-DD'}.
    """
    today = datetime.date.today()
    today_str = today.isoformat()
    rel = (release_date or "")[:10]
    has_full_date = bool(re.match(r"^\d{4}-\d{2}-\d{2}$", rel))

    if media_type == "tv":
        if has_full_date and rel > today_str:
            return {"status": "upcoming", "date": rel}
        return {"status": "streaming", "date": rel}

    # Titles from a specific streaming platform filter are on streaming once released
    if source in ("netflix", "disney", "max", "prime", "apple", "skyshowtime"):
        if has_full_date and rel > today_str:
            return {"status": "upcoming", "date": rel}
        return {"status": "streaming", "date": rel}

    # Only skip /release_dates API call for movies strictly older than 1 full year
    if has_full_date:
        try:
            rd = datetime.date.fromisoformat(rel)
            if (today - rd).days >= 365:
                return {"status": "streaming", "date": rel}
        except ValueError:
            pass

    api_key = (api_key or "").strip()
    if tmdb_id and api_key:
        os.makedirs(TMDB_CACHE, exist_ok=True)
        cache_file = os.path.join(TMDB_CACHE, f"rel_{int(tmdb_id)}.json")
        data = None
        if os.path.isfile(cache_file):
            try:
                if time.time() - os.path.getmtime(cache_file) < 24 * 3600:
                    with open(cache_file, encoding="utf-8") as f:
                        data = json.load(f)
            except (OSError, ValueError):
                data = None
        if data is None:
            try:
                url = f"https://api.themoviedb.org/3/movie/{int(tmdb_id)}/release_dates"
                data = _request_json(url, api_key)
                _write_json_atomic(cache_file, data)
            except Exception:  # noqa: BLE001
                data = {}

        has_digital = False
        has_cinema = False
        earliest_future = ""
        for country in (data.get("results") or []):
            for entry in (country.get("release_dates") or []):
                rtype = int(entry.get("type") or 0)
                d = (entry.get("release_date") or "")[:10]
                if not d or len(d) < 10:
                    continue
                if d <= today_str:
                    if rtype in (4, 5):     # Digital / Streaming or Physical (Blu-ray/DVD)
                        has_digital = True
                    elif rtype in (2, 3):   # Theatrical (Limited / Wide)
                        has_cinema = True
                elif rtype in (2, 3, 4, 5):
                    if not earliest_future or d < earliest_future:
                        earliest_future = d
        if has_digital:
            return {"status": "streaming", "date": rel}
        if has_cinema:
            return {"status": "cinema", "date": rel}
        if earliest_future or (has_full_date and rel > today_str):
            return {"status": "upcoming", "date": earliest_future or rel}

    # Fallback when TMDB API key is absent or release_dates has no entries
    if has_full_date and rel > today_str:
        return {"status": "upcoming", "date": rel}
    if has_full_date:
        try:
            age = (today - datetime.date.fromisoformat(rel)).days
            return {"status": "cinema" if age < 60 else "streaming", "date": rel}
        except ValueError:
            pass
    return {"status": "", "date": rel}


def fetch_popular(source: str = "trending", media_type: str = "movie", api_key: str = "", ui_lang: str = "en", region: str = "RO", page: int = 1, genre: str = ""):
    """Fetch popular movies or TV series from TMDB (by platform & genre) with free Cinemeta fallback."""
    source = (source or "trending").lower()
    if source not in STREAMING_PROVIDERS:
        source = "trending"
    media_type = "tv" if media_type == "tv" else "movie"
    genre = (genre or "").lower()
    if genre not in _GENRE_MAP:
        genre = ""
    gid = genre_id_for(genre, media_type)
    page = max(1, min(int(page or 1), 20))
    api_key = (api_key or "").strip()
    lang_param = "ro-RO" if ui_lang == "ro" else "en-US"
    os.makedirs(TMDB_CACHE, exist_ok=True)
    g_tag = f"_g{genre}" if genre else ""
    cache_file = os.path.join(TMDB_CACHE, f"popular_{source}_{media_type}{g_tag}_{lang_param}_{region}_p{page}.json")

    if os.path.isfile(cache_file):
        try:
            if time.time() - os.path.getmtime(cache_file) < 6 * 3600:
                with open(cache_file, encoding="utf-8") as f:
                    cached = json.load(f)
                if isinstance(cached, list) and cached and "release_date" in cached[0]:
                    return cached
        except (OSError, ValueError):
            pass

    items = []
    if api_key:
        provider_id = STREAMING_PROVIDERS[source][1]
        if provider_id is None and gid is None:
            url = f"https://api.themoviedb.org/3/trending/{media_type}/week?language={lang_param}&page={page}"
        else:
            params = {
                "language": lang_param,
                "sort_by": "popularity.desc",
                "page": page,
            }
            if provider_id is not None:
                params["watch_region"] = region
                params["with_watch_providers"] = provider_id
            if gid is not None:
                params["with_genres"] = str(gid)
            url = f"https://api.themoviedb.org/3/discover/{media_type}?{urllib.parse.urlencode(params)}"
        data = _request_json(url, api_key)
        for r in (data.get("results") or [])[:24]:
            tid = r.get("id")
            if not tid:
                continue
            title = r.get("name") if media_type == "tv" else r.get("title")
            orig = r.get("original_name") if media_type == "tv" else r.get("original_title")
            date_str = r.get("first_air_date") if media_type == "tv" else r.get("release_date")
            p_rel = r.get("poster_path") or ""
            p_key = f"{media_type}_{tid}"
            items.append({
                "key": p_key,
                "tmdb_id": int(tid),
                "imdb_id": "",
                "title": title or orig or "",
                "search_title": orig or title or "",
                "year": (date_str or "")[:4],
                "release_date": (date_str or "")[:10],
                "rating": round(float(r.get("vote_average") or 0), 1),
                "overview": (r.get("overview") or "").strip(),
                "poster_url": f"https://image.tmdb.org/t/p/w342{p_rel}" if p_rel else "",
                "media_type": media_type,
                "genre_ids": list(r.get("genre_ids") or []),
            })
    else:
        if source != "trending":
            raise RuntimeError("TMDB API key required for streaming platform filters.")
        kind = "series" if media_type == "tv" else "movie"
        url = f"https://v3-cinemeta.strem.io/catalog/{kind}/top.json"
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "TVStreamer/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        start = (page - 1) * 20
        for m in (data.get("metas") or [])[start:start + 20]:
            mid = str(m.get("id") or "")
            if not mid:
                continue
            try:
                rating = round(float(m.get("imdbRating") or 0), 1)
            except (ValueError, TypeError):
                rating = 0.0
            items.append({
                "key": f"cm_{mid}",
                "tmdb_id": 0,
                "imdb_id": mid if mid.startswith("tt") else "",
                "title": m.get("name") or "",
                "search_title": m.get("name") or "",
                "year": str(m.get("releaseInfo") or m.get("year") or "")[:4],
                "rating": rating,
                "overview": (m.get("description") or "").strip(),
                "poster_url": m.get("poster") or "",
                "media_type": media_type,
            })

    if items:
        _write_json_atomic(cache_file, items)
    return items


def fetch_recommendations(history_paths, api_key: str = "", ui_lang: str = "en", limit: int = 24):
    """Fetch personalized TMDB recommendations based on recently watched/played videos."""
    api_key = (api_key or "").strip()
    if not api_key:
        raise RuntimeError("TMDB API key required for personalized recommendations.")
    seeds = []
    seen_titles = set()
    for p in (history_paths or []):
        title, year, is_tv = parse_media_query(p)
        if not title:
            continue
        tk = (title.lower(), is_tv)
        if tk not in seen_titles:
            seen_titles.add(tk)
            seeds.append((title, year, is_tv))
        if len(seeds) >= 4:
            break
    if not seeds:
        return []

    lang_param = "ro-RO" if ui_lang == "ro" else "en-US"
    sig = hashlib.sha1(f"{seeds}|{lang_param}".encode("utf-8")).hexdigest()[:12]
    os.makedirs(TMDB_CACHE, exist_ok=True)
    cache_file = os.path.join(TMDB_CACHE, f"rec_{sig}.json")
    if os.path.isfile(cache_file):
        try:
            if time.time() - os.path.getmtime(cache_file) < 4 * 3600:
                with open(cache_file, encoding="utf-8") as f:
                    cached = json.load(f)
                if isinstance(cached, list) and cached and "release_date" in cached[0]:
                    return cached[:limit]
        except (OSError, ValueError):
            pass

    seed_ids = set()
    rec_map = {}
    for title, year, is_tv in seeds:
        ep = "tv" if is_tv else "movie"
        params = {"query": title, "language": lang_param}
        if year:
            params["first_air_date_year" if is_tv else "year"] = year
        try:
            sdata = _request_json(f"https://api.themoviedb.org/3/search/{ep}?{urllib.parse.urlencode(params)}", api_key)
            results = sdata.get("results") or []
            if not results:
                continue
            sid = int(results[0]["id"])
            seed_ids.add((ep, sid))
            rdata = _request_json(f"https://api.themoviedb.org/3/{ep}/{sid}/recommendations?language={lang_param}&page=1", api_key)
            for r in (rdata.get("results") or [])[:12]:
                rid = int(r.get("id") or 0)
                if not rid or (ep, rid) in seed_ids:
                    continue
                key = f"{ep}_{rid}"
                if key in rec_map:
                    rec_map[key]["_score"] += 2.0
                    continue
                rtitle = r.get("name") if ep == "tv" else r.get("title")
                rorig = r.get("original_name") if ep == "tv" else r.get("original_title")
                date_str = r.get("first_air_date") if ep == "tv" else r.get("release_date")
                p_rel = r.get("poster_path") or ""
                rating = round(float(r.get("vote_average") or 0), 1)
                rec_map[key] = {
                    "key": key,
                    "tmdb_id": rid,
                    "imdb_id": "",
                    "title": rtitle or rorig or "",
                    "search_title": rorig or rtitle or "",
                    "year": (date_str or "")[:4],
                    "release_date": (date_str or "")[:10],
                    "rating": rating,
                    "overview": (r.get("overview") or "").strip(),
                    "poster_url": f"https://image.tmdb.org/t/p/w342{p_rel}" if p_rel else "",
                    "media_type": ep,
                    "genre_ids": list(r.get("genre_ids") or []),
                    "_score": rating + min(float(r.get("popularity") or 0) / 50.0, 4.0),
                }
        except Exception:  # noqa: BLE001
            continue

    items = sorted(rec_map.values(), key=lambda x: x["_score"], reverse=True)[:limit]
    for it in items:
        it.pop("_score", None)
    if items:
        _write_json_atomic(cache_file, items)
    return items


def cached_info(path, api_key="", ui_lang="en", provider=None):
    """Fast disk-cache-only lookup for {title, year, rating, overview, poster_path, backdrop_path}."""
    api_key = (api_key or "").strip()
    title, year, is_tv = parse_media_query(path)
    if not title:
        return None
    lang_param = "ro-RO" if ui_lang == "ro" else "en-US"
    pref, _ = _resolve_metadata_provider(provider)
    order = [pref] + [p for p in ("tmdb", "omdb", "cinemeta") if p != pref]
    for prov in order:
        key = hashlib.sha1(f"{prov}|{title.lower()}|{year}|{is_tv}|{lang_param}".encode("utf-8")).hexdigest()
        meta_file = os.path.join(TMDB_CACHE, key + ".json")
        if os.path.isfile(meta_file):
            try:
                with open(meta_file, encoding="utf-8") as f:
                    cached = json.load(f)
                if cached:
                    return cached
            except (OSError, ValueError):
                pass
    return None


def fetch_info(path, api_key="", ui_lang="en", provider=None, omdb_api_key=""):
    """Return dict {title, year, rating, overview, poster_path} or None.

    Supports selectable metadata providers: 'tmdb' (default), 'omdb', or 'cinemeta' (free, no key).
    """
    api_key = (api_key or "").strip()
    title, year, is_tv = parse_media_query(path)
    if not title:
        return None
    lang_param = "ro-RO" if ui_lang == "ro" else "en-US"
    prov, omdb_key = _resolve_metadata_provider(provider, omdb_api_key)
    if prov == "tmdb" and not api_key:
        prov = "cinemeta"
    elif prov == "omdb" and not omdb_key:
        prov = "cinemeta"
    os.makedirs(TMDB_CACHE, exist_ok=True)
    key = hashlib.sha1(f"{prov}|{title.lower()}|{year}|{is_tv}|{lang_param}".encode("utf-8")).hexdigest()
    meta_file = os.path.join(TMDB_CACHE, key + ".json")

    if os.path.isfile(meta_file):
        try:
            with open(meta_file, encoding="utf-8") as f:
                cached = json.load(f)
            return cached or None
        except (OSError, ValueError):
            pass

    if prov == "omdb":
        info = _fetch_omdb(title, year, is_tv, omdb_key, key, ui_lang=ui_lang)
        if not info:
            info = _fetch_cinemeta(title, year, is_tv, key)
            if info and ui_lang == "ro" and info.get("overview"):
                info["overview"] = _translate_overview_ro(info["overview"])
        _write_json_atomic(meta_file, info or {})
        return info

    if prov == "cinemeta" or not api_key:
        info = _fetch_cinemeta(title, year, is_tv, key)
        if info and ui_lang == "ro" and info.get("overview"):
            info["overview"] = _translate_overview_ro(info["overview"])
        _write_json_atomic(meta_file, info or {})
        return info

    endpoint = "tv" if is_tv else "movie"
    params = {"query": title, "language": lang_param}
    if year:
        params["first_air_date_year" if is_tv else "year"] = year
    url = f"https://api.themoviedb.org/3/search/{endpoint}?{urllib.parse.urlencode(params)}"
    data = _request_json(url, api_key)
    results = data.get("results") or []
    if not results and year:
        params.pop("first_air_date_year", None)
        params.pop("year", None)
        url = f"https://api.themoviedb.org/3/search/{endpoint}?{urllib.parse.urlencode(params)}"
        results = _request_json(url, api_key).get("results") or []
    if not results:
        info = _fetch_cinemeta(title, year, is_tv, key)
        if info and ui_lang == "ro" and info.get("overview"):
            info["overview"] = _translate_overview_ro(info["overview"])
        _write_json_atomic(meta_file, info or {})
        return info

    top = results[0]
    overview = (top.get("overview") or "").strip()
    if not overview and lang_param != "en-US":
        try:
            en_url = f"https://api.themoviedb.org/3/{endpoint}/{top['id']}?language=en-US"
            en_ov = (_request_json(en_url, api_key).get("overview") or "").strip()
            overview = _translate_overview_ro(en_ov) if (ui_lang == "ro" and en_ov) else en_ov
        except Exception:  # noqa: BLE001
            pass

    poster_rel = top.get("poster_path")
    poster_local = _download_poster(
        f"https://image.tmdb.org/t/p/w342{poster_rel}" if poster_rel else "",
        os.path.join(TMDB_CACHE, key + ".jpg"),
    )
    backdrop_rel = top.get("backdrop_path")
    backdrop_local = _download_poster(
        f"https://image.tmdb.org/t/p/w780{backdrop_rel}" if backdrop_rel else "",
        os.path.join(TMDB_CACHE, key + "_bg.jpg"),
    )

    date_str = top.get("first_air_date") if is_tv else top.get("release_date")
    info = {
        "title": top.get("name") if is_tv else top.get("title") or title,
        "year": (date_str or "")[:4],
        "rating": round(float(top.get("vote_average") or 0), 1),
        "overview": overview,
        "poster_path": poster_local,
        "backdrop_path": backdrop_local,
    }
    _write_json_atomic(meta_file, info)
    return info


def search_tv_series(query: str, api_key: str = "", ui_lang: str = "ro", limit: int = 10) -> list:
    """Search TV series by title (uses TMDB if api_key is set, else free Cinemeta fallback)."""
    q = (query or "").strip()
    if not q:
        return []
    api_key = (api_key or "").strip()
    out = []
    if api_key:
        try:
            lang_param = "ro-RO" if ui_lang == "ro" else "en-US"
            params = {"query": q, "language": lang_param, "include_adult": "false"}
            url = f"https://api.themoviedb.org/3/search/tv?{urllib.parse.urlencode(params)}"
            data = _request_json(url, api_key)
            for item in (data.get("results") or [])[:limit]:
                title = (item.get("name") or item.get("original_name") or "").strip()
                if not title:
                    continue
                out.append({
                    "title": title,
                    "original_title": (item.get("original_name") or title).strip(),
                    "year": str(item.get("first_air_date") or "")[:4],
                    "rating": round(float(item.get("vote_average") or 0), 1),
                    "tmdb_id": int(item.get("id") or 0),
                    "imdb_id": "",
                    "seasons": 0,
                    "overview": (item.get("overview") or "").strip(),
                })
            if out:
                return out
        except Exception:  # noqa: BLE001
            pass

    # Free Cinemeta fallback (no API key needed)
    try:
        url = f"https://v3-cinemeta.strem.io/catalog/series/top/search={urllib.parse.quote(q)}.json"
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "TVStreamer/1.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
        for m in (data.get("metas") or [])[:limit]:
            title = (m.get("name") or "").strip()
            if not title:
                continue
            rel = str(m.get("releaseInfo") or m.get("year") or "")
            try:
                rating = round(float(m.get("imdbRating") or 0), 1)
            except (TypeError, ValueError):
                rating = 0.0
            imdb_id = str(m.get("imdb_id") or m.get("id") or "").strip()
            if not imdb_id.startswith("tt"):
                imdb_id = ""
            out.append({
                "title": title,
                "original_title": title,
                "year": rel[:4],
                "rating": rating,
                "tmdb_id": 0,
                "imdb_id": imdb_id,
                "seasons": 0,
                "overview": (m.get("description") or "").strip(),
            })
    except Exception:  # noqa: BLE001
        pass
    return out


def fetch_tv_details(tmdb_id: int = 0, imdb_id: str = "", api_key: str = "", ui_lang: str = "ro") -> dict:
    """Fetch number of seasons and IMDb ID for a TV series (TMDB or free Cinemeta fallback)."""
    api_key = (api_key or "").strip()
    imdb_id = (imdb_id or "").strip()
    seasons = 0
    title = ""
    if tmdb_id and api_key:
        try:
            lang_param = "ro-RO" if ui_lang == "ro" else "en-US"
            url = f"https://api.themoviedb.org/3/tv/{int(tmdb_id)}?language={lang_param}&append_to_response=external_ids"
            data = _request_json(url, api_key)
            seasons = int(data.get("number_of_seasons") or 0)
            ext = data.get("external_ids") or {}
            if ext.get("imdb_id"):
                imdb_id = str(ext["imdb_id"]).strip()
            title = (data.get("original_name") or data.get("name") or "").strip()
        except Exception:  # noqa: BLE001
            pass
    if not seasons and imdb_id.startswith("tt"):
        try:
            url = f"https://v3-cinemeta.strem.io/meta/series/{urllib.parse.quote(imdb_id)}.json"
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "TVStreamer/1.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8"))
            meta = data.get("meta") or {}
            if not title:
                title = (meta.get("name") or "").strip()
            vids = meta.get("videos") or []
            max_s = 0
            for v in vids:
                try:
                    sn = int(v.get("season") or 0)
                    if 0 < sn <= 60:
                        max_s = max(max_s, sn)
                except (TypeError, ValueError):
                    pass
            seasons = max_s
        except Exception:  # noqa: BLE001
            pass
    return {"seasons": seasons, "imdb_id": imdb_id, "title": title}
