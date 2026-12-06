"""Modern Plex/Infuse-inspired Library Poster Grid, Series Browser, Backdrop Banner, and History View."""
import datetime
import os
import re

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import config, i18n, themes, tmdb
from . import icons

_EP_RE = re.compile(r"\bS(\d{1,2})E(\d{1,3})\b", re.IGNORECASE)


def _round_pixmap(pm: QPixmap, w: int, h: int, radius: int = 10) -> QPixmap:
    if pm.isNull():
        return pm
    scaled = pm.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = max(0, (scaled.width() - w) // 2)
    y = max(0, (scaled.height() - h) // 2)
    cropped = scaled.copy(x, y, w, h)
    out = QPixmap(w, h)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    p.end()
    return out


class BackdropBanner(QWidget):
    """Cinematic hero backdrop banner with smooth gradient fade into the details card background."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pm = QPixmap()
        self._fade_color = QColor("#13151a")
        self.setFixedHeight(150)
        self.hide()

    def set_theme_color(self, hex_color: str):
        self._fade_color = QColor(hex_color)
        self.update()

    def set_backdrop(self, path: str | None):
        if path and os.path.isfile(path):
            pm = QPixmap(path)
            if not pm.isNull():
                self._pm = pm
                self.show()
                self.update()
                return
        self._pm = QPixmap()
        self.hide()

    def paintEvent(self, event):
        if self._pm.isNull():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), 12, 12)
        p.setClipPath(clip)

        scaled = self._pm.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        sx = max(0, (scaled.width() - w) // 2)
        sy = max(0, (scaled.height() - h) // 3)
        p.drawPixmap(0, 0, scaled, sx, sy, w, h)

        # Smooth cinema gradient fade into card surface
        grad = QLinearGradient(0, 0, 0, h)
        c_top = QColor(self._fade_color)
        c_top.setAlpha(45)
        c_mid = QColor(self._fade_color)
        c_mid.setAlpha(155)
        c_bot = QColor(self._fade_color)
        c_bot.setAlpha(255)
        grad.setColorAt(0.0, c_top)
        grad.setColorAt(0.55, c_mid)
        grad.setColorAt(1.0, c_bot)
        p.fillRect(0, 0, w, h, grad)
        p.end()


class _PosterCard(QFrame):
    """Minimalist 2:3 movie or series poster card with badges, progress bar, and hover state."""

    clicked = Signal(object)
    double_clicked = Signal(object)
    context_requested = Signal(object, object)

    CARD_W = 152
    POSTER_W = 140
    POSTER_H = 210

    def __init__(self, entry: dict, theme_id: str = "default", parent=None):
        super().__init__(parent)
        self.entry = entry
        self._theme_id = theme_id
        self.setObjectName("posterCard")
        self.setProperty("selected", False)
        self.setFixedWidth(self.CARD_W)
        self.setCursor(Qt.PointingHandCursor)

        c = themes.theme_tokens(theme_id)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 8)
        lay.setSpacing(6)

        # Poster container with overlay pills
        poster_box = QWidget()
        poster_box.setFixedSize(self.POSTER_W, self.POSTER_H)
        self.poster_lbl = QLabel(poster_box)
        self.poster_lbl.setGeometry(0, 0, self.POSTER_W, self.POSTER_H)
        self.poster_lbl.setAlignment(Qt.AlignCenter)
        self.poster_lbl.setWordWrap(True)
        self.poster_lbl.setStyleSheet(
            f"background: {c['input_bg']}; border-radius: 9px; color: {c['muted']}; "
            f"font-size: 9pt; font-weight: 600; padding: 8px;"
        )
        self.poster_lbl.setText(entry["title"])

        # Top-left quality badge(s)
        badges = entry.get("badges") or []
        if badges:
            b_txt = " · ".join(badges[:2])
            b_lbl = QLabel(b_txt, poster_box)
            b_lbl.setStyleSheet(
                "background: rgba(12, 13, 16, 210); color: #e6e9ef; border: 1px solid rgba(255,255,255,35); "
                "border-radius: 5px; padding: 2px 6px; font-size: 7.5pt; font-weight: 700;"
            )
            b_lbl.adjustSize()
            b_lbl.move(6, 6)

        # Top-right watched checkmark or series episode count
        if entry.get("is_series"):
            cnt = len(entry.get("episodes") or [])
            s_lbl = QLabel(f"{cnt} ep", poster_box)
            s_lbl.setStyleSheet(
                "background: rgba(12, 13, 16, 215); color: #cbd5e1; border: 1px solid rgba(255,255,255,35); "
                "border-radius: 5px; padding: 2px 6px; font-size: 7.5pt; font-weight: 700;"
            )
            s_lbl.adjustSize()
            s_lbl.move(self.POSTER_W - s_lbl.width() - 6, 6)
        elif entry.get("watched"):
            chk = QLabel(poster_box)
            chk.setFixedSize(22, 22)
            chk.setAlignment(Qt.AlignCenter)
            chk.setStyleSheet("background: #16a34a; border-radius: 11px;")
            chk.setPixmap(icons.pixmap("check", "#ffffff", 13))
            chk.move(self.POSTER_W - 28, 6)

        # Bottom progress bar if partially watched
        prog = float(entry.get("progress") or 0.0)
        if 0.02 < prog < 0.98:
            track = QFrame(poster_box)
            track.setGeometry(6, self.POSTER_H - 10, self.POSTER_W - 12, 4)
            track.setStyleSheet("background: rgba(0,0,0,170); border-radius: 2px;")
            fill = QFrame(track)
            fill.setGeometry(0, 0, max(6, int((self.POSTER_W - 12) * prog)), 4)
            fill.setStyleSheet(f"background: {c['primary_a']}; border-radius: 2px;")

        lay.addWidget(poster_box)

        title_lbl = QLabel(entry["title"])
        title_lbl.setStyleSheet(f"color: {c['text']}; font-size: 9.2pt; font-weight: 600;")
        title_lbl.setMaximumWidth(self.POSTER_W)
        title_lbl.setWordWrap(False)
        fm = title_lbl.fontMetrics()
        title_lbl.setText(fm.elidedText(entry["title"], Qt.ElideRight, self.POSTER_W))
        title_lbl.setToolTip(entry["title"])
        lay.addWidget(title_lbl)

        sub_parts = []
        if entry.get("year"):
            sub_parts.append(str(entry["year"]))
        if entry.get("rating"):
            sub_parts.append(f"★ {entry['rating']}")
        sub_lbl = QLabel("  ·  ".join(sub_parts) if sub_parts else ("Serial" if entry.get("is_series") else ""))
        sub_lbl.setStyleSheet(f"color: {c['muted']}; font-size: 8pt;")
        lay.addWidget(sub_lbl)

        if entry.get("poster_path"):
            self.set_poster(entry["poster_path"])

    def set_poster(self, poster_path: str):
        if poster_path and os.path.isfile(poster_path):
            pm = QPixmap(poster_path)
            if not pm.isNull():
                self.poster_lbl.setText("")
                self.poster_lbl.setStyleSheet("background: transparent; padding: 0;")
                self.poster_lbl.setPixmap(_round_pixmap(pm, self.POSTER_W, self.POSTER_H, 9))

    def set_selected(self, sel: bool):
        self.setProperty("selected", bool(sel))
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.entry)
        elif event.button() == Qt.RightButton:
            self.context_requested.emit(self.entry, event.globalPosition().toPoint())
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit(self.entry)
        super().mouseDoubleClickEvent(event)


class PosterGridView(QWidget):
    """Responsive poster grid with inline Series season/episode drill-down."""

    item_selected = Signal(str)
    item_activated = Signal(str)
    item_context_menu = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lang = "ro"
        self._theme_id = "default"
        self._entries: list[dict] = []
        self._cards: list[_PosterCard] = []
        self._cards_by_key: dict[str, _PosterCard] = {}
        self._selected_path: str | None = None
        self._active_series: dict | None = None
        self._active_season: int | None = None
        self._last_cols = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # Page 0: Poster Grid
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.grid_host = QWidget()
        self.grid_host.setStyleSheet("background: transparent;")
        self.grid_lay = QGridLayout(self.grid_host)
        self.grid_lay.setContentsMargins(2, 4, 8, 12)
        self.grid_lay.setHorizontalSpacing(12)
        self.grid_lay.setVerticalSpacing(14)
        self.grid_lay.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.scroll.setWidget(self.grid_host)
        self.stack.addWidget(self.scroll)

        # Page 1: Series Season / Episode drill-down
        ser_page = QWidget()
        sl = QVBoxLayout(ser_page)
        sl.setContentsMargins(2, 4, 6, 4)
        sl.setSpacing(10)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)
        self.back_btn = QPushButton()
        self.back_btn.setCursor(Qt.PointingHandCursor)
        self.back_btn.clicked.connect(self._close_series)
        top_bar.addWidget(self.back_btn)
        self.ser_title_lbl = QLabel("")
        stf = QFont()
        stf.setPointSize(13)
        stf.setBold(True)
        self.ser_title_lbl.setFont(stf)
        top_bar.addWidget(self.ser_title_lbl, 1)
        sl.addLayout(top_bar)

        self.season_row = QHBoxLayout()
        self.season_row.setSpacing(6)
        sl.addLayout(self.season_row)

        self.ep_list = QListWidget()
        self.ep_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.ep_list.customContextMenuRequested.connect(self._ep_context)
        self.ep_list.itemSelectionChanged.connect(self._ep_selected)
        self.ep_list.itemDoubleClicked.connect(lambda it: it.data(Qt.UserRole) and self.item_activated.emit(it.data(Qt.UserRole)))
        sl.addWidget(self.ep_list, 1)
        self.stack.addWidget(ser_page)

    def set_entries(self, entries: list[dict], lang: str = "ro", theme_id: str = "default"):
        self._lang = lang
        self._theme_id = theme_id
        self._entries = entries
        c = themes.theme_tokens(theme_id)
        self.back_btn.setIcon(icons.icon("back", c["text"], 15))
        self.back_btn.setText(i18n.tr(lang, "series_back"))

        # If currently viewing a series, keep it refreshed or exit if removed
        if self._active_series is not None:
            key = self._active_series.get("key")
            match = next((e for e in entries if e.get("key") == key and e.get("is_series")), None)
            if match:
                self._active_series = match
                self._render_series()
            else:
                self._active_series = None
                self.stack.setCurrentIndex(0)

        self._rebuild_cards()

    def _rebuild_cards(self):
        while self.grid_lay.count():
            it = self.grid_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._cards.clear()
        self._cards_by_key.clear()

        if not self._entries:
            empty = QLabel(i18n.tr(self._lang, "no_videos_found"))
            c = themes.theme_tokens(self._theme_id)
            empty.setStyleSheet(f"color: {c['muted']}; padding: 24px; font-size: 10pt;")
            self.grid_lay.addWidget(empty, 0, 0)
            return

        cols = self._calc_cols()
        self._last_cols = cols
        for idx, entry in enumerate(self._entries):
            card = _PosterCard(entry, theme_id=self._theme_id, parent=self.grid_host)
            card.clicked.connect(self._on_card_click)
            card.double_clicked.connect(self._on_card_dblclick)
            card.context_requested.connect(self._on_card_context)
            if self._selected_path and not entry.get("is_series"):
                if os.path.normcase(entry["path"]) == os.path.normcase(self._selected_path):
                    card.set_selected(True)
            self._cards.append(card)
            self._cards_by_key[entry["key"]] = card
            self.grid_lay.addWidget(card, idx // cols, idx % cols)

    def update_poster(self, key: str, poster_path: str):
        card = self._cards_by_key.get(key)
        if card is not None:
            card.set_poster(poster_path)

    def set_selected_path(self, path: str | None):
        self._selected_path = path
        norm = os.path.normcase(path) if path else ""
        for card in self._cards:
            if not card.entry.get("is_series"):
                card.set_selected(bool(norm and os.path.normcase(card.entry["path"]) == norm))

    def _calc_cols(self) -> int:
        avail = max(200, self.scroll.viewport().width() - 16)
        return max(1, avail // (_PosterCard.CARD_W + 12))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._cards:
            cols = self._calc_cols()
            if cols != self._last_cols:
                self._last_cols = cols
                for idx, card in enumerate(self._cards):
                    self.grid_lay.addWidget(card, idx // cols, idx % cols)

    def _on_card_click(self, entry: dict):
        if entry.get("is_series"):
            self._active_series = entry
            self._active_season = None
            self._render_series()
            self.stack.setCurrentIndex(1)
            # Also preview the first unwatched (or first) episode in details panel
            eps = entry.get("episodes") or []
            pick = next((e for e in eps if not e.get("watched")), eps[0] if eps else None)
            if pick:
                self.item_selected.emit(pick["path"])
        else:
            self.set_selected_path(entry["path"])
            self.item_selected.emit(entry["path"])

    def _on_card_dblclick(self, entry: dict):
        if entry.get("is_series"):
            self._on_card_click(entry)
        else:
            self.item_activated.emit(entry["path"])

    def _on_card_context(self, entry: dict, global_pos):
        if not entry.get("is_series"):
            self.item_context_menu.emit(entry["path"], global_pos)

    def _close_series(self):
        self._active_series = None
        self.stack.setCurrentIndex(0)

    def _render_series(self):
        entry = self._active_series
        if not entry:
            return
        self.ser_title_lbl.setText(entry["title"])
        # Group episodes by season number
        seasons: dict[int, list[dict]] = {}
        for ep in entry.get("episodes") or []:
            m = _EP_RE.search(os.path.basename(ep["path"]))
            s_num = int(m.group(1)) if m else 1
            seasons.setdefault(s_num, []).append(ep)
        s_nums = sorted(seasons.keys())
        if self._active_season not in seasons:
            self._active_season = s_nums[0] if s_nums else 1

        while self.season_row.count():
            it = self.season_row.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for sn in s_nums:
            btn = QPushButton(i18n.tr(self._lang, "series_season", n=sn))
            btn.setObjectName("filterPill")
            btn.setProperty("active", sn == self._active_season)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, n=sn: self._pick_season(n))
            self.season_row.addWidget(btn)
        self.season_row.addStretch()

        self.ep_list.clear()
        c = themes.theme_tokens(self._theme_id)
        eps = list(seasons.get(self._active_season, []))

        def _ep_sort_key(e):
            m = _EP_RE.search(os.path.basename(e["path"]))
            return (int(m.group(2)) if m else 999999, e["label"].lower())

        eps.sort(key=_ep_sort_key)
        for idx, ep in enumerate(eps, 1):
            m = _EP_RE.search(os.path.basename(ep["path"]))
            num = int(m.group(2)) if m else idx
            done_mark = "  ✓" if ep.get("watched") else ""
            label = f"{num}.  {ep['label']}{done_mark}"
            if ep.get("resume_txt"):
                label += f"   ·  {ep['resume_txt']}"
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, ep["path"])
            if ep.get("watched"):
                it.setForeground(QColor(c["muted"]))
            self.ep_list.addItem(it)

    def _pick_season(self, sn: int):
        self._active_season = sn
        self._render_series()

    def _ep_selected(self):
        items = self.ep_list.selectedItems()
        if items and items[0].data(Qt.UserRole):
            self.item_selected.emit(items[0].data(Qt.UserRole))

    def _ep_context(self, pos):
        it = self.ep_list.itemAt(pos)
        if it and it.data(Qt.UserRole):
            self.item_context_menu.emit(it.data(Qt.UserRole), self.ep_list.viewport().mapToGlobal(pos))


class HistoryView(QWidget):
    """Clean watch history & stats view with 1-click replay."""

    play_requested = Signal(str)
    select_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        self.title_lbl = QLabel()
        tf = QFont()
        tf.setPointSize(14)
        tf.setBold(True)
        self.title_lbl.setFont(tf)
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()
        self.stat_watched = QLabel()
        self.stat_watched.setObjectName("techBadge")
        self.stat_progress = QLabel()
        self.stat_progress.setObjectName("techBadge")
        hdr.addWidget(self.stat_watched)
        hdr.addWidget(self.stat_progress)
        root.addLayout(hdr)

        self.list_w = QListWidget()
        self.list_w.itemSelectionChanged.connect(self._on_sel)
        self.list_w.itemDoubleClicked.connect(lambda it: it.data(Qt.UserRole) and self.play_requested.emit(it.data(Qt.UserRole)))
        root.addWidget(self.list_w, 1)

    def populate(self, settings: dict, lang: str, pretty_fn, fmt_fn, theme_id: str = "default"):
        self.title_lbl.setText(i18n.tr(lang, "history_title"))
        watched = settings.get("watched") or []
        watched_at = settings.get("watched_at") or {}
        positions = settings.get("positions") or {}
        recent = settings.get("recent") or []

        self.stat_watched.setText(i18n.tr(lang, "history_watched_count", n=len(watched)))
        self.stat_progress.setText(i18n.tr(lang, "history_in_progress", n=len(positions)))

        rows = []
        seen = set()
        # Most recent watched with timestamps first
        for path, ts in sorted(watched_at.items(), key=lambda kv: kv[1] or 0, reverse=True):
            norm = os.path.normcase(path)
            if norm in seen or not os.path.isfile(path):
                continue
            seen.add(norm)
            dt = datetime.datetime.fromtimestamp(ts).strftime("%d.%m.%Y  %H:%M") if ts else ""
            rows.append((path, f"✓  {pretty_fn(path)}", dt))
        # Recent / in-progress items
        for path in recent:
            norm = os.path.normcase(path)
            if norm in seen or not os.path.isfile(path):
                continue
            seen.add(norm)
            pos = positions.get(path, 0)
            sub = f"◐ {fmt_fn(pos)}" if pos else ""
            rows.append((path, pretty_fn(path), sub))

        self.list_w.clear()
        c = themes.theme_tokens(theme_id)
        if not rows:
            it = QListWidgetItem(i18n.tr(lang, "history_empty"))
            it.setFlags(Qt.NoItemFlags)
            it.setForeground(QColor(c["muted"]))
            self.list_w.addItem(it)
            return

        for path, title, sub in rows[:80]:
            text = f"{title}     {sub}" if sub else title
            it = QListWidgetItem(text)
            it.setData(Qt.UserRole, path)
            it.setToolTip(path)
            self.list_w.addItem(it)

    def _on_sel(self):
        items = self.list_w.selectedItems()
        if items and items[0].data(Qt.UserRole):
            self.select_requested.emit(items[0].data(Qt.UserRole))
