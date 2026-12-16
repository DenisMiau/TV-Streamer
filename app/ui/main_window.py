"""Main window of TV Streamer."""
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

from PySide6.QtCore import QEvent, QFileSystemWatcher, QObject, QPoint, QPointF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QIcon, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygon, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QProgressDialog, QPushButton, QScrollArea, QSizePolicy, QSlider, QSplitter, QStackedWidget, QStyle, QSystemTrayIcon,
    QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .. import autostart, config, dlna, filelist, i18n, iptv, mkv, notify, opensubtitles, power, subtitles, themes, tmdb, torrent_engine, transcoder, updater, vlc_sync
from ..version import APP_VERSION
from ..bandwidth import BandwidthManager, expected_torrent_file_sizes, open_torrent_file, written_bytes_on_disk
from ..languages import language_name, matches_language
from ..media_server import VIDEO_EXTENSIONS, MediaServer
from ..web_server import WebRemoteServer
from . import icons
from .bug_report_dialog import BugReportDialog, pop_pending_crash
from .filelist_dialog import FileListDialog, _TrackedSeriesDialog as TrackedSeriesDialog
from .iptv_dialog import LiveTVDialog
from .library_views import BackdropBanner, HistoryView, PosterGridView, _round_pixmap
from .onboarding import QuickSetupDialog, QuickTourOverlay
from .popular_dialog import PopularDialog, WatchlistDialog
from .settings_dialog import QRDialog, SettingsDialog

log = logging.getLogger(__name__)

UNSUPPORTED_AUDIO = ("A_DTS", "A_TRUEHD", "A_MLP")
JUNK = re.compile(
    r"[ .](2160p|1080p|720p|576p|480p|4k|uhd|web[- .]?dl|webrip|bluray|blu-ray|brrip|bdrip|"
    r"hdrip|dvdrip|hdtv|x264|x265|h[ .]?264|h[ .]?265|hevc|amzn|nf|dsnp|hmax|atvp|remux|proper|repack)\b.*",
    re.IGNORECASE,
)


def pretty_name(path):
    name = os.path.splitext(os.path.basename(path))[0]
    name = JUNK.sub("", name)
    name = re.sub(r"[._]+", " ", name).strip()
    name = re.sub(r"\b(S\d{1,2}E\d{1,3})\b", lambda m: m.group(1).upper(), name, flags=re.I)
    return name or os.path.basename(path)


def fmt(seconds):
    seconds = max(0, int(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def fmt_hm(seconds):
    """Compact human-readable duration (e.g. '1h 54m', '56m', '8m')."""
    seconds = max(0, int(seconds))
    total_m = max(1, int(round(seconds / 60.0))) if seconds >= 30 else 0
    if total_m == 0:
        return f"{seconds}s"
    h, m = divmod(total_m, 60)
    if h and m:
        return f"{h}h {m:02}m"
    if h:
        return f"{h}h"
    return f"{m}m"


def make_app_icon():
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    grad = QLinearGradient(4, 10, 60, 50)
    grad.setColorAt(0.0, QColor("#38bdf8"))
    grad.setColorAt(0.5, QColor("#3b82f6"))
    grad.setColorAt(1.0, QColor("#8b5cf6"))
    p.setBrush(grad)
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(4, 9, 56, 41, 13, 13)
    p.setBrush(QColor("#ffffff"))
    p.drawPolygon(QPolygon([QPoint(26, 19), QPoint(26, 40), QPoint(45, 29)]))
    p.setBrush(grad)
    p.drawRoundedRect(20, 53, 24, 5, 3, 3)
    p.end()
    return QIcon(pm)


def make_watched_icon():
    """Modern emerald-green circular checkmark badge for watched movies/episodes."""
    pm = QPixmap(20, 20)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    grad = QLinearGradient(2, 2, 18, 18)
    grad.setColorAt(0.0, QColor("#22c55e"))
    grad.setColorAt(1.0, QColor("#10b981"))
    p.setBrush(grad)
    p.setPen(QPen(QColor("#86efac"), 1.0))
    p.drawEllipse(2, 2, 16, 16)
    pen = QPen(QColor("#ffffff"), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    path = QPainterPath()
    path.moveTo(QPointF(5.6, 10.2))
    path.lineTo(QPointF(8.8, 13.3))
    path.lineTo(QPointF(14.5, 6.8))
    p.drawPath(path)
    p.end()
    return QIcon(pm)


def make_progress_icon():
    """Modern amber ring badge for partially watched videos."""
    pm = QPixmap(20, 20)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#422d10"))
    p.setPen(QPen(QColor("#f59e0b"), 2.0))
    p.drawEllipse(3, 3, 14, 14)
    p.setBrush(QColor("#fbbf24"))
    p.setPen(Qt.NoPen)
    p.drawPie(5, 5, 10, 10, 90 * 16, -180 * 16)
    p.end()
    return QIcon(pm)


class ClickSlider(QSlider):
    """QSlider that jumps directly to the clicked position on the groove and still supports dragging."""

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.maximum() > self.minimum():
            val = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), int(event.position().x()), max(1, self.width())
            )
            self.setSliderDown(True)
            self.setValue(val)
            self.sliderMoved.emit(val)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown() and self.maximum() > self.minimum():
            val = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), int(event.position().x()), max(1, self.width())
            )
            self.setValue(val)
            self.sliderMoved.emit(val)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.isSliderDown():
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------- background tasks
class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(float)


class Task(QRunnable):
    def __init__(self, fn, *args, with_progress=False):
        super().__init__()
        self.fn, self.args, self.with_progress = fn, args, with_progress
        self.signals = _Signals()

    def run(self):
        try:
            if self.with_progress:
                result = self.fn(*self.args, progress=self.signals.progress.emit)
            else:
                result = self.fn(*self.args)
        except Exception as e:  # noqa: BLE001
            log.exception("background task failed")
            self.signals.failed.emit(str(e) or e.__class__.__name__)
        else:
            self.signals.done.emit(result)


# ---------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(config.APP_NAME)
        self.resize(1180, 740)
        self.setAcceptDrops(True)
        self._app_icon = make_app_icon()
        self._watched_icon = make_watched_icon()
        self._progress_icon = make_progress_icon()
        self._start_maximized = True
        self.setWindowIcon(self._app_icon)
        self.settings = config.load_settings()
        self.lang = self.settings.get("ui_language", "en")
        self.pool = QThreadPool.globalInstance()
        self._tasks = set()
        self.server = MediaServer()
        self.web_remote = None
        self.bandwidth = BandwidthManager()
        self.renderers = []
        self.current_renderer = None
        self.selected_path = None
        self.selected_probe = None
        self.playing_path = None
        self._playing_credits_start = None
        self._credits_dwell_sec = 0
        self._credits_advanced_for = None
        self._cancel_event = None
        self._user_stopped = False
        self._last_position = 0
        self._pending_autoplay_path = None
        self._tray_notified = False
        self._quitting = False
        self.queue = []
        self.sub_offset = 0.0
        self._active_stream_path = None
        self._active_raw_srt = None
        self.sleep_mode = "off"       # "off", "minutes", "end"
        self.sleep_remaining_sec = 0
        self.poll_busy = False
        self.user_seeking = False
        self.last_state = None
        self.duration = 0
        self.last_save = time.time()
        self._known_files = None
        self._new_files = set()
        self._pending_new_files = {}  # norm_path -> {path, size, mtime, written, ts, expected, speed, pct, eta}
        self._dl_poll_busy = False
        self._active_dl_map = {}
        self._active_dl_list = []
        self._completed_dl_names = set()
        self._kind_filter = "all"
        self._view_mode = self.settings.get("library_view", "grid")
        self._all_library_files = []
        self._poster_fetch_gen = 0
        self._quick_setup_dlg = None
        self._tour_overlay = None
        self._auto_sub_tried = set()
        self._embedded_pages = {}
        self._live_entry = None
        self._live_play_sec = 0.0
        self._live_last_tick = 0.0
        self._vlc_sync = vlc_sync.VlcSyncController()
        self._sync_vlc_next = False
        self._last_vlc_drift_check = 0.0

        self.watcher = QFileSystemWatcher(self)
        self.rescan_timer = QTimer(self, singleShot=True, interval=1500, timeout=self._populate_library)
        self.watcher.directoryChanged.connect(lambda _: self.rescan_timer.start())
        self.sleep_timer = QTimer(self, interval=1000, timeout=self._sleep_tick)
        self.dl_poll_timer = QTimer(self, interval=4000, timeout=self._poll_downloads)
        self.pending_check_timer = QTimer(self, interval=3000, timeout=self._check_pending_new_files)
        self.series_check_timer = QTimer(self, interval=2 * 3600 * 1000, timeout=self._check_tracked_series_bg)

        self._build_ui()
        self._restore_layout()
        self._setup_tray()
        self._setup_shortcuts()
        self._apply_language()
        self._populate_library()
        if self.settings.get("web_remote_enabled"):
            self._sync_web_remote()
        self._sync_builtin_torrent_engine()

        self.poll_timer = QTimer(self, interval=1000, timeout=self._poll)
        self.volume_timer = QTimer(self, singleShot=True, interval=300, timeout=self._apply_volume)
        self.dl_poll_timer.start()
        self.series_check_timer.start()
        QTimer.singleShot(100, self.refresh_tvs)
        QTimer.singleShot(500, self._sync_builtin_torrent_engine)
        QTimer.singleShot(650, self._maybe_run_onboarding)
        QTimer.singleShot(1200, self._check_pending_crash)
        QTimer.singleShot(2500, self._run_auto_cleanup)
        QTimer.singleShot(4000, self._check_updates_auto)
        QTimer.singleShot(20000, self._check_tracked_series_bg)
        QTimer.singleShot(25000, self._check_watchlist_bg)

    # ------------------------------------------------------------ helpers
    def t(self, key, /, **kwargs):
        return i18n.tr(self.lang, key, **kwargs)

    def run(self, fn, *args, done=None, failed=None, progress=None):
        task = Task(fn, *args, with_progress=progress is not None)
        self._tasks.add(task)

        def cleanup(*_):
            self._tasks.discard(task)

        if done:
            task.signals.done.connect(done, Qt.QueuedConnection)
        if progress:
            task.signals.progress.connect(progress, Qt.QueuedConnection)
        task.signals.failed.connect(
            failed or (lambda msg: self.status(self.t("status_error", msg=msg), error=True)),
            Qt.QueuedConnection,
        )
        task.signals.done.connect(cleanup, Qt.QueuedConnection)
        task.signals.failed.connect(cleanup, Qt.QueuedConnection)
        self.pool.start(task)

    def status(self, text, error=False):
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #ff6b6b;" if error else "color: #9aa4b2;")

    def save_settings(self):
        try:
            config.save_settings(self.settings)
        except OSError:
            log.exception("could not save settings")

    # ------------------------------------------------------------ UI construction
    def _build_ui(self):
        central = QWidget()
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # --- Left Navigation Sidebar (clean Plex/Infuse rail)
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(226)
        sb = QVBoxLayout(sidebar)
        sb.setContentsMargins(12, 16, 12, 14)
        sb.setSpacing(4)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(9)
        brand_row.setContentsMargins(6, 0, 6, 12)
        self.brand_icon_lbl = QLabel()
        self.brand_icon_lbl.setFixedSize(22, 22)
        brand_txt = QLabel(config.APP_NAME)
        bf = QFont()
        bf.setPointSize(11)
        bf.setBold(True)
        brand_txt.setFont(bf)
        brand_row.addWidget(self.brand_icon_lbl)
        brand_row.addWidget(brand_txt, 1)
        sb.addLayout(brand_row)

        self.profile_combo = QComboBox()
        self.profile_combo.setCursor(Qt.PointingHandCursor)
        self.profile_combo.setStyleSheet("padding: 4px 8px; font-size: 8.6pt; margin-bottom: 6px;")
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        sb.addWidget(self.profile_combo)

        def nav_btn(slot, active=False):
            btn = QPushButton()
            btn.setObjectName("navBtn")
            btn.setProperty("active", active)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setIconSize(QSize(17, 17))
            btn.clicked.connect(slot)
            sb.addWidget(btn)
            return btn

        self.nav_lib_btn = nav_btn(lambda: self._switch_page("library"), active=True)
        self.popular_btn = nav_btn(self.open_popular_dialog)
        self.fl_btn = nav_btn(lambda: self.open_filelist_search())
        self.nav_tracked_btn = nav_btn(self.open_tracked_series)
        self.nav_watchlist_btn = nav_btn(self.open_watchlist)
        self.nav_iptv_btn = nav_btn(self.open_live_tv)
        self.nav_hist_btn = nav_btn(lambda: self._switch_page("history"))
        sb.addStretch()

        # Compact TV Connection Pill inside sidebar
        tv_pill = QFrame()
        tv_pill.setObjectName("tvPill")
        self.tv_pill = tv_pill
        tp = QVBoxLayout(tv_pill)
        tp.setContentsMargins(10, 8, 10, 9)
        tp.setSpacing(6)
        tv_hdr = QHBoxLayout()
        tv_hdr.setSpacing(6)
        self.tv_dot = QLabel()
        self.tv_dot.setFixedSize(8, 8)
        self.tv_dot.setStyleSheet("background: #64748b; border-radius: 4px;")
        self.tv_label = QLabel()
        self.tv_label.setStyleSheet("font-weight: 600; font-size: 8.5pt;")
        tv_hdr.addWidget(self.tv_dot)
        tv_hdr.addWidget(self.tv_label, 1)
        tp.addLayout(tv_hdr)

        self.tv_name_lbl = QLabel()
        self.tv_name_lbl.setWordWrap(True)
        self.tv_name_lbl.setMaximumWidth(186)
        self.tv_name_lbl.setStyleSheet("font-size: 8.8pt; font-weight: 500; padding: 2px 0;")
        tp.addWidget(self.tv_name_lbl)

        self.tv_combo = QComboBox()
        self.tv_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.tv_combo.setMinimumContentsLength(6)
        self.tv_combo.setMaximumWidth(186)
        self.tv_combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.tv_combo.view().setMinimumWidth(260)
        self.tv_combo.currentIndexChanged.connect(self._tv_changed)
        self.tv_combo.hide()
        tp.addWidget(self.tv_combo)

        tv_btns = QHBoxLayout()
        tv_btns.setSpacing(6)
        self.refresh_btn = QPushButton()
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.setIconSize(QSize(13, 13))
        self.refresh_btn.setStyleSheet("padding: 5px 6px; font-size: 8.2pt;")
        self.refresh_btn.clicked.connect(self.refresh_tvs)
        self.add_ip_btn = QPushButton()
        self.add_ip_btn.setCursor(Qt.PointingHandCursor)
        self.add_ip_btn.setIconSize(QSize(13, 13))
        self.add_ip_btn.setStyleSheet("padding: 5px 6px; font-size: 8.2pt;")
        self.add_ip_btn.clicked.connect(self.add_tv_by_ip)
        tv_btns.addWidget(self.refresh_btn, 1)
        tv_btns.addWidget(self.add_ip_btn, 1)
        tp.addLayout(tv_btns)
        sb.addWidget(tv_pill)
        sb.addSpacing(8)

        self.folders_menu = QMenu(self)
        self.act_add_folder = self.folders_menu.addAction("", self.add_folder)
        self.act_rem_folder = self.folders_menu.addAction("", self.remove_folder)
        self.act_rescan = self.folders_menu.addAction("", self._populate_library)
        self.folders_btn = nav_btn(
            lambda: self.folders_menu.exec(self.folders_btn.mapToGlobal(QPoint(0, self.folders_btn.height())))
        )
        self.qr_btn = nav_btn(self.show_qr_dialog)
        self.qr_btn.hide()
        self.screen_off_btn = nav_btn(lambda: power.turn_off_screen(400))
        self.screen_off_btn.setVisible(os.name == "nt")
        self.settings_btn = nav_btn(self.open_settings)
        shell.addWidget(sidebar)

        # --- Right Main Content Area
        main_col = QWidget()
        root = QVBoxLayout(main_col)
        root.setContentsMargins(14, 12, 14, 10)
        root.setSpacing(10)

        self.main_stack = QStackedWidget()

        # --- Page 0: Library | Details splitter
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(14)
        splitter = self.splitter

        lib = QWidget()
        lib_layout = QVBoxLayout(lib)
        lib_layout.setContentsMargins(0, 0, 8, 0)
        lib_layout.setSpacing(10)

        # Clean single-row Library toolbar: Kind pills | Search | Sort | Unwatched | Grid/List toggle
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.pill_all = QPushButton()
        self.pill_all.setObjectName("filterPill")
        self.pill_all.setProperty("active", True)
        self.pill_all.setCursor(Qt.PointingHandCursor)
        self.pill_all.clicked.connect(lambda: self._set_kind_filter("all"))
        self.pill_movies = QPushButton()
        self.pill_movies.setObjectName("filterPill")
        self.pill_movies.setProperty("active", False)
        self.pill_movies.setCursor(Qt.PointingHandCursor)
        self.pill_movies.clicked.connect(lambda: self._set_kind_filter("movie"))
        self.pill_series = QPushButton()
        self.pill_series.setObjectName("filterPill")
        self.pill_series.setProperty("active", False)
        self.pill_series.setCursor(Qt.PointingHandCursor)
        self.pill_series.clicked.connect(lambda: self._set_kind_filter("tv"))
        filter_row.addWidget(self.pill_all)
        filter_row.addWidget(self.pill_movies)
        filter_row.addWidget(self.pill_series)
        filter_row.addSpacing(6)

        self.search = QLineEdit()
        self.search.textChanged.connect(self._on_search_changed)
        filter_row.addWidget(self.search, 1)

        self.sort_combo = QComboBox()
        self.sort_combo.addItem("Sort: Name", "name")
        self.sort_combo.addItem("Sort: Newest", "newest")
        sidx = self.sort_combo.findData(self.settings.get("library_sort", "name"))
        self.sort_combo.setCurrentIndex(max(0, sidx))
        self.sort_combo.currentIndexChanged.connect(self._sort_changed)
        filter_row.addWidget(self.sort_combo)

        self.col_combo = QComboBox()
        self.col_combo.currentIndexChanged.connect(self._on_collection_filter_changed)
        self.col_combo.hide()
        filter_row.addWidget(self.col_combo)

        self.unwatched_check = QCheckBox()
        self.unwatched_check.setChecked(bool(self.settings.get("unwatched_only", False)))
        self.unwatched_check.toggled.connect(self._unwatched_changed)
        filter_row.addWidget(self.unwatched_check)

        self.surprise_btn = QPushButton()
        self.surprise_btn.setObjectName("filterPill")
        self.surprise_btn.setCursor(Qt.PointingHandCursor)
        self.surprise_btn.clicked.connect(self.surprise_me)
        filter_row.addWidget(self.surprise_btn)

        self.view_grid_btn = QPushButton()
        self.view_grid_btn.setObjectName("filterPill")
        self.view_grid_btn.setProperty("active", self._view_mode == "grid")
        self.view_grid_btn.setCursor(Qt.PointingHandCursor)
        self.view_grid_btn.setIconSize(QSize(15, 15))
        self.view_grid_btn.clicked.connect(lambda: self._set_view_mode("grid"))
        self.view_list_btn = QPushButton()
        self.view_list_btn.setObjectName("filterPill")
        self.view_list_btn.setProperty("active", self._view_mode == "list")
        self.view_list_btn.setCursor(Qt.PointingHandCursor)
        self.view_list_btn.setIconSize(QSize(15, 15))
        self.view_list_btn.clicked.connect(lambda: self._set_view_mode("list"))
        filter_row.addWidget(self.view_grid_btn)
        filter_row.addWidget(self.view_list_btn)
        lib_layout.addLayout(filter_row)

        # Stacked Library content: 0 = Poster Grid, 1 = Tree List
        self.lib_stack = QStackedWidget()
        self.poster_grid = PosterGridView()
        self.poster_grid.item_selected.connect(self._select_path)
        self.poster_grid.item_activated.connect(lambda p: self._select_path(p, auto_play=True))
        self.poster_grid.item_play_pc.connect(self.play_on_pc)
        self.poster_grid.item_context_menu.connect(self._show_path_context_menu)
        self.poster_grid.series_context_menu.connect(self._show_series_context_menu)
        self.lib_stack.addWidget(self.poster_grid)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIconSize(QSize(18, 18))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_context_menu)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        self.tree.itemExpanded.connect(lambda item: self._on_folder_toggled(item, True))
        self.tree.itemCollapsed.connect(lambda item: self._on_folder_toggled(item, False))
        self.lib_stack.addWidget(self.tree)
        self.lib_stack.setCurrentIndex(0 if self._view_mode == "grid" else 1)
        lib_layout.addWidget(self.lib_stack, 1)

        self.queue_frame = QFrame()
        self.queue_frame.setObjectName("details")
        qf = QVBoxLayout(self.queue_frame)
        qf.setContentsMargins(10, 8, 10, 8)
        qf.setSpacing(6)
        qhdr = QHBoxLayout()
        self.queue_label = QLabel()
        self.queue_label.setStyleSheet("font-weight: 600;")
        qhdr.addWidget(self.queue_label)
        qhdr.addStretch()
        self.q_up_btn = QToolButton()
        self.q_up_btn.setText("↑")
        self.q_up_btn.clicked.connect(lambda: self._move_queue(-1))
        self.q_down_btn = QToolButton()
        self.q_down_btn.setText("↓")
        self.q_down_btn.clicked.connect(lambda: self._move_queue(1))
        self.q_rem_btn = QToolButton()
        self.q_rem_btn.setText("✕")
        self.q_rem_btn.clicked.connect(self._remove_queue_selected)
        self.q_clear_btn = QPushButton()
        self.q_clear_btn.clicked.connect(self._clear_queue)
        qhdr.addWidget(self.q_up_btn)
        qhdr.addWidget(self.q_down_btn)
        qhdr.addWidget(self.q_rem_btn)
        qhdr.addWidget(self.q_clear_btn)
        qf.addLayout(qhdr)
        self.queue_list = QListWidget()
        self.queue_list.setMaximumHeight(110)
        qf.addWidget(self.queue_list)
        self.queue_frame.hide()
        lib_layout.addWidget(self.queue_frame)

        # --- Active torrent downloads progress card (auto-hidden when idle)
        self.dl_frame = QFrame()
        self.dl_frame.setObjectName("details")
        df = QVBoxLayout(self.dl_frame)
        df.setContentsMargins(10, 8, 10, 8)
        df.setSpacing(6)
        dl_hdr = QHBoxLayout()
        dl_hdr.setSpacing(8)
        self.dl_title_lbl = QLabel()
        self.dl_title_lbl.setStyleSheet("font-weight: 700; font-size: 9.5pt;")
        dl_hdr.addWidget(self.dl_title_lbl)
        dl_hdr.addStretch()
        self.dl_limit_lbl = QLabel()
        self.dl_limit_lbl.setStyleSheet("color: #9aa4b2; font-size: 8.5pt;")
        dl_hdr.addWidget(self.dl_limit_lbl)
        self.dl_limit_combo = QComboBox()
        self.dl_limit_combo.setStyleSheet("padding: 2px 6px; font-size: 8.4pt;")
        for val in (0.0, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0, "custom"):
            self.dl_limit_combo.addItem(str(val), val)
        self.dl_limit_combo.currentIndexChanged.connect(self._on_dl_limit_changed)
        dl_hdr.addWidget(self.dl_limit_combo)
        df.addLayout(dl_hdr)
        self.dl_items_layout = QVBoxLayout()
        self.dl_items_layout.setSpacing(5)
        df.addLayout(self.dl_items_layout)
        self.dl_shutdown_chk = QCheckBox()
        self.dl_shutdown_chk.setStyleSheet("font-size: 8.6pt; color: #9aa4b2;")
        df.addWidget(self.dl_shutdown_chk)
        self.dl_frame.hide()
        lib_layout.addWidget(self.dl_frame)
        splitter.addWidget(lib)

        # --- Details Panel with Cinematic Backdrop Hero (scrollable for smaller / high-DPI screens)
        details_scroll = QScrollArea()
        details_scroll.setWidgetResizable(True)
        details_scroll.setFrameShape(QFrame.NoFrame)
        details_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        details = QFrame(details_scroll)
        details.setObjectName("details")
        d = QVBoxLayout(details)
        d.setContentsMargins(16, 16, 16, 16)
        d.setSpacing(10)

        self.backdrop_banner = BackdropBanner()
        d.addWidget(self.backdrop_banner)

        header_row = QHBoxLayout()
        header_row.setSpacing(14)
        self.poster_label = QLabel()
        self.poster_label.setFixedSize(112, 168)
        self.poster_label.setAlignment(Qt.AlignCenter)
        self.poster_label.setStyleSheet("background: transparent; border: none;")
        self.poster_label.hide()
        header_row.addWidget(self.poster_label, 0, Qt.AlignTop)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(6)
        self.title_label = QLabel()
        self.title_label.setWordWrap(True)
        tf = QFont()
        tf.setPointSize(15)
        tf.setBold(True)
        self.title_label.setFont(tf)
        meta_col.addWidget(self.title_label)

        self.tmdb_meta_label = QLabel("")
        self.tmdb_meta_label.setStyleSheet("color: #e5b84b; font-weight: 600; font-size: 9.5pt;")
        self.tmdb_meta_label.hide()
        meta_col.addWidget(self.tmdb_meta_label)

        self.runtime_label = QLabel("")
        self.runtime_label.setStyleSheet("color: #93c5fd; font-weight: 600; font-size: 9pt;")
        self.runtime_label.hide()
        meta_col.addWidget(self.runtime_label)

        self.tech_badges_row = QHBoxLayout()
        self.tech_badges_row.setSpacing(6)
        meta_col.addLayout(self.tech_badges_row)

        self.tmdb_overview = QLabel("")
        self.tmdb_overview.setWordWrap(True)
        self.tmdb_overview.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.tmdb_overview.setStyleSheet("font-size: 9.8pt;")
        self.tmdb_overview_scroll = QScrollArea()
        self.tmdb_overview_scroll.setWidgetResizable(True)
        self.tmdb_overview_scroll.setFrameShape(QFrame.NoFrame)
        self.tmdb_overview_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.tmdb_overview_scroll.setMinimumHeight(64)
        self.tmdb_overview_scroll.setMaximumHeight(190)
        ov_container = QWidget()
        ov_container.setStyleSheet("background: transparent;")
        ov_lay = QVBoxLayout(ov_container)
        ov_lay.setContentsMargins(0, 0, 6, 0)
        ov_lay.addWidget(self.tmdb_overview)
        ov_lay.addStretch()
        self.tmdb_overview_scroll.setWidget(ov_container)
        self.tmdb_overview_scroll.hide()
        meta_col.addWidget(self.tmdb_overview_scroll)

        self.warn_label = QLabel("")
        self.warn_label.setWordWrap(True)
        self.warn_label.setStyleSheet("color: #f59e0b;")
        self.warn_label.hide()
        meta_col.addWidget(self.warn_label)
        meta_col.addStretch()
        header_row.addLayout(meta_col, 1)
        d.addLayout(header_row)

        d.addSpacing(2)
        self.sub_label = QLabel()
        d.addWidget(self.sub_label)
        self.sub_combo = QComboBox()
        self.sub_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.sub_combo.currentIndexChanged.connect(self._update_quick_translate_btn)
        d.addWidget(self.sub_combo)

        self.quick_translate_btn = QPushButton()
        self.quick_translate_btn.setCursor(Qt.PointingHandCursor)
        self.quick_translate_btn.setIconSize(QSize(15, 15))
        self.quick_translate_btn.clicked.connect(self._quick_translate_clicked)
        self.quick_translate_btn.hide()
        d.addWidget(self.quick_translate_btn)

        self.resume_check = QCheckBox()
        self.resume_check.hide()
        d.addWidget(self.resume_check)

        play_row = QHBoxLayout()
        play_row.setSpacing(8)
        self.play_btn = QPushButton()
        self.play_btn.setObjectName("playButton")
        self.play_btn.setCursor(Qt.PointingHandCursor)
        self.play_btn.setIconSize(QSize(18, 18))
        self.play_btn.setMinimumHeight(48)
        self.play_btn.setEnabled(False)
        self.play_btn.clicked.connect(self.play_selected)
        play_row.addWidget(self.play_btn, 1)

        self.play_pc_btn = QPushButton()
        self.play_pc_btn.setCursor(Qt.PointingHandCursor)
        self.play_pc_btn.setIconSize(QSize(16, 16))
        self.play_pc_btn.setMinimumHeight(48)
        self.play_pc_btn.setEnabled(False)
        self.play_pc_btn.clicked.connect(self.play_on_pc)
        play_row.addWidget(self.play_pc_btn)

        self.play_tv_pc_btn = QPushButton()
        self.play_tv_pc_btn.setCursor(Qt.PointingHandCursor)
        self.play_tv_pc_btn.setMinimumHeight(48)
        self.play_tv_pc_btn.setEnabled(False)
        self.play_tv_pc_btn.clicked.connect(self.play_tv_and_pc)
        play_row.addWidget(self.play_tv_pc_btn)
        d.addLayout(play_row)

        prog_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.hide()
        prog_row.addWidget(self.progress, 1)
        self.cancel_btn = QPushButton()
        self.cancel_btn.clicked.connect(self.cancel_current_task)
        self.cancel_btn.hide()
        prog_row.addWidget(self.cancel_btn)
        d.addLayout(prog_row)

        # --- Collapsible Advanced Options
        self.adv_toggle_btn = QPushButton()
        self.adv_toggle_btn.setObjectName("linkToggle")
        self.adv_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.adv_toggle_btn.clicked.connect(self._toggle_advanced)
        d.addWidget(self.adv_toggle_btn)

        self.adv_panel = QWidget()
        adv = QVBoxLayout(self.adv_panel)
        adv.setContentsMargins(4, 4, 4, 4)
        adv.setSpacing(8)

        self.file_label = QLabel("")
        self.file_label.setWordWrap(True)
        self.file_label.setStyleSheet("color: #8a909e; font-size: 9pt;")
        self.file_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        adv.addWidget(self.file_label)
        self.info_label = QLabel("")
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet("color: #8a909e; font-size: 9pt;")
        adv.addWidget(self.info_label)

        self.audio_label = QLabel()
        self.audio_label.hide()
        adv.addWidget(self.audio_label)
        self.audio_combo = QComboBox()
        self.audio_combo.currentIndexChanged.connect(self._audio_changed)
        self.audio_combo.hide()
        adv.addWidget(self.audio_combo)

        sub_tools = QHBoxLayout()
        self.load_srt_btn = QPushButton()
        self.load_srt_btn.setMinimumHeight(30)
        self.load_srt_btn.clicked.connect(self.load_external_srt)
        sub_tools.addWidget(self.load_srt_btn)
        self.search_sub_btn = QPushButton()
        self.search_sub_btn.setMinimumHeight(30)
        self.search_sub_btn.clicked.connect(self.search_online_subtitles)
        sub_tools.addWidget(self.search_sub_btn)
        self.translate_sub_btn = QPushButton()
        self.translate_sub_btn.setMinimumHeight(30)
        self.translate_sub_btn.clicked.connect(self.translate_current_subtitle)
        sub_tools.addWidget(self.translate_sub_btn)
        sub_tools.addStretch()
        adv.addLayout(sub_tools)

        sync_row = QHBoxLayout()
        self.sub_sync_label = QLabel()
        sync_row.addWidget(self.sub_sync_label)
        btn_m = QPushButton("−0.5s")
        btn_m.setFixedWidth(62)
        btn_m.setMinimumHeight(30)
        btn_m.clicked.connect(lambda: self._nudge_sub_offset(-0.5))
        self.sub_offset_label = QLabel("0.0s")
        self.sub_offset_label.setMinimumWidth(48)
        self.sub_offset_label.setAlignment(Qt.AlignCenter)
        btn_p = QPushButton("+0.5s")
        btn_p.setFixedWidth(62)
        btn_p.setMinimumHeight(30)
        btn_p.clicked.connect(lambda: self._nudge_sub_offset(0.5))
        self.sub_sync_reset_btn = QPushButton()
        self.sub_sync_reset_btn.setMinimumHeight(30)
        self.sub_sync_reset_btn.clicked.connect(lambda: self._set_sub_offset(0.0))
        self.sub_sync_apply_btn = QPushButton()
        self.sub_sync_apply_btn.setMinimumHeight(30)
        self.sub_sync_apply_btn.clicked.connect(self.apply_subtitle_sync)
        sync_row.addWidget(btn_m)
        sync_row.addWidget(self.sub_offset_label)
        sync_row.addWidget(btn_p)
        sync_row.addWidget(self.sub_sync_reset_btn)
        sync_row.addWidget(self.sub_sync_apply_btn)
        sync_row.addStretch()
        adv.addLayout(sync_row)

        self.auto_next_check = QCheckBox()
        self.auto_next_check.setChecked(bool(self.settings.get("auto_play_next", False)))
        self.auto_next_check.toggled.connect(self._auto_next_changed)
        adv.addWidget(self.auto_next_check)

        self.drop_hint = QLabel()
        self.drop_hint.setWordWrap(True)
        self.drop_hint.setStyleSheet("color: #6b7380; font-size: 9pt;")
        adv.addWidget(self.drop_hint)
        self.shortcuts_hint = QLabel()
        self.shortcuts_hint.setWordWrap(True)
        self.shortcuts_hint.setStyleSheet("color: #6b7380; font-size: 9pt;")
        adv.addWidget(self.shortcuts_hint)

        self.adv_panel.hide()
        d.addWidget(self.adv_panel)
        d.addStretch()
        details_scroll.setWidget(details)
        splitter.addWidget(details_scroll)
        splitter.setSizes([680, 440])
        self.main_stack.addWidget(splitter)

        # --- Page 1: Watch History & Stats
        self.history_view = HistoryView()
        self.history_view.select_requested.connect(self._select_path)
        self.history_view.play_requested.connect(lambda p: (self._switch_page("library"), self._select_path(p, auto_play=True)))
        self.main_stack.addWidget(self.history_view)

        root.addWidget(self.main_stack, 1)

        # --- Modern Bottom Mini-Player Bar (Spotify / Plex style)
        bar = QFrame()
        bar.setObjectName("nowPlaying")
        b = QVBoxLayout(bar)
        b.setContentsMargins(14, 10, 14, 10)
        b.setSpacing(6)

        now_row = QHBoxLayout()
        now_row.setSpacing(10)
        self.mini_poster = QLabel()
        self.mini_poster.setFixedSize(32, 46)
        self.mini_poster.hide()
        now_row.addWidget(self.mini_poster)
        self.now_label = QLabel()
        self.now_label.setStyleSheet("font-weight: 600;")
        now_row.addWidget(self.now_label, 1)
        self.sleep_label = QLabel()
        self.sleep_label.setStyleSheet("font-size: 9pt;")
        now_row.addWidget(self.sleep_label)
        self.sleep_combo = QComboBox()
        for val in ("off", 15, 30, 45, 60, 90, "end"):
            self.sleep_combo.addItem(str(val), val)
        self.sleep_combo.currentIndexChanged.connect(self._sleep_changed)
        now_row.addWidget(self.sleep_combo)
        self.sleep_action_combo = QComboBox()
        for act in ("stop", "sleep", "shutdown"):
            self.sleep_action_combo.addItem(act, act)
        now_row.addWidget(self.sleep_action_combo)
        self.sleep_countdown_label = QLabel("")
        self.sleep_countdown_label.setStyleSheet("color: #f59e0b; font-weight: 600;")
        self.sleep_countdown_label.hide()
        now_row.addWidget(self.sleep_countdown_label)
        b.addLayout(now_row)

        controls = QHBoxLayout()
        controls.setSpacing(6)

        def tool(slot, text=None):
            btn = QToolButton()
            btn.setCursor(Qt.PointingHandCursor)
            if text:
                btn.setText(text)
            btn.setIconSize(QSize(16, 16))
            btn.setMinimumSize(36, 32)
            btn.clicked.connect(slot)
            controls.addWidget(btn)
            return btn

        self.pp_btn = tool(self.toggle_pause)
        self.stop_btn = tool(self.stop)
        self.back_btn = tool(lambda: self.skip(-10), "−10s")
        self.fwd_btn = tool(lambda: self.skip(30), "+30s")
        self.next_ep_btn = tool(self.play_next_episode, "⏭")
        self.next_ep_btn.hide()
        self.sync_pc_btn = tool(self.sync_vlc_to_tv, "🔄 Sync PC")
        self.sync_pc_btn.hide()
        self.live_jump_btn = QPushButton("🔴 LIVE")
        self.live_jump_btn.setCursor(Qt.PointingHandCursor)
        self.live_jump_btn.setFixedHeight(32)
        self.live_jump_btn.setStyleSheet(
            "background: #7f1d1d; color: #fecaca; border: 1px solid #ef4444; "
            "border-radius: 8px; padding: 0 10px; font-weight: 700; font-size: 8.5pt;"
        )
        self.live_jump_btn.clicked.connect(self.jump_to_live)
        self.live_jump_btn.hide()
        controls.addWidget(self.live_jump_btn)
        self.pos_label = QLabel("0:00")
        self.pos_label.setMinimumWidth(52)
        self.pos_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        controls.addWidget(self.pos_label)
        self.seek_slider = ClickSlider(Qt.Horizontal)
        self.seek_slider.setCursor(Qt.PointingHandCursor)
        self.seek_slider.setRange(0, 0)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "user_seeking", True))
        self.seek_slider.sliderReleased.connect(self._seek_released)
        self.seek_slider.sliderMoved.connect(lambda v: self.pos_label.setText(fmt(v)))
        controls.addWidget(self.seek_slider, 1)
        self.dur_label = QLabel("0:00")
        self.dur_label.setMinimumWidth(52)
        controls.addWidget(self.dur_label)
        controls.addSpacing(12)
        self.mute_btn = tool(self.toggle_mute)
        self.mute_btn.setCheckable(True)
        self.vol_slider = ClickSlider(Qt.Horizontal)
        self.vol_slider.setCursor(Qt.PointingHandCursor)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setFixedWidth(120)
        self.vol_slider.valueChanged.connect(self._volume_moved)
        controls.addWidget(self.vol_slider)
        self.vol_label = QLabel("–")
        self.vol_label.setMinimumWidth(28)
        controls.addWidget(self.vol_label)
        b.addLayout(controls)
        root.addWidget(bar)
        self._set_controls_enabled(False)

        shell.addWidget(main_col, 1)

        self.status_label = QLabel("")
        self.statusBar().addWidget(self.status_label, 1)
        self.disk_label = QLabel("")
        self.disk_label.setStyleSheet("color: #8a909e; padding: 0 8px; font-size: 8.8pt;")
        self.statusBar().addPermanentWidget(self.disk_label)
        self.setCentralWidget(central)

        self._refresh_icons()

        quit_action = QAction("Quit", self, shortcut="Ctrl+Q", triggered=self.close)
        self.addAction(quit_action)

    def _refresh_icons(self):
        c = themes.theme_tokens(self.settings.get("ui_theme", "default"))
        fg = c["text"]
        mu = c["muted"]
        self.brand_icon_lbl.setPixmap(icons.pixmap("tv", c["primary_a"], 20))
        self.nav_lib_btn.setIcon(icons.icon("library", fg, 17))
        self.popular_btn.setIcon(icons.icon("popular", mu, 17))
        self.fl_btn.setIcon(icons.icon("search", mu, 17))
        self.nav_tracked_btn.setIcon(icons.icon("bell", mu, 17))
        self.nav_watchlist_btn.setIcon(icons.icon("bookmark", mu, 17))
        self.nav_iptv_btn.setIcon(icons.icon("tv", mu, 17))
        self.nav_hist_btn.setIcon(icons.icon("history", mu, 17))
        self.folders_btn.setIcon(icons.icon("folder", mu, 17))
        self.qr_btn.setIcon(icons.icon("qr", mu, 17))
        self.screen_off_btn.setIcon(icons.icon("monitor_off", mu, 17))
        self.settings_btn.setIcon(icons.icon("settings", mu, 17))
        self.refresh_btn.setIcon(icons.icon("refresh", mu, 14))
        self.add_ip_btn.setIcon(icons.icon("plus", mu, 14))
        self.view_grid_btn.setIcon(icons.icon("grid", fg if self._view_mode == "grid" else mu, 15))
        self.view_list_btn.setIcon(icons.icon("list", fg if self._view_mode == "list" else mu, 15))
        self.quick_translate_btn.setIcon(icons.icon("globe", fg, 15))
        self.play_btn.setIcon(icons.icon("play", "#ffffff", 18))
        self.play_pc_btn.setIcon(icons.icon("monitor", fg, 16))
        self.pp_btn.setIcon(icons.icon("pause" if self.last_state in ("PLAYING", "TRANSITIONING") else "play", fg, 16))
        self.stop_btn.setIcon(icons.icon("stop", fg, 15))
        self.mute_btn.setIcon(icons.icon("mute" if self.mute_btn.isChecked() else "volume", fg, 16))
        self.backdrop_banner.set_theme_color(c["card"])

    def _set_active_nav(self, active_key: str):
        mapping = (
            ("library", self.nav_lib_btn),
            ("popular", self.popular_btn),
            ("search", self.fl_btn),
            ("tracked", self.nav_tracked_btn),
            ("watchlist", self.nav_watchlist_btn),
            ("iptv", self.nav_iptv_btn),
            ("history", self.nav_hist_btn),
        )
        for key, btn in mapping:
            btn.setProperty("active", key == active_key)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _reset_embedded_pages(self):
        cur = self.main_stack.currentWidget()
        was_embedded = cur in self._embedded_pages.values()
        for w in list(self._embedded_pages.values()):
            w._closed = True
            self.main_stack.removeWidget(w)
            w.deleteLater()
        self._embedded_pages.clear()
        if was_embedded:
            self._switch_page("library")

    def _switch_page(self, page: str):
        if page == "history":
            self.main_stack.setCurrentWidget(self.history_view)
            self._set_active_nav("history")
            self.history_view.populate(
                self.settings, self.lang, pretty_name, fmt,
                theme_id=self.settings.get("ui_theme", "default"),
            )
            return
        if page in self._embedded_pages:
            self.main_stack.setCurrentWidget(self._embedded_pages[page])
            self._set_active_nav(page)
            return
        self.main_stack.setCurrentWidget(self.splitter)
        self._set_active_nav("library")

    def _set_kind_filter(self, kind: str):
        self._kind_filter = kind
        for btn, k in ((self.pill_all, "all"), (self.pill_movies, "movie"), (self.pill_series, "tv")):
            btn.setProperty("active", k == kind)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._filter_library(self.search.text())
        self._rebuild_poster_grid()

    def _set_view_mode(self, mode: str):
        self._view_mode = mode
        self.settings["library_view"] = mode
        self.save_settings()
        self.lib_stack.setCurrentIndex(0 if mode == "grid" else 1)
        for btn, m in ((self.view_grid_btn, "grid"), (self.view_list_btn, "list")):
            btn.setProperty("active", m == mode)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._refresh_icons()
        if mode == "grid":
            self._rebuild_poster_grid()

    def _on_search_changed(self, text: str):
        self._filter_library(text)
        if self._view_mode == "grid":
            self._rebuild_poster_grid()

    def surprise_me(self):
        watched_set = {os.path.normcase(p) for p in (self.settings.get("watched") or [])}
        unwatched = [p for p in self._all_library_files if os.path.normcase(p) not in watched_set and os.path.isfile(p)]
        if not unwatched:
            self.status(self.t("surprise_empty"), error=True)
            return
        movies = [p for p in unwatched if not re.search(r"\bS\d{1,2}E\d{1,3}\b", os.path.basename(p), re.I)]
        pick = random.choice(movies or unwatched)
        self._switch_page("library")
        self._select_path(pick)
        self.status(f"🎲  {pretty_name(pick)}")

    def _set_controls_enabled(self, enabled):
        for w in (self.pp_btn, self.stop_btn, self.seek_slider):
            w.setEnabled(enabled)

    def _toggle_advanced(self):
        vis = not self.adv_panel.isVisible()
        self.adv_panel.setVisible(vis)
        self.adv_toggle_btn.setText(self.t("adv_hide" if vis else "adv_show"))

    def _apply_language(self):
        self.nav_lib_btn.setText("  " + self.t("nav_library"))
        self._update_tracked_nav_label()
        self._update_watchlist_nav_label()
        self.nav_iptv_btn.setText("  " + self.t("nav_iptv"))
        self._refresh_profile_combo()
        self.nav_hist_btn.setText("  " + self.t("nav_history"))
        self.fl_btn.setText("  " + self.t("fl_btn_friendly").lstrip("🔍🔎 "))
        self.fl_btn.setToolTip(filelist.provider_label(self.settings))
        self.popular_btn.setText("  " + self.t("popular_btn_friendly").lstrip("🔥⭐🎬 "))
        self.folders_btn.setText("  " + self.t("folders_menu").lstrip("📁📂 "))
        self.qr_btn.setText("  " + self.t("qr_btn").lstrip("📱 "))
        self.screen_off_btn.setText("  " + self.t("screen_off_btn"))
        self.screen_off_btn.setToolTip(self.t("screen_off_tip"))
        self.settings_btn.setText("  " + self.t("settings_btn").lstrip("⚙ "))
        self.tv_label.setText(self.t("tv_label").rstrip(":"))
        self.refresh_btn.setText(self.t("refresh"))
        self.refresh_btn.setToolTip(self.t("refresh"))
        self.add_ip_btn.setText(self.t("add_ip_short"))
        self.add_ip_btn.setToolTip(self.t("add_tv_ip"))
        self.pill_all.setText(self.t("filter_all"))
        self.pill_movies.setText(self.t("filter_movies"))
        self.pill_series.setText(self.t("filter_series"))
        self.view_grid_btn.setToolTip(self.t("view_grid"))
        self.view_list_btn.setToolTip(self.t("view_list"))
        self.act_add_folder.setText(self.t("add_folder"))
        self.act_rem_folder.setText(self.t("remove_folder"))
        self.act_rescan.setText(self.t("rescan"))
        self.adv_toggle_btn.setText(self.t("adv_hide" if self.adv_panel.isVisible() else "adv_show"))
        self.search.setPlaceholderText(self.t("search_placeholder"))
        self.sub_label.setText(self.t("subtitles_label"))
        self.load_srt_btn.setText(self.t("load_srt"))
        self.search_sub_btn.setText(self.t("search_online_sub"))
        self.search_sub_btn.setToolTip(opensubtitles.provider_label(self.settings))
        self.translate_sub_btn.setText(self.t("translate_sub"))
        self.sub_sync_label.setText(self.t("sub_sync_label"))
        self.sub_sync_reset_btn.setText(self.t("sub_sync_reset"))
        self.sub_sync_apply_btn.setText(self.t("sub_sync_apply"))
        self.sort_combo.setItemText(0, self.t("sort_name"))
        self.sort_combo.setItemText(1, self.t("sort_newest"))
        self.unwatched_check.setText(self.t("unwatched_only"))
        self.surprise_btn.setText(self.t("surprise_btn"))
        self.queue_label.setText(self.t("queue_title"))
        self.q_clear_btn.setText(self.t("queue_clear"))
        self.dl_title_lbl.setText(self.t("dl_active_title"))
        self.dl_limit_lbl.setText(self.t("dl_limit_lbl"))
        self._refresh_dl_limit_combo()
        self._refresh_collection_combo()
        self.dl_shutdown_chk.setText(self.t("dl_shutdown_chk"))
        self.sleep_label.setText(self.t("sleep_timer_label"))
        for i, key in enumerate(("sleep_off", "sleep_15", "sleep_30", "sleep_45", "sleep_60", "sleep_90", "sleep_end")):
            self.sleep_combo.setItemText(i, self.t(key))
        for i, key in enumerate(("sleep_act_stop", "sleep_act_sleep", "sleep_act_shutdown")):
            self.sleep_action_combo.setItemText(i, self.t(key))
        self.audio_label.setText(self.t("audio_label"))
        self.cancel_btn.setText(self.t("cancel"))
        self.auto_next_check.setText(self.t("auto_next"))
        self.drop_hint.setText(self.t("hint_drop"))
        self.shortcuts_hint.setText(self.t("shortcuts_hint"))
        self.play_btn.setText("  " + self.t("play_on_tv"))
        self.play_pc_btn.setText(" " + self.t("play_pc_btn"))
        self.play_pc_btn.setToolTip(self.t("play_pc_tip"))
        self.play_tv_pc_btn.setText("📺+🖥 " + self.t("play_tv_pc_btn"))
        self.play_tv_pc_btn.setToolTip(self.t("play_tv_pc_tip"))
        if hasattr(self, "tray_show_act"):
            self.tray_show_act.setText(self.t("tray_show"))
            self.tray_pp_act.setText(self.t("tip_play_pause"))
            self.tray_stop_act.setText(self.t("tip_stop"))
            self.tray_quit_act.setText(self.t("tray_quit"))
        self.pp_btn.setToolTip(self.t("tip_play_pause"))
        self.stop_btn.setToolTip(self.t("tip_stop"))
        self.back_btn.setToolTip(self.t("tip_back_10"))
        self.fwd_btn.setToolTip(self.t("tip_fwd_30"))
        self.next_ep_btn.setText(self.t("next_ep_btn"))
        self.next_ep_btn.setToolTip(self.t("next_ep_tip"))
        self.sync_pc_btn.setText(self.t("sync_pc_btn"))
        self.sync_pc_btn.setToolTip(self.t("sync_pc_tip"))
        self.live_jump_btn.setText(self.t("iptv_back_to_live"))
        self.live_jump_btn.setToolTip(self.t("iptv_live_tip"))
        self.mute_btn.setToolTip(self.t("tip_mute"))
        if not self.selected_path:
            self.title_label.setText(self.t("select_video"))
        if not self.playing_path:
            self.now_label.setText(self.t("nothing_playing"))
            self.mini_poster.hide()
        if not self.renderers:
            self.tv_name_lbl.setText(self.t("no_tv_combo"))
        if not self.renderers and self.tv_combo.count() == 1:
            self.tv_combo.setItemText(0, self.t("no_tv_combo"))

    def _update_tracked_nav_label(self):
        n = len(self.settings.get("tracked_series") or [])
        base = self.t("nav_tracked")
        self.nav_tracked_btn.setText(f"  {base} ({n})" if n else f"  {base}")

    def _update_watchlist_nav_label(self):
        wl = self.settings.get("watchlist") or []
        n = len(wl)
        avail = sum(1 for x in wl if x.get("available"))
        base = self.t("nav_watchlist")
        if avail:
            self.nav_watchlist_btn.setText(f"  {base} ({n} · {avail}✓)")
        elif n:
            self.nav_watchlist_btn.setText(f"  {base} ({n})")
        else:
            self.nav_watchlist_btn.setText(f"  {base}")

    def open_watchlist(self):
        w = self._embedded_pages.get("watchlist")
        if w is None:
            w = WatchlistDialog(
                self.settings, self.lang,
                on_search_filelist=self.open_filelist_search,
                on_changed=self._update_watchlist_nav_label,
                parent=self.main_stack,
                embedded=True,
            )
            self._embedded_pages["watchlist"] = w
            self.main_stack.addWidget(w)
        else:
            w.refresh()
        self._switch_page("watchlist")
        self._update_watchlist_nav_label()

    def open_live_tv(self):
        w = self._embedded_pages.get("iptv")
        if w is None:
            w = LiveTVDialog(
                self.settings, self.lang,
                on_play_tv=self.play_live_stream,
                parent=self.main_stack,
                embedded=True,
            )
            self._embedded_pages["iptv"] = w
            self.main_stack.addWidget(w)
        self._switch_page("iptv")

    def play_live_stream(self, stream_url: str, title: str):
        r = self.current_renderer
        if not r:
            QMessageBox.information(self, config.APP_NAME, self.t("msg_no_tv"))
            return
        if not transcoder.ffmpeg_path():
            QMessageBox.warning(self, config.APP_NAME, self.t("iptv_no_ffmpeg"))
            return
        if iptv.needs_ytdlp(stream_url):
            self.status(f"⏳ {title}…")
            self.run(
                iptv.resolve_stream_url, stream_url,
                done=lambda resolved: self._start_live_resolved(resolved, title),
                failed=lambda msg: self.status(msg, error=True),
            )
            return
        self._start_live_resolved(stream_url, title)

    def _start_live_resolved(self, stream_url: str, title: str):
        r = self.current_renderer
        if not r:
            return
        live_fmt = "hls" if getattr(r, "is_chromecast", False) else "ts"
        entry = self.server.publish_live(stream_url, title, fmt=live_fmt)
        if live_fmt == "hls":
            ff = transcoder.ffmpeg_path()
            if ff:
                entry.ensure_started(ff)
        local_ip = dlna.local_ip_towards(r.ip)
        url, didl = self.server.didl_live(entry, local_ip)
        self.playing_path = None
        self._live_entry = entry
        self._live_play_sec = 0.0
        self._live_last_tick = time.monotonic()
        self._user_stopped = False
        self.status(self.t("status_sending", tv=r.name))
        self.now_label.setText(self.t("iptv_live_now", name=title))
        self.mini_poster.hide()
        self.live_jump_btn.show()
        self._set_controls_enabled(True)
        self.seek_slider.setRange(0, 1)
        self.seek_slider.setValue(1)
        self.pos_label.setText("LIVE")
        self.dur_label.setText("LIVE")

        def done(_):
            self.status(self.t("iptv_live_now", name=title))
            if not self.poll_timer.isActive():
                self.poll_timer.start()

        def failed(msg):
            self._live_entry = None
            self.live_jump_btn.hide()
            self.server.stop_live()
            self.status(self.t("status_play_failed", msg=msg), error=True)

        self.run(r.load, url, didl, done=done, failed=failed)

    def _seek_live(self, target_sec: float, snap_live: bool = False):
        r = self.current_renderer
        entry = self._live_entry
        if not r or not entry:
            return
        buf = entry.buffered_seconds()
        if snap_live or target_sec >= max(0.0, buf - 3.0):
            offset = entry.live_edge_offset()
            self._live_play_sec = buf
            snap_live = True
        else:
            clamped = max(0.0, min(float(target_sec), buf))
            offset = entry.offset_for_second(clamped)
            self._live_play_sec = clamped
        self._live_last_tick = time.monotonic()
        local_ip = dlna.local_ip_towards(r.ip)
        url, didl = self.server.didl_live(entry, local_ip, offset=offset)
        behind = max(0, int(buf - self._live_play_sec))
        self.pos_label.setText("LIVE" if snap_live or behind < 4 else f"-{fmt(behind)}")
        self.seek_slider.setValue(int(self._live_play_sec))
        self.run(r.load, url, didl, done=lambda _: self._poll(), failed=lambda msg: self.status(self.t("status_play_failed", msg=msg), error=True))

    def jump_to_live(self):
        if self._live_entry:
            self._seek_live(self._live_entry.buffered_seconds(), snap_live=True)

    def _check_watchlist_bg(self):
        if not self.settings.get("watchlist") or not filelist.is_configured(self.settings):
            return

        def done(newly):
            if newly:
                self.save_settings()
                self._update_watchlist_nav_label()
                prov = filelist.provider_label(self.settings)
                for item in newly:
                    msg = self.t("wl_notify_avail", prov=prov, title=item.get("title", ""))
                    self.status(msg)
                    if hasattr(self, "tray") and self.tray.isVisible():
                        self.tray.showMessage(config.APP_NAME, msg, self._app_icon, 7000)
                    self.run(notify.send_notification, dict(self.settings), msg, done=lambda _: None, failed=lambda _: None)

        self.run(filelist.check_watchlist, self.settings, done=done, failed=lambda _: None)

    def _refresh_profile_combo(self):
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        active = (self.settings.get("active_profile") or "").strip()
        self.profile_combo.addItem(f"👤  {self.t('profile_default')}", ("profile", ""))
        for p in config.list_profiles(self.settings):
            self.profile_combo.addItem(f"👤  {p}", ("profile", p))
        self.profile_combo.addItem(self.t("profile_new"), ("new", ""))
        if active:
            self.profile_combo.addItem(f"🗑  {self.t('profile_manage')}", ("delete", active))
        idx = self.profile_combo.findData(("profile", active))
        self.profile_combo.setCurrentIndex(max(0, idx))
        self.profile_combo.blockSignals(False)

    def _on_profile_changed(self, idx):
        data = self.profile_combo.itemData(idx)
        if not data:
            return
        kind, val = data
        if kind == "new":
            name, ok = QInputDialog.getText(self, self.t("profile_new_title"), self.t("profile_new_prompt"))
            name = (name or "").strip()
            if ok and name:
                created = config.create_profile(self.settings, name)
                self.save_settings()
                self.status(self.t("profile_switched", name=created))
                self._after_profile_switch()
            else:
                self._refresh_profile_combo()
        elif kind == "delete":
            ans = QMessageBox.question(
                self, self.t("profile_del_title"), self.t("profile_del_confirm", name=val),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if ans == QMessageBox.Yes and config.delete_profile(self.settings, val):
                self.save_settings()
                self.status(self.t("profile_switched", name=self.t("profile_default")))
                self._after_profile_switch()
            else:
                self._refresh_profile_combo()
        elif kind == "profile":
            if val != (self.settings.get("active_profile") or "").strip():
                config.switch_profile(self.settings, val)
                self.save_settings()
                disp = val or self.t("profile_default")
                self.status(self.t("profile_switched", name=disp))
                self._after_profile_switch()

    def _after_profile_switch(self):
        self._refresh_profile_combo()
        self._populate_library()
        if self.main_stack.currentIndex() == 1:
            self.history_view.populate(
                self.settings, self.lang, pretty_name, fmt,
                theme_id=self.settings.get("ui_theme", "default"),
            )
        if self.selected_path:
            pos = self.settings.get("positions", {}).get(self.selected_path, 0)
            self.resume_check.setVisible(pos > 0)
            self.resume_check.setChecked(pos > 0)
            self.resume_check.setText(self.t("resume_from", time=fmt(pos)))

    def open_tracked_series(self):
        w = self._embedded_pages.get("tracked")
        if w is None:
            w = TrackedSeriesDialog(
                self.settings, self.lang,
                on_check_now=self._check_tracked_series_bg,
                parent=self.main_stack,
                embedded=True,
            )
            self._embedded_pages["tracked"] = w
            self.main_stack.addWidget(w)
        else:
            w.refresh()
        self._switch_page("tracked")
        self._update_tracked_nav_label()

    def open_settings(self):
        web_url = self.web_remote.url if self.web_remote else ""
        dlg = SettingsDialog(
            self.settings, self.lang, web_url=web_url,
            on_check_updates=self._check_updates_manual,
            on_quick_setup=lambda: QTimer.singleShot(100, self.open_quick_setup),
            on_quick_tour=lambda: QTimer.singleShot(100, self.start_quick_tour),
            on_bug_report=lambda: QTimer.singleShot(100, self.open_bug_report),
            parent=self,
        )
        if dlg.exec() != SettingsDialog.Accepted:
            return
        vals = dlg.values()
        old_lang = self.lang
        old_tmdb = self.settings.get("tmdb_api_key", "")
        old_meta_prov = self.settings.get("metadata_provider", "tmdb")
        old_omdb = self.settings.get("omdb_api_key", "")
        old_pref = self.settings.get("preferred_subtitle", "rum")
        self.settings.update(vals)
        self.lang = vals["ui_language"]
        app = QApplication.instance()
        if app is not None:
            themes.apply_theme(app, vals.get("ui_theme", "default"))
        self._refresh_icons()
        self._reset_embedded_pages()
        self.fl_btn.setToolTip(filelist.provider_label(self.settings))
        self.search_sub_btn.setToolTip(opensubtitles.provider_label(self.settings))
        self.save_settings()
        try:
            autostart.set_enabled(vals["start_with_windows"])
        except Exception as e:  # noqa: BLE001
            self.status(self.t("status_error", msg=e), error=True)
        self._sync_web_remote()
        self._sync_builtin_torrent_engine()
        meta_changed = (
            vals.get("tmdb_api_key", "") != old_tmdb
            or vals.get("metadata_provider", "tmdb") != old_meta_prov
            or vals.get("omdb_api_key", "") != old_omdb
        )
        if self.lang != old_lang:
            self._apply_language()
            self._populate_library()
        else:
            self._rebuild_poster_grid()
            if meta_changed:
                self._fetch_missing_posters_bg()
        if self.selected_path and (self.lang != old_lang or meta_changed or vals["preferred_subtitle"] != old_pref):
            self._select_path(self.selected_path)
        if self.web_remote is not None:
            self.status(f"{self.t('settings_saved')}  ({self.web_remote.url})")
        else:
            self.status(self.t("settings_saved"))

    def _run_auto_cleanup(self):
        removed = config.cleanup_old_watched(self.settings)
        if removed:
            self._populate_library()
            self.status(self.t("status_auto_deleted", n=removed))

    # ------------------------------------------------------------ onboarding
    def _maybe_run_onboarding(self):
        if self.settings.get("onboarding_done"):
            return
        self.open_quick_setup()

    def open_quick_setup(self):
        dlg = QuickSetupDialog(
            self.settings,
            self.lang,
            app_icon=self._app_icon,
            renderers=self.renderers,
            on_scan_tvs=self.refresh_tvs,
            on_add_tv_ip=self.add_tv_by_ip,
            parent=self,
        )
        self._quick_setup_dlg = dlg
        try:
            res = dlg.exec()
        finally:
            self._quick_setup_dlg = None

        if res != QuickSetupDialog.Accepted:
            if not self.settings.get("onboarding_done"):
                self.settings["onboarding_done"] = True
                self.save_settings()
            return

        vals = dlg.values()
        old_lang = self.lang
        self.settings.update(vals)
        self.lang = vals["ui_language"]
        self.save_settings()
        self._sync_web_remote()
        self._sync_builtin_torrent_engine()
        if self.lang != old_lang:
            self._apply_language()
        self._populate_library()
        if dlg.start_tour_after:
            QTimer.singleShot(150, self.start_quick_tour)

    def start_quick_tour(self):
        if self._tour_overlay is not None:
            try:
                self._tour_overlay.close_tour()
            except RuntimeError:
                pass
            self._tour_overlay = None
        self._switch_page("library")
        steps = [
            (self.nav_lib_btn, "tour_1_title", "tour_1_body"),
            (self.popular_btn, "tour_2_title", "tour_2_body"),
            (self.fl_btn, "tour_3_title", "tour_3_body"),
            (self.nav_tracked_btn, "tour_4_title", "tour_4_body"),
            (self.tv_pill, "tour_5_title", "tour_5_body"),
            ([self.folders_btn, self.qr_btn, self.screen_off_btn, self.settings_btn], "tour_6_title", "tour_6_body"),
        ]
        overlay = QuickTourOverlay(
            self, steps, self.lang, theme_id=self.settings.get("ui_theme", "default")
        )
        overlay.finished.connect(lambda: setattr(self, "_tour_overlay", None))
        self._tour_overlay = overlay

    def open_bug_report(self, initial_title: str = "", initial_desc: str = ""):
        tv_name = getattr(self.current_renderer, "name", "") if self.current_renderer else ""
        BugReportDialog(
            self.settings, self.lang, tv_name=tv_name,
            initial_title=initial_title, initial_desc=initial_desc, parent=self,
        ).exec()

    def _check_pending_crash(self):
        crash = pop_pending_crash()
        if not crash:
            return
        summary = crash.get("summary") or "Unexpected error"
        ans = QMessageBox.question(
            self,
            self.t("crash_prompt_title"),
            self.t("crash_prompt_body", summary=summary),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if ans == QMessageBox.Yes:
            desc = f"Automatic crash report ({crash.get('thread', 'MainThread')}):\n\n```text\n{crash.get('traceback', '')}\n```"
            self.open_bug_report(initial_title=f"Crash: {summary}", initial_desc=desc)

    # ------------------------------------------------------------ auto-update
    def _check_updates_auto(self):
        def done(info):
            if info and info.get("has_update"):
                self._show_update_dialog(info)

        self.run(updater.check_latest_release, done=done, failed=lambda _: None)

    def _check_updates_manual(self):
        self.status(self.t("checking_updates"))

        def done(info):
            if info is None:
                QMessageBox.information(self, self.t("update_title"), self.t("update_check_failed"))
            elif info.get("has_update"):
                self._show_update_dialog(info)
            else:
                QMessageBox.information(
                    self, self.t("update_title"),
                    self.t("update_up_to_date", ver=APP_VERSION),
                )

        def failed(_msg):
            QMessageBox.information(self, self.t("update_title"), self.t("update_check_failed"))

        self.run(updater.check_latest_release, done=done, failed=failed)

    def _show_update_dialog(self, info: dict):
        dlg = QDialog(self)
        dlg.setWindowTitle(self.t("update_title"))
        dlg.setMinimumWidth(460)
        lay = QVBoxLayout(dlg)
        lay.setSpacing(12)

        msg = QLabel(self.t("update_available_msg", current=APP_VERSION, latest=info["version"]))
        msg.setWordWrap(True)
        msg.setStyleSheet("font-size: 11pt; font-weight: 600;")
        lay.addWidget(msg)

        notes = (info.get("notes") or "").strip()
        if notes:
            nl = QLabel(self.t("update_notes_label"))
            nl.setStyleSheet("font-weight: 600;")
            lay.addWidget(nl)
            box = QPlainTextEdit()
            box.setReadOnly(True)
            box.setPlainText(notes)
            box.setMaximumHeight(180)
            lay.addWidget(box)

        btns = QHBoxLayout()
        btns.addStretch()
        later = QPushButton(self.t("update_later_btn"))
        later.clicked.connect(dlg.reject)
        now = QPushButton(self.t("update_now_btn"))
        now.setObjectName("playButton")
        now.clicked.connect(dlg.accept)
        btns.addWidget(later)
        btns.addWidget(now)
        lay.addLayout(btns)

        if dlg.exec() == QDialog.Accepted:
            self._download_and_apply_update(info)

    def _download_and_apply_update(self, info: dict):
        use_patch = bool(getattr(sys, "frozen", False) and (info.get("patch_url") or "").strip())
        url = (info.get("patch_url") if use_patch else info.get("download_url") or "").strip()
        if not url:
            url = (info.get("download_url") or "").strip()
            use_patch = False
        if not url:
            webbrowser.open(info.get("html_url") or "https://github.com/DenisMiau/TV-Streamer/releases/latest")
            return
        cancel_ev = threading.Event()
        pd = QProgressDialog(
            self.t("update_downloading", ver=info["version"]),
            self.t("cancel"),
            0, 100, self,
        )
        pd.setWindowTitle(self.t("update_title"))
        pd.setWindowModality(Qt.WindowModal)
        pd.setMinimumWidth(420)
        pd.setAutoClose(False)
        pd.setAutoReset(False)
        pd.canceled.connect(cancel_ev.set)
        pd.show()

        def work(progress):
            if use_patch:
                return updater.download_patch(url, progress=progress, cancel_event=cancel_ev)
            return updater.download_installer(url, progress=progress, cancel_event=cancel_ev)

        def done(path):
            was_canceled = cancel_ev.is_set()
            pd.blockSignals(True)
            pd.close()
            if was_canceled:
                return
            self.status(self.t("update_launching"))
            try:
                if use_patch:
                    updater.apply_patch_and_restart(path)
                else:
                    updater.launch_silent_installer(path)
                self._quitting = True
                self.close()
                QApplication.quit()
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, self.t("update_title"), self.t("update_failed", msg=exc))

        def failed(msg):
            was_canceled = cancel_ev.is_set()
            pd.blockSignals(True)
            pd.close()
            if not was_canceled:
                QMessageBox.warning(self, self.t("update_title"), self.t("update_failed", msg=msg))

        self.run(work, done=done, failed=failed, progress=lambda f: None if cancel_ev.is_set() else pd.setValue(int(f * 100)))

    def _check_tracked_series_bg(self):
        if not self.settings.get("tracked_series") or not filelist.is_configured(self.settings):
            return

        def done(found):
            for entry in (found or []):
                tname = pretty_name(entry["torrent"]["name"])
                key = "notify_new_ep_dl" if entry.get("auto_downloaded") else "notify_new_ep"
                msg = self.t(key, prov=filelist.provider_label(self.settings), name=tname)
                self.status(msg)
                if hasattr(self, "tray") and self.tray.isVisible():
                    self.tray.showMessage(config.APP_NAME, msg, self._app_icon, 7000)
                self.run(notify.send_notification, dict(self.settings), msg, done=lambda _: None, failed=lambda _: None)

        self.run(filelist.check_tracked_series, self.settings, done=done, failed=lambda _: None)

    @staticmethod
    def _fmt_eta(sec: int) -> str:
        if not sec or sec < 0 or sec > 7 * 86400:
            return "—"
        h, rem = divmod(int(sec), 3600)
        m, s = divmod(rem, 60)
        if h:
            return f"{h}h {m:02}m"
        if m:
            return f"{m}m {s:02}s"
        return f"{s}s"

    def _poll_downloads(self):
        if self._dl_poll_busy or not torrent_engine.is_available():
            if not torrent_engine.is_available() and self.dl_frame.isVisible():
                self.dl_frame.hide()
            return
        self._dl_poll_busy = True
        snap = dict(self.settings)

        def done(data):
            self._dl_poll_busy = False
            self._render_downloads(data)

        def failed(_):
            self._dl_poll_busy = False

        self.run(self.bandwidth.status_and_torrents, snap, done=done, failed=failed)

    def _render_downloads(self, data: dict):
        if not data or not data.get("configured"):
            self.dl_frame.hide()
            return
        torrents = data.get("torrents") or []
        active = [t for t in torrents if float(t.get("progress") or 0) < 100.0]
        self._active_dl_list = active
        active_map = {t["id"]: t["name"] for t in active}

        # Detect newly completed torrents
        completed_names = [name for tid, name in self._active_dl_map.items() if tid not in active_map]
        self._active_dl_map = active_map
        if completed_names:
            for cname in completed_names:
                c_low = (cname or "").lower().strip()
                c_stem = os.path.splitext(c_low)[0]
                if c_low:
                    self._completed_dl_names.add(c_low)
                if len(c_stem) >= 4:
                    self._completed_dl_names.add(c_stem)
                # Immediately promote matching pending files from yellow -> green (no 15s wait)
                for nc, pinfo in list(self._pending_new_files.items()):
                    lp = pinfo["path"].lower()
                    bstem = os.path.splitext(os.path.basename(lp))[0]
                    if (c_low and c_low in lp) or (len(c_stem) >= 4 and (c_stem in lp or bstem in c_low)):
                        self._pending_new_files.pop(nc, None)
                        self._new_files.add(nc)
                msg = self.t("notify_dl_done", name=pretty_name(cname))
                self.status(msg)
                if hasattr(self, "tray") and self.tray.isVisible():
                    self.tray.showMessage(config.APP_NAME, msg, self._app_icon, 6000)
                self.run(notify.send_notification, dict(self.settings), msg, done=lambda _: None, failed=lambda _: None)
            if not active and self.dl_shutdown_chk.isChecked():
                self.dl_shutdown_chk.setChecked(False)
                if self.last_state not in ("PLAYING", "PAUSED_PLAYBACK"):
                    msg_sd = self.t("dl_shutdown_triggered")
                    self.status(msg_sd)
                    if hasattr(self, "tray") and self.tray.isVisible():
                        self.tray.showMessage(config.APP_NAME, msg_sd, self._app_icon, 6000)
                    QTimer.singleShot(2000, power.shutdown_pc)
            if not self._pending_new_files and self.pending_check_timer.isActive():
                self.pending_check_timer.stop()
            self._populate_library()
        else:
            self._refresh_downloading_tree_items()

        while self.dl_items_layout.count():
            child = self.dl_items_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        if not active:
            self.dl_frame.hide()
            return

        for t in active[:4]:
            box = QWidget()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(3)
            dl_kbs = float(t.get("dl_kbs") or 0)
            spd = f"{dl_kbs / 1024:.1f} MB/s" if dl_kbs >= 1024 else f"{dl_kbs:.0f} KB/s"
            eta_txt = self._fmt_eta(int(t.get("eta") or -1))
            err_txt = f"   •   ⚠ {t['error']}" if t.get("error") else ""
            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(5)
            hdr = QLabel(f"{pretty_name(t['name'])}   •   {t['progress']:.1f}%   •   ↓ {spd}   •   ⏱ {eta_txt}{err_txt}")
            hdr.setStyleSheet("color: #ffb454; font-size: 9pt;" if t.get("error") else "font-size: 9pt;")
            top_row.addWidget(hdr, 1)
            tid = str(t.get("id") or "")
            paused = bool(t.get("paused"))
            c_tok = themes.theme_tokens(self.settings.get("ui_theme", "default"))
            pp_b = QPushButton(self.t("dl_resume_btn" if paused else "dl_pause_btn"))
            pp_b.setIcon(icons.icon("play" if paused else "pause", c_tok["text"], 13))
            pp_b.setIconSize(QSize(13, 13))
            pp_b.setToolTip(self.t("dl_resume_tip" if paused else "dl_pause_tip"))
            pp_b.setCursor(Qt.PointingHandCursor)
            pp_b.setStyleSheet("padding: 3px 10px; font-size: 8.3pt; border-radius: 7px;")
            pp_b.clicked.connect(lambda _=False, i=tid, act=("resume" if paused else "pause"): self._control_download(i, act))
            top_row.addWidget(pp_b)
            del_b = QPushButton(self.t("dl_cancel_btn"))
            del_b.setToolTip(self.t("dl_remove_tip"))
            del_b.setCursor(Qt.PointingHandCursor)
            del_b.setStyleSheet(
                "QPushButton { background: #3b151c; color: #fca5a5; border: 1px solid #7f1d1d; "
                "padding: 3px 10px; font-size: 8.3pt; border-radius: 7px; font-weight: 600; }"
                "QPushButton:hover { background: #521d27; border-color: #ef4444; }"
            )
            del_b.clicked.connect(lambda _=False, i=tid, nm=pretty_name(t["name"]): self._remove_download(i, nm))
            top_row.addWidget(del_b)
            bl.addLayout(top_row)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(int(t["progress"]))
            bar.setFixedHeight(8)
            bar.setTextVisible(False)
            bl.addWidget(bar)
            self.dl_items_layout.addWidget(box)
        self.dl_frame.show()

    def _control_download(self, tid: str, action: str):
        self.run(
            self.bandwidth.control_torrent, dict(self.settings), tid, action,
            done=lambda _: QTimer.singleShot(400, self._poll_downloads),
        )

    def _remove_download(self, tid: str, name: str):
        ans = QMessageBox.question(self, config.APP_NAME, self.t("dl_remove_confirm", name=name))
        if ans != QMessageBox.Yes:
            return
        self.run(
            self.bandwidth.remove_torrent, dict(self.settings), tid, True,
            done=lambda _: (QTimer.singleShot(400, self._poll_downloads), QTimer.singleShot(800, self._populate_library)),
        )

    def _update_disk_space(self):
        target = (self.settings.get("bt_download_dir") or "").strip()
        if not target or not os.path.exists(target):
            folders = self.settings.get("folders") or []
            target = next((f for f in folders if f and os.path.exists(f)), os.path.expanduser("~"))
        try:
            free_gb = shutil.disk_usage(target).free / (1024**3)
            drive = os.path.splitdrive(os.path.abspath(target))[0] or "/"
            self.disk_label.setText(self.t("disk_free", gb=free_gb, drive=drive))
        except OSError:
            self.disk_label.setText("")

    def _set_streaming_priority(self, active: bool):
        if torrent_engine.is_available():
            self.run(self.bandwidth.set_streaming, active, dict(self.settings), failed=lambda _: None)

    def show_qr_dialog(self):
        if self.web_remote is not None:
            QRDialog(self.web_remote.url, self.lang, parent=self).exec()

    def _restore_layout(self):
        geom = self.settings.get("window_geometry")
        if isinstance(geom, list) and len(geom) == 5:
            x, y, w, h, maximized = geom
            if w >= 600 and h >= 400:
                self.resize(w, h)
                if x >= -50 and y >= -50:
                    self.move(x, y)
            self._start_maximized = bool(maximized)
        else:
            self._start_maximized = True
        sizes = self.settings.get("splitter_sizes")
        if isinstance(sizes, list) and len(sizes) == 2 and all(s > 100 for s in sizes):
            self.splitter.setSizes(sizes)

    def _save_layout(self):
        if self.isMaximized():
            ng = self.normalGeometry()
            if ng.width() >= 600 and ng.height() >= 400:
                self.settings["window_geometry"] = [ng.x(), ng.y(), ng.width(), ng.height(), True]
            else:
                prev = self.settings.get("window_geometry") or [100, 100, 1280, 800, True]
                self.settings["window_geometry"] = [prev[0], prev[1], prev[2], prev[3], True]
        elif not self.isMinimized():
            g = self.geometry()
            self.settings["window_geometry"] = [g.x(), g.y(), g.width(), g.height(), False]
        self.settings["splitter_sizes"] = self.splitter.sizes()

    def _sync_web_remote(self):
        want = bool(self.settings.get("web_remote_enabled", False))
        if want and self.web_remote is None:
            try:
                self.web_remote = WebRemoteServer(
                    port=int(self.settings.get("web_remote_port", 8780)),
                    media_server=self.server,
                    settings_getter=lambda: self.settings,
                    bandwidth_manager=self.bandwidth,
                )
            except Exception as e:  # noqa: BLE001
                self.status(self.t("status_error", msg=e), error=True)
        elif not want and self.web_remote is not None:
            self.web_remote.shutdown()
            self.web_remote = None
        self.qr_btn.setVisible(self.web_remote is not None)

    def _setup_tray(self):
        self.tray = QSystemTrayIcon(self._app_icon, self)
        self.tray.setToolTip(config.APP_NAME)
        menu = QMenu(self)
        self.tray_show_act = menu.addAction("Show / Hide", self._toggle_window_visible)
        menu.addSeparator()
        self.tray_pp_act = menu.addAction("Play / Pause", self.toggle_pause)
        self.tray_stop_act = menu.addAction("Stop", self.stop)
        menu.addSeparator()
        self.tray_quit_act = menu.addAction("Quit", self._quit_from_tray)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self._toggle_window_visible()

    def _toggle_window_visible(self):
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _quit_from_tray(self):
        self._quitting = True
        self.showNormal()
        self.close()

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.WindowStateChange and self.isMinimized()
                and self.settings.get("minimize_to_tray", False)):
            if QSystemTrayIcon.isSystemTrayAvailable() and self.tray.isVisible():
                QTimer.singleShot(0, self.hide)
                if not self._tray_notified:
                    self._tray_notified = True
                    self.tray.showMessage(config.APP_NAME, self.t("tray_minimized"), self._app_icon, 3000)

    def _setup_shortcuts(self):
        def bind(key, fn, skip_if_typing=False):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WindowShortcut)

            def handler():
                if skip_if_typing and isinstance(self.focusWidget(), QLineEdit):
                    return
                fn()

            sc.activated.connect(handler)

        bind("Space", self.toggle_pause, skip_if_typing=True)
        bind("Left", lambda: self.skip(-10), skip_if_typing=True)
        bind("Right", lambda: self.skip(30), skip_if_typing=True)
        bind("Up", lambda: self._nudge_volume(5), skip_if_typing=True)
        bind("Down", lambda: self._nudge_volume(-5), skip_if_typing=True)
        bind("M", self._toggle_mute_shortcut, skip_if_typing=True)
        bind("Escape", self.stop, skip_if_typing=True)
        # Hardware Keyboard Media Keys
        for mk in (Qt.Key_MediaTogglePlayPause, Qt.Key_MediaPlay, Qt.Key_MediaPause):
            bind(mk, self.toggle_pause, skip_if_typing=False)
        bind(Qt.Key_MediaStop, self.stop, skip_if_typing=False)
        bind(Qt.Key_VolumeUp, lambda: self._nudge_volume(5), skip_if_typing=False)
        bind(Qt.Key_VolumeDown, lambda: self._nudge_volume(-5), skip_if_typing=False)
        bind(Qt.Key_VolumeMute, self._toggle_mute_shortcut, skip_if_typing=False)

    def _nudge_volume(self, delta):
        if not self.current_renderer:
            return
        val = max(0, min(100, self.vol_slider.value() + delta))
        self.vol_slider.setValue(val)

    def _toggle_mute_shortcut(self):
        if self.current_renderer:
            self.mute_btn.setChecked(not self.mute_btn.isChecked())
            self.toggle_mute()

    def cancel_current_task(self):
        if self._cancel_event:
            self._cancel_event.set()
        self.progress.hide()
        self.cancel_btn.hide()
        self.cancel_btn.setEnabled(False)
        self.translate_sub_btn.setEnabled(True)
        self._update_play_button()
        self.status(self.t("status_cancelled"))

    # ------------------------------------------------------------ TVs
    def refresh_tvs(self):
        self.refresh_btn.setEnabled(False)
        self.status(self.t("status_searching"))

        def work():
            found = dlna.discover()
            ips = {r.ip for r in found}
            for ip in self.settings.get("manual_tv_ips", []):
                if ip not in ips:
                    r = dlna.probe_ip(ip)
                    if r:
                        found.append(r)
            return found

        self.run(work, done=self._tvs_found, failed=self._tvs_failed)

    def _tvs_failed(self, msg):
        self.refresh_btn.setEnabled(True)
        self.status(self.t("status_search_failed", msg=msg), error=True)
        if self._quick_setup_dlg is not None:
            self._quick_setup_dlg.update_tvs(self.renderers)

    def _tvs_found(self, renderers):
        self.refresh_btn.setEnabled(True)
        renderers.sort(key=lambda r: (("samsung" not in r.name.lower() and "tv" not in r.name.lower()), r.name))
        self.renderers = renderers
        if self._quick_setup_dlg is not None:
            self._quick_setup_dlg.update_tvs(renderers)
        self.tv_combo.blockSignals(True)
        self.tv_combo.clear()
        for r in renderers:
            self.tv_combo.addItem(f"{r.name}  ({r.ip})")
        self.tv_combo.blockSignals(False)
        if not renderers:
            self.tv_combo.addItem(self.t("no_tv_combo"))
            self.tv_combo.hide()
            self.tv_name_lbl.setText(self.t("no_tv_combo"))
            self.current_renderer = None
            self.tv_dot.setStyleSheet("background: #64748b; border-radius: 4px;")
            self.status(self.t("status_no_tv"), error=True)
            self._update_play_button()
            return
        self.tv_combo.setVisible(len(renderers) > 1)
        idx = next((i for i, r in enumerate(renderers) if r.ip == self.settings.get("last_tv_ip")), 0)
        self.tv_combo.setCurrentIndex(idx)
        self._tv_changed(idx)
        self.status(self.t("status_found_tvs", n=len(renderers)))

    def _tv_changed(self, idx):
        if 0 <= idx < len(self.renderers):
            self.current_renderer = self.renderers[idx]
            self.tv_dot.setStyleSheet("background: #22c55e; border-radius: 4px;")
            self.tv_name_lbl.setText(f"{self.current_renderer.name}\n{self.current_renderer.ip}")
            self.tv_combo.setToolTip(f"{self.current_renderer.name} ({self.current_renderer.ip})")
            self.settings["last_tv_ip"] = self.current_renderer.ip
            self.save_settings()
            self.run(self._read_volume, self.current_renderer, done=self._volume_read, failed=lambda _: None)
        else:
            self.current_renderer = None
            self.tv_dot.setStyleSheet("background: #64748b; border-radius: 4px;")
            self.tv_name_lbl.setText(self.t("no_tv_combo"))
            self.tv_combo.setToolTip("")
        self._update_play_button()

    @staticmethod
    def _read_volume(r):
        return r.get_volume(), r.get_mute()

    def _volume_read(self, result):
        vol, mute = result
        self.vol_slider.blockSignals(True)
        self.vol_slider.setValue(vol)
        self.vol_slider.blockSignals(False)
        self.vol_label.setText(str(vol))
        self.mute_btn.setChecked(mute)
        self._update_mute_icon()

    def add_tv_by_ip(self):
        ip, ok = QInputDialog.getText(self, self.t("add_tv_title"), self.t("add_tv_prompt"))
        ip = ip.strip()
        if not ok or not ip:
            return
        self.status(self.t("status_contacting", ip=ip))

        def done(r):
            if not r:
                self.status(self.t("status_no_tv_ip", ip=ip), error=True)
                return
            ips = self.settings.setdefault("manual_tv_ips", [])
            if ip not in ips:
                ips.append(ip)
            self.settings["last_tv_ip"] = ip
            self.save_settings()
            others = [x for x in self.renderers if x.ip != r.ip]
            self._tvs_found(others + [r])

        self.run(dlna.probe_ip, ip, done=done)

    def _sync_builtin_torrent_engine(self):
        if torrent_engine.is_available():
            snap = dict(self.settings)

            def _after_start(_):
                lim = float(self.settings.get("dl_speed_limit_mbps") or 0.0)
                if lim > 0:
                    self.run(self.bandwidth.set_download_limit, dict(self.settings), lim, done=lambda _: None, failed=lambda _: None)

            self.run(
                torrent_engine.get_engine().ensure_started,
                snap.get("bt_download_dir", ""),
                snap,
                done=_after_start,
                failed=lambda msg: log.warning("Built-in torrent engine start failed: %s", msg),
            )

    def _refresh_dl_limit_combo(self):
        cur = float(self.settings.get("dl_speed_limit_mbps") or 0.0)
        self.dl_limit_combo.blockSignals(True)
        self.dl_limit_combo.clear()
        presets = [0.0, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0]
        if cur > 0 and cur not in presets:
            presets.append(cur)
            presets.sort()
        for v in presets:
            lbl = self.t("dl_limit_unlimited") if v == 0.0 else f"{v:g} MB/s"
            self.dl_limit_combo.addItem(lbl, v)
        self.dl_limit_combo.addItem(self.t("dl_limit_custom"), "custom")
        idx = self.dl_limit_combo.findData(cur)
        self.dl_limit_combo.setCurrentIndex(max(0, idx))
        self.dl_limit_combo.blockSignals(False)

    def _on_dl_limit_changed(self):
        val = self.dl_limit_combo.currentData()
        if val == "custom":
            cur = float(self.settings.get("dl_speed_limit_mbps") or 0.0)
            num, ok = QInputDialog.getDouble(
                self, self.t("dl_limit_lbl"), self.t("dl_limit_prompt"), cur, 0.0, 1000.0, 1
            )
            if not ok:
                self._refresh_dl_limit_combo()
                return
            val = round(float(num), 1)
        mb = max(0.0, float(val or 0.0))
        self.settings["dl_speed_limit_mbps"] = mb
        self.save_settings()
        self._refresh_dl_limit_combo()
        self.run(self.bandwidth.set_download_limit, dict(self.settings), mb, done=lambda _: None, failed=lambda _: None)

    def _refresh_collection_combo(self):
        cols = sorted((self.settings.get("collections") or {}).keys())
        prev = self.col_combo.currentData() if self.col_combo.count() else ""
        self.col_combo.blockSignals(True)
        self.col_combo.clear()
        self.col_combo.addItem(self.t("col_all"), "")
        for c_name in cols:
            n = len((self.settings.get("collections") or {}).get(c_name) or [])
            self.col_combo.addItem(f"📚 {c_name} ({n})", c_name)
        idx = self.col_combo.findData(prev)
        self.col_combo.setCurrentIndex(max(0, idx))
        self.col_combo.setVisible(bool(cols))
        self.col_combo.blockSignals(False)

    def _on_collection_filter_changed(self):
        self._rebuild_poster_grid()

    def _launch_torrent(self, path):
        try:
            open_torrent_file(path, save_dir=self.settings.get("bt_download_dir", ""), settings=self.settings)
            self.status(self.t("status_torrent_opened", name=os.path.basename(path)))
        except Exception as e:  # noqa: BLE001
            self.status(self.t("status_torrent_failed", msg=e), error=True)

    def open_filelist_search(self, initial_query=""):
        if not filelist.is_configured(self.settings):
            QMessageBox.information(self, config.APP_NAME, filelist.not_configured_hint(self.settings, self.lang))
            self.open_settings()
            if not filelist.is_configured(self.settings):
                return
        w = self._embedded_pages.get("search")
        if w is None:
            w = FileListDialog(
                self.settings, self.lang, parent=self.main_stack,
                initial_query=initial_query, embedded=True,
            )
            self._embedded_pages["search"] = w
            self.main_stack.addWidget(w)
        elif initial_query:
            w.search_for(initial_query)
        self._switch_page("search")
        self._update_tracked_nav_label()

    def open_popular_dialog(self):
        w = self._embedded_pages.get("popular")
        if w is None:
            w = PopularDialog(
                self.settings, self.lang,
                on_search_filelist=self.open_filelist_search,
                parent=self.main_stack,
                embedded=True,
                on_watchlist_changed=self._update_watchlist_nav_label,
            )
            self._embedded_pages["popular"] = w
            self.main_stack.addWidget(w)
        self._switch_page("popular")
        self._update_watchlist_nav_label()

    # ------------------------------------------------------------ library
    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, self.t("choose_folder"))
        if folder:
            folder = os.path.normpath(folder)
            if folder not in self.settings["folders"]:
                self.settings["folders"].append(folder)
                self.save_settings()
            self._populate_library()

    def remove_folder(self):
        item = self.tree.currentItem()
        while item and item.parent():
            item = item.parent()
        if not item:
            return
        folder = item.data(0, Qt.UserRole + 1)
        if folder in self.settings["folders"]:
            self.settings["folders"].remove(folder)
            self.save_settings()
            self._populate_library()

    def _populate_library(self):
        prev_selected = self.selected_path
        self.tree.blockSignals(True)
        self.tree.clear()
        bold = QFont()
        bold.setBold(True)
        watch_dirs = set()
        reselect_item = None
        watched_set = {os.path.normcase(p) for p in self.settings.get("watched", [])}
        positions = self.settings.get("positions", {})
        expanded_map = self.settings.get("folder_expanded") or {}

        # --- Continue Watching section
        cont_paths = []
        seen_cont = set()
        for p in list(self.settings.get("recent", [])) + list(positions.keys()):
            nc = os.path.normcase(p)
            if nc not in seen_cont and os.path.isfile(p) and (p in positions or nc not in watched_set):
                seen_cont.add(nc)
                cont_paths.append(p)
            if len(cont_paths) >= 6:
                break
        if cont_paths:
            cw = QTreeWidgetItem(["⏱  " + self.t("continue_watching")])
            cw.setFont(0, bold)
            cw.setData(0, Qt.UserRole + 2, "__continue_watching__")
            self.tree.addTopLevelItem(cw)
            for path in cont_paths:
                label = pretty_name(path)
                if path in positions:
                    label += f"   ◐ {fmt(positions[path])}"
                item = QTreeWidgetItem([label])
                item.setData(0, Qt.UserRole, path)
                cw.addChild(item)
            cw.setExpanded(bool(expanded_map.get("__continue_watching__", True)))

        all_scanned = set()
        first_new_item = None
        new_highlight_bg = QBrush(QColor("#1c3328"))
        new_highlight_fg = QBrush(QColor("#5ad48a"))
        dl_highlight_bg = QBrush(QColor("#332b16"))
        dl_highlight_fg = QBrush(QColor("#f5c542"))

        for folder in self.settings["folders"]:
            top = QTreeWidgetItem([os.path.basename(folder) or folder])
            top.setFont(0, bold)
            top.setData(0, Qt.UserRole + 1, folder)
            top_key = os.path.normcase(folder)
            top.setData(0, Qt.UserRole + 2, top_key)
            self.tree.addTopLevelItem(top)
            groups = {}
            if os.path.isdir(folder):
                watch_dirs.add(folder)
                for root_dir, subdirs, _ in os.walk(folder):
                    subdirs[:] = [sd for sd in subdirs if not sd.startswith(".")]
                    watch_dirs.add(root_dir)
            files = config.scan_folder(folder) if os.path.isdir(folder) else []
            for p in files:
                all_scanned.add(os.path.normcase(p))
            if self.settings.get("library_sort") == "newest":
                def _mtime(p):
                    try:
                        return os.path.getmtime(p)
                    except OSError:
                        return 0
                files.sort(key=_mtime, reverse=True)
            if not files:
                top.addChild(QTreeWidgetItem([self.t("no_videos_found") if os.path.isdir(folder) else self.t("folder_unavailable")]))
            # Track newly appeared files as pending until writing finishes (prevents premature notify at 1%)
            if self._known_files is not None:
                expected_map = None
                for p in files:
                    nc_p = os.path.normcase(p)
                    if nc_p not in self._known_files and nc_p not in self._pending_new_files:
                        lp = p.lower()
                        bstem = os.path.splitext(os.path.basename(lp))[0]
                        already_done = any(
                            (cn in lp) or (bstem and len(bstem) >= 4 and bstem in cn)
                            for cn in self._completed_dl_names
                        )
                        if already_done and self._match_active_download(p) is None:
                            self._new_files.add(nc_p)
                            continue
                        try:
                            st = os.stat(p)
                            if expected_map is None:
                                expected_map = expected_torrent_file_sizes(os.path.join(config.CACHE_DIR, "torrents"))
                            exp_sz = expected_map.get(os.path.basename(p).lower(), 0)
                            wr = written_bytes_on_disk(p)
                            pct = min(99.9, wr * 100.0 / exp_sz) if exp_sz > 0 and wr < exp_sz else -1.0
                            self._pending_new_files[nc_p] = {
                                "path": p, "size": st.st_size, "mtime": st.st_mtime,
                                "written": wr, "ts": time.time(), "expected": exp_sz,
                                "speed": 0.0, "pct": pct, "eta": -1,
                            }
                        except OSError:
                            pass
                if self._pending_new_files and not self.pending_check_timer.isActive():
                    self.pending_check_timer.start()

            for path in files:
                parent_dir = os.path.dirname(path)
                parent = top
                if os.path.normcase(parent_dir) != os.path.normcase(folder):
                    if parent_dir not in groups:
                        rel = os.path.relpath(parent_dir, folder)
                        g = QTreeWidgetItem([pretty_name(rel) if "." in rel else rel])
                        g.setData(0, Qt.UserRole + 2, os.path.normcase(parent_dir))
                        top.addChild(g)
                        groups[parent_dir] = g
                    parent = groups[parent_dir]
                nc = os.path.normcase(path)
                active_dl = self._match_active_download(path)
                is_dl = active_dl is not None or nc in self._pending_new_files
                is_new = (not is_dl) and (nc in self._new_files)
                item = QTreeWidgetItem([pretty_name(path)])
                item.setData(0, Qt.UserRole, path)
                if is_dl:
                    self._style_downloading_item(item, path, active_dl, bold, dl_highlight_fg, dl_highlight_bg)
                elif is_new:
                    item.setText(0, "🆕  " + pretty_name(path))
                    item.setFont(0, bold)
                    item.setForeground(0, new_highlight_fg)
                    item.setBackground(0, new_highlight_bg)
                    if first_new_item is None:
                        first_new_item = item
                if nc in watched_set:
                    item.setIcon(0, self._watched_icon)
                    if not is_dl and not is_new:
                        item.setForeground(0, QBrush(QColor("#86efac")))
                elif path in positions:
                    item.setIcon(0, self._progress_icon)
                parent.addChild(item)
                if prev_selected and nc == os.path.normcase(prev_selected):
                    reselect_item = item
            top_has_dl = False
            for pdir, g in groups.items():
                g_key = os.path.normcase(pdir)
                has_dl = any(
                    (os.path.normcase(g.child(i).data(0, Qt.UserRole) or "") in self._pending_new_files)
                    or (self._match_active_download(g.child(i).data(0, Qt.UserRole) or "") is not None)
                    for i in range(g.childCount())
                )
                if has_dl:
                    top_has_dl = True
                    g.setExpanded(True)
                else:
                    g.setExpanded(bool(expanded_map.get(g_key, False)))
            if not top_has_dl:
                top_has_dl = any(
                    (os.path.normcase(top.child(i).data(0, Qt.UserRole) or "") in self._pending_new_files)
                    or (self._match_active_download(top.child(i).data(0, Qt.UserRole) or "") is not None)
                    for i in range(top.childCount())
                    if top.child(i).data(0, Qt.UserRole)
                )
            top.setExpanded(True if top_has_dl else bool(expanded_map.get(top_key, True)))
        self._known_files = all_scanned
        self._all_library_files = []
        for folder in self.settings["folders"]:
            if os.path.isdir(folder):
                self._all_library_files.extend(config.scan_folder(folder))
        if not self.settings["folders"]:
            hint = QTreeWidgetItem([self.t("hint_add_folder")])
            hint.setFlags(Qt.NoItemFlags)
            self.tree.addTopLevelItem(hint)
        if first_new_item is not None:
            self.tree.scrollToItem(first_new_item)
        elif reselect_item is not None:
            self.tree.setCurrentItem(reselect_item)
        self.tree.blockSignals(False)
        self._update_watcher(watch_dirs)
        self._filter_library(self.search.text())
        self._rebuild_poster_grid()
        self._update_disk_space()

    def _rebuild_poster_grid(self):
        q = self.search.text().strip().lower()
        unwatched_only = bool(self.settings.get("unwatched_only", False))
        watched_norm = {os.path.normcase(w) for w in self.settings.get("watched", [])}
        positions = self.settings.get("positions", {})
        sort_newest = (self.settings.get("library_sort") == "newest")
        api_key = self.settings.get("tmdb_api_key", "")
        theme_id = self.settings.get("ui_theme", "default")

        files = list(self._all_library_files)
        active_col = self.col_combo.currentData() if self.col_combo.count() else ""
        if active_col:
            col_set = {os.path.normcase(p) for p in ((self.settings.get("collections") or {}).get(active_col) or [])}
            files = [p for p in files if os.path.normcase(p) in col_set]
        if sort_newest:
            files.sort(key=lambda p: os.path.getmtime(p) if os.path.isfile(p) else 0, reverse=True)

        movies = []
        series_map: dict[str, dict] = {}
        missing_posters: list[tuple[str, str]] = []

        for path in files:
            norm = os.path.normcase(path)
            is_watched = norm in watched_norm
            if unwatched_only and is_watched:
                continue
            title, year, is_tv = tmdb.parse_media_query(path)
            if self._kind_filter == "movie" and is_tv:
                continue
            if self._kind_filter == "tv" and not is_tv:
                continue
            disp = pretty_name(path)
            if q and q not in disp.lower() and q not in (title or "").lower() and q not in os.path.basename(path).lower():
                continue

            pos = positions.get(path, 0)
            if is_tv:
                skey = f"tv|{(title or disp).lower()}"
                ser = series_map.get(skey)
                if ser is None:
                    cached = tmdb.cached_info(path, api_key, self.lang) or {}
                    ser = {
                        "key": skey,
                        "is_series": True,
                        "title": cached.get("title") or title or disp,
                        "year": cached.get("year") or year,
                        "rating": cached.get("rating") or 0,
                        "poster_path": cached.get("poster_path") or "",
                        "badges": config.media_badges(path),
                        "episodes": [],
                        "path": path,
                    }
                    series_map[skey] = ser
                    if not ser["poster_path"]:
                        missing_posters.append((skey, path))
                ser["episodes"].append({
                    "path": path,
                    "label": disp,
                    "watched": is_watched,
                    "resume_txt": f"◐ {fmt(pos)}" if pos else "",
                })
            else:
                mkey = f"mov|{norm}"
                cached = tmdb.cached_info(path, api_key, self.lang) or {}
                entry = {
                    "key": mkey,
                    "is_series": False,
                    "path": path,
                    "title": cached.get("title") or title or disp,
                    "year": cached.get("year") or year,
                    "rating": cached.get("rating") or 0,
                    "poster_path": cached.get("poster_path") or "",
                    "badges": config.media_badges(path),
                    "watched": is_watched,
                    "progress": 0.35 if pos > 60 else 0.0,
                }
                movies.append(entry)
                if not entry["poster_path"]:
                    missing_posters.append((mkey, path))

        entries = list(series_map.values()) + movies
        if not sort_newest:
            entries.sort(key=lambda e: (e["title"] or "").lower())
        self.poster_grid.set_entries(entries, lang=self.lang, theme_id=theme_id)
        if self.selected_path:
            self.poster_grid.set_selected_path(self.selected_path)

        # Lazily fetch a small batch of missing posters in the background
        self._poster_fetch_gen += 1
        gen = self._poster_fetch_gen
        for key, sample_path in missing_posters[:12]:
            def _got(info, k=key, g=gen):
                if g == self._poster_fetch_gen and info and info.get("poster_path"):
                    self.poster_grid.update_poster(k, info["poster_path"])
            self.run(tmdb.fetch_info, sample_path, api_key, self.lang, done=_got, failed=lambda _: None)

    def _match_active_download(self, path: str):
        if not self._active_dl_list:
            return None
        low_path = path.lower()
        base_stem = os.path.splitext(os.path.basename(low_path))[0]
        for t in self._active_dl_list:
            tname = (t.get("name") or "").lower().strip()
            if not tname:
                continue
            tstem = os.path.splitext(tname)[0]
            if tname in low_path or (len(tstem) >= 4 and (tstem in low_path or base_stem in tname)):
                return t
        return None

    def _style_downloading_item(self, item, path: str, dl_info, bold_font, fg_brush, bg_brush):
        nc = os.path.normcase(path)
        pend = self._pending_new_files.get(nc)
        if dl_info:
            pct = float(dl_info.get("progress") or 0)
            eta = self._fmt_eta(int(dl_info.get("eta") or -1))
            suffix = f"   •   {pct:.1f}%   ⏱ {eta}"
        elif pend and pend.get("pct", -1) >= 0:
            eta = self._fmt_eta(int(pend.get("eta") or -1))
            suffix = f"   •   {pend['pct']:.1f}%   ⏱ {eta}"
        else:
            suffix = f"   •   {self.t('dl_active_title')}…"
        item.setText(0, f"⬇  {pretty_name(path)}{suffix}")
        item.setFont(0, bold_font)
        item.setForeground(0, fg_brush)
        item.setBackground(0, bg_brush)

    def _refresh_downloading_tree_items(self):
        if not self._active_dl_list and not self._pending_new_files:
            return
        bold = QFont()
        bold.setBold(True)
        dl_bg = QBrush(QColor("#332b16"))
        dl_fg = QBrush(QColor("#f5c542"))

        def visit(it):
            p = it.data(0, Qt.UserRole)
            if p:
                nc = os.path.normcase(p)
                dl = self._match_active_download(p)
                if dl is not None or nc in self._pending_new_files:
                    self._style_downloading_item(it, p, dl, bold, dl_fg, dl_bg)
            for i in range(it.childCount()):
                visit(it.child(i))

        for i in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(i))

    def _check_pending_new_files(self):
        if not self._pending_new_files:
            self.pending_check_timer.stop()
            return
        now = time.time()
        active_names = [n.lower() for n in self._active_dl_map.values()]
        ready = []
        for nc, info in list(self._pending_new_files.items()):
            path = info["path"]
            if not os.path.isfile(path):
                self._pending_new_files.pop(nc, None)
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            wr = written_bytes_on_disk(path)
            dt = max(0.5, now - info["ts"])
            delta = max(0, wr - info["written"])
            inst_speed = delta / dt
            speed = inst_speed if info["speed"] <= 0 else (info["speed"] * 0.6 + inst_speed * 0.4)
            exp_sz = info["expected"]
            pct = min(99.9, wr * 100.0 / exp_sz) if exp_sz > 0 else -1.0
            eta = int((exp_sz - wr) / speed) if (exp_sz > wr and speed > 1024) else -1

            low_path = path.lower()
            in_active_bt = any(an and an in low_path for an in active_names)
            finished_by_disk = (
                not in_active_bt
                and st.st_size > 0
                and st.st_size == info["size"]
                and st.st_mtime == info["mtime"]
                and wr == info["written"]
                and (now - st.st_mtime) >= 5
                and (exp_sz <= 0 or wr >= exp_sz * 0.995)
            )
            if finished_by_disk:
                self._pending_new_files.pop(nc, None)
                ready.append((nc, path))
            else:
                info.update({
                    "size": st.st_size, "mtime": st.st_mtime,
                    "written": wr, "ts": now, "speed": speed, "pct": pct, "eta": eta,
                })

        if not self._pending_new_files:
            self.pending_check_timer.stop()
        if ready:
            for nc, _ in ready:
                self._new_files.add(nc)
            msg = self.t("notify_new_video", name=pretty_name(ready[0][1]))
            self.status(msg)
            if hasattr(self, "tray") and self.tray.isVisible():
                self.tray.showMessage(config.APP_NAME, msg, self._app_icon, 6000)
            self._populate_library()
        elif self._pending_new_files:
            self._refresh_downloading_tree_items()

    def _on_folder_toggled(self, item, expanded):
        key = item.data(0, Qt.UserRole + 2)
        if not key:
            return
        self.settings.setdefault("folder_expanded", {})[key] = bool(expanded)
        self.save_settings()

    def _tree_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        path = item.data(0, Qt.UserRole) if item else None
        if path:
            self._show_path_context_menu(path, self.tree.viewport().mapToGlobal(pos))

    def _show_series_context_menu(self, entry: dict, global_pos):
        eps = [ep.get("path") for ep in (entry.get("episodes") or []) if ep.get("path")]
        if not eps:
            return
        eps_norm = {os.path.normcase(p) for p in eps}
        watched = self.settings.setdefault("watched", [])
        watched_norm = {os.path.normcase(w) for w in watched}
        all_watched = all(os.path.normcase(p) in watched_norm for p in eps)
        positions = self.settings.setdefault("positions", {})
        recent = self.settings.get("recent", [])

        menu = QMenu(self)
        act_q = menu.addAction(self.t("queue_add"))
        col_menu = menu.addMenu(self.t("col_add_menu"))
        col_actions = {}
        for cname in sorted((self.settings.get("collections") or {}).keys()):
            col_actions[col_menu.addAction(f"📚 {cname}")] = ("add", cname)
        act_new_col = col_menu.addAction(self.t("col_new_item"))
        in_cols = sorted({c for p in eps for c in config.collections_for_path(self.settings, p)})
        for cname in in_cols:
            col_actions[menu.addAction(self.t("col_rem_menu", name=cname))] = ("rem", cname)
        menu.addSeparator()
        act_w = menu.addAction(self.t("mark_series_unwatched" if all_watched else "mark_series_watched"))
        has_pos = any(os.path.normcase(k) in eps_norm for k in positions)
        has_rec = any(os.path.normcase(r) in eps_norm for r in recent)
        act_r = menu.addAction(self.t("clear_resume")) if has_pos else None
        act_cw = menu.addAction(self.t("remove_from_cw")) if (has_pos or has_rec) else None
        menu.addSeparator()
        act_del = menu.addAction(self.t("delete_file_menu"))

        chosen = menu.exec(global_pos)
        if not chosen:
            return
        if chosen == act_q:
            to_q = [p for p in eps if os.path.normcase(p) not in watched_norm] or eps
            for p in to_q:
                self._add_to_queue(p)
        elif chosen == act_new_col:
            cname, ok = QInputDialog.getText(self, self.t("col_new_title"), self.t("col_new_prompt"))
            if ok and cname.strip():
                for p in eps:
                    config.add_to_collection(self.settings, cname.strip(), p)
                self.save_settings()
                self._refresh_collection_combo()
        elif chosen in col_actions:
            act_kind, cname = col_actions[chosen]
            for p in eps:
                if act_kind == "add":
                    config.add_to_collection(self.settings, cname, p)
                else:
                    config.remove_from_collection(self.settings, cname, p)
            self.save_settings()
            self._refresh_collection_combo()
            if self.col_combo.currentData():
                self._rebuild_poster_grid()
        elif chosen == act_w:
            watched_at = self.settings.setdefault("watched_at", {})
            now_ts = int(time.time())
            if all_watched:
                self.settings["watched"] = [w for w in watched if os.path.normcase(w) not in eps_norm]
                for k in list(watched_at.keys()):
                    if os.path.normcase(k) in eps_norm:
                        watched_at.pop(k, None)
            else:
                for p in eps:
                    if os.path.normcase(p) not in watched_norm:
                        watched.append(p)
                        watched_norm.add(os.path.normcase(p))
                    watched_at[p] = now_ts
                    positions.pop(p, None)
            self.save_settings()
            self._populate_library()
        elif act_r and chosen == act_r:
            for k in list(positions.keys()):
                if os.path.normcase(k) in eps_norm:
                    positions.pop(k, None)
            self.save_settings()
            self._populate_library()
        elif act_cw and chosen == act_cw:
            self.settings["recent"] = [r for r in recent if os.path.normcase(r) not in eps_norm]
            for k in list(positions.keys()):
                if os.path.normcase(k) in eps_norm:
                    positions.pop(k, None)
            self.save_settings()
            self._populate_library()
        elif chosen == act_del:
            label = f"{entry.get('title') or 'Serial'} ({len(eps)} ep)"
            ans = QMessageBox.question(
                self, config.APP_NAME, self.t("delete_file_confirm", name=label),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if ans == QMessageBox.Yes:
                deleted = 0
                for p in eps:
                    if config.send_to_trash(p):
                        deleted += 1
                if deleted:
                    self.settings["recent"] = [r for r in recent if os.path.normcase(r) not in eps_norm]
                    self.settings["watched"] = [w for w in watched if os.path.normcase(w) not in eps_norm]
                    for k in list(positions.keys()):
                        if os.path.normcase(k) in eps_norm:
                            positions.pop(k, None)
                    for c_name in list((self.settings.get("collections") or {}).keys()):
                        for p in eps:
                            config.remove_from_collection(self.settings, c_name, p)
                    self.save_settings()
                    self._refresh_collection_combo()
                    self._populate_library()
                    self.status(self.t("status_file_deleted", name=label))
                else:
                    self.status(self.t("status_delete_failed"), error=True)

    def _show_path_context_menu(self, path, global_pos):
        if not path:
            return
        menu = QMenu(self)
        act_q = menu.addAction(self.t("queue_add"))
        col_menu = menu.addMenu(self.t("col_add_menu"))
        col_actions = {}
        for cname in sorted((self.settings.get("collections") or {}).keys()):
            col_actions[col_menu.addAction(f"📚 {cname}")] = ("add", cname)
        act_new_col = col_menu.addAction(self.t("col_new_item"))
        in_cols = config.collections_for_path(self.settings, path)
        for cname in in_cols:
            col_actions[menu.addAction(self.t("col_rem_menu", name=cname))] = ("rem", cname)
        menu.addSeparator()
        watched = self.settings.setdefault("watched", [])
        norm = os.path.normcase(path)
        is_watched = any(os.path.normcase(w) == norm for w in watched)
        act_w = menu.addAction(self.t("mark_unwatched" if is_watched else "mark_watched"))
        act_r = None
        if path in self.settings.get("positions", {}):
            act_r = menu.addAction(self.t("clear_resume"))
        act_cw = None
        in_recent = any(os.path.normcase(r) == norm for r in self.settings.get("recent", []))
        in_pos = any(os.path.normcase(k) == norm for k in self.settings.get("positions", {}))
        if in_recent or in_pos:
            act_cw = menu.addAction(self.t("remove_from_cw"))
        menu.addSeparator()
        act_del = menu.addAction(self.t("delete_file_menu"))
        chosen = menu.exec(global_pos)
        if chosen == act_q:
            self._add_to_queue(path)
        elif chosen == act_new_col:
            cname, ok = QInputDialog.getText(self, self.t("col_new_title"), self.t("col_new_prompt"))
            if ok and cname.strip():
                config.add_to_collection(self.settings, cname.strip(), path)
                self.save_settings()
                self._refresh_collection_combo()
        elif chosen in col_actions:
            act_kind, cname = col_actions[chosen]
            if act_kind == "add":
                config.add_to_collection(self.settings, cname, path)
            else:
                config.remove_from_collection(self.settings, cname, path)
            self.save_settings()
            self._refresh_collection_combo()
            if self.col_combo.currentData():
                self._rebuild_poster_grid()
        elif chosen == act_w:
            watched_at = self.settings.setdefault("watched_at", {})
            if is_watched:
                self.settings["watched"] = [w for w in watched if os.path.normcase(w) != norm]
                watched_at.pop(path, None)
            else:
                watched.append(path)
                watched_at[path] = int(time.time())
                self.settings.get("positions", {}).pop(path, None)
            self.save_settings()
            self._populate_library()
        elif act_r and chosen == act_r:
            self.settings.get("positions", {}).pop(path, None)
            self.save_settings()
            self._populate_library()
            if self.selected_path == path:
                self.resume_check.hide()
                self.resume_check.setChecked(False)
        elif act_cw and chosen == act_cw:
            self.settings["recent"] = [r for r in self.settings.get("recent", []) if os.path.normcase(r) != norm]
            self.settings["positions"] = {
                k: v for k, v in self.settings.get("positions", {}).items() if os.path.normcase(k) != norm
            }
            self.save_settings()
            self._populate_library()
            if self.selected_path and os.path.normcase(self.selected_path) == norm:
                self.resume_check.hide()
                self.resume_check.setChecked(False)
        elif chosen == act_del:
            ans = QMessageBox.question(
                self, config.APP_NAME, self.t("delete_file_confirm", name=pretty_name(path))
            )
            if ans == QMessageBox.Yes:
                if config.send_to_trash(path):
                    self.settings["recent"] = [r for r in self.settings.get("recent", []) if os.path.normcase(r) != norm]
                    self.settings["watched"] = [w for w in self.settings.get("watched", []) if os.path.normcase(w) != norm]
                    self.settings["positions"] = {
                        k: v for k, v in self.settings.get("positions", {}).items() if os.path.normcase(k) != norm
                    }
                    self.save_settings()
                    if self.selected_path and os.path.normcase(self.selected_path) == norm:
                        self.selected_path = None
                        self.title_label.setText(self.t("select_video"))
                        self._update_play_button()
                    self._populate_library()
                    self.status(self.t("status_file_deleted", name=pretty_name(path)))
                else:
                    self.status(self.t("status_delete_failed"), error=True)

    def _update_watcher(self, dirs):
        current = set(self.watcher.directories())
        to_remove = list(current - dirs)
        to_add = list(dirs - current)
        if to_remove:
            self.watcher.removePaths(to_remove)
        if to_add:
            self.watcher.addPaths(to_add)

    def _sort_changed(self):
        self.settings["library_sort"] = self.sort_combo.currentData() or "name"
        self.save_settings()
        self._populate_library()

    def _unwatched_changed(self, checked):
        self.settings["unwatched_only"] = bool(checked)
        self.save_settings()
        self._filter_library(self.search.text())
        self._rebuild_poster_grid()

    def _add_to_queue(self, path):
        self.queue.append(path)
        self._refresh_queue_ui()
        self.status(self.t("status_queued", name=pretty_name(path)))

    def _refresh_queue_ui(self):
        self.queue_list.clear()
        for i, p in enumerate(self.queue, 1):
            it = QListWidgetItem(f"{i}. {pretty_name(p)}")
            it.setToolTip(p)
            it.setData(Qt.UserRole, p)
            self.queue_list.addItem(it)
        self.queue_frame.setVisible(bool(self.queue))

    def _move_queue(self, delta):
        row = self.queue_list.currentRow()
        if row < 0:
            return
        nxt = row + delta
        if 0 <= nxt < len(self.queue):
            self.queue[row], self.queue[nxt] = self.queue[nxt], self.queue[row]
            self._refresh_queue_ui()
            self.queue_list.setCurrentRow(nxt)

    def _remove_queue_selected(self):
        row = self.queue_list.currentRow()
        if 0 <= row < len(self.queue):
            self.queue.pop(row)
            self._refresh_queue_ui()

    def _clear_queue(self):
        self.queue.clear()
        self._refresh_queue_ui()

    def _play_queue_item(self, item):
        row = self.queue_list.row(item)
        if 0 <= row < len(self.queue):
            path = self.queue.pop(row)
            self._refresh_queue_ui()
            self._select_path(path, auto_play=bool(self.current_renderer))

    def _filter_library(self, text):
        text = text.lower().strip()
        unwatched_only = bool(self.settings.get("unwatched_only", False))
        watched_set = {os.path.normcase(p) for p in self.settings.get("watched", [])} if unwatched_only else set()

        def visit(item):
            path = item.data(0, Qt.UserRole)
            if path:
                text_ok = not text or text in item.text(0).lower() or text in os.path.basename(path).lower()
                watch_ok = not unwatched_only or os.path.normcase(path) not in watched_set
                kind_ok = True
                if self._kind_filter != "all":
                    _, _, is_tv = tmdb.parse_media_query(path)
                    kind_ok = is_tv if self._kind_filter == "tv" else (not is_tv)
                visible = text_ok and watch_ok and kind_ok
            else:
                visible = False
                for i in range(item.childCount()):
                    visible |= visit(item.child(i))
                visible = visible or (not text and not unwatched_only and self._kind_filter == "all")
            item.setHidden(not visible)
            return visible

        for i in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(i))

    # ------------------------------------------------------------ selection / details
    def _selection_changed(self):
        item = self.tree.currentItem()
        path = item.data(0, Qt.UserRole) if item else None
        if path:
            self._select_path(path)

    def _select_path(self, path, auto_play=False):
        nc = os.path.normcase(path)
        if nc in self._new_files:
            self._new_files.discard(nc)
            cur = self.tree.currentItem()
            if cur and cur.data(0, Qt.UserRole) and os.path.normcase(cur.data(0, Qt.UserRole)) == nc:
                cur.setText(0, cur.text(0).replace("🆕  ", "", 1))
                cur.setFont(0, QFont())
                cur.setForeground(0, QBrush())
                cur.setBackground(0, QBrush())
        self.selected_path = path
        self.selected_probe = None
        self._pending_autoplay_path = path if auto_play else None
        self._set_sub_offset(0.0)
        self.title_label.setText(pretty_name(path))
        self.file_label.setText(path)
        self.backdrop_banner.set_backdrop(None)
        self.poster_label.hide()
        self.tmdb_meta_label.hide()
        self.runtime_label.hide()
        self.tmdb_overview_scroll.hide()
        self._set_tech_badges(config.media_badges(path))
        self.poster_grid.set_selected_path(path)
        self.audio_label.hide()
        self.audio_combo.hide()
        self.audio_combo.clear()
        try:
            size = os.path.getsize(path) / 2**30
        except OSError:
            size = 0
        self.info_label.setText(f"{size:.2f} GB")
        self.warn_label.hide()
        self.sub_combo.clear()
        self.sub_combo.addItem(self.t("reading_tracks"))
        pos = self.settings.get("positions", {}).get(path, 0)
        self.resume_check.setVisible(pos > 0)
        self.resume_check.setChecked(pos > 0)
        self.resume_check.setText(self.t("resume_from", time=fmt(pos)))
        self.run(self._analyse, path, done=lambda res, p=path: self._show_analysis(p, res),
                 failed=lambda msg, p=path: self._show_analysis(p, ([], [], None)))
        api_key = self.settings.get("tmdb_api_key", "")
        self.run(tmdb.fetch_info, path, api_key, self.lang,
                 done=lambda info, p=path: self._show_tmdb(p, info),
                 failed=lambda _: None)
        self._update_play_button()

    def _set_tech_badges(self, badges: list[str]):
        while self.tech_badges_row.count():
            it = self.tech_badges_row.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for b in badges:
            lbl = QLabel(b)
            lbl.setObjectName("doviWarnBadge" if b == "DoVi" else "techBadge")
            self.tech_badges_row.addWidget(lbl)
        if badges:
            self.tech_badges_row.addStretch()

    def _show_tmdb(self, path, info):
        if path != self.selected_path or not info:
            return
        meta_parts = []
        if info.get("year"):
            meta_parts.append(info["year"])
        if info.get("rating"):
            meta_parts.append(f"★ {info['rating']}/10")
        if meta_parts:
            self.tmdb_meta_label.setText("  ·  ".join(meta_parts))
            self.tmdb_meta_label.show()
        overview = (info.get("overview") or "").strip()
        if overview:
            self.tmdb_overview.setText(overview)
            self.tmdb_overview_scroll.verticalScrollBar().setValue(0)
            self.tmdb_overview_scroll.show()
        self.backdrop_banner.set_backdrop(info.get("backdrop_path"))
        poster = info.get("poster_path")
        if poster and os.path.isfile(poster):
            pm = QPixmap(poster)
            if not pm.isNull():
                self.poster_label.setPixmap(_round_pixmap(pm, 112, 168, 10))
                self.poster_label.show()

    @staticmethod
    def _analyse(path):
        tracks = mkv.list_tracks(path) if path.lower().endswith(".mkv") else []
        externals = config.external_subtitles(path)
        probe_info = transcoder.probe(path)
        if probe_info and probe_info.get("duration") and probe_info.get("credits_start") is None and externals:
            dur = float(probe_info["duration"])
            for ext in externals[:2]:
                try:
                    with open(ext, "rb") as sf:
                        cs = subtitles.last_dialogue_end_sec(sf.read(), duration=dur)
                    if cs is not None:
                        probe_info["credits_start"] = cs
                        break
                except OSError:
                    continue
        return tracks, externals, probe_info

    def _show_analysis(self, path, result):
        if path != self.selected_path:
            return
        tracks, externals, probe_info = result
        self.selected_probe = probe_info
        subs = [t for t in tracks if t["kind"] == "subtitle"]
        parts = [self.info_label.text().split("  •  ")[0]]
        if probe_info:
            dur_s = int(probe_info.get("duration") or 0)
            if dur_s > 0:
                cs = probe_info.get("credits_start")
                if cs is not None and int(dur_s * 0.78) <= int(cs) < dur_s - 15:
                    main_s = int(cs)
                    cred_s = max(0, dur_s - main_s)
                    self.runtime_label.setText(
                        self.t("runtime_split", total=fmt_hm(dur_s), main=fmt_hm(main_s), credits=fmt_hm(cred_s))
                    )
                else:
                    self.runtime_label.setText(self.t("runtime_total", total=fmt_hm(dur_s)))
                self.runtime_label.show()
            if probe_info["videos"]:
                v = probe_info["videos"][0]
                res_txt = f" {v['width']}×{v['height']}" if v.get("height") else ""
                parts.append(f"Video: {v['codec'].upper()}{res_txt}")
            if probe_info["audios"]:
                parts.append("Audio: " + ", ".join(
                    f"{a['codec'].upper()} {a['channels']}ch ({language_name(a['language'])})"
                    for a in probe_info["audios"]))
            needs_conv = probe_info["needs_audio_transcode"]
            bad_codec = (probe_info["primary_audio"] or {}).get("codec", "").upper()
        else:
            videos = [t for t in tracks if t["kind"] == "video"]
            audios = [t for t in tracks if t["kind"] == "audio"]
            if videos:
                parts.append("Video: " + videos[0]["codec"].replace("V_MPEG4/ISO/", "").replace("V_MPEGH/ISO/", ""))
            if audios:
                parts.append("Audio: " + ", ".join(
                    f"{a['codec'].replace('A_', '')} ({language_name(a['language'])})" for a in audios))
            bad = [a for a in audios if a["codec"].startswith(UNSUPPORTED_AUDIO)]
            needs_conv = bool(audios and len(bad) == len(audios))
            bad_codec = bad[0]["codec"].replace("A_", "") if bad else ""
        self.info_label.setText("  •  ".join(parts))

        # populate Audio track selector when probed
        self.audio_combo.blockSignals(True)
        self.audio_combo.clear()
        if probe_info and probe_info.get("audios"):
            audios = probe_info["audios"]
            default_idx = 0
            for i, a in enumerate(audios):
                lang_txt = language_name(a["language"])
                title_txt = f" – {a['title']}" if a.get("title") else ""
                conv_txt = "  → AC3" if not a["supported"] else ""
                label = f"{lang_txt} ({a['codec'].upper()} {a['channels']}ch{title_txt}){conv_txt}"
                self.audio_combo.addItem(label, a)
                if a.get("default"):
                    default_idx = i
            self.audio_combo.setCurrentIndex(default_idx)
            self.audio_label.setVisible(len(audios) > 1 or needs_conv)
            self.audio_combo.setVisible(len(audios) > 1 or needs_conv)
        else:
            self.audio_label.hide()
            self.audio_combo.hide()
        self.audio_combo.blockSignals(False)
        self._audio_changed()

        if not probe_info and needs_conv:
            if transcoder.is_available():
                self.warn_label.setStyleSheet("color: #6ab0ff;")
                self.warn_label.setText(self.t("audio_auto_convert", codec=bad_codec))
            else:
                self.warn_label.setStyleSheet("color: #ffb454;")
                self.warn_label.setText(self.t("audio_no_ffmpeg", codec=bad_codec))
            self.warn_label.show()

        self.sub_combo.clear()
        self.sub_combo.addItem(self.t("no_subtitles"), ("none",))
        for ext in externals:
            lang = config.guess_srt_language(ext)
            label = self.t("external_sub", name=os.path.basename(ext))
            if lang:
                label += f"  [{language_name(lang)}]"
            self.sub_combo.addItem(label, ("external", ext, lang))
        model = self.sub_combo.model()
        for sub_idx, t in enumerate(subs):
            label = f"{language_name(t['language'])}"
            if t["name"]:
                label += f" – {t['name']}"
            if t["forced"]:
                label += f" ({self.t('forced')})"
            supported = t["codec"] in mkv.TEXT_SUB_CODECS
            if not supported:
                label += f"  ({self.t('image_sub_unsupported')})"
            self.sub_combo.addItem(
                self.t("embedded_sub", label=label),
                ("embedded", t["number"], t["codec"], t["language"], t, sub_idx),
            )
            if not supported:
                model.item(self.sub_combo.count() - 1).setEnabled(False)

        # auto-select preferred language
        pref = self.settings.get("preferred_subtitle", "rum")
        best = 0
        if pref:
            scored = []
            for i in range(self.sub_combo.count()):
                data = self.sub_combo.itemData(i)
                if not data or data[0] == "none" or not model.item(i).isEnabled():
                    continue
                if data[0] == "external" and matches_language(data[2], pref):
                    scored.append((0, i))
                elif data[0] == "embedded" and matches_language(data[3], pref):
                    t = data[4]
                    penalty = 1 + (2 if t["forced"] else 0) + (1 if "sdh" in t["name"].lower() else 0)
                    scored.append((penalty, i))
            if scored:
                best = min(scored)[1]
        self.sub_combo.setCurrentIndex(best)
        self._update_quick_translate_btn()
        if (
            best == 0
            and self.settings.get("auto_sub_ro", True)
            and path not in self._auto_sub_tried
        ):
            prov, sub_key = opensubtitles.active_credentials(self.settings)
            if sub_key:
                self._auto_sub_tried.add(path)
                self._auto_fetch_preferred_sub(path, pref or "rum", prov, sub_key)
        if self._pending_autoplay_path == path:
            self._pending_autoplay_path = None
            if self.current_renderer:
                self.play_selected()

    def _auto_fetch_preferred_sub(self, path: str, pref_lang: str, prov: str, api_key: str):
        def work():
            hits = opensubtitles.search(path, api_key, lang_code=pref_lang, provider=prov)
            if not hits:
                return None
            top = hits[0]
            stem = os.path.splitext(path)[0]
            short = "ro" if pref_lang in ("rum", "ron", "ro") else pref_lang[:2]
            dest = f"{stem}.{short}.srt"
            opensubtitles.download_srt(top["file_id"], api_key, dest)
            return dest

        def done(dest):
            if not dest or not os.path.isfile(dest) or path != self.selected_path:
                return
            label = f"{self.t('external_sub', name=os.path.basename(dest))}  [{language_name(pref_lang)}]"
            self.sub_combo.addItem(label, ("external", dest, pref_lang))
            self.sub_combo.setCurrentIndex(self.sub_combo.count() - 1)
            self._update_quick_translate_btn()
            self.status(self.t("sub_downloaded", name=os.path.basename(dest)))

        self.run(work, done=done, failed=lambda _: None)

    def _audio_changed(self):
        a = self.audio_combo.currentData()
        if not a:
            self.warn_label.hide()
            return
        if not a.get("supported", True):
            codec = a.get("codec", "").upper()
            if transcoder.is_available():
                self.warn_label.setStyleSheet("color: #6ab0ff;")
                self.warn_label.setText(self.t("audio_auto_convert", codec=codec))
            else:
                self.warn_label.setStyleSheet("color: #ffb454;")
                self.warn_label.setText(self.t("audio_no_ffmpeg", codec=codec))
            self.warn_label.show()
        elif a.get("audio_idx", 0) != 0 and not a.get("default"):
            self.warn_label.setStyleSheet("color: #6ab0ff;")
            self.warn_label.setText(self.t("audio_remux_note"))
            self.warn_label.show()
        else:
            self.warn_label.hide()

    def _auto_next_changed(self, checked):
        self.settings["auto_play_next"] = bool(checked)
        self.save_settings()

    @staticmethod
    def _next_episode_path(current_path):
        folder = os.path.dirname(current_path)
        try:
            siblings = sorted(
                (os.path.join(folder, n) for n in os.listdir(folder)
                 if n.lower().endswith(VIDEO_EXTENSIONS) and "sample" not in n.lower()),
                key=lambda p: p.lower(),
            )
        except OSError:
            return None
        norm = os.path.normcase(current_path)
        for i, p in enumerate(siblings):
            if os.path.normcase(p) == norm and i + 1 < len(siblings):
                return siblings[i + 1]
        return None

    def load_external_srt(self):
        if not self.selected_path:
            return
        path, _ = QFileDialog.getOpenFileName(self, self.t("choose_srt"), os.path.dirname(self.selected_path),
                                              self.t("srt_filter"))
        if path:
            lang = config.guess_srt_language(path)
            self.sub_combo.addItem(self.t("external_sub", name=os.path.basename(path)), ("external", path, lang))
            self.sub_combo.setCurrentIndex(self.sub_combo.count() - 1)

    def _nudge_sub_offset(self, delta):
        self._set_sub_offset(round(self.sub_offset + delta, 2))

    def _set_sub_offset(self, value):
        self.sub_offset = float(value)
        sign = "+" if self.sub_offset > 0 else ""
        self.sub_offset_label.setText(f"{sign}{self.sub_offset:.1f}s")

    def apply_subtitle_sync(self):
        if (self.playing_path and self.current_renderer and self._active_stream_path
                and self._active_raw_srt and self.last_state in ("PLAYING", "PAUSED_PLAYBACK")):
            pos = max(0, self._last_position)
            self.status(self.t("sub_sync_applied", offset=self.sub_offset))
            if self.settings.get("embed_subtitles", False):
                self._prepare_audio_and_start(
                    self.playing_path, self._active_raw_srt, pos,
                    self.selected_probe, self.audio_combo.currentData(),
                )
            else:
                self._start(self._active_stream_path, self._active_raw_srt, resume=pos, display_path=self.playing_path)
        else:
            self.status(self.t("sub_sync_applied", offset=self.sub_offset))

    def search_online_subtitles(self):
        if not self.selected_path:
            return
        sub_prov, api_key = opensubtitles.active_credentials(self.settings)
        sub_label = opensubtitles.provider_label(self.settings)
        if not api_key:
            title_key = "subdl_key_title" if sub_prov == "subdl" else "os_key_title"
            prompt_key = "subdl_key_prompt" if sub_prov == "subdl" else "os_key_prompt"
            key, ok = QInputDialog.getText(self, self.t(title_key), self.t(prompt_key))
            if not ok or not key.strip():
                return
            api_key = key.strip()
            self.settings["subdl_api_key" if sub_prov == "subdl" else "opensubtitles_api_key"] = api_key
            self.save_settings()
        path = self.selected_path
        pref = self.settings.get("preferred_subtitle") or "rum"
        self.search_sub_btn.setEnabled(False)
        self.status(self.t("sub_searching_prov", prov=sub_label))

        def done(results):
            self.search_sub_btn.setEnabled(True)
            if not results:
                self.status(self.t("sub_no_results_prov", prov=sub_label), error=True)
                return
            labels = []
            for r in results:
                star = "★ " if r["hash_match"] else ""
                hi = " [HI]" if r["hi"] else ""
                labels.append(f"{star}{r['name']}{hi}  ({r['downloads']} dl)")
            choice, ok = QInputDialog.getItem(
                self, self.t("os_pick_title"), self.t("os_pick_prompt"), labels, 0, False)
            if not ok or choice not in labels:
                return
            picked = results[labels.index(choice)]
            safe_lang = re.sub(r"[^A-Za-z0-9_-]", "", str(picked.get("lang") or "ro"))[:12] or "ro"
            stem = os.path.splitext(path)[0]
            dest = f"{stem}.{safe_lang}.srt"
            if not os.access(os.path.dirname(path), os.W_OK):
                safe_fid = re.sub(r"[^A-Za-z0-9_-]", "_", str(picked["file_id"]))[:32]
                dest = os.path.join(config.CACHE_DIR, f"os_{safe_fid}.srt")
            self.status(self.t("os_downloading"))

            def dl_done(saved_path):
                if self.selected_path != path:
                    self.status(self.t("os_downloaded", name=os.path.basename(saved_path)))
                    return
                lang = config.guess_srt_language(saved_path) or pref
                self.sub_combo.addItem(
                    self.t("external_sub", name=os.path.basename(saved_path)),
                    ("external", saved_path, lang),
                )
                self.sub_combo.setCurrentIndex(self.sub_combo.count() - 1)
                self.status(self.t("os_downloaded", name=os.path.basename(saved_path)))

            self.run(opensubtitles.download_srt, picked["file_id"], api_key, dest,
                     done=dl_done, failed=lambda m: self.status(self.t("os_failed", msg=m), error=True))

        def failed(msg):
            self.search_sub_btn.setEnabled(True)
            self.status(self.t("os_failed", msg=msg), error=True)

        self.run(opensubtitles.search, path, api_key, pref, sub_prov, done=done, failed=failed)

    def _update_quick_translate_btn(self):
        pref = self.settings.get("preferred_subtitle") or "rum"
        if not self.selected_path or not pref:
            self.quick_translate_btn.hide()
            return
        model = self.sub_combo.model()
        has_pref = False
        has_translatable = False
        for i in range(self.sub_combo.count()):
            data = self.sub_combo.itemData(i)
            item = model.item(i) if hasattr(model, "item") else None
            if not data or data[0] == "none" or (item is not None and not item.isEnabled()):
                continue
            has_translatable = True
            lang_code = data[2] if data[0] == "external" else (data[3] if len(data) > 3 else "")
            if matches_language(lang_code, pref):
                has_pref = True
                break
        if has_translatable and not has_pref:
            self.quick_translate_btn.setText("  " + self.t("quick_translate_btn", lang=language_name(pref)).lstrip("🌐 "))
            self.quick_translate_btn.show()
        else:
            self.quick_translate_btn.hide()

    def _quick_translate_clicked(self):
        cur = self.sub_combo.currentData() or ("none",)
        if cur[0] == "none":
            model = self.sub_combo.model()
            pick = -1
            for i in range(self.sub_combo.count()):
                data = self.sub_combo.itemData(i)
                item = model.item(i) if hasattr(model, "item") else None
                if not data or data[0] == "none" or (item is not None and not item.isEnabled()):
                    continue
                lang_code = data[2] if data[0] == "external" else (data[3] if len(data) > 3 else "")
                if matches_language(lang_code, "eng"):
                    pick = i
                    break
                if pick < 0:
                    pick = i
            if pick >= 0:
                self.sub_combo.setCurrentIndex(pick)
        self.translate_current_subtitle()

    def translate_current_subtitle(self):
        if not self.selected_path:
            return
        sub = self.sub_combo.currentData() or ("none",)
        if sub[0] == "none":
            self.status(self.t("status_translate_no_sub"), error=True)
            return
        path = self.selected_path
        pref = self.settings.get("preferred_subtitle") or "rum"
        iso = subtitles.target_iso(pref)
        lang_disp = language_name(pref)
        self._cancel_event = threading.Event()
        cancel_ev = self._cancel_event
        self.translate_sub_btn.setEnabled(False)
        self.progress.setValue(0)
        self.progress.setFormat(self.t("progress_translate"))
        self.progress.show()
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.show()
        self.status(self.t("status_translating", lang=lang_disp))

        def work(progress):
            if sub[0] == "external":
                raw = config.read_srt_bytes(sub[1])
                src_name = os.path.basename(sub[1])
                progress(0.1)
            else:
                track_no, codec = sub[1], sub[2]
                sub_idx = sub[5] if len(sub) > 5 else 0
                cache = config.cache_path(path, track_no)
                if os.path.isfile(cache) and os.path.getsize(cache) > 0:
                    with open(cache, "rb") as fh:
                        raw = fh.read()
                    progress(0.2)
                else:
                    text = ""
                    dur_hint = (self.selected_probe or {}).get("duration") or 0
                    if transcoder.ffmpeg_path():
                        try:
                            text = transcoder.extract_subtitle_srt(
                                path, sub_idx, duration=dur_hint,
                                progress=lambda f: progress(f * 0.2),
                                cancel_event=cancel_ev,
                            )
                        except Exception as ex:  # noqa: BLE001
                            if cancel_ev.is_set():
                                raise
                            log.warning("FFmpeg subtitle extract fallback to mkv parser: %s", ex)
                    if not text.strip():
                        text = mkv.extract_srt(
                            path, track_no, codec,
                            progress=lambda f: progress(f * 0.2),
                            cancel_event=cancel_ev,
                        )
                    raw = text.encode("utf-8")
                    if raw.strip():
                        os.makedirs(config.CACHE_DIR, exist_ok=True)
                        tmp_c = f"{cache}.{os.getpid()}.{threading.get_ident()}.tmp"
                        with open(tmp_c, "wb") as fh:
                            fh.write(raw)
                        os.replace(tmp_c, cache)
                    progress(0.2)
                src_name = f"track_{track_no}"
            if not raw or not raw.strip():
                raise RuntimeError("Subtitrarea selectată nu conține text care poate fi tradus.")
            tr_bytes = subtitles.translate_srt(
                raw, target_lang=pref,
                progress=lambda f: progress(0.2 + f * 0.8),
                cancel_event=cancel_ev,
            )
            import hashlib
            os.makedirs(subtitles.TRANSLATE_CACHE, exist_ok=True)
            h = hashlib.sha1(tr_bytes).hexdigest()[:12]
            out_path = os.path.join(subtitles.TRANSLATE_CACHE, f"tr_{h}.{iso}.srt")
            tmp_o = f"{out_path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp_o, "wb") as fh:
                fh.write(tr_bytes)
            os.replace(tmp_o, out_path)
            return out_path, src_name

        def done(res):
            if cancel_ev.is_set():
                return
            out_path, src_name = res
            self.translate_sub_btn.setEnabled(True)
            self.progress.hide()
            self.cancel_btn.hide()
            if self.selected_path == path:
                label = self.t("translated_sub_label", lang=iso.upper(), name=src_name)
                self.sub_combo.addItem(label, ("external", out_path, pref))
                self.sub_combo.setCurrentIndex(self.sub_combo.count() - 1)
            self.status(self.t("status_translated", lang=lang_disp))

        def failed(msg):
            if cancel_ev.is_set():
                return
            self.translate_sub_btn.setEnabled(True)
            self.progress.hide()
            self.cancel_btn.hide()
            self.status(self.t("status_translate_failed", msg=msg), error=True)

        self.run(work, done=done, failed=failed, progress=lambda f: None if cancel_ev.is_set() else self.progress.setValue(int(f * 100)))

    def _update_play_button(self):
        can_tv = bool(self.selected_path and self.current_renderer)
        self.play_btn.setEnabled(can_tv)
        self.play_tv_pc_btn.setEnabled(can_tv)
        self.play_pc_btn.setEnabled(bool(self.selected_path))

    def play_tv_and_pc(self):
        if not self.selected_path or not self.current_renderer:
            return
        if not vlc_sync.find_vlc(self.settings.get("vlc_path", "")):
            picked, _ = QFileDialog.getOpenFileName(
                self, self.t("play_tv_pc_no_vlc"), "", "VLC (vlc.exe);;Executables (*.exe)"
            )
            if not picked or not os.path.isfile(picked):
                return
            self.settings["vlc_path"] = picked
            self.save_settings()
        self._sync_vlc_next = True
        self.play_selected()

    def _resolve_pc_subtitle(self, path: str) -> tuple[str, int | None, str]:
        ext_srt = ""
        sub_track_idx = None
        pref = (self.settings.get("preferred_subtitle") or "rum").strip()
        if path == self.selected_path:
            sub = self.sub_combo.currentData() or ("none",)
            if sub[0] == "external" and len(sub) > 1 and os.path.isfile(sub[1]):
                ext_srt = sub[1]
            elif sub[0] == "embedded" and len(sub) > 5:
                sub_track_idx = int(sub[5])
        if not ext_srt and sub_track_idx is None:
            exts = config.external_subtitles(path)
            if pref:
                for p_srt in exts:
                    if matches_language(config.guess_srt_language(p_srt), pref):
                        ext_srt = p_srt
                        break
            if not ext_srt and len(exts) == 1:
                ext_srt = exts[0]
        return ext_srt, sub_track_idx, pref

    def play_on_pc(self, path=None):
        target = path if isinstance(path, str) and path else self.selected_path
        if not target or not os.path.isfile(target):
            return
        path = target
        vlc = vlc_sync.find_vlc(self.settings.get("vlc_path", ""))
        ext_srt = ""
        sub_track_idx = None
        pref = (self.settings.get("preferred_subtitle") or "rum").strip()
        if path == self.selected_path:
            sub = self.sub_combo.currentData() or ("none",)
            if sub[0] == "external" and len(sub) > 1 and os.path.isfile(sub[1]):
                ext_srt = sub[1]
            elif sub[0] == "embedded" and len(sub) > 5:
                sub_track_idx = int(sub[5])
        if not ext_srt and sub_track_idx is None:
            exts = config.external_subtitles(path)
            if pref:
                for p_srt in exts:
                    if matches_language(config.guess_srt_language(p_srt), pref):
                        ext_srt = p_srt
                        break
            if not ext_srt and len(exts) == 1:
                ext_srt = exts[0]
        try:
            norm_path = os.path.normpath(os.path.abspath(path))
            if vlc:
                cmd = [vlc, "--started-from-file"]
                if ext_srt:
                    cmd.append(f"--sub-file={os.path.normpath(os.path.abspath(ext_srt))}")
                elif sub_track_idx is not None:
                    cmd.append(f"--sub-track={sub_track_idx}")
                elif pref:
                    lang_hint = "ro,rum,ron" if pref in ("rum", "ron", "ro") else pref
                    cmd.append(f"--sub-language={lang_hint}")
                cmd.append(norm_path)
                subprocess.Popen(cmd, close_fds=True)
            elif os.name == "nt":
                os.startfile(norm_path)
            else:
                webbrowser.open(norm_path)
        except Exception as e:  # noqa: BLE001
            self.status(self.t("status_error", msg=e), error=True)

    # ------------------------------------------------------------ playback
    def play_selected(self):
        if not self.selected_path:
            return
        self._live_entry = None
        self.live_jump_btn.hide()
        if not self.current_renderer:
            QMessageBox.information(self, config.APP_NAME, self.t("msg_no_tv"))
            return
        path = self.selected_path
        probe_info = self.selected_probe
        selected_audio = self.audio_combo.currentData()
        sub = self.sub_combo.currentData() or ("none",)
        resume = self.settings.get("positions", {}).get(path, 0) if self.resume_check.isChecked() else 0
        self.play_btn.setEnabled(False)

        if sub[0] == "embedded":
            track_no, codec = sub[1], sub[2]
            cache = config.cache_path(path, track_no)
            if os.path.exists(cache):
                try:
                    with open(cache, "rb") as f:
                        cached_srt = f.read()
                    self._prepare_audio_and_start(path, cached_srt, resume, probe_info, selected_audio)
                    return
                except OSError:
                    pass
            self._cancel_event = threading.Event()
            cancel_ev = self._cancel_event
            self.progress.setValue(0)
            self.progress.setFormat(self.t("progress_extract"))
            self.progress.show()
            self.cancel_btn.setEnabled(True)
            self.cancel_btn.show()
            self.status(self.t("status_extracting"))

            sub_idx = sub[5] if len(sub) > 5 else 0

            def extract(progress):
                text = ""
                dur_hint = (probe_info or {}).get("duration") or 0
                if transcoder.ffmpeg_path():
                    try:
                        text = transcoder.extract_subtitle_srt(
                            path, sub_idx, duration=dur_hint, progress=progress, cancel_event=cancel_ev,
                        )
                    except Exception as ex:  # noqa: BLE001
                        if cancel_ev.is_set():
                            raise
                        log.warning("FFmpeg subtitle extract fallback to mkv parser: %s", ex)
                if not text.strip():
                    text = mkv.extract_srt(path, track_no, codec, progress=lambda f: progress(f), cancel_event=cancel_ev)
                data = text.encode("utf-8")
                if data.strip():
                    os.makedirs(config.CACHE_DIR, exist_ok=True)
                    tmp_c = f"{cache}.{os.getpid()}.{threading.get_ident()}.tmp"
                    with open(tmp_c, "wb") as fh:
                        fh.write(data)
                    os.replace(tmp_c, cache)
                return data

            def failed(msg):
                if cancel_ev.is_set():
                    return
                self.progress.hide()
                self.cancel_btn.hide()
                self._update_play_button()
                self.status(self.t("status_extract_failed", msg=msg), error=True)

            self.run(extract,
                     done=lambda data: None if cancel_ev.is_set() else (
                         self.progress.hide(), self.cancel_btn.hide(),
                         self._prepare_audio_and_start(path, data, resume, probe_info, selected_audio),
                     ),
                     failed=failed, progress=lambda f: None if cancel_ev.is_set() else self.progress.setValue(int(f * 100)))
        elif sub[0] == "external":
            try:
                data = config.read_srt_bytes(sub[1])
            except OSError as e:
                self.status(self.t("status_srt_read_failed", msg=e), error=True)
                data = None
            self._prepare_audio_and_start(path, data, resume, probe_info, selected_audio)
        else:
            self._prepare_audio_and_start(path, None, resume, probe_info, selected_audio)

    def _prepare_audio_and_start(self, path, srt_bytes, resume, probe_info, selected_audio=None):
        self._playing_credits_start = (probe_info or {}).get("credits_start")
        needs_convert = False
        needs_remux = False
        audio_idx = None
        if selected_audio:
            audio_idx = selected_audio.get("audio_idx", 0)
            if not selected_audio.get("supported", True):
                needs_convert = True
            elif audio_idx != 0 and not selected_audio.get("default"):
                needs_remux = True
        elif probe_info and probe_info.get("needs_audio_transcode"):
            needs_convert = True

        is_cc = bool(getattr(self.current_renderer, "is_chromecast", False))
        cc_needs_mp4 = False
        if is_cc:
            ext_low = os.path.splitext(path)[1].lower()
            cur_acodec = ((selected_audio or (probe_info or {}).get("primary_audio") or {}).get("codec") or "").lower()
            if ext_low != ".mp4" or (cur_acodec and cur_acodec not in ("aac", "mp3")):
                cc_needs_mp4 = True
                needs_convert = True

        embed_sub = (not is_cc) and bool(self.settings.get("embed_subtitles", False)) and bool(srt_bytes and srt_bytes.strip())
        if (needs_convert or needs_remux or embed_sub) and transcoder.is_available():
            self._cancel_event = threading.Event()
            cancel_ev = self._cancel_event
            self.progress.setValue(0)
            if needs_convert:
                prog_key, stat_key = "progress_convert", "status_converting"
            elif embed_sub and not needs_remux:
                prog_key, stat_key = "progress_embed_sub", "status_embedding_sub"
            else:
                prog_key, stat_key = "progress_remux", "status_remuxing"
            self.progress.setFormat(self.t(prog_key))
            self.progress.show()
            self.cancel_btn.setEnabled(True)
            self.cancel_btn.show()
            self.status(self.t(stat_key))

            mux_srt = subtitles.shift_srt(srt_bytes, self.sub_offset) if embed_sub else None
            sub_lang = self.settings.get("preferred_subtitle") or "rum"

            def convert(progress):
                return transcoder.convert_audio_to_ac3(
                    path, probe_info, audio_idx=audio_idx, progress=progress,
                    cancel_event=cancel_ev, srt_bytes=mux_srt, sub_lang=sub_lang,
                    for_chromecast=cc_needs_mp4,
                )

            def done(converted_path):
                if cancel_ev.is_set():
                    return
                self.progress.hide()
                self.cancel_btn.hide()
                self._start(converted_path, srt_bytes, resume, display_path=path, sub_embedded=embed_sub)

            def failed(msg):
                if cancel_ev.is_set():
                    return
                self.progress.hide()
                self.cancel_btn.hide()
                self._update_play_button()
                self.status(self.t("status_convert_failed", msg=msg), error=True)

            self.run(convert, done=done, failed=failed, progress=lambda f: None if cancel_ev.is_set() else self.progress.setValue(int(f * 100)))
        else:
            self._start(path, srt_bytes, resume, display_path=path)

    def _start(self, stream_path, srt_bytes, resume, display_path=None, sub_embedded=False):
        orig_path = display_path or stream_path
        self._active_stream_path = stream_path
        self._active_raw_srt = srt_bytes
        shifted_srt = subtitles.shift_srt(srt_bytes, self.sub_offset) if srt_bytes else None
        if self._playing_credits_start is None and shifted_srt:
            dur_hint = (self.selected_probe or {}).get("duration") or 0
            self._playing_credits_start = subtitles.last_dialogue_end_sec(shifted_srt, duration=dur_hint)
        r = self.current_renderer
        # When subtitle is already muxed into the MKV, omit external DLNA subtitle to prevent double subs
        entry = self.server.publish(stream_path, None if sub_embedded else shifted_srt)
        local_ip = dlna.local_ip_towards(r.ip)
        url, didl = self.server.didl(entry, pretty_name(orig_path), local_ip)
        self.status(self.t("status_sending", tv=r.name))
        self.now_label.setText(self.t("starting_title", name=pretty_name(orig_path)))

        def work():
            r.load(url, didl)
            if resume:
                for _ in range(40):
                    time.sleep(0.5)
                    try:
                        if r.status()["state"] == "PLAYING":
                            break
                    except Exception:  # noqa: BLE001
                        pass
                for attempt in range(4):
                    try:
                        time.sleep(0.6 if attempt == 0 else 0.9)
                        r.seek(max(0, resume - 5))
                        break
                    except Exception as e:  # noqa: BLE001
                        if attempt == 3:
                            log.warning("Initial resume seek failed: %s", e)
            return True

        want_sync_vlc = self._sync_vlc_next
        self._sync_vlc_next = False
        if not want_sync_vlc:
            self._vlc_sync.close()

        def done(_):
            self.playing_path = orig_path
            self.next_ep_btn.setVisible(bool(self._next_episode_path(self.playing_path)))
            self._user_stopped = False
            self._last_position = 0
            if want_sync_vlc:
                ext_srt, sub_idx, pref = self._resolve_pc_subtitle(orig_path)
                vlc_start = (max(0, resume - 5) if resume else 0) + 2
                if self._vlc_sync.launch(
                    orig_path, start_seconds=vlc_start,
                    ext_srt=ext_srt, sub_track_idx=sub_idx, pref_lang=pref,
                    vlc_path=self.settings.get("vlc_path", ""),
                ):
                    self.sync_pc_btn.show()
                    QTimer.singleShot(3500, self.sync_vlc_to_tv)
            else:
                self.sync_pc_btn.hide()
            self._credits_dwell_sec = 0
            self._credits_advanced_for = None
            recent = [p for p in self.settings.get("recent", []) if os.path.normcase(p) != os.path.normcase(orig_path)]
            self.settings["recent"] = [orig_path] + recent[:9]
            self.save_settings()
            power.set_keep_awake(True)
            self._set_streaming_priority(True)
            self.now_label.setText(self.t("playing_on", name=pretty_name(orig_path), tv=r.name))
            cached_m = tmdb.cached_info(orig_path, self.settings.get("tmdb_api_key", ""), self.lang) or {}
            mp = cached_m.get("poster_path")
            if mp and os.path.isfile(mp):
                pm = QPixmap(mp)
                if not pm.isNull():
                    self.mini_poster.setPixmap(_round_pixmap(pm, 32, 46, 5))
                    self.mini_poster.show()
            else:
                self.mini_poster.hide()
            self.status(self.t("status_playing"))
            self._set_controls_enabled(True)
            self._update_play_button()
            self.poll_timer.start()

        def failed(msg):
            self._update_play_button()
            self.now_label.setText(self.t("nothing_playing"))
            self.mini_poster.hide()
            self.status(self.t("status_tv_refused", msg=msg), error=True)

        self.run(work, done=done, failed=failed)

    def _poll(self):
        r = self.current_renderer
        if not r or self.poll_busy:
            return
        self.poll_busy = True

        def done(st):
            self.poll_busy = False
            self._apply_status(st)

        def failed(_):
            self.poll_busy = False

        self.run(r.status, done=done, failed=failed)

    def _apply_status(self, st):
        state, pos, dur = st["state"], st["position"], st["duration"]
        c = themes.theme_tokens(self.settings.get("ui_theme", "default"))
        if self._live_entry is not None:
            entry = self._live_entry
            now_m = time.monotonic()
            dt = max(0.0, now_m - self._live_last_tick) if self._live_last_tick else 0.0
            self._live_last_tick = now_m
            buf = entry.buffered_seconds()
            if state == "PLAYING":
                self._live_play_sec = min(buf, self._live_play_sec + dt)
            if not self.user_seeking:
                self.seek_slider.setRange(0, max(1, int(buf)))
                self.seek_slider.setValue(int(self._live_play_sec))
                behind = max(0, int(buf - self._live_play_sec))
                self.dur_label.setText("LIVE")
                self.pos_label.setText(f"-{fmt(behind)}" if behind >= 4 else "LIVE")
                if behind >= 4:
                    self.now_label.setText(f"⏪ -{fmt(behind)}  ·  {entry.title}")
                    self.live_jump_btn.setStyleSheet(
                        "background: #dc2626; color: #ffffff; border: 1px solid #f87171; "
                        "border-radius: 8px; padding: 0 10px; font-weight: 700; font-size: 8.5pt;"
                    )
                else:
                    self.now_label.setText(self.t("iptv_live_now", name=entry.title))
                    self.live_jump_btn.setStyleSheet(
                        "background: #7f1d1d; color: #fecaca; border: 1px solid #ef4444; "
                        "border-radius: 8px; padding: 0 10px; font-weight: 700; font-size: 8.5pt;"
                    )
            self.pp_btn.setIcon(icons.icon("pause" if state in ("PLAYING", "TRANSITIONING") else "play", c["text"], 16))
            self.last_state = state
            if state in ("STOPPED", "NO_MEDIA_PRESENT") and self._user_stopped:
                self._live_entry = None
                self.live_jump_btn.hide()
                self.now_label.setText(self.t("nothing_playing"))
                self.poll_timer.stop()
            return
        if dur:
            self.duration = dur
            self.seek_slider.setMaximum(dur)
            self.dur_label.setText(fmt(dur))
        if not self.user_seeking:
            self.seek_slider.setValue(pos)
            self.pos_label.setText(fmt(pos))
        if state == "PLAYING" and pos > 0 and self._vlc_sync.is_running() and not self.user_seeking:
            if self.last_state == "PAUSED_PLAYBACK":
                self.run(self._vlc_sync.play, done=lambda _: None, failed=lambda _: None)
            now_m = time.monotonic()
            if now_m - self._last_vlc_drift_check >= 4.0:
                self._last_vlc_drift_check = now_m
                self.run(self._vlc_sync.sync_if_drifted, int(pos), 2, done=lambda _: None, failed=lambda _: None)
        elif state == "PAUSED_PLAYBACK" and self.last_state == "PLAYING" and self._vlc_sync.is_running():
            self.run(self._vlc_sync.pause, done=lambda _: None, failed=lambda _: None)
        self.pp_btn.setIcon(icons.icon("pause" if state in ("PLAYING", "TRANSITIONING") else "play", c["text"], 16))
        name = pretty_name(self.playing_path) if self.playing_path else ""
        if state == "PAUSED_PLAYBACK":
            power.set_keep_awake(False)
            self._set_streaming_priority(False)
            self.now_label.setText(self.t("paused_title", name=name))
        elif state == "PLAYING":
            power.set_keep_awake(True)
            self._set_streaming_priority(True)
            tv_name = self.current_renderer.name if self.current_renderer else "TV"
            self.now_label.setText(self.t("playing_on", name=name, tv=tv_name))

        # remember position for resume & mark watched only after actually playing in end credits (>=5s)
        if self.playing_path and state in ("PLAYING", "PAUSED_PLAYBACK") and dur:
            self._last_position = pos
            positions = self.settings.setdefault("positions", {})
            threshold = transcoder.watched_threshold(dur, self._playing_credits_start)
            newly_watched = False
            if pos < threshold:
                self._credits_dwell_sec = 0
                if pos > 60:
                    positions[self.playing_path] = pos
            elif state == "PLAYING" and not self.user_seeking:
                self._credits_dwell_sec += 1
                if self._credits_dwell_sec >= 5:
                    positions.pop(self.playing_path, None)
                    watched = self.settings.setdefault("watched", [])
                    if not any(os.path.normcase(w) == os.path.normcase(self.playing_path) for w in watched):
                        watched.append(self.playing_path)
                        self.settings.setdefault("watched_at", {})[self.playing_path] = int(time.time())
                        newly_watched = True
                    # Auto-advance to the next episode / queue item right as it is marked watched
                    if self._credits_advanced_for != self.playing_path and self.sleep_mode != "end":
                        nxt = None
                        from_queue = False
                        if self.queue:
                            nxt = self.queue[0]
                            from_queue = True
                        elif self.settings.get("auto_play_next"):
                            nxt = self._next_episode_path(self.playing_path)
                        if nxt:
                            self._credits_advanced_for = self.playing_path
                            if from_queue:
                                self.queue.pop(0)
                                self._refresh_queue_ui()
                            self.poll_timer.stop()
                            self.last_save = time.time()
                            self.save_settings()
                            self._populate_library()
                            self.status(self.t("status_playing_queue" if from_queue else "status_auto_next", name=pretty_name(nxt)))
                            self._select_path(nxt, auto_play=True)
                            self.last_state = state
                            return
            if newly_watched:
                self.last_save = time.time()
                self.save_settings()
                self._populate_library()
            elif time.time() - self.last_save > 15:
                self.last_save = time.time()
                self.save_settings()

        if state in ("STOPPED", "NO_MEDIA_PRESENT") and self.last_state in ("PLAYING", "PAUSED_PLAYBACK"):
            power.set_keep_awake(False)
            self._set_streaming_priority(False)
            finished_path = self.playing_path
            natural_end = (
                not self._user_stopped
                and self.duration > 0
                and self._last_position >= self.duration - 20
            )
            if natural_end and finished_path:
                watched = self.settings.setdefault("watched", [])
                if not any(os.path.normcase(w) == os.path.normcase(finished_path) for w in watched):
                    watched.append(finished_path)
                self.settings.setdefault("watched_at", {})[finished_path] = int(time.time())
                self.settings.get("positions", {}).pop(finished_path, None)
            self.poll_timer.stop()
            self.save_settings()
            self.now_label.setText(self.t("nothing_playing"))
            self.mini_poster.hide()
            self._set_controls_enabled(False)
            self.seek_slider.setValue(0)
            self.pos_label.setText("0:00")
            self._populate_library()
            if natural_end and self.sleep_mode == "end":
                self._trigger_sleep_timer()
            elif natural_end and self.queue:
                nxt = self.queue.pop(0)
                self._refresh_queue_ui()
                self.status(self.t("status_playing_queue", name=pretty_name(nxt)))
                self._select_path(nxt, auto_play=True)
            elif natural_end and finished_path and self.settings.get("auto_play_next"):
                nxt = self._next_episode_path(finished_path)
                if nxt:
                    self.status(self.t("status_auto_next", name=pretty_name(nxt)))
                    self._select_path(nxt, auto_play=True)
        self.last_state = state

    def _sleep_changed(self):
        val = self.sleep_combo.currentData()
        self.sleep_timer.stop()
        if val == "off" or val is None:
            self.sleep_mode = "off"
            self.sleep_remaining_sec = 0
            self.sleep_countdown_label.hide()
        elif val == "end":
            self.sleep_mode = "end"
            self.sleep_remaining_sec = 0
            self.sleep_countdown_label.setText("⏱ " + self.t("sleep_end"))
            self.sleep_countdown_label.show()
            self.status(self.t("sleep_status_end"))
        else:
            self.sleep_mode = "minutes"
            self.sleep_remaining_sec = int(val) * 60
            self.sleep_countdown_label.setText(f"⏱ {fmt(self.sleep_remaining_sec)}")
            self.sleep_countdown_label.show()
            self.sleep_timer.start()
            self.status(self.t("sleep_status_left", time=fmt(self.sleep_remaining_sec)))

    def _sleep_tick(self):
        if self.sleep_mode != "minutes":
            self.sleep_timer.stop()
            return
        self.sleep_remaining_sec -= 1
        if self.sleep_remaining_sec <= 0:
            self._trigger_sleep_timer()
        else:
            self.sleep_countdown_label.setText(f"⏱ {fmt(self.sleep_remaining_sec)}")

    def _trigger_sleep_timer(self):
        action = self.sleep_action_combo.currentData() or "stop"
        self.sleep_timer.stop()
        self.sleep_mode = "off"
        self.sleep_remaining_sec = 0
        self.sleep_combo.blockSignals(True)
        self.sleep_combo.setCurrentIndex(0)
        self.sleep_combo.blockSignals(False)
        self.sleep_countdown_label.hide()
        self.status(self.t("sleep_triggered"))
        self.save_settings()
        if self.current_renderer and self.last_state in ("PLAYING", "PAUSED_PLAYBACK"):
            self._user_stopped = True
            try:
                self.current_renderer.stop()
            except Exception:  # noqa: BLE001
                pass
        power.set_keep_awake(False)
        if action == "sleep":
            QTimer.singleShot(800, power.sleep_pc)
        elif action == "shutdown":
            QTimer.singleShot(800, power.shutdown_pc)

    def _command(self, fn, *args, msg=None):
        if not self.current_renderer:
            return
        self.run(fn, *args, done=lambda _: (msg and self.status(msg), self._poll()))

    def toggle_pause(self):
        r = self.current_renderer
        if not r:
            return
        if self.last_state == "PLAYING":
            self._command(r.pause, msg=self.t("status_paused"))
            if self._vlc_sync.is_running():
                self.run(self._vlc_sync.pause, done=lambda _: None, failed=lambda _: None)
        else:
            self._command(r.play, msg=self.t("status_resumed"))
            if self._vlc_sync.is_running():
                self.run(self._vlc_sync.play, done=lambda _: None, failed=lambda _: None)

    def play_next_episode(self):
        if not self.playing_path:
            return
        nxt = self._next_episode_path(self.playing_path)
        if nxt and os.path.isfile(nxt):
            self._select_path(nxt, auto_play=True)

    def sync_vlc_to_tv(self):
        if not self._vlc_sync.is_running():
            self.sync_pc_btn.hide()
            return
        pos = max(0, int(self._last_position or self.seek_slider.value() or 0))
        if pos > 0:
            self.run(self._vlc_sync.seek, pos, done=lambda _: None, failed=lambda _: None)

    def stop(self):
        self._live_entry = None
        self.live_jump_btn.hide()
        self.next_ep_btn.hide()
        self.sync_pc_btn.hide()
        self.server.stop_live()
        if self._vlc_sync.is_running():
            self.run(self._vlc_sync.close, done=lambda _: None, failed=lambda _: None)
        r = self.current_renderer
        if r:
            self._user_stopped = True
            self.save_settings()
            self._command(r.stop, msg=self.t("status_stopped"))

    def skip(self, delta):
        if self.current_renderer and self._live_entry is not None:
            self._seek_live(self._live_play_sec + delta)
            return
        if self.current_renderer and self.playing_path:
            self._credits_dwell_sec = 0
            target = max(0, min(self.seek_slider.value() + delta, max(0, self.duration - 5)))
            self.seek_slider.setValue(target)
            self.pos_label.setText(fmt(target))
            self._command(self.current_renderer.seek, target)
            if self._vlc_sync.is_running():
                self.run(self._vlc_sync.seek, target, done=lambda _: None, failed=lambda _: None)

    def _seek_released(self):
        self.user_seeking = False
        self._credits_dwell_sec = 0
        if self.current_renderer and self._live_entry is not None:
            self._seek_live(self.seek_slider.value())
            return
        if self.current_renderer and self.playing_path:
            pos = self.seek_slider.value()
            self._command(self.current_renderer.seek, pos)
            if self._vlc_sync.is_running():
                self.run(self._vlc_sync.seek, pos, done=lambda _: None, failed=lambda _: None)

    def _volume_moved(self, value):
        self.vol_label.setText(str(value))
        self.volume_timer.start()

    def _apply_volume(self):
        if self.current_renderer:
            self._command(self.current_renderer.set_volume, self.vol_slider.value())

    def toggle_mute(self):
        if self.current_renderer:
            self._command(self.current_renderer.set_mute, self.mute_btn.isChecked())
        self._update_mute_icon()

    def _update_mute_icon(self):
        c = themes.theme_tokens(self.settings.get("ui_theme", "default"))
        self.mute_btn.setIcon(icons.icon("mute" if self.mute_btn.isChecked() else "volume", c["text"], 16))

    # ------------------------------------------------------------ drag & drop
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    p = url.toLocalFile()
                    if (os.path.isdir(p) or p.lower().endswith(VIDEO_EXTENSIONS)
                            or p.lower().endswith(".srt") or p.lower().endswith(".torrent")):
                        event.acceptProposedAction()
                        return

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            p = os.path.normpath(url.toLocalFile())
            if p.lower().endswith(".torrent"):
                self._launch_torrent(p)
                return
            if os.path.isdir(p):
                if p not in self.settings["folders"]:
                    self.settings["folders"].append(p)
                    self.save_settings()
                    self._populate_library()
                self.status(self.t("status_dropped_folder", name=os.path.basename(p) or p))
                return
            if p.lower().endswith(".srt") and self.selected_path:
                lang = config.guess_srt_language(p)
                self.sub_combo.addItem(self.t("external_sub", name=os.path.basename(p)), ("external", p, lang))
                self.sub_combo.setCurrentIndex(self.sub_combo.count() - 1)
                self.status(self.t("status_dropped_srt", name=os.path.basename(p)))
                return
            if p.lower().endswith(VIDEO_EXTENSIONS):
                self.status(self.t("status_dropped_video", name=pretty_name(p)))
                self._select_path(p, auto_play=bool(self.current_renderer))
                return

    # ------------------------------------------------------------ shutdown
    def closeEvent(self, event):
        self._save_layout()
        self.save_settings()
        self.poll_timer.stop()
        if self._cancel_event:
            self._cancel_event.set()
        if not self._quitting and self.playing_path and self.last_state in ("PLAYING", "PAUSED_PLAYBACK"):
            answer = QMessageBox.question(self, config.APP_NAME, self.t("close_confirm"))
            if answer != QMessageBox.Yes:
                self.poll_timer.start()
                event.ignore()
                return
            if self.current_renderer:
                try:
                    self.current_renderer.stop()
                except Exception:  # noqa: BLE001
                    pass
        for tmr in (
            getattr(self, "dl_poll_timer", None),
            getattr(self, "pending_check_timer", None),
            getattr(self, "series_check_timer", None),
            getattr(self, "sleep_timer", None),
            getattr(self, "volume_timer", None),
        ):
            if tmr is not None:
                tmr.stop()
        for w in self._embedded_pages.values():
            w._closed = True
        self._vlc_sync.close()
        self.server.stop_live()
        power.set_keep_awake(False)
        self.bandwidth.set_streaming(False, self.settings, immediate=True)
        torrent_engine.get_engine().stop()
        if hasattr(self, "tray"):
            self.tray.hide()
        if self.web_remote is not None:
            self.web_remote.shutdown()
        self.server.shutdown()
        event.accept()
        QApplication.instance().quit()
