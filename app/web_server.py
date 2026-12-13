"""Headless Web Server & Mobile Remote UI (pure Python, zero Qt – runs on Windows, Raspberry Pi, Linux, Termux).

Standalone usage:
    python -m app.web_server --folder /path/to/movies --port 8780
"""
import argparse
import hashlib
import json
import logging
import os
import re
import struct
import threading
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler

from . import config, dlna, filelist, iptv, mkv, opensubtitles, power, subtitles, sysinfo, themes, tmdb, transcoder
from .bandwidth import BandwidthManager, scrub_secrets
from .languages import language_name, matches_language
from .media_server import VIDEO_EXTENSIONS, MediaServer, _ExclusiveHTTPServer

log = logging.getLogger(__name__)
is_lan_ip = dlna.is_lan_ip
_MAX_POST_BYTES = 4 * 1024 * 1024

_JUNK = re.compile(
    r"[ .](2160p|1080p|720p|576p|480p|4k|uhd|web[- .]?dl|webrip|bluray|blu-ray|brrip|bdrip|"
    r"hdrip|dvdrip|hdtv|x264|x265|h[ .]?264|h[ .]?265|hevc|amzn|nf|dsnp|hmax|atvp|remux|proper|repack)\b.*",
    re.IGNORECASE,
)


def _pretty(path):
    name = os.path.splitext(os.path.basename(path))[0]
    name = _JUNK.sub("", name)
    name = re.sub(r"[._]+", " ", name).strip()
    return name or os.path.basename(path)


_PWA_ICON_CACHE: dict[int, bytes] = {}


def _make_pwa_icon_png(size: int = 192) -> bytes:
    """Generate a crisp rounded-badge PNG icon (pure Python, zero Qt/Pillow)."""
    cached = _PWA_ICON_CACHE.get(size)
    if cached is not None:
        return cached
    s = max(32, min(int(size), 512))
    rows = []
    # Draw rounded dark-gradient badge with white centered Play triangle
    rad = s * 0.22
    tx1, ty1 = s * 0.38, s * 0.28
    tx2, ty2 = s * 0.38, s * 0.72
    tx3, ty3 = s * 0.72, s * 0.50
    for y in range(s):
        row = bytearray(1 + s * 4)
        row[0] = 0  # PNG filter type 0
        fy = y / float(s)
        for x in range(s):
            fx = x / float(s)
            # Rounded-rect distance check
            dx = max(0.0, rad - x, x - (s - 1 - rad))
            dy = max(0.0, rad - y, y - (s - 1 - rad))
            if dx * dx + dy * dy > rad * rad:
                continue  # transparent
            # Inside Play triangle? (barycentric half-plane test)
            in_tri = (
                x >= tx1
                and (y - ty1) * (tx3 - tx1) >= (x - tx1) * (ty3 - ty1)
                and (y - ty2) * (tx3 - tx2) <= (x - tx2) * (ty3 - ty2)
            )
            off = 1 + x * 4
            if in_tri:
                row[off:off + 4] = b"\xff\xff\xff\xff"
            else:
                t = (fx + fy) * 0.5
                r_c = int(56 + (139 - 56) * t)
                g_c = int(189 + (92 - 189) * t)
                b_c = int(248 + (246 - 248) * t)
                row[off] = r_c
                row[off + 1] = g_c
                row[off + 2] = b_c
                row[off + 3] = 255
        rows.append(bytes(row))
    raw = b"".join(rows)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", s, s, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, 6))
        + _chunk(b"IEND", b"")
    )
    _PWA_ICON_CACHE[size] = png
    return png


PWA_MANIFEST = {
    "name": "TV Streamer Remote",
    "short_name": "TV Streamer",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#0c0d10",
    "theme_color": "#0c0d10",
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
}


HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0c0d10">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" href="/icon-192.png">
<title>TV Streamer Remote</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #0c0d10; --card: #13151a; --card-border: #22252e; --input-bg: #101216; --input-border: #262a34;
    --text: #f1f3f5; --muted: #8a909e; --btn: #1b1e25; --btn-hover: #242832; --btn-border: #292d38;
    --btn-text: #e6e9ef; --primary-a: #2f7cf6; --primary-b: #2563eb; --primary-ha: #4b8ff8; --primary-hb: #3b76f0;
    --fl-a: #1b1e25; --fl-b: #242832; --pop-a: #1b1e25; --pop-b: #242832; --link: #7ab3ff;
    --hover-item: #1b1e26; --card-hover-border: #3b4254;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    background: var(--bg);
    color: var(--text);
    min-height: 100vh;
  }
  .wrap { max-width: 780px; margin: 0 auto; padding: 16px; }
  h1 {
    font-size: 1.24rem; font-weight: 700; letter-spacing: -0.02em;
    margin: 0 0 14px; display: flex; justify-content: space-between; align-items: center; gap: 8px;
  }
  h1 > span:first-child { color: var(--text); }
  .hdr-right { display: flex; align-items: center; gap: 8px; }
  #state {
    background: var(--btn); border: 1px solid var(--btn-border); border-radius: 8px;
    padding: 4px 10px; font-size: 0.78rem; color: var(--muted); font-weight: 600;
  }
  #langSel { flex: 0 0 auto; min-width: auto; padding: 5px 10px; font-size: 0.82rem; border-radius: 8px; }
  h2 { font-size: 0.92rem; margin: 0 0 10px; color: var(--muted); font-weight: 600; letter-spacing: 0.01em; }
  .card {
    background: var(--card);
    border: 1px solid var(--card-border);
    border-radius: 12px;
    padding: 14px 15px;
    margin-bottom: 12px;
  }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  select, input[type=text] {
    background: var(--input-bg); color: var(--text); border: 1px solid var(--input-border);
    border-radius: 9px; padding: 8px 11px; font-size: 0.9rem;
    transition: border-color 0.15s, background 0.15s;
  }
  select:focus, input[type=text]:focus { outline: none; border-color: var(--primary-a); }
  select { flex: 1; min-width: 120px; }
  input[type=text] { width: 100%; margin-bottom: 10px; }
  button {
    background: var(--btn); color: var(--btn-text); border: 1px solid var(--btn-border);
    border-radius: 9px; padding: 8px 13px; font-size: 0.88rem; font-weight: 500;
    cursor: pointer; transition: background 0.12s, border-color 0.12s;
    touch-action: manipulation; -webkit-tap-highlight-color: transparent;
  }
  button:hover { background: var(--btn-hover); border-color: var(--card-hover-border); }
  button.primary {
    background: var(--primary-a);
    border: 1px solid transparent; color: #fff; font-weight: 600;
  }
  button.primary:hover { background: var(--primary-ha); }
  button.sm { padding: 6px 10px; font-size: 0.82rem; border-radius: 8px; }
  button.active {
    background: var(--btn-hover);
    border-color: var(--card-hover-border); color: var(--text); font-weight: 600;
  }
  button:active { transform: scale(0.97); opacity: 0.9; }
  button:disabled { opacity: 0.45; cursor: not-allowed; transform: none; }
  input[type=range] { width: 100%; accent-color: var(--primary-a); cursor: pointer; }
  .list { max-height: 48vh; overflow-y: auto; display: flex; flex-direction: column; gap: 7px; padding-right: 2px; }
  .list::-webkit-scrollbar, .modal::-webkit-scrollbar { width: 7px; }
  .list::-webkit-scrollbar-thumb, .modal::-webkit-scrollbar-thumb { background: var(--btn-border); border-radius: 999px; }
  .item {
    background: var(--input-bg); border: 1px solid var(--card-border); border-radius: 13px;
    padding: 10px 12px; display: flex; justify-content: space-between; align-items: center; gap: 8px;
    transition: border-color 0.15s, background 0.15s;
  }
  .item:hover { border-color: var(--card-hover-border); background: var(--hover-item); }
  .item .name { font-size: 0.93rem; word-break: break-word; flex: 1; cursor: pointer; }
  .poster-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(118px, 1fr)); gap: 11px; max-height: 58vh; overflow-y: auto; padding: 2px 2px 6px; }
  .p-card { background: var(--input-bg); border: 1px solid var(--card-border); border-radius: 12px; padding: 6px; cursor: pointer; transition: border-color 0.15s, transform 0.12s; display: flex; flex-direction: column; gap: 5px; }
  .p-card:hover { border-color: var(--primary-a); transform: translateY(-1px); }
  .p-thumb { position: relative; width: 100%; aspect-ratio: 2/3; border-radius: 8px; overflow: hidden; background: var(--bg); display: flex; align-items: center; justify-content: center; text-align: center; padding: 6px; color: var(--muted); font-size: 0.78rem; font-weight: 600; }
  .p-thumb img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; display: block; }
  .p-badge { position: absolute; top: 5px; left: 5px; background: rgba(12,13,16,0.84); color: #e6e9ef; border: 1px solid rgba(255,255,255,0.16); border-radius: 5px; padding: 2px 5px; font-size: 0.66rem; font-weight: 700; z-index: 2; }
  .p-ep { position: absolute; top: 5px; right: 5px; background: rgba(12,13,16,0.86); color: #cbd5e1; border: 1px solid rgba(255,255,255,0.16); border-radius: 5px; padding: 2px 5px; font-size: 0.66rem; font-weight: 700; z-index: 2; }
  .p-chk { position: absolute; top: 5px; right: 5px; width: 20px; height: 20px; border-radius: 50%; background: #16a34a; color: #fff; font-size: 0.7rem; font-weight: 800; display: flex; align-items: center; justify-content: center; z-index: 2; }
  .p-prog { position: absolute; left: 5px; right: 5px; bottom: 5px; height: 4px; background: rgba(0,0,0,0.65); border-radius: 2px; overflow: hidden; z-index: 2; }
  .p-prog > div { height: 100%; background: var(--primary-a); }
  .p-title { font-size: 0.82rem; font-weight: 600; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .p-sub { font-size: 0.72rem; color: var(--muted); }
  .ser-hdr { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
  .ser-title { font-size: 1.02rem; font-weight: 700; color: var(--text); flex: 1; }
  .ep-num { display: inline-block; min-width: 24px; color: var(--muted); font-weight: 700; }
  .muted { color: var(--muted); font-size: 0.84rem; }
  .amber { color: #f59e0b; font-weight: 600; font-size: 0.88rem; }
  .gold { color: #eab308; font-weight: 600; font-size: 0.86rem; }
  #status { margin-top: 8px; font-size: 0.86rem; color: var(--link); }
  .hidden { display: none; }
  .meta-box { display: flex; gap: 13px; margin-bottom: 12px; align-items: flex-start; }
  .meta-box img { width: 82px; height: 122px; object-fit: cover; border-radius: 12px; background: var(--input-bg); border: 1px solid var(--card-border); flex-shrink: 0; }
  .meta-desc { font-size: 0.85rem; color: var(--text); opacity: 0.88; margin-top: 5px; line-height: 1.4; }
  .tabs { display: flex; gap: 6px; margin-bottom: 10px; }
  .tabs button { border-radius: 8px; padding: 5px 12px; background: transparent; border-color: transparent; color: var(--muted); }
  .tabs button:hover { background: var(--hover-item); color: var(--text); }
  .tabs button.active { background: var(--btn); border-color: var(--btn-border); color: var(--text); }
  .nav-tabs { display: flex; gap: 4px; margin-bottom: 14px; background: var(--card); padding: 4px; border-radius: 11px; border: 1px solid var(--card-border); }
  .nav-tabs button { flex: 1; padding: 8px 8px; font-size: 0.9rem; font-weight: 600; border-radius: 8px; background: transparent; border-color: transparent; color: var(--muted); }
  .nav-tabs button:hover { background: var(--hover-item); color: var(--text); }
  .nav-tabs button.active { background: var(--btn); border-color: var(--btn-border); color: var(--text); }
  .link-btn { background: transparent; border: none; color: var(--link); padding: 4px 0; font-size: 0.86rem; font-weight: 600; text-align: left; }
  .link-btn:hover { background: transparent; opacity: 0.85; }
  .os-list { max-height: 180px; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; margin-top: 8px; }
  .badge { font-size: 0.74rem; padding: 3px 9px; border-radius: 999px; background: var(--btn); border: 1px solid var(--btn-border); color: var(--btn-text); }
  .badge.fl { background: #423012; border-color: #f59e0b; color: #fcd34d; font-weight: 700; }
  .badge.rec { background: #163a5f; border-color: #38bdf8; color: #7dd3fc; font-weight: 700; }
  .badge.seed { background: #133827; border-color: #22c55e; color: #4ade80; font-weight: 600; }
  .badge.rel-stream { background: #133827; border-color: #22c55e; color: #4ade80; font-weight: 700; }
  .badge.rel-cinema { background: #422b12; border-color: #f59e0b; color: #fbbf24; font-weight: 700; }
  .badge.rel-soon { background: #2b1f4a; border-color: #8b5cf6; color: #c4b5fd; font-weight: 700; }
  .fl-card {
    background: var(--input-bg); border: 1px solid var(--card-border); border-radius: 15px;
    padding: 10px 12px; display: flex; gap: 11px; align-items: center;
    transition: border-color 0.15s, background 0.15s;
  }
  .fl-card:hover { border-color: var(--card-hover-border); background: var(--hover-item); }
  .fl-poster { width: 54px; height: 81px; border-radius: 10px; background: var(--bg); border: 1px solid var(--card-border); flex-shrink: 0; display: flex; align-items: center; justify-content: center; overflow: hidden; color: var(--muted); font-size: 1.3rem; }
  .fl-poster img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .fl-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
  .fl-title { font-weight: 700; font-size: 0.95rem; color: var(--text); }
  .fl-title a { color: var(--text); text-decoration: none; }
  .fl-title a:hover { text-decoration: underline; color: var(--primary-a); }
  .fl-actions { display: flex; flex-direction: column; gap: 6px; flex-shrink: 0; }
  .modal-bg { position: fixed; inset: 0; background: rgba(7, 10, 18, 0.78); backdrop-filter: blur(6px); display: flex; align-items: center; justify-content: center; padding: 14px; z-index: 50; }
  .modal-bg.hidden { display: none; }
  .modal { background: var(--card); border: 1px solid var(--btn-border); border-radius: 20px; max-width: 560px; width: 100%; max-height: 86vh; overflow-y: auto; padding: 18px; box-shadow: 0 18px 48px rgba(0, 0, 0, 0.45); }
  .modal-top { display: flex; gap: 14px; align-items: flex-start; margin-bottom: 12px; }
  .modal-top img { width: 100px; height: 150px; object-fit: cover; border-radius: 12px; background: var(--input-bg); border: 1px solid var(--card-border); flex-shrink: 0; }
  .fl-rel { font-size: 0.78rem; color: var(--muted); word-break: break-all; }
  .fl-badges { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-top: 3px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>
    <span>TV Streamer</span>
    <span class="hdr-right">
      <select id="profSel" class="hidden" aria-label="Profile" style="flex:0 0 auto;min-width:auto;padding:5px 8px;font-size:0.82rem;border-radius:8px;" onchange="switchProfile(this.value)"></select>
      <span class="muted" id="state">Idle</span>
      <select id="langSel" aria-label="Language" onchange="setLang(this.value)">
        <option value="en">EN</option>
        <option value="ro">RO</option>
      </select>
    </span>
  </h1>

  <div class="nav-tabs">
    <button class="active" id="navHome" onclick="setPage('home')">📺 Home</button>
    <button id="navSearch" class="hidden" onclick="setPage('search')">🔍 Search</button>
    <button id="navPopular" onclick="setPage('popular')">🔥 Popular</button>
    <button id="navWatchlist" onclick="setPage('watchlist')">🔖 Watchlist</button>
    <button id="navIptv" onclick="setPage('iptv')">📺 Live TV</button>
  </div>

  <div id="pageHome">
  <div class="card">
    <div class="row">
      <select id="tvs"></select>
      <button id="btnRefresh" onclick="refreshTVs()">Refresh</button>
    </div>
    <div id="status"></div>
  </div>

  <div class="card">
    <div id="now" style="font-weight:600;margin-bottom:8px;">Nothing playing</div>
    <div class="row" style="margin-bottom:10px;">
      <button class="primary" id="btnToggle" onclick="cmd('/api/toggle')">Play / Pause</button>
      <button id="btnStop" onclick="cmd('/api/stop')">Stop</button>
      <button onclick="cmd('/api/skip',{delta:-10})">−10s</button>
      <button onclick="cmd('/api/skip',{delta:30})">+30s</button>
      <button id="btnNextEp" class="hidden" onclick="cmd('/api/next_episode',{})">⏭</button>
      <button id="btnLiveJump" class="hidden" style="background:#7f1d1d;border-color:#ef4444;color:#fecaca;font-weight:700;" onclick="jumpLive()">🔴 LIVE</button>
      <button id="btnMute" onclick="cmd('/api/mute')">Mute</button>
      <button id="btnScreenOff" onclick="cmd('/api/screen_off')">Screen Off</button>
    </div>
    <div class="row">
      <span class="muted" id="pos">0:00</span>
      <input type="range" id="seek" min="0" max="0" value="0" style="flex:1" onchange="cmd('/api/seek',{pos:+this.value})">
      <span class="muted" id="dur">0:00</span>
    </div>
    <div class="row" style="margin-top:8px;">
      <span class="muted" id="lblVol">Vol</span>
      <input type="range" id="vol" min="0" max="100" value="20" style="flex:1" oninput="$('volVal').textContent=this.value" onchange="cmd('/api/volume',{vol:+this.value})">
      <span class="muted" id="volVal">–</span>
    </div>
    <div style="margin-top:8px;">
      <button class="link-btn" id="btnPlayerAdv" onclick="$('playerAdv').classList.toggle('hidden')">▸ Options (Sub sync, Sleep timer)</button>
      <span class="amber hidden" id="sleepLeft" style="margin-left:8px;"></span>
    </div>
    <div id="playerAdv" class="hidden">
      <div class="row" style="margin-top:8px;">
        <span class="muted" id="lblSubSync">Sub sync:</span>
        <button class="sm" onclick="nudgeSync(-0.5)">−0.5s</button>
        <span class="muted" id="syncVal" style="min-width:44px;text-align:center;">0.0s</span>
        <button class="sm" onclick="nudgeSync(0.5)">+0.5s</button>
        <button class="sm" id="btnSyncReset" onclick="setSync(0)">Reset</button>
        <button class="sm" id="btnSyncApply" onclick="applySync()">Apply</button>
      </div>
      <div class="row" style="margin-top:8px;">
        <span class="muted" id="lblSleep">Sleep:</span>
        <select id="sleepMode" onchange="setSleep()">
          <option value="off">Off</option>
          <option value="15">15 min</option>
          <option value="30">30 min</option>
          <option value="45">45 min</option>
          <option value="60">60 min</option>
          <option value="90">90 min</option>
          <option value="end">End of video</option>
        </select>
        <select id="sleepAct" onchange="setSleep()">
          <option value="stop">Stop TV only</option>
          <option value="sleep">Stop TV + Sleep PC</option>
          <option value="shutdown">Stop TV + Shutdown PC</option>
        </select>
      </div>
    </div>
  </div>

  <div class="card hidden" id="pickerCard">
    <div class="meta-box">
      <img id="pickPoster" class="hidden" alt="">
      <div style="flex:1;">
        <h2 id="pickTitle" style="color:#e6e9ee;font-size:1.02rem;margin-bottom:3px;">Selected video</h2>
        <div id="pickMeta" class="gold hidden"></div>
        <div id="pickOverview" class="meta-desc hidden"></div>
      </div>
    </div>
    <div class="row" style="margin-bottom:8px;">
      <span class="muted" id="lblAudio">Audio:</span>
      <select id="pickAudio"></select>
    </div>
    <div class="row" style="margin-bottom:8px;">
      <span class="muted" id="lblSub">Subtitles:</span>
      <select id="pickSub"></select>
    </div>
    <div class="row" style="margin-bottom:10px;">
      <button class="sm" id="btnTranslateSub" onclick="translatePickedSub()">Translate</button>
      <button class="sm" id="btnSearchOS" onclick="searchOS()">OpenSubtitles</button>
    </div>
    <div class="os-list hidden" id="osList"></div>
    <div class="row" style="margin-top:10px;">
      <button class="primary" id="btnPlayPicked" onclick="playPicked()">Play on TV</button>
      <button id="btnAddQueue" onclick="addQueue(pickedId)">+ Queue</button>
      <button id="btnDelPicked" onclick="deletePicked()">🗑</button>
      <button id="btnClosePick" onclick="$('pickerCard').classList.add('hidden')">Close</button>
    </div>
  </div>

  <div class="card hidden" id="cwCard">
    <h2 id="hdrCw">Continue Watching</h2>
    <div class="list" id="cwList"></div>
  </div>

  <div class="card hidden" id="qCard">
    <div class="row" style="justify-content:space-between;margin-bottom:6px;">
      <h2 id="hdrQueue" style="margin:0;">Up Next (Queue)</h2>
      <button class="sm" id="btnClearQueue" onclick="clearQueue()">Clear</button>
    </div>
    <div class="list" id="qList"></div>
  </div>

  <div class="card">
    <div class="tabs" style="justify-content:space-between;align-items:center;flex-wrap:wrap;">
      <div class="row" style="gap:6px;">
        <button class="sm active" id="tabAll" onclick="setKindFilter('all')">All</button>
        <button class="sm" id="tabMovies" onclick="setKindFilter('movie')">Movies</button>
        <button class="sm" id="tabSeries" onclick="setKindFilter('tv')">Series</button>
      </div>
      <div class="row" style="gap:5px;">
        <button class="sm active" id="btnViewGrid" onclick="setViewMode('grid')">Grid</button>
        <button class="sm" id="btnViewList" onclick="setViewMode('list')">List</button>
        <button class="sm" id="btnSurprise" onclick="surpriseMe()">🎲</button>
      </div>
    </div>
    <input type="text" id="filter" placeholder="Search library…" oninput="renderLib()">
    <div id="lib"></div>
  </div>

  <div class="card hidden" id="dlCard">
    <div class="row" style="justify-content:space-between;margin-bottom:8px;">
      <h2 id="hdrDl" style="margin:0;">Downloads</h2>
      <button class="sm" id="btnTurtle" onclick="toggleTurtle()">Turtle Mode</button>
    </div>
    <div class="list" id="dlList"></div>
  </div>

  <div class="card muted" id="sys">Loading system status…</div>
  </div>

  <div id="pageIptv" class="hidden">
  <div class="card">
    <h2 id="hdrIptv">Live TV</h2>
    <div class="row" style="margin-bottom:8px;">
      <select id="iptvPl" onchange="loadIptvChannels()"></select>
      <button class="sm" id="btnIptvFav" onclick="toggleIptvFavOnly()">★</button>
    </div>
    <input type="text" id="iptvFilter" placeholder="Search channels…" oninput="renderIptv()">
    <div class="list" id="iptvList"></div>
  </div>
  </div>

  <div id="pageWatchlist" class="hidden">
  <div class="card">
    <div class="row" style="justify-content:space-between;margin-bottom:10px;">
      <h2 id="hdrWl" style="margin:0;">Watchlist</h2>
      <button class="sm" id="btnWlCheck" onclick="checkWatchlistNow()">Check now</button>
    </div>
    <div class="list" id="wlList"></div>
  </div>
  </div>

  <div id="pageSearch" class="hidden">
  <div class="card" id="flCard">
    <h2 id="hdrFl">FileList</h2>
    <div class="row" style="margin-bottom:8px;">
      <input type="text" id="flQuery" placeholder="Search FileList…" style="flex:1;margin-bottom:0;" onkeydown="if(event.key==='Enter')searchFL('search')">
      <select id="flCat" style="flex:0 0 auto;">
        <option value="video">Movies &amp; Series</option>
        <option value="movies_hd">Movies HD</option>
        <option value="movies_4k">Movies 4K</option>
        <option value="series_hd">Series HD</option>
        <option value="series_4k">Series 4K</option>
        <option value="sport">Sports</option>
        <option value="docs">Documentaries</option>
        <option value="shows">TV Shows</option>
        <option value="all">All</option>
      </select>
      <button class="primary sm" id="btnFlSearch" onclick="searchFL('search')">Search</button>
      <button class="sm" id="btnFlPopular" onclick="searchFL('popular')">Popular</button>
      <button class="sm" id="btnFlLatest" onclick="searchFL('latest')">Latest</button>
    </div>
    <div class="row" style="margin-bottom:8px;">
      <select id="flQual" style="flex:0 0 auto;" onchange="flPage=1;renderFlPage()">
        <option value="all">Quality: All</option>
        <option value="1080p+">1080p / 4K</option>
        <option value="4k">4K only</option>
      </select>
      <label class="muted" style="display:flex;align-items:center;gap:5px;cursor:pointer;">
        <input type="checkbox" id="flOnlyFl" onchange="flPage=1;renderFlPage()">
        <span id="lblOnlyFl">FreeLeech</span>
      </label>
    </div>
    <div class="list" id="flList"></div>
    <div class="row hidden" id="flPager" style="justify-content:center;margin-top:10px;">
      <button class="sm" id="btnFlPrev" onclick="goFlPage(flPage-1)">◀</button>
      <select id="flPageSel" style="flex:0 0 auto;min-width:92px;padding:5px 10px;font-size:0.84rem;" onchange="goFlPage(+this.value)"></select>
      <button class="sm" id="btnFlNext" onclick="goFlPage(flPage+1)">▶</button>
    </div>
  </div>
  </div>

  <div id="pagePopular" class="hidden">
  <div class="card" id="popCard">
    <h2 id="hdrPop">Popular Now</h2>
    <div class="row" style="margin-bottom:8px;">
      <select id="popSource" onchange="popForYou=false;updatePopForYouBtn();popPage=1;loadPopular()">
        <option value="trending">All platforms</option>
        <option value="netflix">Netflix</option>
        <option value="disney">Disney+</option>
        <option value="max">Max (HBO)</option>
        <option value="prime">Prime Video</option>
        <option value="apple">Apple TV+</option>
        <option value="skyshowtime">SkyShowtime</option>
      </select>
      <button class="sm" id="btnPopForYou" onclick="togglePopForYou()">For You</button>
      <select id="popType" style="flex:0 0 auto;" onchange="popPage=1;loadPopular()">
        <option value="movie">Movies</option>
        <option value="tv">Series</option>
      </select>
      <select id="popGenre" style="flex:0 0 auto;" onchange="popPage=1;loadPopular()">
        <option value="">All genres</option>
        <option value="action">Action</option>
        <option value="comedy">Comedy</option>
        <option value="horror">Horror</option>
        <option value="thriller">Thriller</option>
        <option value="drama">Drama</option>
        <option value="scifi">Sci-Fi</option>
        <option value="animation">Animation</option>
        <option value="romance">Romance</option>
        <option value="adventure">Adventure</option>
        <option value="crime">Crime</option>
        <option value="fantasy">Fantasy</option>
        <option value="family">Family</option>
        <option value="documentary">Documentary</option>
      </select>
      <label class="muted" style="display:flex;align-items:center;gap:5px;cursor:pointer;">
        <input type="checkbox" id="popOnlyFl" onchange="popPage=1;loadPopular()">
        <span id="lblPopOnlyFl">Downloadable on FileList</span>
      </label>
      <button class="primary sm" id="btnPopLoad" onclick="loadPopular()">Load</button>
    </div>
    <div class="list" id="popList"></div>
    <div class="row" id="popPager" style="justify-content:center;margin-top:10px;">
      <button class="sm" id="btnPopPrev" onclick="goPopPage(popPage-1)" disabled>◀</button>
      <select id="popPageSel" style="flex:0 0 auto;min-width:92px;padding:5px 10px;font-size:0.84rem;" onchange="goPopPage(+this.value)"></select>
      <button class="sm" id="btnPopNext" onclick="goPopPage(popPage+1)">▶</button>
    </div>
  </div>
  </div>
</div>
<div class="modal-bg hidden" id="flModal" onclick="if(event.target===this)this.classList.add('hidden')">
  <div class="modal">
    <div class="modal-top">
      <img id="flmPoster" class="hidden" alt="">
      <div style="flex:1;min-width:0;">
        <div id="flmTitle" style="font-size:1.08rem;font-weight:700;margin-bottom:4px;"></div>
        <div id="flmSub" class="gold" style="margin-bottom:6px;"></div>
        <div id="flmExtra" class="muted" style="line-height:1.4;"></div>
      </div>
    </div>
    <div id="flmOv" class="meta-desc" style="margin-bottom:10px;"></div>
    <div class="item" style="flex-direction:column;align-items:flex-start;margin-bottom:10px;">
      <div id="flmRel" style="font-size:0.84rem;word-break:break-all;font-weight:600;"></div>
      <div id="flmStats" class="muted" style="margin-top:4px;"></div>
    </div>
    <div style="margin-bottom:12px;">
      <div id="flmRevHdr" style="font-weight:600;font-size:0.88rem;color:#c2c9d4;margin-bottom:6px;">Reviews</div>
      <div id="flmRevs" class="list" style="max-height:160px;"></div>
    </div>
    <div class="row" style="justify-content:space-between;">
      <a id="flmWeb" href="#" target="_blank" rel="noopener noreferrer" style="color:#6ab0ff;font-size:0.88rem;text-decoration:none;"></a>
      <div class="row">
        <button class="primary" id="flmDl">Download</button>
        <button id="flmClose" onclick="$('flModal').classList.add('hidden')">Close</button>
      </div>
    </div>
  </div>
</div>
<script>
const I18N = {
  en: {
    idle: 'Idle', refresh: 'Refresh', searching_tvs: 'Searching TVs…',
    no_tv: 'No TV found', found_tvs: n => `Found ${n} TV(s)`,
    nothing_playing: 'Nothing playing', toggle: 'Play / Pause', stop: 'Stop', mute: 'Mute', screen_off: 'PC Screen Off',
    vol: 'Vol', sub_sync: 'Sub sync:', reset: 'Reset', apply: 'Apply', sync_applied: o => `Subtitle sync: ${o >= 0 ? '+' : ''}${o.toFixed(1)}s`,
    sleep: 'Sleep:', sleep_off: 'Off', sleep_end: 'End of video',
    act_stop: 'Stop TV only', act_sleep: 'Stop TV + Sleep PC', act_shutdown: 'Stop TV + Shutdown PC',
    selected_video: 'Selected video', audio: 'Audio:', subtitles: 'Subtitles:',
    translate_sub: 'Translate sub', translating: 'Translating subtitle…', translated_ok: 'Subtitle translated & selected',
    search_os: 'OpenSubtitles', searching_os: 'Searching OpenSubtitles…', no_os: 'No subtitles found', downloading_os: 'Downloading subtitle…', downloaded_os: 'Subtitle downloaded & selected',
    play_on_tv: 'Play on TV', add_queue: '+ Queue', close: 'Close',
    loading: 'Loading…', default_audio: 'Default', no_subtitles: 'No subtitles',
    continue_watching: 'Continue Watching', resume: 'Resume',
    up_next: 'Up Next (Queue)', clear: 'Clear', added_queue: 'Added to queue',
    tab_all: 'All', tab_movies: 'Movies', tab_series: 'Series', view_grid: 'Posters', view_list: 'List',
    series_back: '← Back', series_season: n => `Season ${n}`, open_torrent: '+ .torrent', torrent_opened: n => `Opened in torrent client: ${n}`,
    dl_url_btn: '+ URL', dl_url_prompt: 'Enter link (http://, https://, or magnet:):', dl_url_started: 'Downloading from URL…', dl_url_done: n => `Downloaded: ${n}`, dl_magnet_ok: 'Magnet link opened in torrent client',
    fl_search_ph: 'Search FileList…', fl_search: 'Search', fl_popular: 'Most Downloaded', fl_latest: 'Recently Added', fl_searching: 'Searching FileList…', fl_none: 'No torrents found',
    fl_cat_video: 'Movies & Series', fl_cat_mhd: 'Movies HD', fl_cat_m4k: 'Movies 4K', fl_cat_shd: 'Series HD', fl_cat_s4k: 'Series 4K', fl_cat_sport: 'Sports', fl_cat_docs: 'Documentaries', fl_cat_shows: 'TV Shows', fl_cat_all: 'All',
    fl_details_tip: 'View details', fl_open_comments: 'View on FileList ↗', fl_dl_btn: 'Download', fl_genres: 'Genres', fl_cast: 'Cast', fl_director: 'Director', fl_no_ov: 'No description available.',
    fl_reviews_hdr: 'Viewer Reviews (TMDB)', fl_reviews_loading: 'Loading reviews…', fl_reviews_none: 'No reviews available.',
    pop_hdr: 'Popular Now', pop_trending: 'All platforms', pop_foryou: 'For You', pop_movies: 'Movies', pop_series: 'Series', pop_only_fl: 'Downloadable on FileList',
    pop_genres: ['All genres','Action','Comedy','Horror','Thriller','Drama','Sci-Fi','Animation','Romance','Adventure','Crime','Fantasy','Family','Documentary'],
    pop_load: 'Load', pop_loading: 'Loading popular titles…', pop_empty: 'No titles found', pop_find_fl: 'FileList',
    rel_streaming: 'Streaming', rel_cinema: 'In Cinemas', rel_upcoming: 'Not released',
    fl_qual_all: 'Quality: All', fl_qual_1080: '1080p / 4K', fl_qual_4k: '4K only', fl_qual_no720: 'Hide 720p', fl_only_fl: 'FreeLeech only', fl_rec: 'RECOMMENDED',
    del_confirm: n => `Move "${n}" to Recycle Bin?`, del_done: 'Moved to Recycle Bin',
    nav_home: 'Library', nav_search: 'FileList', nav_popular: 'Popular', player_adv: '▸ Options (Sub sync, Sleep timer)',
    sub_ext_prefix: 'External: ', sub_emb_prefix: 'Embedded: ', sub_tr_prefix: 'Translated ',
    search_ph: 'Search library…', play: 'Play', add_q_short: '+Q', no_videos: 'No videos',
    downloads: 'Downloads', turtle_on: 'Speed limit: ON', turtle_off: 'Speed limit: OFF', no_dl: 'No active downloads', pause: 'Pause', start: 'Resume',
    preparing: 'Preparing & sending to TV…', playing: 'Playing', error: 'Error: ',
    loading_sys: 'Loading system status…', server_ok: 'Server OK', free: 'free',
    wl_add: '+ Watchlist', wl_added: '✓ Watchlist',
    nav_iptv: 'Live TV', iptv_hdr: 'Live TV', iptv_search_ph: 'Search channels…', iptv_loading: 'Loading channels…', iptv_empty: 'No channels found', profile_default: 'Default', surprise_empty: 'No unwatched videos',
    nav_wl: 'Watchlist', wl_hdr: 'Watchlist', wl_check: 'Check now', wl_empty: 'Your watchlist is empty.', wl_avail: 'Available!', wl_wait: 'Waiting…', wl_remove: 'Remove',
    states: {
      PLAYING: 'Playing', PAUSED_PLAYBACK: 'Paused', STOPPED: 'Stopped',
      TRANSITIONING: 'Loading…', NO_MEDIA_PRESENT: 'Idle', NO_TV: 'No TV'
    }
  },
  ro: {
    idle: 'Inactiv', refresh: 'Actualizează', searching_tvs: 'Se caută TV-uri…',
    no_tv: 'Niciun TV găsit', found_tvs: n => `Am găsit ${n} TV(-uri)`,
    nothing_playing: 'Nu rulează nimic', toggle: 'Redare / Pauză', stop: 'Oprește', mute: 'Mut', screen_off: 'Stinge ecran PC',
    vol: 'Vol', sub_sync: 'Sincr. sub:', reset: 'Reset', apply: 'Aplică', sync_applied: o => `Sincronizare subtitrare: ${o >= 0 ? '+' : ''}${o.toFixed(1)}s`,
    sleep: 'Oprire:', sleep_off: 'Oprit', sleep_end: 'Sfârșitul filmului',
    act_stop: 'Doar oprește TV', act_sleep: 'Oprește TV + Veghe PC', act_shutdown: 'Oprește TV + Oprește PC',
    selected_video: 'Video selectat', audio: 'Audio:', subtitles: 'Subtitrări:',
    translate_sub: 'Traduce sub', translating: 'Se traduce subtitrarea…', translated_ok: 'Subtitrare tradusă și selectată',
    search_os: 'OpenSubtitles', searching_os: 'Se caută pe OpenSubtitles…', no_os: 'Nu s-au găsit subtitrări', downloading_os: 'Se descarcă subtitrarea…', downloaded_os: 'Subtitrare descărcată și selectată',
    play_on_tv: 'Redă pe TV', add_queue: '+ Coadă', close: 'Închide',
    loading: 'Se încarcă…', default_audio: 'Implicit', no_subtitles: 'Fără subtitrări',
    continue_watching: 'Continuă vizionarea', resume: 'Reia',
    up_next: 'Urmează (Coadă)', clear: 'Golește', added_queue: 'Adăugat în coadă',
    tab_all: 'Toate', tab_movies: 'Filme', tab_series: 'Seriale', view_grid: 'Postere', view_list: 'Listă',
    series_back: '← Înapoi', series_season: n => `Sezonul ${n}`, open_torrent: '+ .torrent', torrent_opened: n => `Deschis în clientul de torrent: ${n}`,
    dl_url_btn: '+ Link', dl_url_prompt: 'Introdu link-ul (http://, https:// sau magnet:):', dl_url_started: 'Se descarcă de pe link…', dl_url_done: n => `Descărcat: ${n}`, dl_magnet_ok: 'Link-ul magnet a fost deschis în clientul de torrent',
    fl_search_ph: 'Caută pe FileList…', fl_search: 'Caută', fl_popular: 'Cele mai descărcate', fl_latest: 'Nou adăugate', fl_searching: 'Se caută pe FileList…', fl_none: 'Nu s-au găsit torrente',
    fl_cat_video: 'Filme & Seriale', fl_cat_mhd: 'Filme HD', fl_cat_m4k: 'Filme 4K', fl_cat_shd: 'Seriale HD', fl_cat_s4k: 'Seriale 4K', fl_cat_sport: 'Sport', fl_cat_docs: 'Documentare', fl_cat_shows: 'Emisiuni TV', fl_cat_all: 'Toate',
    fl_details_tip: 'Vezi detalii', fl_open_comments: 'Vezi pe FileList ↗', fl_dl_btn: 'Descarcă', fl_genres: 'Genuri', fl_cast: 'Actori', fl_director: 'Regizor', fl_no_ov: 'Nicio descriere disponibilă.',
    fl_reviews_hdr: 'Recenzii spectatori (TMDB)', fl_reviews_loading: 'Se încarcă recenziile…', fl_reviews_none: 'Nu există recenzii disponibile.',
    pop_hdr: 'Populare acum', pop_trending: 'Toate platformele', pop_foryou: 'Pentru tine', pop_movies: 'Filme', pop_series: 'Seriale', pop_only_fl: 'Doar pe FileList',
    pop_genres: ['Toate genurile','Acțiune','Comedie','Horror','Thriller','Dramă','SF','Animație','Romantic','Aventură','Crimă','Fantezie','Familie','Documentar'],
    pop_load: 'Încarcă', pop_loading: 'Se încarcă titlurile populare…', pop_empty: 'Nu s-au găsit titluri', pop_find_fl: 'FileList',
    rel_streaming: 'Streaming', rel_cinema: 'În cinema', rel_upcoming: 'Nu a apărut',
    fl_qual_all: 'Calitate: Toate', fl_qual_1080: 'Doar 1080p / 4K', fl_qual_4k: 'Doar 4K', fl_qual_no720: 'Ascunde 720p', fl_only_fl: 'Doar FreeLeech', fl_rec: 'RECOMANDAT',
    del_confirm: n => `Muți „${n}” în Recycle Bin?`, del_done: 'Mutat în Recycle Bin',
    nav_home: 'Bibliotecă', nav_search: 'FileList', nav_popular: 'Populare', player_adv: '▸ Opțiuni (Sincr. sub, Oprire automată)',
    sub_ext_prefix: 'Externă: ', sub_emb_prefix: 'Încorporată: ', sub_tr_prefix: 'Tradusă ',
    search_ph: 'Caută în bibliotecă…', play: 'Redă', add_q_short: '+C', no_videos: 'Niciun fișier video',
    downloads: 'Descărcări', turtle_on: 'Limită viteză: PORNITĂ', turtle_off: 'Limită viteză: OPRITĂ', no_dl: 'Nicio descărcare activă', pause: 'Pauză', start: 'Reia',
    preparing: 'Se pregătește și se trimite la TV…', playing: 'Redare', error: 'Eroare: ',
    loading_sys: 'Se încarcă starea sistemului…', server_ok: 'Server OK', free: 'liber',
    wl_add: '+ De văzut', wl_added: '✓ De văzut',
    nav_iptv: 'Live TV', iptv_hdr: 'Live TV', iptv_search_ph: 'Caută canale…', iptv_loading: 'Se încarcă canalele…', iptv_empty: 'Niciun canal găsit', profile_default: 'Principal', surprise_empty: 'Nu sunt filme nevăzute',
    nav_wl: 'De văzut', wl_hdr: 'De văzut (Watchlist)', wl_check: 'Verifică acum', wl_empty: 'Lista este goală.', wl_avail: 'Disponibil!', wl_wait: 'Se așteaptă…', wl_remove: 'Elimină',
    states: {
      PLAYING: 'Redare', PAUSED_PLAYBACK: 'Pauză', STOPPED: 'Oprit',
      TRANSITIONING: 'Se încarcă…', NO_MEDIA_PRESENT: 'Inactiv', NO_TV: 'Fără TV'
    }
  }
};
let lang = localStorage.getItem('tvs_lang') || 'en';
let kindFilter = 'all', viewMode = localStorage.getItem('tvs_view') || 'grid', activeSeriesKey = null, activeSeason = null, libSeriesKeys = [], popForYou = false, subOffset = 0.0;
let library = [], continueWatching = [], pickedId = null, pickedTracks = null, lastStatus = null, lastSys = null, lastTvs = [], lastDl = null, flResults = [], flMetaCache = {}, flPage = 1, popPage = 1, osResults = [], dlItems = [], popItems = [];
const $ = id => document.getElementById(id);
const T = k => (I18N[lang] || I18N.en)[k];
const fmt = s => { s=Math.max(0,Math.floor(s||0)); const h=Math.floor(s/3600), m=Math.floor(s%3600/60), sc=s%60; return h?`${h}:${String(m).padStart(2,'0')}:${String(sc).padStart(2,'0')}`:`${m}:${String(sc).padStart(2,'0')}`; };
const esc = s => String(s||'').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function applyLang(){
  document.documentElement.lang = lang;
  $('langSel').value = lang;
  $('btnRefresh').textContent = T('refresh');
  $('btnToggle').textContent = T('toggle');
  $('btnStop').textContent = T('stop');
  $('btnMute').textContent = T('mute');
  $('btnScreenOff').textContent = T('screen_off');
  $('lblVol').textContent = T('vol');
  $('lblSubSync').textContent = T('sub_sync');
  $('btnSyncReset').textContent = T('reset');
  $('btnSyncApply').textContent = T('apply');
  $('lblSleep').textContent = T('sleep');
  $('sleepMode').options[0].textContent = T('sleep_off');
  $('sleepMode').options[6].textContent = T('sleep_end');
  $('sleepAct').options[0].textContent = T('act_stop');
  $('sleepAct').options[1].textContent = T('act_sleep');
  $('sleepAct').options[2].textContent = T('act_shutdown');
  $('lblAudio').textContent = T('audio');
  $('lblSub').textContent = T('subtitles');
  $('btnTranslateSub').textContent = T('translate_sub');
  $('btnSearchOS').textContent = T('search_os');
  $('btnPlayPicked').textContent = T('play_on_tv');
  $('btnAddQueue').textContent = T('add_queue');
  $('btnClosePick').textContent = T('close');
  $('hdrCw').textContent = T('continue_watching');
  $('hdrQueue').textContent = T('up_next');
  $('btnClearQueue').textContent = T('clear');
  $('tabAll').textContent = T('tab_all');
  $('tabMovies').textContent = T('tab_movies');
  $('tabSeries').textContent = T('tab_series');
  $('btnViewGrid').textContent = T('view_grid');
  $('btnViewList').textContent = T('view_list');
  $('btnViewGrid').classList.toggle('active', viewMode === 'grid');
  $('btnViewList').classList.toggle('active', viewMode === 'list');
  $('btnSearchOS').textContent = subProvLabel;
  $('hdrFl').textContent = torProvLabel;
  $('flQuery').placeholder = T('fl_search_ph').replace('FileList', torProvLabel);
  $('btnFlSearch').textContent = T('fl_search');
  $('btnFlPopular').textContent = T('fl_popular');
  $('btnFlLatest').textContent = T('fl_latest');
  $('flCat').options[0].textContent = T('fl_cat_video');
  $('flCat').options[1].textContent = T('fl_cat_mhd');
  $('flCat').options[2].textContent = T('fl_cat_m4k');
  $('flCat').options[3].textContent = T('fl_cat_shd');
  $('flCat').options[4].textContent = T('fl_cat_s4k');
  $('flCat').options[5].textContent = T('fl_cat_sport');
  $('flCat').options[6].textContent = T('fl_cat_docs');
  $('flCat').options[7].textContent = T('fl_cat_shows');
  $('flCat').options[8].textContent = T('fl_cat_all');
  $('hdrPop').textContent = T('pop_hdr');
  $('popSource').options[0].textContent = T('pop_trending');
  $('btnPopForYou').textContent = T('pop_foryou');
  $('flQual').options[0].textContent = T('fl_qual_all');
  $('flQual').options[1].textContent = T('fl_qual_1080');
  $('flQual').options[2].textContent = T('fl_qual_4k');
  $('lblOnlyFl').textContent = T('fl_only_fl');
  if($('flOnlyFl') && $('flOnlyFl').parentElement) $('flOnlyFl').parentElement.classList.toggle('hidden', torProv === 'yts' || torProv === '1337x');
  $('popType').options[0].textContent = T('pop_movies');
  $('popType').options[1].textContent = T('pop_series');
  (T('pop_genres') || []).forEach((g, idx) => { if($('popGenre').options[idx]) $('popGenre').options[idx].textContent = g; });
  $('lblPopOnlyFl').textContent = T('pop_only_fl').replace('FileList', torProvLabel);
  $('btnPopLoad').textContent = T('pop_load');
  $('navHome').textContent = T('nav_home');
  $('navSearch').textContent = torProvLabel;
  $('navPopular').textContent = T('nav_popular');
  if($('navIptv')) $('navIptv').textContent = T('nav_iptv');
  if($('hdrIptv')) $('hdrIptv').textContent = T('iptv_hdr');
  if($('iptvFilter')) $('iptvFilter').placeholder = T('iptv_search_ph');
  if($('navWatchlist')) $('navWatchlist').textContent = T('nav_wl');
  if($('hdrWl')) $('hdrWl').textContent = T('wl_hdr');
  if($('btnWlCheck')) $('btnWlCheck').textContent = T('wl_check');
  $('btnPlayerAdv').textContent = T('player_adv');
  $('filter').placeholder = T('search_ph');
  $('hdrDl').textContent = T('downloads');
  if(!lastTvs.length && $('tvs').options.length) $('tvs').options[0].textContent = T('no_tv');
  if(pickedId === null) $('pickTitle').textContent = T('selected_video');
  if(pickedTracks) renderPickedTracks();
  renderCW();
  renderLib();
  if(lastDl) renderDownloads(lastDl);
  if(lastStatus) renderStatus(lastStatus); else { $('state').textContent = T('idle'); $('now').textContent = T('nothing_playing'); }
  if(lastSys) renderSys(lastSys); else $('sys').textContent = T('loading_sys');
}
async function setLang(code){
  if(!I18N[code]) return;
  lang = code;
  localStorage.setItem('tvs_lang', code);
  applyLang();
  try { await api('/api/lang', {lang: code}); } catch(e){}
}
let popLoaded = false, flLoaded = false, flEnabled = false, wlKeys = new Set();
let iptvLoaded = false, iptvChannels = [], iptvFavs = new Set(), iptvFavOnly = false;
let torProv = 'filelist', torProvLabel = 'FileList', subProvLabel = 'OpenSubtitles';
let lastCfgSig = '', lastFoldersKey = '', lastMetaProv = '';
function setPage(p){
  $('pageHome').classList.toggle('hidden', p !== 'home');
  $('pageSearch').classList.toggle('hidden', p !== 'search');
  $('pagePopular').classList.toggle('hidden', p !== 'popular');
  $('pageWatchlist').classList.toggle('hidden', p !== 'watchlist');
  $('pageIptv').classList.toggle('hidden', p !== 'iptv');
  $('navHome').classList.toggle('active', p === 'home');
  $('navSearch').classList.toggle('active', p === 'search');
  $('navPopular').classList.toggle('active', p === 'popular');
  $('navWatchlist').classList.toggle('active', p === 'watchlist');
  $('navIptv').classList.toggle('active', p === 'iptv');
  if(p === 'popular' && !popLoaded){ popLoaded = true; loadPopular(); }
  if(p === 'watchlist'){ loadWatchlist(); }
  if(p === 'iptv' && !iptvLoaded){ iptvLoaded = true; loadIptvPlaylists(); }
  if(p === 'search' && !flLoaded && flEnabled){
    flLoaded = true;
    if(!$('flQuery').value.trim()) searchFL('latest');
  }
}
function applyTheme(t, tid){
  if(!t) return;
  const r = document.documentElement.style;
  r.setProperty('color-scheme', tid === 'light' ? 'light' : 'dark');
  const map = {
    '--bg': t.bg, '--card': t.card, '--card-border': t.card_border, '--input-bg': t.input_bg,
    '--input-border': t.input_border, '--text': t.text, '--muted': t.muted, '--btn': t.btn,
    '--btn-hover': t.btn_hover, '--btn-border': t.btn_border, '--btn-text': t.btn_text,
    '--primary-a': t.primary_a, '--primary-b': t.primary_b, '--primary-ha': t.primary_ha,
    '--primary-hb': t.primary_hb, '--fl-a': t.fl_border, '--fl-b': t.primary_a,
    '--pop-a': t.pop_border, '--pop-b': t.primary_b, '--link': t.link,
    '--hover-item': t.hover_item, '--card-hover-border': t.card_hover_border
  };
  Object.entries(map).forEach(([k, v]) => { if(v) r.setProperty(k, v); });
}
async function initLang(isLiveSync){
  try {
    const d = await api('/api/lang');
    const prevTor = torProv, prevFlEn = flEnabled, prevFolders = lastFoldersKey, prevMeta = lastMetaProv;
    if(d.lang && I18N[d.lang] && (isLiveSync || !localStorage.getItem('tvs_lang'))) lang = d.lang;
    flEnabled = !!d.filelist_configured;
    if(d.torrent_provider) torProv = d.torrent_provider;
    if(d.torrent_provider_label) torProvLabel = d.torrent_provider_label;
    if(d.subtitle_provider_label) subProvLabel = d.subtitle_provider_label;
    if(d.folders_key !== undefined) lastFoldersKey = d.folders_key;
    if(d.metadata_provider) lastMetaProv = d.metadata_provider;
    if(d.cfg_sig) lastCfgSig = d.cfg_sig;
    $('navSearch').classList.toggle('hidden', !flEnabled);
    if(Array.isArray(d.watchlist_keys)) wlKeys = new Set(d.watchlist_keys);
    if(Array.isArray(d.profiles) && $('profSel')){
      const hasCustom = d.profiles.length > 0;
      $('profSel').classList.toggle('hidden', !hasCustom);
      if(hasCustom){
        const cur = d.active_profile || '';
        $('profSel').innerHTML = `<option value="">👤 ${esc(T('profile_default'))}</option>` + d.profiles.map(p => `<option value="${esc(p)}">👤 ${esc(p)}</option>`).join('');
        $('profSel').value = cur;
      }
    }
    if(d.theme) applyTheme(d.theme, d.theme_id);
    if(isLiveSync){
      if(torProv !== prevTor || flEnabled !== prevFlEn){
        flResults = [];
        flLoaded = false;
        if(!flEnabled && !$('pageSearch').classList.contains('hidden')) setPage('home');
        else if(flEnabled && !$('pageSearch').classList.contains('hidden')) searchFL($('flQuery').value.trim() ? 'search' : 'latest');
        if(popItems.length) renderPopItems();
      }
      if(lastFoldersKey !== prevFolders || lastMetaProv !== prevMeta){
        loadLib();
      }
    }
  } catch(e){}
  applyLang();
}
async function api(url, body, method){
  const headers = {'X-Req': '1'};
  let opts = {headers};
  if(body !== undefined){
    headers['Content-Type'] = 'application/json';
    opts = {method: method||'POST', headers, body: JSON.stringify(body)};
  } else if(method){
    opts = {method, headers};
  }
  const r = await fetch(url, opts);
  const d = await r.json();
  if(!r.ok) throw new Error(d.error || r.statusText);
  return d;
}
async function refreshTVs(){
  $('status').textContent = T('searching_tvs');
  try {
    const d = await api('/api/tvs?refresh=1');
    lastTvs = d.tvs || [];
    $('tvs').innerHTML = lastTvs.map((t,i)=>`<option value="${i}" ${i===d.selected?'selected':''}>${esc(t.name)} (${esc(t.ip)})</option>`).join('') || `<option>${T('no_tv')}</option>`;
    $('status').textContent = lastTvs.length ? T('found_tvs')(lastTvs.length) : T('no_tv');
  } catch(e){ $('status').textContent = e.message; }
}
$('tvs').onchange = () => cmd('/api/select_tv', {index: +$('tvs').value});
function setKindFilter(k){
  kindFilter = k;
  $('tabAll').classList.toggle('active', k==='all');
  $('tabMovies').classList.toggle('active', k==='movie');
  $('tabSeries').classList.toggle('active', k==='tv');
  renderLib();
}
async function loadLib(){
  const d = await api('/api/library');
  library = d.items || [];
  continueWatching = d.continue_watching || [];
  renderCW();
  renderLib();
  loadQueue();
}
function renderCW(){
  $('cwCard').classList.toggle('hidden', !continueWatching.length);
  $('cwList').innerHTML = continueWatching.map(x => `<div class="item"><span class="name" onclick="openPicker(${x.id})">${esc(x.name)} <span class="muted">◐ ${fmt(x.pos)}</span></span><button class="primary sm" onclick="playQuick(${x.id}, true)">${T('resume')}</button><button class="sm" onclick="removeCW(${x.id})">✕</button></div>`).join('');
}
async function removeCW(id){
  try { await api('/api/continue_watching?id=' + id, undefined, 'DELETE'); loadLib(); } catch(e){ $('status').textContent = T('error') + e.message; }
}
function setViewMode(m){
  viewMode = m;
  localStorage.setItem('tvs_view', m);
  $('btnViewGrid').classList.toggle('active', m === 'grid');
  $('btnViewList').classList.toggle('active', m === 'list');
  if(m !== 'grid') activeSeriesKey = null;
  renderLib();
}
function openSeries(idx){
  activeSeriesKey = (typeof idx === 'number' ? libSeriesKeys[idx] : idx) || null;
  activeSeason = null;
  renderLib();
}
function closeSeries(){
  activeSeriesKey = null;
  activeSeason = null;
  renderLib();
}
function pickSeason(n){
  activeSeason = n;
  renderLib();
}
function renderLib(){
  const q = $('filter').value.toLowerCase().trim();
  const items = library.filter(x => (kindFilter==='all' || x.kind===kindFilter) && (!q || x.name.toLowerCase().includes(q) || (x.series_title||'').toLowerCase().includes(q)));
  const el = $('lib');
  if(!items.length){ el.className = 'list'; el.innerHTML = `<div class="muted">${T('no_videos')}</div>`; return; }

  if(viewMode === 'list'){
    el.className = 'list';
    el.innerHTML = items.map(x => {
      const b = (x.badges||[]).map(t => `<span class="badge">${esc(t)}</span>`).join(' ');
      const chk = x.watched ? ' ✓' : '';
      return `<div class="item"><span class="name" onclick="openPicker(${x.id})">${esc(x.name)}${chk} ${b}</span><button class="sm" onclick="addQueue(${x.id})">${T('add_q_short')}</button><button class="primary sm" onclick="playQuick(${x.id}, false)">${T('play')}</button></div>`;
    }).join('');
    return;
  }

  // Group series episodes together for Poster Grid
  const seriesMap = new Map();
  const movies = [];
  items.forEach(x => {
    if(x.kind === 'tv'){
      const sk = 'tv|' + (x.series_title || x.title || x.name).toLowerCase();
      if(!seriesMap.has(sk)){
        seriesMap.set(sk, {key: sk, title: x.series_title || x.title || x.name, year: x.year || '', sampleId: x.id, has_poster: x.has_poster, badges: x.badges || [], episodes: []});
      }
      seriesMap.get(sk).episodes.push(x);
    } else {
      movies.push(x);
    }
  });

  // Series drill-down: Season pills + numbered episodes (1. 2. 3. ...)
  if(activeSeriesKey && seriesMap.has(activeSeriesKey)){
    const ser = seriesMap.get(activeSeriesKey);
    const seasons = new Map();
    ser.episodes.forEach(ep => {
      const sn = ep.season || 1;
      if(!seasons.has(sn)) seasons.set(sn, []);
      seasons.get(sn).push(ep);
    });
    const sNums = Array.from(seasons.keys()).sort((a,b)=>a-b);
    if(!seasons.has(activeSeason)) activeSeason = sNums[0] || 1;
    const eps = (seasons.get(activeSeason) || []).slice().sort((a,b) => (a.episode||999999)-(b.episode||999999) || a.name.localeCompare(b.name));
    el.className = '';
    el.innerHTML =
      `<div class="ser-hdr"><button class="sm" onclick="closeSeries()">${T('series_back')}</button><div class="ser-title">${esc(ser.title)}</div></div>`
      + `<div class="tabs">${sNums.map(sn => `<button class="sm ${sn===activeSeason?'active':''}" onclick="pickSeason(${sn})">${T('series_season')(sn)}</button>`).join('')}</div>`
      + `<div class="list">`
      + eps.map((ep, idx) => {
          const num = ep.episode || (idx + 1);
          const chk = ep.watched ? ' <span style="color:#4ade80;font-weight:700;">✓</span>' : '';
          const res = ep.pos > 60 ? ` <span class="muted">· ◐ ${fmt(ep.pos)}</span>` : '';
          return `<div class="item"><span class="name" onclick="openPicker(${ep.id})"><span class="ep-num">${num}.</span> ${esc(ep.name)}${chk}${res}</span><button class="sm" onclick="addQueue(${ep.id})">${T('add_q_short')}</button><button class="primary sm" onclick="playQuick(${ep.id}, false)">${T('play')}</button></div>`;
        }).join('')
      + `</div>`;
    return;
  }

  activeSeriesKey = null;
  const cards = [];
  seriesMap.forEach(s => cards.push({is_series: true, key: s.key, title: s.title, year: s.year, id: s.sampleId, has_poster: s.has_poster, badges: s.badges, epCount: s.episodes.length}));
  movies.forEach(m => cards.push({is_series: false, title: m.title || m.name, year: m.year || '', id: m.id, has_poster: m.has_poster, badges: m.badges || [], watched: m.watched, pos: m.pos}));
  cards.sort((a,b) => a.title.localeCompare(b.title));

  libSeriesKeys = [];
  el.className = 'poster-grid';
  el.innerHTML = cards.map(c => {
    const img = c.has_poster ? `<img src="/api/poster?id=${c.id}" loading="lazy" alt="">` : esc(c.title);
    const b = c.badges.length ? `<span class="p-badge">${esc(c.badges.slice(0,2).join(' · '))}</span>` : '';
    const tr = c.is_series ? `<span class="p-ep">${c.epCount} ep</span>` : (c.watched ? `<span class="p-chk">✓</span>` : '');
    const prog = (!c.is_series && c.pos > 60) ? `<div class="p-prog"><div style="width:35%"></div></div>` : '';
    let onclick;
    if(c.is_series){
      const sIdx = libSeriesKeys.length;
      libSeriesKeys.push(c.key);
      onclick = `openSeries(${sIdx})`;
    } else {
      onclick = `openPicker(${c.id})`;
    }
    return `<div class="p-card" onclick="${onclick}"><div class="p-thumb">${img}${b}${tr}${prog}</div><div class="p-title" title="${esc(c.title)}">${esc(c.title)}</div><div class="p-sub">${esc(c.year || (c.is_series ? T('tab_series') : ''))}</div></div>`;
  }).join('');
}
function renderPickedTracks(){
  const d = pickedTracks;
  if(!d) return;
  $('pickAudio').innerHTML = (d.audios||[]).map(a => `<option value="${a.audio_idx}" ${a.default?'selected':''}>${esc(a.label)}</option>`).join('') || `<option value="">${T('default_audio')}</option>`;
  $('pickSub').innerHTML = (d.subtitles||[]).map((s,i) => {
    let lbl = s.type==='none' ? T('no_subtitles') : (s.label || '');
    lbl = lbl.replace(/^External:\\s*/, T('sub_ext_prefix')).replace(/^Embedded:\\s*/, T('sub_emb_prefix')).replace(/^Translated\\s+/, T('sub_tr_prefix'));
    return `<option value="${i}" ${i===d.best_sub?'selected':''}>${esc(lbl)}</option>`;
  }).join('');
}
async function openPicker(id){
  pickedId = id;
  pickedTracks = null;
  const item = library.find(x => x.id === id);
  $('pickTitle').textContent = item ? item.name : T('selected_video');
  $('pickPoster').classList.add('hidden');
  $('pickMeta').classList.add('hidden');
  $('pickOverview').classList.add('hidden');
  $('osList').classList.add('hidden');
  $('osList').innerHTML = '';
  $('pickAudio').innerHTML = `<option>${T('loading')}</option>`;
  $('pickSub').innerHTML = `<option>${T('loading')}</option>`;
  $('pickerCard').classList.remove('hidden');
  $('pickerCard').scrollIntoView({behavior:'smooth', block:'nearest'});
  api('/api/meta?id=' + id).then(m => {
    if(pickedId !== id || !m || !m.title) return;
    const parts = [];
    if(m.year) parts.push(m.year);
    if(m.rating) parts.push('★ ' + m.rating + '/10');
    if(parts.length){ $('pickMeta').textContent = parts.join('  •  '); $('pickMeta').classList.remove('hidden'); }
    if(m.overview){
      $('pickOverview').textContent = m.overview.length > 260 ? m.overview.slice(0, 257).trim() + '…' : m.overview;
      $('pickOverview').classList.remove('hidden');
    }
    if(m.has_poster){
      $('pickPoster').src = '/api/poster?id=' + id + '&t=' + Date.now();
      $('pickPoster').classList.remove('hidden');
    }
  }).catch(()=>{});
  try {
    pickedTracks = await api('/api/tracks?id=' + id);
    if(pickedId === id) renderPickedTracks();
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function translatePickedSub(){
  if(pickedId === null || !pickedTracks) return;
  const subIdx = +$('pickSub').value;
  const sub = (pickedTracks.subtitles && pickedTracks.subtitles[subIdx]) || {type:'none'};
  if(sub.type === 'none'){ $('status').textContent = T('no_subtitles'); return; }
  $('btnTranslateSub').disabled = true;
  $('status').textContent = T('translating');
  try {
    const d = await api('/api/translate_sub', {id: pickedId, sub, target: lang});
    pickedTracks.subtitles.push(d.sub);
    pickedTracks.best_sub = pickedTracks.subtitles.length - 1;
    renderPickedTracks();
    $('status').textContent = T('translated_ok');
  } catch(e){ $('status').textContent = T('error') + e.message; }
  finally { $('btnTranslateSub').disabled = false; }
}
async function searchOS(){
  if(pickedId === null) return;
  $('btnSearchOS').disabled = true;
  $('status').textContent = T('searching_os').replace('OpenSubtitles', subProvLabel);
  try {
    const d = await api('/api/opensubtitles?id=' + pickedId);
    osResults = (d.results || []).slice(0, 10);
    if(!osResults.length){ $('status').textContent = T('no_os'); $('osList').classList.add('hidden'); return; }
    $('osList').innerHTML = osResults.map((r, idx) => `<div class="item"><span class="name">${r.hash_match?'★ ':''}${esc(r.name)} <span class="muted">(${r.downloads} dl)</span></span><button class="sm primary" onclick="downloadOS(${idx})">↓</button></div>`).join('');
    $('osList').classList.remove('hidden');
    $('status').textContent = '';
  } catch(e){ $('status').textContent = T('error') + e.message; }
  finally { $('btnSearchOS').disabled = false; }
}
async function downloadOS(idx){
  const r = osResults[idx];
  if(!r || pickedId === null || !pickedTracks) return;
  $('status').textContent = T('downloading_os');
  try {
    const d = await api('/api/opensubtitles/download', {id: pickedId, file_id: r.file_id, lang: r.lang});
    pickedTracks.subtitles.push(d.sub);
    pickedTracks.best_sub = pickedTracks.subtitles.length - 1;
    renderPickedTracks();
    $('osList').classList.add('hidden');
    $('status').textContent = T('downloaded_os');
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
function setSync(v){
  subOffset = Math.round(v * 10) / 10;
  $('syncVal').textContent = (subOffset > 0 ? '+' : '') + subOffset.toFixed(1) + 's';
}
function nudgeSync(d){ setSync(subOffset + d); }
async function applySync(){
  try {
    await api('/api/sub_sync', {offset: subOffset});
    $('status').textContent = T('sync_applied')(subOffset);
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function playPicked(){
  if(pickedId === null) return;
  const subIdx = +$('pickSub').value;
  const sub = (pickedTracks && pickedTracks.subtitles && pickedTracks.subtitles[subIdx]) || {type:'none'};
  const audioVal = $('pickAudio').value;
  const body = {id: pickedId, sub, sub_offset: subOffset};
  if(audioVal !== '') body.audio_idx = +audioVal;
  $('status').textContent = T('preparing');
  try {
    const d = await api('/api/play', body);
    $('status').textContent = d.message || T('playing');
    poll();
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function playQuick(id, resume){
  $('status').textContent = T('preparing');
  try {
    const d = await api('/api/play', {id, resume: !!resume, sub_offset: subOffset});
    $('status').textContent = d.message || T('playing');
    poll();
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function loadQueue(){
  try {
    const d = await api('/api/queue');
    const q = d.queue || [];
    $('qCard').classList.toggle('hidden', !q.length);
    $('qList').innerHTML = q.map((x,i) => `<div class="item"><span class="name">${i+1}. ${esc(x.name)}</span><button class="sm" onclick="removeQueue(${i})">✕</button></div>`).join('');
  } catch(e){}
}
async function addQueue(id){ await api('/api/queue', {id}); loadQueue(); $('status').textContent = T('added_queue'); }
async function deletePicked(){
  if(pickedId === null) return;
  const item = library.find(x => x.id === pickedId);
  if(!window.confirm(T('del_confirm')(item ? item.name : 'video'))) return;
  try {
    await api('/api/library?id=' + pickedId, undefined, 'DELETE');
    $('pickerCard').classList.add('hidden');
    pickedId = null;
    $('status').textContent = T('del_done');
    loadLib();
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function removeQueue(idx){ await api('/api/queue?index='+idx, undefined, 'DELETE'); loadQueue(); }
async function clearQueue(){ await api('/api/queue', undefined, 'DELETE'); loadQueue(); }
async function setSleep(){
  await api('/api/sleep', {mode: $('sleepMode').value, action: $('sleepAct').value});
  poll();
}
async function cmd(url, body){
  // Optimistic instant UI feedback on skip/seek so phone feels snappy
  if(url === '/api/skip' && body && typeof body.delta === 'number'){
    const s = $('seek');
    const nxt = Math.max(0, Math.min((+s.value || 0) + body.delta, +s.max || 999999));
    s.value = nxt;
    $('pos').textContent = fmt(nxt);
  }
  try { await api(url, body || {}); setTimeout(poll, 180); } catch(e){ $('status').textContent = T('error') + e.message; }
}
function fmtEta(s){
  if(!s || s < 0 || s > 604800) return '';
  const h = Math.floor(s/3600), m = Math.floor(s%3600/60), sc = s%60;
  return h ? `⏱ ${h}h ${String(m).padStart(2,'0')}m` : (m ? `⏱ ${m}m ${String(sc).padStart(2,'0')}s` : `⏱ ${sc}s`);
}
function renderDownloads(d){
  if(!d || !d.configured){ $('dlCard').classList.add('hidden'); return; }
  $('dlCard').classList.remove('hidden');
  $('btnTurtle').classList.toggle('hidden', d.client === 'utorrent');
  $('btnTurtle').textContent = d.alt_speed ? T('turtle_on') : T('turtle_off');
  $('btnTurtle').classList.toggle('active', !!d.alt_speed);
  dlItems = d.torrents || [];
  $('dlList').innerHTML = dlItems.map((t, idx) => {
    const lbl = t.paused ? T('start') : T('pause');
    const eta = t.progress < 100 ? fmtEta(t.eta) : '';
    return `<div class="item"><span class="name">${esc(t.name)} <span class="badge">${t.progress}%</span> <span class="muted">↓${t.dl_kbs} ↑${t.ul_kbs} KB/s ${eta}</span></span><button class="sm" onclick="ctrlDlIdx(${idx})">${lbl}</button></div>`;
  }).join('') || `<div class="muted">${T('no_dl')}</div>`;
}
async function pollDownloads(){
  try {
    lastDl = await api('/api/downloads');
    renderDownloads(lastDl);
  } catch(e){}
}
async function toggleTurtle(){
  try { await api('/api/downloads/alt_speed', {}); pollDownloads(); } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function ctrlDlIdx(idx){
  const t = dlItems[idx];
  if(!t) return;
  const action = t.paused ? 'resume' : 'pause';
  try { await api('/api/downloads/control', {id: t.id, action}); setTimeout(pollDownloads, 500); } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function searchFL(mode){
  const q = mode === 'search' ? $('flQuery').value.trim() : '';
  const cat = $('flCat').value || 'video';
  $('btnFlSearch').disabled = true;
  $('btnFlPopular').disabled = true;
  $('btnFlLatest').disabled = true;
  $('flList').innerHTML = `<div class="muted">${T('fl_searching')}</div>`;
  try {
    const d = await api('/api/filelist?q=' + encodeURIComponent(q) + '&cat=' + encodeURIComponent(cat) + '&mode=' + encodeURIComponent(mode || 'search'));
    flResults = d.results || [];
    flPage = 1;
    renderFlPage();
  } catch(e){
    $('flPager').classList.add('hidden');
    $('flList').innerHTML = `<div class="muted">${esc(T('error') + e.message)}</div>`;
  } finally {
    $('btnFlSearch').disabled = false;
    $('btnFlPopular').disabled = false;
    $('btnFlLatest').disabled = false;
  }
}
function getFilteredFL(){
  let list = flResults.slice();
  if($('flOnlyFl').checked) list = list.filter(r => r.freeleech);
  const q = $('flQual').value || 'all';
  const re4k = /\\b(2160p|4k|uhd)\\b/i, re1080 = /\\b(1080p|bluray|blu-ray|remux)\\b/i, reLow = /\\b(720p|576p|480p|cam|hdcam|hdts|telesync|ts|dvdrip|xvid)\\b/i, reCam = /\\b(cam|hdcam|hdts|telesync)\\b/i;
  if(q === '4k') list = list.filter(r => re4k.test((r.name||'') + ' ' + (r.category||'')));
  else if(q === '1080p+') list = list.filter(r => (re4k.test((r.name||'')+' '+(r.category||'')) || re1080.test((r.name||'')+' '+(r.category||''))) && !reCam.test(r.name||''));
  else if(q === 'hide_720'){
    const hasHd = list.some(r => re4k.test((r.name||'')+' '+(r.category||'')) || re1080.test((r.name||'')+' '+(r.category||'')));
    if(hasHd) list = list.filter(r => !reLow.test(r.name||''));
  }
  return list;
}
function goFlPage(p){
  const filt = getFilteredFL();
  const totalPages = Math.max(1, Math.ceil(filt.length / 20));
  flPage = Math.max(1, Math.min(p, totalPages));
  renderFlPage();
  $('flList').scrollTop = 0;
}
function renderFlPage(){
  const filt = getFilteredFL();
  if(!filt.length){
    $('flList').innerHTML = `<div class="muted">${T('fl_none')}</div>`;
    $('flPager').classList.add('hidden');
    return;
  }
  const per = 20, totalPages = Math.max(1, Math.ceil(filt.length / per));
  flPage = Math.max(1, Math.min(flPage, totalPages));
  const start = (flPage - 1) * per;
  const slice = filt.slice(start, start + per);
  $('flPager').classList.toggle('hidden', totalPages <= 1);
  $('btnFlPrev').disabled = flPage <= 1;
  $('btnFlNext').disabled = flPage >= totalPages;
  const flSel = $('flPageSel');
  flSel.innerHTML = Array.from({length: totalPages}, (_, k) => `<option value="${k+1}" ${k+1===flPage?'selected':''}>${k+1} / ${totalPages}</option>`).join('');
  $('flList').innerHTML = slice.map((r, j) => {
    const origIdx = flResults.indexOf(r);
    const i = start + j;
    const imdb = (r.imdb || '').trim();
    const tv = /serial|tv|series|s\\d{1,2}e\\d{1,3}|s\\d{2}\\b/i.test((r.category||'') + ' ' + (r.name||'')) ? 1 : 0;
    return `<div class="fl-card" data-imdb="${esc(imdb)}" data-tv="${tv}">`
      + `<div class="fl-poster" id="flp_${i}" style="cursor:pointer;" onclick="openFlModal(${origIdx})" title="${esc(T('fl_details_tip'))}">🎬</div>`
      + `<div class="fl-body">`
      + `<div class="fl-title" style="cursor:pointer;" onclick="openFlModal(${origIdx})"><span id="flt_${i}">${esc(r.name)}</span> <span class="gold" id="flm_${i}"></span></div>`
      + `<div class="fl-rel">${esc(r.name)}</div>`
      + `<div class="fl-badges">`
      + (r.recommended ? `<span class="badge rec">${T('fl_rec')}</span>` : '')
      + (r.dovi_no_hdr ? `<span class="badge" style="background:#3b151c;color:#fca5a5;border-color:#ef4444;">DoVi (no HDR)</span>` : '')
      + (r.freeleech ? `<span class="badge fl">FL</span>` : '')
      + `<span class="badge">${r.size_gb} GB</span>`
      + `<span class="badge seed">▲ ${r.seeders}</span>`
      + (r.category ? `<span class="badge">${esc(r.category)}</span>` : '')
      + `</div></div>`
      + `<div class="fl-actions">`
      + `<button class="primary sm" onclick="downloadFL(${origIdx})">↓</button>`
      + `<button class="sm" onclick="openFlModal(${origIdx})" title="${esc(T('fl_details_tip'))}">i</button>`
      + `</div>`
      + `</div>`;
  }).join('');
  const seen = new Map();
  slice.forEach((r, j) => {
    const i = start + j;
    const imdb = (r.imdb || '').trim();
    if(!imdb) return;
    const tv = /serial|tv|series|s\\d{1,2}e\\d{1,3}|s\\d{2}\\b/i.test((r.category||'') + ' ' + (r.name||'')) ? 1 : 0;
    if(!seen.has(imdb)) seen.set(imdb, {tv, idxs: []});
    seen.get(imdb).idxs.push(i);
  });
  seen.forEach(({tv, idxs}, imdb) => {
    const apply = m => {
      if(!m || !m.title) return;
      const metaTxt = [m.year, m.rating ? '★ ' + m.rating : ''].filter(Boolean).join(' • ');
      idxs.forEach(i => {
        const tEl = $('flt_' + i), mEl = $('flm_' + i), pEl = $('flp_' + i);
        if(tEl) tEl.textContent = m.title;
        if(mEl && metaTxt) mEl.textContent = metaTxt;
        if(pEl && m.has_poster) pEl.innerHTML = `<img src="/api/imdb_poster?imdb=${encodeURIComponent(imdb)}&tv=${tv}" loading="lazy" alt="">`;
      });
    };
    if(flMetaCache[imdb]){ apply(flMetaCache[imdb]); return; }
    api('/api/imdb_meta?imdb=' + encodeURIComponent(imdb) + '&tv=' + tv).then(m => {
      if(!m || !m.title) return;
      flMetaCache[imdb] = {...m, tv};
      apply(m);
    }).catch(()=>{});
  });
}
async function downloadFL(origIdx){
  $('status').textContent = T('dl_url_started');
  const r = (origIdx !== undefined && flResults[origIdx]) || {};
  if(!r.id && r.id !== 0) return;
  try {
    const d = await api('/api/filelist/download', {id: r.id, name: r.name || '', category: r.category || ''});
    const msg = T('torrent_opened')(d.name);
    $('status').textContent = msg;
    window.alert(msg);
  } catch(e){
    $('status').textContent = T('error') + e.message;
    window.alert(T('error') + e.message);
  }
}
function openFlModal(idx){
  const r = flResults[idx];
  if(!r) return;
  const imdb = (r.imdb || '').trim();
  const m = (imdb && flMetaCache[imdb]) || {};
  $('flmTitle').textContent = m.title || r.name;
  $('flmSub').textContent = [m.year, m.rating ? '★ ' + m.rating + '/10' : '', m.runtime].filter(Boolean).join('  •  ');
  const extra = [];
  if(m.genres && m.genres.length) extra.push(`<b>${T('fl_genres')}:</b> ${esc(m.genres.join(', '))}`);
  if(m.director && m.director.length) extra.push(`<b>${T('fl_director')}:</b> ${esc(m.director.join(', '))}`);
  if(m.cast && m.cast.length) extra.push(`<b>${T('fl_cast')}:</b> ${esc(m.cast.join(', '))}`);
  $('flmExtra').innerHTML = extra.join('<br>');
  $('flmOv').textContent = m.overview || T('fl_no_ov');
  if(m.has_poster && imdb){
    $('flmPoster').src = '/api/imdb_poster?imdb=' + encodeURIComponent(imdb) + '&tv=' + (m.tv || 0);
    $('flmPoster').classList.remove('hidden');
  } else {
    $('flmPoster').classList.add('hidden');
  }
  $('flmRel').textContent = r.name;
  const stats = [
    r.freeleech ? 'FREELEECH' : '',
    r.size_gb + ' GB',
    '▲ ' + r.seeders,
    '▼ ' + (r.leechers || 0),
    r.category || '',
    r.upload_date || ''
  ].filter(Boolean);
  $('flmStats').textContent = stats.join('  •  ') + (r.small_description ? '  —  ' + r.small_description : '');
  const webUrl = r.details_url || (torProv === 'filelist' ? ('https://filelist.io/details.php?id=' + encodeURIComponent(r.id)) : '');
  if(webUrl.startsWith('https://') || webUrl.startsWith('http://')){
    $('flmWeb').href = webUrl;
    $('flmWeb').textContent = T('fl_open_comments').replace('FileList', torProvLabel);
    $('flmWeb').classList.remove('hidden');
  } else {
    $('flmWeb').classList.add('hidden');
  }
  $('flmDl').textContent = T('fl_dl_btn');
  $('flmClose').textContent = T('close');
  $('flmDl').onclick = () => { $('flModal').classList.add('hidden'); downloadFL(idx); };
  $('flmRevHdr').textContent = T('fl_reviews_hdr');
  $('flmRevs').innerHTML = `<div class="muted">${T('fl_reviews_loading')}</div>`;
  $('flModal').classList.remove('hidden');
  if(imdb){
    api('/api/imdb_reviews?imdb=' + encodeURIComponent(imdb) + '&tv=' + (m.tv || 0)).then(d => {
      const revs = d.reviews || [];
      if(!revs.length){ $('flmRevs').innerHTML = `<div class="muted">${T('fl_reviews_none')}</div>`; return; }
      $('flmRevs').innerHTML = revs.map(rv => `<div class="item" style="flex-direction:column;align-items:flex-start;"><div class="gold" style="font-size:0.82rem;">${esc(rv.author)}${rv.rating!==null && rv.rating!==undefined ? '  •  ★ ' + rv.rating + '/10' : ''}${rv.date ? '  •  ' + esc(rv.date) : ''}</div><div style="font-size:0.82rem;color:#d4dae3;margin-top:3px;line-height:1.35;">${esc(rv.content)}</div></div>`).join('');
    }).catch(() => { $('flmRevs').innerHTML = `<div class="muted">${T('fl_reviews_none')}</div>`; });
  } else {
    $('flmRevs').innerHTML = `<div class="muted">${T('fl_reviews_none')}</div>`;
  }
}
function goPopPage(p){
  popPage = Math.max(1, Math.min(p, 20));
  loadPopular();
  $('popList').scrollTop = 0;
}
function updatePopForYouBtn(){
  $('btnPopForYou').classList.toggle('active', popForYou);
}
function togglePopForYou(){
  popForYou = !popForYou;
  updatePopForYouBtn();
  popPage = 1;
  loadPopular();
}
function renderPopItems(){
  if(!popItems.length){ $('popList').innerHTML = `<div class="muted">${T('pop_empty')}</div>`; return; }
  $('popList').innerHTML = popItems.map((it, idx) => {
    const meta = [it.year, it.rating ? '★ ' + it.rating : ''].filter(Boolean).join(' • ');
    const ov = (it.overview || '').length > 130 ? it.overview.slice(0, 127).trim() + '…' : (it.overview || '');
    const poster = it.has_poster ? `<img src="/api/pop_poster?key=${encodeURIComponent(it.key)}" loading="lazy" alt="">` : '🎬';
    let relBadge = '';
    if(it.release_status === 'streaming') relBadge = `<span class="badge rel-stream">${T('rel_streaming')}</span>`;
    else if(it.release_status === 'cinema') relBadge = `<span class="badge rel-cinema">${T('rel_cinema')}</span>`;
    else if(it.release_status === 'upcoming') relBadge = `<span class="badge rel-soon">${T('rel_upcoming')}${it.release_date ? ' (' + esc(it.release_date) + ')' : ''}</span>`;
    return `<div class="fl-card">`
      + `<div class="fl-poster">${poster}</div>`
      + `<div class="fl-body">`
      + `<div class="fl-title">${esc(it.title)} <span class="gold">${esc(meta)}</span> ${relBadge}</div>`
      + (ov ? `<div class="fl-rel">${esc(ov)}</div>` : '')
      + `</div>`
      + `<div class="fl-actions">`
      + (flEnabled ? `<button class="primary sm" onclick="findPopOnFL(${idx})">${esc(T('pop_find_fl').replace('FileList', torProvLabel))}</button>` : '')
      + `<button class="sm" onclick="toggleWatchlist(${idx})"${wlKeys.has(String(it.key||'')) ? ' style="border-color:#22c55e;color:#4ade80;"' : ''}>${esc(wlKeys.has(String(it.key||'')) ? T('wl_added') : T('wl_add'))}</button>`
      + `<button class="sm" onclick="openPopTrailer(${idx})">▶ Trailer</button>`
      + `</div>`
      + `</div>`;
  }).join('');
}
async function loadPopular(){
  const src = popForYou ? 'foryou' : ($('popSource').value || 'trending');
  const typ = $('popType').value || 'movie';
  const isForYou = src === 'foryou';
  $('popType').classList.toggle('hidden', isForYou);
  $('popPager').classList.toggle('hidden', isForYou);
  $('btnPopLoad').disabled = true;
  $('btnPopPrev').disabled = popPage <= 1;
  const popSel = $('popPageSel');
  if(!popSel.options.length){
    popSel.innerHTML = Array.from({length: 20}, (_, k) => `<option value="${k+1}">${k+1} / 20</option>`).join('');
  }
  popSel.value = String(popPage);
  $('popList').innerHTML = `<div class="muted">${T('pop_loading')}</div>`;
  const genre = $('popGenre').value || '';
  const onlyFl = $('popOnlyFl').checked ? '1' : '0';
  try {
    const d = await api('/api/popular?source=' + encodeURIComponent(src) + '&type=' + encodeURIComponent(typ) + '&genre=' + encodeURIComponent(genre) + '&only_fl=' + onlyFl + '&page=' + popPage);
    popItems = d.items || [];
    $('btnPopNext').disabled = isForYou || (popItems.length < 15 && onlyFl !== '1') || popPage >= 20;
    renderPopItems();
  } catch(e){
    $('popList').innerHTML = `<div class="muted">${esc(T('error') + e.message)}</div>`;
  } finally {
    $('btnPopLoad').disabled = false;
  }
}
async function openPopTrailer(idx){
  const it = popItems[idx];
  if(!it) return;
  try {
    const q = new URLSearchParams({
      id: it.tmdb_id || 0, imdb: it.imdb_id || '', type: it.media_type === 'tv' ? 'tv' : 'movie',
      title: it.title || '', year: it.year || ''
    });
    const r = await api('/api/trailer?' + q.toString());
    if(r.url && r.url.startsWith('https://www.youtube.com/')) window.open(r.url, '_blank', 'noopener,noreferrer');
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function toggleWatchlist(idx){
  const it = popItems[idx];
  if(!it) return;
  try {
    const r = await api('/api/watchlist', {item: it});
    if(Array.isArray(r.keys)) wlKeys = new Set(r.keys);
    renderPopItems();
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function switchProfile(name){
  try {
    await api('/api/profile', {name: name || ''});
    await loadLib();
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
function surpriseMe(){
  const pool = library.filter(it => !it.watched);
  if(!pool.length){ $('status').textContent = T('surprise_empty'); return; }
  const pick = pool[Math.floor(Math.random() * pool.length)];
  pickItem(pick.id);
}
async function loadIptvPlaylists(){
  try {
    const d = await api('/api/iptv/playlists');
    iptvFavs = new Set(d.favorites || []);
    const sel = $('iptvPl');
    sel.innerHTML = (d.playlists || []).map(p => `<option value="${esc(p.source)}">${esc(p.name)}</option>`).join('');
    loadIptvChannels();
  } catch(e){ $('iptvList').innerHTML = `<div class="muted">${esc(T('error') + e.message)}</div>`; }
}
async function loadIptvChannels(){
  const src = $('iptvPl').value || '';
  if(!src) return;
  $('iptvList').innerHTML = `<div class="muted">${T('iptv_loading')}</div>`;
  try {
    const d = await api('/api/iptv/channels?source=' + encodeURIComponent(src));
    iptvChannels = d.channels || [];
    renderIptv();
  } catch(e){ $('iptvList').innerHTML = `<div class="muted">${esc(T('error') + e.message)}</div>`; }
}
function toggleIptvFavOnly(){
  iptvFavOnly = !iptvFavOnly;
  $('btnIptvFav').classList.toggle('active', iptvFavOnly);
  renderIptv();
}
function renderIptv(){
  const q = ($('iptvFilter').value || '').trim().toLowerCase();
  const list = iptvChannels.filter(c => (!iptvFavOnly || iptvFavs.has(c.url)) && (!q || c.name.toLowerCase().includes(q) || (c.group||'').toLowerCase().includes(q)));
  if(!list.length){ $('iptvList').innerHTML = `<div class="muted">${T('iptv_empty')}</div>`; return; }
  $('iptvList').innerHTML = list.slice(0, 150).map((c) =>
    `<div class="item"><span class="name">${esc(c.name)} <span class="muted" style="font-size:0.78rem;">${esc(c.group||'')}</span></span>`
    + `<button class="primary sm" onclick="playIptv(${iptvChannels.indexOf(c)})">${T('play')}</button></div>`
  ).join('');
}
async function playIptv(idx){
  const c = iptvChannels[idx];
  if(!c) return;
  $('status').textContent = T('preparing');
  try {
    await api('/api/iptv/play', {url: c.url, name: c.name});
    $('btnLiveJump').classList.remove('hidden');
    $('status').textContent = '🔴 LIVE: ' + c.name;
    setPage('home');
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function jumpLive(){
  try {
    await api('/api/live/jump', {});
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
let wlItems = [];
async function loadWatchlist(){
  try {
    const d = await api('/api/watchlist');
    wlItems = d.items || [];
    wlKeys = new Set(wlItems.map(x => String(x.key||'')));
    renderWatchlist();
  } catch(e){ $('wlList').innerHTML = `<div class="muted">${esc(T('error') + e.message)}</div>`; }
}
function renderWatchlist(){
  if(!wlItems.length){ $('wlList').innerHTML = `<div class="muted">${T('wl_empty')}</div>`; return; }
  $('wlList').innerHTML = wlItems.map((it, idx) => {
    const badge = it.available
      ? `<span class="badge rel-stream">${T('wl_avail')}</span>`
      : `<span class="muted" style="font-size:0.78rem;">${T('wl_wait')}</span>`;
    return `<div class="item"><span class="name">${esc(it.title)}${it.year ? ' (' + esc(it.year) + ')' : ''} ${badge}</span>`
      + (flEnabled ? `<button class="primary sm" onclick="searchWlOnFL(${idx})">${esc(torProvLabel)}</button>` : '')
      + `<button class="sm" onclick="removeWl(${idx})">${T('wl_remove')}</button></div>`;
  }).join('');
}
function searchWlOnFL(idx){
  const it = wlItems[idx];
  if(!it) return;
  const q = it.imdb_id || it.search_title || it.title || '';
  if(!q) return;
  $('flQuery').value = q;
  setPage('search');
  searchFL('search');
}
async function removeWl(idx){
  const it = wlItems[idx];
  if(!it) return;
  try {
    await api('/api/watchlist', {item: it});
    loadWatchlist();
  } catch(e){ $('status').textContent = T('error') + e.message; }
}
async function checkWatchlistNow(){
  $('btnWlCheck').disabled = true;
  try {
    await api('/api/watchlist/check', {});
    await loadWatchlist();
  } catch(e){ $('status').textContent = T('error') + e.message; }
  finally { $('btnWlCheck').disabled = false; }
}
async function findPopOnFL(idx){
  const it = popItems[idx];
  if(!flEnabled || !it) return;
  let query = it.imdb_id || it.search_title || it.title || '';
  if(!it.imdb_id && it.tmdb_id){
    try {
      const r = await api('/api/tmdb_imdb?id=' + it.tmdb_id + '&type=' + encodeURIComponent(it.media_type === 'tv' ? 'tv' : 'movie'));
      if(r.imdb_id) query = r.imdb_id;
    } catch(e){}
  }
  setPage('search');
  $('flQuery').value = query;
  searchFL('search');
}
function renderStatus(s){
  const stMap = T('states') || {};
  $('state').textContent = stMap[s.state] || s.state || T('idle');
  $('now').textContent = s.title || T('nothing_playing');
  $('seek').max = s.duration || 0;
  $('seek').value = s.position || 0;
  $('pos').textContent = fmt(s.position);
  $('dur').textContent = fmt(s.duration);
  if(s.volume !== null && s.volume !== undefined){ $('vol').value = s.volume; $('volVal').textContent = s.volume; }
  if(s.sleep_mode && s.sleep_mode !== 'off'){
    $('sleepLeft').textContent = s.sleep_mode === 'end' ? '⏱ ' + T('sleep_end') : '⏱ ' + fmt(s.sleep_remaining);
    $('sleepLeft').classList.remove('hidden');
  } else {
    $('sleepLeft').classList.add('hidden');
  }
}
let pollBusy = false;
async function poll(){
  if(pollBusy || document.hidden) return;
  pollBusy = true;
  try {
    lastStatus = await api('/api/status');
    renderStatus(lastStatus);
    if($('btnNextEp')) $('btnNextEp').classList.toggle('hidden', !lastStatus.has_next_ep);
    if(lastStatus.cfg_sig && lastCfgSig && lastStatus.cfg_sig !== lastCfgSig){
      lastCfgSig = lastStatus.cfg_sig;
      initLang(true);
    } else if(lastStatus.cfg_sig && !lastCfgSig){
      lastCfgSig = lastStatus.cfg_sig;
    }
  } catch(e){}
  finally { pollBusy = false; }
}
function renderSys(d){
  const parts = [];
  if(d.ram) parts.push(`RAM: ${d.ram.used_gb}/${d.ram.total_gb} GB (${d.ram.pct}%)`);
  if(d.cpu && d.cpu.load_1m !== undefined) parts.push(`CPU: ${d.cpu.pct}%`);
  for(const dk of (d.disks||[])) parts.push(`${dk.label} ${dk.free_gb} GB ${T('free')} / ${dk.total_gb} GB`);
  $('sys').textContent = parts.join('  •  ') || T('server_ok');
}
async function pollSys(){
  try {
    lastSys = await api('/api/sysinfo');
    renderSys(lastSys);
  } catch(e){}
}
initLang().then(() => { refreshTVs().then(loadLib); pollSys(); pollDownloads(); });
setInterval(poll, 2000);
setInterval(pollDownloads, 6000);
setInterval(pollSys, 15000);
</script>
</body>
</html>
"""


class WebRemoteServer:
    """Pure-Python HTTP web UI + JSON API for controlling DLNA streaming from any browser."""

    def __init__(self, port=8780, media_server=None, folders=None, settings_getter=None, bandwidth_manager=None):
        self._lock = threading.RLock()
        self._owns_media = media_server is None
        self.media_server = media_server or MediaServer(port=8765)
        self.bandwidth = bandwidth_manager or BandwidthManager()
        self._extra_folders = list(folders or [])
        self._settings_getter = settings_getter or config.load_settings
        self.renderers = []
        self.selected_tv = 0
        self.playing_title = ""
        self.playing_path = ""
        self._playing_credits_start = None
        self._credits_dwell_sec = 0
        self._credits_advanced_for = None
        self._last_pos_save = 0.0
        self.last_state = "STOPPED"
        self.last_pos = 0
        self.last_dur = 0
        self._active_stream_path = None
        self._active_raw_srt = None
        self._active_audio_idx = None
        self._active_probe_info = None
        self._sub_offset = 0.0
        self._pop_posters = {}
        self._items = []
        self.queue = []
        self.sleep_mode = "off"
        self.sleep_action = "stop"
        self.sleep_deadline = 0.0
        self._stop_bg = threading.Event()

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
        self._bg_thread = threading.Thread(target=self._background_loop, daemon=True)
        self._bg_thread.start()
        log.info("Web remote listening on http://%s:%s/", dlna.local_ip_towards(), self.port)

    @property
    def url(self):
        return f"http://{dlna.local_ip_towards()}:{self.port}/"

    def shutdown(self):
        self._stop_bg.set()
        self.httpd.shutdown()
        if self._owns_media:
            self.bandwidth.set_streaming(False, self._settings_getter(), immediate=True)
            self.media_server.shutdown()

    def _background_loop(self):
        while not self._stop_bg.wait(2.0):
            if self.sleep_mode == "minutes" and self.sleep_deadline and time.time() >= self.sleep_deadline:
                self._trigger_sleep()

    def _trigger_sleep(self):
        action = self.sleep_action
        self.sleep_mode = "off"
        self.sleep_deadline = 0.0
        r = self._renderer()
        if r:
            try:
                r.stop()
            except Exception:  # noqa: BLE001
                pass
        power.set_keep_awake(False)
        self.bandwidth.set_streaming(False, self._settings_getter(), immediate=True)
        if action == "sleep":
            power.sleep_pc()
        elif action == "shutdown":
            power.shutdown_pc()

    def _renderer(self):
        with self._lock:
            if 0 <= self.selected_tv < len(self.renderers):
                return self.renderers[self.selected_tv]
            return None

    def _get_item(self, idx: int) -> str:
        with self._lock:
            has_items = bool(self._items)
        if not has_items:
            self._scan_library()
        with self._lock:
            if 0 <= idx < len(self._items):
                return self._items[idx]
        raise KeyError("Video not found in library")

    @staticmethod
    def _is_allowed_subtitle_path(sub_path: str, video_path: str) -> bool:
        """Restrict external subtitles from HTTP clients to .srt files inside the video folder or app cache."""
        if not sub_path or not str(sub_path).lower().endswith(".srt"):
            return False
        try:
            real_sub = os.path.realpath(sub_path)
            if not os.path.isfile(real_sub):
                return False
            allowed_roots = [
                os.path.realpath(os.path.dirname(video_path)),
                os.path.realpath(config.CACHE_DIR),
            ]
            for root in allowed_roots:
                try:
                    if os.path.commonpath([real_sub, root]) == root:
                        return True
                except ValueError:
                    continue
            return False
        except OSError:
            return False

    def _discover_tvs(self):
        found = dlna.discover()
        settings = self._settings_getter()
        ips = {r.ip for r in found}
        for ip in settings.get("manual_tv_ips", []):
            if ip not in ips:
                r = dlna.probe_ip(ip)
                if r:
                    found.append(r)
        found.sort(key=lambda r: (("samsung" not in r.name.lower() and "tv" not in r.name.lower()), r.name))
        last_ip = settings.get("last_tv_ip", "")
        with self._lock:
            self.renderers = found
            self.selected_tv = next((i for i, r in enumerate(found) if r.ip == last_ip), 0)
        return found

    def _scan_library(self):
        settings = self._settings_getter()
        folders = self._extra_folders or settings.get("folders", [])
        files = []
        for folder in folders:
            if os.path.isdir(folder):
                files.extend(config.scan_folder(folder))
        with self._lock:
            self._items = files
        items = []
        positions = settings.get("positions", {})
        watched_norm = {os.path.normcase(w) for w in (settings.get("watched") or [])}
        api_key = settings.get("tmdb_api_key", "")
        ui_lang = settings.get("ui_language", "en")
        ep_re = re.compile(r"\bS(\d{1,2})E(\d{1,3})\b", re.IGNORECASE)
        for i, p in enumerate(files):
            title, year, is_tv = tmdb.parse_media_query(p)
            m_ep = ep_re.search(os.path.basename(p))
            cached = tmdb.cached_info(p, api_key, ui_lang) or {}
            poster_p = cached.get("poster_path") or ""
            items.append({
                "id": i,
                "name": _pretty(p),
                "kind": "tv" if is_tv else "movie",
                "series_title": (cached.get("title") or title or _pretty(p)) if is_tv else "",
                "title": cached.get("title") or title or _pretty(p),
                "year": cached.get("year") or year or "",
                "season": int(m_ep.group(1)) if m_ep else (1 if is_tv else 0),
                "episode": int(m_ep.group(2)) if m_ep else 0,
                "watched": os.path.normcase(p) in watched_norm,
                "pos": int(positions.get(p, 0) or 0),
                "badges": config.media_badges(p),
                "has_poster": bool(poster_p and os.path.isfile(poster_p)),
            })
        by_norm = {os.path.normcase(p): i for i, p in enumerate(files)}
        cw = []
        for p, pos in positions.items():
            idx = by_norm.get(os.path.normcase(p))
            if idx is not None and pos > 0:
                cw.append({"id": idx, "name": _pretty(p), "pos": pos})
        return items, cw[:6]

    def _list_tracks_for(self, path):
        settings = self._settings_getter()
        pref = settings.get("preferred_subtitle", "rum")
        info = transcoder.probe(path) or {}
        audios = []
        for a in info.get("audios") or []:
            conv = " → AC3" if not a["supported"] else ""
            audios.append({
                "audio_idx": a["audio_idx"],
                "default": a["default"],
                "supported": a["supported"],
                "label": f"{language_name(a['language'])} ({a['codec'].upper()} {a['channels']}ch){conv}",
            })
        subs = [{"type": "none", "label": "No subtitles"}]
        for ext in config.external_subtitles(path):
            lang = config.guess_srt_language(ext)
            subs.append({"type": "external", "path": ext, "lang": lang, "label": f"External: {os.path.basename(ext)}"})
        if path.lower().endswith(".mkv"):
            sub_idx = 0
            for t in mkv.list_tracks(path):
                if t["kind"] == "subtitle":
                    if t["codec"] in mkv.TEXT_SUB_CODECS:
                        lbl = language_name(t["language"])
                        if t["name"]:
                            lbl += f" – {t['name']}"
                        if t["forced"]:
                            lbl += " (forced)"
                        subs.append({
                            "type": "embedded", "track": t["number"], "codec": t["codec"],
                            "lang": t["language"], "forced": bool(t["forced"]), "sub_idx": sub_idx,
                            "label": f"Embedded: {lbl}",
                        })
                    sub_idx += 1
        best = 0
        if pref:
            scored = []
            for i, s in enumerate(subs):
                if s["type"] == "external" and matches_language(s.get("lang"), pref):
                    scored.append((0, i))
                elif s["type"] == "embedded" and matches_language(s.get("lang"), pref):
                    scored.append((1 + (2 if s.get("forced") else 0), i))
            if scored:
                best = min(scored)[1]
        return {"audios": audios, "subtitles": subs, "best_sub": best}

    def _load_subtitle(self, path, sub_spec, pref):
        if sub_spec is None:
            tracks = self._list_tracks_for(path)
            sub_spec = tracks["subtitles"][tracks["best_sub"]]
        if not isinstance(sub_spec, dict):
            return None
        kind = sub_spec.get("type", "none")
        if kind == "external" and sub_spec.get("path"):
            sub_path = str(sub_spec["path"])
            if not self._is_allowed_subtitle_path(sub_path, path):
                raise PermissionError("Subtitle path is not allowed.")
            return config.read_srt_bytes(sub_path)
        if kind == "embedded":
            track_no = int(sub_spec["track"])
            codec = sub_spec.get("codec", "S_TEXT/UTF8")
            sub_idx = int(sub_spec.get("sub_idx", 0))
            cache = config.cache_path(path, track_no)
            if os.path.isfile(cache):
                with open(cache, "rb") as f:
                    return f.read()
            text = ""
            if transcoder.ffmpeg_path():
                try:
                    text = transcoder.extract_subtitle_srt(path, sub_idx)
                except Exception:  # noqa: BLE001
                    text = ""
            if not text.strip():
                text = mkv.extract_srt(path, track_no, codec)
            data = text.encode("utf-8")
            if data.strip():
                os.makedirs(config.CACHE_DIR, exist_ok=True)
                tmp = f"{cache}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, cache)
            return data
        return None

    def _play_file(self, path, sub_spec=None, audio_idx=None, resume=False, sub_offset=0.0):
        r = self._renderer()
        if not r:
            raise RuntimeError("No TV selected.")
        settings = self._settings_getter()
        srt_bytes = self._load_subtitle(path, sub_spec, settings.get("preferred_subtitle", "rum"))
        stream_path = path
        info = transcoder.probe(path)
        self._sub_offset = float(sub_offset or 0.0)
        shifted = subtitles.shift_srt(srt_bytes, self._sub_offset) if srt_bytes else None
        embed_sub = bool(settings.get("embed_subtitles", False)) and bool(shifted and shifted.strip())
        if info and transcoder.is_available():
            chosen = None
            if audio_idx is not None:
                chosen = next((a for a in info.get("audios") or [] if a["audio_idx"] == int(audio_idx)), None)
            needs_conv = (chosen and not chosen["supported"]) or (chosen is None and info.get("needs_audio_transcode"))
            needs_remux = chosen and chosen["audio_idx"] != 0 and not chosen.get("default")
            if needs_conv or needs_remux or embed_sub:
                stream_path = transcoder.convert_audio_to_ac3(
                    path, info, audio_idx=audio_idx,
                    srt_bytes=shifted if embed_sub else None,
                    sub_lang=settings.get("preferred_subtitle") or "rum",
                )
        self._active_stream_path = stream_path
        self._active_raw_srt = srt_bytes
        self._active_audio_idx = audio_idx
        self._active_probe_info = info
        entry = self.media_server.publish(stream_path, None if embed_sub else shifted)
        local_ip = dlna.local_ip_towards(r.ip)
        url, didl = self.media_server.didl(entry, _pretty(path), local_ip)
        r.load(url, didl)
        if resume:
            pos = settings.get("positions", {}).get(path, 0)
            if pos > 5:
                self._seek_after_start(r, max(0, pos - 5))
        self.playing_title = _pretty(path)
        self.playing_path = path
        self._credits_dwell_sec = 0
        self._credits_advanced_for = None
        credits_st = (info or {}).get("credits_start")
        if credits_st is None and shifted:
            credits_st = subtitles.last_dialogue_end_sec(shifted, duration=(info or {}).get("duration") or 0)
        self._playing_credits_start = credits_st
        self.bandwidth.set_streaming(True, settings)
        return f"Playing {self.playing_title} on {r.name}"

    @staticmethod
    def _seek_after_start(r, target_sec):
        for _ in range(30):
            time.sleep(0.5)
            try:
                if r.status()["state"] == "PLAYING":
                    break
            except Exception:  # noqa: BLE001
                pass
        r.seek(target_sec)

    def _apply_sub_sync(self, offset: float):
        self._sub_offset = float(offset)
        r = self._renderer()
        if (r and self._active_stream_path and self._active_raw_srt
                and self.last_state in ("PLAYING", "PAUSED_PLAYBACK")):
            pos = max(0, self.last_pos)
            settings = self._settings_getter()
            shifted = subtitles.shift_srt(self._active_raw_srt, self._sub_offset)
            embed_sub = bool(settings.get("embed_subtitles", False)) and bool(shifted and shifted.strip()) and transcoder.is_available()
            stream_path = self._active_stream_path
            if embed_sub and self.playing_path:
                stream_path = transcoder.convert_audio_to_ac3(
                    self.playing_path, self._active_probe_info, audio_idx=self._active_audio_idx,
                    srt_bytes=shifted, sub_lang=settings.get("preferred_subtitle") or "rum",
                )
                self._active_stream_path = stream_path
            entry = self.media_server.publish(stream_path, None if embed_sub else shifted)
            local_ip = dlna.local_ip_towards(r.ip)
            url, didl = self.media_server.didl(entry, self.playing_title or "Video", local_ip)
            r.load(url, didl)
            if pos > 2:
                self._seek_after_start(r, pos)

    def _make_handler(srv):  # noqa: N805
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *a):
                log.debug("WEB %s %s", self.client_address[0], fmt % a)

            def _send_sec_headers(self):
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'",
                )

            def _check_lan(self):
                ip = self.client_address[0]
                if not is_lan_ip(ip):
                    self._json(403, {"error": "LAN access only"})
                    return False
                return True

            def _check_csrf(self):
                if self.headers.get("X-Req") != "1":
                    self._json(403, {"error": "Missing X-Req header"})
                    return False
                return True

            def _json(self, code, obj):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self._send_sec_headers()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _read_body(self):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    raise ValueError("Invalid Content-Length header") from None
                if length < 0:
                    raise ValueError("Invalid Content-Length header")
                if length > _MAX_POST_BYTES:
                    raise OverflowError("Request body too large")
                if not length:
                    return {}
                raw = self.rfile.read(length).decode("utf-8")
                obj = json.loads(raw)
                if not isinstance(obj, dict):
                    raise ValueError("JSON body must be an object")
                return obj

            def do_GET(self):
                if not self._check_lan():
                    return
                try:
                    parsed = urllib.parse.urlparse(self.path)
                    qs = urllib.parse.parse_qs(parsed.query)
                    if parsed.path in ("/", "/remote"):
                        body = HTML_PAGE.encode("utf-8")
                        self.send_response(200)
                        self._send_sec_headers()
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif parsed.path == "/manifest.json":
                        body = json.dumps(PWA_MANIFEST).encode("utf-8")
                        self.send_response(200)
                        self._send_sec_headers()
                        self.send_header("Content-Type", "application/manifest+json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif parsed.path in ("/icon-192.png", "/icon-512.png"):
                        sz = 512 if "512" in parsed.path else 192
                        png = _make_pwa_icon_png(sz)
                        self.send_response(200)
                        self._send_sec_headers()
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(png)))
                        self.send_header("Cache-Control", "max-age=86400")
                        self.end_headers()
                        self.wfile.write(png)
                    elif parsed.path == "/api/tvs":
                        if qs.get("refresh") == ["1"] or not srv.renderers:
                            srv._discover_tvs()
                        with srv._lock:
                            tvs = [{"name": r.name, "ip": r.ip} for r in srv.renderers]
                            sel = srv.selected_tv
                        self._json(200, {"tvs": tvs, "selected": sel})
                    elif parsed.path == "/api/library":
                        items, cw = srv._scan_library()
                        self._json(200, {"items": items, "continue_watching": cw})
                    elif parsed.path == "/api/tracks":
                        idx = int((qs.get("id") or [""])[0])
                        self._json(200, srv._list_tracks_for(srv._get_item(idx)))
                    elif parsed.path == "/api/meta":
                        idx = int((qs.get("id") or [""])[0])
                        item_path = srv._get_item(idx)
                        settings = srv._settings_getter()
                        info = tmdb.fetch_info(
                            item_path,
                            settings.get("tmdb_api_key", ""),
                            settings.get("ui_language", "en"),
                        ) or {}
                        poster = info.get("poster_path", "")
                        self._json(200, {
                            "title": info.get("title", ""),
                            "year": info.get("year", ""),
                            "rating": info.get("rating", 0),
                            "runtime": info.get("runtime", ""),
                            "genres": info.get("genres", []),
                            "director": info.get("director", []),
                            "cast": info.get("cast", []),
                            "overview": info.get("overview", ""),
                            "has_poster": bool(poster and os.path.isfile(poster)),
                        })
                    elif parsed.path == "/api/poster":
                        idx = int((qs.get("id") or [""])[0])
                        item_path = srv._get_item(idx)
                        settings = srv._settings_getter()
                        info = tmdb.fetch_info(
                            item_path,
                            settings.get("tmdb_api_key", ""),
                            settings.get("ui_language", "en"),
                        ) or {}
                        poster = info.get("poster_path", "")
                        if not poster or not os.path.isfile(poster):
                            self.send_error(404)
                            return
                        with open(poster, "rb") as f:
                            img = f.read()
                        self.send_response(200)
                        self._send_sec_headers()
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(img)))
                        self.send_header("Cache-Control", "max-age=86400")
                        self.end_headers()
                        self.wfile.write(img)
                    elif parsed.path == "/api/opensubtitles":
                        idx = int((qs.get("id") or [""])[0])
                        item_path = srv._get_item(idx)
                        settings = srv._settings_getter()
                        sub_prov, api_key = opensubtitles.active_credentials(settings)
                        pref = settings.get("preferred_subtitle") or "rum"
                        results = opensubtitles.search(item_path, api_key, pref, provider=sub_prov)
                        self._json(200, {"results": results})
                    elif parsed.path == "/api/queue":
                        with srv._lock:
                            q_snap = list(srv.queue)
                        self._json(200, {"queue": [{"name": _pretty(p)} for p in q_snap]})
                    elif parsed.path == "/api/lang":
                        settings = srv._settings_getter()
                        lang = settings.get("ui_language", "en")
                        theme_id = settings.get("ui_theme", "default")
                        folders_key = "|".join(settings.get("folders") or [])
                        cfg_sig = "|".join((
                            str(lang), str(theme_id),
                            "1" if filelist.is_configured(settings) else "0",
                            filelist.active_provider(settings),
                            opensubtitles.active_credentials(settings)[0],
                            tmdb.provider_label(settings),
                            str(settings.get("preferred_subtitle") or "rum"),
                            folders_key,
                        ))
                        self._json(200, {
                            "lang": lang if lang in ("en", "ro") else "en",
                            "filelist_configured": filelist.is_configured(settings),
                            "torrent_provider": filelist.active_provider(settings),
                            "torrent_provider_label": filelist.provider_label(settings),
                            "subtitle_provider": opensubtitles.active_credentials(settings)[0],
                            "subtitle_provider_label": opensubtitles.provider_label(settings),
                            "metadata_provider": tmdb.provider_label(settings),
                            "folders_key": folders_key,
                            "cfg_sig": cfg_sig,
                            "theme_id": theme_id,
                            "theme": themes.theme_tokens(theme_id),
                            "watchlist_keys": [str(x.get("key") or "") for x in (settings.get("watchlist") or [])],
                            "profiles": config.list_profiles(settings),
                            "active_profile": settings.get("active_profile", ""),
                        })
                    elif parsed.path == "/api/iptv/playlists":
                        settings = srv._settings_getter()
                        pls = [{"name": n, "source": s} for n, s in iptv.PRESET_PLAYLISTS]
                        for item in (settings.get("iptv_playlists") or []):
                            if isinstance(item, dict) and item.get("source"):
                                pls.append({"name": item.get("name") or item["source"], "source": item["source"]})
                        self._json(200, {"playlists": pls, "favorites": list(settings.get("iptv_favorites") or [])})
                    elif parsed.path == "/api/iptv/channels":
                        src = (qs.get("source") or [""])[0].strip()
                        if src and not src.lower().startswith(("http://", "https://")):
                            settings = srv._settings_getter()
                            allowed_local = {
                                os.path.normcase(str(x.get("source") or ""))
                                for x in (settings.get("iptv_playlists") or [])
                                if isinstance(x, dict)
                            }
                            if os.path.normcase(src) not in allowed_local:
                                self._json(403, {"error": "Local playlist path not allowed"})
                                return
                        channels = iptv.load_playlist(src) if src else []
                        self._json(200, {"channels": channels[:400]})
                    elif parsed.path == "/api/watchlist":
                        settings = srv._settings_getter()
                        self._json(200, {"items": list(settings.get("watchlist") or [])})
                    elif parsed.path == "/api/trailer":
                        settings = srv._settings_getter()
                        tid = int((qs.get("id") or ["0"])[0] or 0)
                        imdb = (qs.get("imdb") or [""])[0]
                        mtype = (qs.get("type") or ["movie"])[0]
                        title = (qs.get("title") or [""])[0]
                        year = (qs.get("year") or [""])[0]
                        url = tmdb.fetch_trailer_url(
                            tmdb_id=tid, imdb_id=imdb, media_type=mtype,
                            api_key=settings.get("tmdb_api_key", ""), title=title, year=year,
                        )
                        self._json(200, {"url": url})
                    elif parsed.path == "/api/filelist":
                        settings = srv._settings_getter()
                        q = (qs.get("q") or [""])[0]
                        cat = (qs.get("cat") or ["video"])[0]
                        mode = (qs.get("mode") or ["search"])[0]
                        if mode == "popular":
                            results = filelist.popular_provider(settings, category=cat)
                        else:
                            results = filelist.search_provider(q, settings, category=cat)
                        rec_id = filelist.pick_recommended_id(results)
                        cache_map = getattr(srv, "_fl_result_cache", None)
                        if cache_map is None:
                            cache_map = {}
                            srv._fl_result_cache = cache_map
                        for r in results:
                            r["recommended"] = (r["id"] == rec_id)
                            cache_map[str(r["id"])] = r
                        if len(cache_map) > 1000:
                            for old_k in list(cache_map.keys())[:-500]:
                                cache_map.pop(old_k, None)
                        self._json(200, {"results": results})
                    elif parsed.path == "/api/imdb_reviews":
                        imdb_id = (qs.get("imdb") or [""])[0]
                        is_tv = (qs.get("tv") or ["0"])[0] == "1"
                        settings = srv._settings_getter()
                        revs = tmdb.fetch_reviews_by_imdb(imdb_id, settings.get("tmdb_api_key", ""), is_tv=is_tv)
                        self._json(200, {"reviews": revs})
                    elif parsed.path == "/api/popular":
                        source = (qs.get("source") or ["trending"])[0]
                        mtype = (qs.get("type") or ["movie"])[0]
                        genre = (qs.get("genre") or [""])[0]
                        only_fl = (qs.get("only_fl") or ["0"])[0] == "1"
                        page = int((qs.get("page") or ["1"])[0])
                        settings = srv._settings_getter()
                        if source == "foryou":
                            hist = list(settings.get("recent") or []) + list(reversed(settings.get("watched") or []))
                            items = tmdb.fetch_recommendations(
                                hist, settings.get("tmdb_api_key", ""), settings.get("ui_language", "en")
                            )
                            if genre:
                                items = [
                                    it for it in items
                                    if (tmdb.genre_id_for(genre, it.get("media_type", "movie")) in (it.get("genre_ids") or []))
                                ]
                        else:
                            items = tmdb.fetch_popular(
                                source, mtype, settings.get("tmdb_api_key", ""), settings.get("ui_language", "en"),
                                page=page, genre=genre,
                            )
                        from concurrent.futures import ThreadPoolExecutor
                        api_key = settings.get("tmdb_api_key", "")
                        fl_ready = only_fl and filelist.is_configured(settings)

                        def _rel_one(it):
                            tid_val = it.get("tmdb_id") or (int(it["key"].split("_", 1)[1]) if "_" in it["key"] and it["key"].split("_", 1)[1].isdigit() else 0)
                            rdate = it.get("release_date") or ""
                            rel = tmdb.fetch_release_status(tid_val, it.get("media_type", mtype), api_key, rdate, source=source)
                            if only_fl:
                                if rel.get("status") in ("upcoming", "cinema"):
                                    return None
                                if fl_ready:
                                    imdb = (it.get("imdb_id") or "").strip()
                                    if not imdb and tid_val and api_key:
                                        imdb = tmdb.fetch_imdb_id(tid_val, it.get("media_type", mtype), api_key)
                                    q_title = it.get("search_title") or it.get("title") or ""
                                    if not filelist.is_available_on_filelist(q_title, imdb, it.get("media_type", mtype), settings):
                                        return None
                            return rel

                        with ThreadPoolExecutor(max_workers=4 if only_fl else 6) as ex:
                            rel_infos = list(ex.map(_rel_one, items))

                        filtered_pairs = [(it, ri) for it, ri in zip(items, rel_infos) if ri is not None]
                        items = [p[0] for p in filtered_pairs]
                        rel_infos = [p[1] for p in filtered_pairs]

                        out = []
                        with srv._lock:
                            for it in items:
                                if it.get("poster_url"):
                                    if len(srv._pop_posters) > 500:
                                        srv._pop_posters.clear()
                                    srv._pop_posters[it["key"]] = it["poster_url"]
                        for it, rinfo in zip(items, rel_infos):
                            out.append({
                                "key": it["key"],
                                "tmdb_id": it.get("tmdb_id") or (int(it["key"].split("_", 1)[1]) if "_" in it["key"] and it["key"].split("_", 1)[1].isdigit() else 0),
                                "imdb_id": it.get("imdb_id", ""),
                                "media_type": it.get("media_type", mtype),
                                "title": it["title"],
                                "search_title": it["search_title"],
                                "year": it["year"],
                                "rating": it["rating"],
                                "overview": it["overview"],
                                "has_poster": bool(it.get("poster_url")),
                                "release_status": rinfo.get("status", ""),
                                "release_date": rinfo.get("date", ""),
                            })
                        self._json(200, {"items": out})
                    elif parsed.path == "/api/tmdb_imdb":
                        tid = int((qs.get("id") or ["0"])[0])
                        mtype = (qs.get("type") or ["movie"])[0]
                        settings = srv._settings_getter()
                        imdb_id = tmdb.fetch_imdb_id(tid, mtype, settings.get("tmdb_api_key", ""))
                        self._json(200, {"imdb_id": imdb_id})
                    elif parsed.path == "/api/pop_poster":
                        key = (qs.get("key") or [""])[0]
                        p = tmdb.cached_tmdb_poster_path(key)
                        if not p:
                            with srv._lock:
                                url = srv._pop_posters.get(key, "")
                            if url:
                                p = tmdb.download_popular_poster(key, url)
                        if not p or not os.path.isfile(p):
                            self.send_error(404)
                            return
                        with open(p, "rb") as f:
                            img = f.read()
                        self.send_response(200)
                        self._send_sec_headers()
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(img)))
                        self.send_header("Cache-Control", "max-age=86400")
                        self.end_headers()
                        self.wfile.write(img)
                    elif parsed.path == "/api/imdb_meta":
                        imdb_id = (qs.get("imdb") or [""])[0]
                        is_tv = (qs.get("tv") or ["0"])[0] == "1"
                        settings = srv._settings_getter()
                        info = tmdb.fetch_by_imdb(
                            imdb_id,
                            is_tv=is_tv,
                            api_key=settings.get("tmdb_api_key", ""),
                            ui_lang=settings.get("ui_language", "en"),
                        ) or {}
                        poster = info.get("poster_path", "")
                        self._json(200, {
                            "title": info.get("title", ""),
                            "year": info.get("year", ""),
                            "rating": info.get("rating", 0),
                            "runtime": info.get("runtime", ""),
                            "genres": info.get("genres", []),
                            "director": info.get("director", []),
                            "cast": info.get("cast", []),
                            "overview": info.get("overview", ""),
                            "has_poster": bool(poster and os.path.isfile(poster)),
                        })
                    elif parsed.path == "/api/imdb_poster":
                        imdb_id = (qs.get("imdb") or [""])[0]
                        is_tv = (qs.get("tv") or ["0"])[0] == "1"
                        settings = srv._settings_getter()
                        info = tmdb.fetch_by_imdb(
                            imdb_id,
                            is_tv=is_tv,
                            api_key=settings.get("tmdb_api_key", ""),
                            ui_lang=settings.get("ui_language", "en"),
                        ) or {}
                        poster = info.get("poster_path", "")
                        if not poster or not os.path.isfile(poster):
                            self.send_error(404)
                            return
                        with open(poster, "rb") as f:
                            img = f.read()
                        self.send_response(200)
                        self._send_sec_headers()
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(img)))
                        self.send_header("Cache-Control", "max-age=86400")
                        self.end_headers()
                        self.wfile.write(img)
                    elif parsed.path == "/api/downloads":
                        self._json(200, srv.bandwidth.status_and_torrents(srv._settings_getter()))
                    elif parsed.path == "/api/sysinfo":
                        folders = srv._extra_folders or srv._settings_getter().get("folders", [])
                        self._json(200, sysinfo.collect(folders))
                    elif parsed.path == "/api/status":
                        st_cfg = srv._settings_getter()
                        cfg_sig = "|".join((
                            str(st_cfg.get("ui_language", "en")),
                            str(st_cfg.get("ui_theme", "default")),
                            "1" if filelist.is_configured(st_cfg) else "0",
                            filelist.active_provider(st_cfg),
                            opensubtitles.active_credentials(st_cfg)[0],
                            tmdb.provider_label(st_cfg),
                            str(st_cfg.get("preferred_subtitle") or "rum"),
                            "|".join(st_cfg.get("folders") or []),
                        ))
                        r = srv._renderer()
                        rem = max(0, int(srv.sleep_deadline - time.time())) if srv.sleep_mode == "minutes" else 0
                        if not r:
                            self._json(200, {
                                "state": "NO_TV", "title": "", "position": 0, "duration": 0,
                                "volume": None, "sleep_mode": srv.sleep_mode, "sleep_remaining": rem,
                                "cfg_sig": cfg_sig,
                            })
                            return
                        prev_state = srv.last_state
                        st = r.status()
                        srv.last_state = st["state"]
                        if st["duration"]:
                            srv.last_dur = st["duration"]
                        if st["state"] in ("PLAYING", "PAUSED_PLAYBACK"):
                            srv.last_pos = st["position"]
                            settings = srv._settings_getter()
                            srv.bandwidth.set_streaming(st["state"] == "PLAYING", settings)
                            if srv.playing_path and srv.last_dur > 0:
                                thr = transcoder.watched_threshold(srv.last_dur, srv._playing_credits_start)
                                positions = settings.setdefault("positions", {})
                                changed = False
                                if st["position"] < thr:
                                    srv._credits_dwell_sec = 0
                                    if st["position"] > 60:
                                        positions[srv.playing_path] = st["position"]
                                        changed = (time.time() - srv._last_pos_save > 15)
                                elif st["state"] == "PLAYING":
                                    srv._credits_dwell_sec += 1
                                    if srv._credits_dwell_sec >= 2:  # ~4-5s continuous playback in end credits
                                        positions.pop(srv.playing_path, None)
                                        watched = settings.setdefault("watched", [])
                                        if not any(os.path.normcase(w) == os.path.normcase(srv.playing_path) for w in watched):
                                            watched.append(srv.playing_path)
                                            settings.setdefault("watched_at", {})[srv.playing_path] = int(time.time())
                                            changed = True
                                        if srv._credits_advanced_for != srv.playing_path and srv.sleep_mode != "end":
                                            nxt = None
                                            with srv._lock:
                                                if srv.queue:
                                                    nxt = srv.queue.pop(0)
                                            if nxt is None and settings.get("auto_play_next"):
                                                folder = os.path.dirname(srv.playing_path)
                                                try:
                                                    sibs = sorted(
                                                        (os.path.join(folder, n) for n in os.listdir(folder)
                                                         if n.lower().endswith(VIDEO_EXTENSIONS) and "sample" not in n.lower()),
                                                        key=lambda x: x.lower(),
                                                    )
                                                    nc = os.path.normcase(srv.playing_path)
                                                    for si, sp in enumerate(sibs):
                                                        if os.path.normcase(sp) == nc and si + 1 < len(sibs):
                                                            nxt = sibs[si + 1]
                                                            break
                                                except OSError:
                                                    pass
                                            if nxt:
                                                srv._credits_advanced_for = srv.playing_path
                                                threading.Thread(target=srv._play_file, args=(nxt,), daemon=True).start()
                                if changed:
                                    srv._last_pos_save = time.time()
                                    try:
                                        config.save_settings(settings)
                                    except OSError:
                                        pass
                        elif (st["state"] in ("STOPPED", "NO_MEDIA_PRESENT")
                              and prev_state in ("PLAYING", "PAUSED_PLAYBACK")):
                            srv.bandwidth.set_streaming(False, srv._settings_getter())
                            if srv.last_dur > 0 and srv.last_pos >= srv.last_dur - 20:
                                if srv.sleep_mode == "end":
                                    threading.Thread(target=srv._trigger_sleep, daemon=True).start()
                                elif srv.queue:
                                    with srv._lock:
                                        nxt = srv.queue.pop(0) if srv.queue else None
                                    if nxt:
                                        threading.Thread(target=srv._play_file, args=(nxt,), daemon=True).start()
                        now_ts = time.time()
                        if now_ts - getattr(srv, "_vol_cache_ts", 0.0) >= 6.0 or getattr(srv, "_vol_cache", None) is None:
                            try:
                                srv._vol_cache = r.get_volume()
                                srv._vol_cache_ts = now_ts
                            except Exception:  # noqa: BLE001
                                srv._vol_cache = None
                        vol = srv._vol_cache
                        has_next_ep = False
                        if srv.playing_path and os.path.isfile(srv.playing_path):
                            folder = os.path.dirname(srv.playing_path)
                            try:
                                sibs = sorted(
                                    (os.path.join(folder, n) for n in os.listdir(folder)
                                     if n.lower().endswith(VIDEO_EXTENSIONS) and "sample" not in n.lower()),
                                    key=lambda x: x.lower(),
                                )
                                nc = os.path.normcase(srv.playing_path)
                                has_next_ep = any(os.path.normcase(sp) == nc and si + 1 < len(sibs) for si, sp in enumerate(sibs))
                            except OSError:
                                pass
                        self._json(200, {
                            **st, "title": srv.playing_title, "volume": vol,
                            "has_next_ep": has_next_ep,
                            "sleep_mode": srv.sleep_mode, "sleep_remaining": rem,
                            "cfg_sig": cfg_sig,
                        })
                    else:
                        self.send_error(404)
                except KeyError as e:
                    self._json(404, {"error": str(e).strip("'")})
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": scrub_secrets(e)})

            def do_POST(self):
                if not self._check_lan() or not self._check_csrf():
                    return
                try:
                    body = self._read_body()
                    r = srv._renderer()
                    if self.path == "/api/lang":
                        code = str(body.get("lang", "en")).lower()
                        if code not in ("en", "ro"):
                            self._json(400, {"error": "Unsupported language"})
                            return
                        settings = srv._settings_getter()
                        settings["ui_language"] = code
                        try:
                            config.save_settings(settings)
                        except OSError:
                            pass
                        self._json(200, {"ok": True, "lang": code})
                    elif self.path == "/api/select_tv":
                        with srv._lock:
                            sel = int(body.get("index", 0))
                            if 0 <= sel < len(srv.renderers):
                                srv.selected_tv = sel
                        self._json(200, {"ok": True})
                    elif self.path == "/api/screen_off":
                        power.turn_off_screen(150)
                        self._json(200, {"message": "OK"})
                    elif self.path == "/api/profile":
                        name = str(body.get("name", "") or "").strip()
                        settings = srv._settings_getter()
                        config.switch_profile(settings, name)
                        try:
                            config.save_settings(settings)
                        except OSError:
                            pass
                        self._json(200, {"ok": True, "active_profile": settings.get("active_profile", "")})
                    elif self.path == "/api/iptv/play":
                        if not r:
                            self._json(400, {"error": "No TV selected"})
                            return
                        stream_url = str(body.get("url", "") or "").strip()
                        ch_name = str(body.get("name", "Live TV") or "Live TV").strip()
                        if not iptv.is_valid_stream_url(stream_url):
                            self._json(400, {"error": "Invalid stream URL"})
                            return
                        if iptv.needs_ytdlp(stream_url):
                            stream_url = iptv.resolve_stream_url(stream_url)
                        live_fmt = "hls" if getattr(r, "is_chromecast", False) else "ts"
                        entry = srv.media_server.publish_live(stream_url, ch_name, fmt=live_fmt)
                        local_ip = dlna.local_ip_towards(r.ip)
                        live_url, didl = srv.media_server.didl_live(entry, local_ip)
                        r.load(live_url, didl)
                        with srv._lock:
                            srv.current_title = f"🔴 LIVE: {ch_name}"
                        self._json(200, {"ok": True})
                    elif self.path == "/api/live/jump":
                        if not r:
                            self._json(400, {"error": "No TV selected"})
                            return
                        entries = list(srv.media_server.live_entries.values())
                        if not entries:
                            self._json(400, {"error": "No active live stream"})
                            return
                        entry = entries[0]
                        local_ip = dlna.local_ip_towards(r.ip)
                        live_url, didl = srv.media_server.didl_live(entry, local_ip, offset=entry.live_edge_offset())
                        r.load(live_url, didl)
                        self._json(200, {"ok": True})
                    elif self.path == "/api/dl_limit":
                        mb = max(0.0, float(body.get("mbps", 0.0) or 0.0))
                        settings = srv._settings_getter()
                        settings["dl_speed_limit_mbps"] = mb
                        try:
                            config.save_settings(settings)
                        except OSError:
                            pass
                        srv.bandwidth.set_download_limit(settings, mb)
                        self._json(200, {"ok": True, "mbps": mb})
                    elif self.path == "/api/next_episode":
                        if not srv.playing_path or not os.path.isfile(srv.playing_path):
                            self._json(404, {"error": "No next episode"})
                            return
                        folder = os.path.dirname(srv.playing_path)
                        sibs = sorted(
                            (os.path.join(folder, n) for n in os.listdir(folder)
                             if n.lower().endswith(VIDEO_EXTENSIONS) and "sample" not in n.lower()),
                            key=lambda x: x.lower(),
                        )
                        nc = os.path.normcase(srv.playing_path)
                        nxt = next((sibs[i + 1] for i, p in enumerate(sibs) if os.path.normcase(p) == nc and i + 1 < len(sibs)), None)
                        if not nxt:
                            self._json(404, {"error": "No next episode"})
                            return
                        threading.Thread(target=srv._play_file, args=(nxt,), daemon=True).start()
                        self._json(200, {"ok": True})
                    elif self.path == "/api/watchlist":
                        item = body.get("item") or {}
                        if not isinstance(item, dict) or not item.get("title"):
                            self._json(400, {"error": "Invalid watchlist item"})
                            return
                        settings = srv._settings_getter()
                        wl = list(settings.get("watchlist") or [])
                        key = str(item.get("key") or f"{item.get('media_type', 'movie')}_{item.get('tmdb_id', '')}")
                        existing = [i for i, x in enumerate(wl) if str(x.get("key") or "") == key]
                        if existing:
                            for idx_w in reversed(existing):
                                wl.pop(idx_w)
                            added = False
                        else:
                            wl.append({
                                "key": key,
                                "tmdb_id": item.get("tmdb_id"),
                                "imdb_id": item.get("imdb_id") or "",
                                "title": item.get("title") or "",
                                "search_title": item.get("search_title") or item.get("title") or "",
                                "year": item.get("year") or "",
                                "media_type": item.get("media_type") or "movie",
                                "poster_url": item.get("poster_url") or "",
                                "available": False,
                                "notified": False,
                            })
                            added = True
                        settings["watchlist"] = wl
                        try:
                            config.save_settings(settings)
                        except OSError:
                            pass
                        self._json(200, {
                            "ok": True,
                            "added": added,
                            "keys": [str(x.get("key") or "") for x in wl],
                        })
                    elif self.path == "/api/watchlist/check":
                        settings = srv._settings_getter()
                        newly = filelist.check_watchlist(settings)
                        self._json(200, {"ok": True, "newly_available": len(newly)})
                    elif self.path == "/api/queue":
                        idx = int(body["id"])
                        item_path = srv._get_item(idx)
                        with srv._lock:
                            srv.queue.append(item_path)
                            q_len = len(srv.queue)
                        self._json(200, {"ok": True, "count": q_len})
                    elif self.path == "/api/sleep":
                        mode = str(body.get("mode", "off"))
                        action = str(body.get("action", "stop"))
                        srv.sleep_action = action if action in ("stop", "sleep", "shutdown") else "stop"
                        if mode == "off":
                            srv.sleep_mode = "off"
                            srv.sleep_deadline = 0.0
                        elif mode == "end":
                            srv.sleep_mode = "end"
                            srv.sleep_deadline = 0.0
                        else:
                            mins = max(1, min(720, int(mode)))
                            srv.sleep_mode = "minutes"
                            srv.sleep_deadline = time.time() + mins * 60
                        self._json(200, {"ok": True})
                    elif self.path == "/api/translate_sub":
                        idx = int(body["id"])
                        path = srv._get_item(idx)
                        settings = srv._settings_getter()
                        pref = settings.get("preferred_subtitle") or "rum"
                        target = body.get("target") or pref
                        raw = srv._load_subtitle(path, body.get("sub"), pref)
                        if not raw:
                            self._json(400, {"error": "No subtitle selected"})
                            return
                        tr_bytes = subtitles.translate_srt(raw, target_lang=target)
                        iso = subtitles.target_iso(target)
                        os.makedirs(subtitles.TRANSLATE_CACHE, exist_ok=True)
                        h = hashlib.sha1(tr_bytes).hexdigest()[:12]
                        out_path = os.path.join(subtitles.TRANSLATE_CACHE, f"web_{h}.{iso}.srt")
                        tmp = f"{out_path}.{os.getpid()}.{threading.get_ident()}.tmp"
                        with open(tmp, "wb") as fh:
                            fh.write(tr_bytes)
                        os.replace(tmp, out_path)
                        self._json(200, {
                            "ok": True,
                            "sub": {
                                "type": "external",
                                "path": out_path,
                                "lang": iso,
                                "label": f"Translated ({iso.upper()})",
                            },
                        })
                    elif self.path == "/api/opensubtitles/download":
                        idx = int(body["id"])
                        path = srv._get_item(idx)
                        settings = srv._settings_getter()
                        _, api_key = opensubtitles.active_credentials(settings)
                        raw_fid = body["file_id"]
                        file_id = raw_fid if str(raw_fid).startswith("subdl:") else int(raw_fid)
                        slang = re.sub(r"[^A-Za-z0-9_-]", "", str(body.get("lang") or "ro"))[:12] or "ro"
                        stem = os.path.splitext(path)[0]
                        dest = f"{stem}.{slang}.srt"
                        if not os.access(os.path.dirname(path), os.W_OK):
                            safe_fid = re.sub(r"[^A-Za-z0-9_-]", "_", str(file_id))[:32]
                            dest = os.path.join(config.CACHE_DIR, f"os_{safe_fid}.srt")
                        saved = opensubtitles.download_srt(file_id, api_key, dest)
                        self._json(200, {
                            "ok": True,
                            "sub": {
                                "type": "external",
                                "path": saved,
                                "lang": slang,
                                "label": f"External: {os.path.basename(saved)}",
                            },
                        })
                    elif self.path == "/api/sub_sync":
                        srv._apply_sub_sync(float(body.get("offset", 0.0)))
                        self._json(200, {"ok": True})
                    elif self.path == "/api/downloads/alt_speed":
                        val = srv.bandwidth.toggle_alt_speed(srv._settings_getter())
                        self._json(200, {"ok": True, "alt_speed": val})
                    elif self.path == "/api/downloads/control":
                        srv.bandwidth.control_torrent(
                            srv._settings_getter(),
                            str(body.get("id", "")),
                            str(body.get("action", "")),
                        )
                        self._json(200, {"ok": True})
                    elif self.path == "/api/filelist/download":
                        raw_id = body["id"]
                        settings = srv._settings_getter()
                        save_dir = filelist.resolve_save_dir(
                            str(body.get("name") or ""), str(body.get("category") or ""), settings
                        )
                        cached_res = (getattr(srv, "_fl_result_cache", None) or {}).get(str(raw_id))
                        if cached_res:
                            _, target = filelist.download_result(cached_res, settings, save_dir=save_dir)
                        else:
                            _, target = filelist.download_torrent_by_id(
                                int(raw_id), settings.get("fl_passkey", ""), save_dir=save_dir, settings=settings
                            )
                        self._json(200, {"ok": True, "name": os.path.basename(target)})
                    elif self.path == "/api/play":
                        idx = int(body["id"])
                        item_path = srv._get_item(idx)
                        msg = srv._play_file(
                            item_path,
                            sub_spec=body.get("sub"),
                            audio_idx=body.get("audio_idx"),
                            resume=bool(body.get("resume", False)),
                            sub_offset=float(body.get("sub_offset", 0.0)),
                        )
                        self._json(200, {"ok": True, "message": msg})
                    elif not r:
                        self._json(400, {"error": "No TV selected"})
                    elif self.path == "/api/toggle":
                        if srv.last_state == "PLAYING":
                            r.pause()
                        else:
                            r.play()
                        self._json(200, {"ok": True})
                    elif self.path == "/api/stop":
                        r.stop()
                        srv.bandwidth.set_streaming(False, srv._settings_getter())
                        self._json(200, {"ok": True})
                    elif self.path == "/api/seek":
                        r.seek(max(0, int(body.get("pos", 0))))
                        self._json(200, {"ok": True})
                    elif self.path == "/api/skip":
                        target = max(0, srv.last_pos + int(body.get("delta", 0)))
                        r.seek(target)
                        self._json(200, {"ok": True})
                    elif self.path == "/api/volume":
                        vol = max(0, min(100, int(body.get("vol", 20))))
                        r.set_volume(vol)
                        srv._vol_cache = vol
                        srv._vol_cache_ts = time.time()
                        self._json(200, {"ok": True})
                    elif self.path == "/api/mute":
                        r.set_mute(not r.get_mute())
                        srv._vol_cache_ts = 0.0
                        self._json(200, {"ok": True})
                    else:
                        self.send_error(404)
                except OverflowError as e:
                    self._json(413, {"error": str(e)})
                except PermissionError as e:
                    self._json(403, {"error": str(e)})
                except KeyError as e:
                    self._json(404, {"error": str(e).strip("'")})
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": scrub_secrets(e)})

            def do_DELETE(self):
                if not self._check_lan() or not self._check_csrf():
                    return
                try:
                    parsed = urllib.parse.urlparse(self.path)
                    qs = urllib.parse.parse_qs(parsed.query)
                    if parsed.path == "/api/queue":
                        with srv._lock:
                            if "index" in qs:
                                i = int(qs["index"][0])
                                if 0 <= i < len(srv.queue):
                                    srv.queue.pop(i)
                            else:
                                srv.queue.clear()
                        self._json(200, {"ok": True})
                    elif parsed.path == "/api/continue_watching":
                        idx = int((qs.get("id") or [""])[0])
                        target = srv._get_item(idx)
                        norm = os.path.normcase(target)
                        settings = srv._settings_getter()
                        settings["recent"] = [r for r in settings.get("recent", []) if os.path.normcase(r) != norm]
                        settings["positions"] = {
                            k: v for k, v in settings.get("positions", {}).items() if os.path.normcase(k) != norm
                        }
                        try:
                            config.save_settings(settings)
                        except OSError:
                            pass
                        self._json(200, {"ok": True})
                    elif parsed.path == "/api/library":
                        idx = int((qs.get("id") or [""])[0])
                        target = srv._get_item(idx)
                        if not config.send_to_trash(target):
                            self._json(500, {"error": "Could not delete file"})
                            return
                        norm = os.path.normcase(target)
                        settings = srv._settings_getter()
                        settings["recent"] = [r for r in settings.get("recent", []) if os.path.normcase(r) != norm]
                        settings["watched"] = [w for w in settings.get("watched", []) if os.path.normcase(w) != norm]
                        settings["positions"] = {
                            k: v for k, v in settings.get("positions", {}).items() if os.path.normcase(k) != norm
                        }
                        try:
                            config.save_settings(settings)
                        except OSError:
                            pass
                        self._json(200, {"ok": True})
                    else:
                        self.send_error(404)
                except KeyError as e:
                    self._json(404, {"error": str(e).strip("'")})
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": scrub_secrets(e)})

        return Handler


def main():
    ap = argparse.ArgumentParser(description="TV Streamer headless web server")
    ap.add_argument("--folder", action="append", help="Movies folder to serve (repeatable)")
    ap.add_argument("--port", type=int, default=8780, help="Web UI port (default 8780)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    srv = WebRemoteServer(port=args.port, folders=args.folder)
    print(f"TV Streamer Web Server running at {srv.url}  (Ctrl+C to stop)", flush=True)
    try:
        srv.thread.join()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
