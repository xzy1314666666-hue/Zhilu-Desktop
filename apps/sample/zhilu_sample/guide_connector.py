"""说明卡到目标框的细线连接；只绘制，不接收输入、不获取画面。"""
import math
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QWidget


def connector_path(card, target):
    """端点均在框外，卡片与目标重叠时不画穿过正文的线。"""
    card, target = QRectF(card), QRectF(target)
    if card.isEmpty() or target.isEmpty() or card.intersects(target):
        return None
    def clamp(value, low, high):
        return max(low, min(value, high)) if low <= high else (low + high) / 2
    cy = clamp(target.center().y(), card.top()+18, card.bottom()-18)
    cx = clamp(target.center().x(), card.left()+18, card.right()-18)
    gaps = {'right':card.left()-target.right(),'left':target.left()-card.right(),
            'below':card.top()-target.bottom(),'above':target.top()-card.bottom()}
    side = max(gaps,key=gaps.get)
    if gaps[side] < 22:
        return None  # 两框贴近时留白不足，不让箭头回折或挤进正文。
    if side == 'right':
        start = QPointF(card.left()-3, cy)
        end = QPointF(target.right()+7, clamp(cy,target.top()+3,target.bottom()-3))
        outward = QPointF(-1,0)
    elif side == 'left':
        start = QPointF(card.right()+3, cy)
        end = QPointF(target.left()-7, clamp(cy,target.top()+3,target.bottom()-3))
        outward = QPointF(1,0)
    elif side == 'below':
        start = QPointF(cx,card.top()-3)
        end = QPointF(clamp(cx,target.left()+3,target.right()-3),target.bottom()+7)
        outward = QPointF(0,-1)
    else:
        start = QPointF(cx,card.bottom()+3)
        end = QPointF(clamp(cx,target.left()+3,target.right()-3),target.top()-7)
        outward = QPointF(0,1)
    distance = math.hypot(end.x()-start.x(),end.y()-start.y())
    if distance < 12:
        return None
    axial = abs(end.x()-start.x()) if outward.x() else abs(end.y()-start.y())
    bend = min(52, distance*.35, axial*.45)
    control1 = start + outward*bend
    control2 = end - outward*bend
    path = QPainterPath(start)
    path.cubicTo(control1,control2,end)
    direction = end-control2
    length = math.hypot(direction.x(),direction.y())
    unit = direction / max(length,.01)
    normal = QPointF(-unit.y(),unit.x())
    head = QPainterPath(end-unit*5+normal*3)
    head.lineTo(end)
    head.lineTo(end-unit*5-normal*3)
    return path, head, start


def paint_connector(painter, card, target):
    geometry = connector_path(card,target)
    if geometry is None:
        return
    path, head, start = geometry
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for width, color in ((4,QColor(132,194,220,24)),(1.6,QColor(91,150,176,235))):
        painter.setPen(QPen(color,width,Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(path)
        painter.drawPath(head)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(190,225,240,200))
    painter.drawEllipse(start,1.8,1.8)
    painter.restore()


class GuideConnector(QWidget):
    def __init__(self):
        super().__init__(None,Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._card, self._target = QRectF(), QRectF()
        self._markers = []

    def follow(self, card, target, extra_targets=()):
        if connector_path(card,target) is None and not extra_targets:
            self.hide()
            return
        bounds = QRectF(card).united(QRectF(target)).adjusted(-10,-10,10,10).toAlignedRect()
        for extra in extra_targets:
            bounds = bounds.united(QRectF(extra).adjusted(-14,-14,14,14).toAlignedRect())
        self.setGeometry(bounds)
        origin = QPointF(bounds.topLeft())
        self._card = QRectF(card).translated(-origin)
        self._target = QRectF(target).translated(-origin)
        self._markers = [QRectF(target).translated(-origin)] + [QRectF(extra).translated(-origin) for extra in extra_targets] if extra_targets else []
        self.show()
        self.update()

    def paintEvent(self,event):
        painter = QPainter(self)
        paint_connector(painter,self._card,self._target)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for number, target in enumerate(self._markers, 1):
            if self._card.intersects(target):
                continue
            painter.setPen(QPen(QColor(130,189,209,210), 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if number > 1:
                painter.drawRoundedRect(target, 5, 5)
            badge = QRectF(target.left()-8, target.top()-8, 19, 19)
            painter.setBrush(QColor(42,62,77,240))
            painter.drawEllipse(badge)
            painter.setPen(QColor(212,236,244))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(number))
