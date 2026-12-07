"""Live TV (IPTV .m3u / .m3u8) browser & channel launcher dialog."""
import os
import shutil
import subprocess
import webbrowser

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout,
)

from .. import config, i18n, iptv, themes


class _Sig(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args = fn, args
        self.sig = _Sig()

    def run(self):
        try:
            res = self.fn(*self.args)
        except Exception as e:  # noqa: BLE001
            self.sig.failed.emit(str(e) or e.__class__.__name__)
        else:
            self.sig.done.emit(res)


class LiveTVDialog(QDialog):
    """Browse M3U/M3U8 IPTV playlists and stream live channels to Smart TV or PC."""

    def __init__(self, settings, lang, on_play_tv, parent=None, embedded: bool = False):
        super().__init__(parent)
        self.settings = settings
        self.lang = lang
        self.on_play_tv = on_play_tv
        self._embedded = embedded
        self.pool = QThreadPool.globalInstance()
        self._jobs = set()
        self._closed = False
        self._channels = []
        self._epg_now = {}
        self.finished.connect(lambda: setattr(self, "_closed", True))
        self.t = lambda k, **kw: i18n.tr(self.lang, k, **kw)

        self.setWindowTitle(self.t("iptv_title"))
        if embedded:
            self.setWindowFlags(Qt.Widget)
        else:
            self.resize(900, 620)

        root = QVBoxLayout(self)
        if embedded:
            root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Row 1: Playlist selector + Add/Direct/Delete/Refresh
        top = QHBoxLayout()
        top.setSpacing(6)
        self.pl_combo = QComboBox()
        self.pl_combo.currentIndexChanged.connect(self._on_playlist_changed)
        top.addWidget(self.pl_combo, 1)

        add_pl_btn = QPushButton(self.t("iptv_add_pl"))
        add_pl_btn.clicked.connect(self._add_playlist)
        top.addWidget(add_pl_btn)

        direct_btn = QPushButton(self.t("iptv_add_url"))
        direct_btn.clicked.connect(self._play_direct_url)
        top.addWidget(direct_btn)

        self.del_pl_btn = QPushButton(self.t("iptv_del_pl"))
        self.del_pl_btn.clicked.connect(self._delete_playlist)
        top.addWidget(self.del_pl_btn)

        self.refresh_btn = QPushButton(self.t("refresh"))
        self.refresh_btn.clicked.connect(self._load_selected_playlist)
        top.addWidget(self.refresh_btn)
        root.addLayout(top)

        # Row 2: Search + Group filter + Favorites toggle
        flt = QHBoxLayout()
        flt.setSpacing(6)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(self.t("iptv_search_ph"))
        self.search_edit.textChanged.connect(self._render_channels)
        flt.addWidget(self.search_edit, 1)

        self.group_combo = QComboBox()
        self.group_combo.setMinimumWidth(160)
        self.group_combo.currentIndexChanged.connect(self._render_channels)
        flt.addWidget(self.group_combo)

        self.fav_btn = QPushButton(self.t("iptv_fav_only"))
        self.fav_btn.setObjectName("filterPill")
        self.fav_btn.setCheckable(True)
        self.fav_btn.setProperty("active", False)
        self.fav_btn.setCursor(Qt.PointingHandCursor)
        self.fav_btn.toggled.connect(self._on_fav_toggled)
        flt.addWidget(self.fav_btn)
        root.addLayout(flt)

        # Channel list
        c = themes.theme_tokens(settings.get("ui_theme", "default"))
        self.list_widget = QListWidget()
        self.list_widget.setSpacing(6)
        self.list_widget.setStyleSheet(
            f"QListWidget {{ background: {c['input_bg']}; border: 1px solid {c['card_border']}; border-radius: 14px; padding: 6px; }}"
            "QListWidget::item { background: transparent; border: none; }"
            "QListWidget::item:selected { background: transparent; }"
        )
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        root.addWidget(self.list_widget, 1)

        # Bottom bar
        bottom = QHBoxLayout()
        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet(f"color: {c['muted']};")
        bottom.addWidget(self.status_lbl, 1)
        close_btn = QPushButton(self.t("close"))
        close_btn.clicked.connect(self.accept)
        close_btn.setVisible(not embedded)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self._populate_playlists()
        QTimer.singleShot(40, self._load_selected_playlist)

    def _populate_playlists(self, select_source: str = ""):
        self.pl_combo.blockSignals(True)
        self.pl_combo.clear()
        for name, src in iptv.PRESET_PLAYLISTS:
            self.pl_combo.addItem(name, ("preset", src))
        for item in (self.settings.get("iptv_playlists") or []):
            if isinstance(item, dict) and item.get("source"):
                self.pl_combo.addItem(f"📋 {item.get('name') or item['source']}", ("custom", item["source"]))
        idx = 0
        if select_source:
            for i in range(self.pl_combo.count()):
                d = self.pl_combo.itemData(i)
                if d and d[1] == select_source:
                    idx = i
                    break
        self.pl_combo.setCurrentIndex(idx)
        self.pl_combo.blockSignals(False)
        self._update_del_btn()

    def _update_del_btn(self):
        d = self.pl_combo.currentData()
        self.del_pl_btn.setEnabled(bool(d and d[0] == "custom"))

    def _on_playlist_changed(self):
        self._update_del_btn()
        self._load_selected_playlist()

    def _on_fav_toggled(self, checked: bool):
        self.fav_btn.setProperty("active", bool(checked))
        self.fav_btn.style().unpolish(self.fav_btn)
        self.fav_btn.style().polish(self.fav_btn)
        self._render_channels()

    def _add_playlist(self):
        src, ok = QInputDialog.getText(self, self.t("iptv_add_pl"), self.t("iptv_pl_prompt"))
        if not ok:
            return
        src = (src or "").strip()
        if not src:
            path, _ = QFileDialog.getOpenFileName(
                self, self.t("iptv_add_pl"), "", "M3U Playlists (*.m3u *.m3u8);;All Files (*.*)"
            )
            if not path:
                return
            src = path
        default_name = os.path.basename(src) or "My IPTV"
        name, ok2 = QInputDialog.getText(self, self.t("iptv_add_pl"), self.t("iptv_pl_name_prompt"), text=default_name)
        if not ok2:
            return
        name = (name or "").strip() or default_name
        pls = list(self.settings.get("iptv_playlists") or [])
        pls = [x for x in pls if x.get("source") != src]
        pls.append({"name": name, "source": src})
        self.settings["iptv_playlists"] = pls
        try:
            config.save_settings(self.settings)
        except OSError:
            pass
        self._populate_playlists(select_source=src)
        self._load_selected_playlist()

    def _delete_playlist(self):
        d = self.pl_combo.currentData()
        if not d or d[0] != "custom":
            return
        src = d[1]
        pls = [x for x in (self.settings.get("iptv_playlists") or []) if x.get("source") != src]
        self.settings["iptv_playlists"] = pls
        try:
            config.save_settings(self.settings)
        except OSError:
            pass
        self._populate_playlists()
        self._load_selected_playlist()

    def _play_direct_url(self):
        url, ok = QInputDialog.getText(self, self.t("iptv_add_url"), self.t("iptv_url_prompt"))
        url = (url or "").strip()
        if not ok or not iptv.is_valid_stream_url(url):
            return
        name = os.path.basename(url.split("?")[0]) or "Live Stream"
        self.on_play_tv(url, name)

    def _load_selected_playlist(self):
        d = self.pl_combo.currentData()
        if not d:
            return
        src = d[1]
        self.refresh_btn.setEnabled(False)
        self.status_lbl.setText(self.t("iptv_loading"))
        self._epg_now = {}
        job = _Job(iptv.load_playlist_with_epg, src)
        self._jobs.add(job)
        cleanup = lambda *_: self._jobs.discard(job)

        def done(res):
            if self._closed:
                return
            channels, epg_url = res
            self.refresh_btn.setEnabled(True)
            self._channels = channels or []
            groups = sorted({c.get("group") or "General" for c in self._channels})
            self.group_combo.blockSignals(True)
            self.group_combo.clear()
            self.group_combo.addItem(self.t("iptv_all_groups"), "")
            for g in groups:
                self.group_combo.addItem(g, g)
            self.group_combo.blockSignals(False)
            self._render_channels()
            if epg_url:
                ejob = _Job(iptv.fetch_epg_now, epg_url)
                self._jobs.add(ejob)
                eclean = lambda *_: self._jobs.discard(ejob)

                def on_epg(epg_map):
                    if not self._closed and epg_map:
                        self._epg_now = epg_map
                        self._render_channels()

                ejob.sig.done.connect(on_epg, Qt.QueuedConnection)
                ejob.sig.done.connect(eclean, Qt.QueuedConnection)
                ejob.sig.failed.connect(eclean, Qt.QueuedConnection)
                self.pool.start(ejob)

        def failed(msg):
            if self._closed:
                return
            self.refresh_btn.setEnabled(True)
            self._channels = []
            self.list_widget.clear()
            self.status_lbl.setText(msg)

        job.sig.done.connect(done, Qt.QueuedConnection)
        job.sig.failed.connect(failed, Qt.QueuedConnection)
        job.sig.done.connect(cleanup, Qt.QueuedConnection)
        job.sig.failed.connect(cleanup, Qt.QueuedConnection)
        self.pool.start(job)

    def _render_channels(self):
        self.list_widget.clear()
        q = (self.search_edit.text() or "").strip().lower()
        grp = self.group_combo.currentData() or ""
        fav_only = self.fav_btn.isChecked()
        favs = set(self.settings.get("iptv_favorites") or [])
        c = themes.theme_tokens(self.settings.get("ui_theme", "default"))

        filtered = []
        for ch in self._channels:
            if grp and (ch.get("group") or "General") != grp:
                continue
            if fav_only and ch["url"] not in favs:
                continue
            if q and q not in ch["name"].lower() and q not in (ch.get("group") or "").lower():
                continue
            filtered.append(ch)

        if not filtered:
            self.status_lbl.setText(self.t("iptv_empty"))
            return
        self.status_lbl.setText(self.t("iptv_count", n=len(filtered)))

        # Cap rendered rows to keep scrolling instant on huge multi-thousand playlists
        for ch in filtered[:250]:
            frame = QFrame(self.list_widget)
            frame.setObjectName("popCard")
            frame.setStyleSheet(
                f"QFrame#popCard {{ background: {c['card']}; border: 1px solid {c['card_border']}; border-radius: 11px; }}"
            )
            row = QHBoxLayout(frame)
            row.setContentsMargins(10, 6, 10, 6)
            row.setSpacing(10)

            is_fav = ch["url"] in favs
            fav_b = QPushButton("★" if is_fav else "☆")
            fav_b.setFixedSize(30, 30)
            fav_b.setStyleSheet("color: #f0c05a; font-size: 12pt; padding: 0;" if is_fav else "padding: 0;")
            fav_b.clicked.connect(lambda _=False, u=ch["url"]: self._toggle_fav(u))
            row.addWidget(fav_b)

            name_col = QVBoxLayout()
            name_col.setContentsMargins(0, 0, 0, 0)
            name_col.setSpacing(1)
            name_lbl = QLabel(ch["name"])
            nf = QFont()
            nf.setPointSize(10)
            nf.setBold(True)
            name_lbl.setFont(nf)
            name_lbl.setStyleSheet(f"color: {c['text']};")
            name_col.addWidget(name_lbl)

            tid = (ch.get("tvg_id") or "").strip().lower()
            epg_info = self._epg_now.get(tid) or self._epg_now.get(ch["name"].strip().lower())
            if epg_info:
                epg_lbl = QLabel(f"🔴 {epg_info['title']} ({epg_info['start']}–{epg_info['stop']})")
                epg_lbl.setStyleSheet(f"color: {c['muted']}; font-size: 8.2pt;")
                name_col.addWidget(epg_lbl)
            row.addLayout(name_col, 1)

            grp_lbl = QLabel(ch.get("group") or "General")
            grp_lbl.setStyleSheet(f"color: {c['muted']}; font-size: 8.5pt; padding: 0 6px;")
            row.addWidget(grp_lbl)

            tv_btn = QPushButton(self.t("iptv_play_tv"))
            tv_btn.setObjectName("playButton")
            tv_btn.setMinimumHeight(28)
            tv_btn.clicked.connect(lambda _=False, u=ch["url"], n=ch["name"]: self.on_play_tv(u, n))
            row.addWidget(tv_btn)

            pc_btn = QPushButton(self.t("iptv_play_pc"))
            pc_btn.setMinimumHeight(28)
            pc_btn.clicked.connect(lambda _=False, u=ch["url"], n=ch["name"]: self._play_on_pc(u, n))
            row.addWidget(pc_btn)

            li = QListWidgetItem(self.list_widget)
            li.setSizeHint(QSize(0, 56 if epg_info else 48))
            self.list_widget.addItem(li)
            self.list_widget.setItemWidget(li, frame)

    def _toggle_fav(self, url: str):
        favs = list(self.settings.get("iptv_favorites") or [])
        if url in favs:
            favs.remove(url)
        else:
            favs.append(url)
        self.settings["iptv_favorites"] = favs
        try:
            config.save_settings(self.settings)
        except OSError:
            pass
        self._render_channels()

    @staticmethod
    def _play_on_pc(url: str, name: str = "Live TV"):
        """Open a live stream in the user's default .m3u8 media player (not the web browser)."""
        if os.name == "nt":
            try:
                os.makedirs(config.CACHE_DIR, exist_ok=True)
                tmp_m3u = os.path.join(config.CACHE_DIR, "live_open.m3u8")
                safe_name = (name or "Live TV").replace("\r", " ").replace("\n", " ").strip()
                with open(tmp_m3u, "w", encoding="utf-8") as f:
                    f.write(f"#EXTM3U\n#EXTINF:-1,{safe_name}\n{url}\n")
                os.startfile(tmp_m3u)
                return
            except OSError:
                pass
        vlc = shutil.which("vlc")
        if vlc:
            subprocess.Popen([vlc, url], close_fds=True)
        else:
            webbrowser.open(url)
