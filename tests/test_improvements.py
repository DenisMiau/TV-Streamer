"""Offline unit tests for LAN security, BandwidthManager cooldown/manual-limit, SRT translation, Cinemeta fallback, and i18n."""
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import bandwidth, config, dlna, filelist, i18n, media_server, mkv, subtitles, tmdb, torrent_engine, transcoder  # noqa: E402
from app.web_server import HTML_PAGE, WebRemoteServer, is_lan_ip  # noqa: E402
import app.ui.filelist_dialog  # noqa: E402, F401
import app.ui.main_window  # noqa: E402, F401
import app.ui.popular_dialog  # noqa: E402, F401
import app.ui.settings_dialog  # noqa: E402, F401


def test_lan_ip():
    for ok in ("127.0.0.1", "::1", "192.168.1.50", "10.0.0.5", "172.16.4.2", "::ffff:192.168.0.10", "169.254.1.2"):
        assert is_lan_ip(ok), f"Expected LAN IP: {ok}"
    for bad in ("8.8.8.8", "1.1.1.1", "203.0.113.9", "not-an-ip"):
        assert not is_lan_ip(bad), f"Expected non-LAN IP: {bad}"


def test_bandwidth_manual_and_cooldown():
    calls = []
    bm = bandwidth.BandwidthManager(cooldown_seconds=0.15)
    state = {"alt": True}  # User already enabled turtle mode manually!
    bm._builtin_url = lambda settings=None, start=False: "http://127.0.0.1:19091"
    bm._get_alt_speed_raw = lambda url: state["alt"]
    bm._set_alt_speed_raw = lambda url, en: (calls.append(en), state.__setitem__("alt", en))
    cfg = {}

    # 1. Manual limit preserved
    bm.set_streaming(True, cfg)
    bm.set_streaming(False, cfg, immediate=True)
    assert calls == [], f"Manual alt-speed should not be touched, got {calls}"

    # 2. Automatic enable + cooldown disable
    state["alt"] = False
    bm.set_streaming(True, cfg)
    assert calls == [True] and state["alt"] is True
    bm.set_streaming(False, cfg)  # starts cooldown
    assert state["alt"] is True, "Should still be active during cooldown"
    time.sleep(0.25)
    assert calls == [True, False] and state["alt"] is False, f"Expected disable after cooldown, got {calls}"

    # 3. Resume cancels cooldown
    calls.clear()
    bm.set_streaming(True, cfg)
    bm.set_streaming(False, cfg)
    time.sleep(0.05)
    bm.set_streaming(True, cfg)  # cancels timer
    time.sleep(0.2)
    assert calls == [True], f"Cooldown should have been cancelled, got {calls}"
    bm.set_streaming(False, cfg, immediate=True)
    assert calls == [True, False]


def test_subtitles_translate_and_shift():
    sample = (
        "1\n00:00:01,000 --> 00:00:03,000\nHello world\n\n"
        "2\n00:00:04,500 --> 00:00:06,000\nLine one\nLine two\n"
    ).encode("utf-8")
    shifted = subtitles.shift_srt(sample, 1.5).decode("utf-8")
    assert "00:00:02,500 --> 00:00:04,500" in shifted

    orig_gt = subtitles._google_translate_text
    orig_cache = subtitles.TRANSLATE_CACHE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            subtitles.TRANSLATE_CACHE = tmp
            subtitles._google_translate_text = lambda txt, tl: txt.replace("Hello world", "Salut lume").replace("Line one", "Linia unu").replace("Line two", "Linia doi")
            out = subtitles.translate_srt(sample, target_lang="rum").decode("utf-8")
            assert "00:00:01,000 --> 00:00:03,000\nSalut lume" in out
            assert "00:00:04,500 --> 00:00:06,000\nLinia unu\nLinia doi" in out
    finally:
        subtitles._google_translate_text = orig_gt
        subtitles.TRANSLATE_CACHE = orig_cache


def test_cinemeta_fallback_and_cache_hit():
    orig_cache = tmdb.TMDB_CACHE
    orig_cm = tmdb._fetch_cinemeta
    calls = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmdb.TMDB_CACHE = tmp

            def fake_cm(title, year, is_tv, key):
                calls.append(title)
                return {
                    "title": title, "year": year or "2024", "rating": 8.5,
                    "overview": "Test overview", "poster_path": "",
                }

            tmdb._fetch_cinemeta = fake_cm
            info1 = tmdb.fetch_info("Dune.Part.Two.2024.1080p.WEB-DL.mkv", api_key="", ui_lang="ro")
            info2 = tmdb.fetch_info("Dune.Part.Two.2024.1080p.WEB-DL.mkv", api_key="", ui_lang="ro")
            assert info1 and info1["title"] == "Dune Part Two" and info1["rating"] == 8.5
            assert info2 == info1
            assert len(calls) == 1, f"Expected disk cache hit on 2nd call, got {len(calls)} calls"
    finally:
        tmdb.TMDB_CACHE = orig_cache
        tmdb._fetch_cinemeta = orig_cm


def test_i18n_and_html():
    import re
    en_keys = set(i18n.STRINGS["en"].keys())
    ro_keys = set(i18n.STRINGS["ro"].keys())
    assert en_keys == ro_keys, f"Mismatched i18n keys: {en_keys ^ ro_keys}"
    # Verify positional-only tr(lang, key, /, **kwargs) accepts lang= and key= placeholders without TypeError
    assert "Română" in i18n.tr("ro", "status_translating", lang="Română")
    assert "RO" in i18n.tr("ro", "translated_sub_label", lang="RO", name="track_3")
    assert "Română" in i18n.tr("ro", "status_translated", lang="Română")
    en_blk = re.search(r"en:\s*\{(.*?)\n  \},\s*\n  ro:", HTML_PAGE, re.S).group(1)
    ro_blk = re.search(r"ro:\s*\{(.*?)\n  \}\s*\n\};", HTML_PAGE, re.S).group(1)
    strip_str = lambda s: re.sub(r"'[^']*'|`[^`]*`", "''", s)
    js_en = set(re.findall(r"\b([a-zA-Z0-9_]+)\s*:", strip_str(en_blk)))
    js_ro = set(re.findall(r"\b([a-zA-Z0-9_]+)\s*:", strip_str(ro_blk)))
    assert js_en == js_ro, f"Mismatched Web Remote JS i18n keys: {js_en ^ js_ro}"
    for marker in (
        "langSel", "X-Req", "tabMovies", "btnTranslateSub", "btnSearchOS", "btnSyncApply", "dlCard",
        "downloadOS(${idx})", "ctrlDlIdx(${idx})", "findPopOnFL(${idx})",
    ):
        assert marker in HTML_PAGE, f"Missing UI element: {marker}"
    for removed in ("/api/open_torrent", "/api/download_url", "uploadTorrent", "promptDownloadUrl"):
        assert removed not in HTML_PAGE, f"Dead endpoint/function still in HTML: {removed}"
    js = re.search(r"<script>(.*?)</script>", HTML_PAGE, re.S).group(1)
    defs = set(re.findall(r"(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\(", js))
    calls = set(re.findall(r'onclick="[^"\n]*?(?<!\.)\b([A-Za-z_]\w*)\s*\(', HTML_PAGE))
    missing = calls - defs - {"if", "$", "encodeURIComponent", "window"}
    assert not missing, f"Undefined onclick handlers in HTML_PAGE: {missing}"


def test_web_subtitle_path_restriction():
    with tempfile.TemporaryDirectory() as tmp:
        vid_dir = os.path.join(tmp, "movies")
        subs_dir = os.path.join(vid_dir, "Subs")
        other_dir = os.path.join(tmp, "secret")
        cache_dir = os.path.join(tmp, "cache")
        os.makedirs(subs_dir)
        os.makedirs(other_dir)
        os.makedirs(cache_dir)

        video = os.path.join(vid_dir, "movie.mkv")
        ok_sub1 = os.path.join(vid_dir, "movie.ro.srt")
        ok_sub2 = os.path.join(subs_dir, "Romanian.srt")
        ok_cache = os.path.join(cache_dir, "tr_123.ro.srt")
        bad_secret = os.path.join(other_dir, "settings.json")
        bad_outside_srt = os.path.join(other_dir, "leak.srt")
        bad_non_srt = os.path.join(vid_dir, "notes.txt")
        for p in (video, ok_sub1, ok_sub2, ok_cache, bad_secret, bad_outside_srt, bad_non_srt):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("test")

        orig_cache = config.CACHE_DIR
        try:
            config.CACHE_DIR = cache_dir
            assert WebRemoteServer._is_allowed_subtitle_path(ok_sub1, video)
            assert WebRemoteServer._is_allowed_subtitle_path(ok_sub2, video)
            assert WebRemoteServer._is_allowed_subtitle_path(ok_cache, video)
            assert not WebRemoteServer._is_allowed_subtitle_path(bad_secret, video)
            assert not WebRemoteServer._is_allowed_subtitle_path(bad_outside_srt, video)
            assert not WebRemoteServer._is_allowed_subtitle_path(bad_non_srt, video)
            assert not WebRemoteServer._is_allowed_subtitle_path("", video)
        finally:
            config.CACHE_DIR = orig_cache


def test_dlna_security_and_parse_time():
    assert dlna._validate_lan_url("http://192.168.1.128:9197/dmr") == "http://192.168.1.128:9197/dmr"
    for bad_url in (
        "file:///etc/passwd",
        "ftp://192.168.1.1/a",
        "http://8.8.8.8/dmr",
        "http://100.64.0.1/dmr",
        "http://example.com/dmr",
    ):
        try:
            dlna._validate_lan_url(bad_url)
            raise AssertionError(f"Expected ValueError for {bad_url}")
        except ValueError:
            pass
    assert dlna.probe_ip("not-an-ip") is None
    assert dlna.probe_ip("8.8.8.8") is None
    assert dlna.parse_time("01:02:03") == 3723
    assert dlna.parse_time("12:34") == 754
    assert dlna.parse_time("45") == 45
    assert dlna.parse_time("NOT_IMPLEMENTED") == 0


def test_bdecode_and_security_helpers():
    val, _ = bandwidth._bdecode(b"d4:infod4:name7:abc.mkv6:lengthi12345eee")
    assert val[b"info"][b"length"] == 12345
    for malformed in (
        b"",
        b"l" * 40 + b"e" * 40,
        b"-5:hello",
        b"99:short",
        b"l3:abc",
        b"d3:key",
    ):
        try:
            bandwidth._bdecode(malformed)
            raise AssertionError(f"Expected ValueError for {malformed!r}")
        except ValueError:
            pass
    assert "SECRET123" not in bandwidth.scrub_secrets("https://filelist.io/api.php?passkey=SECRET123&id=5")
    try:
        bandwidth.open_magnet_link("https://example.com/evil.exe")
        raise AssertionError("Expected ValueError for non-magnet URI")
    except ValueError:
        pass


def test_config_thread_safe_and_mkv_empty():
    orig_data, orig_file = config.DATA_DIR, config.SETTINGS_FILE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            config.DATA_DIR = tmp
            config.SETTINGS_FILE = os.path.join(tmp, "settings.json")
            errors = []

            def worker(n):
                try:
                    for i in range(10):
                        config.save_settings({"worker": n, "iter": i})
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            assert not errors, f"Concurrent save_settings failed: {errors}"
            loaded = config.load_settings()
            assert "worker" in loaded

            empty_mkv = os.path.join(tmp, "empty.mkv")
            with open(empty_mkv, "wb") as fh:
                fh.write(b"")
            assert mkv.extract_srt(empty_mkv, 1) == ""
            entry = media_server.MediaEntry(empty_mkv)
            assert len(entry.token) == 24
    finally:
        config.DATA_DIR, config.SETTINGS_FILE = orig_data, orig_file


def test_filelist_helpers():
    assert not filelist.is_configured({"fl_user": "u", "fl_passkey": ""})
    assert filelist.is_configured({"fl_user": "u", "fl_passkey": "pk123"})
    rw = filelist.rewrite_filelist_url("https://filelist.io/details.php?id=98765", "MYKEY")
    assert rw == "https://filelist.io/download.php?id=98765&passkey=MYKEY", rw
    unchanged = filelist.rewrite_filelist_url("https://example.com/a.torrent", "MYKEY")
    assert unchanged == "https://example.com/a.torrent"

    # Folder routing Movies vs Series
    st = {"bt_download_dir": r"D:\Filme", "bt_series_dir": r"D:\Seriale"}
    assert filelist.resolve_save_dir("Dune.2024.1080p.mkv", "Filme HD", st) == r"D:\Filme"
    assert filelist.resolve_save_dir("Show.S02E03.1080p.mkv", "Seriale HD", st) == r"D:\Seriale"

    # Quality filters + Recommended picker (720p/SD always excluded)
    sample = [
        {"id": 1, "name": "Movie.2024.720p.BluRay", "category": "Filme HD", "size_gb": 1.4, "seeders": 30, "freeleech": False},
        {"id": 4, "name": "Movie.2024.DVDRip.XviD", "category": "Filme SD", "size_gb": 0.9, "seeders": 50, "freeleech": True},
        {"id": 2, "name": "Movie.2024.1080p.WEB-DL", "category": "Filme HD", "size_gb": 6.5, "seeders": 120, "freeleech": True},
        {"id": 3, "name": "Movie.2024.2160p.4K.REMUX", "category": "Filme 4K", "size_gb": 65.0, "seeders": 15, "freeleech": False},
    ]
    assert filelist.is_low_quality("Movie.2024.720p.BluRay", "Filme HD")
    assert filelist.is_low_quality("Movie.2024", "Filme SD")
    assert not filelist.is_low_quality("Movie.2024.1080p.WEB-DL", "Filme HD")
    assert [r["id"] for r in filelist.filter_results(sample, quality="all")] == [2, 3]
    assert [r["id"] for r in filelist.filter_results(sample, quality="4k")] == [3]
    assert [r["id"] for r in filelist.filter_results(sample, quality="1080p+")] == [2, 3]
    assert [r["id"] for r in filelist.filter_results(sample, freeleech_only=True)] == [2]
    assert filelist.pick_recommended_id(sample) == 2


def test_release_status():
    import datetime
    today = datetime.date.today()
    past_old = (today - datetime.timedelta(days=400)).isoformat()
    past_recent = (today - datetime.timedelta(days=15)).isoformat()
    future = (today + datetime.timedelta(days=45)).isoformat()

    # Streaming platform shortcut
    assert tmdb.fetch_release_status(1, "movie", "", past_recent, source="netflix")["status"] == "streaming"
    # TV series
    assert tmdb.fetch_release_status(2, "tv", "", past_recent)["status"] == "streaming"
    assert tmdb.fetch_release_status(3, "tv", "", future)["status"] == "upcoming"
    # Old movie (>180 days)
    assert tmdb.fetch_release_status(4, "movie", "", past_old)["status"] == "streaming"
    # TMDB release_dates parsing (digital vs cinema vs upcoming)
    orig_req, orig_cache = tmdb._request_json, tmdb.TMDB_CACHE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmdb.TMDB_CACHE = tmp
            tmdb._request_json = lambda url, key: {
                "results": [{"iso_3166_1": "US", "release_dates": [
                    {"type": 3, "release_date": past_recent + "T00:00:00.000Z"},
                ]}]
            }
            assert tmdb.fetch_release_status(101, "movie", "fakekey", past_recent)["status"] == "cinema"

            tmdb._request_json = lambda url, key: {
                "results": [{"iso_3166_1": "US", "release_dates": [
                    {"type": 3, "release_date": past_recent + "T00:00:00.000Z"},
                    {"type": 4, "release_date": past_recent + "T00:00:00.000Z"},
                ]}]
            }
            assert tmdb.fetch_release_status(102, "movie", "fakekey", past_recent)["status"] == "streaming"

            tmdb._request_json = lambda url, key: {
                "results": [{"iso_3166_1": "US", "release_dates": [
                    {"type": 3, "release_date": future + "T00:00:00.000Z"},
                ]}]
            }
            res = tmdb.fetch_release_status(103, "movie", "fakekey", future)
            assert res["status"] == "upcoming" and res["date"] == future
    finally:
        tmdb._request_json = orig_req
        tmdb.TMDB_CACHE = orig_cache


def test_builtin_torrent_engine():
    daemon = torrent_engine.find_daemon()
    assert daemon and daemon.lower().endswith("transmission-daemon.exe"), f"Missing daemon: {daemon}"
    assert torrent_engine.is_available()
    bm = bandwidth.BandwidthManager()
    assert bm._builtin_url({}, start=False) == ""

    # Verify Romanian overview via TMDB + fallback translation in fetch_by_imdb
    orig_req, orig_cache, orig_tr = tmdb._request_json, tmdb.TMDB_CACHE, tmdb._translate_overview_ro
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmdb.TMDB_CACHE = tmp

            def fake_req(url, key):
                if "/find/" in url:
                    return {"movie_results": [{"id": 555}]}
                if "language=ro-RO" in url:
                    return {
                        "title": "Dune: Partea a doua",
                        "release_date": "2024-03-01",
                        "vote_average": 8.4,
                        "runtime": 166,
                        "genres": [{"name": "SF"}],
                        "overview": "",
                        "credits": {"cast": [{"name": "Timothee"}], "crew": [{"job": "Director", "name": "Denis"}]},
                    }
                return {"overview": "Paul Atreides unites with the Fremen."}

            tmdb._request_json = fake_req
            tmdb._translate_overview_ro = lambda txt: "Paul Atreides se unește cu Fremenii."
            info = tmdb.fetch_by_imdb("tt15239678", is_tv=False, api_key="fakekey", ui_lang="ro")
            assert info and info["overview"] == "Paul Atreides se unește cu Fremenii."
            assert info["genres"] == ["SF"]
    finally:
        tmdb._request_json = orig_req
        tmdb.TMDB_CACHE = orig_cache
        tmdb._translate_overview_ro = orig_tr

    # Verify smart end-credits watched threshold (chapter vs subtitle vs percentage)
    assert transcoder.watched_threshold(7200, credits_start=6540) == 6540  # exact Credits chapter
    assert transcoder.watched_threshold(7200, credits_start=1200) == 6840  # ignore early chapter (<78%)
    assert transcoder.watched_threshold(6000) == 5640                      # 100-min movie -> capped at 6m left
    assert transcoder.watched_threshold(9000) == 8640                      # 150-min movie -> capped at 6m left
    assert transcoder.watched_threshold(2700) == 2511                      # 45-min episode -> 93% (~3m left)
    assert transcoder.watched_threshold(3840, credits_start=3225) == 3225  # 64-min ep with 10m multilingual credits (84%)

    srt_credits = (
        "1\n00:01:00,000 --> 00:01:03,000\nHello there.\n\n"
        "2\n01:32:10,000 --> 01:32:15,000\nSee you tomorrow!\n\n"
        "3\n01:39:00,000 --> 01:39:05,000\nTraducere și adaptare: subs.ro\n"
    ).encode("utf-8")
    # Last real dialogue ends at 1:32:15 (5535s, >=78% of 6000s) -> +5s = 5540s (ignores translator credit at 1:39:00!)
    assert subtitles.last_dialogue_end_sec(srt_credits, duration=6000) == 5540


def test_trailer_and_theme_tokens():
    from app import themes
    # Headless theme token export (must work for all registered themes)
    for tid in themes.THEME_ORDER:
        tok = themes.theme_tokens(tid)
        for key in ("bg", "card", "card_border", "primary_a", "primary_b", "text", "muted", "btn", "link"):
            assert key in tok and tok[key].startswith("#"), f"Missing/bad token {key} in theme {tid}"
    assert themes.theme_tokens("nonexistent_theme") == themes.theme_tokens("default")

    # Trailer URL lookup: picks official YouTube Trailer over teaser, and falls back to YouTube search
    orig_req, orig_cache = tmdb._request_json, tmdb.TMDB_CACHE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmdb.TMDB_CACHE = tmp

            def fake_videos(url, key):
                if "/movie/999/videos" in url:
                    return {
                        "results": [
                            {"site": "YouTube", "type": "Teaser", "official": True, "key": "teaser123"},
                            {"site": "YouTube", "type": "Trailer", "official": False, "key": "fan456"},
                            {"site": "YouTube", "type": "Trailer", "official": True, "key": "official789"},
                        ]
                    }
                return {"results": []}

            tmdb._request_json = fake_videos
            url = tmdb.fetch_trailer_url(tmdb_id=999, media_type="movie", api_key="fakekey", title="Dune", year="2024")
            assert url == "https://www.youtube.com/watch?v=official789", url

            # Fallback to YouTube search when TMDB returns no videos
            fb = tmdb.fetch_trailer_url(tmdb_id=888, media_type="movie", api_key="fakekey", title="Dune", year="2024")
            assert fb.startswith("https://www.youtube.com/results?search_query=") and "Dune" in fb, fb
    finally:
        tmdb._request_json = orig_req
        tmdb.TMDB_CACHE = orig_cache


def test_updater():
    from app import updater
    assert updater.parse_version("v1.2.3") == (1, 2, 3)
    assert updater.is_newer("v1.1.0", "1.0.0")
    assert updater.is_newer("2.0", "1.9.9")
    assert not updater.is_newer("v1.0.0", "1.0.0")
    assert not updater.is_newer("0.9.9", "1.0.0")
    assert updater._is_trusted_github_url("https://github.com/DenisMiau/TV-Streamer/releases/download/v1.1.0/TV.Streamer.Setup.exe")
    assert not updater._is_trusted_github_url("http://github.com/evil.exe")
    assert not updater._is_trusted_github_url("https://evil.example.com/TV.Streamer.Setup.exe")

    orig_req = updater._request_latest_json
    try:
        updater._request_latest_json = lambda repo, timeout=6.0: {
            "tag_name": "v1.2.0",
            "body": "- Viteza mai mare\n- Compatibilitate Vortex",
            "html_url": "https://github.com/DenisMiau/TV-Streamer/releases/tag/v1.2.0",
            "assets": [
                {"name": "notes.txt", "browser_download_url": "https://github.com/DenisMiau/TV-Streamer/releases/download/v1.2.0/notes.txt", "size": 100},
                {"name": "TV.Streamer.Setup.exe", "browser_download_url": "https://github.com/DenisMiau/TV-Streamer/releases/download/v1.2.0/TV.Streamer.Setup.exe", "size": 140_000_000},
            ],
        }
        info = updater.check_latest_release("DenisMiau/TV-Streamer", current_version="1.0.0")
        assert info and info["has_update"] and info["version"] == "1.2.0"
        assert info["asset_name"] == "TV.Streamer.Setup.exe"
        assert info["download_url"].endswith("TV.Streamer.Setup.exe")

        info_same = updater.check_latest_release("DenisMiau/TV-Streamer", current_version="1.2.0")
        assert info_same and not info_same["has_update"]
    finally:
        updater._request_latest_json = orig_req


def test_dovi_and_media_badges():
    # Profile 5 DoVi without HDR must be flagged; hybrid DoVi.HDR must NOT be flagged
    assert filelist.is_dovi_no_hdr("The.Rings.of.Power.S03.2160p.AMZN.WEB-DL.DD+5.1.Atmos.DoVi.H.265-playWEB")
    assert not filelist.is_dovi_no_hdr("The.Rings.of.Power.S02.2160p.AMZN.WEB-DL.DDP5.1.HDR.H.265-NTb")
    assert not filelist.is_dovi_no_hdr("Dune.2024.2160p.WEB-DL.DV.HDR10Plus.H.265")

    # Recommended picker must prefer HDR over DoVi-without-HDR even with more seeders on DoVi
    sample = [
        {"id": 10, "name": "Show.S02.2160p.AMZN.WEB-DL.DoVi.H.265-NTb", "category": "TV-Series 4K", "size_gb": 20.0, "seeders": 150, "freeleech": True},
        {"id": 11, "name": "Show.S02.2160p.AMZN.WEB-DL.HDR.H.265-NTb", "category": "TV-Series 4K", "size_gb": 20.0, "seeders": 80, "freeleech": True},
    ]
    assert filelist.pick_recommended_id(sample) == 11

    # Quality + sidecar subtitle badge detection
    with tempfile.TemporaryDirectory() as tmp:
        mkv_path = os.path.join(tmp, "Dune.2024.2160p.HDR10.WEB-DL.mkv")
        ro_srt = os.path.join(tmp, "Dune.2024.2160p.HDR10.WEB-DL.ro.srt")
        open(mkv_path, "wb").close()
        open(ro_srt, "w", encoding="utf-8").write("1\n00:00:01,000 --> 00:00:02,000\nSalut\n")
        assert config.media_badges(mkv_path) == ["4K", "HDR", "RO"]


def test_speed_and_security_hardening():
    import json
    import subprocess
    from app import opensubtitles, updater

    # 1. Transmission 4.0.5 high-speed settings.json pre-patch verified natively by daemon
    with tempfile.TemporaryDirectory() as tmp:
        torrent_engine._patch_transmission_settings(tmp, tmp)
        daemon = torrent_engine.find_daemon()
        out = subprocess.run([daemon, "--config-dir", tmp, "--dump-settings"], capture_output=True, text=True, check=True)
        cfg = json.loads(out.stderr or out.stdout)
        assert cfg["peer-socket-tos"] == "default", cfg["peer-socket-tos"]
        assert cfg["utp-enabled"] is False
        assert cfg["tcp-enabled"] is True
        assert cfg["cache-size-mb"] == 128
        assert cfg["peer-limit-global"] == 600
        assert cfg["peer-limit-per-torrent"] == 200
        assert cfg["upload-slots-per-torrent"] == 14
        assert cfg["encryption"] == 0
        assert cfg["download-queue-enabled"] is False

    # 2. Updater repo slug validation
    try:
        updater._request_latest_json("../evil/path")
        raise AssertionError("Expected ValueError for invalid repo slug")
    except ValueError:
        pass

    # 3. Bandwidth control action validation
    bm = bandwidth.BandwidthManager()
    try:
        bm.control_torrent({}, "1", "drop_database")
        raise AssertionError("Expected ValueError for invalid torrent action")
    except ValueError:
        pass

    # 4. OpenSubtitles SSRF protection (blocks loopback/LAN and non-HTTPS download URLs)
    orig_api = opensubtitles._api
    try:
        opensubtitles._api = lambda *a, **kw: {"link": "http://127.0.0.1:19091/transmission/rpc"}
        try:
            opensubtitles.download_srt(123, "fakekey", os.path.join(tempfile.gettempdir(), "x.srt"))
            raise AssertionError("Expected RuntimeError for non-HTTPS/loopback subtitle link")
        except RuntimeError:
            pass
        opensubtitles._api = lambda *a, **kw: {"link": "https://192.168.1.1/evil.srt"}
        try:
            opensubtitles.download_srt(123, "fakekey", os.path.join(tempfile.gettempdir(), "x.srt"))
            raise AssertionError("Expected RuntimeError for LAN subtitle link")
        except RuntimeError:
            pass
    finally:
        opensubtitles._api = orig_api

    # 5. TMDB poster downloader rejects LAN/non-HTTPS URLs
    assert tmdb._download_poster("http://127.0.0.1:8780/secret", os.path.join(tempfile.gettempdir(), "no.jpg")) == ""
    assert tmdb._download_poster("https://192.168.1.10/img.jpg", os.path.join(tempfile.gettempdir(), "no.jpg")) == ""

    # 6. Fast Patch Update detection & ZIP security validation (PE header + Zip-Slip)
    import zipfile
    orig_req = updater._request_latest_json
    try:
        updater._request_latest_json = lambda repo, timeout=6.0: {
            "tag_name": "v1.0.2",
            "body": "Fast patch",
            "html_url": "https://github.com/DenisMiau/TV-Streamer/releases/tag/v1.0.2",
            "assets": [
                {"name": "TV_Streamer_Patch.zip", "browser_download_url": "https://github.com/DenisMiau/TV-Streamer/releases/download/v1.0.2/TV_Streamer_Patch.zip", "size": 4_500_000},
                {"name": "TV.Streamer.Setup.exe", "browser_download_url": "https://github.com/DenisMiau/TV-Streamer/releases/download/v1.0.2/TV.Streamer.Setup.exe", "size": 140_000_000},
            ],
        }
        rel = updater.check_latest_release("DenisMiau/TV-Streamer", current_version="1.0.1")
        assert rel and rel["has_update"] and rel["patch_url"].endswith("TV_Streamer_Patch.zip")
        assert rel["download_url"].endswith("TV.Streamer.Setup.exe")
    finally:
        updater._request_latest_json = orig_req

    with tempfile.TemporaryDirectory() as tmp:
        good_zip = os.path.join(tmp, "good.zip")
        with zipfile.ZipFile(good_zip, "w") as zf:
            zf.writestr("TV Streamer.exe", b"MZ" + b"\x00" * 64)
        updater.validate_patch_zip(good_zip)

        bad_pe = os.path.join(tmp, "bad_pe.zip")
        with zipfile.ZipFile(bad_pe, "w") as zf:
            zf.writestr("TV Streamer.exe", b"<html>not an exe</html>")
        try:
            updater.validate_patch_zip(bad_pe)
            raise AssertionError("Expected ValueError for non-PE exe in patch")
        except ValueError:
            pass

        slip_zip = os.path.join(tmp, "slip.zip")
        with zipfile.ZipFile(slip_zip, "w") as zf:
            zf.writestr("TV Streamer.exe", b"MZ\x00\x00")
            zf.writestr("../../escaped.txt", b"pwn")
        try:
            updater.validate_patch_zip(slip_zip)
            raise AssertionError("Expected ValueError for Zip-Slip path in patch")
        except ValueError:
            pass


def test_onboarding_quick_setup_and_tour():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QPushButton, QWidget
    from app.ui.onboarding import QuickSetupDialog, QuickTourOverlay

    app = QApplication.instance() or QApplication([])
    assert "onboarding_done" in config.DEFAULTS and config.DEFAULTS["onboarding_done"] is False

    # 1. QuickSetupDialog: step navigation, live language switch, TV update & values()
    with tempfile.TemporaryDirectory() as tmp:
        dlg = QuickSetupDialog(dict(config.DEFAULTS), "ro")
        assert dlg.stack.currentIndex() == 0
        dlg._go_next()
        assert dlg.stack.currentIndex() == 1
        dlg.dl_dir_edit.setText(tmp)
        dlg._go_next()
        assert dlg.stack.currentIndex() == 2

        class _FakeTV:
            name = "Samsung CU7172"
            ip = "192.168.1.50"

        dlg.update_tvs([_FakeTV()])
        assert "Samsung CU7172" in dlg.tv_names_lbl.text()

        # Switch language to English live
        en_idx = dlg.lang_combo.findData("en")
        dlg.lang_combo.setCurrentIndex(en_idx)
        assert dlg.lang == "en"
        assert "Quick Setup" in dlg.windowTitle()

        dlg._go_next()
        assert dlg.stack.currentIndex() == 3
        dlg.tor_prov_combo.setCurrentIndex(dlg.tor_prov_combo.findData("yts"))
        dlg.web_chk.setChecked(True)
        dlg.embed_chk.setChecked(True)
        dlg._finish(start_tour=True)
        assert dlg.start_tour_after is True

        vals = dlg.values()
        assert vals["onboarding_done"] is True
        assert vals["ui_language"] == "en"
        assert vals["embed_subtitles"] is True
        assert vals["web_remote_enabled"] is True
        assert vals["torrent_provider"] == "yts"
        assert tmp in vals["folders"]
        dlg.close()

    # 2. QuickTourOverlay: spotlight positioning, stepping, and finished signal
    host = QWidget()
    host.resize(900, 600)
    b1 = QPushButton("Library", host)
    b1.setGeometry(12, 60, 180, 36)
    b2 = QPushButton("Folders", host)
    b2.setGeometry(12, 470, 180, 36)
    b3 = QPushButton("Settings", host)
    b3.setGeometry(12, 520, 180, 36)
    host.show()
    app.processEvents()

    done_flag = []
    tour = QuickTourOverlay(
        host,
        [(b1, "tour_1_title", "tour_1_body"), ([b2, b3], "tour_6_title", "tour_6_body")],
        "ro",
    )
    tour.finished.connect(lambda: done_flag.append(True))
    assert tour._idx == 0 and not tour._spot_rect.isNull()
    tour._next_step()
    assert tour._idx == 1 and tour._spot_rect.height() >= 86
    tour._next_step()
    assert done_flag == [True]
    host.close()


def test_multi_api_providers():
    import io
    import json
    import urllib.request
    import zipfile
    from app import opensubtitles
    from app.ui.settings_dialog import SettingsDialog
    from PySide6.QtWidgets import QApplication

    # 1. SettingsDialog provider combos & values()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    dlg = SettingsDialog(dict(config.DEFAULTS), "ro")
    dlg.meta_prov_combo.setCurrentIndex(dlg.meta_prov_combo.findData("omdb"))
    dlg.omdb_edit.setText("omdb_test_key")
    dlg.sub_prov_combo.setCurrentIndex(dlg.sub_prov_combo.findData("subdl"))
    dlg.subdl_edit.setText("subdl_test_key")
    dlg.tor_prov_combo.setCurrentIndex(dlg.tor_prov_combo.findData("torznab"))
    dlg.torznab_url_edit.setText("http://127.0.0.1:9117/api/v2.0/indexers/all/results/torznab/")
    dlg.torznab_key_edit.setText("tz_secret")
    vals = dlg.values()
    assert vals["metadata_provider"] == "omdb" and vals["omdb_api_key"] == "omdb_test_key"
    assert vals["subtitle_provider"] == "subdl" and vals["subdl_api_key"] == "subdl_test_key"
    assert vals["torrent_provider"] == "torznab" and vals["torznab_api_key"] == "tz_secret"
    dlg.close()

    # 2. Metadata OMDb provider dispatch
    orig_cache, orig_omdb = tmdb.TMDB_CACHE, tmdb._fetch_omdb
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmdb.TMDB_CACHE = tmp
            tmdb._fetch_omdb = lambda title, year, is_tv, api_key, cache_key, ui_lang="en", imdb_id="": {
                "title": "Inception", "year": "2010", "rating": 8.8, "overview": "Dreams", "poster_path": "",
            }
            info = tmdb.fetch_info("Inception.2010.1080p.mkv", api_key="", ui_lang="en", provider="omdb", omdb_api_key="k1")
            assert info and info["title"] == "Inception" and info["rating"] == 8.8
    finally:
        tmdb.TMDB_CACHE = orig_cache
        tmdb._fetch_omdb = orig_omdb

    # 3. SubDL credentials, SSRF guard, and ZIP extraction
    assert opensubtitles.active_credentials({"subtitle_provider": "subdl", "subdl_api_key": "abc"}) == ("subdl", "abc")
    try:
        opensubtitles.download_srt("subdl:https://127.0.0.1/evil.zip", "", os.path.join(tempfile.gettempdir(), "x.srt"))
        raise AssertionError("Expected RuntimeError for unsafe SubDL host")
    except RuntimeError:
        pass

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("movie.ro.srt", "1\n00:00:01,000 --> 00:00:03,000\nSalut!\n")
    zip_bytes = buf.getvalue()

    class _FakeResp:
        def __init__(self, data):
            self._data = data
        def read(self, n=-1):
            return self._data
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass

    orig_open = urllib.request.urlopen
    try:
        with tempfile.TemporaryDirectory() as tmp:
            urllib.request.urlopen = lambda req, timeout=15: _FakeResp(zip_bytes)
            dest = os.path.join(tmp, "out.ro.srt")
            opensubtitles.download_srt("subdl:/subtitle/12345.zip", "", dest)
            assert "Salut!" in open(dest, encoding="utf-8").read()
    finally:
        urllib.request.urlopen = orig_open

    # 4. Torrent providers: YTS & Torznab configuration + parsing
    assert filelist.is_configured({"torrent_provider": "yts"}) is True
    assert filelist.is_configured({"torrent_provider": "torznab", "torznab_url": "http://127.0.0.1:9117/api", "torznab_api_key": "k"}) is True
    assert filelist.is_configured({"torrent_provider": "torznab", "torznab_url": "", "torznab_api_key": ""}) is False

    sample_rss = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
      <item>
        <title>Dune.2024.2160p.WEB-DL.HDR.mkv</title>
        <link>http://127.0.0.1:9117/dl/1.torrent</link>
        <size>21474836480</size>
        <torznab:attr name="seeders" value="120"/>
        <torznab:attr name="peers" value="140"/>
        <torznab:attr name="imdb" value="15239678"/>
        <torznab:attr name="downloadvolumefactor" value="0"/>
      </item>
      <item>
        <title>Dune.2024.720p.WEBRip.mkv</title>
        <link>http://127.0.0.1:9117/dl/2.torrent</link>
        <size>1073741824</size>
      </item>
    </channel></rss>"""

    sample_yts = json.dumps({
        "status": "ok",
        "data": {"movies": [{
            "id": 42, "title_english": "Dune Part Two", "year": 2024, "imdb_code": "tt15239678",
            "url": "https://yts.mx/movies/dune-part-two-2024", "genres": ["Sci-Fi"],
            "torrents": [
                {"quality": "720p", "type": "web", "url": "https://yts.mx/t/720", "seeds": 50, "peers": 10, "size_bytes": 1_000_000_000},
                {"quality": "2160p", "type": "web", "video_codec": "x265", "url": "https://yts.mx/t/4k", "hash": "ABCD1234", "seeds": 200, "peers": 30, "size_bytes": 6_000_000_000},
            ],
        }]},
    }).encode("utf-8")

    try:
        urllib.request.urlopen = lambda req, timeout=18: _FakeResp(sample_rss)
        tz_res = filelist.search_torznab("Dune", "http://127.0.0.1:9117/api", "key123")
        assert len(tz_res) == 1 and tz_res[0]["seeders"] == 120 and tz_res[0]["imdb"] == "tt15239678" and tz_res[0]["freeleech"] is True

        urllib.request.urlopen = lambda req, timeout=14: _FakeResp(sample_yts)
        yts_res = filelist.search_yts("Dune")
        assert len(yts_res) == 1 and "2160p" in yts_res[0]["name"] and yts_res[0]["seeders"] == 200 and yts_res[0]["freeleech"] is True

        # 5. SpeedApp & 1337x configuration + parsing + magnet resolution
        assert filelist.is_configured({"torrent_provider": "1337x"}) is True
        assert filelist.provider_label({"torrent_provider": "1337x"}) == "1337x"
        assert filelist.is_configured({"torrent_provider": "speedapp", "speedapp_token": "tok123"}) is True
        assert filelist.is_configured({"torrent_provider": "speedapp", "speedapp_token": ""}) is False
        assert filelist.provider_label({"torrent_provider": "speedapp"}) == "SpeedApp"

        sample_sa = json.dumps({"data": [
            {"id": 9001, "name": "Dune.Part.Two.2024.2160p.WEB-DL.mkv", "size": 18 * 1024 ** 3, "seeders": 85, "leechers": 5, "download_volume_factor": 0, "imdb_id": "tt15239678", "category": {"name": "Movies 4K"}},
            {"id": 9002, "name": "Dune.Part.Two.2024.720p.WEBRip.mkv", "size": 1024 ** 3, "seeders": 40, "leechers": 2, "category": "Movies HD"},
        ]}).encode("utf-8")
        urllib.request.urlopen = lambda req, timeout=16: _FakeResp(sample_sa)
        sa_res = filelist.search_speedapp("Dune", "tok123")
        assert len(sa_res) == 1 and sa_res[0]["id"] == "sa:9001" and sa_res[0]["freeleech"] is True and sa_res[0]["imdb"] == "tt15239678"

        sample_1337 = """<table class="table-list"><tbody>
          <tr><td class="coll-1 name"><a href="/torrent/555123/Dune-2024-2160p-HDR/">Dune.2024.2160p.HDR.WEB-DL</a></td>
              <td class="coll-2 seeds">310</td><td class="coll-3 leeches">25</td>
              <td class="coll-date">Dec. 6th '26</td>
              <td class="coll-4 size mob-uploader">14.5 GB<span class="seeds">310</span></td></tr>
          <tr><td class="coll-1 name"><a href="/torrent/555124/Dune-2024-720p/">Dune.2024.720p.WEBRip</a></td>
              <td class="coll-2 seeds">90</td><td class="coll-3 leeches">10</td>
              <td class="coll-4 size">1.2 GB</td></tr>
        </tbody></table>"""
        x_res = filelist._parse_1337x_html(sample_1337, "https://1337x.to")
        assert len(x_res) == 1 and x_res[0]["seeders"] == 310 and x_res[0]["size_gb"] == 14.5 and x_res[0]["details_url"].endswith("/torrent/555123/Dune-2024-2160p-HDR/")

        urllib.request.urlopen = lambda req, timeout=14: _FakeResp(b'<a href="magnet:?xt=urn:btih:0123456789abcdef&amp;dn=Dune">Magnet</a>')
        mag = filelist._resolve_1337x_magnet("https://1337x.to/torrent/555123/Dune-2024-2160p-HDR/")
        assert mag.startswith("magnet:?xt=urn:btih:0123456789abcdef&dn=Dune")

        # SSRF guards for 1337x magnet resolution & SpeedApp Bearer token download
        for bad_1337 in ("https://127.0.0.1/torrent/1/x/", "https://evil.example.com/torrent/1/x/"):
            try:
                filelist._resolve_1337x_magnet(bad_1337)
                raise AssertionError(f"Expected RuntimeError for unsafe 1337x host: {bad_1337}")
            except RuntimeError:
                pass
        for bad_sa in ("http://speedapp.io/dl/1", "https://evil.example.com/dl/1", "https://127.0.0.1/dl/1"):
            try:
                filelist.download_result({"id": "sa:1", "provider": "speedapp", "download_url": bad_sa}, {"speedapp_token": "tok"})
                raise AssertionError(f"Expected RuntimeError for unsafe SpeedApp host: {bad_sa}")
            except RuntimeError:
                pass
        # Web Remote JS: index-only downloadFL + renderPopItems defined
        assert "onclick=\"downloadFL(${origIdx})\"" in HTML_PAGE
        assert "function renderPopItems()" in HTML_PAGE

        # Windows uninstaller script generation
        import installer_stub
        with tempfile.TemporaryDirectory() as tmp:
            ps = installer_stub._write_uninstall_script(tmp)
            assert os.path.isfile(ps)
            txt = open(ps, encoding="utf-8").read()
            assert "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\TV Streamer" in txt
            assert "TV Streamer.lnk" in txt
    finally:
        urllib.request.urlopen = orig_open


def test_bug_report_dialog_and_privacy():
    import json
    import urllib.request
    from app.ui.bug_report_dialog import (
        BugReportDialog, build_github_issue_url, collect_diagnostics, sanitize_log_text, submit_bug_report,
    )
    from PySide6.QtWidgets import QApplication

    raw = r"Error in C:\Users\denis\AppData\Local\TVStreamer passkey=SUPERSECRET123 api_key=MYKEY99"
    clean = sanitize_log_text(raw)
    assert "denis" not in clean and "SUPERSECRET123" not in clean and "MYKEY99" not in clean

    diag = collect_diagnostics(dict(config.DEFAULTS), tv_name="Samsung CU7172", include_logs=False)
    assert "Samsung CU7172" in diag and "Metadata=TMDB" in diag

    url = build_github_issue_url("Test bug", "Body details")
    assert url.startswith("https://github.com/DenisMiau/TV-Streamer/issues/new?") and "labels=bug" in url

    # Direct submit: rejects non-HTTPS & LAN endpoints
    for bad in ("http://formspree.io/f/abc", "https://127.0.0.1/hook"):
        try:
            submit_bug_report(bad, "T", "B")
            raise AssertionError(f"Expected RuntimeError for {bad}")
        except RuntimeError:
            pass

    seen_reqs = []

    class _FakeResp:
        def read(self, n=-1):
            return b'{"success": true}'
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass

    orig_open = urllib.request.urlopen
    try:
        def fake_open(req, timeout=15):
            seen_reqs.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return _FakeResp()
        urllib.request.urlopen = fake_open
        submit_bug_report("1111-2222-3333", "Bug title", "Details", contact="test@example.com")
        assert seen_reqs[-1][0] == "https://api.web3forms.com/submit" and seen_reqs[-1][1]["access_key"] == "1111-2222-3333"
        submit_bug_report("https://formspree.io/f/xyz123", "Bug 2", "Details 2")
        assert seen_reqs[-1][0] == "https://formspree.io/f/xyz123" and seen_reqs[-1][1]["message"] == "Details 2"
    finally:
        urllib.request.urlopen = orig_open

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    st = dict(config.DEFAULTS)
    st["bug_report_key"] = "1111-2222-3333"
    dlg = BugReportDialog(st, "ro", tv_name="Sony Bravia")
    dlg.title_edit.setText("Subtitrare lipsa")
    dlg.desc_edit.setPlainText("Nu apare subtitrarea RO")
    title, body = dlg._compose()
    assert "Subtitrare lipsa" in title and "Nu apare subtitrarea RO" in body and "Sony Bravia" in body
    dlg.close()

    # Empty saved bug_report_key in user settings.json must NOT shadow bundled release key
    orig_sf, orig_bd = config.SETTINGS_FILE, config._bundled_defaults_path
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bfile = os.path.join(tmp, "default_settings.json")
            ufile = os.path.join(tmp, "settings.json")
            open(bfile, "w", encoding="utf-8").write(json.dumps({"bug_report_key": "bundled_key_ok"}))
            open(ufile, "w", encoding="utf-8").write(json.dumps({"bug_report_key": "", "ui_language": "ro"}))
            config._bundled_defaults_path = lambda: bfile
            config.SETTINGS_FILE = ufile
            loaded = config.load_settings()
            assert loaded["bug_report_key"] == "bundled_key_ok"
    finally:
        config.SETTINGS_FILE = orig_sf
        config._bundled_defaults_path = orig_bd

    # Automatic crash capture & pop (sanitizes secrets/usernames and clears file after read)
    from app.ui import bug_report_dialog as brd
    orig_cf, orig_ff = brd.CRASH_REPORT_FILE, brd.FAULTHANDLER_FILE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            brd.CRASH_REPORT_FILE = os.path.join(tmp, "pending_crash.json")
            brd.FAULTHANDLER_FILE = os.path.join(tmp, "last_crash.txt")
            try:
                raise RuntimeError(r"Boom at C:\Users\denis\secret passkey=XYZ999")
            except RuntimeError:
                exc_t, exc_v, exc_tb = sys.exc_info()
                brd.record_crash(exc_t, exc_v, exc_tb, thread_name="Worker-1")
            popped = brd.pop_pending_crash()
            assert popped and "RuntimeError" in popped["summary"] and "denis" not in popped["traceback"] and "XYZ999" not in popped["traceback"]
            assert brd.pop_pending_crash() is None  # cleared after first read
    finally:
        brd.CRASH_REPORT_FILE = orig_cf
        brd.FAULTHANDLER_FILE = orig_ff


def test_profiles_watchlist_pwa():
    from app import web_server

    # 1. Profiles isolation (create, switch, isolate positions/watched/recent, delete)
    st = dict(config.DEFAULTS)
    st["profiles"] = {}
    st["positions"] = {"a.mkv": 120}
    st["watched"] = ["a.mkv"]
    st["recent"] = ["a.mkv"]
    assert config.create_profile(st, "Părinți") == "Părinți"
    assert st["active_profile"] == "Părinți"
    assert st["positions"] == {} and st["watched"] == [] and st["recent"] == []
    st["positions"] = {"b.mkv": 450}
    st["watched"] = ["b.mkv"]
    assert config.switch_profile(st, "") == ""
    assert st["positions"] == {"a.mkv": 120} and st["watched"] == ["a.mkv"]
    assert config.switch_profile(st, "Părinți") == "Părinți"
    assert st["positions"] == {"b.mkv": 450}
    assert config.delete_profile(st, "Părinți") is True
    assert st["active_profile"] == "" and st["positions"] == {"a.mkv": 120}
    assert config.delete_profile(st, "") is False

    # 3. Disk space check
    ok_small, free_gb = config.check_disk_space(tempfile.gettempdir(), 0.001, margin_gb=0.0)
    assert ok_small is True and free_gb > 0
    ok_huge, _ = config.check_disk_space(tempfile.gettempdir(), 9999999.0)
    assert ok_huge is False

    # 4. Watchlist availability check
    orig_search, orig_save = filelist.search_provider, config.save_settings
    try:
        config.save_settings = lambda s: None
        filelist.search_provider = lambda q, s, category="video", limit=10: (
            [{"name": "Dune.Part.Three.2026.2160p.mkv", "seeders": 50}] if "Dune" in q else []
        )
        wl_st = {
            "torrent_provider": "yts",
            "watchlist": [
                {"key": "movie_1", "title": "Dune Part Three", "search_title": "Dune Part Three", "media_type": "movie", "available": False},
                {"key": "movie_2", "title": "Unreleased Film", "search_title": "Unreleased Film", "media_type": "movie", "available": False},
            ],
        }
        newly = filelist.check_watchlist(wl_st)
        assert len(newly) == 1 and newly[0]["title"] == "Dune Part Three"
        assert wl_st["watchlist"][0]["available"] is True
        assert wl_st["watchlist"][1]["available"] is False
    finally:
        filelist.search_provider = orig_search
        config.save_settings = orig_save

    # 5. Web Remote PWA manifest & PNG icons
    png = web_server._make_pwa_icon_png(192)
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 500
    assert web_server.PWA_MANIFEST["display"] == "standalone"
    assert '<link rel="manifest" href="/manifest.json">' in HTML_PAGE
    assert "async function toggleWatchlist(" in HTML_PAGE


def test_iptv_live_tv():
    import urllib.request
    from app import iptv
    from app.media_server import MediaServer
    from app.ui.iptv_dialog import LiveTVDialog
    from PySide6.QtWidgets import QApplication

    sample_m3u = """#EXTM3U
#EXTINF:-1 tvg-logo="https://example.com/digi.png" group-title="News",Digi 24 HD
https://example.com/live/digi24.m3u8
#EXTINF:-1 group-title="General",TVR 1
https://example.com/live/tvr1.m3u8
#EXTINF:-1 group-title="Bad",Invalid
javascript:alert(1)
"""
    ch = iptv.parse_m3u(sample_m3u)
    assert len(ch) == 2
    assert ch[0]["name"] == "Digi 24 HD" and ch[0]["group"] == "News" and ch[0]["logo"].endswith("digi.png")
    assert ch[1]["name"] == "TVR 1" and ch[1]["group"] == "General"

    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "test.m3u")
        open(p, "w", encoding="utf-8").write(sample_m3u)
        loaded = iptv.load_playlist(p)
        assert len(loaded) == 2

    # MediaServer live endpoint HEAD check + timeshift offset indexing & TS sync alignment
    from app import transcoder
    from app.media_server import _align_ts_offset
    orig_ff = transcoder.ffmpeg_path
    ms = MediaServer(port=0)
    try:
        transcoder.ffmpeg_path = lambda: "ffmpeg"
        entry = ms.publish_live("https://example.com/live/digi24.m3u8", "Digi 24 HD")
        live_url, didl = ms.didl_live(entry, "127.0.0.1")
        assert live_url.endswith(f"/live/{entry.token}.ts")
        assert "video/mp2t" in didl and "videoBroadcast" in didl and "DLNA.ORG_OP=00" in didl
        off_url, _ = ms.didl_live(entry, "127.0.0.1", offset=37600)
        assert off_url.endswith(f"/live/{entry.token}.ts?offset=37600")
        entry.index = [(0.0, 0), (5.0, 18800), (10.0, 37600), (20.0, 75200)]
        entry.bytes_written = 75200
        assert entry.offset_for_second(12.0) == 37600
        assert entry.offset_for_second(0.0) == 0
        # Test 0x47 188-byte sync alignment
        with open(entry.file_path, "wb") as f:
            f.write(b"\x00" * 10 + (b"\x47" + b"\x11" * 187) * 5)
        with open(entry.file_path, "rb") as f:
            assert _align_ts_offset(f, 0) == 10
        req = urllib.request.Request(live_url, method="HEAD")
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Content-Type") == "video/mp2t"
            assert "DLNA.ORG_OP=00" in (resp.headers.get("contentFeatures.dlna.org") or "")
        ms.stop_live()
        assert not os.path.exists(entry.file_path)
    finally:
        transcoder.ffmpeg_path = orig_ff
        ms.shutdown()

    # LiveTVDialog offscreen UI test
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    dlg = LiveTVDialog(dict(config.DEFAULTS), "ro", on_play_tv=lambda u, n: None, embedded=True)
    assert dlg._embedded is True
    dlg._channels = ch
    dlg._render_channels()
    assert dlg.list_widget.count() == 2
    dlg.search_edit.setText("digi")
    assert dlg.list_widget.count() == 1
    dlg.close()

    # EPG XMLTV extraction & parsing + yt-dlp host detection + Web Remote Watchlist tab
    import datetime
    assert iptv.extract_epg_url('#EXTM3U url-tvg="https://epg.example.com/ro.xml.gz"\n') == "https://epg.example.com/ro.xml.gz"
    sample_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <tv>
      <programme start="20261207180000 +0000" stop="20261207200000 +0000" channel="tvr1.ro">
        <title>Telejurnal</title>
      </programme>
    </tv>"""
    epg = iptv.parse_epg_xml(sample_xml, now_utc=datetime.datetime(2026, 12, 7, 19, 0, tzinfo=datetime.timezone.utc))
    assert "tvr1.ro" in epg and epg["tvr1.ro"]["title"] == "Telejurnal"
    assert iptv.needs_ytdlp("https://www.youtube.com/euronewsro/live") is True
    assert iptv.needs_ytdlp("https://www.twitch.tv/esl_cs") is True
    assert iptv.needs_ytdlp("https://tvr-1.lg.mncdn.com/tvr1/playlist.m3u8") is False
    assert "id=\"pageWatchlist\"" in HTML_PAGE and "async function loadWatchlist()" in HTML_PAGE

    # Custom Collections helpers
    cst = dict(config.DEFAULTS)
    cst["collections"] = {}
    assert config.add_to_collection(cst, "Marvel", r"D:\Movies\IronMan.mkv") == "Marvel"
    assert config.add_to_collection(cst, "Marvel", r"D:\Movies\IronMan.mkv") == "Marvel"  # dedup
    assert len(cst["collections"]["Marvel"]) == 1
    assert config.collections_for_path(cst, r"D:\Movies\IronMan.mkv") == ["Marvel"]
    assert config.remove_from_collection(cst, "Marvel", r"D:\Movies\IronMan.mkv") is True
    assert "Marvel" not in cst["collections"]

    # Clean ASS/SSA tags (e.g. {\an8}) + RO diacritics/cp1250/mojibake repair
    raw_srt = b"1\n00:00:01,000 --> 00:00:04,000\n{\\an8}[In Elvish] {\\i1}Namari\xc3\xab{\\i0}\n"
    cleaned_srt = subtitles.clean_srt_for_tv(raw_srt)
    assert b"{\\an8}" not in cleaned_srt and b"{\\i1}" not in cleaned_srt and b"[In Elvish] Namari" in cleaned_srt
    cp1250_srt = "1\n00:00:01,000 --> 00:00:03,000\nŞi ţara noastră\n".encode("cp1250")
    fixed_ro = subtitles.clean_srt_for_tv(cp1250_srt).decode("utf-8")
    assert "Și țara noastră" in fixed_ro
    moji_srt = "1\n00:00:01,000 --> 00:00:03,000\nÃ®n È™coalÄƒ\n".encode("utf-8")
    assert "în școală" in subtitles.clean_srt_for_tv(moji_srt).decode("utf-8")

    # Discord & Telegram notification SSRF validation
    from app import notify
    for bad_wh in ("http://discord.com/api/webhooks/1/a", "https://127.0.0.1/api/webhooks/1/a", "https://evil.example/api/webhooks/1/a"):
        try:
            notify._validate_discord_url(bad_wh)
            raise AssertionError(f"Expected ValueError for {bad_wh}")
        except ValueError:
            pass
    assert notify._validate_discord_url("https://discord.com/api/webhooks/123/abc").startswith("https://discord.com/")

    # Chromecast DIDL metadata extraction + WebVTT subtitle conversion & CORS endpoint
    from app import chromecast
    from app.media_server import srt_to_vtt
    sample_didl = (
        '<DIDL-Lite><item><dc:title>Dune 2</dc:title>'
        '<res protocolInfo="http-get:*:video/x-mkv:*">http://192.168.1.5:8765/media/abc123/video.mkv</res>'
        '<res protocolInfo="http-get:*:text/srt:*">http://192.168.1.5:8765/media/abc123/sub.srt</res>'
        '</item></DIDL-Lite>'
    )
    t_cc, m_cc, vtt_cc = chromecast._parse_didl_meta("http://192.168.1.5:8765/media/abc123/video.mkv", sample_didl)
    assert t_cc == "Dune 2" and m_cc == "video/x-matroska" and vtt_cc.endswith("/sub.vtt")
    vtt_out = srt_to_vtt(b"1\n00:01:02,345 --> 00:01:05,678\nSalut\n")
    assert vtt_out.startswith(b"WEBVTT\n\n") and b"00:01:02.345 --> 00:01:05.678" in vtt_out

    # VlcSyncController command building for Watch Party (TV + PC Discord)
    from app import vlc_sync
    vc = vlc_sync.VlcSyncController()
    vc.port = 8089
    vc.password = "secret123"
    cmd = vc.build_command("vlc.exe", r"D:\Movies\Film.mkv", start_seconds=125, sub_track_idx=2)
    assert "--extraintf=http" in cmd and "--http-host=127.0.0.1" in cmd and "--http-port=8089" in cmd
    assert "--start-time=125" in cmd and "--sub-track=2" in cmd and cmd[-1].endswith("Film.mkv")

    # Runtime compact formatting (total + content vs credits)
    from app.ui.main_window import fmt_hm
    assert fmt_hm(6840) == "1h 54m"
    assert fmt_hm(3360) == "56m"
    assert fmt_hm(480) == "8m"
    assert fmt_hm(3600) == "1h"

    # Global _NoWheelChangeFilter prevents mouse wheel from changing QComboBox values
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication, QComboBox
    from app.main import _NoWheelChangeFilter
    app = QApplication.instance() or QApplication([])
    flt = _NoWheelChangeFilter(app)
    app.installEventFilter(flt)
    try:
        cb = QComboBox()
        cb.addItems(["A", "B", "C"])
        cb.setCurrentIndex(0)
        ev = QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -120),
            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
        )
        QApplication.sendEvent(cb, ev)
        assert cb.currentIndex() == 0
        cb.close()
    finally:
        app.removeEventFilter(flt)


def test_tracked_series_filters_and_seasons():
    from app.ui.filelist_dialog import _format_watched_seasons

    # Season number extraction from torrent names
    assert filelist.extract_season_number("Rings.of.Power.S02E05.1080p.WEB-DL.mkv") == 2
    assert filelist.extract_season_number("Severance.Season.3.2160p.WEB-DL") == 3
    assert filelist.extract_season_number("The.Boys.S10.1080p.AMZN") == 10
    assert filelist.extract_season_number("Inception.2010.2160p.BluRay.mkv") is None

    # Compact watched-seasons badge formatting
    assert _format_watched_seasons([1, 2, 3, 5]) == "S1–S3, S5"
    assert _format_watched_seasons([2]) == "S2"
    assert _format_watched_seasons([]) == ""

    # filter_results quality='1080p' keeps 1080p and excludes 4K/2160p
    sample = [
        {"id": 1, "name": "Show.S03E01.1080p.WEB-DL", "category": "Seriale HD", "freeleech": True, "seeders": 50},
        {"id": 2, "name": "Show.S03E01.2160p.4K.WEB-DL", "category": "Seriale 4K", "freeleech": True, "seeders": 80},
        {"id": 3, "name": "Show.S01E02.1080p.WEB-DL", "category": "Seriale HD", "freeleech": True, "seeders": 120},
        {"id": 4, "name": "Show.S02.1080p.WEB-DL", "category": "Seriale HD", "freeleech": True, "seeders": 90},
        {"id": 5, "name": "Show.S03E02.1080p.DV.WEB-DL", "category": "Seriale HD", "freeleech": False, "seeders": 60},
    ]
    only_1080 = filelist.filter_results(sample, quality="1080p", freeleech_only=True)
    assert [r["id"] for r in only_1080] == [1, 3, 4], only_1080

    # check_tracked_series skips watched seasons [1, 2], honors quality='1080p' & only_freeleech
    orig_cfg, orig_search, orig_save = filelist.is_configured, filelist.search_provider, config.save_settings
    try:
        filelist.is_configured = lambda s: True
        filelist.search_provider = lambda q, s, category="video", limit=40: list(sample)
        config.save_settings = lambda s: None
        settings = {
            "tracked_series": [{
                "name": "Show",
                "imdb": "tt1234567",
                "quality": "1080p",
                "auto_download": False,
                "only_freeleech": True,
                "skip_dovi": True,
                "watched_seasons": [1, 2],
                "last_seen_ids": [999],
            }]
        }
        found = filelist.check_tracked_series(settings)
        assert len(found) == 1 and found[0]["torrent"]["id"] == 1, found
        # Watched seasons S01 (id=3) and S02 (id=4) were ignored; 4K (id=2) and non-FL (id=5) were ignored!
    finally:
        filelist.is_configured = orig_cfg
        filelist.search_provider = orig_search
        config.save_settings = orig_save


if __name__ == "__main__":
    test_lan_ip()
    test_bandwidth_manual_and_cooldown()
    test_subtitles_translate_and_shift()
    test_cinemeta_fallback_and_cache_hit()
    test_i18n_and_html()
    test_web_subtitle_path_restriction()
    test_dlna_security_and_parse_time()
    test_bdecode_and_security_helpers()
    test_config_thread_safe_and_mkv_empty()
    test_filelist_helpers()
    test_release_status()
    test_builtin_torrent_engine()
    test_trailer_and_theme_tokens()
    test_updater()
    test_dovi_and_media_badges()
    test_speed_and_security_hardening()
    test_onboarding_quick_setup_and_tour()
    test_multi_api_providers()
    test_bug_report_dialog_and_privacy()
    test_profiles_watchlist_pwa()
    test_iptv_live_tv()
    test_tracked_series_filters_and_seasons()
    print("ALL IMPROVEMENT TESTS PASSED")
