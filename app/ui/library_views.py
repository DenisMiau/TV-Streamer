"""Modern Plex/Infuse-inspired Library Poster Grid, Series Browser, Backdrop Banner, and History View."""
import datetime
import os
import re

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar, QPushButton,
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
            eps = entry.get("episodes") or []
            cnt = len(eps)
            all_watched = bool(eps) and all(e.get("watched") for e in eps)
            s_lbl = QLabel(f"{cnt} ep", poster_box)
            s_lbl.setStyleSheet(
                "background: rgba(12, 13, 16, 215); color: #cbd5e1; border: 1px solid rgba(255,255,255,35); "
                "border-radius: 5px; padding: 2px 6px; font-size: 7.5pt; font-weight: 700;"
            )
            s_lbl.adjustSize()
            if all_watched:
                chk = QLabel(poster_box)
                chk.setFixedSize(22, 22)
                chk.setAlignment(Qt.AlignCenter)
                chk.setStyleSheet("background: #16a34a; border-radius: 11px;")
                chk.setPixmap(icons.pixmap("check", "#ffffff", 13))
                chk.move(self.POSTER_W - 28, 6)
                s_lbl.move(self.POSTER_W - 32 - s_lbl.width(), 6)
            else:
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


class _EpisodeRowCard(QFrame):
    """Modern Plex/Infuse-style episode card with number/status badge, quality pills, and 1-click Play."""

    clicked = Signal(str)
    double_clicked = Signal(str)
    play_clicked = Signal(str)
    play_pc_clicked = Signal(str)
    context_requested = Signal(str, object)

    def __init__(self, ep: dict, ep_num: int, series_title: str, lang: str = "ro", theme_id: str = "default", parent=None):
        super().__init__(parent)
        self.path = ep["path"]
        self._selected = False
        self._theme_id = theme_id
        self.setObjectName("epCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(66)

        c = themes.theme_tokens(theme_id)
        watched = bool(ep.get("watched"))
        resume_txt = (ep.get("resume_txt") or "").strip()

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(12)

        # Left: rounded episode number / watched badge
        num_lbl = QLabel("✓" if watched else f"{ep_num:02d}")
        num_lbl.setFixedSize(40, 40)
        num_lbl.setAlignment(Qt.AlignCenter)
        if watched:
            num_lbl.setStyleSheet(
                "background: rgba(34, 197, 94, 0.16); color: #4ade80; "
                "border: 1.5px solid rgba(34, 197, 94, 0.55); border-radius: 10px; "
                "font-weight: 800; font-size: 12pt;"
            )
        elif resume_txt:
            num_lbl.setStyleSheet(
                "background: rgba(245, 158, 11, 0.16); color: #fbbf24; "
                "border: 1.5px solid rgba(245, 158, 11, 0.6); border-radius: 10px; "
                "font-weight: 700; font-size: 10.5pt;"
            )
        else:
            num_lbl.setStyleSheet(
                f"background: {c['btn']}; color: {c['text']}; "
                f"border: 1px solid {c['btn_border']}; border-radius: 10px; "
                f"font-weight: 700; font-size: 10.5pt;"
            )
        row.addWidget(num_lbl)

        # Middle: clean episode title + metadata pills
        mid = QVBoxLayout()
        mid.setContentsMargins(0, 1, 0, 1)
        mid.setSpacing(4)

        raw_label = ep.get("label") or os.path.basename(self.path)
        display_title = raw_label
        # Strip redundant series title prefix if SxxEyy is present (e.g. "Breaking Bad S01E02" -> "S01E02")
        if series_title and display_title.lower().startswith(series_title.lower()):
            rest = display_title[len(series_title):].lstrip(" .-_:")
            if rest and _EP_RE.search(rest):
                display_title = rest

        title_lbl = QLabel(display_title)
        title_lbl.setStyleSheet(
            f"border: none; background: transparent; font-weight: 600; font-size: 9.8pt; "
            f"color: {c['muted'] if watched else c['text']};"
        )
        mid.addWidget(title_lbl)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(5)

        def _pill(text: str, bg: str, fg: str):
            lbl = QLabel(text)
            lbl.setStyleSheet(
                f"background: {bg}; color: {fg}; border: none; border-radius: 4px; "
                f"padding: 1px 6px; font-size: 7.5pt; font-weight: 700;"
            )
            meta_row.addWidget(lbl)

        for b in config.media_badges(self.path):
            if b == "4K":
                _pill("4K", "rgba(59, 130, 246, 0.22)", "#93c5fd")
            elif b == "HDR":
                _pill("HDR", "rgba(245, 158, 11, 0.22)", "#fcd34d")
            elif b == "RO":
                _pill("RO", "rgba(34, 197, 94, 0.20)", "#86efac")
            else:
                _pill(b, c["btn"], c["muted"])

        if resume_txt:
            _pill(resume_txt, "rgba(245, 158, 11, 0.20)", "#fbbf24")
        elif watched:
            _pill("Văzut" if lang == "ro" else "Watched", "rgba(34, 197, 94, 0.14)", "#4ade80")

        try:
            sz_gb = os.path.getsize(self.path) / (1024 ** 3)
            if sz_gb >= 0.05:
                sz_lbl = QLabel(f"{sz_gb:.2f} GB" if sz_gb < 10 else f"{sz_gb:.1f} GB")
                sz_lbl.setStyleSheet(f"border: none; background: transparent; color: {c['muted']}; font-size: 8.2pt;")
                meta_row.addWidget(sz_lbl)
        except OSError:
            pass

        meta_row.addStretch()
        mid.addLayout(meta_row)
        row.addLayout(mid, 1)

        # Right: 1-click Play on TV + Play on PC buttons
        pc_btn = QPushButton("PC")
        pc_btn.setFixedHeight(34)
        pc_btn.setMinimumWidth(42)
        pc_btn.setCursor(Qt.PointingHandCursor)
        pc_btn.setToolTip(i18n.tr(lang, "play_pc_tip"))
        pc_btn.setStyleSheet(
            f"QPushButton {{ background: {c['btn']}; color: {c['text']}; border: 1px solid {c['btn_border']}; border-radius: 17px; padding: 0 10px; font-weight: 700; font-size: 8.5pt; }}"
            f"QPushButton:hover {{ background: {c['btn_hover']}; border-color: {c['primary_a']}; }}"
        )
        pc_btn.clicked.connect(lambda: self.play_pc_clicked.emit(self.path))
        row.addWidget(pc_btn)

        play_btn = QPushButton()
        play_btn.setFixedSize(34, 34)
        play_btn.setCursor(Qt.PointingHandCursor)
        play_btn.setIcon(icons.icon("play", c["text"], 14))
        play_btn.setToolTip(i18n.tr(lang, "history_play_again"))
        play_btn.setStyleSheet(
            f"QPushButton {{ background: {c['btn']}; border: 1px solid {c['btn_border']}; border-radius: 17px; padding: 0; }}"
            f"QPushButton:hover {{ background: {c['primary_a']}; border-color: {c['primary_a']}; }}"
        )
        play_btn.clicked.connect(lambda: self.play_clicked.emit(self.path))
        row.addWidget(play_btn)

        self._apply_style()

    def set_selected(self, sel: bool):
        if self._selected != sel:
            self._selected = sel
            self._apply_style()

    def _apply_style(self):
        c = themes.theme_tokens(self._theme_id)
        if self._selected:
            self.setStyleSheet(
                f"QFrame#epCard {{ background: {c['card_hover']}; border: 1.5px solid {c['primary_a']}; border-radius: 12px; }}"
            )
        else:
            self.setStyleSheet(
                f"QFrame#epCard {{ background: {c['card']}; border: 1px solid {c['card_border']}; border-radius: 12px; }}"
                f"QFrame#epCard:hover {{ background: {c['card_hover']}; border: 1px solid {c['card_hover_border']}; }}"
            )

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.path)
        elif event.button() == Qt.RightButton:
            self.context_requested.emit(self.path, event.globalPosition().toPoint())
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit(self.path)
        super().mouseDoubleClickEvent(event)


class PosterGridView(QWidget):
    """Responsive poster grid with inline Series season/episode drill-down."""

    item_selected = Signal(str)
    item_activated = Signal(str)
    item_play_pc = Signal(str)
    item_context_menu = Signal(str, object)
    series_context_menu = Signal(object, object)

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

        # Page 1: Series Season / Episode drill-down (Plex/Infuse style)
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
        top_bar.addStretch()
        sl.addLayout(top_bar)

        # Series Header Card: poster + title + season stats + progress bar + 1-click Continue/Play
        self.ser_header = QFrame()
        self.ser_header.setObjectName("card")
        sh = QHBoxLayout(self.ser_header)
        sh.setContentsMargins(14, 12, 16, 12)
        sh.setSpacing(14)

        self.ser_poster_lbl = QLabel()
        self.ser_poster_lbl.setFixedSize(60, 90)
        self.ser_poster_lbl.setAlignment(Qt.AlignCenter)
        sh.addWidget(self.ser_poster_lbl)

        sh_mid = QVBoxLayout()
        sh_mid.setSpacing(5)
        self.ser_title_lbl = QLabel("")
        stf = QFont()
        stf.setPointSize(13)
        stf.setBold(True)
        self.ser_title_lbl.setFont(stf)
        self.ser_title_lbl.setWordWrap(True)
        sh_mid.addWidget(self.ser_title_lbl)

        self.ser_meta_lbl = QLabel("")
        self.ser_meta_lbl.setStyleSheet("font-size: 9pt; border: none; background: transparent;")
        sh_mid.addWidget(self.ser_meta_lbl)

        self.ser_progress = QProgressBar()
        self.ser_progress.setFixedHeight(6)
        self.ser_progress.setTextVisible(False)
        self.ser_progress.setRange(0, 100)
        sh_mid.addWidget(self.ser_progress)
        sh_mid.addStretch()
        sh.addLayout(sh_mid, 1)

        self.ser_play_next_btn = QPushButton()
        self.ser_play_next_btn.setObjectName("playButton")
        self.ser_play_next_btn.setCursor(Qt.PointingHandCursor)
        self.ser_play_next_btn.clicked.connect(self._play_next_in_season)
        sh.addWidget(self.ser_play_next_btn, 0, Qt.AlignVCenter)
        sl.addWidget(self.ser_header)

        self.season_row = QHBoxLayout()
        self.season_row.setSpacing(6)
        sl.addLayout(self.season_row)

        self.ep_list = QListWidget()
        self.ep_list.setSpacing(6)
        self.ep_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.ep_list.setSelectionMode(QListWidget.NoSelection)
        self.ep_list.setFocusPolicy(Qt.NoFocus)
        self.ep_list.setStyleSheet(
            "QListWidget { background: transparent; border: none; outline: none; }"
            "QListWidget::item { background: transparent; border: none; padding: 0px; }"
            "QListWidget::item:selected { background: transparent; }"
        )
        self._ep_cards: list[_EpisodeRowCard] = []
        self._season_next_ep: str | None = None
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
        if self._active_series is not None and self._active_series.get("key") == key:
            self._active_series["poster_path"] = poster_path
            self._set_series_poster(poster_path)

    def _set_series_poster(self, poster_path: str):
        c = themes.theme_tokens(self._theme_id)
        if poster_path and os.path.isfile(poster_path):
            pm = _round_pixmap(QPixmap(poster_path), 60, 90, radius=8)
            if not pm.isNull():
                self.ser_poster_lbl.setStyleSheet("border: none; background: transparent;")
                self.ser_poster_lbl.setPixmap(pm)
                return
        self.ser_poster_lbl.setPixmap(QPixmap())
        self.ser_poster_lbl.setText("📺")
        self.ser_poster_lbl.setStyleSheet(
            f"background: {c['input_bg']}; border: 1px solid {c['card_border']}; border-radius: 8px; font-size: 20pt;"
        )

    def set_selected_path(self, path: str | None):
        self._selected_path = path
        norm = os.path.normcase(path) if path else ""
        for card in self._cards:
            if not card.entry.get("is_series"):
                card.set_selected(bool(norm and os.path.normcase(card.entry["path"]) == norm))
        for ecard in self._ep_cards:
            ecard.set_selected(bool(norm and os.path.normcase(ecard.path) == norm))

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
            self.set_selected_path(entry["path"])
            self.item_selected.emit(entry["path"])

    def _on_card_context(self, entry: dict, global_pos):
        if entry.get("is_series"):
            self.series_context_menu.emit(entry, global_pos)
        else:
            self.item_context_menu.emit(entry["path"], global_pos)

    def _close_series(self):
        self._active_series = None
        self.stack.setCurrentIndex(0)

    def _render_series(self):
        entry = self._active_series
        if not entry:
            return
        c = themes.theme_tokens(self._theme_id)
        self.ser_title_lbl.setText(entry["title"])
        self._set_series_poster(entry.get("poster_path", ""))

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
            s_eps = seasons[sn]
            cnt = len(s_eps)
            s_done = bool(s_eps) and all(e.get("watched") for e in s_eps)
            lbl = f"{'✓ ' if s_done else ''}{i18n.tr(self._lang, 'series_season', n=sn)} ({cnt})"
            btn = QPushButton(lbl)
            btn.setObjectName("filterPill")
            btn.setProperty("active", sn == self._active_season)
            if s_done and sn != self._active_season:
                btn.setStyleSheet("color: #4ade80; border-color: rgba(34, 197, 94, 0.5);")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setContextMenuPolicy(Qt.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, b=btn, se=s_eps: self.series_context_menu.emit({"episodes": se}, b.mapToGlobal(pos))
            )
            btn.clicked.connect(lambda _=False, n=sn: self._pick_season(n))
            self.season_row.addWidget(btn)
        self.season_row.addStretch()

        self.ep_list.clear()
        self._ep_cards.clear()
        eps = list(seasons.get(self._active_season, []))

        def _ep_sort_key(e):
            m = _EP_RE.search(os.path.basename(e["path"]))
            return (int(m.group(2)) if m else 999999, e["label"].lower())

        eps.sort(key=_ep_sort_key)

        watched_cnt = sum(1 for e in eps if e.get("watched"))
        total_cnt = len(eps)
        pct = int(round((watched_cnt / total_cnt) * 100)) if total_cnt else 0
        season_lbl = i18n.tr(self._lang, "series_season", n=self._active_season)
        eps_lbl = i18n.tr(self._lang, "series_episodes_count", n=total_cnt)
        w_word = "văzute" if self._lang == "ro" else "watched"
        year_part = f"{entry['year']}  ·  " if entry.get("year") else ""
        self.ser_meta_lbl.setText(f"{year_part}{season_lbl}  ·  {eps_lbl}  ·  {watched_cnt}/{total_cnt} {w_word}")
        self.ser_meta_lbl.setStyleSheet(f"color: {c['muted']}; font-size: 9pt; border: none; background: transparent;")

        bar_color = "#22c55e" if pct >= 100 else c["primary_a"]
        self.ser_progress.setValue(pct)
        self.ser_progress.setStyleSheet(
            f"QProgressBar {{ background: {c['slider_groove']}; border: none; border-radius: 3px; }}"
            f"QProgressBar::chunk {{ background: {bar_color}; border-radius: 3px; }}"
        )

        # Pick best episode for 1-click Play/Continue button
        next_ep = next((e for e in eps if e.get("resume_txt") and not e.get("watched")), None)
        if next_ep is None:
            next_ep = next((e for e in eps if not e.get("watched")), eps[0] if eps else None)
        self._season_next_ep = next_ep["path"] if next_ep else None
        self.ser_play_next_btn.setVisible(bool(self._season_next_ep))
        if next_ep:
            m_n = _EP_RE.search(os.path.basename(next_ep["path"]))
            ep_tag = f"E{int(m_n.group(2)):02d}" if m_n else ""
            verb = ("Continuă" if next_ep.get("resume_txt") else "Redă") if self._lang == "ro" else ("Resume" if next_ep.get("resume_txt") else "Play")
            self.ser_play_next_btn.setIcon(icons.icon("play", "#ffffff", 13))
            self.ser_play_next_btn.setText(f" {verb} {ep_tag}".strip())

        norm_sel = os.path.normcase(self._selected_path) if self._selected_path else ""
        for idx, ep in enumerate(eps, 1):
            m = _EP_RE.search(os.path.basename(ep["path"]))
            num = int(m.group(2)) if m else idx
            card = _EpisodeRowCard(
                ep, num, entry.get("title", ""), lang=self._lang, theme_id=self._theme_id, parent=self.ep_list,
            )
            if norm_sel and os.path.normcase(ep["path"]) == norm_sel:
                card.set_selected(True)
            card.clicked.connect(self._on_ep_card_click)
            card.play_clicked.connect(self.item_activated.emit)
            card.play_pc_clicked.connect(self.item_play_pc.emit)
            card.context_requested.connect(self.item_context_menu.emit)
            row_item = QListWidgetItem(self.ep_list)
            row_item.setData(Qt.UserRole, ep["path"])
            row_item.setSizeHint(QSize(0, 68))
            self.ep_list.addItem(row_item)
            self.ep_list.setItemWidget(row_item, card)
            self._ep_cards.append(card)

    def _play_next_in_season(self):
        if self._season_next_ep:
            self.item_activated.emit(self._season_next_ep)

    def _on_ep_card_click(self, path: str):
        self.set_selected_path(path)
        self.item_selected.emit(path)

    def _pick_season(self, sn: int):
        self._active_season = sn
        self._render_series()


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

        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)
        self._stat_cards = []
        for _ in range(3):
            card = QFrame()
            card.setObjectName("details")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 10, 14, 10)
            cl.setSpacing(2)
            val_lbl = QLabel("0")
            vf = QFont()
            vf.setPointSize(16)
            vf.setBold(True)
            val_lbl.setFont(vf)
            cap_lbl = QLabel("")
            cap_lbl.setStyleSheet("color: #8a909e; font-size: 8.8pt;")
            cl.addWidget(val_lbl)
            cl.addWidget(cap_lbl)
            stats_row.addWidget(card, 1)
            self._stat_cards.append((val_lbl, cap_lbl))
        root.addLayout(stats_row)

        self.list_w = QListWidget()
        self.list_w.itemSelectionChanged.connect(self._on_sel)
        root.addWidget(self.list_w, 1)

    def populate(self, settings: dict, lang: str, pretty_fn, fmt_fn, theme_id: str = "default"):
        self.title_lbl.setText(i18n.tr(lang, "history_title"))
        watched = settings.get("watched") or []
        watched_at = settings.get("watched_at") or {}
        positions = settings.get("positions") or {}
        recent = settings.get("recent") or []

        self.stat_watched.setText(i18n.tr(lang, "history_watched_count", n=len(watched)))
        self.stat_progress.setText(i18n.tr(lang, "history_in_progress", n=len(positions)))
        ep_cnt = sum(1 for p in watched if _EP_RE.search(os.path.basename(p)))
        mov_cnt = max(0, len(watched) - ep_cnt)
        est_hours = round(mov_cnt * 2.0 + ep_cnt * 0.75, 1)
        self._stat_cards[0][0].setText(str(len(watched)))
        self._stat_cards[0][1].setText(f"{i18n.tr(lang, 'hist_stat_watched')} ({mov_cnt} 🎬 · {ep_cnt} 📺)")
        self._stat_cards[1][0].setText(f"~{est_hours:g}h")
        self._stat_cards[1][1].setText(i18n.tr(lang, "hist_stat_hours"))
        self._stat_cards[2][0].setText(str(len(positions)))
        self._stat_cards[2][1].setText(i18n.tr(lang, "hist_stat_inprog"))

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
