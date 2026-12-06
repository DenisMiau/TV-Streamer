"""Manage optional 'Start with Windows' registry entry (HKCU Run, no admin required)."""
import os
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "TVStreamer"


def _startup_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    proj_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pyw):
        pyw = sys.executable
    # Use a small launcher script or pythonw with working dir via cmd? Better: pythonw -c with chdir
    # Actually pythonw can run a file directly without needing cwd!
    launcher = os.path.join(proj_root, "run_minimized.pyw")
    if not os.path.isfile(launcher):
        with open(launcher, "w", encoding="utf-8") as f:
            f.write(
                "import os, sys\n"
                f"os.chdir({proj_root!r})\n"
                f"sys.path.insert(0, {proj_root!r})\n"
                "sys.argv.append('--minimized')\n"
                "from app.main import main\n"
                "main()\n"
            )
    return f'"{pyw}" "{launcher}"'


def is_enabled():
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, VALUE_NAME)
            return bool(val)
    except OSError:
        return False


def set_enabled(enable: bool):
    if sys.platform != "win32":
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enable:
            winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, _startup_command())
        else:
            try:
                winreg.DeleteValue(k, VALUE_NAME)
            except FileNotFoundError:
                pass
