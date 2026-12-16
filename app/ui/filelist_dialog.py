"""FileList search & 1-click torrent download dialog with Cinemeta movie posters and IMDb ratings."""
import os
import re
import webbrowser

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from .. import config, filelist, i18n, themes, tmdb

_TV_CAT_RE = re.compile(r"serial|tv|series|s\d{1,2}e\d{1,3}|s\d{2}\b", re.IGNORECASE)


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


def _restore_dialog_size(dlg, settings: dict, key: str, default_w: int, default_h: int):
    sz = (settings.get("dialog_sizes") or {}).get(key)
    if isinstance(sz, list) and len(sz) == 2 and sz[0] >= 360 and sz[1] >= 260:
        dlg.resize(int(sz[0]), int(sz[1]))
    else:
        dlg.resize(default_w, default_h)


def _save_dialog_size(dlg, settings: dict, key: str):
    if dlg.width() >= 360 and dlg.height() >= 260:
        settings.setdefault("dialog_sizes", {})[key] = [dlg.width(), dlg.height()]
        try:
            config.save_settings(settings)
        except OSError:
            pass


def _format_watched_seasons(seasons) -> str:
    """Format a list of watched season numbers compactly, e.g. [1,2,3,5] -> 'S1–S3, S5'."""
    nums = sorted({int(s) for s in (seasons or []) if str(s).isdigit() and int(s) > 0})
    if not nums:
        return ""
    ranges = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
        else:
            ranges.append(f"S{start}" if start == prev else f"S{start}–S{prev}")
            start = prev = n
    ranges.append(f"S{start}" if start == prev else f"S{start}–S{prev}")
    return ", ".join(ranges)


class _TrackSeriesConfigDialog(QDialog):
    """Configure format/quality, auto-download, FreeLeech, DoVi, and already-watched seasons for a tracked series."""

    def __init__(self, entry: dict, lang: str, total_seasons: int = 0, parent=None):
        super().__init__(parent)
        self.t = lambda k, **kw: i18n.tr(lang, k, **kw)
        self.setWindowTitle(self.t("trk_cfg_title"))
        self.setMinimumWidth(460)
        self._entry = dict(entry or {})

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Series title
        name_lbl = QLabel(self._entry.get("name") or "")
        nf = name_lbl.font()
        nf.setPointSize(12)
        nf.setBold(True)
        name_lbl.setFont(nf)
        name_lbl.setWordWrap(True)
        root.addWidget(name_lbl)

        # Quality / Format selector
        q_row = QHBoxLayout()
        q_row.addWidget(QLabel(self.t("trk_quality_lbl")))
        self.qual_cb = QComboBox()
        self.qual_cb.addItem(self.t("trk_qual_1080p_plus"), "1080p+")
        self.qual_cb.addItem(self.t("trk_qual_4k"), "4k")
        self.qual_cb.addItem(self.t("trk_qual_1080p"), "1080p")
        self.qual_cb.addItem(self.t("trk_qual_all"), "all")
        cur_q = self._entry.get("quality") or "1080p+"
        qi = self.qual_cb.findData(cur_q)
        if qi >= 0:
            self.qual_cb.setCurrentIndex(qi)
        q_row.addWidget(self.qual_cb, 1)
        root.addLayout(q_row)

        # Options checkboxes
        self.auto_chk = QCheckBox("⬇ " + self.t("fl_auto_dl"))
        self.auto_chk.setChecked(bool(self._entry.get("auto_download", False)))
        root.addWidget(self.auto_chk)

        self.fl_chk = QCheckBox("⚡ " + self.t("trk_only_fl"))
        self.fl_chk.setChecked(bool(self._entry.get("only_freeleech", False)))
        root.addWidget(self.fl_chk)

        self.dovi_chk = QCheckBox(self.t("trk_skip_dovi"))
        self.dovi_chk.setChecked(bool(self._entry.get("skip_dovi", True)))
        root.addWidget(self.dovi_chk)

        # Watched seasons section
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color: rgba(255,255,255,0.12);")
        root.addWidget(sep)

        ws_lbl = QLabel(self.t("trk_watched_seasons_lbl"))
        ws_lbl.setStyleSheet("font-weight: 600;")
        root.addWidget(ws_lbl)

        ws_hint = QLabel(self.t("trk_seasons_hint"))
        ws_hint.setWordWrap(True)
        ws_hint.setStyleSheet("color: #9aa0a6; font-size: 11px;")
        root.addWidget(ws_hint)

        existing_ws = {int(s) for s in (self._entry.get("watched_seasons") or []) if str(s).isdigit() and int(s) > 0}
        max_known = max([int(total_seasons or 0), int(self._entry.get("seasons_count") or 0), max(existing_ws, default=0)])
        n_seasons = max(max_known, 12) if max_known <= 0 else max(max_known, 1)
        # Allow selecting up to at least n_seasons (cap UI grid cleanly at 40)
        n_seasons = min(n_seasons, 40)
        self._n_seasons = n_seasons

        quick_row = QHBoxLayout()
        quick_row.addWidget(QLabel(self.t("trk_seasons_up_to")))
        self.upto_spin = QSpinBox()
        self.upto_spin.setRange(0, n_seasons)
        self.upto_spin.setValue(0)
        self.upto_spin.setFixedWidth(64)
        self.upto_spin.valueChanged.connect(self._mark_up_to)
        quick_row.addWidget(self.upto_spin)
        clear_btn = QPushButton(self.t("trk_seasons_clear"))
        clear_btn.clicked.connect(self._clear_seasons)
        quick_row.addWidget(clear_btn)
        quick_row.addStretch()
        root.addLayout(quick_row)

        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(4, 4, 4, 4)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        self._season_chks = {}
        cols = 5
        for s_num in range(1, n_seasons + 1):
            cb = QCheckBox(f"S{s_num}")
            cb.setChecked(s_num in existing_ws)
            self._season_chks[s_num] = cb
            grid.addWidget(cb, (s_num - 1) // cols, (s_num - 1) % cols)

        if n_seasons > 15:
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.NoFrame)
            sc.setMaximumHeight(160)
            sc.setWidget(grid_host)
            root.addWidget(sc)
        else:
            root.addWidget(grid_host)

        # Save / Cancel
        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton(self.t("close"))
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton(self.t("trk_save_btn"))
        save_btn.setProperty("accent", True)
        save_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        root.addLayout(btns)

    def _mark_up_to(self, val: int):
        for s_num, cb in self._season_chks.items():
            cb.setChecked(s_num <= val)

    def _clear_seasons(self):
        self.upto_spin.blockSignals(True)
        self.upto_spin.setValue(0)
        self.upto_spin.blockSignals(False)
        for cb in self._season_chks.values():
            cb.setChecked(False)

    def result_entry(self) -> dict:
        out = dict(self._entry)
        out["quality"] = self.qual_cb.currentData() or "1080p+"
        out["auto_download"] = self.auto_chk.isChecked()
        out["only_freeleech"] = self.fl_chk.isChecked()
        out["skip_dovi"] = self.dovi_chk.isChecked()
        out["watched_seasons"] = sorted(s for s, cb in self._season_chks.items() if cb.isChecked())
        if self._n_seasons and not out.get("seasons_count"):
            out["seasons_count"] = self._n_seasons
        return out


class _TrackedSeriesDialog(QDialog):
    """Manage tracked TV series (search & add directly, configure quality & watched seasons, auto-check)."""

    def __init__(self, settings: dict, lang: str, on_check_now, parent=None, embedded: bool = False):
        super().__init__(parent)
        self.settings = settings
        self.lang = lang
        self.on_check_now = on_check_now
        self._embedded = embedded
        self._closed = False
        self._jobs = set()
        self._search_results = []
        self.finished.connect(self._on_finished)
        t = lambda k, **kw: i18n.tr(lang, k, **kw)
        self.t = t
        self.setWindowTitle(t("fl_tracked_title"))
        if embedded:
            self.setWindowFlags(Qt.Widget)
        else:
            _restore_dialog_size(self, settings, "tracked_series", 720, 520)

        root = QVBoxLayout(self)
        if embedded:
            root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Inline TV Series Search bar
        s_row = QHBoxLayout()
        s_row.setSpacing(6)
        self.search_ed = QLineEdit()
        self.search_ed.setPlaceholderText(t("trk_search_ph"))
        self.search_ed.returnPressed.connect(self._do_search)
        self.search_btn = QPushButton("🔍 " + t("trk_search_btn"))
        self.search_btn.setProperty("accent", True)
        self.search_btn.clicked.connect(self._do_search)
        self.clear_search_btn = QPushButton("✕")
        self.clear_search_btn.setFixedWidth(32)
        self.clear_search_btn.setVisible(False)
        self.clear_search_btn.clicked.connect(self._clear_search)
        s_row.addWidget(self.search_ed, 1)
        s_row.addWidget(self.search_btn)
        s_row.addWidget(self.clear_search_btn)
        root.addLayout(s_row)

        self.search_status = QLabel("")
        self.search_status.setStyleSheet("color: #9aa0a6; font-size: 12px;")
        self.search_status.setVisible(False)
        root.addWidget(self.search_status)

        self.search_list = QListWidget()
        self.search_list.setMaximumHeight(190)
        self.search_list.setVisible(False)
        self.search_list.itemDoubleClicked.connect(lambda _: self._add_selected_search_result())
        root.addWidget(self.search_list)

        self.add_search_btn = QPushButton(t("trk_add_btn"))
        self.add_search_btn.setProperty("accent", True)
        self.add_search_btn.setVisible(False)
        self.add_search_btn.clicked.connect(self._add_selected_search_result)
        root.addWidget(self.add_search_btn)

        # Tracked series list
        self.list_w = QListWidget()
        self.list_w.itemDoubleClicked.connect(lambda _: self._edit_selected())
        root.addWidget(self.list_w, 1)

        btns = QHBoxLayout()
        self.check_btn = QPushButton(t("fl_check_now"))
        self.check_btn.clicked.connect(self._check)
        self.edit_btn = QPushButton(t("trk_edit_btn"))
        self.edit_btn.clicked.connect(self._edit_selected)
        self.toggle_btn = QPushButton("⬇ " + t("fl_auto_dl"))
        self.toggle_btn.clicked.connect(self._toggle_auto)
        self.rem_btn = QPushButton(t("fl_remove_track"))
        self.rem_btn.clicked.connect(self._remove)
        btns.addWidget(self.check_btn)
        btns.addWidget(self.edit_btn)
        btns.addWidget(self.toggle_btn)
        btns.addWidget(self.rem_btn)
        btns.addStretch()
        close_btn = QPushButton(t("close"))
        close_btn.clicked.connect(self.accept)
        close_btn.setVisible(not embedded)
        btns.addWidget(close_btn)
        root.addLayout(btns)
        self._reload()

    def refresh(self):
        self._reload()

    def _is_already_tracked(self, title: str, imdb_id: str = "") -> bool:
        tl = (title or "").strip().lower()
        im = (imdb_id or "").strip().lower()
        for trk in (self.settings.get("tracked_series") or []):
            if im and (trk.get("imdb") or "").strip().lower() == im:
                return True
            if tl and (trk.get("name") or "").strip().lower() == tl:
                return True
        return False

    def _do_search(self):
        q = self.search_ed.text().strip()
        if not q:
            return
        self.search_btn.setEnabled(False)
        self.search_status.setText(self.t("trk_searching"))
        self.search_status.setVisible(True)
        self.clear_search_btn.setVisible(True)
        self.search_list.clear()
        self.search_list.setVisible(False)
        self.add_search_btn.setVisible(False)
        api_key = (self.settings.get("tmdb_api_key") or "").strip()
        job = _Job(tmdb.search_tv_series, q, api_key, self.lang, 10)
        self._jobs.add(job)
        job.sig.done.connect(lambda res, j=job: self._on_search_done(res, j), Qt.QueuedConnection)
        job.sig.failed.connect(lambda err, j=job: self._on_search_done([], j), Qt.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    def _on_search_done(self, results, job):
        self._jobs.discard(job)
        if self._closed:
            return
        self.search_btn.setEnabled(True)
        self._search_results = list(results or [])
        self.search_list.clear()
        if not self._search_results:
            self.search_status.setText(self.t("trk_no_results"))
            self.search_status.setVisible(True)
            self.search_list.setVisible(False)
            self.add_search_btn.setVisible(False)
            return
        self.search_status.setVisible(False)
        for item in self._search_results:
            title = item.get("title") or "?"
            yr = f" ({item['year']})" if item.get("year") else ""
            rt = f"  ★ {item['rating']}" if item.get("rating") else ""
            already = f"   ✓ {self.t('trk_already_tracked')}" if self._is_already_tracked(title, item.get("imdb_id", "")) else ""
            self.search_list.addItem(f"{title}{yr}{rt}{already}")
        self.search_list.setCurrentRow(0)
        self.search_list.setVisible(True)
        self.add_search_btn.setVisible(True)

    def _clear_search(self):
        self.search_ed.clear()
        self._search_results = []
        self.search_list.clear()
        self.search_list.setVisible(False)
        self.add_search_btn.setVisible(False)
        self.search_status.setVisible(False)
        self.clear_search_btn.setVisible(False)

    def _add_selected_search_result(self):
        row = self.search_list.currentRow()
        if not (0 <= row < len(self._search_results)):
            return
        item = self._search_results[row]
        self.add_search_btn.setEnabled(False)
        api_key = (self.settings.get("tmdb_api_key") or "").strip()
        job = _Job(tmdb.fetch_tv_details, int(item.get("tmdb_id") or 0), item.get("imdb_id") or "", api_key, self.lang)
        self._jobs.add(job)
        job.sig.done.connect(lambda det, it=item, j=job: self._open_add_config(it, det, j), Qt.QueuedConnection)
        job.sig.failed.connect(lambda _err, it=item, j=job: self._open_add_config(it, {}, j), Qt.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    def _open_add_config(self, item: dict, details: dict, job):
        self._jobs.discard(job)
        if self._closed:
            return
        self.add_search_btn.setEnabled(True)
        det = details or {}
        imdb_id = (det.get("imdb_id") or item.get("imdb_id") or "").strip()
        # Use original/English title when possible so torrent tracker matching is accurate
        name = (det.get("title") or item.get("original_title") or item.get("title") or "").strip()
        seasons_count = int(det.get("seasons") or item.get("seasons") or 0)
        entry = {
            "name": name,
            "imdb": imdb_id,
            "quality": "1080p+",
            "auto_download": False,
            "only_freeleech": False,
            "skip_dovi": True,
            "watched_seasons": [],
            "seasons_count": seasons_count,
            "last_seen_ids": [],
        }
        dlg = _TrackSeriesConfigDialog(entry, self.lang, total_seasons=seasons_count, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        new_entry = dlg.result_entry()
        tracked = self.settings.setdefault("tracked_series", [])
        # Update existing entry if already tracked, else append
        updated = False
        for i, existing in enumerate(tracked):
            same_imdb = imdb_id and (existing.get("imdb") or "").strip().lower() == imdb_id.lower()
            same_name = (existing.get("name") or "").strip().lower() == name.lower()
            if same_imdb or same_name:
                new_entry["last_seen_ids"] = existing.get("last_seen_ids") or []
                tracked[i] = new_entry
                updated = True
                break
        if not updated:
            tracked.append(new_entry)
        config.save_settings(self.settings)
        self._clear_search()
        self._reload()

    def _reload(self):
        self.list_w.clear()
        tracked = self.settings.get("tracked_series") or []
        if not tracked:
            it = QListWidgetItem(self.t("fl_tracked_empty", prov=filelist.provider_label(self.settings)))
            it.setFlags(Qt.NoItemFlags)
            self.list_w.addItem(it)
            self.rem_btn.setEnabled(False)
            self.toggle_btn.setEnabled(False)
            self.edit_btn.setEnabled(False)
            return
        self.rem_btn.setEnabled(True)
        self.toggle_btn.setEnabled(True)
        self.edit_btn.setEnabled(True)
        for trk in tracked:
            auto = "⬇ Auto" if trk.get("auto_download") else "🔔 Notify"
            parts = [f"{trk.get('name', '?')}", f"[{trk.get('quality', '1080p+')}]", f"({auto})"]
            if trk.get("only_freeleech"):
                parts.append("⚡ FL")
            ws_txt = _format_watched_seasons(trk.get("watched_seasons"))
            if ws_txt:
                parts.append("✓ " + self.t("trk_seasons_badge", seasons=ws_txt))
            self.list_w.addItem("   ".join(parts))

    def _edit_selected(self):
        row = self.list_w.currentRow()
        tracked = self.settings.get("tracked_series") or []
        if not (0 <= row < len(tracked)):
            return
        entry = tracked[row]
        dlg = _TrackSeriesConfigDialog(
            entry, self.lang, total_seasons=int(entry.get("seasons_count") or 0), parent=self
        )
        if dlg.exec() == QDialog.Accepted:
            tracked[row] = dlg.result_entry()
            config.save_settings(self.settings)
            self._reload()
            self.list_w.setCurrentRow(row)

    def _toggle_auto(self):
        row = self.list_w.currentRow()
        tracked = self.settings.get("tracked_series") or []
        if 0 <= row < len(tracked):
            tracked[row]["auto_download"] = not bool(tracked[row].get("auto_download"))
            config.save_settings(self.settings)
            self._reload()
            self.list_w.setCurrentRow(row)

    def _remove(self):
        row = self.list_w.currentRow()
        tracked = self.settings.get("tracked_series") or []
        if 0 <= row < len(tracked):
            tracked.pop(row)
            config.save_settings(self.settings)
            self._reload()

    def _open_trailer(self, result: dict, info: dict, settings: dict):
        imdb_id = (result.get("imdb") or "").strip()
        is_tv = bool(_TV_CAT_RE.search(result.get("category", "") + " " + result.get("name", "")))
        clean_title, fallback_yr, _ = tmdb.parse_media_query(result.get("name", ""))
        title = (info or {}).get("title") or clean_title or result.get("name", "")
        year = str((info or {}).get("year") or fallback_yr or "")
        api_key = (settings.get("tmdb_api_key") or "").strip()
        job = _Job(tmdb.fetch_trailer_url, 0, imdb_id, "tv" if is_tv else "movie", api_key, title, year)
        self._jobs.add(job)
        job.sig.done.connect(lambda url: (url and webbrowser.open(url)) if not self._closed else None, Qt.QueuedConnection)
        job.sig.done.connect(lambda *_: self._jobs.discard(job), Qt.QueuedConnection)
        job.sig.failed.connect(lambda *_: self._jobs.discard(job), Qt.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    def _on_finished(self):
        self._closed = True
        _save_dialog_size(self, self.settings, "tracked_series")

    def _check(self):
        self.check_btn.setEnabled(False)
        self.on_check_now(lambda: None if self._closed else self.check_btn.setEnabled(True))


class _TorrentDetailsDialog(QDialog):
    """In-app movie & torrent details modal (poster, IMDb info, cast, genres, stats, 1-click download)."""

    def __init__(self, result: dict, info: dict, settings: dict, lang: str, on_download, on_track=None, parent=None):
        super().__init__(parent)
        t = lambda k, **kw: i18n.tr(lang, k, **kw)
        self.t = t
        self.settings = settings
        self._jobs = set()
        self._closed = False
        self.finished.connect(self._on_finished)
        self.setWindowTitle(t("fl_details_title"))
        _restore_dialog_size(self, settings, "torrent_details", 820, 680)
        info = info or {}
        details_url = result.get("details_url") or (
            f"{filelist.BASE_URL}/details.php?id={result['id']}" if str(result.get("provider", "filelist")) == "filelist" else ""
        )

        root = QVBoxLayout(self)
        root.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(16)
        poster = QLabel("🎬")
        poster.setFixedSize(140, 210)
        poster.setAlignment(Qt.AlignCenter)
        poster.setStyleSheet("background: #16191e; border-radius: 8px; color: #525a66; font-size: 32pt;")
        p_path = info.get("poster_path")
        if p_path and os.path.isfile(p_path):
            pm = QPixmap(p_path)
            if not pm.isNull():
                poster.setText("")
                poster.setPixmap(pm.scaled(140, 210, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
        top.addWidget(poster, 0, Qt.AlignTop)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(6)
        clean_title, fallback_yr, _ = tmdb.parse_media_query(result["name"])
        title_lbl = QLabel(info.get("title") or clean_title or result["name"])
        title_lbl.setWordWrap(True)
        tf = QFont()
        tf.setPointSize(15)
        tf.setBold(True)
        title_lbl.setFont(tf)
        meta_col.addWidget(title_lbl)

        sub_parts = []
        yr = info.get("year") or fallback_yr
        if yr:
            sub_parts.append(str(yr))
        if info.get("rating"):
            sub_parts.append(f"★ {info['rating']}/10")
        if info.get("runtime"):
            sub_parts.append(info["runtime"])
        if sub_parts:
            sub_lbl = QLabel("  •  ".join(sub_parts))
            sub_lbl.setStyleSheet("color: #f0c05a; font-weight: 600; font-size: 10.5pt;")
            meta_col.addWidget(sub_lbl)

        if info.get("genres"):
            g_lbl = QLabel(f"<b>{t('fl_genres')}</b> " + ", ".join(info["genres"]))
            g_lbl.setWordWrap(True)
            g_lbl.setStyleSheet("color: #c2c9d4;")
            meta_col.addWidget(g_lbl)
        if info.get("director"):
            d_lbl = QLabel(f"<b>{t('fl_director')}</b> " + ", ".join(info["director"]))
            d_lbl.setWordWrap(True)
            d_lbl.setStyleSheet("color: #c2c9d4;")
            meta_col.addWidget(d_lbl)
        if info.get("cast"):
            c_lbl = QLabel(f"<b>{t('fl_cast')}</b> " + ", ".join(info["cast"]))
            c_lbl.setWordWrap(True)
            c_lbl.setStyleSheet("color: #c2c9d4;")
            meta_col.addWidget(c_lbl)

        ov_lbl = QLabel(info.get("overview") or t("fl_no_overview"))
        ov_lbl.setWordWrap(True)
        ov_lbl.setStyleSheet("color: #d6dce5; margin-top: 4px;")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("background: transparent;")
        ov_wrap = QWidget()
        ov_lay = QVBoxLayout(ov_wrap)
        ov_lay.setContentsMargins(0, 0, 4, 0)
        ov_lay.addWidget(ov_lbl)
        ov_lay.addStretch()
        scroll.setWidget(ov_wrap)
        meta_col.addWidget(scroll, 1)
        top.addLayout(meta_col, 1)
        root.addLayout(top, 1)

        # Torrent technical info box
        box = QFrame()
        box.setObjectName("details")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(12, 10, 12, 10)
        bl.setSpacing(5)
        rel = QLabel(result["name"])
        rel.setWordWrap(True)
        rel.setTextInteractionFlags(Qt.TextSelectableByMouse)
        rel.setStyleSheet("color: #eef1f5; font-weight: 600; font-size: 9.2pt;")
        bl.addWidget(rel)
        if result.get("small_description"):
            tags = QLabel(f"{t('fl_tags')} {result['small_description']}")
            tags.setWordWrap(True)
            tags.setStyleSheet("color: #9aa4b2; font-size: 8.8pt;")
            bl.addWidget(tags)

        stat_parts = [
            f"{result['size_gb']:.2f} GB",
            f"▲ {result['seeders']} {t('fl_col_seeds')}",
            f"▼ {result.get('leechers', 0)} {t('fl_leechers').rstrip(':')}",
        ]
        if result.get("times_completed"):
            stat_parts.append(f"{t('fl_completed')} {result['times_completed']}")
        if result.get("upload_date"):
            stat_parts.append(f"{t('fl_uploaded')} {result['upload_date']}")
        if result.get("category"):
            stat_parts.append(result["category"])
        badges = []
        if result.get("dovi_no_hdr") or filelist.is_dovi_no_hdr(result.get("name", "")):
            badges.append("⚠ " + t("fl_dovi_warn"))
        if result.get("freeleech"):
            badges.append("FREELEECH")
        if result.get("doubleup"):
            badges.append("2×UP")
        if result.get("internal"):
            badges.append("INTERNAL")
        if badges:
            stat_parts.insert(0, " • ".join(badges))
        st_lbl = QLabel("   |   ".join(stat_parts))
        st_lbl.setWordWrap(True)
        st_lbl.setStyleSheet("color: #9aa4b2; font-size: 8.8pt;")
        bl.addWidget(st_lbl)
        root.addWidget(box)

        # Viewer Reviews (TMDB)
        rev_hdr = QLabel(t("fl_reviews_hdr"))
        rev_hdr.setStyleSheet("font-weight: 600; color: #c2c9d4;")
        root.addWidget(rev_hdr)
        self.rev_scroll = QScrollArea()
        self.rev_scroll.setWidgetResizable(True)
        self.rev_scroll.setMinimumHeight(150)
        self.rev_scroll.setStyleSheet(
            "QScrollArea { background: #121726; border: 1px solid #26314c; border-radius: 12px; }"
        )
        self.rev_wrap = QWidget()
        self.rev_lay = QVBoxLayout(self.rev_wrap)
        self.rev_lay.setContentsMargins(10, 10, 10, 10)
        self.rev_lay.setSpacing(8)
        self.rev_status = QLabel(t("fl_reviews_loading"))
        self.rev_status.setStyleSheet("color: #8a93a0; font-size: 9.2pt;")
        self.rev_lay.addWidget(self.rev_status)
        self.rev_lay.addStretch()
        self.rev_scroll.setWidget(self.rev_wrap)
        root.addWidget(self.rev_scroll, 1)

        btns = QHBoxLayout()
        prov_name = filelist.provider_label(settings)
        if details_url and details_url.startswith(("http://", "https://")):
            web_btn = QPushButton(t("tor_open_page", prov=prov_name))
            web_btn.clicked.connect(lambda: webbrowser.open(details_url))
            btns.addWidget(web_btn)
        trailer_btn = QPushButton(t("trailer_btn"))
        trailer_btn.clicked.connect(lambda: self._open_trailer(result, info, settings))
        btns.addWidget(trailer_btn)
        if on_track and filelist.is_series(result.get("name", ""), result.get("category", "")):
            track_btn = QPushButton(t("fl_track_btn"))
            track_btn.clicked.connect(lambda: on_track(result, info))
            btns.addWidget(track_btn)
        btns.addStretch()
        dl_btn = QPushButton(t("fl_download_btn"))
        dl_btn.setObjectName("playButton")
        dl_btn.clicked.connect(lambda: on_download(result, dl_btn))
        btns.addWidget(dl_btn)
        close_btn = QPushButton(t("close"))
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        root.addLayout(btns)

        imdb_id = (result.get("imdb") or "").strip()
        api_key = (settings.get("tmdb_api_key") or "").strip()
        if imdb_id and api_key:
            is_tv = bool(_TV_CAT_RE.search(result.get("category", "") + " " + result.get("name", "")))
            job = _Job(tmdb.fetch_reviews_by_imdb, imdb_id, api_key, is_tv)
            self._jobs.add(job)
            job.sig.done.connect(lambda revs: None if self._closed else self._render_reviews(revs))
            job.sig.failed.connect(lambda _: None if self._closed else self._render_reviews([]))
            job.sig.done.connect(lambda *_: self._jobs.discard(job))
            job.sig.failed.connect(lambda *_: self._jobs.discard(job))
            QThreadPool.globalInstance().start(job)
        else:
            self.rev_status.setText(t("fl_reviews_none"))

    def _open_trailer(self, result: dict, info: dict, settings: dict):
        imdb_id = (result.get("imdb") or "").strip()
        is_tv = bool(_TV_CAT_RE.search(result.get("category", "") + " " + result.get("name", "")))
        clean_title, fallback_yr, _ = tmdb.parse_media_query(result.get("name", ""))
        title = (info or {}).get("title") or clean_title or result.get("name", "")
        year = str((info or {}).get("year") or fallback_yr or "")
        api_key = (settings.get("tmdb_api_key") or "").strip()
        job = _Job(tmdb.fetch_trailer_url, 0, imdb_id, "tv" if is_tv else "movie", api_key, title, year)
        self._jobs.add(job)
        job.sig.done.connect(lambda url: (url and webbrowser.open(url)) if not self._closed else None, Qt.QueuedConnection)
        job.sig.done.connect(lambda *_: self._jobs.discard(job), Qt.QueuedConnection)
        job.sig.failed.connect(lambda *_: self._jobs.discard(job), Qt.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    def _on_finished(self):
        self._closed = True
        _save_dialog_size(self, self.settings, "torrent_details")

    def _render_reviews(self, reviews):
        if not reviews:
            self.rev_status.setText(self.t("fl_reviews_none"))
            return
        self.rev_status.hide()
        # Insert review cards before the trailing stretch
        for r in reviews:
            card = QFrame()
            card.setStyleSheet("QFrame { background: #171d2e; border: 1px solid #26314c; border-radius: 12px; }")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(5)
            hdr_parts = [r.get("author") or "User"]
            if r.get("rating") is not None:
                hdr_parts.append(f"★ {r['rating']}/10")
            if r.get("date"):
                hdr_parts.append(r["date"])
            hl = QLabel("  •  ".join(hdr_parts))
            hl.setStyleSheet("border: none; background: transparent; color: #f0c05a; font-weight: 600; font-size: 9.2pt;")
            cl.addWidget(hl)
            body = QLabel(r.get("content") or "")
            body.setWordWrap(True)
            body.setStyleSheet("border: none; background: transparent; color: #e2e6ee; font-size: 9.5pt;")
            cl.addWidget(body)
            self.rev_lay.insertWidget(self.rev_lay.count() - 1, card)


class _TorrentCard(QFrame):
    """Single styled movie/series result card with poster, IMDb rating, badges and Download button."""

    def __init__(self, result: dict, dl_text: str, details_text: str, details_tip: str, on_download, on_details,
                 rec_text: str = "", theme_id: str = "default", lang: str = "ro", parent=None):
        super().__init__(parent)
        self.result = result
        self.meta_info = None
        self._on_details = on_details
        c = themes.theme_tokens(theme_id)
        self.setObjectName("flCard")
        self.setStyleSheet(
            f"QFrame#flCard {{ background: {c['card']}; border: 1px solid {c['card_border']}; border-radius: 15px; }}"
            f"QFrame#flCard:hover {{ border-color: {c['card_hover_border']}; background: {c['card_hover']}; }}"
        )

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 14, 10)
        row.setSpacing(13)

        self.poster = QLabel("🎬")
        self.poster.setFixedSize(62, 92)
        self.poster.setAlignment(Qt.AlignCenter)
        self.poster.setStyleSheet(
            f"background: {c['input_bg']}; border: 1px solid {c['card_border']}; border-radius: 10px; color: {c['muted']}; font-size: 20pt;"
        )
        self.poster.setCursor(Qt.PointingHandCursor)
        self.poster.setToolTip(details_tip)
        self.poster.mousePressEvent = lambda _: self._open_details()
        row.addWidget(self.poster, 0, Qt.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(3)
        col.setContentsMargins(0, 2, 0, 2)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        clean_title, year, _ = tmdb.parse_media_query(result["name"])
        self.title_lbl = QLabel(clean_title or result["name"])
        tf = QFont()
        tf.setPointSize(11)
        tf.setBold(True)
        self.title_lbl.setFont(tf)
        self.title_lbl.setStyleSheet(f"color: {c['text']};")
        self.title_lbl.setCursor(Qt.PointingHandCursor)
        self.title_lbl.setToolTip(details_tip)
        self.title_lbl.mousePressEvent = lambda _: self._open_details()
        title_row.addWidget(self.title_lbl)

        self.meta_lbl = QLabel(year or "")
        self.meta_lbl.setStyleSheet("color: #f0c05a; font-weight: 600;")
        title_row.addWidget(self.meta_lbl)
        title_row.addStretch()
        col.addLayout(title_row)

        self.release_lbl = QLabel(result["name"])
        self.release_lbl.setStyleSheet(f"color: {c['muted']}; font-size: 8.8pt;")
        self.release_lbl.setWordWrap(False)
        col.addWidget(self.release_lbl)

        self.overview_lbl = QLabel("")
        self.overview_lbl.setStyleSheet(f"color: {c['muted']}; font-size: 8.5pt;")
        self.overview_lbl.hide()
        col.addWidget(self.overview_lbl)

        badges = QHBoxLayout()
        badges.setSpacing(6)
        if rec_text:
            rec = QLabel("⭐ " + rec_text)
            rec.setStyleSheet(
                "background: #163a5f; color: #7dd3fc; border: 1px solid #38bdf8; border-radius: 9px; padding: 2px 8px; "
                "font-size: 8pt; font-weight: 700;"
            )
            badges.addWidget(rec)
        if result.get("dovi_no_hdr") or filelist.is_dovi_no_hdr(result.get("name", "")):
            dv = QLabel(i18n.tr(lang, "fl_dovi_warn"))
            dv.setObjectName("doviWarnBadge")
            dv.setToolTip(i18n.tr(lang, "fl_dovi_tip"))
            badges.addWidget(dv)
        if result.get("freeleech"):
            fl = QLabel("FREELEECH")
            fl.setStyleSheet(
                "background: #423012; color: #fcd34d; border: 1px solid #f59e0b; border-radius: 9px; padding: 2px 8px; "
                "font-size: 8pt; font-weight: 700;"
            )
            badges.addWidget(fl)
        for text, style in (
            (f"{result['size_gb']:.2f} GB", "background: #232c45; color: #dbe5ff; border: 1px solid #354266;"),
            (f"▲ {result['seeders']}", "background: #133827; color: #4ade80; border: 1px solid #22c55e; font-weight: 600;"),
            (result.get("category") or "", "background: #272145; color: #c4b5fd; border: 1px solid #4c3d82;"),
        ):
            if not text:
                continue
            b = QLabel(text)
            b.setStyleSheet(f"{style} border-radius: 9px; padding: 2px 8px; font-size: 8.2pt;")
            badges.addWidget(b)
        badges.addStretch()
        col.addLayout(badges)
        row.addLayout(col, 1)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(5)
        self.dl_btn = QPushButton(dl_text)
        self.dl_btn.setObjectName("playButton")
        self.dl_btn.setMinimumHeight(32)
        self.dl_btn.setMinimumWidth(94)
        self.dl_btn.clicked.connect(lambda: on_download(result, self.dl_btn))
        btn_col.addWidget(self.dl_btn)

        self.details_btn = QPushButton(details_text)
        self.details_btn.setMinimumHeight(28)
        self.details_btn.setMinimumWidth(94)
        self.details_btn.setToolTip(details_tip)
        self.details_btn.clicked.connect(self._open_details)
        btn_col.addWidget(self.details_btn)
        row.addLayout(btn_col)

    def _open_details(self):
        self._on_details(self.result, self.meta_info)

    def apply_meta(self, info: dict):
        if not info:
            return
        self.meta_info = info
        if info.get("title"):
            self.title_lbl.setText(info["title"])
        parts = []
        if info.get("year"):
            parts.append(str(info["year"]))
        if info.get("rating"):
            parts.append(f"★ {info['rating']}/10")
        if parts:
            self.meta_lbl.setText("  •  ".join(parts))
        ov = (info.get("overview") or "").strip()
        if ov:
            if len(ov) > 135:
                ov = ov[:132].rstrip() + "…"
            self.overview_lbl.setText(ov)
            self.overview_lbl.show()
        poster_path = info.get("poster_path")
        if poster_path and os.path.isfile(poster_path):
            pm = QPixmap(poster_path)
            if not pm.isNull():
                self.poster.setText("")
                self.poster.setPixmap(
                    pm.scaled(62, 92, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                )


class FileListDialog(QDialog):
    def __init__(self, settings, lang, parent=None, initial_query="", embedded: bool = False):
        super().__init__(parent)
        self.settings = settings
        self.lang = lang
        self._embedded = embedded
        self.pool = QThreadPool.globalInstance()
        self._jobs = set()
        self._closed = False
        self._search_gen = 0
        self._all_results = []
        self._page = 1
        self._page_size = 20
        self.finished.connect(self._mark_closed)
        t = lambda k, **kw: i18n.tr(self.lang, k, **kw)
        self.t = t

        self._prov_label = filelist.provider_label(settings)
        self.setWindowTitle(t("tor_title_prov", prov=self._prov_label))
        if embedded:
            self.setWindowFlags(Qt.Widget)
        else:
            _restore_dialog_size(self, settings, "filelist", 1180, 760)

        root = QVBoxLayout(self)
        if embedded:
            root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        bar = QHBoxLayout()
        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText(t("fl_search_ph"))
        self.query_edit.returnPressed.connect(lambda: self._do_search(mode="search"))
        bar.addWidget(self.query_edit, 1)

        self.cat_combo = QComboBox()
        for key, label_key in (
            ("video", "fl_cat_video"),
            ("movies_hd", "fl_cat_movies_hd"),
            ("movies_4k", "fl_cat_movies_4k"),
            ("series_hd", "fl_cat_series_hd"),
            ("series_4k", "fl_cat_series_4k"),
            ("sport", "fl_cat_sport"),
            ("docs", "fl_cat_docs"),
            ("shows", "fl_cat_shows"),
            ("all", "fl_cat_all"),
        ):
            self.cat_combo.addItem(t(label_key), key)
        bar.addWidget(self.cat_combo)

        self.search_btn = QPushButton(t("fl_search_btn"))
        self.search_btn.setObjectName("playButton")
        self.search_btn.clicked.connect(lambda: self._do_search(mode="search"))
        bar.addWidget(self.search_btn)

        self.popular_btn = QPushButton(t("fl_popular_btn"))
        self.popular_btn.clicked.connect(lambda: self._do_search(mode="popular"))
        bar.addWidget(self.popular_btn)

        self.latest_btn = QPushButton(t("fl_latest_btn"))
        self.latest_btn.clicked.connect(lambda: self._do_search(mode="latest"))
        bar.addWidget(self.latest_btn)
        root.addLayout(bar)

        filt = QHBoxLayout()
        filt.setSpacing(10)
        self.qual_combo = QComboBox()
        for qval, qkey in (
            ("all", "fl_qual_all"),
            ("1080p+", "fl_qual_1080"),
            ("4k", "fl_qual_4k"),
        ):
            self.qual_combo.addItem(t(qkey), qval)
        self.qual_combo.currentIndexChanged.connect(self._apply_filters)
        filt.addWidget(self.qual_combo)

        self.fl_only_check = QCheckBox(t("fl_only_fl"))
        self.fl_only_check.toggled.connect(self._apply_filters)
        self.fl_only_check.setVisible(filelist.active_provider(settings) not in ("yts", "1337x"))
        filt.addWidget(self.fl_only_check)
        filt.addStretch()

        self.tracked_btn = QPushButton()
        self.tracked_btn.clicked.connect(self._open_tracked_manager)
        self._update_tracked_btn()
        filt.addWidget(self.tracked_btn)
        root.addLayout(filt)

        c = themes.theme_tokens(settings.get("ui_theme", "default"))
        self.list_widget = QListWidget()
        self.list_widget.setSpacing(7)
        self.list_widget.setStyleSheet(
            f"QListWidget {{ background: {c['input_bg']}; border: 1px solid {c['card_border']}; border-radius: 16px; padding: 6px; }}"
            "QListWidget::item { background: transparent; border: none; }"
            "QListWidget::item:selected { background: transparent; }"
        )
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list_widget.itemDoubleClicked.connect(self._double_clicked)
        root.addWidget(self.list_widget, 1)

        bottom = QHBoxLayout()
        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color: #9aa4b2;")
        bottom.addWidget(self.status_lbl, 1)
        self.prev_btn = QPushButton("◀")
        self.prev_btn.setFixedWidth(40)
        self.prev_btn.setEnabled(False)
        self.prev_btn.clicked.connect(lambda: self._go_page(self._page - 1))
        self.page_combo = QComboBox()
        self.page_combo.setMinimumWidth(115)
        self.page_combo.setVisible(False)
        self.page_combo.currentIndexChanged.connect(self._on_page_picked)
        self.next_btn = QPushButton("▶")
        self.next_btn.setFixedWidth(40)
        self.next_btn.setEnabled(False)
        self.next_btn.clicked.connect(lambda: self._go_page(self._page + 1))
        bottom.addWidget(self.prev_btn)
        bottom.addWidget(self.page_combo)
        bottom.addWidget(self.next_btn)
        bottom.addSpacing(12)
        close_btn = QPushButton(t("close"))
        close_btn.clicked.connect(self.reject)
        close_btn.setVisible(not embedded)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        if initial_query:
            self.query_edit.setText(initial_query)
            QTimer.singleShot(50, lambda: self._do_search(mode="search"))
        else:
            QTimer.singleShot(50, lambda: self._do_search(mode="latest"))

    def search_for(self, query: str):
        q = (query or "").strip()
        self.query_edit.setText(q)
        self._do_search(mode="search" if q else "latest")

    def _mark_closed(self):
        self._closed = True
        self._search_gen += 1
        if not self._embedded:
            _save_dialog_size(self, self.settings, "filelist")

    def _run(self, fn, *args, done=None, failed=None):
        job = _Job(fn, *args)
        self._jobs.add(job)
        cleanup = lambda *_: self._jobs.discard(job)
        if done:
            job.sig.done.connect(lambda res, cb=done: None if self._closed else cb(res), Qt.QueuedConnection)
        if failed:
            job.sig.failed.connect(lambda msg, cb=failed: None if self._closed else cb(msg), Qt.QueuedConnection)
        job.sig.done.connect(cleanup, Qt.QueuedConnection)
        job.sig.failed.connect(cleanup, Qt.QueuedConnection)
        self.pool.start(job)

    def _set_status(self, text, error=False):
        self.status_lbl.setText(text)
        self.status_lbl.setStyleSheet("color: #ff6b6b;" if error else "color: #9aa4b2;")

    def _do_search(self, mode="search"):
        if not filelist.is_configured(self.settings):
            self._set_status(filelist.not_configured_hint(self.settings, self.lang), error=True)
            return
        query = self.query_edit.text().strip() if mode == "search" else ""
        cat = self.cat_combo.currentData() or "video"
        self._search_gen += 1
        gen = self._search_gen
        self.search_btn.setEnabled(False)
        self.popular_btn.setEnabled(False)
        self.latest_btn.setEnabled(False)
        self._set_status(self.t("tor_searching_prov", prov=self._prov_label))

        def done(results):
            if gen != self._search_gen:
                return
            self.search_btn.setEnabled(True)
            self.popular_btn.setEnabled(True)
            self.latest_btn.setEnabled(True)
            self._all_results = results or []
            self._page = 1
            self._render_page()

        def failed(msg):
            if gen != self._search_gen:
                return
            self.search_btn.setEnabled(True)
            self.popular_btn.setEnabled(True)
            self.latest_btn.setEnabled(True)
            self._set_status(msg, error=True)

        if mode == "popular":
            self._run(filelist.popular_provider, self.settings, cat, done=done, failed=failed)
        else:
            self._run(filelist.search_provider, query, self.settings, cat, done=done, failed=failed)

    def _apply_filters(self):
        self._page = 1
        self._render_page()

    def _filtered_results(self):
        qual = self.qual_combo.currentData() or "all"
        fl_only = self.fl_only_check.isChecked()
        return filelist.filter_results(self._all_results, quality=qual, freeleech_only=fl_only)

    def _on_page_picked(self):
        p = self.page_combo.currentData()
        if p:
            self._go_page(int(p))

    def _go_page(self, p: int):
        filtered = self._filtered_results()
        total_pages = max(1, (len(filtered) + self._page_size - 1) // self._page_size)
        p = max(1, min(p, total_pages))
        if p == self._page:
            return
        self._page = p
        self._render_page()

    def _render_page(self):
        self._search_gen += 1
        gen = self._search_gen
        filtered = self._filtered_results()
        total = len(filtered)
        total_pages = max(1, (total + self._page_size - 1) // self._page_size)
        self._page = max(1, min(self._page, total_pages))
        start = (self._page - 1) * self._page_size
        page_items = filtered[start:start + self._page_size]
        rec_id = filelist.pick_recommended_id(filtered)

        self.prev_btn.setEnabled(self._page > 1)
        self.next_btn.setEnabled(self._page < total_pages)
        self.page_combo.setVisible(bool(total))
        self.page_combo.blockSignals(True)
        self.page_combo.clear()
        for pn in range(1, total_pages + 1):
            self.page_combo.addItem(self.t("page_of", p=pn, total=total_pages), pn)
        self.page_combo.setCurrentIndex(max(0, self._page - 1))
        self.page_combo.blockSignals(False)

        self.list_widget.clear()
        self.list_widget.scrollToTop()
        cards_by_key = {}
        for r in page_items:
            card = _TorrentCard(
                r, self.t("fl_download_btn"), self.t("fl_details_btn"), self.t("fl_details_tip"),
                self._download_result, self._show_details,
                rec_text=self.t("fl_recommended") if r["id"] == rec_id else "",
                theme_id=self.settings.get("ui_theme", "default"),
                lang=self.lang,
                parent=self.list_widget,
            )
            item = QListWidgetItem(self.list_widget)
            item.setSizeHint(QSize(0, 122))
            item.setData(Qt.UserRole, r)
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, card)

            imdb_id = (r.get("imdb") or "").strip()
            is_tv = bool(_TV_CAT_RE.search(r.get("category", "") + " " + r.get("name", "")))
            key = ("imdb", imdb_id, is_tv) if imdb_id else ("name", r["name"], is_tv)
            cards_by_key.setdefault(key, []).append(card)

        self._set_status(self.t("fl_found", n=total) if total else self.t("fl_no_results"))

        api_key = self.settings.get("tmdb_api_key", "")
        for key, cards in cards_by_key.items():
            kind, ident, is_tv = key

            def fetch_one(k=kind, i=ident, tv=is_tv):
                if k == "imdb":
                    return tmdb.fetch_by_imdb(i, is_tv=tv, api_key=api_key, ui_lang=self.lang)
                return tmdb.fetch_info(i, api_key=api_key, ui_lang=self.lang)

            def on_meta(info, target_cards=cards, g=gen):
                if self._closed or g != self._search_gen or not info:
                    return
                for c in target_cards:
                    try:
                        c.apply_meta(info)
                    except RuntimeError:
                        pass

            self._run(fetch_one, done=on_meta)

    def _update_tracked_btn(self):
        n = len(self.settings.get("tracked_series") or [])
        self.tracked_btn.setText(self.t("fl_tracked_btn", n=n))

    def _track_series(self, result: dict, info: dict):
        clean_title, _, _ = tmdb.parse_media_query(result.get("name", ""))
        name = (info or {}).get("title") or clean_title or result.get("name", "")
        imdb = (result.get("imdb") or "").strip()
        tracked = self.settings.setdefault("tracked_series", [])
        if any((imdb and trk.get("imdb") == imdb) or trk.get("name", "").lower() == name.lower() for trk in tracked):
            self._set_status(self.t("fl_tracked_exists", name=name))
            return
        qual = self.qual_combo.currentData() or "1080p+"
        if qual not in ("1080p+", "4k"):
            qual = "1080p+"
        tracked.append({
            "name": name,
            "imdb": imdb,
            "quality": qual,
            "auto_download": True,
            "last_seen_ids": [result["id"]],
        })
        config.save_settings(self.settings)
        self._update_tracked_btn()
        self._set_status(self.t("fl_tracked_added", name=name))

    def _open_tracked_manager(self):
        def check_now(done_cb):
            self._set_status(self.t("tor_searching_prov", prov=self._prov_label))
            self._run(
                filelist.check_tracked_series, self.settings,
                done=lambda found: (
                    done_cb(),
                    self._set_status(
                        self.t("notify_new_ep", prov=self._prov_label, name=found[0]["torrent"]["name"]) if found else self.t("fl_no_results")
                    ),
                ),
                failed=lambda msg: (done_cb(), self._set_status(msg, error=True)),
            )

        _TrackedSeriesDialog(self.settings, self.lang, check_now, parent=self).exec()
        self._update_tracked_btn()

    def _show_details(self, r: dict, info: dict):
        _TorrentDetailsDialog(
            r, info, self.settings, self.lang, self._download_result, on_track=self._track_series, parent=self
        ).exec()

    def _double_clicked(self, item):
        r = item.data(Qt.UserRole)
        w = self.list_widget.itemWidget(item)
        btn = w.dl_btn if isinstance(w, _TorrentCard) else None
        if r:
            self._download_result(r, btn)

    def _download_result(self, r: dict, btn=None):
        save_dir = filelist.resolve_save_dir(r.get("name", ""), r.get("category", ""), self.settings)
        need_gb = float(r.get("size_gb") or 0)
        if need_gb > 0:
            ok_space, free_gb = config.check_disk_space(save_dir, need_gb)
            if not ok_space:
                ans = QMessageBox.question(
                    self,
                    self.t("low_space_title"),
                    self.t("low_space_msg", dir=save_dir or "Downloads", free=free_gb, need=need_gb),
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if ans != QMessageBox.Yes:
                    return
        if btn:
            btn.setEnabled(False)
        self._set_status(self.t("status_downloading"))

        def done(res):
            _, target = res
            if btn:
                try:
                    btn.setEnabled(True)
                except RuntimeError:
                    pass
            self._set_status(self.t("status_torrent_opened", name=os.path.basename(target)))

        def failed(msg):
            if btn:
                try:
                    btn.setEnabled(True)
                except RuntimeError:
                    pass
            self._set_status(msg, error=True)
            QMessageBox.warning(self, self.t("tor_title_prov", prov=self._prov_label), msg)

        self._run(filelist.download_result, r, self.settings, None, None, save_dir, done=done, failed=failed)
