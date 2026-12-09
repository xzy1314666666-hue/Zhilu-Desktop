"""目标旁的可操作说明小窗；不截图、不调用模型、不执行桌面动作。"""
import re

from PyQt6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QCursor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea,
                             QSizePolicy, QVBoxLayout, QWidget)
from .guidance import FEEDBACK_LABELS
from .win32.shell import is_mouse_activate


ACTION_ORDER = ('back', 'next', 'locate', 'done', 'follow', 'refresh', 'missing', 'finish')
STEP_ACTION_ORDER = ('locate', 'back', 'next', 'missing', 'refresh')


def _card_title(action_title, label, answer):
    """为只保存了完整操作句的旧步骤提取简短控件标题。"""
    body = re.sub(r'[\W_]+', '', answer).casefold()
    titles = [' '.join(value.split()) for value in (action_title, label) if value.strip()]
    for title in titles:
        if len(title) <= 28 and re.sub(r'[\W_]+', '', title).casefold() != body:
            return title
    for title in titles:
        control = re.search(r'(双击|右键点击|点击|取消勾选|勾选|选择|打开|切换到)\s*[「“"]([^」”"]{1,16})[」”"]', title)
        if control and re.sub(r'[\W_]+', '', control[0]).casefold() != body:
            return f'{control[1]}「{control[2]}」'
    return '操作说明' if titles else '当前说明'


def _header_icon(action):
    """用高分辨率画布绘制小尺寸线形按钮图标。"""
    pixmap = QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor('#c8dbed'), 1.35, cap=Qt.PenCapStyle.RoundCap,
                        join=Qt.PenJoinStyle.RoundJoin))
    if action == 'close':
        painter.drawLine(4, 4, 12, 12)
        painter.drawLine(12, 4, 4, 12)
    elif action == 'stop':
        painter.drawRoundedRect(QRectF(4, 4, 8, 8), 1, 1)
    else:
        speaker = QPainterPath()
        speaker.moveTo(2, 6)
        for x, y in ((5, 6), (8, 3), (8, 13), (5, 10), (2, 10)):
            speaker.lineTo(x, y)
        speaker.closeSubpath()
        painter.drawPath(speaker)
        painter.drawArc(QRectF(8, 5, 4, 6), -65 * 16, 130 * 16)
        painter.drawArc(QRectF(9, 3, 6, 10), -62 * 16, 124 * 16)
    painter.end()
    return QIcon(pixmap)


def place_card(target, size, bounds, avoid=()):
    """在目标四周择位并限制在工作区；空间允许时不覆盖目标。"""
    safe = bounds.adjusted(8, 8, -8, -8)
    width, height = min(size.width(), safe.width()), min(size.height(), safe.height())
    width, height = max(1, width), max(1, height)
    gap = 40
    options = [QPoint(target.right() + gap, target.center().y()-height//2),
               QPoint(target.left() - width - gap, target.center().y()-height//2),
               QPoint(target.center().x()-width//2, target.bottom() + gap),
               QPoint(target.center().x()-width//2, target.top() - height - gap),
               QPoint(target.right()+gap,target.top()),
               QPoint(target.left()-width-gap,target.top())]

    def position(x, y):
        return QRect(max(safe.left(), min(x, safe.right() - width + 1)),
                     max(safe.top(), min(y, safe.bottom() - height + 1)), width, height)

    def cost(card):
        hit = card.intersected(target)
        overlap = hit.width() * hit.height() if not hit.isEmpty() else 0
        obstacles = 0
        for rect in avoid:
            hit = card.intersected(rect)
            if not hit.isEmpty():
                obstacles += hit.width()*hit.height()
        distance = (card.center()-target.center()).manhattanLength()
        return overlap*1000 + obstacles*10 + distance*.01

    obstacles = (target, *avoid)

    def clear(card):
        return not any(card.intersects(rect) for rect in obstacles)

    cards = [position(p.x(), p.y()) for p in options]
    preferred = [card for card in cards if clear(card)]
    if preferred:
        return min(preferred, key=cost)
    # 常用位置挡住了控件时，沿目标和其他障碍的边缘找空位。
    xs = {safe.left(), safe.right() - width + 1, target.center().x() - width // 2}
    ys = {safe.top(), safe.bottom() - height + 1, target.center().y() - height // 2}
    for rect in obstacles:
        xs.update((rect.left() - width, rect.right() + 1))
        ys.update((rect.top() - height, rect.bottom() + 1))
    alternatives = (position(x, y) for x in sorted(xs) for y in sorted(ys))
    return min((card for card in alternatives if clear(card)), key=cost, default=min(cards, key=cost))


class InlineGuide(QWidget):
    """独立工具窗接收自己的按钮事件，保持全屏覆盖层永久穿透。"""
    def __init__(self, on_dismiss=None, on_action=None, on_feedback=None, on_mode=None):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        self._on_feedback = on_feedback
        self._step_mode = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self._dismiss = on_dismiss
        self._answer = ''
        self._target = QRect()
        self._bounds = QRect(0, 0, 1280, 720)
        self._drag = None
        self._dragged = False
        self._connector = None
        self._connector_enabled = False
        self._extra_targets = []
        self._avoid_rects = ()
        from .speech import ReadAloud
        self._speech = ReadAloud(self)
        self._speech.changed.connect(self._speech_changed)
        self._speech_status_base = '当前说明 · 可拖动'
        self._read_icons = (_header_icon('read'), _header_icon('stop'))
        self.setObjectName('inlineGuide')
        self.setStyleSheet('''
            QLabel { color:#dce8f4; background:transparent; font-family:"Microsoft YaHei UI"; font-size:16px; }
            QPushButton { color:#cbdaea; background:rgba(138,164,190,16); border:1px solid rgba(199,219,239,52); border-radius:7px; padding:4px 7px; font-family:"Microsoft YaHei UI"; font-size:13px; }
            QPushButton:hover { color:#edf5ff; background:rgba(164,192,219,38); border-color:rgba(213,233,251,115); }
            QPushButton:pressed { background:rgba(174,201,229,56); }
            QPushButton:checked { color:#edf5ff; background:rgba(156,188,219,46); }
            QPushButton:disabled { color:rgba(183,201,220,95); border-color:rgba(188,211,232,24); background:rgba(122,146,172,8); }
            QPushButton#readAction, QPushButton#closeAction { border:0; background:transparent; padding:0; border-radius:5px; }
            QPushButton#readAction:hover, QPushButton#closeAction:hover { background:rgba(161,191,219,34); }
            QPushButton#locateAction { color:#c1ecea; background:rgba(105,189,185,24); border-color:rgba(151,215,211,94); }
            QPushButton#locateAction:hover { background:rgba(105,189,185,50); }
            QPushButton#primaryAction { color:#e4f0fc; background:rgba(160,192,222,33); border-color:rgba(202,227,249,91); }
            QPushButton#primaryAction:hover { background:rgba(174,205,234,55); border-color:rgba(220,240,255,145); }
            QPushButton#primaryAction:disabled, QPushButton#locateAction:disabled { color:rgba(183,201,220,95); border-color:rgba(188,211,232,24); background:rgba(122,146,172,8); }
            QScrollArea { background:transparent; border:0; }
            QLineEdit { color:#e0eaf4; background:rgba(12,23,35,55); border:1px solid rgba(199,219,239,55); border-radius:7px; padding:4px 8px; font-family:"Microsoft YaHei UI"; font-size:13px; selection-background-color:#486579; }
            QLineEdit:focus { border-color:rgba(156,207,225,150); }
            QScrollBar:vertical { background:transparent; width:5px; margin:2px 0; }
            QScrollBar::handle:vertical { background:rgba(183,207,231,90); border-radius:2px; min-height:28px; }
            QScrollBar::handle:vertical:hover { background:rgba(200,225,247,145); }
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical { height:0; }
            QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical { background:transparent; }
        ''')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 9, 14, 12)
        outer.setSpacing(7)
        self.header = QWidget()
        self.header.setCursor(Qt.CursorShape.SizeAllCursor)
        self.header.installEventFilter(self)
        row = QHBoxLayout(self.header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.status = QLabel('当前说明 · 可拖动')
        self.status.setCursor(Qt.CursorShape.SizeAllCursor)
        self.status.installEventFilter(self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setStyleSheet('font-size:12px;color:#9db3c9;')
        self.status.setMinimumHeight(24)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.status, 1)
        self.mode_button = QPushButton('普通模式')
        self.mode_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mode_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mode_button.setToolTip('返回普通模式')
        self.mode_button.hide()
        if on_mode is not None:
            self.mode_button.clicked.connect(on_mode)
        row.addWidget(self.mode_button)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                          | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.title.setWordWrap(True)
        self.title.setStyleSheet('font-size:19px;font-weight:600;color:#e8f1fb;')
        self.title.setCursor(Qt.CursorShape.IBeamCursor)
        self.read_button = QPushButton()
        self.read_button.setObjectName('readAction')
        self.read_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.read_button.setFixedSize(24, 24)
        self.read_button.setIcon(self._read_icons[0])
        self.read_button.setIconSize(QSize(16, 16))
        self.read_button.setAccessibleName('朗读')
        self.read_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.read_button.setToolTip('朗读当前说明')
        self.read_button.clicked.connect(self._toggle_reading)
        row.addWidget(self.read_button)
        self.close_button = QPushButton()
        self.close_button.setObjectName('closeAction')
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button.setAccessibleName('收起当前指引')
        self.close_button.setToolTip('收起当前指引')
        self.close_button.setFixedSize(24, 24)
        self.close_button.setIcon(_header_icon('close'))
        self.close_button.setIconSize(QSize(16, 16))
        self.close_button.clicked.connect(self.dismiss)
        row.addWidget(self.close_button)
        outer.addWidget(self.header)
        outer.addWidget(self.title)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(False)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self.body = QLabel()
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        self.body.setWordWrap(True)
        self.body.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                         | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.body.setCursor(Qt.CursorShape.IBeamCursor)
        body_font = QFont('Microsoft YaHei UI')
        body_font.setPixelSize(16)
        body_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, .15)
        self.body.setFont(body_font)
        self.scroll.setWidget(self.body)
        outer.addWidget(self.scroll)
        self.actions = QWidget()
        action_rows = QVBoxLayout(self.actions)
        action_rows.setContentsMargins(0, 0, 0, 0)
        action_rows.setSpacing(5)
        self.action_buttons = {}
        for action in ACTION_ORDER:
            button = QPushButton(FEEDBACK_LABELS[action], self.actions)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMinimumHeight(30)
            if action == 'done':
                button.setObjectName('primaryAction')
            elif action == 'locate':
                button.setObjectName('locateAction')
            button.setToolTip('接受你对当前步骤的完成确认，继续下一步。' if action == 'done'
                              else '结束整个任务，停止后续查看和引导。' if action == 'finish'
                              else FEEDBACK_LABELS[action])
            if on_action is not None:
                button.clicked.connect(lambda checked=False, action=action:
                    self._send_feedback() if action == 'missing' and not self._step_mode
                    and self.feedback_input.text().strip()
                    else on_action(action))
            self.action_buttons[action] = button
            button.hide()
        self.actions.hide()
        outer.addWidget(self.actions)
        self.feedback_row = QWidget()
        feedback_layout = QHBoxLayout(self.feedback_row)
        feedback_layout.setContentsMargins(0, 0, 0, 0)
        feedback_layout.setSpacing(6)
        self.feedback_input = QLineEdit()
        self.feedback_input.setPlaceholderText('补充问题，例如没有这个选项')
        self.feedback_input.setMinimumHeight(30)
        self.feedback_input.setAccessibleName('补充当前步骤的问题')
        self.feedback_input.setCursor(Qt.CursorShape.IBeamCursor)
        self.feedback_send = QPushButton('反馈')
        self.feedback_send.setMinimumHeight(30)
        self.feedback_send.setCursor(Qt.CursorShape.PointingHandCursor)
        self.feedback_send.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.feedback_input.returnPressed.connect(self._send_feedback)
        self.feedback_send.clicked.connect(self._send_feedback)
        feedback_layout.addWidget(self.feedback_input, 1)
        feedback_layout.addWidget(self.feedback_send)
        self.feedback_row.setVisible(on_feedback is not None)
        outer.addWidget(self.feedback_row)

    def _send_feedback(self):
        if self.feedback_input.hasFocus():
            QApplication.inputMethod().commit()
        text = self.feedback_input.text().strip()
        if text and self.feedback_send.isEnabled() and self._on_feedback is not None:
            if self._on_feedback(text):
                self.feedback_input.clear()

    def bind_feedback_task(self, task):
        if getattr(self, '_feedback_task', None) != task:
            self.feedback_input.clear()
            self._feedback_task = task

    def set_feedback_enabled(self, enabled):
        self.feedback_send.setEnabled(bool(enabled))
        self.feedback_send.setText('反馈' if enabled else '等待')

    def set_step_mode(self, active):
        if active == self._step_mode:
            return
        self._step_mode = active
        self.mode_button.setVisible(active)
        for action, label in (('locate', '指出来'), ('refresh', '核对进度')):
            button = self.action_buttons[action]
            button.setText(label if active else FEEDBACK_LABELS[action])
            button.setToolTip('核实当前画面能证实的任务进度' if active and action == 'refresh' else button.text())
        if self._answer:
            self._update_content()

    def set_progress_button(self, cancelling):
        button = self.action_buttons['refresh']
        label = '取消识别' if cancelling else '核对进度'
        if button.text() != label:
            button.setText(label)
            button.setToolTip('取消本次画面识别' if cancelling else '根据画面核对实际做到哪一步')
            if self._answer:
                self._update_content()

    def nativeEvent(self, event_type, message):
        if (is_mouse_activate(event_type, message)
                and not self.feedback_input.rect().contains(self.feedback_input.mapFromGlobal(QCursor.pos()))):
            return True, 3  # MA_NOACTIVATE，点击照常交给按钮。
        return False, 0

    def set_actions(self, actions):
        changed = any(button.isHidden() == (action in actions)
                      for action, button in self.action_buttons.items())
        for action, button in self.action_buttons.items():
            button.setVisible(action in actions)
            button.setEnabled(bool(actions.get(action)))
        self.actions.setVisible(bool(actions))
        if changed and self._answer:
            self._update_content()

    def set_answer(self, label, answer, target, bounds, extra_targets=(), *, action_title=''):
        self._speech.stop()
        self._answer = answer.strip() or '请查看框出的目标。'
        self._target, self._bounds = QRect(target), QRect(bounds)
        self._extra_targets = [QRect(item) for item in extra_targets][:2]
        self._dragged = False
        self.setFixedWidth(max(1, min(380, bounds.width() - 16)))
        self.title.setText(_card_title(action_title, label, self._answer))
        self._update_content()
        self.scroll.verticalScrollBar().setValue(0)

    def _layout_actions(self, width):
        rows = self.actions.layout()
        while rows.count():
            row = rows.takeAt(0)
            while row.count():
                row.takeAt(0)
        row = None
        used = 0
        gap = 6
        order = STEP_ACTION_ORDER if self._step_mode else ACTION_ORDER
        for action in order:
            button = self.action_buttons[action]
            if button.isHidden():
                continue
            button_width = button.sizeHint().width()
            if row is None or used + gap + button_width > width:
                row = QHBoxLayout()
                row.setSpacing(gap)
                row.setAlignment(Qt.AlignmentFlag.AlignLeft)
                rows.addLayout(row)
                used = 0
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            used += button_width + (gap if used else 0)

    def _update_content(self):
        text = self._answer
        self.body.setText(text)
        margins = self.layout().contentsMargins()
        inner_width = max(1, self.width() - margins.left() - margins.right())
        self.title.setFixedWidth(inner_width)
        self.title.setFixedHeight(self.title.heightForWidth(inner_width))
        self._layout_actions(inner_width)
        # 说明全文独立滚动，标题、朗读与推进按钮始终留在卡片外层。
        fixed_height = (margins.top() + margins.bottom() + self.header.sizeHint().height()
                        + self.title.height() + self.layout().spacing() * 2)
        if not self.actions.isHidden():
            fixed_height += self.actions.sizeHint().height() + self.layout().spacing()
        if not self.feedback_row.isHidden():
            fixed_height += self.feedback_row.sizeHint().height() + self.layout().spacing()
        available = min(320, max(24, self._bounds.height() - 16 - fixed_height))
        width = inner_width
        if self.body.heightForWidth(width) > available:
            width = max(1, width - self.scroll.verticalScrollBar().sizeHint().width() - 3)
        self.body.setFixedWidth(width)
        height = self.body.heightForWidth(width)
        self.body.setFixedHeight(height)
        self.scroll.setFixedHeight(min(height, available))
        self.layout().activate()
        size = QSize(self.width(), fixed_height + self.scroll.height())
        if self._dragged:
            self.resize(size)
            self.move(self._clamped(self.pos()))
        else:
            self.setGeometry(place_card(self._target, size, self._bounds,
                                        tuple(self._avoid_rects) + tuple(self._extra_targets)))
        self.layout().activate()

    def _clamped(self, point):
        area = self._bounds.adjusted(8, 8, -8, -8)
        return QPoint(max(area.left(), min(point.x(), area.right() - self.width() + 1)),
                      max(area.top(), min(point.y(), area.bottom() - self.height() + 1)))

    def dismiss(self):
        self.hide()
        if self._dismiss:
            self._dismiss()

    def _toggle_reading(self):
        if not self._speech.active:
            self._speech_status_base = self.status.text()
        self._speech.toggle(self._answer)

    def _speech_changed(self, active, error):
        self.read_button.setIcon(self._read_icons[bool(active)])
        self.read_button.setAccessibleName('停止朗读' if active else '朗读')
        self.status.setText('朗读不可用' if error else
                            ('正在朗读 · 可拖动' if active else self._speech_status_base))
        self.read_button.setToolTip(error or ('停止朗读' if active else '朗读当前说明'))

    def hideEvent(self, event):
        self._speech.stop()
        if self._connector is not None:
            self._connector.hide()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._speech.stop()
        if self._connector is not None:
            self._connector.close()
        super().closeEvent(event)

    def set_connector_enabled(self, enabled, avoid=()):
        self._connector_enabled = bool(enabled)
        self._avoid_rects = tuple(avoid)
        self._sync_connector()

    def _sync_connector(self):
        if not self._connector_enabled or not self.isVisible():
            if self._connector is not None:
                self._connector.hide()
            return
        if self._connector is None:
            from .guide_connector import GuideConnector
            self._connector = GuideConnector()
        self._connector.follow(self.geometry(),self._target,self._extra_targets)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_connector()

    def moveEvent(self,event):
        super().moveEvent(event)
        self._sync_connector()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._sync_connector()

    def eventFilter(self, source, event):
        if source is self.header or source is self.status:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag = event.globalPosition().toPoint() - self.pos()
                return True
            if event.type() == QEvent.Type.MouseMove and self._drag is not None:
                self._dragged = True
                self.move(self._clamped(event.globalPosition().toPoint() - self._drag))
                return True
            if event.type() == QEvent.Type.MouseButtonRelease:
                self._drag = None
                return True
        return super().eventFilter(source, event)

    def mousePressEvent(self, event):
        # 卡片四周留白也是拖动区，不要求精确点中一条状态文字。
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.pos()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._dragged = True
            self.move(self._clamped(event.globalPosition().toPoint() - self._drag))
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        shape = QPainterPath()
        shape.addRoundedRect(rect, 18, 18)
        fill = QLinearGradient(rect.topLeft(), rect.bottomRight())
        fill.setColorAt(0, QColor(46, 58, 73, 232))
        fill.setColorAt(.5, QColor(33, 44, 58, 229))
        fill.setColorAt(1, QColor(27, 37, 50, 228))
        painter.fillPath(shape, fill)
        rim = QLinearGradient(rect.topLeft(), rect.bottomRight())
        rim.setColorAt(0, QColor(227, 242, 255, 155))
        rim.setColorAt(.48, QColor(144, 171, 198, 55))
        rim.setColorAt(1, QColor(197, 220, 241, 108))
        painter.setPen(QPen(rim, 1))
        painter.drawPath(shape)
        inset = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        painter.setPen(QPen(QColor(197, 221, 244, 18), 1))
        painter.drawRoundedRect(inset, 16, 16)


class TaskControls(QWidget):
    """主面板收起时显示任务状态和操作。"""
    paintEvent = InlineGuide.paintEvent

    def __init__(self, on_pause, on_end=None, on_refresh=None, on_takeover=None):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedWidth(380)
        self.setStyleSheet('''
            QLabel {color:#c0d2e4;background:transparent;font-family:"Microsoft YaHei UI";font-size:15px;}
            QPushButton {color:#bdcfe1;background:rgba(138,164,190,18);border:1px solid rgba(199,219,239,48);border-radius:10px;padding:5px 10px;font-family:"Microsoft YaHei UI";font-size:14px;}
            QPushButton:hover {color:#edf5ff;background:rgba(164,192,219,38);border-color:rgba(213,233,251,110);}
            QPushButton:pressed {background:rgba(174,201,229,56);}
            QPushButton:disabled {color:rgba(183,201,220,90);border-color:rgba(188,211,232,24);background:rgba(122,146,172,8);}
            QPushButton#pauseAction {color:#e2effc;background:rgba(162,192,221,35);border-color:rgba(206,229,250,100);}
            QPushButton#pauseAction:hover {background:rgba(175,206,236,58);border-color:rgba(220,240,255,145);}
            QPushButton#endAction {color:#a6b9cd;background:transparent;border-color:rgba(199,219,239,30);}
            QPushButton#endAction:hover {color:#e3effc;background:rgba(164,192,219,28);border-color:rgba(213,233,251,90);}
            QPushButton#pauseAction:disabled,QPushButton#endAction:disabled {color:rgba(183,201,220,90);border-color:rgba(188,211,232,24);background:rgba(122,146,172,8);}
        ''')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(10)
        self.status = QLabel('可提问')
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(42)
        self.status.setFixedWidth(348)
        self.status.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        self.status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.action_row = QWidget()
        action_layout = QHBoxLayout(self.action_row)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(8)
        self.refresh = QPushButton('重新查看')
        self.refresh.setMinimumHeight(32)
        self.refresh.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if on_refresh is not None:
            self.refresh.clicked.connect(on_refresh)
        self.refresh.hide()
        self.pause = QPushButton('暂停')
        self.pause.setObjectName('pauseAction')
        self.pause.setMinimumSize(78, 32)
        self.pause.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pause.setToolTip('暂停／继续：Ctrl+Shift+P')
        self.pause.clicked.connect(on_pause)
        action_layout.addWidget(self.pause)
        self.takeover = QPushButton('接回操作')
        self.takeover.setMinimumHeight(32)
        self.takeover.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if on_takeover is not None:
            self.takeover.clicked.connect(on_takeover)
        self.takeover.hide()
        action_layout.addWidget(self.takeover)
        action_layout.addWidget(self.refresh)
        action_layout.addStretch(1)
        self.end = QPushButton('结束')
        self.end.setObjectName('endAction')
        self.end.setMinimumSize(60, 32)
        self.end.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.end.setToolTip('结束当前任务，停止观察；保留对话记录。')
        if on_end is not None:
            self.end.clicked.connect(on_end)
        else:
            self.end.hide()
        action_layout.addWidget(self.end)
        layout.addWidget(self.action_row)

    def set_state(self, status, paused, pending=False):
        self.status.setText(status)
        self.status.setToolTip(status)
        self.pause.setText('取消继续' if pending else ('继续' if paused else '暂停'))
