"""First-run Quick Setup wizard and interactive Spotlight Quick Tour for new users."""
import os

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton, QStackedWidget,
    QVBoxLayout, QWidget,
)

from .. import i18n, themes
from . import icons


class QuickSetupDialog(QDialog):
    """4-step Obsidian-styled Quick Setup wizard for new users."""

    def __init__(
        self,
        settings: dict,
        lang: str,
        app_icon=None,
        renderers=None,
        on_scan_tvs=None,
        on_add_tv_ip=None,
        parent=None,
    ):
        super().__init__(parent)
        self._settings = dict(settings)
        self.lang = lang or settings.get("ui_language", "ro")
        self._app_icon = app_icon
        self._renderers = list(renderers or [])
        self._on_scan_tvs = on_scan_tvs
        self._on_add_tv_ip = on_add_tv_ip
        self.start_tour_after = False
        self._folders = list(settings.get("folders", []))
        self._tok = themes.theme_tokens(settings.get("ui_theme", "default"))

        self.setModal(True)
        self.resize(600, 500)
        self.setMinimumSize(540, 460)
        if app_icon is not None:
            self.setWindowIcon(app_icon)

        self._build_ui()
        self._retranslate()
        self._set_step(0)

    def t(self, key, /, **kwargs):
        return i18n.tr(self.lang, key, **kwargs)

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        tok = self._tok
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # --- Top step indicator bar
        step_bar = QHBoxLayout()
        step_bar.setSpacing(6)
        self._step_pills: list[QPushButton] = []
        for idx in range(4):
            btn = QPushButton()
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFlat(True)
            btn.clicked.connect(lambda _=False, i=idx: self._set_step(i))
            step_bar.addWidget(btn, 1)
            self._step_pills.append(btn)
        root.addLayout(step_bar)

        # --- Stacked pages inside a sleek card
        self._card = QFrame()
        self._card.setObjectName("card")
        card_lay = QVBoxLayout(self._card)
        card_lay.setContentsMargins(22, 20, 22, 20)
        card_lay.setSpacing(12)

        self.stack = QStackedWidget(self._card)
        self.stack.addWidget(self._build_step_welcome())
        self.stack.addWidget(self._build_step_folders())
        self.stack.addWidget(self._build_step_tv())
        self.stack.addWidget(self._build_step_extras())
        self._sync_tor_fields()
        card_lay.addWidget(self.stack, 1)
        root.addWidget(self._card, 1)

        # --- Footer buttons
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.skip_btn = QPushButton()
        self.skip_btn.setCursor(Qt.PointingHandCursor)
        self.skip_btn.setStyleSheet(f"color: {tok['muted']};")
        self.skip_btn.clicked.connect(self.reject)
        foot.addWidget(self.skip_btn)
        foot.addStretch()

        self.back_btn = QPushButton()
        self.back_btn.setCursor(Qt.PointingHandCursor)
        self.back_btn.clicked.connect(self._go_back)
        foot.addWidget(self.back_btn)

        self.finish_only_btn = QPushButton()
        self.finish_only_btn.setCursor(Qt.PointingHandCursor)
        self.finish_only_btn.clicked.connect(lambda: self._finish(start_tour=False))
        self.finish_only_btn.hide()
        foot.addWidget(self.finish_only_btn)

        self.next_btn = QPushButton()
        self.next_btn.setObjectName("playButton")
        self.next_btn.setCursor(Qt.PointingHandCursor)
        self.next_btn.clicked.connect(self._go_next)
        foot.addWidget(self.next_btn)
        root.addLayout(foot)

    def _make_header(self):
        h = QLabel()
        f = QFont()
        f.setPointSize(14)
        f.setBold(True)
        h.setFont(f)
        h.setWordWrap(True)
        sub = QLabel()
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {self._tok['muted']}; font-size: 9.5pt;")
        return h, sub

    def _build_step_welcome(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(14)
        if self._app_icon is not None:
            ic_lbl = QLabel()
            ic_lbl.setPixmap(self._app_icon.pixmap(48, 48))
            ic_lbl.setFixedSize(48, 48)
            top.addWidget(ic_lbl, 0, Qt.AlignTop)
        hdr_col = QVBoxLayout()
        hdr_col.setSpacing(4)
        self.w_title, self.w_sub = self._make_header()
        hdr_col.addWidget(self.w_title)
        hdr_col.addWidget(self.w_sub)
        top.addLayout(hdr_col, 1)
        lay.addLayout(top)
        lay.addSpacing(8)

        form = QFormLayout()
        form.setSpacing(10)
        self.lang_lbl = QLabel()
        self.lang_combo = QComboBox()
        self.lang_combo.addItem("Română", "ro")
        self.lang_combo.addItem("English", "en")
        lidx = self.lang_combo.findData(self.lang)
        self.lang_combo.setCurrentIndex(max(0, lidx))
        self.lang_combo.currentIndexChanged.connect(self._on_lang_changed)
        form.addRow(self.lang_lbl, self.lang_combo)

        self.sub_lbl = QLabel()
        self.sub_combo = QComboBox()
        self.sub_combo.addItem("Română", "rum")
        self.sub_combo.addItem("English", "eng")
        self.sub_combo.addItem("—", "none")
        sidx = self.sub_combo.findData(self._settings.get("preferred_subtitle", "rum"))
        self.sub_combo.setCurrentIndex(max(0, sidx))
        form.addRow(self.sub_lbl, self.sub_combo)
        lay.addLayout(form)

        lay.addSpacing(6)
        self.embed_chk = QCheckBox()
        self.embed_chk.setChecked(bool(self._settings.get("embed_subtitles", True)))
        lay.addWidget(self.embed_chk)
        self.embed_hint = QLabel()
        self.embed_hint.setWordWrap(True)
        self.embed_hint.setStyleSheet(f"color: {self._tok['muted']}; font-size: 8.8pt; padding-left: 22px;")
        lay.addWidget(self.embed_hint)
        lay.addStretch()
        return page

    def _build_step_folders(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        self.f_title, self.f_sub = self._make_header()
        lay.addWidget(self.f_title)
        lay.addWidget(self.f_sub)

        self.folder_list = QListWidget()
        self.folder_list.setMinimumHeight(120)
        lay.addWidget(self.folder_list, 1)

        fbtns = QHBoxLayout()
        fbtns.setSpacing(8)
        self.add_folder_btn = QPushButton()
        self.add_folder_btn.setCursor(Qt.PointingHandCursor)
        self.add_folder_btn.setIcon(icons.icon("folder", self._tok["text"], 15))
        self.add_folder_btn.clicked.connect(self._add_folder)
        self.rem_folder_btn = QPushButton()
        self.rem_folder_btn.setCursor(Qt.PointingHandCursor)
        self.rem_folder_btn.clicked.connect(self._remove_folder)
        fbtns.addWidget(self.add_folder_btn)
        fbtns.addWidget(self.rem_folder_btn)
        fbtns.addStretch()
        lay.addLayout(fbtns)

        self.dl_dir_lbl = QLabel()
        self.dl_dir_lbl.setStyleSheet(f"color: {self._tok['muted']}; font-size: 9pt; margin-top: 4px;")
        lay.addWidget(self.dl_dir_lbl)
        dl_row = QHBoxLayout()
        dl_row.setSpacing(6)
        self.dl_dir_edit = QLineEdit(self._settings.get("bt_download_dir", ""))
        self.dl_dir_browse = QPushButton()
        self.dl_dir_browse.setCursor(Qt.PointingHandCursor)
        self.dl_dir_browse.clicked.connect(self._browse_dl_dir)
        dl_row.addWidget(self.dl_dir_edit, 1)
        dl_row.addWidget(self.dl_dir_browse)
        lay.addLayout(dl_row)
        self._refresh_folder_list()
        return page

    def _build_step_tv(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self.tv_title, self.tv_sub = self._make_header()
        lay.addWidget(self.tv_title)
        lay.addWidget(self.tv_sub)

        self.tv_status_box = QFrame()
        self.tv_status_box.setStyleSheet(
            f"QFrame {{ background: {self._tok['input_bg']}; border: 1px solid {self._tok['input_border']}; border-radius: 10px; }}"
        )
        sb = QVBoxLayout(self.tv_status_box)
        sb.setContentsMargins(14, 12, 14, 12)
        sb.setSpacing(6)
        self.tv_status_lbl = QLabel()
        self.tv_status_lbl.setWordWrap(True)
        self.tv_status_lbl.setStyleSheet("border: none; font-weight: 600;")
        sb.addWidget(self.tv_status_lbl)
        self.tv_names_lbl = QLabel()
        self.tv_names_lbl.setWordWrap(True)
        self.tv_names_lbl.setStyleSheet(f"border: none; color: {self._tok['link']}; font-size: 9.5pt;")
        sb.addWidget(self.tv_names_lbl)
        lay.addWidget(self.tv_status_box)

        tbtns = QHBoxLayout()
        tbtns.setSpacing(8)
        self.tv_scan_btn = QPushButton()
        self.tv_scan_btn.setCursor(Qt.PointingHandCursor)
        self.tv_scan_btn.setIcon(icons.icon("refresh", self._tok["text"], 14))
        self.tv_scan_btn.clicked.connect(self._scan_tvs)
        self.tv_ip_btn = QPushButton()
        self.tv_ip_btn.setCursor(Qt.PointingHandCursor)
        self.tv_ip_btn.setIcon(icons.icon("tv", self._tok["text"], 14))
        self.tv_ip_btn.clicked.connect(self._add_tv_ip)
        tbtns.addWidget(self.tv_scan_btn)
        tbtns.addWidget(self.tv_ip_btn)
        tbtns.addStretch()
        lay.addLayout(tbtns)
        lay.addStretch()
        return page

    def _build_step_extras(self):
        page = QWidget(self.stack)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        self.ex_title, self.ex_sub = self._make_header()
        lay.addWidget(self.ex_title)
        lay.addWidget(self.ex_sub)

        self.web_chk = QCheckBox()
        self.web_chk.setChecked(bool(self._settings.get("web_remote_enabled", True)))
        lay.addWidget(self.web_chk)

        self.autoplay_chk = QCheckBox()
        self.autoplay_chk.setChecked(bool(self._settings.get("auto_play_next", True)))
        lay.addWidget(self.autoplay_chk)

        lay.addSpacing(6)
        fl_box = QFrame()
        fl_box.setStyleSheet(
            f"QFrame {{ background: {self._tok['input_bg']}; border: 1px solid {self._tok['input_border']}; border-radius: 10px; }}"
        )
        fl_lay = QVBoxLayout(fl_box)
        fl_lay.setContentsMargins(14, 10, 14, 12)
        fl_lay.setSpacing(8)
        self.fl_hdr = QLabel()
        self.fl_hdr.setWordWrap(True)
        self.fl_hdr.setStyleSheet("border: none; font-weight: 600; font-size: 9.2pt;")
        fl_lay.addWidget(self.fl_hdr)

        form = QFormLayout()
        form.setSpacing(8)
        self._fl_form = form

        self.tor_prov_lbl = QLabel()
        self.tor_prov_lbl.setStyleSheet("border: none;")
        self.tor_prov_combo = QComboBox()
        self.tor_prov_combo.addItem("", "filelist")
        self.tor_prov_combo.addItem("", "speedapp")
        self.tor_prov_combo.addItem("", "1337x")
        self.tor_prov_combo.addItem("", "torznab")
        self.tor_prov_combo.addItem("", "yts")
        tidx = self.tor_prov_combo.findData(self._settings.get("torrent_provider", "filelist"))
        self.tor_prov_combo.setCurrentIndex(max(0, tidx))
        self.tor_prov_combo.currentIndexChanged.connect(self._sync_tor_fields)
        form.addRow(self.tor_prov_lbl, self.tor_prov_combo)

        self.fl_user_lbl = QLabel()
        self.fl_user_lbl.setStyleSheet("border: none;")
        self.fl_user_edit = QLineEdit(self._settings.get("fl_user", ""))
        form.addRow(self.fl_user_lbl, self.fl_user_edit)

        self.fl_pk_lbl = QLabel()
        self.fl_pk_lbl.setStyleSheet("border: none;")
        self.fl_pk_edit = QLineEdit(self._settings.get("fl_passkey", ""))
        self.fl_pk_edit.setEchoMode(QLineEdit.Password)
        form.addRow(self.fl_pk_lbl, self.fl_pk_edit)

        self.sa_tok_lbl = QLabel()
        self.sa_tok_lbl.setStyleSheet("border: none;")
        self.sa_tok_edit = QLineEdit(self._settings.get("speedapp_token", ""))
        self.sa_tok_edit.setEchoMode(QLineEdit.Password)
        form.addRow(self.sa_tok_lbl, self.sa_tok_edit)

        self.tz_url_lbl = QLabel()
        self.tz_url_lbl.setStyleSheet("border: none;")
        self.tz_url_edit = QLineEdit(self._settings.get("torznab_url", ""))
        form.addRow(self.tz_url_lbl, self.tz_url_edit)

        self.tz_key_lbl = QLabel()
        self.tz_key_lbl.setStyleSheet("border: none;")
        self.tz_key_edit = QLineEdit(self._settings.get("torznab_api_key", ""))
        self.tz_key_edit.setEchoMode(QLineEdit.Password)
        form.addRow(self.tz_key_lbl, self.tz_key_edit)
        fl_lay.addLayout(form)

        self.yts_note = QLabel()
        self.yts_note.setWordWrap(True)
        self.yts_note.setStyleSheet(f"border: none; color: {self._tok['link']}; font-size: 8.8pt;")
        fl_lay.addWidget(self.yts_note)

        self.fl_note = QLabel()
        self.fl_note.setWordWrap(True)
        self.fl_note.setStyleSheet(f"border: none; color: {self._tok['muted']}; font-size: 8.5pt;")
        fl_lay.addWidget(self.fl_note)
        lay.addWidget(fl_box)
        lay.addStretch()
        return page

    def _sync_tor_fields(self):
        tp = self.tor_prov_combo.currentData() or "filelist"
        self._fl_form.setRowVisible(self.fl_user_edit, tp == "filelist")
        self._fl_form.setRowVisible(self.fl_pk_edit, tp == "filelist")
        self._fl_form.setRowVisible(self.sa_tok_edit, tp == "speedapp")
        self._fl_form.setRowVisible(self.tz_url_edit, tp == "torznab")
        self._fl_form.setRowVisible(self.tz_key_edit, tp == "torznab")
        self.yts_note.setVisible(tp in ("yts", "1337x"))

    # ------------------------------------------------------------ actions
    def _on_lang_changed(self):
        self.lang = self.lang_combo.currentData() or "ro"
        self._retranslate()

    def _retranslate(self):
        self.setWindowTitle(self.t("qs_title"))
        for idx, key in enumerate(("qs_step_1", "qs_step_2", "qs_step_3", "qs_step_4")):
            self._step_pills[idx].setText(self.t(key))
        self.w_title.setText(self.t("qs_welcome_h"))
        self.w_sub.setText(self.t("qs_welcome_sub"))
        self.lang_lbl.setText(self.t("qs_lang_lbl"))
        self.sub_lbl.setText(self.t("qs_sub_lbl"))
        self.sub_combo.setItemText(2, self.t("sub_none"))
        self.embed_chk.setText(self.t("qs_embed_chk"))
        self.embed_hint.setText(self.t("qs_embed_hint"))

        self.f_title.setText(self.t("qs_folders_h"))
        self.f_sub.setText(self.t("qs_folders_sub"))
        self.add_folder_btn.setText(" " + self.t("add_folder"))
        self.rem_folder_btn.setText(self.t("remove_folder"))
        self.dl_dir_lbl.setText(self.t("qs_dl_dir_lbl"))
        self.dl_dir_edit.setPlaceholderText(self.t("ph_bt_dl_dir"))
        self.dl_dir_browse.setText(self.t("browse"))
        self._refresh_folder_list()

        self.tv_title.setText(self.t("qs_tv_h"))
        self.tv_sub.setText(self.t("qs_tv_sub"))
        self.tv_scan_btn.setText(" " + self.t("qs_tv_scan_btn"))
        self.tv_ip_btn.setText(" " + self.t("qs_tv_ip_btn"))
        self.update_tvs(self._renderers)

        self.ex_title.setText(self.t("qs_extra_h"))
        self.ex_sub.setText(self.t("qs_extra_sub"))
        self.web_chk.setText(self.t("qs_web_chk"))
        self.autoplay_chk.setText(self.t("qs_autoplay_chk"))
        self.fl_hdr.setText(self.t("qs_fl_group"))
        self.tor_prov_lbl.setText(self.t("settings_torrent_provider"))
        self.tor_prov_combo.setItemText(0, self.t("tor_prov_fl"))
        self.tor_prov_combo.setItemText(1, self.t("tor_prov_speedapp"))
        self.tor_prov_combo.setItemText(2, self.t("tor_prov_1337x"))
        self.tor_prov_combo.setItemText(3, self.t("tor_prov_torznab"))
        self.tor_prov_combo.setItemText(4, self.t("tor_prov_yts"))
        self.fl_user_lbl.setText(self.t("settings_fl_user"))
        self.fl_user_edit.setPlaceholderText(self.t("ph_fl_user"))
        self.fl_pk_lbl.setText(self.t("settings_fl_passkey"))
        self.fl_pk_edit.setPlaceholderText(self.t("ph_fl_passkey"))
        self.sa_tok_lbl.setText(self.t("settings_speedapp_token"))
        self.sa_tok_edit.setPlaceholderText(self.t("ph_speedapp_token"))
        self.tz_url_lbl.setText(self.t("settings_torznab_url"))
        self.tz_url_edit.setPlaceholderText(self.t("ph_torznab_url"))
        self.tz_key_lbl.setText(self.t("settings_torznab_key"))
        self.tz_key_edit.setPlaceholderText(self.t("ph_torznab_key"))
        self.yts_note.setText(self.t("qs_yts_note"))
        self.fl_note.setText(self.t("qs_fl_note"))

        self.skip_btn.setText(self.t("qs_skip"))
        self.back_btn.setText(self.t("qs_back"))
        self.finish_only_btn.setText(self.t("qs_finish"))
        self._update_nav_buttons()

    def _set_step(self, idx: int):
        idx = max(0, min(3, idx))
        self.stack.setCurrentIndex(idx)
        tok = self._tok
        for i, pill in enumerate(self._step_pills):
            if i == idx:
                pill.setStyleSheet(
                    f"QPushButton {{ background: {tok['primary_a']}; color: #ffffff; "
                    f"border: none; border-radius: 7px; padding: 6px 8px; font-weight: 600; font-size: 8.8pt; }}"
                )
            elif i < idx:
                pill.setStyleSheet(
                    f"QPushButton {{ background: {tok['btn']}; color: {tok['text']}; "
                    f"border: 1px solid {tok['primary_a']}; border-radius: 7px; padding: 6px 8px; font-size: 8.8pt; }}"
                )
            else:
                pill.setStyleSheet(
                    f"QPushButton {{ background: {tok['card']}; color: {tok['muted']}; "
                    f"border: 1px solid {tok['card_border']}; border-radius: 7px; padding: 6px 8px; font-size: 8.8pt; }}"
                )
        self._update_nav_buttons()

    def _update_nav_buttons(self):
        idx = self.stack.currentIndex()
        self.back_btn.setVisible(idx > 0)
        is_last = idx == 3
        self.finish_only_btn.setVisible(is_last)
        self.next_btn.setText(self.t("qs_finish_tour") if is_last else self.t("qs_next"))

    def _go_back(self):
        self._set_step(self.stack.currentIndex() - 1)

    def _go_next(self):
        idx = self.stack.currentIndex()
        if idx < 3:
            self._set_step(idx + 1)
        else:
            self._finish(start_tour=True)

    def _finish(self, start_tour: bool):
        self.start_tour_after = start_tour
        self.accept()

    def _refresh_folder_list(self):
        self.folder_list.clear()
        if not self._folders:
            self.folder_list.addItem(self.t("qs_folders_empty"))
            self.folder_list.item(0).setFlags(Qt.NoItemFlags)
            self.rem_folder_btn.setEnabled(False)
        else:
            for f in self._folders:
                self.folder_list.addItem(f)
            self.rem_folder_btn.setEnabled(True)

    def _add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, self.t("add_folder"))
        if folder:
            norm = os.path.normcase(os.path.abspath(folder))
            if not any(os.path.normcase(os.path.abspath(x)) == norm for x in self._folders):
                self._folders.append(folder)
                self._refresh_folder_list()

    def _remove_folder(self):
        row = self.folder_list.currentRow()
        if 0 <= row < len(self._folders):
            self._folders.pop(row)
            self._refresh_folder_list()

    def _browse_dl_dir(self):
        start = self.dl_dir_edit.text().strip() or ""
        folder = QFileDialog.getExistingDirectory(self, self.t("settings_bt_dl_dir"), start)
        if folder:
            self.dl_dir_edit.setText(folder)

    def _scan_tvs(self):
        self.tv_status_lbl.setText(self.t("qs_tv_scanning"))
        self.tv_names_lbl.setText("")
        if self._on_scan_tvs:
            self._on_scan_tvs()

    def _add_tv_ip(self):
        if self._on_add_tv_ip:
            self._on_add_tv_ip()

    def update_tvs(self, renderers):
        """Called live by MainWindow whenever TV discovery finishes."""
        self._renderers = list(renderers or [])
        if self._renderers:
            self.tv_status_lbl.setText(self.t("qs_tv_found", n=len(self._renderers)))
            names = []
            for r in self._renderers:
                label = getattr(r, "friendly_name", None) or getattr(r, "name", None) or str(r)
                host = getattr(r, "ip", "") or getattr(r, "host", "")
                names.append(f"• {label}" + (f"  ({host})" if host else ""))
            self.tv_names_lbl.setText("\n".join(names))
        else:
            self.tv_status_lbl.setText(self.t("qs_tv_none"))
            self.tv_names_lbl.setText("")

    def values(self) -> dict:
        folders = list(self._folders)
        dl_dir = self.dl_dir_edit.text().strip()
        if dl_dir and os.path.isdir(dl_dir):
            norm = os.path.normcase(os.path.abspath(dl_dir))
            if not any(os.path.normcase(os.path.abspath(x)) == norm for x in folders):
                folders.append(dl_dir)
        out = {
            "ui_language": self.lang_combo.currentData() or "ro",
            "preferred_subtitle": self.sub_combo.currentData() or "rum",
            "embed_subtitles": self.embed_chk.isChecked(),
            "folders": folders,
            "bt_download_dir": dl_dir,
            "web_remote_enabled": self.web_chk.isChecked(),
            "auto_play_next": self.autoplay_chk.isChecked(),
            "torrent_provider": self.tor_prov_combo.currentData() or "filelist",
            "onboarding_done": True,
        }
        fl_u = self.fl_user_edit.text().strip()
        fl_p = self.fl_pk_edit.text().strip()
        if fl_u or fl_p or self._settings.get("fl_user"):
            out["fl_user"] = fl_u
            out["fl_passkey"] = fl_p
        sa_tok = self.sa_tok_edit.text().strip()
        if sa_tok or self._settings.get("speedapp_token"):
            out["speedapp_token"] = sa_tok
        tz_u = self.tz_url_edit.text().strip()
        tz_k = self.tz_key_edit.text().strip()
        if tz_u or tz_k or self._settings.get("torznab_url"):
            out["torznab_url"] = tz_u
            out["torznab_api_key"] = tz_k
        return out


class QuickTourOverlay(QWidget):
    """Interactive spotlight walkthrough floating over MainWindow."""

    finished = Signal()

    def __init__(self, parent: QWidget, steps: list[tuple[object, str, str]], lang: str, theme_id: str = "default"):
        super().__init__(parent)
        self._host = parent
        self._lang = lang
        self._tok = themes.theme_tokens(theme_id)
        self._steps = []
        for target, tk, bk in steps:
            widgets = list(target) if isinstance(target, (list, tuple)) else [target]
            visible = [w for w in widgets if w is not None and w.isVisible()]
            if visible:
                self._steps.append((visible, tk, bk))
        self._idx = 0
        self._spot_rect = QRect()

        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)

        self._build_card()
        if self._steps:
            self._show_step(0)
            self.show()
            self.raise_()
            self.setFocus()
        else:
            self.close_tour()

    def t(self, key, /, **kwargs):
        return i18n.tr(self._lang, key, **kwargs)

    def _build_card(self):
        tok = self._tok
        self.card = QFrame(self)
        self.card.setFixedWidth(400)
        self.card.setStyleSheet(
            f"QFrame {{ background: {tok['card']}; border: 1.5px solid {tok['primary_a']}; border-radius: 14px; }}"
            f"QLabel {{ border: none; background: transparent; color: {tok['text']}; }}"
        )
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.badge_lbl = QLabel()
        self.badge_lbl.setStyleSheet(
            f"background: {tok['primary_a']}; color: #ffffff; border-radius: 6px; "
            f"padding: 3px 9px; font-size: 8.2pt; font-weight: 700;"
        )
        top.addWidget(self.badge_lbl)
        top.addStretch()
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; color: {tok['muted']}; font-size: 11pt; }}"
            f"QPushButton:hover {{ color: {tok['text']}; }}"
        )
        close_btn.clicked.connect(self.close_tour)
        top.addWidget(close_btn)
        lay.addLayout(top)

        self.title_lbl = QLabel()
        tf = QFont()
        tf.setPointSize(11)
        tf.setBold(True)
        self.title_lbl.setFont(tf)
        self.title_lbl.setWordWrap(True)
        lay.addWidget(self.title_lbl)

        self.body_lbl = QLabel()
        self.body_lbl.setWordWrap(True)
        self.body_lbl.setStyleSheet(f"color: {tok['muted']}; font-size: 9.2pt;")
        lay.addWidget(self.body_lbl)

        self.dots_lbl = QLabel()
        self.dots_lbl.setStyleSheet(f"color: {tok['primary_a']}; font-size: 10pt; letter-spacing: 3px;")
        lay.addWidget(self.dots_lbl)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.skip_btn = QPushButton(self.t("tour_skip"))
        self.skip_btn.setCursor(Qt.PointingHandCursor)
        self.skip_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; color: {tok['muted']}; padding: 5px 6px; font-size: 8.8pt; }}"
            f"QPushButton:hover {{ color: {tok['text']}; }}"
        )
        self.skip_btn.clicked.connect(self.close_tour)
        btns.addWidget(self.skip_btn)
        btns.addStretch()

        self.back_btn = QPushButton(self.t("tour_back"))
        self.back_btn.setCursor(Qt.PointingHandCursor)
        self.back_btn.setStyleSheet("padding: 7px 12px;")
        self.back_btn.clicked.connect(self._prev_step)
        btns.addWidget(self.back_btn)

        self.next_btn = QPushButton()
        self.next_btn.setObjectName("playButton")
        self.next_btn.setCursor(Qt.PointingHandCursor)
        self.next_btn.setStyleSheet("padding: 7px 16px;")
        self.next_btn.clicked.connect(self._next_step)
        btns.addWidget(self.next_btn)
        lay.addLayout(btns)

    def _show_step(self, idx: int):
        if not self._steps:
            self.close_tour()
            return
        self._idx = max(0, min(len(self._steps) - 1, idx))
        widget, title_key, body_key = self._steps[self._idx]
        n = len(self._steps)

        self.badge_lbl.setText(self.t("tour_step_badge", i=self._idx + 1, n=n))
        self.title_lbl.setText(self.t(title_key))
        self.body_lbl.setText(self.t(body_key))
        self.dots_lbl.setText(" ".join("●" if i == self._idx else "○" for i in range(n)))
        self.back_btn.setVisible(self._idx > 0)
        self.next_btn.setText(self.t("tour_done") if self._idx == n - 1 else self.t("tour_next"))
        self._reposition(widget)
        self.update()

    def _reposition(self, widgets: list[QWidget]):
        union = QRect()
        for w in widgets:
            if not w.isVisible():
                continue
            tl = w.mapTo(self._host, QPoint(0, 0))
            r = QRect(tl.x(), tl.y(), w.width(), w.height())
            union = r if union.isNull() else union.united(r)
        pad = 6
        self._spot_rect = union.adjusted(-pad, -pad, pad, pad) if not union.isNull() else QRect()
        self.card.adjustSize()
        cw = self.card.width()
        ch = self.card.sizeHint().height()
        self.card.resize(cw, ch)
        W, H = self.width(), self.height()
        margin = 16
        gap = 18

        # Prefer placing card to the right of the spotlight (ideal for left sidebar items)
        if self._spot_rect.right() + gap + cw <= W - margin:
            cx = self._spot_rect.right() + gap
            cy = self._spot_rect.top()
        elif self._spot_rect.left() - gap - cw >= margin:
            cx = self._spot_rect.left() - gap - cw
            cy = self._spot_rect.top()
        elif self._spot_rect.bottom() + gap + ch <= H - margin:
            cx = self._spot_rect.left()
            cy = self._spot_rect.bottom() + gap
        else:
            cx = self._spot_rect.left()
            cy = self._spot_rect.top() - gap - ch

        cx = max(margin, min(W - cw - margin, cx))
        cy = max(margin, min(H - ch - margin, cy))
        self.card.move(cx, cy)

    def _prev_step(self):
        if self._idx > 0:
            self._show_step(self._idx - 1)

    def _next_step(self):
        if self._idx + 1 < len(self._steps):
            self._show_step(self._idx + 1)
        else:
            self.close_tour()

    def close_tour(self):
        if self._host is not None:
            self._host.removeEventFilter(self)
        self.hide()
        self.finished.emit()
        self.deleteLater()

    def eventFilter(self, obj, event):
        if obj is self._host and event.type() == QEvent.Resize:
            self.setGeometry(self._host.rect())
            if self._steps:
                self._reposition(self._steps[self._idx][0])
                self.update()
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Escape:
            self.close_tour()
        elif key in (Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._next_step()
        elif key == Qt.Key_Left:
            self._prev_step()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        full = QPainterPath()
        full.addRect(QRectF(self.rect()))
        if not self._spot_rect.isNull():
            hole = QPainterPath()
            hole.addRoundedRect(QRectF(self._spot_rect), 10.0, 10.0)
            scrim = full.subtracted(hole)
            p.fillPath(scrim, QColor(8, 10, 14, 178))
            p.setPen(QPen(QColor(self._tok["primary_a"]), 2.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self._spot_rect), 10.0, 10.0)
        else:
            p.fillPath(full, QColor(8, 10, 14, 178))
        p.end()
