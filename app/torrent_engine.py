"""Built-in portable Transmission daemon manager (zero-install BitTorrent engine, FileList-whitelisted)."""
import atexit
import base64
import json
import logging
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from . import config

log = logging.getLogger(__name__)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_daemon() -> str | None:
    """Locate transmission-daemon binary (bundled in exe, tools/transmission, or system PATH)."""
    exe = "transmission-daemon.exe" if sys.platform == "win32" else "transmission-daemon"
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "transmission", exe))
        candidates.append(os.path.join(sys._MEIPASS, exe))
    proj_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(proj_root, "tools", "transmission", exe))
    for c in candidates:
        if os.path.isfile(c):
            return c
    found = shutil.which(exe) or shutil.which("transmission-daemon")
    if found:
        return found
    if sys.platform == "win32":
        prog = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Transmission", exe)
        if os.path.isfile(prog):
            return prog
    return None


def is_available() -> bool:
    return bool(find_daemon())


def _pick_free_port(start: int = 19091, tries: int = 15) -> int:
    for p in range(start, start + tries):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    return start


def _export_ca_bundle(cfg_dir: str) -> str:
    """Export trusted Windows Root CAs to a PEM file so libcurl/OpenSSL can verify HTTPS trackers."""
    ca_path = os.path.join(cfg_dir, "cacert.pem")
    if sys.platform != "win32":
        return ""
    try:
        certs = [
            ssl.DER_cert_to_PEM_cert(cert)
            for cert, enc, _ in ssl.enum_certificates("ROOT")
            if enc == "x509_asn"
        ]
        if certs:
            tmp = f"{ca_path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="ascii") as fh:
                fh.write("\n".join(certs))
            os.replace(tmp, ca_path)
            return ca_path
    except Exception as e:  # noqa: BLE001
        log.warning("Could not export Windows CA bundle: %s", e)
    return ca_path if os.path.isfile(ca_path) else ""


def _default_download_dir(save_dir: str = "", settings: dict | None = None) -> str:
    d = (save_dir or "").strip()
    if d:
        os.makedirs(d, exist_ok=True)
        return os.path.abspath(d)
    if settings:
        for key in ("bt_download_dir",):
            v = (settings.get(key) or "").strip()
            if v:
                os.makedirs(v, exist_ok=True)
                return os.path.abspath(v)
        for folder in settings.get("folders") or []:
            if folder and os.path.isdir(folder):
                return os.path.abspath(folder)
    videos = os.path.join(os.path.expanduser("~"), "Videos", "TV Streamer")
    try:
        os.makedirs(videos, exist_ok=True)
        return videos
    except OSError:
        dl = os.path.join(os.path.expanduser("~"), "Downloads")
        return dl if os.path.isdir(dl) else os.path.expanduser("~")


def _patch_transmission_settings(cfg_dir: str, dl_dir: str) -> None:
    """Pre-configure Transmission's settings.json for maximum Windows fiber download speed.

    Several critical performance options (peer-socket-tos, cache-size-mb, preallocation,
    upload-slots-per-torrent, tcp-enabled) are only applied from settings.json on startup
    — NOT via session-set RPC. Patching settings.json before launching transmission-daemon
    fixes Transmission's slow Windows defaults (DSCP 'le', 4MB cache, uTP throttling).
    """
    settings_path = os.path.join(cfg_dir, "settings.json")
    data = {}
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}

    data.update({
        "download-dir": dl_dir,
        "incomplete-dir-enabled": False,
        "rename-partial-files": False,
        # Maximum fiber throughput on Windows: pure TCP (no libutp throttling), normal DSCP
        # (never 'le' Low-Effort scavenger class!), 128MB RAM write cache, high peer limits
        "tcp-enabled": True,
        "utp-enabled": False,
        "peer-socket-tos": "default",
        "cache-size-mb": 128,
        "prefetch-enabled": True,
        "preallocation": 1,
        "peer-limit-global": 600,
        "peer-limit-per-torrent": 200,
        "upload-slots-per-torrent": 14,
        "encryption": 0,  # tolerated: zero unnecessary RC4 CPU overhead, still accepts encrypted peers
        "port-forwarding-enabled": True,
        "download-queue-enabled": False,
        "download-queue-size": 10,
        "torrent-added-verify-mode": "fast",
        # Clear any stale speed caps left over from a previous session/crash
        "alt-speed-enabled": False,
        "alt-speed-down": 2000,
        "alt-speed-up": 250,
        "alt-speed-time-enabled": False,
        "speed-limit-down-enabled": False,
        "speed-limit-up-enabled": False,
        # Strictly local RPC binding
        "rpc-bind-address": "127.0.0.1",
        "rpc-whitelist": "127.0.0.1,::1",
        "rpc-whitelist-enabled": True,
    })

    tmp = f"{settings_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, settings_path)
    except OSError as e:
        log.warning("Could not write optimized Transmission settings.json: %s", e)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


class TransmissionEngine:
    """Manages an embedded headless transmission-daemon bound strictly to 127.0.0.1."""

    def __init__(self):
        self._lock = threading.RLock()
        self._proc = None
        self.port = 19091
        self._sid = ""
        atexit.register(self.stop)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def rpc_url(self) -> str:
        return f"{self.base_url}/transmission/rpc"

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _rpc(self, method: str, arguments: dict | None = None, timeout: float = 5.0) -> dict:
        body = {"method": method}
        if arguments is not None:
            body["arguments"] = arguments
        payload = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        for _ in range(2):
            if self._sid:
                headers["X-Transmission-Session-Id"] = self._sid
            req = urllib.request.Request(self.rpc_url, data=payload, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 409:
                    self._sid = e.headers.get("X-Transmission-Session-Id", "")
                    continue
                raise
        return {}

    def ensure_started(self, default_download_dir: str = "", settings: dict | None = None) -> str:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self.base_url
            daemon = find_daemon()
            if not daemon:
                raise RuntimeError("Motorul BitTorrent integrat (transmission-daemon) nu a fost găsit.")
            self.port = _pick_free_port(19091)
            self._sid = ""
            cfg_dir = os.path.join(config.DATA_DIR, "transmission")
            os.makedirs(cfg_dir, exist_ok=True)
            dl_dir = _default_download_dir(default_download_dir, settings)
            _patch_transmission_settings(cfg_dir, dl_dir)

            cmd = [
                daemon,
                "--foreground",
                "--config-dir", cfg_dir,
                "--port", str(self.port),
                "--rpc-bind-address", "127.0.0.1",
                "--allowed", "127.0.0.1,::1",
                "--no-auth",
                "--download-dir", dl_dir,
                "--logfile", os.path.join(cfg_dir, "transmission.log"),
            ]
            env = dict(os.environ)
            ca_bundle = _export_ca_bundle(cfg_dir)
            if ca_bundle:
                env["CURL_CA_BUNDLE"] = ca_bundle
                env["SSL_CERT_FILE"] = ca_bundle
            log.info("Starting built-in Transmission daemon on 127.0.0.1:%s (dir=%s, ca=%s)", self.port, dl_dir, bool(ca_bundle))
            proc = subprocess.Popen(
                cmd,
                cwd=os.path.dirname(daemon),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
            self._proc = proc

        # Wait for RPC endpoint to become ready (use local `proc` ref to avoid race with stop())
        deadline = time.time() + 8.0
        ready = False
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Built-in Transmission daemon exited early (code {proc.returncode}).")
            try:
                self._rpc("session-get", {"fields": ["version"]}, timeout=1.5)
                ready = True
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.25)
        if not ready:
            self.stop()
            raise RuntimeError("Built-in Transmission daemon did not respond on local RPC.")

        # Reinforce live RPC session settings (128MB cache, TCP-only, 200 peers/torrent, no stale caps)
        try:
            self._rpc("session-set", {
                "alt-speed-enabled": False,
                "alt-speed-down": 2000,
                "alt-speed-up": 250,
                "alt-speed-time-enabled": False,
                "speed-limit-down-enabled": False,
                "speed-limit-up-enabled": False,
                "port-forwarding-enabled": True,
                "utp-enabled": False,
                "cache-size-mb": 128,
                "encryption": "tolerated",
                "peer-limit-global": 600,
                "peer-limit-per-torrent": 200,
                "download-queue-enabled": False,
                "download-queue-size": 10,
            }, timeout=3.0)
        except Exception:  # noqa: BLE001
            pass
        return self.base_url

    def _boost_torrent(self, info: dict) -> None:
        tid = info.get("id")
        if tid is None:
            return
        try:
            self._rpc("torrent-set", {
                "ids": [tid],
                "peer-limit": 200,
                "bandwidthPriority": 1,  # High priority
                "honorsSessionLimits": True,
            }, timeout=3.0)
            self._rpc("torrent-reannounce", {"ids": [tid]}, timeout=3.0)
        except Exception:  # noqa: BLE001
            pass

    def add_torrent_file(self, torrent_path: str, save_dir: str = "", settings: dict | None = None) -> dict:
        torrent_path = os.path.abspath(torrent_path)
        if not os.path.isfile(torrent_path):
            raise FileNotFoundError(f"Torrent file not found: {torrent_path}")
        target_dir = _default_download_dir(save_dir, settings)
        self.ensure_started(target_dir, settings)
        with open(torrent_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        resp = self._rpc("torrent-add", {
            "metainfo": b64,
            "download-dir": target_dir,
            "paused": False,
            "peer-limit": 200,
        }, timeout=10.0)
        if resp.get("result") != "success":
            raise RuntimeError(f"Transmission error: {resp.get('result') or 'unknown'}")
        args = resp.get("arguments") or {}
        info = args.get("torrent-added") or args.get("torrent-duplicate") or {}
        self._boost_torrent(info)
        log.info("Added torrent to built-in engine: %s -> %s", info.get("name", os.path.basename(torrent_path)), target_dir)
        return info

    def add_magnet(self, magnet_url: str, save_dir: str = "", settings: dict | None = None) -> dict:
        magnet_url = (magnet_url or "").strip()
        if not magnet_url.lower().startswith("magnet:?"):
            raise ValueError("Invalid magnet URI.")
        target_dir = _default_download_dir(save_dir, settings)
        self.ensure_started(target_dir, settings)
        resp = self._rpc("torrent-add", {
            "filename": magnet_url,
            "download-dir": target_dir,
            "paused": False,
            "peer-limit": 200,
        }, timeout=10.0)
        if resp.get("result") != "success":
            raise RuntimeError(f"Transmission error: {resp.get('result') or 'unknown'}")
        args = resp.get("arguments") or {}
        info = args.get("torrent-added") or args.get("torrent-duplicate") or {}
        self._boost_torrent(info)
        return info

    def stop(self):
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            log.info("Stopping built-in Transmission daemon")
            try:
                proc.terminate()
                proc.wait(timeout=4.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass


_ENGINE = TransmissionEngine()


def get_engine() -> TransmissionEngine:
    return _ENGINE
