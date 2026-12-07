"""IPTV / Live TV playlist (.m3u / .m3u8) loader, XMLTV EPG parser, and yt-dlp stream resolver."""
import datetime
import gzip
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
_MAX_EPG_BYTES = 15 * 1024 * 1024
_YTDLP_HOSTS = frozenset((
    "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be",
    "twitch.tv", "www.twitch.tv", "m.twitch.tv",
    "vimeo.com", "www.vimeo.com", "dailymotion.com", "www.dailymotion.com",
))

PRESET_PLAYLISTS = [
    ("⭐ Free-TV (Verificat — Global & RO)", "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8"),
    ("🇷🇴 Canale RO (Free / FTA)", "https://iptv-org.github.io/iptv/countries/ro.m3u"),
    ("⚽ Sport Free (iptv-org)", "https://iptv-org.github.io/iptv/categories/sports.m3u"),
    ("🎬 Filme (iptv-org)", "https://iptv-org.github.io/iptv/categories/movies.m3u"),
    ("🎵 Muzică (iptv-org)", "https://iptv-org.github.io/iptv/categories/music.m3u"),
    ("🌍 Documentare (iptv-org)", "https://iptv-org.github.io/iptv/categories/documentary.m3u"),
    ("🧸 Copii / Desene (iptv-org)", "https://iptv-org.github.io/iptv/categories/kids.m3u"),
    ("📰 Știri (iptv-org)", "https://iptv-org.github.io/iptv/categories/news.m3u"),
    ("🇬🇧 International Free TV (EN)", "https://iptv-org.github.io/iptv/languages/eng.m3u"),
    ("🌐 Toate canalele publice (Global)", "https://iptv-org.github.io/iptv/index.m3u"),
]

_MAX_PLAYLIST_BYTES = 10 * 1024 * 1024
_ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')
_ALLOWED_SCHEMES = frozenset(("http", "https", "rtsp", "rtmp", "udp"))


def is_valid_stream_url(url: str) -> bool:
    u = (url or "").strip()
    if not u:
        return False
    parsed = urllib.parse.urlparse(u)
    return parsed.scheme.lower() in _ALLOWED_SCHEMES and bool(parsed.netloc)


def extract_epg_url(text: str) -> str:
    """Extract XMLTV EPG URL from an #EXTM3U header (url-tvg / x-tvg-url)."""
    for raw in (text or "").splitlines()[:5]:
        line = raw.strip()
        if line.startswith("#EXTM3U"):
            attrs = {k.lower(): v.strip() for k, v in _ATTR_RE.findall(line)}
            url = attrs.get("url-tvg") or attrs.get("x-tvg-url") or ""
            if url:
                # Some playlists list multiple comma-separated EPG URLs; take the first HTTP(S) one
                for cand in url.split(","):
                    cand = cand.strip()
                    if cand.lower().startswith(("http://", "https://")):
                        return cand
    return ""


def parse_m3u(text: str) -> list[dict]:
    """Parse an #EXTM3U / #EXTINF playlist into channel dicts."""
    channels = []
    seen = set()
    cur_name = ""
    cur_group = ""
    cur_logo = ""
    cur_tvg_id = ""

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            attrs = {k.lower(): v.strip() for k, v in _ATTR_RE.findall(line)}
            cur_group = attrs.get("group-title", "")
            cur_logo = attrs.get("tvg-logo", "")
            cur_tvg_id = attrs.get("tvg-id", "")
            comma = line.rfind(",")
            cur_name = line[comma + 1:].strip() if comma != -1 else attrs.get("tvg-name", "")
            continue
        if line.startswith("#"):
            continue
        if is_valid_stream_url(line):
            if line not in seen:
                seen.add(line)
                fallback_name = os.path.basename(urllib.parse.urlparse(line).path) or line
                channels.append({
                    "name": cur_name or fallback_name,
                    "url": line,
                    "group": cur_group or "General",
                    "logo": cur_logo,
                    "tvg_id": cur_tvg_id,
                })
        cur_name = ""
        cur_group = ""
        cur_logo = ""
        cur_tvg_id = ""
    return channels


def load_playlist_with_epg(source: str, timeout: float = 15.0) -> tuple[list[dict], str]:
    """Load and parse an M3U playlist and return (channels, epg_url)."""
    src = (source or "").strip()
    if not src:
        return [], ""
    parsed = urllib.parse.urlparse(src)
    if parsed.scheme.lower() in ("http", "https"):
        req = urllib.request.Request(
            src,
            headers={"User-Agent": "TVStreamer/1.0 (IPTV)"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(_MAX_PLAYLIST_BYTES + 1)
        if len(raw) > _MAX_PLAYLIST_BYTES:
            raise ValueError("Playlist exceeds 10 MB limit.")
        text = raw.decode("utf-8", "replace")
    else:
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Playlist not found: {src}")
        if os.path.getsize(src) > _MAX_PLAYLIST_BYTES:
            raise ValueError("Playlist exceeds 10 MB limit.")
        with open(src, "rb") as f:
            text = f.read().decode("utf-8", "replace")

    epg_url = extract_epg_url(text)
    channels = parse_m3u(text)
    # If the user pasted a direct single .m3u8 stream URL (not an #EXTINF channel list)
    if not channels and is_valid_stream_url(src):
        channels.append({
            "name": os.path.basename(parsed.path) or "Live Stream",
            "url": src,
            "group": "Live",
            "logo": "",
            "tvg_id": "",
        })
    return channels, epg_url


def load_playlist(source: str, timeout: float = 15.0) -> list[dict]:
    """Load and parse an M3U playlist from a local file path or HTTP(S) URL."""
    channels, _ = load_playlist_with_epg(source, timeout=timeout)
    return channels


def _parse_xmltv_time(ts: str):
    """Parse XMLTV timestamp 'YYYYMMDDHHMMSS +0200' into aware UTC datetime."""
    s = (ts or "").strip()
    if len(s) < 14:
        return None
    base = s[:14]
    tz_part = s[14:].strip()
    try:
        dt = datetime.datetime.strptime(base, "%Y%m%d%H%M%S")
    except ValueError:
        return None
    offset = datetime.timedelta(0)
    if len(tz_part) >= 5 and tz_part[0] in ("+", "-") and tz_part[1:5].isdigit():
        sign = 1 if tz_part[0] == "+" else -1
        offset = datetime.timedelta(hours=int(tz_part[1:3]), minutes=int(tz_part[3:5])) * sign
    return (dt - offset).replace(tzinfo=datetime.timezone.utc)


def parse_epg_xml(xml_bytes: bytes, now_utc: datetime.datetime | None = None) -> dict[str, dict]:
    """Parse XMLTV bytes and return {channel_id_lower: {'title', 'start', 'stop'}} for programmes airing now."""
    if not xml_bytes:
        return {}
    if xml_bytes[:2] == b"\x1f\x8b":
        xml_bytes = gzip.decompress(xml_bytes)
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    local_tz = datetime.datetime.now().astimezone().tzinfo
    root = ET.fromstring(xml_bytes)
    out: dict[str, dict] = {}
    for prog in root.findall("programme"):
        cid = (prog.get("channel") or "").strip().lower()
        if not cid:
            continue
        st = _parse_xmltv_time(prog.get("start") or "")
        en = _parse_xmltv_time(prog.get("stop") or "")
        if st and en and st <= now < en:
            t_el = prog.find("title")
            title = (t_el.text or "").strip() if t_el is not None else ""
            if title:
                out[cid] = {
                    "title": title,
                    "start": st.astimezone(local_tz).strftime("%H:%M"),
                    "stop": en.astimezone(local_tz).strftime("%H:%M"),
                }
    return out


def fetch_epg_now(epg_url: str, timeout: float = 15.0) -> dict[str, dict]:
    """Download an XMLTV EPG (.xml or .xml.gz) and return currently-airing programmes."""
    url = (epg_url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return {}
    req = urllib.request.Request(url, headers={"User-Agent": "TVStreamer/1.0 (EPG)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(_MAX_EPG_BYTES + 1)
    if len(raw) > _MAX_EPG_BYTES:
        return {}
    return parse_epg_xml(raw)


def needs_ytdlp(url: str) -> bool:
    """Return True if URL is a YouTube/Twitch/Vimeo web page that needs yt-dlp to extract a direct stream."""
    parsed = urllib.parse.urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    return parsed.scheme.lower() in ("http", "https") and host in _YTDLP_HOSTS


def resolve_stream_url(url: str, timeout: float = 18.0) -> str:
    """Resolve a YouTube/Twitch/Vimeo page URL into a direct media stream URL via yt-dlp."""
    u = (url or "").strip()
    if not needs_ytdlp(u):
        return u
    exe = shutil.which("yt-dlp")
    if exe:
        res = subprocess.run(
            [exe, "-g", "-f", "best[ext=mp4]/best", "--no-playlist", u],
            capture_output=True, text=True, timeout=timeout, creationflags=_NO_WINDOW,
        )
        lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip().startswith(("http://", "https://"))]
        if lines:
            return lines[0]
        err = (res.stderr or "").strip().splitlines()
        raise RuntimeError(err[-1] if err else "yt-dlp could not resolve stream URL.")
    try:
        import yt_dlp  # type: ignore
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "format": "best[ext=mp4]/best", "noplaylist": True}) as ydl:
            info = ydl.extract_info(u, download=False)
            if info and info.get("url"):
                return str(info["url"])
    except ImportError:
        pass
    raise RuntimeError(
        "Pentru link-uri YouTube / Twitch Live instalează yt-dlp (ex. în terminal: winget install yt-dlp)."
    )
