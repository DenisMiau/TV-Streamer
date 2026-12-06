"""Prevent Windows from entering Sleep while streaming, and trigger Sleep/Shutdown on Sleep Timer."""
import ctypes
import logging
import subprocess
import sys
import threading
import time

log = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def turn_off_screen(delay_ms: int = 400):
    """Turn off the PC monitor(s) without sleeping the PC; moving the mouse wakes the screen."""
    if sys.platform != "win32":
        return

    def _do():
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
        try:
            ctypes.windll.user32.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)
        except Exception as e:  # noqa: BLE001
            log.warning("Could not turn off monitor: %s", e)

    threading.Thread(target=_do, daemon=True).start()


def set_keep_awake(active: bool):
    """Keep the system awake (allowing the display to sleep) while streaming."""
    if sys.platform != "win32":
        return
    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if active else ES_CONTINUOUS
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:  # noqa: BLE001
        pass


def sleep_pc():
    """Put the Windows PC to sleep."""
    set_keep_awake(False)
    if sys.platform == "win32":
        try:
            ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
        except Exception as e:  # noqa: BLE001
            log.warning("Could not put PC to sleep: %s", e)


def shutdown_pc():
    """Shut down the Windows PC cleanly (10-second grace period)."""
    set_keep_awake(False)
    if sys.platform == "win32":
        try:
            subprocess.Popen(["shutdown", "/s", "/t", "10"], creationflags=_NO_WINDOW)
        except Exception as e:  # noqa: BLE001
            log.warning("Could not schedule PC shutdown: %s", e)
