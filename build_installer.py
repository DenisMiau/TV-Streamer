"""Package dist/TV Streamer/ into a single-file Windows installer: dist/TV Streamer Setup.exe.

Run after build_exe.py:
    .\\.venv\\Scripts\\python.exe build_installer.py
"""
import os
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST_APP = os.path.join(ROOT, "dist", "TV Streamer")
ASSETS = os.path.join(ROOT, "build_assets")
ICO = os.path.join(ASSETS, "tv_streamer.ico")
PAYLOAD = os.path.join(ASSETS, "payload.zip")


def pack_payload():
    if not os.path.isfile(os.path.join(DIST_APP, "TV Streamer.exe")):
        sys.exit(f"Missing {DIST_APP}\\TV Streamer.exe — run build_exe.py first.")
    os.makedirs(ASSETS, exist_ok=True)
    print("Packing payload:", PAYLOAD)
    with zipfile.ZipFile(PAYLOAD, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for dirpath, _dirnames, filenames in os.walk(DIST_APP):
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, DIST_APP)
                zf.write(full, rel)
    size_mb = os.path.getsize(PAYLOAD) / (1024 * 1024)
    print(f"Payload ready: {size_mb:.1f} MB")


def build_setup():
    pack_payload()
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onefile",
        "--name", "TV Streamer Setup",
        "--icon", ICO,
        "--add-data", f"{PAYLOAD};.",
        "--exclude-module", "PySide6",
        "--exclude-module", "shiboken6",
        os.path.join(ROOT, "installer_stub.py"),
    ]
    try:
        subprocess.run(cmd, cwd=ROOT, check=True)
    finally:
        if os.path.isfile(PAYLOAD):
            try:
                os.remove(PAYLOAD)
            except OSError:
                pass
    out = os.path.join(ROOT, "dist", "TV Streamer Setup.exe")
    size_mb = os.path.getsize(out) / (1024 * 1024)
    print(f"\nInstaller ready: {out} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    build_setup()
