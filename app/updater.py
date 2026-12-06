"""GitHub Releases auto-update checker and installer downloader."""
import json
import logging
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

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


def _request_latest_json(repo: str, timeout: float = 6.0) -> dict | None:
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
        log.debug("Update check HTTP %s: %s", e.code, e)
        return None
    except Exception as e:  # noqa: BLE001
        log.debug("Update check failed: %s", e)
        return None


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
    for a in assets:
        name = str(a.get("name") or "")
        url = str(a.get("browser_download_url") or "")
        if not name.lower().endswith(".exe") or not _is_trusted_github_url(url):
            continue
        if "setup" in name.lower():
            best_asset = a
            break
        if best_asset is None:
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
            written = 0
            with open(tmp_path, "wb") as out:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Update download cancelled.")
                    chunk = resp.read(131072)
                    if not chunk:
                        break
                    out.write(chunk)
                    written += len(chunk)
                    if progress and total > 0:
                        progress(min(0.99, written / total))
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
