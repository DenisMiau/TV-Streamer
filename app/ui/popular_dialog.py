"""Popular Now dialog: browse Trending, Netflix, Disney+, Max (HBO), Prime Video, Apple TV+, SkyShowtime."""
import os
import webbrowser

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout,
)

from .. import config, i18n, themes, tmdb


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
    def __init__(self, item: dict, find_text: str, trailer_text: str, on_find_fl, on_trailer, theme_id: str = "default", parent=None):
        super().__init__(parent)
        self.item = item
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
        btn_col.setSpacing(6)
        btn = QPushButton(find_text)
        btn.setObjectName("playButton")
        btn.setMinimumHeight(34)
        btn.setMinimumWidth(124)
        btn.clicked.connect(lambda: on_find_fl(item))
        btn_col.addWidget(btn)

        tr_btn = QPushButton(trailer_text)
        tr_btn.setMinimumHeight(28)
        tr_btn.setMinimumWidth(124)
        tr_btn.clicked.connect(lambda: on_trailer(item))
        btn_col.addWidget(tr_btn)
        row.addLayout(btn_col)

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
    def __init__(self, settings, lang, on_search_filelist, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.lang = lang
        self.on_search_filelist = on_search_filelist
        self.pool = QThreadPool.globalInstance()
        self._jobs = set()
        self._closed = False
        self._gen = 0
        self._page = 1
        self.finished.connect(self._mark_closed)
        t = lambda k, **kw: i18n.tr(self.lang, k, **kw)
        self.t = t

        self.setWindowTitle(t("popular_title"))
        sz = (settings.get("dialog_sizes") or {}).get("popular")
        if isinstance(sz, list) and len(sz) == 2 and sz[0] >= 480 and sz[1] >= 360:
            self.resize(int(sz[0]), int(sz[1]))
        else:
            self.resize(1180, 760)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.source_combo = QComboBox()
        for key, (label, _) in tmdb.STREAMING_PROVIDERS.items():
            disp = t("popular_trending") if key == "trending" else label
            self.source_combo.addItem(disp, key)
        self.source_combo.addItem(t("popular_foryou"), "foryou")
        self.source_combo.currentIndexChanged.connect(self._reset_and_load)
        bar.addWidget(self.source_combo)

        self.type_combo = QComboBox()
        self.type_combo.addItem(t("popular_movies"), "movie")
        self.type_combo.addItem(t("popular_series"), "tv")
        self.type_combo.currentIndexChanged.connect(self._reset_and_load)
        bar.addWidget(self.type_combo)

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
        self.page_lbl = QLabel(t("page_num", p=1))
        self.page_lbl.setStyleSheet("color: #c2c9d4; font-weight: 600; padding: 0 6px;")
        self.next_btn = QPushButton("▶")
        self.next_btn.setFixedWidth(40)
        self.next_btn.clicked.connect(lambda: self._go_page(self._page + 1))
        bottom.addWidget(self.prev_btn)
        bottom.addWidget(self.page_lbl)
        bottom.addWidget(self.next_btn)
        bottom.addSpacing(12)
        close_btn = QPushButton(t("close"))
        close_btn.clicked.connect(self.accept)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        QTimer.singleShot(50, self._load)

    def _mark_closed(self):
        self._closed = True
        self._gen += 1
        if self.width() >= 480 and self.height() >= 360:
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

    def _reset_and_load(self):
        self._page = 1
        self._load()

    def _go_page(self, p: int):
        p = max(1, min(p, 20))
        if p == self._page:
            return
        self._page = p
        self._load()

    def _load(self):
        source = self.source_combo.currentData() or "trending"
        mtype = self.type_combo.currentData() or "movie"
        is_foryou = source == "foryou"
        self.type_combo.setEnabled(not is_foryou)
        api_key = (self.settings.get("tmdb_api_key") or "").strip()
        self._gen += 1
        gen = self._gen
        page = self._page
        self.refresh_btn.setEnabled(False)
        self.prev_btn.setEnabled(not is_foryou and page > 1)
        self.page_lbl.setText("" if is_foryou else self.t("page_num", p=page))
        self._set_status(self.t("popular_loading"))

        def done(items):
            if gen != self._gen:
                return
            self.refresh_btn.setEnabled(True)
            self.next_btn.setEnabled(not is_foryou and len(items) >= 15 and page < 20)
            self.list_widget.clear()
            self.list_widget.scrollToTop()
            for it in items:
                card = _PopularCard(
                    it, self.t("popular_find_fl"), self.t("trailer_btn"),
                    self._find_on_fl, self._open_trailer,
                    theme_id=self.settings.get("ui_theme", "default"),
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

        if is_foryou:
            history = list(self.settings.get("recent") or []) + list(reversed(self.settings.get("watched") or []))
            self._run(tmdb.fetch_recommendations, history, api_key, self.lang, done=done, failed=failed)
        else:
            self._run(tmdb.fetch_popular, source, mtype, api_key, self.lang, "RO", page, done=done, failed=failed)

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
            self._set_status(self.t("fl_searching"))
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
