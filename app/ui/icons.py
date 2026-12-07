"""Crisp Lucide-style monochrome vector icons drawn with QPainter (zero QtSvg dependency)."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

_CACHE: dict[tuple[str, str, int], QIcon] = {}


def icon(name: str, color: str = "#e4e7ec", size: int = 18) -> QIcon:
    """Return a cached crisp vector QIcon tinted to `color`."""
    key = (name, color, size)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    pm = pixmap(name, color=color, size=size)
    ic = QIcon(pm)
    _CACHE[key] = ic
    return ic


def pixmap(name: str, color: str = "#e4e7ec", size: int = 18) -> QPixmap:
    """Render a 2x-supersampled crisp monochrome vector QPixmap."""
    scale = 2
    s = size * scale
    pm = QPixmap(s, s)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(s / 24.0, s / 24.0)

    c = QColor(color)
    pen = QPen(c, 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if name == "play":
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawPolygon(QPolygonF([QPointF(7, 5), QPointF(19, 12), QPointF(7, 19)]))
    elif name == "pause":
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(6, 5, 4.2, 14), 1.2, 1.2)
        p.drawRoundedRect(QRectF(13.8, 5, 4.2, 14), 1.2, 1.2)
    elif name == "stop":
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(6, 6, 12, 12), 2.0, 2.0)
    elif name == "skip_back":
        p.drawArc(QRectF(4.5, 4.5, 15, 15), 90 * 16, -270 * 16)
        p.drawPolyline(QPolygonF([QPointF(9, 4.5), QPointF(12, 2), QPointF(12, 7)]))
    elif name == "skip_fwd":
        p.drawArc(QRectF(4.5, 4.5, 15, 15), 90 * 16, 270 * 16)
        p.drawPolyline(QPolygonF([QPointF(15, 4.5), QPointF(12, 2), QPointF(12, 7)]))
    elif name == "volume":
        p.drawPolygon(QPolygonF([
            QPointF(4, 9.5), QPointF(8, 9.5), QPointF(13, 5.5),
            QPointF(13, 18.5), QPointF(8, 14.5), QPointF(4, 14.5),
        ]))
        p.drawArc(QRectF(14.5, 8.5, 4.5, 7), -55 * 16, 110 * 16)
        p.drawArc(QRectF(16, 6, 6, 12), -55 * 16, 110 * 16)
    elif name == "mute":
        p.drawPolygon(QPolygonF([
            QPointF(4, 9.5), QPointF(8, 9.5), QPointF(13, 5.5),
            QPointF(13, 18.5), QPointF(8, 14.5), QPointF(4, 14.5),
        ]))
        p.drawLine(QPointF(16.5, 9), QPointF(21.5, 15))
        p.drawLine(QPointF(21.5, 9), QPointF(16.5, 15))
    elif name == "library":
        p.drawRoundedRect(QRectF(3, 4, 18, 16), 2.5, 2.5)
        p.drawLine(QPointF(7.5, 4), QPointF(7.5, 20))
        p.drawLine(QPointF(16.5, 4), QPointF(16.5, 20))
        p.drawLine(QPointF(3, 12), QPointF(21, 12))
    elif name == "popular":
        path = QPainterPath()
        path.moveTo(12, 3)
        path.cubicTo(16, 7.5, 18.5, 10.5, 18.5, 14.2)
        path.cubicTo(18.5, 18.2, 15.6, 21, 12, 21)
        path.cubicTo(8.4, 21, 5.5, 18.2, 5.5, 14.2)
        path.cubicTo(5.5, 11.4, 7.2, 9.0, 9.0, 7.2)
        path.cubicTo(9.0, 9.5, 10.2, 10.6, 11.2, 10.6)
        path.cubicTo(11.8, 8.2, 11.2, 5.5, 12, 3)
        p.drawPath(path)
    elif name == "search":
        p.drawEllipse(QRectF(4, 4, 12, 12))
        p.drawLine(QPointF(14.5, 14.5), QPointF(20, 20))
    elif name == "history":
        p.drawEllipse(QRectF(4, 4, 16, 16))
        p.drawPolyline(QPolygonF([QPointF(12, 7.5), QPointF(12, 12.2), QPointF(15.5, 14)]))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(3, 7)
        path.lineTo(3, 18)
        path.quadTo(3, 19.5, 4.5, 19.5)
        path.lineTo(19.5, 19.5)
        path.quadTo(21, 19.5, 21, 18)
        path.lineTo(21, 9)
        path.quadTo(21, 7.5, 19.5, 7.5)
        path.lineTo(11.5, 7.5)
        path.lineTo(9.5, 5.5)
        path.lineTo(4.5, 5.5)
        path.quadTo(3, 5.5, 3, 7)
        p.drawPath(path)
    elif name == "settings":
        p.drawEllipse(QRectF(8.5, 8.5, 7, 7))
        for ang in range(0, 360, 45):
            import math
            rad = math.radians(ang)
            p.drawLine(
                QPointF(12 + 7.2 * math.cos(rad), 12 + 7.2 * math.sin(rad)),
                QPointF(12 + 9.6 * math.cos(rad), 12 + 9.6 * math.sin(rad)),
            )
    elif name == "tv":
        p.drawRoundedRect(QRectF(3, 5, 18, 12), 2.2, 2.2)
        p.drawLine(QPointF(8, 20), QPointF(16, 20))
        p.drawLine(QPointF(12, 17), QPointF(12, 20))
    elif name == "monitor_off":
        p.drawRoundedRect(QRectF(3, 5, 18, 12), 2.2, 2.2)
        p.drawLine(QPointF(8, 20), QPointF(16, 20))
        p.drawLine(QPointF(12, 17), QPointF(12, 20))
        p.drawLine(QPointF(4, 3.5), QPointF(20, 18.5))
    elif name == "qr":
        p.drawRoundedRect(QRectF(4, 4, 6, 6), 1, 1)
        p.drawRoundedRect(QRectF(14, 4, 6, 6), 1, 1)
        p.drawRoundedRect(QRectF(4, 14, 6, 6), 1, 1)
        p.drawRect(QRectF(14, 14, 2.5, 2.5))
        p.drawRect(QRectF(18, 18, 2, 2))
        p.drawRect(QRectF(18, 14, 2, 1.8))
    elif name == "refresh":
        p.drawArc(QRectF(4.5, 4.5, 15, 15), 35 * 16, 290 * 16)
        p.drawPolyline(QPolygonF([QPointF(17.5, 4), QPointF(19.5, 8), QPointF(15, 8.5)]))
    elif name == "grid":
        p.drawRoundedRect(QRectF(4, 4, 6.5, 6.5), 1.4, 1.4)
        p.drawRoundedRect(QRectF(13.5, 4, 6.5, 6.5), 1.4, 1.4)
        p.drawRoundedRect(QRectF(4, 13.5, 6.5, 6.5), 1.4, 1.4)
        p.drawRoundedRect(QRectF(13.5, 13.5, 6.5, 6.5), 1.4, 1.4)
    elif name == "list":
        for y in (6.5, 12, 17.5):
            p.drawLine(QPointF(8, y), QPointF(20, y))
            p.drawPoint(QPointF(4.5, y))
    elif name == "globe":
        p.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        p.drawEllipse(QRectF(8, 3.5, 8, 17))
        p.drawLine(QPointF(3.5, 12), QPointF(20.5, 12))
    elif name == "back":
        p.drawLine(QPointF(19, 12), QPointF(5, 12))
        p.drawPolyline(QPolygonF([QPointF(11, 6), QPointF(5, 12), QPointF(11, 18)]))
    elif name == "check":
        p.drawPolyline(QPolygonF([QPointF(5, 12.5), QPointF(10, 17.5), QPointF(19, 7)]))
    elif name == "plus":
        p.drawLine(QPointF(12, 5), QPointF(12, 19))
        p.drawLine(QPointF(5, 12), QPointF(19, 12))
    elif name == "download":
        p.drawLine(QPointF(12, 4), QPointF(12, 15))
        p.drawPolyline(QPolygonF([QPointF(7.5, 11), QPointF(12, 15.5), QPointF(16.5, 11)]))
        p.drawLine(QPointF(5, 19.5), QPointF(19, 19.5))
    elif name == "bell":
        path = QPainterPath()
        path.moveTo(18, 16)
        path.lineTo(18, 10)
        path.cubicTo(18, 6.5, 15.3, 4, 12, 4)
        path.cubicTo(8.7, 4, 6, 6.5, 6, 10)
        path.lineTo(6, 16)
        path.lineTo(4, 18)
        path.lineTo(20, 18)
        path.closeSubpath()
        p.drawPath(path)
        p.drawArc(QRectF(9.5, 18.5, 5, 3), 180 * 16, 180 * 16)
    elif name == "bookmark":
        path = QPainterPath()
        path.moveTo(6.5, 4.5)
        path.lineTo(17.5, 4.5)
        path.lineTo(17.5, 20)
        path.lineTo(12, 16)
        path.lineTo(6.5, 20)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "power":
        p.drawLine(QPointF(12, 3.5), QPointF(12, 11.5))
        p.drawArc(QRectF(5, 5.5, 14, 14), 130 * 16, 280 * 16)
    elif name == "monitor":
        p.drawRoundedRect(QRectF(3.5, 4.5, 17, 11.5), 2, 2)
        p.drawLine(QPointF(9, 19.5), QPointF(15, 19.5))
        p.drawLine(QPointF(12, 16), QPointF(12, 19.5))

    p.end()
    pm.setDevicePixelRatio(scale)
    return pm
