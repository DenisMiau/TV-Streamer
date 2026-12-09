"""Build portable Windows executable (dist/TV Streamer/TV Streamer.exe) with FFmpeg bundled.

Run anytime after making code changes:
    .\\.venv\\Scripts\\python.exe build_exe.py
Include your local API keys & preferences (never FileList credentials) as defaults:
    .\\.venv\\Scripts\\python.exe build_exe.py --with-keys
"""
import json
import os
import subprocess
import sys

from PySide6.QtWidgets import QApplication

from app import config, transcoder
from app.ui.main_window import make_app_icon

ROOT = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(ROOT, "build_assets")
ICO = os.path.join(ASSETS, "tv_streamer.ico")
BUNDLED_CFG = os.path.join(ASSETS, "default_settings.json")

PORTABLE_KEYS = (
    "ui_language",
    "preferred_subtitle",
    "tmdb_api_key",
    "opensubtitles_api_key",
    "auto_play_next",
    "web_remote_enabled",
    "embed_subtitles",
    "bug_report_key",
)


RELEASE_DEFAULTS = {
    "ui_language": "ro",
    "preferred_subtitle": "rum",
    "auto_play_next": True,
    "web_remote_enabled": True,
    "embed_subtitles": True,
}


def make_ico():
    os.makedirs(ASSETS, exist_ok=True)
    if os.environ.get("CI"):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    icon = make_app_icon()
    pm = icon.pixmap(256, 256)
    pm.save(ICO, "ICO")
    print("Icon generated:", ICO)


def make_bundled_defaults():
    os.makedirs(ASSETS, exist_ok=True)
    if os.environ.get("CI") or not os.path.isfile(config.SETTINGS_FILE):
        current = dict(config.DEFAULTS)
        current.update(RELEASE_DEFAULTS)
    else:
        current = config.load_settings()
    env_tmdb = os.environ.get("TVSTREAMER_TMDB_API_KEY", "").strip()
    env_osub = os.environ.get("TVSTREAMER_OPENSUBTITLES_API_KEY", "").strip()
    env_bug = os.environ.get("TVSTREAMER_BUG_REPORT_KEY", "").strip()
    if env_tmdb:
        current["tmdb_api_key"] = env_tmdb
    if env_osub:
        current["opensubtitles_api_key"] = env_osub
    if env_bug:
        current["bug_report_key"] = env_bug
    subset = {k: current[k] for k in PORTABLE_KEYS if k in current and current[k] != ""}
    with open(BUNDLED_CFG, "w", encoding="utf-8") as f:
        json.dump(subset, f, indent=2, ensure_ascii=False)
    print("Bundling default settings keys:", sorted(subset.keys()))
    return BUNDLED_CFG


def build(with_keys=False):
    make_ico()
    ff = transcoder.ffmpeg_path()
    fp = transcoder.ffprobe_path()
    if not ff or not fp:
        sys.exit("FFmpeg/ffprobe not found – install FFmpeg first.")
    print("Bundling FFmpeg:", ff)
    print("Bundling ffprobe:", fp)

    extra_data = []
    tr_dir = os.path.join(ROOT, "tools", "transmission")
    if os.path.isdir(tr_dir):
        for fname in sorted(os.listdir(tr_dir)):
            fpath = os.path.join(tr_dir, fname)
            if os.path.isfile(fpath):
                extra_data.extend(["--add-binary", f"{fpath};transmission"])
        print("Bundling built-in Transmission daemon from:", tr_dir)
    if with_keys:
        cfg_file = make_bundled_defaults()
        extra_data.extend(["--add-data", f"{cfg_file};."])

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name", "TV Streamer",
        "--icon", ICO,
        "--add-binary", f"{ff};ffmpeg",
        "--add-binary", f"{fp};ffmpeg",
        "--collect-data", "certifi",
        *extra_data,
        # Exclude unused heavy Qt modules to keep the bundle small & fast
        "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.QtWebEngineWidgets",
        "--exclude-module", "PySide6.QtWebEngineQuick",
        "--exclude-module", "PySide6.QtPdf",
        "--exclude-module", "PySide6.Qt3DCore",
        "--exclude-module", "PySide6.QtQuick",
        "--exclude-module", "PySide6.QtQml",
        "--exclude-module", "PySide6.QtMultimedia",
        os.path.join(ROOT, "run_app.py"),
    ]
    try:
        subprocess.run(cmd, cwd=ROOT, check=True)
    finally:
        # Remove temporary copy containing secrets from build_assets
        if os.path.isfile(BUNDLED_CFG):
            try:
                os.remove(BUNDLED_CFG)
            except OSError:
                pass
    exe = os.path.join(ROOT, "dist", "TV Streamer", "TV Streamer.exe")
    print("\nBuild complete:", exe)


if __name__ == "__main__":
    build(with_keys="--with-keys" in sys.argv)
