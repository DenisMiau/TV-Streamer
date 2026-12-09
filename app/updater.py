"""GitHub Releases auto-update checker and installer downloader."""
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from . import config
from .version import APP_VERSION, GITHUB_REPO

log = logging.getLogger(__name__)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_TRUSTED_HOSTS = (
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
)
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_MAX_INSTALLER_BYTES = 500 * 1024 * 1024  # 500 MB safety cap
_MAX_PATCH_BYTES = 50 * 1024 * 1024        # 50 MB safety cap for fast patch zip


def parse_version(v: str) -> tuple[int, ...]:
    """Parse 'v1.2.3' or '1.2.3-beta' into a comparable tuple of ints."""
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def is_newer(remote: str, current: str = APP_VERSION) -> bool:
    """Return True if remote version is strictly newer than current."""
    r = parse_version(remote)
    c = parse_version(current)
    n = max(len(r), len(c))
    r = r + (0,) * (n - len(r))
    c = c + (0,) * (n - len(c))
    return r > c


def _is_trusted_github_url(url: str) -> bool:
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _TRUSTED_HOSTS)


def _fallback_latest_from_redirect(repo: str, timeout: float = 6.0) -> dict | None:
    """Zero-rate-limit fallback: follow github.com/<repo>/releases/latest redirect to discover the latest tag."""
    url = f"https://github.com/{repo}/releases/latest"
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": f"TV-Streamer/{APP_VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = resp.geturl() or ""
    except Exception:  # noqa: BLE001
        return None
    m = re.search(r"/releases/tag/([^/?#]+)", final_url)
    if not m:
        return None
    tag = urllib.parse.unquote(m.group(1)).strip()
    if not tag:
        return None
    base_dl = f"https://github.com/{repo}/releases/download/{tag}"
    return {
        "tag_name": tag,
        "body": "",
        "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "assets": [
            {"name": "TV_Streamer_Patch.zip", "browser_download_url": f"{base_dl}/TV_Streamer_Patch.zip", "size": 0},
            {"name": "TV.Streamer.Setup.exe", "browser_download_url": f"{base_dl}/TV.Streamer.Setup.exe", "size": 0},
        ],
    }


def _request_latest_json(repo: str, timeout: float = 6.0) -> dict | None:
    if not _REPO_RE.match(str(repo or "")):
        raise ValueError(f"Invalid GitHub repository slug: {repo!r}")
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"TV-Streamer/{APP_VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None  # No releases published yet
        log.debug("Update check HTTP %s: %s (trying redirect fallback)", e.code, e)
        return _fallback_latest_from_redirect(repo, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        log.debug("Update check failed: %s (trying redirect fallback)", e)
        return _fallback_latest_from_redirect(repo, timeout=timeout)


def check_latest_release(repo: str = GITHUB_REPO, current_version: str = APP_VERSION, timeout: float = 6.0) -> dict | None:
    """Query GitHub Releases for the latest version.

    Returns a dict with keys: version, current_version, has_update, notes,
    download_url, asset_name, size, html_url — or None if unreachable / no release.
    """
    data = _request_latest_json(repo, timeout=timeout)
    if not isinstance(data, dict):
        return None
    tag = str(data.get("tag_name") or data.get("name") or "").strip()
    if not tag:
        return None
    assets = data.get("assets") or []
    best_asset = None
    patch_asset = None
    for a in assets:
        name = str(a.get("name") or "")
        low = name.lower()
        url = str(a.get("browser_download_url") or "")
        if not _is_trusted_github_url(url):
            continue
        if low.endswith(".zip") and "patch" in low:
            patch_asset = a
            continue
        if low.endswith(".exe"):
            if "setup" in low:
                best_asset = a
            elif best_asset is None:
                best_asset = a

    html_url = str(data.get("html_url") or f"https://github.com/{repo}/releases/latest")
    if not _is_trusted_github_url(html_url):
        html_url = f"https://github.com/{repo}/releases/latest"

    return {
        "version": tag.lstrip("vV"),
        "tag": tag,
        "current_version": current_version,
        "has_update": is_newer(tag, current_version),
        "notes": str(data.get("body") or "").strip(),
        "download_url": str(best_asset.get("browser_download_url") or "") if best_asset else "",
        "asset_name": str(best_asset.get("name") or "TV Streamer Setup.exe") if best_asset else "",
        "size": int(best_asset.get("size") or 0) if best_asset else 0,
        "patch_url": str(patch_asset.get("browser_download_url") or "") if patch_asset else "",
        "patch_name": str(patch_asset.get("name") or "") if patch_asset else "",
        "patch_size": int(patch_asset.get("size") or 0) if patch_asset else 0,
        "html_url": html_url,
    }


def download_installer(url: str, dest_path: str | None = None, progress=None, cancel_event=None) -> str:
    """Download the installer .exe from a trusted GitHub Releases URL."""
    if not _is_trusted_github_url(url):
        raise ValueError("Untrusted update download URL.")
    if not dest_path:
        upd_dir = os.path.join(config.DATA_DIR, "updates")
        os.makedirs(upd_dir, exist_ok=True)
        dest_path = os.path.join(upd_dir, "TV_Streamer_Setup_update.exe")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)

    tmp_path = f"{dest_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    req = urllib.request.Request(url, headers={"User-Agent": f"TV-Streamer/{APP_VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            final_url = resp.geturl()
            if final_url and not _is_trusted_github_url(final_url):
                raise ValueError(f"Redirected to untrusted host: {final_url}")
            total = int(resp.headers.get("Content-Length") or 0)
            if total > _MAX_INSTALLER_BYTES:
                raise ValueError("Update installer exceeds maximum allowed size.")
            written = 0
            header_checked = False
            with open(tmp_path, "wb") as out:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Update download cancelled.")
                    chunk = resp.read(131072)
                    if not chunk:
                        break
                    if not header_checked:
                        header_checked = True
                        if not chunk.startswith(b"MZ"):
                            raise ValueError("Downloaded update is not a valid Windows executable.")
                    written += len(chunk)
                    if written > _MAX_INSTALLER_BYTES:
                        raise ValueError("Update installer exceeds maximum allowed size.")
                    out.write(chunk)
                    if progress and total > 0:
                        progress(min(0.99, written / total))
            if written < 1024:
                raise ValueError("Downloaded update file is incomplete.")
        os.replace(tmp_path, dest_path)
        if progress:
            progress(1.0)
        return dest_path
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def launch_silent_installer(installer_path: str) -> None:
    """Launch the downloaded Setup.exe in silent auto-update mode."""
    installer_path = os.path.abspath(installer_path)
    if not os.path.isfile(installer_path):
        raise FileNotFoundError(f"Installer not found: {installer_path}")
    cmd = [installer_path, "--silent"]
    if getattr(sys, "frozen", False):
        cmd.extend(["--dir", os.path.dirname(os.path.abspath(sys.executable))])
    subprocess.Popen(cmd, close_fds=True)


def validate_patch_zip(zip_path: str) -> None:
    """Verify a downloaded patch zip is safe (no Zip-Slip) and contains a valid PE TV Streamer.exe."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        if "TV Streamer.exe" not in names:
            raise ValueError("Patch archive is missing TV Streamer.exe.")
        base = os.path.realpath(os.path.dirname(os.path.abspath(zip_path)))
        for info in zf.infolist():
            target = os.path.realpath(os.path.join(base, info.filename))
            if os.path.commonpath([base, target]) != base:
                raise ValueError(f"Unsafe path in patch archive: {info.filename}")
        with zf.open("TV Streamer.exe", "r") as ef:
            head = ef.read(2)
        if head != b"MZ":
            raise ValueError("TV Streamer.exe inside patch is not a valid Windows executable.")


def download_patch(url: str, dest_path: str | None = None, progress=None, cancel_event=None) -> str:
    """Download and verify a compact (~4.5 MB) TV_Streamer_Patch.zip from GitHub Releases."""
    if not _is_trusted_github_url(url):
        raise ValueError("Untrusted patch download URL.")
    if not dest_path:
        upd_dir = os.path.join(config.DATA_DIR, "updates")
        os.makedirs(upd_dir, exist_ok=True)
        dest_path = os.path.join(upd_dir, "TV_Streamer_Patch.zip")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)

    tmp_path = f"{dest_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    req = urllib.request.Request(url, headers={"User-Agent": f"TV-Streamer/{APP_VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            final_url = resp.geturl()
            if final_url and not _is_trusted_github_url(final_url):
                raise ValueError(f"Redirected to untrusted host: {final_url}")
            total = int(resp.headers.get("Content-Length") or 0)
            if total > _MAX_PATCH_BYTES:
                raise ValueError("Patch archive exceeds maximum allowed size.")
            written = 0
            header_checked = False
            with open(tmp_path, "wb") as out:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Update download cancelled.")
                    chunk = resp.read(131072)
                    if not chunk:
                        break
                    if not header_checked:
                        header_checked = True
                        if not chunk.startswith(b"PK\x03\x04"):
                            raise ValueError("Downloaded patch is not a valid ZIP archive.")
                    written += len(chunk)
                    if written > _MAX_PATCH_BYTES:
                        raise ValueError("Patch archive exceeds maximum allowed size.")
                    out.write(chunk)
                    if progress and total > 0:
                        progress(min(0.99, written / total))
        validate_patch_zip(tmp_path)
        os.replace(tmp_path, dest_path)
        if progress:
            progress(1.0)
        return dest_path
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def apply_patch_and_restart(patch_zip_path: str) -> None:
    """Apply a verified ~4.5 MB patch zip over the running frozen app and relaunch in ~2 seconds."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Fast patch update requires the installed executable.")
    validate_patch_zip(patch_zip_path)
    app_dir = os.path.dirname(os.path.abspath(sys.executable))
    upd_dir = os.path.join(config.DATA_DIR, "updates")
    stage_dir = os.path.join(upd_dir, "stage")
    if os.path.isdir(stage_dir):
        shutil.rmtree(stage_dir, ignore_errors=True)
    os.makedirs(stage_dir, exist_ok=True)
    stage_real = os.path.realpath(stage_dir)

    with zipfile.ZipFile(patch_zip_path, "r") as zf:
        for info in zf.infolist():
            target = os.path.realpath(os.path.join(stage_real, info.filename))
            if os.path.commonpath([stage_real, target]) != stage_real:
                raise ValueError(f"Unsafe path in patch archive: {info.filename}")
            zf.extract(info, stage_real)

    pid = os.getpid()
    exe_path = os.path.join(app_dir, "TV Streamer.exe")
    bat_path = os.path.join(upd_dir, "apply_patch.cmd")
    stage_clean = stage_real.rstrip("\\/")
    app_clean = app_dir.rstrip("\\/")
    script = (
        "@echo off\r\n"
        "setlocal\r\n"
        "set /a tries=0\r\n"
        ":waitloop\r\n"
        f"tasklist /FI \"PID eq {pid}\" 2>NUL | find /I \"{pid}\" >NUL\r\n"
        "if not errorlevel 1 (\r\n"
        "  set /a tries+=1\r\n"
        "  if %tries% LSS 20 (\r\n"
        "    ping -n 2 127.0.0.1 >NUL\r\n"
        "    goto waitloop\r\n"
        "  )\r\n"
        ")\r\n"
        f"robocopy \"{stage_clean}\" \"{app_clean}\" /E /IS /IT /R:15 /W:1 /NFL /NDL /NJH /NJS /NC /NS >NUL\r\n"
        f"start \"\" \"{exe_path}\"\r\n"
        f"rmdir /S /Q \"{stage_clean}\" 2>NUL\r\n"
        "del \"%~f0\" 2>NUL\r\n"
    )
    with open(bat_path, "w", encoding="utf-8") as fh:
        fh.write(script)
    subprocess.Popen(["cmd.exe", "/c", bat_path], creationflags=_NO_WINDOW, close_fds=True)
