"""Popular Now dialog: browse Trending, Netflix, Disney+, Max (HBO), Prime Video, Apple TV+, SkyShowtime."""
from concurrent.futures import ThreadPoolExecutor
import os
import webbrowser

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout,
)

from .. import config, filelist, i18n, themes, tmdb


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


class _PopularCard(QFrame):
    def __init__(
        self, item: dict, find_text: str, trailer_text: str,
        on_find_fl, on_trailer, theme_id: str = "default",
        in_watchlist: bool = False, wl_add_text: str = "+ Watchlist",
        wl_added_text: str = "✓ Watchlist", on_toggle_wl=None, parent=None,
    ):
        super().__init__(parent)
        self.item = item
        self._wl_add_text = wl_add_text
        self._wl_added_text = wl_added_text
        c = themes.theme_tokens(theme_id)
        self.setObjectName("popCard")
        self.setStyleSheet(
            f"QFrame#popCard {{ background: {c['card']}; border: 1px solid {c['card_border']}; border-radius: 15px; }}"
            f"QFrame#popCard:hover {{ border-color: {c['pop_hover_border']}; background: {c['card_hover']}; }}"
        )

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 14, 10)
        row.setSpacing(13)

        self.poster = QLabel("🎬")
        self.poster.setFixedSize(64, 96)
        self.poster.setAlignment(Qt.AlignCenter)
        self.poster.setStyleSheet(
            f"background: {c['input_bg']}; border: 1px solid {c['card_border']}; border-radius: 10px; color: {c['muted']}; font-size: 20pt;"
        )
        row.addWidget(self.poster, 0, Qt.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(4)
        col.setContentsMargins(0, 2, 0, 2)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_lbl = QLabel(item.get("title") or "")
        tf = QFont()
        tf.setPointSize(11)
        tf.setBold(True)
        title_lbl.setFont(tf)
        title_lbl.setStyleSheet(f"color: {c['text']};")
        title_row.addWidget(title_lbl)

        parts = []
        if item.get("year"):
            parts.append(str(item["year"]))
        if item.get("rating"):
            parts.append(f"★ {item['rating']}/10")
        meta_lbl = QLabel("  •  ".join(parts))
        meta_lbl.setStyleSheet("color: #f0c05a; font-weight: 600;")
        title_row.addWidget(meta_lbl)

        self.status_badge = QLabel("")
        self.status_badge.hide()
        title_row.addWidget(self.status_badge)
        title_row.addStretch()
        col.addLayout(title_row)

        ov = (item.get("overview") or "").strip()
        if len(ov) > 210:
            ov = ov[:207].rstrip() + "…"
        ov_lbl = QLabel(ov)
        ov_lbl.setWordWrap(True)
        ov_lbl.setStyleSheet(f"color: {c['muted']}; font-size: 8.8pt;")
        col.addWidget(ov_lbl)
        col.addStretch()
        row.addLayout(col, 1)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(5)
        btn = QPushButton(find_text)
        btn.setObjectName("playButton")
        btn.setMinimumHeight(32)
        btn.setMinimumWidth(128)
        btn.clicked.connect(lambda: on_find_fl(item))
        btn_col.addWidget(btn)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(5)
        tr_btn = QPushButton(trailer_text)
        tr_btn.setMinimumHeight(28)
        tr_btn.clicked.connect(lambda: on_trailer(item))
        sub_row.addWidget(tr_btn)

        self.wl_btn = QPushButton(wl_added_text if in_watchlist else wl_add_text)
        self.wl_btn.setMinimumHeight(28)
        self.wl_btn.setCheckable(True)
        self.wl_btn.setChecked(bool(in_watchlist))
        if in_watchlist:
            self.wl_btn.setStyleSheet("border-color: #22c55e; color: #4ade80;")
        if on_toggle_wl:
            self.wl_btn.clicked.connect(lambda: on_toggle_wl(item, self))
        sub_row.addWidget(self.wl_btn)
        btn_col.addLayout(sub_row)
        row.addLayout(btn_col)

    def set_in_watchlist(self, added: bool):
        self.wl_btn.blockSignals(True)
        self.wl_btn.setChecked(bool(added))
        self.wl_btn.setText(self._wl_added_text if added else self._wl_add_text)
        self.wl_btn.setStyleSheet("border-color: #22c55e; color: #4ade80;" if added else "")
        self.wl_btn.blockSignals(False)

    def set_release_status(self, info: dict, t_fn):
        st = (info or {}).get("status") or ""
        dt = (info or {}).get("date") or ""
        if st == "streaming":
            self.status_badge.setText(t_fn("rel_streaming"))
            self.status_badge.setStyleSheet(
                "background: #133827; color: #4ade80; border: 1px solid #22c55e; "
                "border-radius: 9px; padding: 2px 8px; font-size: 8pt; font-weight: 700;"
            )
            self.status_badge.show()
        elif st == "cinema":
            self.status_badge.setText(t_fn("rel_cinema"))
            self.status_badge.setStyleSheet(
                "background: #422b12; color: #fbbf24; border: 1px solid #f59e0b; "
                "border-radius: 9px; padding: 2px 8px; font-size: 8pt; font-weight: 700;"
            )
            self.status_badge.show()
        elif st == "upcoming":
            lbl = t_fn("rel_upcoming") + (f" ({dt})" if dt else "")
            self.status_badge.setText(lbl)
            self.status_badge.setStyleSheet(
                "background: #2b1f4a; color: #c4b5fd; border: 1px solid #8b5cf6; "
                "border-radius: 9px; padding: 2px 8px; font-size: 8pt; font-weight: 700;"
            )
            self.status_badge.show()

    def set_poster_path(self, path: str):
        if path and os.path.isfile(path):
            pm = QPixmap(path)
            if not pm.isNull():
                self.poster.setText("")
                self.poster.setPixmap(
                    pm.scaled(64, 96, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                )


class PopularDialog(QDialog):
    def __init__(self, settings, lang, on_search_filelist, parent=None, embedded: bool = False, on_watchlist_changed=None):
        super().__init__(parent)
        self.settings = settings
        self.lang = lang
        self.on_search_filelist = on_search_filelist
        self.on_watchlist_changed = on_watchlist_changed
        self._embedded = embedded
        self.pool = QThreadPool.globalInstance()
        self._jobs = set()
        self._closed = False
        self._gen = 0
        self._page = 1
        self.finished.connect(self._mark_closed)
        t = lambda k, **kw: i18n.tr(self.lang, k, **kw)
        self.t = t

        self.setWindowTitle(t("popular_title"))
        if embedded:
            self.setWindowFlags(Qt.Widget)
        else:
            sz = (settings.get("dialog_sizes") or {}).get("popular")
            if isinstance(sz, list) and len(sz) == 2 and sz[0] >= 480 and sz[1] >= 360:
                self.resize(int(sz[0]), int(sz[1]))
            else:
                self.resize(1180, 760)

        root = QVBoxLayout(self)
        if embedded:
            root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.source_combo = QComboBox()
        for key, (label, _) in tmdb.STREAMING_PROVIDERS.items():
            disp = t("popular_trending") if key == "trending" else label
            self.source_combo.addItem(disp, key)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        bar.addWidget(self.source_combo)

        self.foryou_btn = QPushButton(t("popular_foryou"))
        self.foryou_btn.setObjectName("filterPill")
        self.foryou_btn.setCheckable(True)
        self.foryou_btn.setProperty("active", False)
        self.foryou_btn.setCursor(Qt.PointingHandCursor)
        self.foryou_btn.toggled.connect(self._on_foryou_toggled)
        bar.addWidget(self.foryou_btn)

        self.type_combo = QComboBox()
        self.type_combo.addItem(t("popular_movies"), "movie")
        self.type_combo.addItem(t("popular_series"), "tv")
        self.type_combo.currentIndexChanged.connect(self._reset_and_load)
        bar.addWidget(self.type_combo)

        self.genre_combo = QComboBox()
        for gkey, _, _ in tmdb.POPULAR_GENRES:
            lbl = t("genre_all") if not gkey else t(f"genre_{gkey}")
            self.genre_combo.addItem(lbl, gkey)
        self.genre_combo.currentIndexChanged.connect(self._reset_and_load)
        bar.addWidget(self.genre_combo)

        self._prov_label = filelist.provider_label(settings)
        self.only_fl_check = QCheckBox(t("popular_only_prov", prov=self._prov_label))
        self.only_fl_check.toggled.connect(self._reset_and_load)
        bar.addWidget(self.only_fl_check)

        self.refresh_btn = QPushButton(t("refresh"))
        self.refresh_btn.clicked.connect(self._load)
        bar.addWidget(self.refresh_btn)
        bar.addStretch()
        root.addLayout(bar)

        c = themes.theme_tokens(settings.get("ui_theme", "default"))
        self.list_widget = QListWidget()
        self.list_widget.setSpacing(7)
        self.list_widget.setStyleSheet(
            f"QListWidget {{ background: {c['input_bg']}; border: 1px solid {c['card_border']}; border-radius: 16px; padding: 6px; }}"
            "QListWidget::item { background: transparent; border: none; }"
            "QListWidget::item:selected { background: transparent; }"
        )
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollPerPixel)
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
        self.page_combo.setMinimumWidth(110)
        for pn in range(1, 21):
            self.page_combo.addItem(t("page_num", p=pn), pn)
        self.page_combo.currentIndexChanged.connect(self._on_page_picked)
        self.next_btn = QPushButton("▶")
        self.next_btn.setFixedWidth(40)
        self.next_btn.clicked.connect(lambda: self._go_page(self._page + 1))
        bottom.addWidget(self.prev_btn)
        bottom.addWidget(self.page_combo)
        bottom.addWidget(self.next_btn)
        bottom.addSpacing(12)
        close_btn = QPushButton(t("close"))
        close_btn.clicked.connect(self.accept)
        close_btn.setVisible(not embedded)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        QTimer.singleShot(50, self._load)

    def _mark_closed(self):
        self._closed = True
        self._gen += 1
        if not self._embedded and self.width() >= 480 and self.height() >= 360:
            self.settings.setdefault("dialog_sizes", {})["popular"] = [self.width(), self.height()]
            try:
                config.save_settings(self.settings)
            except OSError:
                pass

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

    def _on_source_changed(self):
        if self.foryou_btn.isChecked():
            self.foryou_btn.blockSignals(True)
            self.foryou_btn.setChecked(False)
            self.foryou_btn.setProperty("active", False)
            self.foryou_btn.style().unpolish(self.foryou_btn)
            self.foryou_btn.style().polish(self.foryou_btn)
            self.foryou_btn.blockSignals(False)
        self._reset_and_load()

    def _on_foryou_toggled(self, checked: bool):
        self.foryou_btn.setProperty("active", bool(checked))
        self.foryou_btn.style().unpolish(self.foryou_btn)
        self.foryou_btn.style().polish(self.foryou_btn)
        self._reset_and_load()

    def _reset_and_load(self):
        self._page = 1
        self._load()

    def _on_page_picked(self):
        p = self.page_combo.currentData()
        if p:
            self._go_page(int(p))

    def _go_page(self, p: int):
        p = max(1, min(p, 20))
        if p == self._page:
            return
        self._page = p
        self._load()

    def _load(self):
        is_foryou = self.foryou_btn.isChecked()
        source = "foryou" if is_foryou else (self.source_combo.currentData() or "trending")
        mtype = self.type_combo.currentData() or "movie"
        genre = self.genre_combo.currentData() or ""
        only_fl = self.only_fl_check.isChecked()
        self.type_combo.setEnabled(not is_foryou)
        api_key = (self.settings.get("tmdb_api_key") or "").strip()
        self._gen += 1
        gen = self._gen
        page = self._page
        self.refresh_btn.setEnabled(False)
        self.prev_btn.setEnabled(not is_foryou and page > 1)
        self.page_combo.setVisible(not is_foryou)
        self.page_combo.blockSignals(True)
        self.page_combo.setCurrentIndex(max(0, page - 1))
        self.page_combo.blockSignals(False)
        self._set_status(self.t("popular_loading"))

        def done(items):
            if gen != self._gen:
                return
            self.refresh_btn.setEnabled(True)
            self.next_btn.setEnabled(not is_foryou and (len(items) >= 15 or only_fl) and page < 20)
            self.list_widget.clear()
            self.list_widget.scrollToTop()
            wl_keys = {str(x.get("key") or "") for x in (self.settings.get("watchlist") or [])}
            for it in items:
                card = _PopularCard(
                    it, self.t("popular_find_prov", prov=self._prov_label), self.t("trailer_btn"),
                    self._find_on_fl, self._open_trailer,
                    theme_id=self.settings.get("ui_theme", "default"),
                    in_watchlist=str(it.get("key") or "") in wl_keys,
                    wl_add_text=self.t("wl_add_btn"),
                    wl_added_text=self.t("wl_added_btn"),
                    on_toggle_wl=self._toggle_watchlist,
                    parent=self.list_widget,
                )
                row = QListWidgetItem(self.list_widget)
                row.setSizeHint(QSize(0, 122))
                self.list_widget.addItem(row)
                self.list_widget.setItemWidget(row, card)

                cached = tmdb.cached_tmdb_poster_path(it["key"])
                if cached:
                    card.set_poster_path(cached)
                elif it.get("poster_url"):
                    def dl_poster(k=it["key"], u=it["poster_url"]):
                        return tmdb.download_popular_poster(k, u)

                    def on_p(p, c=card, g=gen):
                        if not self._closed and g == self._gen and p:
                            try:
                                c.set_poster_path(p)
                            except RuntimeError:
                                pass

                    self._run(dl_poster, done=on_p)

                if it.get("_rel"):
                    card.set_release_status(it["_rel"], self.t)
                else:
                    def get_rel(item=it, src=source, key=api_key):
                        return tmdb.fetch_release_status(
                            item.get("tmdb_id"),
                            item.get("media_type", mtype),
                            key,
                            item.get("release_date") or "",
                            source=src,
                        )

                    def on_rel(rinfo, c=card, g=gen):
                        if not self._closed and g == self._gen and rinfo:
                            try:
                                c.set_release_status(rinfo, self.t)
                            except RuntimeError:
                                pass

                    self._run(get_rel, done=on_rel)

            empty_key = "popular_foryou_empty" if is_foryou else "popular_empty"
            self._set_status(self.t("popular_count", n=len(items)) if items else self.t(empty_key))

        def failed(msg):
            if gen != self._gen:
                return
            self.refresh_btn.setEnabled(True)
            self._set_status(msg, error=True)

        settings_snap = dict(self.settings)

        def fetch_work():
            if is_foryou:
                history = list(settings_snap.get("recent") or []) + list(reversed(settings_snap.get("watched") or []))
                items = tmdb.fetch_recommendations(history, api_key, self.lang)
                if genre:
                    filtered_g = []
                    for it in items:
                        gid = tmdb.genre_id_for(genre, it.get("media_type", "movie"))
                        if gid is None or gid in (it.get("genre_ids") or []):
                            filtered_g.append(it)
                    items = filtered_g
            else:
                items = tmdb.fetch_popular(source, mtype, api_key, self.lang, "RO", page, genre=genre)

            if only_fl and items:
                fl_ready = filelist.is_configured(settings_snap)

                def _check_one(it):
                    rel = tmdb.fetch_release_status(
                        it.get("tmdb_id"), it.get("media_type", mtype),
                        api_key, it.get("release_date") or "", source=source,
                    )
                    it = dict(it)
                    it["_rel"] = rel
                    if rel.get("status") in ("upcoming", "cinema"):
                        return None
                    if fl_ready:
                        imdb = (it.get("imdb_id") or "").strip()
                        if not imdb and it.get("tmdb_id") and api_key:
                            imdb = tmdb.fetch_imdb_id(it["tmdb_id"], it.get("media_type", mtype), api_key)
                            if imdb:
                                it["imdb_id"] = imdb
                        q_title = it.get("search_title") or it.get("title") or ""
                        if not filelist.is_available_on_filelist(q_title, imdb, it.get("media_type", mtype), settings_snap):
                            return None
                    return it

                with ThreadPoolExecutor(max_workers=4) as ex:
                    checked = list(ex.map(_check_one, items))
                items = [x for x in checked if x is not None]
            return items

        self._run(fetch_work, done=done, failed=failed)

    def _open_trailer(self, item: dict):
        api_key = (self.settings.get("tmdb_api_key") or "").strip()
        tid = item.get("tmdb_id")
        if not tid:
            key = str(item.get("key") or "")
            if "_" in key and key.split("_", 1)[1].isdigit():
                tid = int(key.split("_", 1)[1])
        self._set_status(self.t("popular_loading"))

        def done(url):
            self._set_status("")
            if url:
                webbrowser.open(url)
            else:
                self._set_status(self.t("trailer_not_found"), error=True)

        self._run(
            tmdb.fetch_trailer_url,
            tid, item.get("imdb_id", ""), item.get("media_type", "movie"),
            api_key, item.get("title", ""), item.get("year", ""),
            done=done,
            failed=lambda msg: self._set_status(msg, error=True),
        )

    def _find_on_fl(self, item: dict):
        imdb = (item.get("imdb_id") or "").strip()
        fallback = item.get("search_title") or item.get("title") or ""
        if imdb:
            self.on_search_filelist(imdb)
            return
        tid = item.get("tmdb_id")
        if not tid:
            key = str(item.get("key") or "")
            if "_" in key and key.split("_", 1)[1].isdigit():
                tid = int(key.split("_", 1)[1])
        api_key = (self.settings.get("tmdb_api_key") or "").strip()
        if tid and api_key:
            self._set_status(self.t("tor_searching_prov", prov=self._prov_label))
            self._run(
                tmdb.fetch_imdb_id, tid, item.get("media_type", "movie"), api_key,
                done=lambda resolved, fb=fallback: (
                    self._set_status(""),
                    self.on_search_filelist(resolved or fb),
                ),
                failed=lambda _, fb=fallback: self.on_search_filelist(fb),
            )
        elif fallback:
            self.on_search_filelist(fallback)

    def _toggle_watchlist(self, item: dict, card: _PopularCard):
        wl = list(self.settings.get("watchlist") or [])
        key = str(item.get("key") or f"{item.get('media_type', 'movie')}_{item.get('tmdb_id', '')}")
        existing = [i for i, x in enumerate(wl) if str(x.get("key") or "") == key]
        if existing:
            for idx in reversed(existing):
                wl.pop(idx)
            card.set_in_watchlist(False)
        else:
            wl.append({
                "key": key,
                "tmdb_id": item.get("tmdb_id"),
                "imdb_id": item.get("imdb_id") or "",
                "title": item.get("title") or "",
                "search_title": item.get("search_title") or item.get("title") or "",
                "year": item.get("year") or "",
                "media_type": item.get("media_type") or "movie",
                "poster_url": item.get("poster_url") or "",
                "available": False,
                "notified": False,
            })
            card.set_in_watchlist(True)
        self.settings["watchlist"] = wl
        try:
            config.save_settings(self.settings)
        except OSError:
            pass
        if self.on_watchlist_changed:
            self.on_watchlist_changed()


class WatchlistDialog(QDialog):
    """Saved 'Want to Watch' titles with automatic availability check on the active tracker."""

    def __init__(self, settings, lang, on_search_filelist, on_changed=None, parent=None, embedded: bool = False):
        super().__init__(parent)
        self.settings = settings
        self.lang = lang
        self.on_search_filelist = on_search_filelist
        self.on_changed = on_changed
        self._embedded = embedded
        self.pool = QThreadPool.globalInstance()
        self._jobs = set()
        self._closed = False
        self.finished.connect(lambda: setattr(self, "_closed", True))
        self.t = lambda k, **kw: i18n.tr(self.lang, k, **kw)
        self._prov_label = filelist.provider_label(settings)

        self.setWindowTitle(self.t("wl_title"))
        if embedded:
            self.setWindowFlags(Qt.Widget)
        else:
            self.resize(820, 560)

        root = QVBoxLayout(self)
        if embedded:
            root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        c = themes.theme_tokens(settings.get("ui_theme", "default"))
        self.list_widget = QListWidget()
        self.list_widget.setSpacing(7)
        self.list_widget.setStyleSheet(
            f"QListWidget {{ background: {c['input_bg']}; border: 1px solid {c['card_border']}; border-radius: 14px; padding: 6px; }}"
            "QListWidget::item { background: transparent; border: none; }"
            "QListWidget::item:selected { background: transparent; }"
        )
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        root.addWidget(self.list_widget, 1)

        bottom = QHBoxLayout()
        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet(f"color: {c['muted']};")
        bottom.addWidget(self.status_lbl, 1)

        self.check_btn = QPushButton(self.t("wl_check_btn"))
        self.check_btn.clicked.connect(self._check_now)
        bottom.addWidget(self.check_btn)

        close_btn = QPushButton(self.t("close"))
        close_btn.clicked.connect(self.accept)
        close_btn.setVisible(not embedded)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self._render()

    def refresh(self):
        self._render()

    def _render(self):
        self.list_widget.clear()
        wl = list(self.settings.get("watchlist") or [])
        c = themes.theme_tokens(self.settings.get("ui_theme", "default"))
        if not wl:
            self.status_lbl.setText(self.t("wl_empty"))
            return
        self.status_lbl.setText(f"{len(wl)}")
        for it in wl:
            frame = QFrame(self.list_widget)
            frame.setObjectName("popCard")
            frame.setStyleSheet(
                f"QFrame#popCard {{ background: {c['card']}; border: 1px solid {c['card_border']}; border-radius: 13px; }}"
            )
            row = QHBoxLayout(frame)
            row.setContentsMargins(12, 8, 12, 8)
            row.setSpacing(12)

            poster = QLabel("🎬")
            poster.setFixedSize(46, 68)
            poster.setAlignment(Qt.AlignCenter)
            poster.setStyleSheet(
                f"background: {c['input_bg']}; border: 1px solid {c['card_border']}; border-radius: 8px; color: {c['muted']};"
            )
            cached = tmdb.cached_tmdb_poster_path(it.get("key") or "")
            if cached and os.path.isfile(cached):
                pm = QPixmap(cached)
                if not pm.isNull():
                    poster.setText("")
                    poster.setPixmap(pm.scaled(46, 68, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
            row.addWidget(poster)

            col = QVBoxLayout()
            col.setSpacing(4)
            title = it.get("title") or ""
            year = it.get("year") or ""
            lbl = QLabel(f"{title} ({year})" if year else title)
            tf = QFont()
            tf.setPointSize(10.5)
            tf.setBold(True)
            lbl.setFont(tf)
            lbl.setStyleSheet(f"color: {c['text']};")
            col.addWidget(lbl)

            badge = QLabel(self.t("wl_status_avail") if it.get("available") else self.t("wl_status_wait"))
            if it.get("available"):
                badge.setStyleSheet(
                    "background: #133827; color: #4ade80; border: 1px solid #22c55e; "
                    "border-radius: 8px; padding: 2px 8px; font-size: 8.5pt; font-weight: 700;"
                )
            else:
                badge.setStyleSheet(f"color: {c['muted']}; font-size: 8.5pt;")
            badge.setMaximumWidth(210)
            col.addWidget(badge)
            row.addLayout(col, 1)

            search_btn = QPushButton(self.t("wl_search_btn", prov=self._prov_label))
            search_btn.setObjectName("playButton")
            search_btn.setMinimumHeight(30)
            search_btn.clicked.connect(lambda _=False, x=it: self._search(x))
            row.addWidget(search_btn)

            rem_btn = QPushButton(self.t("wl_remove_btn"))
            rem_btn.setMinimumHeight(30)
            rem_btn.clicked.connect(lambda _=False, k=it.get("key"): self._remove(k))
            row.addWidget(rem_btn)

            li = QListWidgetItem(self.list_widget)
            li.setSizeHint(QSize(0, 88))
            self.list_widget.addItem(li)
            self.list_widget.setItemWidget(li, frame)

    def _search(self, item: dict):
        q = (item.get("imdb_id") or "").strip() or item.get("search_title") or item.get("title") or ""
        if q:
            self.on_search_filelist(q)

    def _remove(self, key):
        wl = [x for x in (self.settings.get("watchlist") or []) if x.get("key") != key]
        self.settings["watchlist"] = wl
        try:
            config.save_settings(self.settings)
        except OSError:
            pass
        if self.on_changed:
            self.on_changed()
        self._render()

    def _check_now(self):
        self.check_btn.setEnabled(False)
        self.status_lbl.setText(self.t("tor_searching_prov", prov=self._prov_label))
        job = _Job(filelist.check_watchlist, self.settings)
        self._jobs.add(job)
        cleanup = lambda *_: self._jobs.discard(job)

        def done(newly):
            if self._closed:
                return
            self.check_btn.setEnabled(True)
            try:
                config.save_settings(self.settings)
            except OSError:
                pass
            if self.on_changed:
                self.on_changed()
            self._render()
            if newly:
                self.status_lbl.setText(
                    self.t("wl_notify_avail", prov=self._prov_label, title=newly[0].get("title", ""))
                )

        def failed(msg):
            if self._closed:
                return
            self.check_btn.setEnabled(True)
            self.status_lbl.setText(msg)

        job.sig.done.connect(done, Qt.QueuedConnection)
        job.sig.failed.connect(failed, Qt.QueuedConnection)
        job.sig.done.connect(cleanup, Qt.QueuedConnection)
        job.sig.failed.connect(cleanup, Qt.QueuedConnection)
        self.pool.start(job)
