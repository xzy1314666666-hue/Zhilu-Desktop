"""屏幕交互的穿透绘制层和免聚焦小卡。"""
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QToolButton, QVBoxLayout, QWidget

from .inline_guide import place_card

FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
INK = QColor('#8cdeed')
GESTURE_LABELS = {
    'click': '左键点一下', 'right': '右键点一下', 'drag': '按住拖动', 'slider': '拖动滑块',
    'double_click': '左键双击', 'hold': '按住别动', 'type': '点这里输入', 'hover': '鼠标停在这里',
}
WHEEL_LABELS = {'up': '向上滚动 ↑', 'down': '向下滚动 ↓', 'left': '向左滚动 ←', 'right': '向右滚动 →'}
WHEEL_OFFSETS = {'up': (0, -1), 'down': (0, 1), 'left': (-1, 0), 'right': (1, 0)}
DEMO_TIMELINES = {
    'click': ((.28, 'ready', '左键点一下'), (.58, 'moving', '左键按下'), (2, 'ready', '左键松开')),
    'right': ((.28, 'ready', '右键点一下'), (.58, 'moving', '右键按下'), (2, 'ready', '右键松开')),
    'double_click': ((.28, 'ready', '左键快速点两下'), (.52, 'moving', '左键第 1 下'),
                     (.64, 'ready', '第一下松手'), (.88, 'moving', '左键第 2 下'), (2, 'ready', '第二下松手')),
    'type': ((.28, 'ready', '点输入框'), (.58, 'moving', '左键点击输入框'), (2, 'typing', '在原软件输入')),
}
CARD_STYLE = """
QFrame#screenCard {
    background: #263544; border: 1px solid #658a9d; border-radius: 10px;
}
QLabel, QToolButton { color: #e5eff7; font: 14px "Microsoft YaHei UI"; }
QToolButton { background: #354b5d; border: 1px solid #5a7d90; border-radius: 5px; padding: 4px 8px; }
QToolButton:hover { background: #446476; }
"""


class ScreenCard(QFrame):
    dismissed = pyqtSignal()
    peek_pressed = pyqtSignal()
    peek_released = pyqtSignal()
    verify_clicked = pyqtSignal()
    practice_next = pyqtSignal()
    practice_finished = pyqtSignal()
    replay_checked = pyqtSignal()
    action_help_clicked = pyqtSignal()

    def __init__(self):
        super().__init__(None, FLAGS)
        self.setObjectName('screenCard')
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(CARD_STYLE)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.message.setFixedWidth(300)
        self.message.setCursor(Qt.CursorShape.SizeAllCursor)
        self.message.setToolTip('拖动提示卡')
        self.message.installEventFilter(self)
        self.card_screen = QRect()
        self.drag_offset = None
        self.user_position = None
        self.peek = QToolButton()
        self.peek.setText('按住看刚才')
        self.peek.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.peek.pressed.connect(self.peek_pressed.emit)
        self.peek.released.connect(self.peek_released.emit)
        self.verify = QToolButton()
        self.verify.setText('亲手验证')
        self.verify.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.verify.clicked.connect(self.verify_clicked.emit)
        self.next_step = QToolButton()
        self.next_step.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.next_step.clicked.connect(self.practice_next.emit)
        self.action_help = QToolButton()
        self.action_help.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.action_help.clicked.connect(self.action_help_clicked.emit)
        self.finish_step = QToolButton()
        self.finish_step.setText('结束练习并写笔记')
        self.finish_step.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.finish_step.clicked.connect(self.practice_finished.emit)
        self.check_replay = QToolButton()
        self.check_replay.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.check_replay.clicked.connect(self.replay_checked.emit)
        self.close_button = QToolButton()
        self.close_button.setText('×')
        self.close_button.setAccessibleName('关闭提示或取消当前手势')
        self.close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button.clicked.connect(self.dismissed.emit)
        body = QVBoxLayout()
        body.addWidget(self.message)
        self.details = QWidget()
        details = QVBoxLayout(self.details)
        details.setContentsMargins(0, 0, 0, 0)
        self.reason = QLabel(wordWrap=True)
        self.reason.setTextFormat(Qt.TextFormat.PlainText)
        self.reason.setFixedWidth(self.message.width() - 18)
        details.addWidget(self.reason)
        self.examples = []
        for _ in range(2):
            title, picture = QLabel(), QLabel()
            title.setTextFormat(Qt.TextFormat.PlainText)
            details.addWidget(title)
            details.addWidget(picture, alignment=Qt.AlignmentFlag.AlignLeft)
            self.examples.append((title, picture))
        self.detail_scroll = QScrollArea()
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setFixedWidth(self.message.width())
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.detail_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.viewport().setAutoFillBackground(False)
        self.detail_scroll.setWidget(self.details)
        self.details.setAutoFillBackground(False)
        body.addWidget(self.detail_scroll)
        body.addWidget(self.peek, alignment=Qt.AlignmentFlag.AlignLeft)
        body.addWidget(self.verify, alignment=Qt.AlignmentFlag.AlignLeft)
        actions = QHBoxLayout()
        actions.addWidget(self.check_replay)
        actions.addWidget(self.next_step)
        actions.addWidget(self.action_help)
        actions.addStretch()
        body.addLayout(actions)
        body.addWidget(self.finish_step, alignment=Qt.AlignmentFlag.AlignLeft)
        layout = QHBoxLayout(self)
        layout.addLayout(body)
        layout.addWidget(self.close_button, alignment=Qt.AlignmentFlag.AlignTop)

    def present(self, message, screen, *, peek=False, verify=False, target=None, avoid=(), stationary=False,
                practice_action='', finish_practice=False, replay_check='', replay_save=False,
                action_help='', reason='', examples=()):
        self.card_screen = screen
        self.message.setText(message)
        self.peek.setVisible(peek)
        self.verify.setVisible(verify)
        self.next_step.setText(practice_action)
        self.next_step.setVisible(bool(practice_action))
        self.action_help.setText(action_help)
        self.action_help.setVisible(bool(action_help))
        self.reason.setText(reason)
        self.reason.setVisible(bool(reason))
        self.set_examples(examples)
        self.check_replay.setText(replay_check)
        self.check_replay.setVisible(bool(replay_check))
        self.finish_step.setText('保存复练结果' if replay_save else '结束练习并写笔记')
        self.finish_step.setVisible(finish_practice or replay_save)
        self.detail_scroll.hide()
        if reason or examples:
            remaining = max(30, screen.height() - self.sizeHint().height() - 26)
            self.detail_scroll.setFixedHeight(min(remaining, self.details.sizeHint().height()))
            self.detail_scroll.verticalScrollBar().setValue(0)
            self.detail_scroll.show()
        self.setFixedSize(self.sizeHint())
        margin = 15
        anchor = target
        if target is not None and not isinstance(target, QRect):
            anchor = QRect(target.x() - 9, target.y() - 9, 19, 19)
        if stationary or self.user_position is not None:
            position = self.fit_position(self.user_position if self.user_position is not None else self.pos())
            proposed = QRect(position, self.size())
            if anchor is None or not any(proposed.intersects(obstacle) for obstacle in (anchor, *avoid)):
                self.move(position)
                self.show()
                return
        if anchor is None:
            left, right = screen.left()+margin, screen.right()-self.width()-margin
            top, bottom = screen.top()+margin, screen.bottom()-self.height()-margin
            corners = (QPoint(right, top), QPoint(right, bottom), QPoint(left, top), QPoint(left, bottom))
            def overlap(point):
                card = QRect(point, self.size())
                hits = (card.intersected(obstacle) for obstacle in avoid)
                return sum(hit.width() * hit.height() for hit in hits if not hit.isEmpty())
            positions = (self.fit_position(point) for point in corners)
            self.move(min(positions, key=overlap))
        else:
            self.move(place_card(anchor, self.size(), screen, avoid).topLeft())
        self.show()

    def set_examples(self, examples):
        for index, (title, picture) in enumerate(self.examples):
            shown = index < len(examples)
            if shown:
                caption, image = examples[index]
                title.setText(caption)
                picture.setAccessibleName(caption)
                picture.setPixmap(QPixmap.fromImage(image).scaled(
                    QSize(self.message.width() - 18, 90), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
            else:
                picture.clear()
            title.setVisible(shown)
            picture.setVisible(shown)

    def fit_position(self, position):
        screen = self.card_screen
        return QPoint(max(screen.left(), min(position.x(), screen.right() - self.width() + 1)),
                      max(screen.top(), min(position.y(), screen.bottom() - self.height() + 1)))

    def eventFilter(self, watched, event):
        if watched is self.message:
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.drag_offset = event.globalPosition().toPoint() - self.pos()
                return True
            if kind == QEvent.Type.MouseMove and self.drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
                self.user_position = self.fit_position(event.globalPosition().toPoint() - self.drag_offset)
                self.move(self.user_position)
                return True
            if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                self.drag_offset = None
                return True
        return super().eventFilter(watched, event)

    def hideEvent(self, event):
        self.drag_offset = None
        self.set_examples(())
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor('#658a9d'), 1))
        painter.setBrush(QColor('#263544'))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 10, 10)


class ReferenceCard(QFrame):
    dismissed = pyqtSignal()

    def __init__(self):
        super().__init__(None, FLAGS)
        self.setObjectName('screenCard')
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setStyleSheet(CARD_STYLE)
        self.source = QLabel()
        self.source.setTextFormat(Qt.TextFormat.PlainText)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setFixedSize(190, 72)
        self.source.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.preview.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.close_button = QToolButton()
        self.close_button.setText('×')
        self.close_button.setAccessibleName('清除刚才指的内容')
        self.close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button.clicked.connect(self.dismissed.emit)
        row = QHBoxLayout()
        row.addWidget(self.source, 1)
        row.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addLayout(row)
        layout.addWidget(self.preview)
        self.setToolTip('拖到另一个窗口里要问的对象上')
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def drag_hit(self, point):
        return (self.isVisible() and self.geometry().contains(point)
                and not self.close_button.rect().contains(self.close_button.mapFromGlobal(point)))

    def present(self, image, title, screen):
        self.source.setText('刚才 · ' + title[:15])
        self.preview.setPixmap(QPixmap.fromImage(image).scaled(
            self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.adjustSize()
        self.move(screen.right() - self.width() - 15, screen.top() + 88)
        self.show()

class ScreenDrawing(QWidget):
    def __init__(self):
        super().__init__(None, FLAGS | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFont(QFont('Microsoft YaHei UI'))
        self.kind = ''
        self.points = None
        self.patch = None
        self.progress = 0.0

    def draw(self, screen, kind, points, *, patch=None):
        bounds = QRect(patch[0]) if patch else QRect()
        for point in points or ():
            bounds = bounds.united(QRect(point, point))
        bounds = bounds.adjusted(-18, -38, 60, 38).intersected(screen)
        if bounds.isEmpty():
            self.erase()
            return
        self.kind, self.points, self.patch = kind, points, patch
        if self.geometry() != bounds:
            self.setGeometry(bounds)
        if not self.isVisible():
            self.show()
        self.update()

    def erase(self):
        self.kind, self.points, self.patch = '', None, None
        self.hide()

    def draw_practice(self, screen, source, target, plan, phase, cursor, progress, *, cue=''):
        moving = phase == 'moving'
        inside = moving and cursor is not None and target.contains(cursor)
        label = cue or GESTURE_LABELS.get(plan.kind)
        if not cue and plan.kind == 'wheel':
            label = WHEEL_LABELS[plan.direction]
        elif not cue and plan.kind == 'chord':
            label = '按住 ' + plan.modifier + ' 再单击'
        elif not cue and phase == 'typing':
            label = '在原软件输入'
        dragging = plan.kind in ('drag', 'slider')
        tags = []
        if not (moving and dragging):
            rect = self._practice_tag_rect(screen, source, label, avoid=(target,))
            if rect is not None:
                if phase == 'scrolling':
                    dx, dy = WHEEL_OFFSETS[plan.direction]
                    distance = round(12 * progress * (1-progress))
                    shifted = rect.translated(dx * distance, dy * distance)
                    if screen.contains(shifted) and not shifted.intersects(source) and not shifted.intersects(target):
                        rect = shifted
                tags.append((rect, label))
        bounds = source.united(target)
        if dragging:
            label = '现在松手' if inside else '拖到这里'
            rect = self._practice_tag_rect(screen, target, label, below=True,
                                           avoid=(source, *(item[0] for item in tags)))
            if rect is not None:
                tags.append((rect, label))
        for rect, _ in tags:
            bounds = bounds.united(rect)
        self.practice = source, target, plan, moving, inside, cursor, tags
        self.progress = progress
        # 仅给动作涉及的区域分配透明表面。
        self.draw(screen, 'practice', None, patch=(bounds, None))

    def draw_action_demo(self, screen, source, target, plan, elapsed, *, animate):
        kind = plan.kind
        if kind in ('drag', 'slider'):
            self.progress = min(1.0, max(0.0, (elapsed - .24) / 1.2)) if animate else .52
            self.draw(screen, 'demo', (source.center(), target.center()))
            return
        phase, progress, cue = 'ready', 1.0, ''
        if not animate:
            if kind == 'shortcut':
                cue = ' + '.join(plan.keys)
            elif kind == 'hold':
                cue = f'按住 {plan.hold_ms / 1000:g} 秒再松手'
        elif kind in ('hold', 'hover'):
            seconds = plan.hold_ms / 1000 if kind == 'hold' else .3
            progress = min(1.0, max(0.0, (elapsed - .24) / seconds))
            phase = 'moving' if .24 <= elapsed < .24 + seconds else 'ready'
            if kind == 'hold':
                cue = '按住别动' if elapsed < .24 else ('继续按住' if progress < 1 else '现在松手')
            else:
                cue = '悬停，等子菜单展开'
        elif kind == 'wheel':
            phase = 'scrolling'
            progress = min(1.0, max(0.0, (elapsed - .24) / .6))
        elif kind in ('chord', 'shortcut'):
            keys = (plan.modifier, '左键') if kind == 'chord' else plan.keys
            held = ' + '.join(keys[:-1])
            if held and elapsed < .45:
                cue = '先按住 ' + held
            elif elapsed < 1.23:
                cue = (held + ' + ' if held else '') + keys[-1]
                phase = 'moving'
            else:
                cue = '松开 ' + ('按键' if held else keys[-1])
        elif kind in DEMO_TIMELINES:
            steps = DEMO_TIMELINES[kind]
            _, phase, cue = next((step for step in steps if elapsed < step[0]), steps[-1])
        self.draw_practice(screen, source, target, plan, phase, None, progress, cue=cue)

    def _practice_tag_rect(self, screen, rect, text, *, below=False, avoid=()):
        font = self.font()
        font.setPixelSize(14)
        width = QFontMetrics(font).horizontalAdvance(text) + 12
        safe = screen.adjusted(4, 4, -4, -4)
        if width > safe.width() or safe.height() < 23:
            return None
        top = rect.top() - 30
        bottom = rect.bottom() + 6
        x = max(safe.left(), min(rect.left(), safe.right() - width + 1))
        obstacles = (rect, *avoid)
        for y in (bottom, top) if below else (top, bottom):
            tag = QRect(x, y, width, 23)
            if safe.contains(tag) and not any(tag.intersects(obstacle) for obstacle in obstacles):
                return tag
        tag = place_card(rect, QSize(width, 23), screen, avoid)
        if tag.size() == QSize(width, 23) and not any(tag.intersects(obstacle) for obstacle in obstacles):
            return tag
        return None

    def paintEvent(self, event):
        if not self.kind:
            return
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(-self.x(), -self.y())
        painter.setPen(QPen(INK, 2))
        if self.kind == 'practice':
            self._paint_practice(painter)
            return
        if self.kind == 'rewind':
            rect, before = self.patch
            painter.setOpacity(.88)
            painter.drawImage(QRectF(rect), before)
            painter.setOpacity(1)
            painter.setPen(QPen(INK, 2, Qt.PenStyle.DashLine))
            painter.drawRect(rect)
            self._tag(painter, QPointF(rect.left() + 4, rect.top() + 20), '刚才')
            if self.points:
                painter.drawEllipse(QPointF(self.points[0]), 10, 10)
            return
        a, b = (QPointF(p) for p in self.points)
        if self.kind == 'pin':
            rect = QRectF(a, b).normalized()
            painter.setPen(QPen(INK, 2, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(112, 195, 218, 30))
            painter.drawRect(rect) if not rect.isEmpty() else painter.drawEllipse(a, 8, 8)
            return
        if self.kind != 'points':
            painter.setPen(QPen(INK, 2, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(a, b)
        painter.setPen(QPen(INK, 2))
        painter.setBrush(QColor('#2a3847'))
        painter.drawEllipse(a, 5, 5)
        painter.drawEllipse(b, 5, 5)
        if self.kind == 'demo':
            pointer = a + (b - a) * self.progress
            shape = QPainterPath(pointer)
            shape.lineTo(pointer + QPointF(0, 17))
            shape.lineTo(pointer + QPointF(5, 13))
            shape.lineTo(pointer + QPointF(10, 21))
            shape.lineTo(pointer + QPointF(13, 19))
            shape.lineTo(pointer + QPointF(8, 11))
            shape.lineTo(pointer + QPointF(16, 11))
            shape.closeSubpath()
            painter.setBrush(INK)
            painter.drawPath(shape)
            self._tag(painter, a + QPointF(7, -12), '按住')
            self._tag(painter, b + QPointF(7, 25), '放开')
        else:
            self._tag(painter, a + QPointF(5, -12), 'A')
            self._tag(painter, b + QPointF(5, 22), 'B')

    def _paint_practice(self, painter):
        source, target, plan, moving, inside, cursor, tags = self.practice
        a = QPointF(source.center())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(source), 5, 5)
        if plan.kind in ('drag', 'slider'):
            painter.setPen(QPen(INK, 3 if inside else 2,
                               Qt.PenStyle.SolidLine if inside else Qt.PenStyle.DashLine))
            painter.drawRoundedRect(QRectF(target), 5, 5)
            if moving and cursor is not None and source.united(target).adjusted(-12, -12, 12, 12).contains(cursor):
                painter.setPen(QPen(INK, 2, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(a, QPointF(cursor))
                painter.setPen(QPen(INK, 2))
                painter.drawEllipse(QPointF(cursor), 7, 7)
        elif plan.kind in ('hold', 'hover') and moving:
            ring = QRectF(source).adjusted(-5, -5, 5, 5)
            # 长按进度放在框外，控件内部留给用户看实际变化。
            if self.progress >= 1:
                painter.setPen(QPen(INK, 3))
                painter.drawRoundedRect(ring, 8, 8)
            else:
                length = ring.width() * self.progress
                painter.setPen(QPen(INK, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(ring.topLeft(), ring.topLeft() + QPointF(length, 0))
        elif plan.kind not in ('wheel', 'shortcut', 'type', 'hover'):
            painter.setPen(QPen(INK, 3 if moving else 2))
            radius = 7 if moving else 4 + self.progress * 7
            painter.drawEllipse(a, radius, radius)
        for rect, text in tags:
            self._tag(painter, QPointF(rect.x(), rect.y() + 18), text)

    @staticmethod
    def _tag(painter, point, text):
        painter.save()
        font = painter.font()
        font.setPixelSize(14)
        painter.setFont(font)
        box = QRectF(point.x(), point.y() - 18, painter.fontMetrics().horizontalAdvance(text) + 12, 23)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#263544'))
        painter.drawRoundedRect(box, 5, 5)
        painter.setPen(INK)
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()
