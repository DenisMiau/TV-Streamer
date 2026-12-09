"""Synchronized VLC controller (127.0.0.1 HTTP interface) for Watch Party (TV + PC Discord Share Screen)."""
import base64
import logging
import os
import secrets
import shutil
import socket
import subprocess
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)


def _find_vlc_in_registry() -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg
    except ImportError:
        return ""
    # 1. VideoLAN\VLC InstallDir
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in (r"SOFTWARE\VideoLAN\VLC", r"SOFTWARE\WOW6432Node\VideoLAN\VLC"):
            try:
                with winreg.OpenKey(root, sub) as k:
                    for val_name in ("", "InstallDir"):
                        try:
                            val, _ = winreg.QueryValueEx(k, val_name)
                            if isinstance(val, str) and val:
                                p = val if val.lower().endswith(".exe") else os.path.join(val, "vlc.exe")
                                if os.path.isfile(p):
                                    return p
                        except OSError:
                            continue
            except OSError:
                continue
    # 2. App Paths & file association command
    for root, sub in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\vlc.exe"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\vlc.exe"),
        (winreg.HKEY_CLASSES_ROOT, r"Applications\vlc.exe\shell\open\command"),
    ):
        try:
            with winreg.OpenKey(root, sub) as k:
                val, _ = winreg.QueryValueEx(k, "")
                if isinstance(val, str) and val:
                    cleaned = val.strip()
                    if cleaned.startswith('"'):
                        cleaned = cleaned.split('"', 2)[1]
                    else:
                        cleaned = cleaned.split()[0]
                    if os.path.isfile(cleaned):
                        return cleaned
        except OSError:
            continue
    return ""


def find_vlc(custom_path: str = "") -> str:
    """Locate vlc.exe via custom path, PATH, standard folders, or Windows Registry."""
    if custom_path and os.path.isfile(custom_path):
        return custom_path
    vlc = shutil.which("vlc")
    if vlc:
        return vlc
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or ""
        for cand in (
            r"C:\Program Files\VideoLAN\VLC\vlc.exe",
            r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
            os.path.join(local_app, "Programs", "VideoLAN", "VLC", "vlc.exe") if local_app else "",
            r"D:\Program Files\VideoLAN\VLC\vlc.exe",
            r"D:\VLC\vlc.exe",
        ):
            if cand and os.path.isfile(cand):
                return cand
        reg_vlc = _find_vlc_in_registry()
        if reg_vlc:
            return reg_vlc
    return ""


def _pick_free_port(start: int = 8089) -> int:
    for p in (start, start + 1, start + 2, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", p))
                return s.getsockname()[1]
        except OSError:
            continue
    return 8089


class VlcSyncController:
    """Launch VLC with a loopback-only HTTP remote interface so TV Play/Pause/Seek/Stop stay synced."""

    def __init__(self):
        self.proc = None
        self.port = 0
        self.password = ""

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def build_command(
        self,
        vlc_exe: str,
        video_path: str,
        start_seconds: int = 0,
        ext_srt: str = "",
        sub_track_idx: int | None = None,
        pref_lang: str = "",
    ) -> list[str]:
        norm_path = os.path.normpath(os.path.abspath(video_path))
        cmd = [
            vlc_exe,
            "--no-one-instance",
            "--extraintf=http",
            "--http-host=127.0.0.1",
            f"--http-port={self.port}",
            f"--http-password={self.password}",
        ]
        if start_seconds and int(start_seconds) > 0:
            cmd.append(f"--start-time={int(start_seconds)}")
        if ext_srt and os.path.isfile(ext_srt):
            cmd.append(f"--sub-file={os.path.normpath(os.path.abspath(ext_srt))}")
        elif sub_track_idx is not None:
            cmd.append(f"--sub-track={int(sub_track_idx)}")
        elif pref_lang:
            hint = "ro,rum,ron" if pref_lang in ("rum", "ron", "ro") else pref_lang
            cmd.append(f"--sub-language={hint}")
        cmd.append(norm_path)
        return cmd

    def launch(
        self,
        video_path: str,
        start_seconds: int = 0,
        ext_srt: str = "",
        sub_track_idx: int | None = None,
        pref_lang: str = "",
        vlc_path: str = "",
    ) -> bool:
        vlc_exe = find_vlc(vlc_path)
        if not vlc_exe or not video_path or not os.path.isfile(video_path):
            return False
        self.close()
        self.port = _pick_free_port(8089)
        self.password = secrets.token_hex(12)
        cmd = self.build_command(
            vlc_exe, video_path,
            start_seconds=start_seconds,
            ext_srt=ext_srt,
            sub_track_idx=sub_track_idx,
            pref_lang=pref_lang,
        )
        self.proc = subprocess.Popen(cmd, close_fds=True)
        return True

    def _send(self, command: str | None = None, val: str | None = None) -> str:
        if not self.is_running() or not self.port:
            return ""
        qs = {}
        if command:
            qs["command"] = command
        if val is not None:
            qs["val"] = str(val)
        query = f"?{urllib.parse.urlencode(qs)}" if qs else ""
        url = f"http://127.0.0.1:{self.port}/requests/status.xml{query}"
        token = base64.b64encode(f":{self.password}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(url, headers={"Authorization": f"Basic {token}"})
        try:
            with urllib.request.urlopen(req, timeout=1.5) as r:
                return r.read(4096).decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            log.debug("VLC sync command %s failed: %s", command, e)
            return ""

    def get_time(self) -> int | None:
        xml_txt = self._send()
        if not xml_txt:
            return None
        import re
        m = re.search(r"<time>(-?\d+)</time>", xml_txt)
        return int(m.group(1)) if m else None

    def sync_if_drifted(self, tv_seconds: int, max_drift: int = 2) -> bool:
        """If VLC playback time differs from TV by >= max_drift seconds, seek VLC to tv_seconds."""
        if not self.is_running() or tv_seconds < 1:
            return False
        vlc_t = self.get_time()
        if vlc_t is None:
            return False
        if abs(vlc_t - int(tv_seconds)) >= max_drift:
            self.seek(int(tv_seconds))
            return True
        return False

    def pause(self):
        self._send("pl_forcepause")

    def play(self):
        self._send("pl_forceresume")

    def seek(self, seconds: int):
        self._send("seek", max(0, int(seconds)))

    def stop(self):
        self._send("pl_stop")

    def close(self):
        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    self._send("pl_stop")
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self.proc.terminate()
                except OSError:
                    pass
            self.proc = None
