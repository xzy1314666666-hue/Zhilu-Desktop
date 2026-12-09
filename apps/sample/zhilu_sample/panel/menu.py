"""面板内部下拉层；与输入控件共用原生窗口，不使用系统弹出窗口抢焦点。"""
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QApplication, QFrame, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget


class PanelMenu(QFrame):
    def __init__(self, owner, trigger):
        super().__init__(getattr(owner, 'content', owner))
        self.owner, self.trigger = owner, trigger
        self._previous_focus = None
        self._buttons = []
        self.setObjectName('panelMenu')
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet('''
            QFrame#panelMenu { background:rgba(30,40,53,250); border:1px solid rgba(199,219,239,80); border-radius:10px; }
            QToolButton { color:#dce8f4; background:transparent; border:1px solid transparent;
                border-radius:6px; padding:9px 12px; text-align:left;
                font-family:"Microsoft YaHei UI"; font-size:15px; }
            QToolButton:hover,QToolButton:focus { background:rgba(164,192,219,38); }
            QToolButton:checked { background:rgba(164,192,219,30); border-left:2px solid #8cbcca; }
            QToolButton:disabled { color:rgba(183,201,220,90); }
        ''')
        self._body = QWidget()
        self._body.setStyleSheet('background: transparent;')
        self._scroll = QScrollArea(self)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setStyleSheet('QScrollArea { background: transparent; }')
        self._scroll.viewport().setAutoFillBackground(False)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidgetResizable(True)
        self._scroll.setWidget(self._body)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._scroll)
        self._layout = QVBoxLayout(self._body)
        self._layout.setContentsMargins(7, 7, 7, 7)
        self._layout.setSpacing(2)
        self.hide()

    def addAction(self, text, slot=None):
        action = QAction(text, self)
        super().addAction(action)
        button = QToolButton(self._body)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setDefaultAction(action)
        self._layout.addWidget(button)
        self._buttons.append(button)
        action.triggered.connect(self.close)
        if slot is not None:
            action.triggered.connect(slot)
        return action

    def addSeparator(self):
        separator = QFrame(self._body)
        separator.setFixedHeight(1)
        separator.setStyleSheet('background:rgba(190,213,235,28);border:0;margin:0 5px;')
        self._layout.addWidget(separator)
        action = QAction(self)
        action.setSeparator(True)
        super().addAction(action)
        return action

    def popup(self, global_point):
        self._previous_focus = QApplication.focusWidget()
        parent = self.parentWidget()
        self.setFixedWidth(max(1, min(270, parent.width() - 16)))
        self.setFixedHeight(max(1, min(parent.height() - 16, self._body.sizeHint().height())))
        self._scroll.verticalScrollBar().setValue(0)
        point = parent.mapFromGlobal(global_point)
        self.move(max(8, min(point.x(), parent.width() - self.width() - 8)),
                  max(8, min(point.y(), parent.height() - self.height() - 8)))
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def showEvent(self, event):
        QApplication.instance().installEventFilter(self)
        super().showEvent(event)

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        focus, self._previous_focus = self._previous_focus, None
        if focus is not None:
            try:
                if focus.isVisible() and focus.window() is self.window():
                    focus.setFocus(Qt.FocusReason.PopupFocusReason)
            except RuntimeError:
                pass
        super().hideEvent(event)

    def eventFilter(self, source, event):
        if not self.isVisible():
            return False
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.close()
            return True
        if event.type() == QEvent.Type.MouseButtonPress:
            point = event.globalPosition().toPoint()
            if not self.rect().contains(self.mapFromGlobal(point)):
                # 触发按钮交给面板处理开关，避免先隐藏后又被同一次点击展开。
                action = self.owner._task_control_hit(self.owner.mapFromGlobal(point))
                if action not in ('scope', 'delegate', 'more', 'records'):
                    self.close()
        return False

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            button = QApplication.focusWidget()
            if button in self._buttons and button.isEnabled():
                button.click()
                event.accept()
                return
        if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            enabled = [button for button in self._buttons if button.isEnabled()]
            if enabled:
                focus = QApplication.focusWidget()
                down = event.key() == Qt.Key.Key_Down
                if focus in enabled:
                    button = enabled[(enabled.index(focus) + (1 if down else -1)) % len(enabled)]
                else:
                    button = enabled[0] if down else enabled[-1]
                button.setFocus()
                self._scroll.ensureWidgetVisible(button)
            event.accept()
        else:
            super().keyPressEvent(event)
