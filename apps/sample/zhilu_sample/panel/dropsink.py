# -*- coding: utf-8 -*-
"""面板拖放接收窗，将附件投递交给覆盖层处理。"""
import traceback

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QWidget


class DropSink(QWidget):
    """盖在面板上的拖放接收窗。收下四个拖放事件，转交覆盖层；判定不在这儿。"""

    def __init__(self, on_drop=None):
        # 无父 —— 和 InputBox 同理：作为独立顶层窗（不带穿透位）才是它收得到
        # OLE 拖放的前提（见文件头 ★）。
        super().__init__(None)
        self._on_drop = on_drop

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool
                            | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        # 收拖放 —— **本窗存在的唯一理由**就是让这一行能生效。
        self.setAcceptDrops(True)

        # 垫底：整块矩形可命中（配方与读数见文件头 · 第三条）。
        # 压在 viewport 之上不需要：本窗没有别的子控件，`_pad` 就是全部内容。
        self._pad = QWidget(self)
        self._pad.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._pad.setAutoFillBackground(True)
        pad_pal = self._pad.palette()
        pad_pal.setColor(QPalette.ColorRole.Window, QColor(0, 0, 0, 1))
        self._pad.setPalette(pad_pal)
        self._pad.raise_()
        self._place_pad()

    def _place_pad(self):
        """垫底 = 整只窗。窗口每帧被覆盖层摆到面板矩形上，这里跟着走。"""
        self._pad.setGeometry(0, 0, self.width(), self.height())

    def resizeEvent(self, ev):
        # 面板尺寸变化时同步命中范围，保持整块玻璃面板都能接收文件。
        super().resizeEvent(ev)
        if getattr(self, "_pad", None) is not None:
            self._place_pad()

    # ---------- 四个事件处理器：薄壳，全部走 _forward ----------
    # 形状 = 转成 kind 字符串转交覆盖层。`move` 要逐帧重判、`leave` 没有坐标，
    # 这些语义全在覆盖层那边 —— 本窗只保证"事件到得了、异常出不去"。

    def _forward(self, kind, ev):
        """把一发拖放事件转交覆盖层。**绝不外抛**（文件头 ★★）。"""
        try:
            if self._on_drop is not None:
                self._on_drop(kind, ev)
            else:
                ev.ignore()
        except Exception:                       # noqa: BLE001 —— 护栏就是来吞异常的
            traceback.print_exc()
            try:
                ev.ignore()
            except Exception:                   # noqa: BLE001
                pass

    def dragEnterEvent(self, ev):
        self._forward("enter", ev)

    def dragMoveEvent(self, ev):
        self._forward("move", ev)

    def dragLeaveEvent(self, ev):
        self._forward("leave", ev)

    def dropEvent(self, ev):
        self._forward("drop", ev)
