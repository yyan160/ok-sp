"""打轴编辑和只读预览共用的格子和合轴连线。"""
from src.axis_overlay import paint_link, paint_tile

TILE, GAP = 74, 8
EDGE = 14  # 换行时给两端的半截连线留位置


def columns(width, edge):
    return max(1, (width-edge*2+GAP)//(TILE+GAP))


def cell(i, count, edge):
    from PySide6.QtCore import QRectF
    return QRectF(edge+i % count*(TILE+GAP), i//count*(TILE+GAP), TILE, TILE)


def draw(painter, box, step, slot, team, *, selected=False, hover=False, wrong=False):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPen
    rect = box.adjusted(3, 3, -3, -3)
    paint_tile(painter, rect, step, slot, team, now=selected, wrong=wrong, solid=True)
    if hover:
        painter.setPen(QPen(QColor(255, 255, 255, 120), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 10, 10)


def link(painter, last, here, index, faint=1.):
    """连上前一格。换行或循环回到第一格时，两头各画半截。"""
    from ok.ui.qt.kit import theme
    last, here = last.adjusted(3, 3, -3, -3), here.adjusted(3, 3, -3, -3)
    color = theme.color('accent')
    if index and last.top() == here.top():
        paint_link(painter, last, here, faint, color)
        return
    paint_link(painter, here.translated(-TILE-GAP, 0), here, faint, color)
    paint_link(painter, last, last.translated(TILE+GAP, 0), faint, color)
