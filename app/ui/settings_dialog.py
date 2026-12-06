"""Clean modal Settings dialog for TV Streamer."""
import io
import json
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .. import autostart, config, dlna, i18n, themes
from ..languages import PREFERRED_CHOICES
from ..version import APP_VERSION


def make_qr_pixmap(url: str, scale: int = 5) -> QPixmap:
    """Render a crisp QR code QPixmap for url using segno."""
    try:
        import segno
        buf = io.BytesIO()
        segno.make(url).save(buf, kind="png", scale=scale, border=2, dark="#16191e", light="#ffffff")
        pm = QPixmap()
        pm.loadFromData(buf.getvalue(), "PNG")
        return pm
    except Exception:  # noqa: BLE001
        return QPixmap()


class QRDialog(QDialog):
    def __init__(self, url: str, lang: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr(lang, "qr_title"))
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        lay.setSpacing(10)
        lbl = QLabel(i18n.tr(lang, "qr_hint"))
        lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(lbl)
        qr_lbl = QLabel()
        qr_lbl.setAlignment(Qt.AlignCenter)
        qr_lbl.setStyleSheet("background: #ffffff; border-radius: 14px; padding: 10px;")
        pm = make_qr_pixmap(url, scale=6)
        if not pm.isNull():
            qr_lbl.setPixmap(pm)
        lay.addWidget(qr_lbl)
        url_lbl = QLabel(url)
        url_lbl.setAlignment(Qt.AlignCenter)
        url_lbl.setStyleSheet("color: #60a5fa; font-weight: 700;")
        url_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(url_lbl)
        ok = QPushButton("OK")
        ok.clicked.connect(self.accept)
        lay.addWidget(ok)


class SettingsDialog(QDialog):
    def __init__(self, settings, lang, web_url="", on_check_updates=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.lang = lang
        self._on_check_updates = on_check_updates
        self._imported_extra = {}
        t = lambda k, **kw: i18n.tr(self.lang, k, **kw)
        self.setWindowTitle(t("settings_title"))
        self.setMinimumWidth(560)
        sz = (settings.get("dialog_sizes") or {}).get("settings")
        if isinstance(sz, list) and len(sz) == 2 and sz[0] >= 480 and sz[1] >= 400:
            self.resize(int(sz[0]), int(sz[1]))
        else:
            self.resize(680, 760)
        self.finished.connect(self._save_size)

        outer = QVBoxLayout(self)
        outer.setSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(4, 4, 8, 4)
        root.setSpacing(12)
        form = QFormLayout()
        form.setSpacing(10)

        self.lang_combo = QComboBox()
        for code, name in i18n.UI_LANGUAGES:
            self.lang_combo.addItem(name, code)
        self.lang_combo.setCurrentIndex(max(0, self.lang_combo.findData(lang)))
        form.addRow(t("ui_lang"), self.lang_combo)

        self._orig_theme = settings.get("ui_theme", "default")
        self.theme_combo = QComboBox()
        for tid in themes.THEME_ORDER:
            self.theme_combo.addItem(t(themes.THEMES[tid]["i18n"]), tid)
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(self._orig_theme)))
        self.theme_combo.currentIndexChanged.connect(self._preview_theme)
        form.addRow(t("settings_theme"), self.theme_combo)

        self.pref_combo = QComboBox()
        for code, name in PREFERRED_CHOICES:
            self.pref_combo.addItem(t("pref_none") if code == "" else name, code)
        self.pref_combo.setCurrentIndex(max(0, self.pref_combo.findData(settings.get("preferred_subtitle", "rum"))))
        form.addRow(t("pref_sub"), self.pref_combo)

        self.tmdb_edit = QLineEdit(settings.get("tmdb_api_key", ""))
        self.tmdb_edit.setPlaceholderText(t("ph_tmdb_key"))
        form.addRow(t("settings_tmdb_label"), self.tmdb_edit)

        self.os_edit = QLineEdit(settings.get("opensubtitles_api_key", ""))
        self.os_edit.setPlaceholderText(t("ph_os_key"))
        form.addRow(t("settings_os_label"), self.os_edit)

        self.fl_user_edit = QLineEdit(settings.get("fl_user", ""))
        self.fl_user_edit.setPlaceholderText(t("ph_fl_user"))
        form.addRow(t("settings_fl_user"), self.fl_user_edit)

        self.fl_passkey_edit = QLineEdit(settings.get("fl_passkey", ""))
        self.fl_passkey_edit.setEchoMode(QLineEdit.Password)
        self.fl_passkey_edit.setPlaceholderText(t("ph_fl_passkey"))
        form.addRow(t("settings_fl_passkey"), self.fl_passkey_edit)

        dl_row_w = QWidget()
        dl_row = QHBoxLayout(dl_row_w)
        dl_row.setContentsMargins(0, 0, 0, 0)
        self.bt_dl_dir_edit = QLineEdit(settings.get("bt_download_dir", ""))
        self.bt_dl_dir_edit.setPlaceholderText(t("ph_bt_dl_dir"))
        bt_dl_browse = QPushButton(t("browse"))
        bt_dl_browse.clicked.connect(lambda: self._browse_dir(self.bt_dl_dir_edit, "settings_bt_movies_dir"))
        dl_row.addWidget(self.bt_dl_dir_edit, 1)
        dl_row.addWidget(bt_dl_browse)
        form.addRow(t("settings_bt_movies_dir"), dl_row_w)

        ser_row_w = QWidget()
        ser_row = QHBoxLayout(ser_row_w)
        ser_row.setContentsMargins(0, 0, 0, 0)
        self.bt_ser_dir_edit = QLineEdit(settings.get("bt_series_dir", ""))
        self.bt_ser_dir_edit.setPlaceholderText(t("ph_bt_series_dir"))
        bt_ser_browse = QPushButton(t("browse"))
        bt_ser_browse.clicked.connect(lambda: self._browse_dir(self.bt_ser_dir_edit, "settings_bt_series_dir"))
        ser_row.addWidget(self.bt_ser_dir_edit, 1)
        ser_row.addWidget(bt_ser_browse)
        form.addRow(t("settings_bt_series_dir"), ser_row_w)

        self.auto_del_combo = QComboBox()
        self.auto_del_combo.addItem(t("auto_del_off"), 0)
        for days in (3, 7, 14, 30):
            self.auto_del_combo.addItem(t("auto_del_days", n=days), days)
        self.auto_del_combo.setCurrentIndex(
            max(0, self.auto_del_combo.findData(int(settings.get("auto_delete_watched_days", 0))))
        )
        form.addRow(t("settings_auto_delete"), self.auto_del_combo)
        root.addLayout(form)

        self.embed_subs_check = QCheckBox(t("settings_embed_subs"))
        self.embed_subs_check.setChecked(bool(settings.get("embed_subtitles", False)))
        root.addWidget(self.embed_subs_check)

        self.start_win_check = QCheckBox(t("settings_start_win"))
        self.start_win_check.setChecked(autostart.is_enabled() if sys.platform == "win32" else False)
        self.start_win_check.setVisible(sys.platform == "win32")
        root.addWidget(self.start_win_check)

        self.min_tray_check = QCheckBox(t("settings_minimize_tray"))
        self.min_tray_check.setChecked(bool(settings.get("minimize_to_tray", False)))
        root.addWidget(self.min_tray_check)

        self.web_check = QCheckBox(t("settings_web_remote"))
        self.web_check.setChecked(bool(settings.get("web_remote_enabled", False)))
        root.addWidget(self.web_check)

        port = settings.get("web_remote_port", 8780)
        preview_url = web_url or f"http://{dlna.local_ip_towards()}:{port}/"
        hint = "" if web_url else t("web_save_hint")
        self.web_url_label = QLabel(t("settings_web_url", url=preview_url) + hint)
        self.web_url_label.setStyleSheet("color: #6ab0ff; font-size: 9pt;")
        self.web_url_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.web_url_label.setVisible(self.web_check.isChecked())
        root.addWidget(self.web_url_label)

        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        pm = make_qr_pixmap(preview_url, scale=4)
        if not pm.isNull():
            self.qr_label.setPixmap(pm)
        self.qr_label.setVisible(self.web_check.isChecked() and not pm.isNull())
        self.web_check.toggled.connect(lambda c: (self.web_url_label.setVisible(c), self.qr_label.setVisible(c and not pm.isNull())))
        root.addWidget(self.qr_label)

        cache_row = QHBoxLayout()
        self.clear_btn = QPushButton(t("clear_cache"))
        self.clear_btn.clicked.connect(self._clear_cache)
        self.export_btn = QPushButton(t("export_settings"))
        self.export_btn.clicked.connect(self._export_settings)
        self.import_btn = QPushButton(t("import_settings"))
        self.import_btn.clicked.connect(self._import_settings)
        self.cache_status = QLabel("")
        self.cache_status.setStyleSheet("color: #9aa4b2;")
        cache_row.addWidget(self.clear_btn)
        cache_row.addWidget(self.export_btn)
        cache_row.addWidget(self.import_btn)
        cache_row.addWidget(self.cache_status, 1)
        root.addLayout(cache_row)

        ver_row = QHBoxLayout()
        ver_lbl = QLabel(t("settings_version", ver=APP_VERSION))
        ver_lbl.setStyleSheet("color: #9aa4b2; font-size: 9pt;")
        ver_row.addWidget(ver_lbl)
        if self._on_check_updates:
            upd_btn = QPushButton(t("check_updates_btn"))
            upd_btn.clicked.connect(self._trigger_update_check)
            ver_row.addWidget(upd_btn)
        ver_row.addStretch()
        root.addLayout(ver_row)
        root.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton(t("cancel"))
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton(t("save"))
        save_btn.setObjectName("playButton")
        save_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        outer.addLayout(btns)

    def _preview_theme(self):
        app = QApplication.instance()
        if app is not None:
            themes.apply_theme(app, self.theme_combo.currentData() or "default")

    def reject(self):
        app = QApplication.instance()
        if app is not None and (self.theme_combo.currentData() or "default") != self._orig_theme:
            themes.apply_theme(app, self._orig_theme)
        super().reject()

    def _save_size(self):
        if self.width() >= 480 and self.height() >= 400:
            self.settings.setdefault("dialog_sizes", {})["settings"] = [self.width(), self.height()]
            try:
                config.save_settings(self.settings)
            except OSError:
                pass

    def _browse_dir(self, target_edit, title_key):
        start = target_edit.text().strip() or ""
        folder = QFileDialog.getExistingDirectory(self, i18n.tr(self.lang, title_key), start)
        if folder:
            target_edit.setText(folder)

    def _export_settings(self):
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr(self.lang, "export_settings"), "tvstreamer_backup.json", "JSON (*.json)"
        )
        if not path:
            return
        try:
            merged = dict(self.settings)
            merged.update(self.values())
            with open(path, "w", encoding="utf-8") as f:
                json.dump(merged, f, indent=2, ensure_ascii=False)
            self.cache_status.setText(i18n.tr(self.lang, "export_done", path=path))
        except OSError as e:
            self.cache_status.setText(i18n.tr(self.lang, "import_failed", msg=e))

    def _import_settings(self):
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr(self.lang, "import_settings"), "", "JSON (*.json)"
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("Invalid JSON format")
            # Keep non-widget keys staged until the user clicks Save (Cancel won't mutate live settings)
            self._imported_extra = {k: v for k, v in data.items() if k in config.DEFAULTS}
            self.lang_combo.setCurrentIndex(max(0, self.lang_combo.findData(data.get("ui_language", self.lang))))
            self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(data.get("ui_theme", "default"))))
            self.pref_combo.setCurrentIndex(max(0, self.pref_combo.findData(data.get("preferred_subtitle", "rum"))))
            self.tmdb_edit.setText(str(data.get("tmdb_api_key", "")))
            self.os_edit.setText(str(data.get("opensubtitles_api_key", "")))
            self.fl_user_edit.setText(str(data.get("fl_user", "")))
            self.fl_passkey_edit.setText(str(data.get("fl_passkey", "")))
            self.bt_dl_dir_edit.setText(str(data.get("bt_download_dir", "")))
            self.bt_ser_dir_edit.setText(str(data.get("bt_series_dir", "")))
            self.auto_del_combo.setCurrentIndex(max(0, self.auto_del_combo.findData(int(data.get("auto_delete_watched_days", 0)))))
            self.embed_subs_check.setChecked(bool(data.get("embed_subtitles", False)))
            self.min_tray_check.setChecked(bool(data.get("minimize_to_tray", False)))
            self.web_check.setChecked(bool(data.get("web_remote_enabled", False)))
            self.cache_status.setText(i18n.tr(self.lang, "import_done"))
        except Exception as e:  # noqa: BLE001
            self.cache_status.setText(i18n.tr(self.lang, "import_failed", msg=e))

    def _trigger_update_check(self):
        if self._on_check_updates:
            self._on_check_updates()

    def _clear_cache(self):
        n, freed = config.clear_cache(self.settings.get("folders", []))
        self.cache_status.setText(
            i18n.tr(self.lang, "status_cache_cleared", n=n, mb=freed / (1024 * 1024))
        )

    def values(self):
        out = dict(self._imported_extra)
        out.update({
            "ui_language": self.lang_combo.currentData() or "en",
            "ui_theme": self.theme_combo.currentData() or "default",
            "preferred_subtitle": self.pref_combo.currentData(),
            "tmdb_api_key": self.tmdb_edit.text().strip(),
            "opensubtitles_api_key": self.os_edit.text().strip(),
            "fl_user": self.fl_user_edit.text().strip(),
            "fl_passkey": self.fl_passkey_edit.text().strip(),
            "bt_download_dir": self.bt_dl_dir_edit.text().strip(),
            "bt_series_dir": self.bt_ser_dir_edit.text().strip(),
            "auto_delete_watched_days": int(self.auto_del_combo.currentData() or 0),
            "embed_subtitles": self.embed_subs_check.isChecked(),
            "start_with_windows": self.start_win_check.isChecked(),
            "minimize_to_tray": self.min_tray_check.isChecked(),
            "web_remote_enabled": self.web_check.isChecked(),
        })
        return out
