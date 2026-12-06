"""Theme definitions and live QApplication stylesheet/palette builder for TV Streamer."""
import os
import tempfile

from . import config

THEME_ORDER = ("default", "dark", "light", "pink", "christmas", "ocean", "sunset")

THEMES = {
    "default": {
        "i18n": "theme_default",
        "bg": "#0c0d10",
        "card": "#13151a",
        "card_border": "#22252e",
        "input_bg": "#101216",
        "input_border": "#262a34",
        "text": "#f1f3f5",
        "muted": "#8a909e",
        "disabled": "#525763",
        "btn": "#1b1e25",
        "btn_hover": "#242832",
        "btn_pressed": "#161920",
        "btn_border": "#292d38",
        "btn_hover_border": "#3c4252",
        "btn_text": "#e6e9ef",
        "primary_a": "#2f7cf6",
        "primary_b": "#2563eb",
        "primary_ha": "#4b8ff8",
        "primary_hb": "#3b76f0",
        "primary_pa": "#1d5fd1",
        "primary_pb": "#1d4ed8",
        "fl_a": "#1b1e25",
        "fl_b": "#1f232c",
        "fl_border": "#313746",
        "fl_text": "#e6e9ef",
        "fl_ha": "#252a35",
        "fl_hb": "#2a303d",
        "pop_a": "#1b1e25",
        "pop_b": "#1f232c",
        "pop_border": "#313746",
        "pop_text": "#e6e9ef",
        "pop_ha": "#252a35",
        "pop_hb": "#2a303d",
        "now_a": "#121419",
        "now_b": "#15181e",
        "now_border": "#22252e",
        "hover_item": "#1b1e26",
        "chevron": "#9aa3b5",
        "slider_groove": "#252933",
        "scroll_handle": "#2b303c",
        "scroll_hover": "#42495a",
        "link": "#7ab3ff",
        "link_hover": "#a8ceff",
        "card_hover": "#191c23",
        "card_hover_border": "#3b4254",
        "pop_hover_border": "#4a5368",
    },
    "dark": {
        "i18n": "theme_dark",
        "bg": "#0b0c0e",
        "card": "#141619",
        "card_border": "#262930",
        "input_bg": "#101215",
        "input_border": "#2d3139",
        "text": "#f1f3f5",
        "muted": "#8b919c",
        "disabled": "#575c66",
        "btn": "#1d2026",
        "btn_hover": "#282c34",
        "btn_pressed": "#17191e",
        "btn_border": "#323742",
        "btn_hover_border": "#525a6b",
        "btn_text": "#eef0f2",
        "primary_a": "#2563eb",
        "primary_b": "#3b82f6",
        "primary_ha": "#3b82f6",
        "primary_hb": "#60a5fa",
        "primary_pa": "#1d4ed8",
        "primary_pb": "#2563eb",
        "fl_a": "#152636",
        "fl_b": "#1b3347",
        "fl_border": "#38bdf8",
        "fl_text": "#e0f2fe",
        "fl_ha": "#1d364d",
        "fl_hb": "#244561",
        "pop_a": "#361822",
        "pop_b": "#471e2b",
        "pop_border": "#f43f5e",
        "pop_text": "#ffe4e6",
        "pop_ha": "#4a212f",
        "pop_hb": "#5c2738",
        "now_a": "#14161a",
        "now_b": "#181b20",
        "now_border": "#2c3038",
        "hover_item": "#1c1f26",
        "chevron": "#a1a8b5",
        "slider_groove": "#2a2e36",
        "scroll_handle": "#343944",
        "scroll_hover": "#4d5566",
        "link": "#7db4ff",
        "link_hover": "#b0d2ff",
        "card_hover": "#1b1e24",
        "card_hover_border": "#3b82f6",
        "pop_hover_border": "#f43f5e",
    },
    "light": {
        "i18n": "theme_light",
        "bg": "#eff3fa",
        "card": "#ffffff",
        "card_border": "#d4ddec",
        "input_bg": "#f8faff",
        "input_border": "#c5d2e8",
        "text": "#182032",
        "muted": "#5a6782",
        "disabled": "#9ba7bd",
        "btn": "#e8eef9",
        "btn_hover": "#dce5f5",
        "btn_pressed": "#cfdcf0",
        "btn_border": "#c3d1ea",
        "btn_hover_border": "#7fa2e0",
        "btn_text": "#1a253c",
        "primary_a": "#2563eb",
        "primary_b": "#4f46e5",
        "primary_ha": "#3b82f6",
        "primary_hb": "#6366f1",
        "primary_pa": "#1d4ed8",
        "primary_pb": "#4338ca",
        "fl_a": "#e0f2fe",
        "fl_b": "#dbeafe",
        "fl_border": "#0284c7",
        "fl_text": "#0c4a6e",
        "fl_ha": "#bae6fd",
        "fl_hb": "#bfdbfe",
        "pop_a": "#ffe4e6",
        "pop_b": "#fce7f3",
        "pop_border": "#e11d48",
        "pop_text": "#881337",
        "pop_ha": "#fecdd3",
        "pop_hb": "#fbcfe8",
        "now_a": "#ffffff",
        "now_b": "#f5f8ff",
        "now_border": "#c9d6ec",
        "hover_item": "#e5edf9",
        "chevron": "#2563eb",
        "slider_groove": "#cbd7eb",
        "scroll_handle": "#b7c6e0",
        "scroll_hover": "#8ea5cc",
        "link": "#2563eb",
        "link_hover": "#1d4ed8",
        "card_hover": "#f4f7fe",
        "card_hover_border": "#3b82f6",
        "pop_hover_border": "#e11d48",
    },
    "pink": {
        "i18n": "theme_pink",
        "bg": "#1c0f1a",
        "card": "#291627",
        "card_border": "#4a2745",
        "input_bg": "#211220",
        "input_border": "#572e51",
        "text": "#fdf2f8",
        "muted": "#cca3c4",
        "disabled": "#7d5876",
        "btn": "#381e35",
        "btn_hover": "#4a2746",
        "btn_pressed": "#2d172b",
        "btn_border": "#63355e",
        "btn_hover_border": "#ec4899",
        "btn_text": "#fce7f3",
        "primary_a": "#ec4899",
        "primary_b": "#d946ef",
        "primary_ha": "#f472b6",
        "primary_hb": "#e879f9",
        "primary_pa": "#db2777",
        "primary_pb": "#c026d3",
        "fl_a": "#3d1a3d",
        "fl_b": "#52214f",
        "fl_border": "#f472b6",
        "fl_text": "#fce7f3",
        "fl_ha": "#522352",
        "fl_hb": "#692a65",
        "pop_a": "#4f192d",
        "pop_b": "#631f37",
        "pop_border": "#fb7185",
        "pop_text": "#ffe4e6",
        "pop_ha": "#66203a",
        "pop_hb": "#7d2846",
        "now_a": "#2c162b",
        "now_b": "#331a30",
        "now_border": "#5e3059",
        "hover_item": "#381d35",
        "chevron": "#f9a8d4",
        "slider_groove": "#4d2848",
        "scroll_handle": "#63345d",
        "scroll_hover": "#8c4a83",
        "link": "#f472b6",
        "link_hover": "#fbcfe8",
        "card_hover": "#341c32",
        "card_hover_border": "#f472b6",
        "pop_hover_border": "#fb7185",
    },
    "christmas": {
        "i18n": "theme_christmas",
        "bg": "#0c1912",
        "card": "#13261c",
        "card_border": "#244735",
        "input_bg": "#0f1f17",
        "input_border": "#2a523d",
        "text": "#f3faf5",
        "muted": "#9ac2aa",
        "disabled": "#567563",
        "btn": "#1b3628",
        "btn_hover": "#244735",
        "btn_pressed": "#152b20",
        "btn_border": "#2f5c45",
        "btn_hover_border": "#fbbf24",
        "btn_text": "#ecfdf5",
        "primary_a": "#dc2626",
        "primary_b": "#b91c1c",
        "primary_ha": "#ef4444",
        "primary_hb": "#dc2626",
        "primary_pa": "#b91c1c",
        "primary_pb": "#991b1b",
        "fl_a": "#143b28",
        "fl_b": "#1a4d34",
        "fl_border": "#4ade80",
        "fl_text": "#dcfce7",
        "fl_ha": "#1c5238",
        "fl_hb": "#236645",
        "pop_a": "#472c0e",
        "pop_b": "#5c3912",
        "pop_border": "#fbbf24",
        "pop_text": "#fef3c7",
        "pop_ha": "#5e3b13",
        "pop_hb": "#754a18",
        "now_a": "#162b20",
        "now_b": "#24191b",
        "now_border": "#3f6349",
        "hover_item": "#1c3829",
        "chevron": "#fbbf24",
        "slider_groove": "#254735",
        "scroll_handle": "#2e5942",
        "scroll_hover": "#468061",
        "link": "#fcd34d",
        "link_hover": "#fef08a",
        "card_hover": "#1a3326",
        "card_hover_border": "#fbbf24",
        "pop_hover_border": "#ef4444",
    },
    "ocean": {
        "i18n": "theme_ocean",
        "bg": "#091720",
        "card": "#102430",
        "card_border": "#1e4154",
        "input_bg": "#0c1c26",
        "input_border": "#244d63",
        "text": "#ecfeff",
        "muted": "#8ab8cc",
        "disabled": "#4e7385",
        "btn": "#163242",
        "btn_hover": "#1e4459",
        "btn_pressed": "#112836",
        "btn_border": "#285873",
        "btn_hover_border": "#22d3ee",
        "btn_text": "#e0f7fa",
        "primary_a": "#06b6d4",
        "primary_b": "#0284c7",
        "primary_ha": "#22d3ee",
        "primary_hb": "#38bdf8",
        "primary_pa": "#0891b2",
        "primary_pb": "#0369a1",
        "fl_a": "#0e3a47",
        "fl_b": "#124c5c",
        "fl_border": "#22d3ee",
        "fl_text": "#cffafe",
        "fl_ha": "#145061",
        "fl_hb": "#186378",
        "pop_a": "#1a2f52",
        "pop_b": "#213c69",
        "pop_border": "#60a5fa",
        "pop_text": "#dbeafe",
        "pop_ha": "#223e6b",
        "pop_hb": "#2b4e87",
        "now_a": "#102736",
        "now_b": "#0f2233",
        "now_border": "#255069",
        "hover_item": "#173445",
        "chevron": "#67e8f9",
        "slider_groove": "#1e4154",
        "scroll_handle": "#27546b",
        "scroll_hover": "#387899",
        "link": "#67e8f9",
        "link_hover": "#a5f3fc",
        "card_hover": "#153040",
        "card_hover_border": "#22d3ee",
        "pop_hover_border": "#38bdf8",
    },
    "sunset": {
        "i18n": "theme_sunset",
        "bg": "#181020",
        "card": "#241830",
        "card_border": "#422b57",
        "input_bg": "#1d1326",
        "input_border": "#4e3466",
        "text": "#fff7ed",
        "muted": "#c2a8d6",
        "disabled": "#735a87",
        "btn": "#322042",
        "btn_hover": "#422b57",
        "btn_pressed": "#281936",
        "btn_border": "#583973",
        "btn_hover_border": "#fb923c",
        "btn_text": "#ffedd5",
        "primary_a": "#f97316",
        "primary_b": "#ec4899",
        "primary_ha": "#fb923c",
        "primary_hb": "#f472b6",
        "primary_pa": "#ea580c",
        "primary_pb": "#db2777",
        "fl_a": "#361e52",
        "fl_b": "#47276b",
        "fl_border": "#c084fc",
        "fl_text": "#f3e8ff",
        "fl_ha": "#47286b",
        "fl_hb": "#5a3287",
        "pop_a": "#4d2316",
        "pop_b": "#612c1b",
        "pop_border": "#fb923c",
        "pop_text": "#ffedd5",
        "pop_ha": "#632d1c",
        "pop_hb": "#7a3822",
        "now_a": "#291a36",
        "now_b": "#331c2c",
        "now_border": "#543469",
        "hover_item": "#332142",
        "chevron": "#fdba74",
        "slider_groove": "#442c59",
        "scroll_handle": "#583a73",
        "scroll_hover": "#7a529e",
        "link": "#fdba74",
        "link_hover": "#fed7aa",
        "card_hover": "#2f203d",
        "card_hover_border": "#fb923c",
        "pop_hover_border": "#f472b6",
    },
}


def theme_tokens(theme_id: str = "default") -> dict:
    return THEMES.get((theme_id or "default").lower(), THEMES["default"])


def _ensure_theme_icons(theme_id: str, chevron_color: str) -> dict:
    """Generate crisp vector-rendered chevron & check PNGs for the active theme."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
    icon_dir = os.path.join(config.DATA_DIR, "ui_icons")
    try:
        os.makedirs(icon_dir, exist_ok=True)
    except OSError:
        icon_dir = os.path.join(tempfile.gettempdir(), "tvstreamer_ui_icons")
        os.makedirs(icon_dir, exist_ok=True)

    paths = {}

    def draw_icon(name, draw_fn):
        out = os.path.join(icon_dir, name)
        pm = QPixmap(16, 16)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        draw_fn(p)
        p.end()
        if not pm.save(out, "PNG"):
            fb = os.path.join(tempfile.gettempdir(), "tvstreamer_ui_icons")
            os.makedirs(fb, exist_ok=True)
            out = os.path.join(fb, name)
            pm.save(out, "PNG")
        paths[name] = out.replace("\\", "/")

    def chevron_down(p):
        pen = QPen(QColor(chevron_color), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(QPointF(3.5, 5.5))
        path.lineTo(QPointF(8.0, 10.5))
        path.lineTo(QPointF(12.5, 5.5))
        p.drawPath(path)

    def chevron_right(p):
        pen = QPen(QColor(chevron_color), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(QPointF(5.5, 3.5))
        path.lineTo(QPointF(10.5, 8.0))
        path.lineTo(QPointF(5.5, 12.5))
        p.drawPath(path)

    def check_white(p):
        pen = QPen(QColor("#ffffff"), 2.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(QPointF(3.2, 8.3))
        path.lineTo(QPointF(6.6, 11.6))
        path.lineTo(QPointF(12.8, 4.6))
        p.drawPath(path)

    tid = (theme_id or "default").lower()
    draw_icon(f"chevron_down_{tid}.png", chevron_down)
    draw_icon(f"chevron_right_{tid}.png", chevron_right)
    draw_icon("check_white.png", check_white)
    return {
        "down": paths[f"chevron_down_{tid}.png"],
        "right": paths[f"chevron_right_{tid}.png"],
        "check": paths["check_white.png"],
    }


def build_stylesheet(theme_id: str = "default") -> str:
    c = theme_tokens(theme_id)
    icons = _ensure_theme_icons(theme_id, c["chevron"])
    return f"""
QWidget {{
    font-family: "Segoe UI", system-ui, sans-serif;
    font-size: 10.5pt;
    color: {c['text']};
}}
QMainWindow, QDialog {{
    background: {c['bg']};
}}
QFrame#details {{
    background: {c['card']};
    border: 1px solid {c['card_border']};
    border-radius: 16px;
}}
QFrame#nowPlaying {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['now_a']}, stop:1 {c['now_b']});
    border: 1px solid {c['now_border']};
    border-radius: 18px;
}}
QTreeWidget, QListWidget {{
    background: {c['input_bg']};
    border: 1px solid {c['card_border']};
    border-radius: 16px;
    padding: 8px;
    outline: 0;
}}
QTreeView {{
    show-decoration-selected: 0;
}}
QTreeWidget::item {{
    padding: 7px 8px;
    border-radius: 10px;
    margin: 1px 0px;
}}
QTreeWidget::item:hover {{
    background: {c['hover_item']};
}}
QTreeWidget::item:selected {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['primary_a']}, stop:1 {c['primary_b']});
    color: #ffffff;
    border-radius: 10px;
}}
QTreeWidget::branch,
QTreeWidget::branch:has-siblings:!adjoins-item,
QTreeWidget::branch:has-siblings:adjoins-item,
QTreeWidget::branch:!has-children:!has-siblings:adjoins-item,
QTreeWidget::branch:selected,
QTreeWidget::branch:hover {{
    background: {c['input_bg']};
    border-image: none;
    image: none;
}}
QTreeWidget::branch:has-children:!has-siblings:closed,
QTreeWidget::branch:closed:has-children:has-siblings {{
    background: {c['input_bg']};
    border-image: none;
    image: url("{icons['right']}");
}}
QTreeWidget::branch:open:has-children:!has-siblings,
QTreeWidget::branch:open:has-children:has-siblings {{
    background: {c['input_bg']};
    border-image: none;
    image: url("{icons['down']}");
}}
QPushButton {{
    background: {c['btn']};
    border: 1px solid {c['btn_border']};
    border-radius: 9px;
    padding: 7px 14px;
    color: {c['btn_text']};
    font-weight: 500;
}}
QFrame#sidebar {{
    background: {c['card']};
    border-right: 1px solid {c['card_border']};
}}
QPushButton#navBtn {{
    background: transparent;
    border: none;
    border-radius: 9px;
    padding: 9px 12px;
    text-align: left;
    color: {c['muted']};
    font-weight: 500;
    font-size: 10pt;
}}
QPushButton#navBtn:hover {{
    background: {c['hover_item']};
    color: {c['text']};
}}
QPushButton#navBtn[active="true"] {{
    background: {c['btn']};
    color: {c['text']};
    font-weight: 600;
}}
QPushButton#filterPill {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 5px 11px;
    color: {c['muted']};
    font-weight: 500;
    font-size: 9.5pt;
}}
QPushButton#filterPill:hover {{
    background: {c['hover_item']};
    color: {c['text']};
}}
QPushButton#filterPill[active="true"] {{
    background: {c['btn']};
    border-color: {c['btn_border']};
    color: {c['text']};
    font-weight: 600;
}}
QFrame#posterCard {{
    background: {c['card']};
    border: 1px solid {c['card_border']};
    border-radius: 12px;
}}
QFrame#posterCard:hover {{
    background: {c['card_hover']};
    border-color: {c['card_hover_border']};
}}
QFrame#posterCard[selected="true"] {{
    background: {c['card_hover']};
    border: 1.5px solid {c['primary_a']};
}}
QFrame#tvPill {{
    background: {c['input_bg']};
    border: 1px solid {c['card_border']};
    border-radius: 10px;
}}
QLabel#techBadge {{
    background: {c['btn']};
    border: 1px solid {c['btn_border']};
    border-radius: 5px;
    padding: 1px 6px;
    color: {c['muted']};
    font-size: 8pt;
    font-weight: 600;
}}
QLabel#doviWarnBadge {{
    background: #3b151c;
    border: 1px solid #ef4444;
    border-radius: 6px;
    padding: 2px 8px;
    color: #fca5a5;
    font-size: 8.5pt;
    font-weight: 700;
}}
QPushButton:hover {{
    background: {c['btn_hover']};
    border-color: {c['btn_hover_border']};
}}
QPushButton:pressed {{
    background: {c['btn_pressed']};
}}
QPushButton:disabled {{
    background: {c['input_bg']};
    border-color: {c['card_border']};
    color: {c['disabled']};
}}
QPushButton#playButton {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['primary_a']}, stop:1 {c['primary_b']});
    border: none;
    color: #ffffff;
    font-size: 13pt;
    font-weight: 700;
    border-radius: 15px;
    padding: 9px 18px;
}}
QPushButton#playButton:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['primary_ha']}, stop:1 {c['primary_hb']});
}}
QPushButton#playButton:pressed {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['primary_pa']}, stop:1 {c['primary_pb']});
}}
QPushButton#playButton:disabled {{
    background: {c['btn']};
    color: {c['disabled']};
}}
QDialog QPushButton#playButton {{
    font-size: 10.5pt;
    padding: 7px 16px;
    border-radius: 12px;
}}
QPushButton#accentButton, QPushButton#flButton {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['fl_a']}, stop:1 {c['fl_b']});
    border: 1px solid {c['fl_border']};
    border-radius: 14px;
    color: {c['fl_text']};
    font-weight: 600;
    padding: 7px 15px;
}}
QPushButton#accentButton:hover, QPushButton#flButton:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['fl_ha']}, stop:1 {c['fl_hb']});
}}
QPushButton#popButton {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['pop_a']}, stop:1 {c['pop_b']});
    border: 1px solid {c['pop_border']};
    border-radius: 14px;
    color: {c['pop_text']};
    font-weight: 600;
    padding: 7px 15px;
}}
QPushButton#popButton:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['pop_ha']}, stop:1 {c['pop_hb']});
}}
QPushButton#linkToggle {{
    background: transparent;
    border: none;
    color: {c['link']};
    text-align: left;
    padding: 5px 4px;
    font-size: 9.5pt;
    font-weight: 600;
}}
QPushButton#linkToggle:hover {{
    color: {c['link_hover']};
}}
QPushButton::menu-indicator {{
    image: none;
    width: 0px;
}}
QToolButton {{
    background: {c['btn']};
    border: 1px solid {c['btn_border']};
    border-radius: 12px;
    padding: 6px 11px;
    color: {c['btn_text']};
}}
QToolButton:hover {{
    background: {c['btn_hover']};
    border-color: {c['btn_hover_border']};
}}
QToolButton:checked {{
    background: #572434;
    border-color: #f43f5e;
    color: #ffffff;
}}
QComboBox, QLineEdit {{
    background: {c['input_bg']};
    border: 1px solid {c['input_border']};
    border-radius: 12px;
    padding: 7px 12px;
    color: {c['text']};
}}
QComboBox:hover, QLineEdit:hover {{
    border-color: {c['btn_hover_border']};
}}
QComboBox:focus, QLineEdit:focus {{
    border: 1px solid {c['primary_a']};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox::down-arrow {{
    image: url("{icons['down']}");
    width: 13px;
    height: 13px;
    margin-right: 6px;
}}
QComboBox QAbstractItemView {{
    background: {c['card']};
    border: 1px solid {c['btn_border']};
    border-radius: 12px;
    padding: 4px;
    selection-background-color: {c['primary_a']};
    selection-color: #ffffff;
    outline: 0;
}}
QMenu {{
    background: {c['card']};
    border: 1px solid {c['btn_border']};
    border-radius: 12px;
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 18px;
    border-radius: 8px;
}}
QMenu::item:selected {{
    background: {c['primary_a']};
    color: #ffffff;
}}
QCheckBox {{
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border-radius: 6px;
    border: 1px solid {c['btn_border']};
    background: {c['input_bg']};
}}
QCheckBox::indicator:checked {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {c['primary_a']}, stop:1 {c['primary_b']});
    border-color: {c['primary_a']};
    image: url("{icons['check']}");
}}
QSlider::groove:horizontal {{
    height: 8px;
    background: {c['slider_groove']};
    border-radius: 4px;
}}
QSlider::sub-page:horizontal {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['primary_a']}, stop:1 {c['primary_b']});
    border-radius: 4px;
}}
QSlider::handle:horizontal {{
    background: #ffffff;
    border: 2px solid {c['primary_a']};
    width: 16px;
    height: 16px;
    margin: -6px 0;
    border-radius: 10px;
}}
QSlider::handle:horizontal:hover {{
    border-color: {c['primary_hb']};
}}
QProgressBar {{
    border: 1px solid {c['btn_border']};
    border-radius: 10px;
    text-align: center;
    background: {c['input_bg']};
    color: {c['text']};
    font-weight: 600;
}}
QProgressBar::chunk {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['primary_a']}, stop:1 {c['primary_b']});
    border-radius: 9px;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 4px 2px;
}}
QScrollBar::handle:vertical {{
    background: {c['scroll_handle']};
    min-height: 28px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical:hover {{
    background: {c['scroll_hover']};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px 4px;
}}
QScrollBar::handle:horizontal {{
    background: {c['scroll_handle']};
    min-width: 28px;
    border-radius: 4px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {c['scroll_hover']};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0px;
}}
QSplitter::handle {{
    background: transparent;
    width: 16px;
}}
"""


def apply_theme(app, theme_id: str = "default"):
    """Apply the selected theme palette & stylesheet live to QApplication."""
    from PySide6.QtGui import QColor, QPalette
    c = theme_tokens(theme_id)
    pal = QPalette()
    for role, color in {
        QPalette.Window: c["bg"],
        QPalette.WindowText: c["text"],
        QPalette.Base: c["input_bg"],
        QPalette.AlternateBase: c["card"],
        QPalette.Text: c["text"],
        QPalette.Button: c["btn"],
        QPalette.ButtonText: c["btn_text"],
        QPalette.Highlight: c["primary_a"],
        QPalette.HighlightedText: "#ffffff",
        QPalette.ToolTipBase: c["card"],
        QPalette.ToolTipText: c["text"],
        QPalette.PlaceholderText: c["muted"],
    }.items():
        pal.setColor(role, QColor(color))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(c["disabled"]))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(c["disabled"]))
    app.setPalette(pal)
    app.setStyleSheet(build_stylesheet(theme_id))
