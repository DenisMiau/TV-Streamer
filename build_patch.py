"""Create compact (~4.5 MB) TV_Streamer_Patch.zip for instant 2-second auto-updates.

Packs only TV Streamer.exe (contains all updated Python code) and _internal/default_settings.json,
skipping unchanged FFmpeg (200 MB), PySide6 (93 MB), and Transmission (7 MB).

Run after build_exe.py:
    .\\.venv\\Scripts\\python.exe build_patch.py
"""
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST_APP = os.path.join(ROOT, "dist", "TV Streamer")
OUT_ZIP = os.path.join(ROOT, "dist", "TV_Streamer_Patch.zip")


def build_patch() -> str:
    exe_path = os.path.join(DIST_APP, "TV Streamer.exe")
    if not os.path.isfile(exe_path):
        sys.exit(f"Missing {exe_path} — run build_exe.py first.")

    os.makedirs(os.path.dirname(OUT_ZIP), exist_ok=True)
    with zipfile.ZipFile(OUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.write(exe_path, "TV Streamer.exe")
        def_cfg = os.path.join(DIST_APP, "_internal", "default_settings.json")
        if os.path.isfile(def_cfg):
            zf.write(def_cfg, "_internal/default_settings.json")

    size_mb = os.path.getsize(OUT_ZIP) / (1024 * 1024)
    print(f"Patch ready: {OUT_ZIP} ({size_mb:.2f} MB)")
    return OUT_ZIP


if __name__ == "__main__":
    build_patch()
