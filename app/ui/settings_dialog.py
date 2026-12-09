"""Clean modal Settings dialog for TV Streamer."""
import io
import json
import sys
import urllib.parse
import webbrowser

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .. import autostart, config, dlna, i18n, themes
from ..languages import PREFERRED_CHOICES
from ..version import APP_VERSION, CONTACT_EMAIL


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
    def __init__(self, settings, lang, web_url="", on_check_updates=None, on_quick_setup=None, on_quick_tour=None, on_bug_report=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.lang = lang
        self._on_check_updates = on_check_updates
        self._on_quick_setup = on_quick_setup
        self._on_quick_tour = on_quick_tour
        self._on_bug_report = on_bug_report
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

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget(scroll)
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

        self._form = form
        self.meta_prov_combo = QComboBox()
        self.meta_prov_combo.addItem(t("meta_prov_tmdb"), "tmdb")
        self.meta_prov_combo.addItem(t("meta_prov_omdb"), "omdb")
        self.meta_prov_combo.addItem(t("meta_prov_cinemeta"), "cinemeta")
        self.meta_prov_combo.setCurrentIndex(max(0, self.meta_prov_combo.findData(settings.get("metadata_provider", "tmdb"))))
        self.meta_prov_combo.currentIndexChanged.connect(self._sync_provider_fields)
        form.addRow(t("settings_meta_provider"), self.meta_prov_combo)

        self.tmdb_edit = QLineEdit(settings.get("tmdb_api_key", ""))
        self.tmdb_edit.setPlaceholderText(t("ph_tmdb_key"))
        form.addRow(t("settings_tmdb_label"), self.tmdb_edit)

        self.omdb_edit = QLineEdit(settings.get("omdb_api_key", ""))
        self.omdb_edit.setPlaceholderText(t("ph_omdb_key"))
        form.addRow(t("settings_omdb_label"), self.omdb_edit)

        self.sub_prov_combo = QComboBox()
        self.sub_prov_combo.addItem(t("sub_prov_os"), "opensubtitles")
        self.sub_prov_combo.addItem(t("sub_prov_subdl"), "subdl")
        self.sub_prov_combo.setCurrentIndex(max(0, self.sub_prov_combo.findData(settings.get("subtitle_provider", "opensubtitles"))))
        self.sub_prov_combo.currentIndexChanged.connect(self._sync_provider_fields)
        form.addRow(t("settings_sub_provider"), self.sub_prov_combo)

        self.os_edit = QLineEdit(settings.get("opensubtitles_api_key", ""))
        self.os_edit.setPlaceholderText(t("ph_os_key"))
        form.addRow(t("settings_os_label"), self.os_edit)

        self.subdl_edit = QLineEdit(settings.get("subdl_api_key", ""))
        self.subdl_edit.setPlaceholderText(t("ph_subdl_key"))
        form.addRow(t("settings_subdl_label"), self.subdl_edit)

        self.tor_prov_combo = QComboBox()
        self.tor_prov_combo.addItem(t("tor_prov_fl"), "filelist")
        self.tor_prov_combo.addItem(t("tor_prov_speedapp"), "speedapp")
        self.tor_prov_combo.addItem(t("tor_prov_1337x"), "1337x")
        self.tor_prov_combo.addItem(t("tor_prov_torznab"), "torznab")
        self.tor_prov_combo.addItem(t("tor_prov_yts"), "yts")
        self.tor_prov_combo.setCurrentIndex(max(0, self.tor_prov_combo.findData(settings.get("torrent_provider", "filelist"))))
        self.tor_prov_combo.currentIndexChanged.connect(self._sync_provider_fields)
        form.addRow(t("settings_torrent_provider"), self.tor_prov_combo)

        self.fl_user_edit = QLineEdit(settings.get("fl_user", ""))
        self.fl_user_edit.setPlaceholderText(t("ph_fl_user"))
        form.addRow(t("settings_fl_user"), self.fl_user_edit)

        self.fl_passkey_edit = QLineEdit(settings.get("fl_passkey", ""))
        self.fl_passkey_edit.setEchoMode(QLineEdit.Password)
        self.fl_passkey_edit.setPlaceholderText(t("ph_fl_passkey"))
        form.addRow(t("settings_fl_passkey"), self.fl_passkey_edit)

        self.speedapp_token_edit = QLineEdit(settings.get("speedapp_token", ""))
        self.speedapp_token_edit.setEchoMode(QLineEdit.Password)
        self.speedapp_token_edit.setPlaceholderText(t("ph_speedapp_token"))
        form.addRow(t("settings_speedapp_token"), self.speedapp_token_edit)

        self.torznab_url_edit = QLineEdit(settings.get("torznab_url", ""))
        self.torznab_url_edit.setPlaceholderText(t("ph_torznab_url"))
        form.addRow(t("settings_torznab_url"), self.torznab_url_edit)

        self.torznab_key_edit = QLineEdit(settings.get("torznab_api_key", ""))
        self.torznab_key_edit.setEchoMode(QLineEdit.Password)
        self.torznab_key_edit.setPlaceholderText(t("ph_torznab_key"))
        form.addRow(t("settings_torznab_key"), self.torznab_key_edit)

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

        self.discord_wh_edit = QLineEdit(settings.get("discord_webhook_url", ""))
        self.discord_wh_edit.setEchoMode(QLineEdit.Password)
        self.discord_wh_edit.setPlaceholderText(t("ph_discord_wh"))
        form.addRow(t("settings_discord_wh"), self.discord_wh_edit)

        self.tg_token_edit = QLineEdit(settings.get("telegram_bot_token", ""))
        self.tg_token_edit.setEchoMode(QLineEdit.Password)
        self.tg_token_edit.setPlaceholderText(t("ph_tg_token"))
        form.addRow(t("settings_tg_token"), self.tg_token_edit)

        self.tg_chat_edit = QLineEdit(settings.get("telegram_chat_id", ""))
        self.tg_chat_edit.setPlaceholderText(t("ph_tg_chat"))
        form.addRow(t("settings_tg_chat"), self.tg_chat_edit)
        root.addLayout(form)

        embed_box = QVBoxLayout()
        embed_box.setContentsMargins(0, 0, 0, 0)
        embed_box.setSpacing(2)
        self.embed_subs_check = QCheckBox(t("settings_embed_subs"))
        self.embed_subs_check.setChecked(bool(settings.get("embed_subtitles", False)))
        self.embed_subs_check.setToolTip(t("settings_embed_subs_tip"))
        embed_box.addWidget(self.embed_subs_check)
        embed_hint = QLabel(t("settings_embed_subs_tip"))
        embed_hint.setWordWrap(True)
        embed_hint.setStyleSheet("color: #8a909e; font-size: 8.8pt; padding-left: 24px;")
        embed_box.addWidget(embed_hint)
        root.addLayout(embed_box)

        self.auto_sub_ro_check = QCheckBox(t("settings_auto_sub_ro"))
        self.auto_sub_ro_check.setChecked(bool(settings.get("auto_sub_ro", True)))
        root.addWidget(self.auto_sub_ro_check)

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

        actions_grid = QGridLayout()
        actions_grid.setHorizontalSpacing(8)
        actions_grid.setVerticalSpacing(8)
        self.clear_btn = QPushButton(t("clear_cache"))
        self.clear_btn.clicked.connect(self._clear_cache)
        self.export_btn = QPushButton(t("export_settings"))
        self.export_btn.clicked.connect(self._export_settings)
        self.import_btn = QPushButton(t("import_settings"))
        self.import_btn.clicked.connect(self._import_settings)
        actions_grid.addWidget(self.clear_btn, 0, 0)
        actions_grid.addWidget(self.export_btn, 0, 1)
        actions_grid.addWidget(self.import_btn, 0, 2)

        row2_btns = []
        if self._on_check_updates:
            upd_btn = QPushButton(t("check_updates_btn"))
            upd_btn.clicked.connect(self._trigger_update_check)
            row2_btns.append(upd_btn)
        if self._on_quick_setup:
            qs_btn = QPushButton(t("quick_setup_btn"))
            qs_btn.clicked.connect(self._trigger_quick_setup)
            row2_btns.append(qs_btn)
        if self._on_quick_tour:
            qt_btn = QPushButton(t("quick_tour_btn"))
            qt_btn.clicked.connect(self._trigger_quick_tour)
            row2_btns.append(qt_btn)
        for col, b in enumerate(row2_btns):
            actions_grid.addWidget(b, 1, col)
        for col in range(3):
            actions_grid.setColumnStretch(col, 1)
        root.addLayout(actions_grid)

        self.cache_status = QLabel("")
        self.cache_status.setStyleSheet("color: #9aa4b2; font-size: 9pt;")
        self.cache_status.setWordWrap(True)
        root.addWidget(self.cache_status)
        root.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self._sync_provider_fields()

        btns = QHBoxLayout()
        ver_lbl = QLabel(t("settings_version", ver=APP_VERSION))
        ver_lbl.setStyleSheet("color: #9aa4b2; font-size: 9pt;")
        btns.addWidget(ver_lbl)
        if self._on_bug_report:
            bug_btn = QPushButton(t("bug_report_btn"))
            bug_btn.setCursor(Qt.PointingHandCursor)
            bug_btn.clicked.connect(self._trigger_bug_report)
            btns.addWidget(bug_btn)
        contact_btn = QPushButton(t("contact_btn"))
        contact_btn.setCursor(Qt.PointingHandCursor)
        contact_btn.setToolTip(t("contact_tip", email=CONTACT_EMAIL))
        contact_btn.clicked.connect(
            lambda: webbrowser.open(f"mailto:{CONTACT_EMAIL}?subject={urllib.parse.quote(f'TV Streamer v{APP_VERSION}')}")
        )
        btns.addWidget(contact_btn)
        btns.addStretch()
        cancel_btn = QPushButton(t("cancel"))
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton(t("save"))
        save_btn.setObjectName("playButton")
        save_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        outer.addLayout(btns)

    def _sync_provider_fields(self):
        mp = self.meta_prov_combo.currentData() or "tmdb"
        self._form.setRowVisible(self.tmdb_edit, mp == "tmdb")
        self._form.setRowVisible(self.omdb_edit, mp == "omdb")

        sp = self.sub_prov_combo.currentData() or "opensubtitles"
        self._form.setRowVisible(self.os_edit, sp == "opensubtitles")
        self._form.setRowVisible(self.subdl_edit, sp == "subdl")

        tp = self.tor_prov_combo.currentData() or "filelist"
        self._form.setRowVisible(self.fl_user_edit, tp == "filelist")
        self._form.setRowVisible(self.fl_passkey_edit, tp == "filelist")
        self._form.setRowVisible(self.speedapp_token_edit, tp == "speedapp")
        self._form.setRowVisible(self.torznab_url_edit, tp == "torznab")
        self._form.setRowVisible(self.torznab_key_edit, tp == "torznab")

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
            self.meta_prov_combo.setCurrentIndex(max(0, self.meta_prov_combo.findData(data.get("metadata_provider", "tmdb"))))
            self.tmdb_edit.setText(str(data.get("tmdb_api_key", "")))
            self.omdb_edit.setText(str(data.get("omdb_api_key", "")))
            self.sub_prov_combo.setCurrentIndex(max(0, self.sub_prov_combo.findData(data.get("subtitle_provider", "opensubtitles"))))
            self.os_edit.setText(str(data.get("opensubtitles_api_key", "")))
            self.subdl_edit.setText(str(data.get("subdl_api_key", "")))
            self.tor_prov_combo.setCurrentIndex(max(0, self.tor_prov_combo.findData(data.get("torrent_provider", "filelist"))))
            self.fl_user_edit.setText(str(data.get("fl_user", "")))
            self.fl_passkey_edit.setText(str(data.get("fl_passkey", "")))
            self.speedapp_token_edit.setText(str(data.get("speedapp_token", "")))
            self.torznab_url_edit.setText(str(data.get("torznab_url", "")))
            self.torznab_key_edit.setText(str(data.get("torznab_api_key", "")))
            self._sync_provider_fields()
            self.bt_dl_dir_edit.setText(str(data.get("bt_download_dir", "")))
            self.bt_ser_dir_edit.setText(str(data.get("bt_series_dir", "")))
            self.auto_del_combo.setCurrentIndex(max(0, self.auto_del_combo.findData(int(data.get("auto_delete_watched_days", 0)))))
            self.discord_wh_edit.setText(str(data.get("discord_webhook_url", "")))
            self.tg_token_edit.setText(str(data.get("telegram_bot_token", "")))
            self.tg_chat_edit.setText(str(data.get("telegram_chat_id", "")))
            self.embed_subs_check.setChecked(bool(data.get("embed_subtitles", False)))
            self.auto_sub_ro_check.setChecked(bool(data.get("auto_sub_ro", True)))
            self.min_tray_check.setChecked(bool(data.get("minimize_to_tray", False)))
            self.web_check.setChecked(bool(data.get("web_remote_enabled", False)))
            self.cache_status.setText(i18n.tr(self.lang, "import_done"))
        except Exception as e:  # noqa: BLE001
            self.cache_status.setText(i18n.tr(self.lang, "import_failed", msg=e))

    def _trigger_update_check(self):
        if self._on_check_updates:
            self._on_check_updates()

    def _trigger_quick_setup(self):
        self.reject()
        if self._on_quick_setup:
            self._on_quick_setup()

    def _trigger_quick_tour(self):
        self.reject()
        if self._on_quick_tour:
            self._on_quick_tour()

    def _trigger_bug_report(self):
        self.reject()
        if self._on_bug_report:
            self._on_bug_report()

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
            "metadata_provider": self.meta_prov_combo.currentData() or "tmdb",
            "tmdb_api_key": self.tmdb_edit.text().strip(),
            "omdb_api_key": self.omdb_edit.text().strip(),
            "subtitle_provider": self.sub_prov_combo.currentData() or "opensubtitles",
            "opensubtitles_api_key": self.os_edit.text().strip(),
            "subdl_api_key": self.subdl_edit.text().strip(),
            "torrent_provider": self.tor_prov_combo.currentData() or "filelist",
            "fl_user": self.fl_user_edit.text().strip(),
            "fl_passkey": self.fl_passkey_edit.text().strip(),
            "speedapp_token": self.speedapp_token_edit.text().strip(),
            "torznab_url": self.torznab_url_edit.text().strip(),
            "torznab_api_key": self.torznab_key_edit.text().strip(),
            "bt_download_dir": self.bt_dl_dir_edit.text().strip(),
            "bt_series_dir": self.bt_ser_dir_edit.text().strip(),
            "auto_delete_watched_days": int(self.auto_del_combo.currentData() or 0),
            "discord_webhook_url": self.discord_wh_edit.text().strip(),
            "telegram_bot_token": self.tg_token_edit.text().strip(),
            "telegram_chat_id": self.tg_chat_edit.text().strip(),
            "embed_subtitles": self.embed_subs_check.isChecked(),
            "auto_sub_ro": self.auto_sub_ro_check.isChecked(),
            "start_with_windows": self.start_win_check.isChecked(),
            "minimize_to_tray": self.min_tray_check.isChecked(),
            "web_remote_enabled": self.web_check.isChecked(),
        })
        return out
