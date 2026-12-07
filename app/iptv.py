"""IPTV / Live TV playlist (.m3u / .m3u8) loader and parser."""
import os
import re
import urllib.parse
import urllib.request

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


def parse_m3u(text: str) -> list[dict]:
    """Parse an #EXTM3U / #EXTINF playlist into channel dicts."""
    channels = []
    seen = set()
    cur_name = ""
    cur_group = ""
    cur_logo = ""

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            attrs = {k.lower(): v.strip() for k, v in _ATTR_RE.findall(line)}
            cur_group = attrs.get("group-title", "")
            cur_logo = attrs.get("tvg-logo", "")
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
                })
        cur_name = ""
        cur_group = ""
        cur_logo = ""
    return channels


def load_playlist(source: str, timeout: float = 15.0) -> list[dict]:
    """Load and parse an M3U playlist from a local file path or HTTP(S) URL."""
    src = (source or "").strip()
    if not src:
        return []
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

    channels = parse_m3u(text)
    # If the user pasted a direct single .m3u8 stream URL (not an #EXTINF channel list)
    if not channels and is_valid_stream_url(src):
        channels.append({
            "name": os.path.basename(parsed.path) or "Live Stream",
            "url": src,
            "group": "Live",
            "logo": "",
        })
    return channels
