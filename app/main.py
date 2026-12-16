"""Entry point: python -m app.main"""
import faulthandler
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import threading

# Ensure HTTPS/TLS works reliably on older Windows 10 machines (prevents SSL: CERTIFICATE_VERIFY_FAILED)
if not os.path.isfile(os.environ.get("SSL_CERT_FILE") or ""):
    try:
        import certifi
        _ca = certifi.where()
        if _ca and os.path.isfile(_ca):
            os.environ["SSL_CERT_FILE"] = _ca
    except Exception:  # noqa: BLE001
        pass

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QSlider

from . import config, themes
from .ui.bug_report_dialog import FAULTHANDLER_FILE, record_crash
from .ui.main_window import MainWindow

_FAULT_FH = None


def _install_crash_hooks():
    global _FAULT_FH
    log = logging.getLogger("crash")
    orig_sys_hook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            orig_sys_hook(exc_type, exc_value, exc_tb)
            return
        log.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))
        record_crash(exc_type, exc_value, exc_tb, thread_name="MainThread")
        orig_sys_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_hook

    if hasattr(threading, "excepthook"):
        orig_thr_hook = threading.excepthook

        def _thr_hook(args):
            if issubclass(args.exc_type, SystemExit):
                return
            tname = getattr(args.thread, "name", "BackgroundThread")
            log.critical("Unhandled thread exception (%s)", tname, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
            record_crash(args.exc_type, args.exc_value, args.exc_traceback, thread_name=tname)
            orig_thr_hook(args)

        threading.excepthook = _thr_hook

    try:
        # Preserve any previous non-empty native crash file until MainWindow reads it
        if not (os.path.isfile(FAULTHANDLER_FILE) and os.path.getsize(FAULTHANDLER_FILE) > 0):
            _FAULT_FH = open(FAULTHANDLER_FILE, "w", encoding="utf-8")
            faulthandler.enable(file=_FAULT_FH, all_threads=False)
    except OSError:
        pass


class _NoWheelChangeFilter(QObject):
    """Prevent accidental mouse-wheel value changes on ComboBox / SpinBox / Slider app-wide."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and isinstance(obj, (QComboBox, QAbstractSpinBox, QSlider)):
            parent = obj.parentWidget()
            if parent is not None:
                QApplication.sendEvent(parent, event)
            return True
        return False


def main():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            RotatingFileHandler(
                os.path.join(config.DATA_DIR, "tvstreamer.log"),
                maxBytes=2 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            ),
            logging.StreamHandler(),
        ],
    )
    _install_crash_hooks()
    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    _wheel_filter = _NoWheelChangeFilter(app)
    app.installEventFilter(_wheel_filter)
    app.setStyle("Fusion")
    saved = config.load_settings()
    themes.apply_theme(app, saved.get("ui_theme", "default"))

    win = MainWindow()
    if "--minimized" in sys.argv:
        win.hide()
    else:
        if getattr(win, "_start_maximized", True):
            win.showMaximized()
            sw_flag = 3  # SW_SHOWMAXIMIZED
        else:
            win.show()
            sw_flag = 5  # SW_SHOW
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.ShowWindow(int(win.winId()), sw_flag)
        win.raise_()
        win.activateWindow()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
