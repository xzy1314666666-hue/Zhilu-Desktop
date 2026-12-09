# -*- coding: utf-8 -*-
"""主面板内的原生文字编辑器，支持粘贴、滚动与附件投递。"""
import traceback

from PyQt6.QtWidgets import QApplication, QPlainTextEdit, QWidget
from PyQt6.QtGui import QColor, QPalette, QFontMetricsF
from PyQt6.QtCore import Qt, QTimer

# 原 glass_engine.py:16-23 的引入面里，本类真正用到的五个名字；别名沿原样。
from .content import (PANEL_H as PC_H, SAMPLE as PC_SAMPLE,
                      body_font, placeholder_color, input_text_rect)


class InputBox(QPlainTextEdit):
    """面板里那块**真的**能打字的输入框。"""

    # 输入框最多长到几行，到头改成**内部滚动**（行业做法：composer 有个 max-height，
    # 到顶就自己滚，面板不再长）。7 行在行业常见的 5~8 行区间里。
    # ★ 2026-10-03 用户**拍了**：原话「7 行配 60px，先做出来看看效果」。他另一路提过
    #   的「约 9 行」没要 —— 9 行要吃掉 159 像素，内容区就只剩 19 像素，等于没有。
    #   下面这笔账**别照抄数、要照抄算法**（参数全从产品代码里取，没有一个手写常量）：
    #     ↻ 复算：
    #        line_h = 一个**视觉行**的真实高（QTextLine.height()，本机 = 21）
    #        base   = input_text_rect(PANEL_H).height()            # = 28
    #        dy     = _center_dy() = round((base - lineSpacing)/2) # = 4 ⇒ 可用高 24
    #        dh(n)  = n*line_h - (base - dy)
    #        够不够看 dh(n) ≤ panel_content.dh_max() = (BODY_Y1-BODY_Y0) - BODY_MIN_H
    #   ⇒ 7 行 = 123，而 BODY_MIN_H = 55 ⇒ dh_max = 123 —— **两个上限正好重合**。
    #     所以第 7 行装得下，同时内容区正好还剩 55 像素。
    #   ⚠️ **别用 `n * QFontMetricsF.lineSpacing()` 算这个上限**：那是**标称行距**
    #      （本机 20.3125），比 QTextLine 的真实高（21）每行少 0.7 —— 7 行就差 5 像素，
    #      正好把第 7 行挤出视口。第 18 轮踩过：`desired_dh()` 现在按真实行高累加。
    #   ⚠️ 这些数**全是字体的函数**：字号一改，行数上限和 `BODY_MIN_H` 都要重算。
    MAX_LINES = 7

    def __init__(self, on_submit=None, on_focus_out=None, on_wheel=None,
                 on_drop=None, parent=None, on_empty_return=None):
        # 产品使用原生主面板作为父控件；无父参数保留独立组件的用法。
        super().__init__(parent)
        self._on_submit = on_submit
        self._on_empty_return = on_empty_return
        # 滚轮滚到本框滚不动了，交给内容区（滚动链，见 wheelEvent）
        self._on_wheel = on_wheel
        # 文件 URL 被拖到本框上：转交覆盖层的拖放通道（合仓 P3b 笔 2，见文件尾那节）
        self._on_drop = on_drop
        self._drop_urls = False      # 这一次拖拽是不是我们转发着的（dragLeave 用）
        # 失去焦点时喊一声。`_keep_top` 在打字期间整个跳过重顶（见那里），
        # 焦点一走就得**立刻**恢复那套重顶 —— 不然要等最多 1 秒，
        # 这一秒里任务栏/通知可以压住面板。
        self._on_focus_out = on_focus_out
        # 内容比"基准高度的输入行"多出来的像素数（缓动前的目标值）。
        # 拉模型：面板每帧问一次 `desired_dh()`，本控件只在文本/宽度真的变了时重算。
        self._dh_want = 0.0
        self._dh_dirty = True
        # 输入法正在拼字（preedit 还没提交）。这时回车是"选词"，不是"发送"。
        self._composing = False
        self._button_submit_timer = QTimer(self)
        self._button_submit_timer.setSingleShot(True)
        self._button_submit_timer.timeout.connect(self._submit)

        # 三个窗口标志，每个都有理由：
        #   Frameless —— 不要标题栏，它看起来得是"长在面板里"的一块区域。
        #   StaysOnTop —— 覆盖层就是 topmost，小窗不 topmost 会被它压住，
        #     表现是"看得见输入框但点不着"。
        #   Tool —— 不进任务栏。SPEC W2-4：球不是"一个窗口"，输入框更不该是。
        if parent is None:
            self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowStaysOnTopHint
                                | Qt.WindowType.Tool)


        # 底透明：面板那块**槽**是玻璃层画的，小窗只负责字，槽的视觉不能画两遍。
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # 见类注释：展开面板不等于要打字，所以显形时不激活。
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self.setFont(body_font())
        # 占位符走 palette 而不是 stylesheet：stylesheet 的 color 会影响**输入的字**。
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.PlaceholderText, placeholder_color())
        pal.setColor(QPalette.ColorRole.Text, QColor(232, 234, 237))
        pal.setColor(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))   # 见类注释坑 2
        self.setPalette(pal)
        self.setPlaceholderText(PC_SAMPLE["placeholder"])
        self.setAccessibleName('向指路提问')
        self.setAccessibleDescription('回车发送，Shift 加回车换行。语音转写会先放入这里供你检查。')

        self.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        # 两个滚动条**永远关**。不是为了好看：滚动条一出现，可视宽就变，折行跟着变，
        # 内容高又变 —— 面板高度会在"长一行"和"缩一行"之间来回抖。
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setTabChangesFocus(True)      # Tab 该换焦点，不该往输入里插一个制表符
        self.document().setDocumentMargin(0)
        self.viewport().setAutoFillBackground(False)
        # ★ 2026-10-07（合仓 P3a 第三件，用户拍了「①+③ 一起改」）：stylesheet 里
        #   **不许**再出现 `background` 规则。只要有一条，Qt 就把匹配到的控件的背景绘制
        #   交给样式表，而**样式表这条在这条绘制路径上压根不落笔**（第一轮：alpha 0/1/255
        #   三档渲染逐点相同、全是 0）—— 后果有二：
        #     ① `setAutoFillBackground(True)` 被架空（第九/十轮：同配置时灵时不灵）；
        #     ② 垫底子控件被填成**不透明黑块**（第十轮 P2 档：屏上像素 0，就是一坨黑）。
        #   前两版注释里那两条 `background:rgba(0,0,0,1)` 就是这条，已删。
        self.setStyleSheet("QPlainTextEdit{border:none;padding:0px;}")
        # 坑 1：把单行文字压回第一版 QLineEdit 的居中位置。见类注释。
        self._dy = self._center_dy()
        self.setViewportMargins(0, self._dy, 0, 0)

        # ★ 坑 4（2026-10-07，合仓 P3a 第三件）：**整块矩形可命中**的垫底子控件。
        #   十一轮一次性诊断（`verify/_tmp_ib_hit1..11.py`，用完已删；结论落
        #
        #   · 为什么必须"画出来"：命中测试跟着**逐像素 alpha** 走，alpha 0 处穿到后面的程序。
        #     垫底铺满整窗（含 viewport 之外那条 `_dy` 边距），整块矩形随即可命中。
        #   · 为什么用**子控件**而不是"让 viewport 自己铺底"：那条路**不稳** —— 同一份配置
        #     （stylesheet 不写 background + viewport.setAutoFillBackground(True) +
        #     Base alpha=1）在"显示后逐档改出来"时命中、在"构造期直接设好"时不命中
        #     （第十轮同轮对照：R2C 命中 / H10fix 不命中）。只有"子控件 + autoFillBackground
        #     + palette 角色"这一条**每一轮都成立**。
        #   · 为什么压在 viewport **之上**（`raise_()`，别改成 `lower()`）：垫在**下面**时，
        #     文字由"合成在透明上"变成"合成在近乎不透明的底上"，Qt 取字路径跟着变 ——
        #     同一点墨色 232→243、一块 68×18 的区里 75 个像素差 >3（第十一轮 P1）；
        #     垫在**上面**则文字照旧画在透明上、整幅只被 1/255 的黑罩一层，
        #     同一块区 **maxΔ=1、超 3 的 0 个**、且改两次文本重绘后依然如此 ⇒ 取它。
        #   · `WA_TransparentForMouseEvents`：Qt 侧的事件照旧穿到它下面（= viewport），
        #     点字、选词、挪光标的行为与垫底之前**逐事件一致**；Windows 的命中测试看的是
        #     像素，不看这条属性（第十轮：垫底在场时四点全命中）。
        #   · 颜色用 `Window` 角色（子控件默认走 Window，viewport 那条走的才是 Base，别混）。
        self._pad = QWidget(self)
        self._pad.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._pad.setAutoFillBackground(True)
        pad_pal = self._pad.palette()
        pad_pal.setColor(QPalette.ColorRole.Window, QColor(0, 0, 0, 1))
        self._pad.setPalette(pad_pal)
        self._pad.raise_()          # 压在 viewport 之上 —— 这一条是量出来的
        self._place_pad()
        # 视口钉位（第 18 轮）：Qt 自己那次"多滚一行"一发生就摁回去。
        # 挂 valueChanged 而不是每帧轮询：**任何**原因让视口滚了都会经过这里
        # （光标走动、文本进文档、控件被重新摆过），一个挂点盖全。见 pin_scroll。
        self.verticalScrollBar().valueChanged.connect(self._on_scroll_moved)

        # 先按**基准高度**那一行的尺寸摆一下自己：文档折行是按控件当前宽算的，
        # 宽度不对，第一帧量出来的行数就是错的（面板会先长错一截再弹回来）。
        # 真正的位置每帧由 _sync_input_box 推，这里只保证"第一次问高度"时宽度是对的。
        _r = input_text_rect(PC_H)
        self.resize(int(round(_r.width())), int(round(_r.height())))

        self.textChanged.connect(self._mark_dirty)

    # ---------- 高度：内容说了算 ----------

    @staticmethod
    def _base_rect_h():
        """基准高度下输入行的矩形高（28）。夹取用的常量从正本取，不写死。"""
        return input_text_rect(PC_H).height()

    def _center_dy(self):
        """让单行文字落在第一版那个居中位置所需的下移量（实测 4）。"""
        fm = QFontMetricsF(self.font())
        return max(0, int(round((self._base_rect_h() - fm.lineSpacing()) / 2.0)))

    def _place_pad(self):
        """垫底子控件 = 整只窗（连 viewport 之外那条 `_dy` 边距一起盖住）。见类注释坑 4。"""
        self._pad.setGeometry(0, 0, self.width(), self.height())

    def _line_heights(self):
        """每一个**视觉行**的像素高（一段里折了行就算多行）。

        ★ 内容高和「MAX_LINES 行有多高」都从这一份清单算 —— 数两遍就会漂移，
          而这里漂移的表现是"第 7 行差 5 像素被裁掉"，肉眼几乎看不出来。
        ★ 只能逐行累加 `QTextLine.height()`：`行数 × lineSpacing` 每行少 0.7 像素
          （标称行距 20.3125 vs 真实行高 21），见类注释坑 3。
        """
        hs = []
        b = self.document().begin()
        while b.isValid():
            lay = b.layout()
            for i in range(lay.lineCount()):
                hs.append(lay.lineAt(i).height())
            b = b.next()
        return hs

    def content_px(self):
        """内容的**像素**高（不封顶）。逐行累加 —— 见类注释坑 3，别的量法都不对。"""
        return sum(self._line_heights())

    def desired_dh(self):
        """输入区该从内容区抢走多少（逻辑像素）。面板每帧问一次。

        只在标脏之后才真算 —— 120Hz 每帧重排版一次文档是白烧 CPU。
        ★ 输入法的 preedit **不进文档**，所以拼字期间 `textChanged` 不响、
          这里保持上一个值：面板不会跟着拼音一抖一抖。

        ★ 内容高在 `MAX_LINES` **行**处封顶（第 17 轮定的规矩，第 18 轮改成按
          真实行高算）。封顶之后 `desired_dh` 不再长 ⇒ 框也不再长 ⇒ 多出来的
          文字由 QPlainTextEdit 自己内部滚（行业做法：composer 有个 max-height，
          到顶转内部滚动）。不封顶的话它会一路顶到 tab 上，把内容区压没。
          视口被顶上那 dy 像素吃掉一条，所以可用高是 base - dy。

        ⚠️ 封顶的高度必须是**前 MAX_LINES 个视觉行的真实高之和**，不能写
          `MAX_LINES * self._ls` —— `_ls` 是字体的标称行距（20.3125），
          每行比真实行高少 0.7，7 行就差 5 像素，正好把第 7 行挤出视口。
        """
        if self._dh_dirty:
            self._dh_dirty = False
            capped = sum(self._line_heights()[:self.MAX_LINES])
            self._dh_want = max(0.0, capped - (self._base_rect_h() - self._dy))
        return self._dh_want

    def _mark_dirty(self, *_a):
        self._dh_dirty = True

    def _on_scroll_moved(self, _v):
        self.pin_scroll()

    def pin_scroll(self):
        """内容装得下时，把内部视口**钉回顶上**。返回是否动过。

        ★ 为什么要我们自己钉（第 18 轮 I2 的真凶，用户报的"第一行看不见"）：
          QPlainTextEdit 内部滚动条的**单位是"行"**，而且它算"视口装得下几行"
          用的是 `floor((视口高 - 1) / 行高)` —— 比真实装得下的行数**少一行**。
          我们偏偏把视口做得**正好等于内容高**（dh 就是这么倒推出来的，这是对的），
          于是它永远觉得"差一行放不下"：光标每走下一行，它就往下滚**整整一行**，
          **第一行被挤出视口**。行数越多滚得越多，所以打到第 3 行照样看不到第一行。
          对照过白板 QPlainTextEdit：一样 —— 不是我们加的视口边距/样式引起的。

        ★ 装不下时（超过 MAX_LINES）**不钉**：那时 Qt 按行滚是为了让光标留在
          视野里，钉住反而会把正在打的那一行藏起来（需求原文：到顶之后
          "你正在打的那一行一定看得见"）。

        ★ 钉在顶上而不是"保留光标可见"：装得下的时候**每一行都看得见**，
          没有比这更强的保证；而 Qt 那套是按行逼近，永远差一行。
        """
        if self.content_px() <= self.viewport().height() + 0.5:
            vs = self.verticalScrollBar()
            if vs.value() != 0:
                # 只在这一支里写。setValue 会再发一次 valueChanged，
                # 但那时 value 已经是 0，本函数当场返回 —— 不会来回弹。
                vs.setValue(0)
                return True
        return False

    def resizeEvent(self, ev):
        # 宽度变了折行就变，内容高跟着变 —— 必须重算。
        super().resizeEvent(ev)
        # 输入区随面板和多行文本伸缩，命中垫层必须覆盖当前完整矩形。
        if getattr(self, '_pad', None) is not None:
            self._place_pad()
        self._dh_dirty = True
        # 长高之后**立刻**重新钉一次视口。★ 这一步不能只靠 valueChanged：
        # 那次"多滚一行"发生在**框还小的时候**（那会儿内容确实装不下，钉不得），
        # 等框长够了，滚动条的值一点没变、信号不会再响 —— 光挂 valueChanged
        # 就永远轮不到补钉（第 18 轮实测：只挂信号时 value 停在 1/1 不动）。
        self.pin_scroll()

    # ---------- 键盘 ----------

    def focus_for_typing(self, global_point=None):
        """只在用户点击时恢复输入窗口层级和键盘焦点，不周期性抢焦点。"""
        self.raise_()
        self.window().activateWindow()
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if global_point is not None:
            point = self.viewport().mapFromGlobal(global_point)
            area = self.viewport().rect()
            point.setX(max(area.left(), min(point.x(), area.right())))
            point.setY(max(area.top(), min(point.y(), area.bottom())))
            self.setTextCursor(self.cursorForPosition(point))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.focus_for_typing()
        super().mousePressEvent(event)

    def _submit(self):
        t = self.toPlainText().strip()
        if not t:
            return
        if self._on_submit is not None:
            self._on_submit(t)
        # 提交后清空。**不收起面板** —— 用户可能想接着问（行业惯例：
        # 发送后输入框清空、面板留着，下一句直接打）。
        self.clear()

    def submit_from_button(self):
        """点击发送也提交输入法候选，不需要先按回车确认选词。"""
        if self._composing:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            QApplication.inputMethod().commit()
            # 仅拼字时等一轮输入法事件，普通草稿立即发送。
            self._button_submit_timer.start(0)
        else:
            self._submit()

    def hideEvent(self, event):
        self._button_submit_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._button_submit_timer.stop()
        super().closeEvent(event)

    def inputMethodEvent(self, ev):
        # 拼字中 = 有 preedit。提交那一拍 preedit 是空的（提交内容在 commitString 里），
        # 所以这个标志会自己落回 False。
        self._composing = bool(ev.preeditString())
        super().inputMethodEvent(ev)

    def focusOutEvent(self, ev):
        super().focusOutEvent(ev)
        # 焦点一走，立刻恢复 `_keep_top` 的重顶（打字期间它是跳过的）。
        if self._on_focus_out is not None:
            self._on_focus_out()

    def keyPressEvent(self, ev):
        # Esc = 退出输入。行业惯例：Esc 不提交、只把焦点还回去。
        # （不 hide()：面板还开着，输入框得留在画面上，只是不再吃键盘。）
        if ev.key() == Qt.Key.Key_Escape:
            self.clear()
            self.clearFocus()
            return
        # 回车 = 发送，Shift+回车 = 换行（行业标准）。
        # 输入法还在拼字时回车是"选词"，得交还给输入法 —— 不然用户选个词就把
        # 半截拼音发出去了。
        if (ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and not (ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                and not self._composing):
            if not ev.isAutoRepeat():
                if not self.toPlainText().strip() and self._on_empty_return is not None:
                    self._on_empty_return()
                else:
                    self._submit()
            return
        super().keyPressEvent(ev)

    def wheelEvent(self, ev):
        """滚轮：本框自己还滚得动就自己滚，滚到头了**交给内容区**（滚动链）。

        为什么非要有这一条：输入框是一个**独立顶层窗**，压在面板上。光标停在它上面
        时滚轮归它（`_wheelprobe.py` 实测：光标下的窗就是它），内容区一格都收不到 ——
        而用户此刻想看的多半是上面的消息。
        行业做法是"滚到边界就往外传"（scroll chaining / overscroll-behavior），
        不是把滚轮吃掉。少这一条，框里字多了以后滚轮在框上就是死的。
        """
        dy = ev.angleDelta().y()
        bar = self.verticalScrollBar()
        if dy and bar.maximum() > bar.minimum():
            at_top    = bar.value() <= bar.minimum() and dy > 0
            at_bottom = bar.value() >= bar.maximum() and dy < 0
            if not (at_top or at_bottom):
                super().wheelEvent(ev)         # 框自己还滚得动，让它滚
                return
        if dy and self._on_wheel is not None:
            self._on_wheel(dy)
        ev.accept()

    # ---------- 投放：文件 URL 转交面板那条通道（合仓 P3b 笔 2）----------
    # ★ 为什么输入框也要收投放：那一行**在面板里**，而用户拍的 W3-7 口径是
    #   「**整块面板**都是投放区」。不接的话，拖到这一行会亮 🚫 而松手什么都不
    #   发生 —— 面板上挖了个洞。
    # ★ 而它**本来就是个投放口**：零窗口实测（offscreen）QPlainTextEdit 默认
    #   `acceptDrops=True`、文件 URL 在它眼里"可插入"（`canInsertFromMimeData`
    #   为真）⇒ 拖文件上去会把路径当文字插进输入框。转发同时堵的就是这个洞。
    # ★ 只拦**带 URL 的**：纯文本投放照旧走 Qt 自己那套（`super()`），
    #   "把一段文字拖进输入框"的行为一字不变。
    # ★ 护栏理由见 `panel/dropsink.py` 文件头 ★★ —— 拖放进行中抛异常 =
    #   用户鼠标被冻住，所以转发这一步**绝不外抛**。

    def _drop_files(self, kind, ev):
        """把一发拖放事件转交覆盖层。失败就 `ignore()` 落空（安全态），不外抛。"""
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
        md = ev.mimeData()
        self._drop_urls = bool(md is not None and md.hasUrls())
        if self._drop_urls:
            self._drop_files("enter", ev)
            return
        super().dragEnterEvent(ev)

    def dragMoveEvent(self, ev):
        if self._drop_urls:
            self._drop_files("move", ev)
            return
        super().dragMoveEvent(ev)

    def dragLeaveEvent(self, ev):
        # `QDragLeaveEvent` 没有 mimeData()，所以用 dragEnter 时记下的标志。
        if self._drop_urls:
            self._drop_urls = False
            self._drop_files("leave", ev)
            return
        super().dragLeaveEvent(ev)

    def dropEvent(self, ev):
        if self._drop_urls:
            self._drop_urls = False
            self._drop_files("drop", ev)
            return
        super().dropEvent(ev)
