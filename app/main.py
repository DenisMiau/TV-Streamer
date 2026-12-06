"""Entry point: python -m app.main"""
import logging
from logging.handlers import RotatingFileHandler
import os
import sys

from PySide6.QtWidgets import QApplication

from . import config, themes
from .ui.main_window import MainWindow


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
    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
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
