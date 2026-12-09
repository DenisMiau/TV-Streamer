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


def find_vlc() -> str:
    """Locate vlc.exe on Windows or vlc on PATH."""
    vlc = shutil.which("vlc")
    if vlc:
        return vlc
    if os.name == "nt":
        for cand in (
            r"C:\Program Files\VideoLAN\VLC\vlc.exe",
            r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
        ):
            if os.path.isfile(cand):
                return cand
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
    ) -> bool:
        vlc_exe = find_vlc()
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

    def _send(self, command: str, val: str | None = None):
        if not self.is_running() or not self.port:
            return
        qs = {"command": command}
        if val is not None:
            qs["val"] = str(val)
        url = f"http://127.0.0.1:{self.port}/requests/status.xml?{urllib.parse.urlencode(qs)}"
        token = base64.b64encode(f":{self.password}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(url, headers={"Authorization": f"Basic {token}"})
        try:
            with urllib.request.urlopen(req, timeout=1.5) as r:
                r.read(256)
        except Exception as e:  # noqa: BLE001
            log.debug("VLC sync command %s failed: %s", command, e)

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
