# -*- coding: utf-8 -*-
"""主面板的绘制、排版及对话和步骤的原生文本视图。"""

import math
import os
from html import escape

# 附件模型 / 缩略图读取（兄弟模块的叶子件，反过来不 import 本文件 ⇒ 不成环）。
# 预览条只从它那儿取缩略图，**不自己按后缀判"是不是图片"** —— 判两遍就会有两套
# 答案，chip 上画的和模型里存的迟早对不上。
#
# ★ P3 接线（2026-10-07）：原来是裸模块名 `import attachments`（Demo 侧靠同目录
#   裸 import 活着，P1 为可 diff 逐字保留）。接线后本文件进产品包，改用包内引入；
from .. import attach as attachments
from ..guidance import FEEDBACK_LABELS
from ..win32.shell import is_mouse_activate

from PyQt6.QtCore import QPointF, QRectF, QTimer, Qt, QUrl, QVariantAnimation, QEasingCurve, pyqtSignal
from PyQt6.QtGui import (QBrush, QColor, QCursor, QFont, QFontMetricsF, QLinearGradient, QPainter,
                         QPainterPath, QPen)
from PyQt6.QtWidgets import QAbstractButton, QApplication, QPushButton, QWidget, QTextBrowser

# ==================== 网格 ====================
# 面板本身。和 GlassOverlay.PANEL_W_PX / PANEL_H_PX / PANEL_R_PX 必须一致 ——
# 那三个常量变动时这里跟着改（_panelprobe.py 会核对，不一致就报错）。
PANEL_W = 380
PANEL_H = 620
PANEL_R = 18

BAR_H = 44                     # 顶栏高，中心线在 y = 22
MID_Y = BAR_H / 2

PAD_X = 20                     # 所有主要分区共用左右边界
RIGHT = PANEL_W - PAD_X

BODY_X1 = RIGHT - 8            # 正文与滚动条保留独立间隔
SCROLL_X0, SCROLL_X1 = RIGHT + 1, RIGHT + 4

TITLE_CY = 66
TAB_Y0, TAB_Y1 = 166, 202      # 任务摘要与正文分页分开
BODY_Y0, BODY_Y1 = 212, 522    # 正文滚动，反馈按钮与输入框固定在底部

# ---------- 输入容器：向上**吃掉内容区**，面板本身一动不动（第 17 轮） ----------
# dh = 输入区从内容区手里**抢走的像素数**。
#
# ⚠️ 第 16 轮 dh 的含义是"面板长高的量"（面板高 = 420 + dh，顶边上移）。
#    用户 2026-10-03 改了口径：**面板整体高度保持不变，不向外延展**。
#    所以这一轮面板高**恒为 PANEL_H**，空间从面板内部出：
#
#     INPUT_Y0 = 338 - dh           ← 槽顶**往上走**（dh=0 时正是 338）
#     INPUT_Y1 = h - 18             ← 槽底 = 面板底 - 18，钉在**底**上，不动
#     TOOL_CY  = h - 34             ← 工具行同理，钉在底上，不动
#     BODY_Y1  = 330 - dh           ← 内容区底边**跟着让位**（见 body_y1）
#
# 于是屏幕上：**面板顶边和底边都不动**，只有槽顶、可编辑区顶边、内容区底边
# 这三条线一起往上走 dh。内容区一缩，里面多出来的部分被 _clip_body 裁掉 ——
# 这就是「优先向上压缩并占用提示区的空间」。
#
# ⚠️ 别把 INPUT_Y0 写成跟着 h 走的式子（上一轮那种 `h - 82`）：h 现在**恒为 420**，
#    那种式子在 dh>0 时不会跟着动，槽就不长了，而可编辑区顶边已经上移 —— 文字冒出去。
INPUT_Y0 = 530                 # 输入槽顶的基准，长草稿只向上占用正文空间
INPUT_TAIL = 18                # 槽底距面板底边的距离
INPUT_TEXT_DY = 8              # 编辑区和工具行共用左侧 12px 内边距

BODY_MIN_H = 55                # 内容区最低高度 = `dh_max()` 的唯一来源。
                               # ★ 2026-10-03 用户拍了输入框上限 **7 行**
                               #   （`glass_engine.InputBox.MAX_LINES`），这条底线是**照 7 行
                               #   反推**的：内容区 178 − 7 行要吃的 123 = 55。
                               #   ⇒ 两条上限**正好重合**：正常由 MAX_LINES 先生效，
                               #     这条只在字体/缩放变了、真实行高不再是 21 的时候兜住。
                               # ⚠️ 别把它当成一个能随便调的"最低高度"：
                               #   调大 ⇒ 第 7 行被裁掉一截（第 18 轮 I2 那个 bug 的变体）；
                               #   调小 ⇒ 输入框能一路顶到 tab 上，内容区等于没了。


# ---------- 附件预览条（第 19 轮 A5-14）----------
# 位置口径：用户 2026-10-04 拍定 **①「贴在输入框上沿」**。
#   · 槽顶 = INPUT_Y0 - dh（输入框往上长，预览条**跟着往上顶**，永远在它正上方）
#   · 条占 [槽顶 - ATT_GAP_BOT - ATT_H, 槽顶 - ATT_GAP_BOT]
#   · 条顶与内容区底边之间留 ATT_GAP_TOP
# ⇒ 整条从内容区手里拿走 ATT_BAND_H，**和 dh 走的是同一个机制**（内容区让位）。
#   另开一条就是两处各算一遍，漂移的表现是"内容被裁在条的边沿上"，极难查。
# ★ **0 个附件时它一点地方都不占**（`att_h()` 返回 0）：面板空着的时候，
#   不该为一条看不见的带子白付 54px。
ATT_H        = 40              # chip 高。★ D5：与快捷胶囊 CHIP_H 等高
ATT_THUMB    = 32              # 缩略图边长。★ D5：32×32 方形
ATT_GAP_TOP  = 6               # 条顶 ↔ 内容区底边（这一条是**真的新占地方**）
# 条底 ↔ 输入槽顶。★ **这不是新开的一条缝** —— 它就是 `BODY_Y1`（330）到
# `INPUT_Y0`（338）之间本来就空着的那 8 像素。所以写成一个**从两个锚点推出来的式子**
# 而不是字面量 8：那两个锚点哪天动了，这里跟着动；写死 8 就会在那天悄悄错开，
# 表现是"预览条和输入框叠了半个像素"，肉眼根本查不出来。
#
# ⚠️ 2026-10-04 我在这里**先写错过一版**：把 ATT_BAND_H 写成
#    `ATT_H + ATT_GAP_TOP + ATT_GAP_BOT`（=54），等于把底下那 8px 也算成条占的 ——
#    那 8px 本来就在，重复扣一次之后条底落在 322 而槽顶在 338，中间空出 16px。
#    `_attgeomprobe.py` 的 ⑥（路由自洽）当场报红。**那 8px 不该进 ATT_BAND_H。**
ATT_GAP_BOT  = INPUT_Y0 - BODY_Y1                         # = 8
# 条**从内容区手里拿走**的高度 = 只有条本身 + 它上面那条缝。
ATT_BAND_H   = ATT_H + ATT_GAP_TOP                        # = 46
ATT_CHIP_W   = 128             # chip 宽（D5 只定了高；128 放得下 32 缩略图 + 一行截断名 + 删除叉）
ATT_CHIP_GAP = 6               # chip 之间的间隔
ATT_PAD_X    = PAD_X           # 条左右内边距，和别处同一个 16
ATT_X_D      = 16              # 删除叉的**命中方块**边长（画出来的叉比它小）
ATT_X_INSET  = 2               # 删除叉离 chip 右上角的距离
ATT_SCROLL_H = 4               # 横向滚动条的高（排不下才画）


def att_h(n=0):
    """预览条从内容区手里拿走的高度。**0 个附件 ⇒ 0，一点地方都不占。**"""
    return float(ATT_BAND_H) if int(n) > 0 else 0.0


def body_y0(h=PANEL_H):
    """短屏省去任务摘要一行，保留范围、暂停与分页。"""
    return 116 if h < 480 else BODY_Y0


def body_y1(dh=0.0, att_n=0, actions=False, h=PANEL_H):
    """内容区**底边**的面板局部 y。★ 这是它的唯一正本，谁都不许再算一遍。

    内容区是"输入区往上吃"这件事的**受害者**：输入区抢走 dh，它的底边就抬 dh。
    第 19 轮起多了一个吃它的东西：**附件预览条**（拿走 `att_h`）。
    两个都是"从内容区身上割走一块"，所以都减在这一个式子里。

    写成一个函数而不是让各处各减一次，理由和第 638 行 `input_text_rect` 那段
    一模一样 —— 算两遍就会漂移，而这里的漂移表现为"内容被裁在半个像素上"，
    比输入框那处更难看出来。

    `att_n` 有默认值 0 ⇒ **没挂附件时行为和以前逐字节相同**，
    既有探针（`_growprobe.py` / `_scrollprobe.py`）一次都不用改。
    """
    return BODY_Y1 + float(h) - PANEL_H - max(0.0, float(dh)) - att_h(att_n) - (36 if actions else 0)


def dh_max(att_n=0, actions=False, h=PANEL_H):
    """dh 的上限（逻辑像素）。由**内容区最低高度**倒推，和球在屏幕哪儿无关。

    ⚠️ 第 16 轮这个上限是 `_panel_h_max() - PANEL_H_PX`，要现算屏高和球位
       （"往上长不能顶出屏幕"）。这一轮面板高度恒定，**球位不再参与** ——
       顺带把 `_growprobe.py` 里那段"球必须摆低否则假红"的环境预检也一起作废了。

    第 19 轮起预览条也占内容区的地方 ⇒ 挂了附件时输入框能长的上限相应变小。
    这**不是**额外加的限制，是同一条式子推出来的：内容区最低留 BODY_MIN_H。
    """
    return max(0.0, body_y1(0, att_n, actions, h) - body_y0(h) - (40 if h < 480 else BODY_MIN_H))


def att_band_rect(dh=0.0, att_n=0, h=PANEL_H):
    """预览条的**面板局部**矩形。槽顶 = INPUT_Y0 - dh，条贴在它正上方。

    路由：槽顶 - ATT_GAP_BOT = 条底；条底 - ATT_H = 条顶；
          条顶 - ATT_GAP_TOP = 内容区底边（正是 `body_y1`）。三处对得上，
          所以这条带子和内容区**不会**在中间留缝或者压上。
    """
    if int(att_n) <= 0:
        return QRectF()
    top = body_y1(dh, att_n, h=h) + ATT_GAP_TOP
    return QRectF(0.0, top, float(PANEL_W), float(ATT_H))


def att_view_rect(dh=0.0, att_n=0, h=PANEL_H):
    """条的**可视区**（左右各让开 ATT_PAD_X）。横向滚动只在这个矩形里发生。"""
    b = att_band_rect(dh, att_n, h)
    if b.isEmpty():
        return QRectF()
    return QRectF(b.left() + ATT_PAD_X, b.top(),
                  b.width() - 2 * ATT_PAD_X, b.height())


def att_content_w(n):
    """条里所有 chip 排起来的总宽（含间隔）。横向夹取和滚动条都吃它。"""
    n = int(n)
    if n <= 0:
        return 0.0
    return n * ATT_CHIP_W + (n - 1) * ATT_CHIP_GAP


def att_max_scroll(dh=0.0, att_n=0, h=PANEL_H):
    """横向最多能滚多少。排得下就是 0（那时滚动条也不画）。"""
    v = att_view_rect(dh, att_n, h)
    if v.isEmpty():
        return 0.0
    return max(0.0, att_content_w(att_n) - v.width())


def att_chip_rect(i, dh=0.0, att_n=0, scroll_px=0.0, h=PANEL_H):
    """第 i 个 chip 的面板局部矩形（已含横向滚动偏移）。

    ⚠️ 滚出可视区的 chip **照样返回真实矩形**（可能是负 x）——
       由调用方 `setClipRect` 裁掉，**不在这里夹**。夹的话 chip 会"贴"在
       视口边上不动，看上去像粘住了。
    """
    v = att_view_rect(dh, att_n, h)
    if v.isEmpty():
        return QRectF()
    x = v.left() + i * (ATT_CHIP_W + ATT_CHIP_GAP) - max(0.0, float(scroll_px))
    return QRectF(x, v.top(), float(ATT_CHIP_W), float(ATT_H))


def att_del_rect(i, dh=0.0, att_n=0, scroll_px=0.0, h=PANEL_H):
    """第 i 个 chip 上**删除叉**的命中方块（比画出来的叉大，留容错）。"""
    c = att_chip_rect(i, dh, att_n, scroll_px, h)
    if c.isEmpty():
        return QRectF()
    return QRectF(c.right() - ATT_X_D - ATT_X_INSET, c.top() + ATT_X_INSET,
                  float(ATT_X_D), float(ATT_X_D))


def att_hit_index(pos, dh=0.0, att_n=0, scroll_px=0.0, h=PANEL_H):
    """面板局部点 `pos` 落在第几个 chip 上；不在条里返回 -1。

    ⚠️ 只认**落在可视区里**的 chip：一个滚出去的 chip 的矩形可能仍然覆盖这个点
       （它们只是被裁掉了、并没有消失），不夹的话会在空白处"删掉看不见的那个"。
    """
    v = att_view_rect(dh, att_n, h)
    if v.isEmpty() or not v.contains(pos):
        return -1
    for i in range(int(att_n)):
        if att_chip_rect(i, dh, att_n, scroll_px, h).contains(pos):
            return i
    return -1


SCROLL_NOTCH_LINES = 3         # 滚轮一格滚几行（Windows 默认值；别写死像素）


def scroll_notch_px():
    """滚轮**一格**对应多少逻辑像素。

    按**行高**换算而不是写死一个数（以前那种 `-dy / 120 * 60`）：字号一改，
    写死的像素就跟内容对不上了 —— 表现为"滚一格跳半行"，文字停在两行中间。
    Windows 自己的默认就是 3 行/格，这里对齐它。
    """
    return SCROLL_NOTCH_LINES * QFontMetricsF(body_font()).lineSpacing()


CHIP_H, CHIP_GAP = 44, 8
CHIP_Y0 = 334
SECTION_CY = 312

# 顶栏图标（水平中心，逻辑像素）。y 一律 MID_Y。
# 最右那个 308 是**着色器画的**关闭 ✕，这里不画 —— 两边都画就成了画两遍。
BAR_LEFT = [("pin", 34), ("history", 94)]

CLOSE_X = PANEL_W - 22

TOOL_TAIL = 38                 # 圆形工具按钮离输入槽底边保留完整内边距

# ==================== 配色 ====================
# 玻璃自己的强调色是着色器里的 vec3(0.82, 0.90, 1.00)（冷白）。
# 内容全部用同一个冷白，只变 alpha —— 不引入第二个色相，否则玻璃和内容会打架。
_COOL = (209, 230, 255)
# 凹槽用的冷黑，和着色器里球心那层暗底 vec3(0.06, 0.08, 0.12) **同一个色**。
# 所以"陷进去"的那块跟玻璃自己的暗部是一族，不会看着像贴了张黑纸上去。
_DARK = (15, 20, 31)


def W(alpha):
    """冷白 × alpha。画**字和图标**用它。"""
    return QColor(_COOL[0], _COOL[1], _COOL[2], int(round(alpha * 255)))


def D(alpha):
    """冷黑 × alpha。画**凹槽**用它 —— 见下面那张层次表。"""
    return QColor(_DARK[0], _DARK[1], _DARK[2], int(round(alpha * 255)))


# ---------- 层次表（第五轮：色块分不出层，就是栽在这上面） ----------
# 面板里所有"色块"只能从下面这几级里挑，**不准再写裸的 W(0.xx)**。
#
# 上一版九个色块散在九个地方各写各的：槽 0.06 / 输入容器 0.07 / 胶囊 0.08 /
# 描边 0.10 / 按钮 0.10 / 气泡 0.12 —— 五种元素挤在 0.06~0.12 这 6 个百分点里，
# 眼睛分不出 2% 的差；更糟的是**槽（0.07）比槽里装的胶囊（0.08）还淡**，
# 父子关系整个是反的，看着就是一块糊在一起的灰板。
#
# 这一版把层次显式化：以**面板底**为 0 级，往下一个凹槽级、往上三个凸起级。
#
# ⚠️ **下面最后一列不是屏上真值，别拿它挑颜色、也别把它当"量过的"交出去。**
#    2026-09-25 核实：`_hierprobe.py` 是读现成的 `_panel_bg.png`、用
#    `QImage` + `QPainter` + `pixelColor` **离线**画的（见该脚本 `:35` / `:46`），
#    **从没经过窗口合成**。而本文件末尾那节（「⚠️ 半透明内容在屏上的实际合成」）
#    2026-09-24 屏上实测的结论正是：**屏上不存在那组数**。
#    ⇒ 这一列只在"跟同一张离线图上的别的色卡比大小"这件事上有效；
#      **绝对值（61.0 / 98.3 / …）在屏上不成立**，屏上要按末尾那条屏上律反解。
#    ⇒ 早先这里写的是"在**真玻璃上**量出来的，不是估的" —— 那句话是错的，
#      **别再写回来**。底是真玻璃的（`_panel_bg.png` 确实是实拍），
#      **但色卡贴上底的那一步是离线的**，错就错在这一步。
#
#   级        用途                                 alpha      离线灰阶（非屏上）
#   sunk      槽：tab 轨道 / 输入框 / 滚动条槽       冷黑 0.26   61.0（−13.8）
#   （0 级）  面板底 = 玻璃 + 灰底板本身，不画        ——          74.8
#   card      卡片：用户气泡 / 步骤圆圈 / 两个胶囊    冷白 0.13   98.3（+23.5）
#   btn       次级按钮 / 选中的 tab                 冷白 0.22  113.3（+15.0）
#   primary   主按钮：发送                          冷白 0.38  134.9（+21.6）
#
#   chip      快捷胶囊（空态那三个）—— **第六轮单独拆出来的**，见下面那段
#   chip_edge 快捷胶囊的 1px 描边
#
# 关键在 sunk 那一级**用冷黑不用冷白**：加法白只能表示"浮起来"，表示不了
# "陷下去"。明暗方向相反之后，槽和卡片的分界不再靠"亮几个百分点"，
# 而是一眼就能看出来 —— 这是这一版和"只把白阶梯拉大"最大的区别。
#
# 对照着看：上一版（全是加法白）量出来槽→卡片只差 6.8、卡片→按钮只差 3.0，
# 而"只把白阶梯拉大"那套把卡片提亮之后**分段 tab 的轨道反而看不见了**
# （轨道没法跟着往上提，再提面板就发白、字就糊）。三套的对照图和数字见
# `python -u _hierprobe.py` 的输出。
#
# 改的时候**连着一起改**，别只动一格：相邻两级差不到 12 灰阶就又分不出了。
# 改完重跑 `_hierprobe.py` 看量出来的数，别凭感觉。
THEME = {
    "sunk":      ("dark", 0.26),
    "sunk_edge": ("dark", 0.40),   # 槽壁：比槽底再深一点，读作"井沿的阴影"
    "card":      ("light", 0.13),
    "card_edge": ("light", 0.15),
    "btn":       ("light", 0.22),
    "primary":   ("light", 0.38),
    # 快捷胶囊单独一级（第六轮）。**它原来是跟气泡/步骤圆圈共用 card 的** ——
    # 拆出来是因为用户要把这三个改深，而 card 那一级还管着用户气泡、步骤圆圈、
    # "对话/更多"两个胶囊，动 card 会连它们一起改，用户明确说了只动快捷胶囊。
    #
    # 深填充 + **亮**描边（用户 2026-09-24 选的 A 套）。为什么描边不是深色：
    # 见本文件末尾"⚠️ 半透明内容在屏上的实际合成"那一节 —— 同色相深浅描边
    # 的分离度 = 13.3 ×(描边a − 填充a)，填充 0.55 / 描边推到满 1.0 也只差 6 灰阶，
    # 1px 宽上分不出来，等于没描。所以描边改用冷白，靠**明暗方向相反**拉开。
    #
    # 描边 a=0.50 是**量出来的**，不是挑的。屏上实测（亮壁纸，面板底 89.0、
    # 填充 25.6）—— 判据是"描边要比面板亮，否则读作暗缝"：
    #
    #     a=0.28   峰值 77.2   比面板 **暗 11.8**   ❌ 暗缝，看不见（我最初报的错值）
    #     a=0.40   峰值 96.5   只高 7.4            ❌ 贴住面板
    #     a=0.50   峰值 113.3  高 **24.2**         ✅ 选它
    #     a=0.60   峰值 129.3  高 40.3             ✅ 但偏亮，像描了一圈光
    #
    # 峰值行是部分覆盖率读数（1.35 设备像素宽的线摊在两行上），所以低于描边
    # 本身的颜色（0.50 时本身是 129.8）。要看的是峰值，那才是眼睛看到的那条。
    "chip":      ("dark", 0.55),
    "chip_edge": ("light", 0.50),
}


def _surf(level):
    """按层次名取"面"的颜色。画色块**一律**走这里，不要绕过去直接 W/D。"""
    how, a = THEME[level]
    return D(a) if how == "dark" else W(a)


A_TEXT = 0.92      # 正文 / 主图标
A_SECOND = 0.74    # 次级图标
A_TAB_OFF = 0.62   # 未选中的 tab 文字
A_LABEL = 0.62     # 小节标签
A_PLACE = 0.58     # 占位文字
A_DIV = 0.08       # 分隔线（是线不是块，不占层次表里的级）

FAMILY = "Microsoft YaHei UI"

FONT_TITLE = 22
FONT_BODY = 16
FONT_LABEL = 13    # 辅助标签退一层，正文保持 16px
CHAT_OPERATION = 'operation'
FONT_OPERATION = 12
COLOR_OPERATION = '#a6adb6'

# ==================== 演示数据 ====================
# 本轮没有 AI，内容全是写死的样例。改文案只改这一处。
# 用户屏幕上的东西（报错、命令行）不算 W4-2 说的"技术术语" —— 那正是要解释的对象。
SAMPLE = {
    "section_empty": "你可以这样开始",
    "chips": [
        ("capture", "这个界面可以做什么？"),
        ("capture", "我遇到了报错，帮我看看"),
        ("select", "解释我框选的内容"),
    ],
    "tabs": ["对话", "步骤"],
    # 内容区的可视高度只有 178，样例对话刻意压到刚好放得下 —— 长了会被下边界裁掉，
    # 那是"可滚动"的表现，但出静帧的时候看不见选项，反而看不出 PRD §4.2 那个多选长什么样。
    "chat": [
        ("user", "这个报错我该怎么办？", None),
        ("ai", "你缺一个编译用的工具，装上就好。", None),
        ("ask", "", ["帮我装一个", "换个不用装的版本", "先放着不管"]),
    ],
    "steps": [
        (1, "打开开始菜单，搜「Visual Studio 生成工具」", True),
        (2, "点下载，装的时候勾上「使用 C++ 的桌面开发」", True),
        (3, "装完回到这里，重新运行刚才那条命令", False),
        (4, "看到 Successfully installed 就是好了", False),
    ],
    "loading": "正在看你的屏幕…",
    "placeholder": "输入你想问的问题…",
    "mode": "对话",
    "more": "更多",
}

# 装载机：照 uiverse.io/catraco/soft-bobcat-43
LOADER_CELL = 12       # 单格边长
LOADER_GAP = 2
LOADER_DELAY = (0.0, 0.150, 0.150, 0.280)   # 四格的相位延迟（秒）
LOADER_PERIOD = 1.0    # 0.5s 一段 × alternate = 整周期 1.0 秒


# ==================== 小工具 ====================


def _font(px, bold=False):
    f = QFont(FAMILY)
    f.setPixelSize(px)          # 逻辑像素。W3-5 的下限就在这里守
    if bold:
        f.setWeight(QFont.Weight.DemiBold)
    return f


def _text(p, rect, s, px, color, align=Qt.AlignmentFlag.AlignCenter, bold=False,
          wrap=False):
    """画一行（或一段）字。

    wrap=False 时 drawText **不折行、直接横向裁掉**：量高度用的是折行后的
    boundingRect，画的时候不折，结果就是"看着留够了高度，字却被切在半路"。
    凡是可能超过一行的都要传 wrap=True。
    """
    p.setFont(_font(px, bold))
    p.setPen(QPen(color))
    flags = int(align)
    if wrap:
        flags |= int(Qt.TextFlag.TextWordWrap)
    p.drawText(rect, flags, s)


def _text_at(p, cx, cy, s, px, color, align=Qt.AlignmentFlag.AlignCenter, bold=False):
    """以 (cx, cy) 为中心画一行字。宽高给足，靠对齐把字摆正。"""
    f = _font(px, bold)
    fm = QFontMetricsF(f)
    w = fm.horizontalAdvance(s) + 4
    h = fm.height()
    _text(p, QRectF(cx - w / 2, cy - h / 2, w, h), s, px, color, align, bold)


def _round(p, x, y, w, h, r, fill=None, stroke=None, sw=1.0):
    p.setPen(QPen(stroke, sw) if stroke is not None else Qt.PenStyle.NoPen)
    p.setBrush(fill if fill is not None else Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(x, y, w, h), r, r)


def _line(p, x0, y0, x1, y1, color, sw=1.6):
    p.setPen(QPen(color, sw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(x0, y0), QPointF(x1, y1))


# ==================== 图标 ====================
# 全部用 QPainter 现画，不用任何位图资源。
# 每个函数签名统一 (p, cx, cy, s, color)，以 (cx, cy) 为中心、边长 s 的方框内作画。


def ic_pin(p, cx, cy, s, c):
    """钉住：图钉。

    第一版画的是「一个圆 + 一根杆」，在 18 像素上一眼看成放大镜 —— 圆是镜片、
    杆是手柄。改成宽帽 + 上宽下窄的身 + 细针，这个组合没有第二种读法。
    """
    k = s * 0.5
    p.setPen(QPen(c, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawLine(QPointF(cx - k * 0.66, cy - k * 0.62),
               QPointF(cx + k * 0.66, cy - k * 0.62))
    body = QPainterPath()
    body.moveTo(cx - k * 0.40, cy - k * 0.62)
    body.lineTo(cx + k * 0.40, cy - k * 0.62)
    body.lineTo(cx + k * 0.20, cy + k * 0.16)
    body.lineTo(cx - k * 0.20, cy + k * 0.16)
    body.closeSubpath()
    p.drawPath(body)
    _line(p, cx, cy + k * 0.16, cx, cy + k * 0.84, c, 1.5)


def ic_history(p, cx, cy, s, c):
    """历史：一个表盘 + 指针。"""
    p.setPen(QPen(c, 1.6))
    p.setBrush(Qt.BrushStyle.NoBrush)
    k = s * 0.5
    p.drawEllipse(QPointF(cx, cy), k * 0.72, k * 0.72)
    _line(p, cx, cy, cx, cy - k * 0.42, c, 1.6)
    _line(p, cx, cy, cx + k * 0.36, cy + k * 0.10, c, 1.6)


def ic_capture(p, cx, cy, s, c):
    """全屏截图：四个角括号。截图/框选最通用的写法。"""
    p.setPen(QPen(c, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    k = s * 0.5
    arm = k * 0.42
    for sx in (-1, 1):
        for sy in (-1, 1):
            x, y = cx + sx * k * 0.78, cy + sy * k * 0.78
            p.drawLine(QPointF(x, y), QPointF(x - sx * arm, y))
            p.drawLine(QPointF(x, y), QPointF(x, y - sy * arm))


def ic_placeholder(p, cx, cy, s, c):
    """占位：一个空的圆角方框，标出"以后有内容再填"。"""
    k = s * 0.5
    side = k * 1.30
    _round(p, cx - side / 2, cy - side / 2, side, side, 4, None, c, 1.4)


def ic_gear(p, cx, cy, s, c):
    """设置：齿轮。外圈 8 个齿 + 中间一个孔（奇偶填充挖空）。"""
    k = s * 0.5
    r_out, r_in, r_hole = k * 0.86, k * 0.60, k * 0.26
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    # 外轮廓：64 个采样点，每 8 个点是一个齿 —— 前 4 个抬到 r_out，后 4 个压回 r_in
    first = True
    for i in range(65):
        a = math.radians(i * 360.0 / 64.0 - 90.0)
        rr = r_out if (i % 8) < 4 else r_in
        pt = QPointF(cx + rr * math.cos(a), cy + rr * math.sin(a))
        path.moveTo(pt) if first else path.lineTo(pt)
        first = False
    path.closeSubpath()
    path.addEllipse(QPointF(cx, cy), r_hole, r_hole)
    # 描边而不是填充：顶栏其余图标都是描边的，实心齿轮在这排里显得比别人重一档
    p.setPen(QPen(c, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)


def ic_plus(p, cx, cy, s, c):
    k = s * 0.5
    _line(p, cx - k * 0.72, cy, cx + k * 0.72, cy, c, 1.8)
    _line(p, cx, cy - k * 0.72, cx, cy + k * 0.72, c, 1.8)


def ic_mic(p, cx, cy, s, c):
    """语音：胶囊话筒 + 下面的 U 形托 + 底座。

    话筒本体必须**填充**。描边的胶囊在 28 像素的圆里就是一个小「0」，
    托和杆再细一点，整组读不出是话筒。填充之后轮廓立刻出来了。
    """
    k = s * 0.5
    _round(p, cx - k * 0.36, cy - k * 0.94, k * 0.72, k * 1.18, k * 0.36, c)
    p.setPen(QPen(c, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = k * 0.72
    p.drawArc(QRectF(cx - r, cy - k * 0.24, 2 * r, 2 * r * 0.94),
              int(200 * 16), int(140 * 16))
    _line(p, cx, cy + k * 0.68, cx, cy + k * 0.96, c, 1.6)


def ic_send(p, cx, cy, s, c):
    """发送：纸飞机。"""
    k = s * 0.5
    path = QPainterPath()
    path.moveTo(cx - k * 0.80, cy - k * 0.56)
    path.lineTo(cx + k * 0.84, cy)
    path.lineTo(cx - k * 0.80, cy + k * 0.56)
    path.lineTo(cx - k * 0.42, cy)
    path.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c)
    p.drawPath(path)


def ic_chevron(p, cx, cy, s, c):
    k = s * 0.5
    _line(p, cx - k * 0.18, cy - k * 0.40, cx + k * 0.22, cy, c, 1.7)
    _line(p, cx + k * 0.22, cy, cx - k * 0.18, cy + k * 0.40, c, 1.7)


def ic_select(p, cx, cy, s, c):
    """重新框选：一个虚框 + 四个角点。和"截图"的角括号区分开。"""
    k = s * 0.5
    side = k * 1.30
    p.setPen(QPen(c, 1.5, Qt.PenStyle.DashLine))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRect(QRectF(cx - side / 2, cy - side / 2, side, side))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c)
    for sx in (-1, 1):
        for sy in (-1, 1):
            p.drawEllipse(QPointF(cx + sx * side / 2, cy + sy * side / 2), 1.6, 1.6)


def ic_resume(p, cx, cy, s, c):
    """接着上次：一个回头的箭头（撤销那套写法）。"""
    k = s * 0.5
    r = k * 0.66
    p.setPen(QPen(c, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r), int(120 * 16), int(280 * 16))
    # 箭头：在弧的起点（120°）上画两笔
    a = math.radians(120)
    hx, hy = cx + r * math.cos(a), cy - r * math.sin(a)
    _line(p, hx, hy, hx - k * 0.34, hy + k * 0.06, c, 1.6)
    _line(p, hx, hy, hx + k * 0.02, hy - k * 0.36, c, 1.6)


def ic_check(p, cx, cy, s, c):
    k = s * 0.5
    _line(p, cx - k * 0.48, cy + k * 0.02, cx - k * 0.12, cy + k * 0.38, c, 1.8)
    _line(p, cx - k * 0.12, cy + k * 0.38, cx + k * 0.50, cy - k * 0.38, c, 1.8)


ICONS = {"pin": ic_pin, "history": ic_history, "capture": ic_capture,
         "placeholder": ic_placeholder, "gear": ic_gear, "plus": ic_plus,
         "mic": ic_mic, "send": ic_send, "chevron": ic_chevron,
         "select": ic_select, "resume": ic_resume, "check": ic_check}


def _icon(p, name, cx, cy, s, color):
    ICONS[name](p, cx, cy, s, color)


# ==================== 各段 ====================


def _paint_topbar(p, st):
    _text(p, QRectF(PAD_X, 8, 70, 28), '指路', 20, W(.94),
          Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, bold=True)
    pin = task_control_rect('pin')
    pinned = st.get('panel_pinned', False)
    _round(p, pin.x(), pin.y(), pin.width(), pin.height(), 10,
           W(.14 if pinned else .025))
    _icon(p, 'pin', pin.center().x(), pin.center().y(), 18, W(.96 if pinned else .72))
    more = task_control_rect('more')
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(W(A_SECOND))
    for dx in (-6, 0, 6):
        p.drawEllipse(QPointF(more.center().x() + dx, MID_Y), 1.5, 1.5)
    records = task_control_rect('records')
    _icon(p, 'gear', records.center().x(), MID_Y, 18, W(A_SECOND))


def _paint_divider(p):
    # 顶栏保持留白；分隔线只用于任务与正文之间。
    pass


def _paint_title(p):
    _text_at(p, PANEL_W / 2, TITLE_CY, "有什么我能帮你的吗？",
             FONT_TITLE, W(A_TEXT), bold=True)


def task_control_rect(action, h=PANEL_H):
    """任务头部的绘制与命中共用几何，不挤占回答区。"""
    if h < 480:
        compact = {'scope': QRectF(PAD_X, 44, 146, 28),
                   'delegate': QRectF(172, 44, 116, 28),
                   'pause': QRectF(294, 44, 66, 28),
                   'chat': QRectF(PAD_X, 76, 170, 30),
                   'steps': QRectF(190, 76, 170, 30)}
        if action in compact:
            return compact[action]
    if action == 'pin':
        return QRectF(144, 8, 28, 28)
    if action == 'scope':
        return QRectF(PAD_X, 54, 164, 36)
    if action == 'pause':
        return QRectF(RIGHT - 66, 112, 66, 32)
    if action == 'delegate':
        return QRectF(194, 54, 166, 36)
    if action == 'end':
        return QRectF()
    if action == 'more':
        return QRectF(178, 8, 28, 28)
    if action == 'return':
        return QRectF()
    if action == 'records':
        return QRectF(212, 8, 28, 28)
    if action == 'text_only':
        return QRectF(248, 8, 84, 28)
    if action in ('chat', 'steps'):
        half = (RIGHT - PAD_X) / 2
        return QRectF(PAD_X + (half if action == 'steps' else 0), TAB_Y0, half, TAB_Y1 - TAB_Y0)
    if action in ('clip', 'attach'):
        return QRectF(RIGHT - (186 if action == 'clip' else 140), h - TOOL_TAIL - 20, 40, 40)
    if action == 'send':
        return QRectF(RIGHT - 48, h - TOOL_TAIL - 20, 40, 40)
    if action == 'voice':
        return QRectF(RIGHT - 94, h - TOOL_TAIL - 20, 40, 40)
    if action == 'cancel_voice':
        return QRectF(PAD_X + 8, h - TOOL_TAIL - 16, 96, 32)
    if action == 'toggle_follow':
        return QRectF(PAD_X + 10, h - TOOL_TAIL - 14, 118, 28)
    if action.startswith('starter') and action[-1:] in ('0', '1', '2'):
        return QRectF(PAD_X, CHIP_Y0 + int(action[-1]) * (CHIP_H + CHIP_GAP) - (BODY_Y0 - body_y0(h)),
                      BODY_X1 - PAD_X, CHIP_H)
    return QRectF()


def task_control_at(pos, h=PANEL_H, scroll_px=0.0):
    for action in ('scope', 'pause', 'delegate', 'more', 'return', 'records', 'text_only', 'chat', 'steps', 'send',
                   'voice', 'clip', 'attach', 'cancel_voice', 'starter0', 'starter1', 'starter2'):
        rect = task_control_rect(action, h)
        if action.startswith('starter'):
            rect.translate(0, -scroll_px)
        if rect.contains(pos):
            return action
    return None


def _paint_task_controls(p, st):
    state = st.get('task_controls')
    if state is None:
        _paint_title(p)
        return
    h = st.get('panel_h', PANEL_H)
    scope = task_control_rect('scope', h)
    pause = task_control_rect('pause', h)
    _round(p, scope.x(), scope.y(), scope.width(), scope.height(), 9, D(.22), W(.12))
    _round(p, pause.x(), pause.y(), pause.width(), pause.height(), 9,
           W(.15 if state.get('pause_enabled') else .04), W(.08))
    scope_label = '当前主屏' if state.get('screen_scope') == 'screen' else '当前窗口'
    _icon(p, 'capture', scope.left() + 16, scope.center().y(), 13,
          W(A_SECOND if state.get('scope_enabled') else .3))
    _text(p, scope.adjusted(26, 0, -20, 0), scope_label,
          14, W(A_TEXT if state.get('scope_enabled') else .3))
    cy = scope.center().y()
    _line(p, scope.right() - 17, cy - 2, scope.right() - 13, cy + 2, W(A_SECOND), 1.2)
    _line(p, scope.right() - 13, cy + 2, scope.right() - 9, cy - 2, W(A_SECOND), 1.2)
    mode = task_control_rect('delegate', h)
    if state.get('mode_enabled', state.get('delegate_enabled')):
        _round(p, mode.x(), mode.y(), mode.width(), mode.height(), 9, W(.07), W(.10))
    label = state.get('mode_label', '由你操作')
    text_rect = mode.adjusted(0,0,-12,0) if state.get('mode_enabled', state.get('delegate_enabled')) else mode
    _text(p, text_rect, label, 14, W(A_SECOND))
    if state.get('mode_enabled', state.get('delegate_enabled')):
        _line(p, mode.right()-15, cy-4, mode.right()-11, cy, W(A_SECOND), 1.2)
        _line(p, mode.right()-11, cy, mode.right()-15, cy+4, W(A_SECOND), 1.2)
    _text(p, pause, state.get('pause_label', '暂停'), 14,
          W(A_TEXT if state.get('pause_enabled') else .3))
    if h < 480:
        return
    title = str(state.get('task_title') or '有什么我能帮你的吗？')
    title_rect = QRectF(PAD_X, 105, RIGHT - PAD_X - 80, 28)
    title = QFontMetricsF(_font(18, True)).elidedText(title, Qt.TextElideMode.ElideRight,
                                                   title_rect.width())
    _text(p, title_rect, title, 18, W(A_TEXT),
          Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, bold=True)
    _text(p, QRectF(PAD_X, 136, RIGHT - PAD_X - 78, 24), state.get('status', '未观察'),
          13, W(A_SECOND), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


def feedback_button_rect(action, dh=0.0, att_n=0, actions=None, h=PANEL_H):
    keys = list(actions or {})
    if action not in keys:
        return QRectF()
    width = (RIGHT - PAD_X - 6 * (len(keys) - 1)) / len(keys)
    return QRectF(PAD_X + keys.index(action) * (width + 6),
                  body_y1(dh, att_n, h=h) - 30, width, 30)


def feedback_action_at(pos, dh=0.0, att_n=0, actions=None, h=PANEL_H):
    for action in actions or {}:
        if feedback_button_rect(action, dh, att_n, actions, h).contains(pos):
            return action
    return None


def _paint_feedback_actions(p, st):
    actions = st.get('task_actions', {})
    for action, enabled in actions.items():
        rect = feedback_button_rect(action, st.get('dh', 0), st.get('att_n', 0), actions, st.get('panel_h', PANEL_H))
        hot = st.get('hover_action') == action
        pressed = st.get('pressed_action') == action
        _round(p, rect.x(), rect.y(), rect.width(), rect.height(), 12,
               W(.21 if pressed else .13 + .05 * st.get('hover_amount', 1) if hot else .13) if enabled else W(.04),
               W(.18 if hot else .06))
        label = ('重新回答' if action == 'refresh' and (st.get('task_controls') or {}).get('scope') == 'text'
                 else FEEDBACK_LABELS[action])
        _text(p, rect, label, FONT_BODY, W(A_TEXT if enabled else .3))


def _paint_tabs(p, st):
    on = 1 if st["tab"] == 1 else 0
    half = (RIGHT - PAD_X) / 2
    tab = task_control_rect('chat', st.get('panel_h', PANEL_H))
    y0, y1 = tab.top(), tab.bottom()
    _line(p, PAD_X, y0, RIGHT, y0, W(.10), 1)
    _line(p, PAD_X, y1, RIGHT, y1, W(.10), 1)
    _line(p, PAD_X + on * half, y1, PAD_X + (on + 1) * half, y1,
          QColor(100, 213, 231, 220), 2)
    for i, name in enumerate(SAMPLE["tabs"]):
        _text_at(p, PAD_X + half * (i + 0.5), (y0 + y1) / 2, name,
                 FONT_BODY, QColor(113, 221, 235) if i == on else W(A_TAB_OFF))


def _clip_body(p, fn, y1=BODY_Y1, scroll_px=0.0):
    """把内容画进内容区这一格，施加滚动偏移，返回内容实际占的总高。

    ★ 滚动偏移**只在这里加**（四个状态共用这一处，第 17 轮）。若改成在每个
      `_body_*` 里各加一遍，四处 y 起点要分别改 —— 迟早漏一处，而漏的那一处
      表现为"滚起来的时候别的都对、就这一态不动"，一眼看不出根因。

    ⚠️ 两句的顺序不能反：**先 setClipRect 再 translate**。反过来裁剪框会跟着
      内容一起平移，等于没裁 —— 内容会画到输入槽上去。
    """
    view = max(0.0, float(y1) - BODY_Y0)
    p.save()
    p.setClipRect(QRectF(0, BODY_Y0, PANEL_W, view))
    p.translate(0, -float(scroll_px))
    end_y = fn()
    p.restore()
    if end_y is None:
        return view
    return max(0.0, float(end_y) - BODY_Y0)


def _paint_body(p, st):
    """画内容区。返回内容实际占的总高（逻辑像素），滚动夹取和滚动条都吃它。"""
    kind   = st["kind"]
    if st.get('native_body') and kind in ('chat', 'steps'):
        return 0
    # ★ 内容区底边要**同时**减去 dh 和预览条 —— 只减 dh 的话，挂了附件之后
    #   内容会被画到预览条底下去（滚动条也会跟着错位）。两个量都从 body_y1 走。
    y1     = body_y1(st.get("dh", 0.0), st.get("att_n", 0), st.get('task_actions'), st.get('panel_h', PANEL_H))
    scroll = st.get("scroll_px", 0.0)
    voice = (st.get('task_controls') or {}).get('voice_state', 'idle')
    if kind == 'empty' and voice != 'idle':
        hint = ('请说一句，说完会自动停止。\n也可以点方块结束或取消录音。' if voice == 'recording'
                else '正在转成文字…\n完成后可检查、修改，再发送。')
        _text(p, QRectF(PAD_X, BODY_Y0, BODY_X1 - PAD_X, max(30,y1-BODY_Y0)),
              hint, FONT_BODY, W(A_SECOND), wrap=True)
        content_h = y1
    elif kind == "empty":
        content_h = _clip_body(p, lambda: _body_empty(p, st.get("chips", 1.0)), y1, scroll)
    elif kind == "chat":
        # ★ 2026-10-08（接 AI）：`chat`/`steps` 两个键是**真内容**的入口，缺省 None
        #   ⇒ 两个 `_body_*` 自己回落到 `SAMPLE` 的样例（见它们各自的说明）。
        content_h = _clip_body(p, lambda: _body_chat(p, st.get("chat")), y1, scroll)
    elif kind == "steps":
        content_h = _clip_body(p, lambda: _body_steps(p, st.get("steps"), st.get('completion', '')), y1, scroll)
    elif kind == "loading":
        label = (st.get('task_controls') or {}).get('status') or SAMPLE['loading']
        content_h = _clip_body(p, lambda: _body_loading(p, st.get("t", 0.0), y1,label), y1, scroll)
    else:
        content_h = max(0.0, y1 - BODY_Y0)
    _paint_scrollbar(p, st, y1, content_h)
    return content_h


def _body_empty(p, chips=1.0):
    """空态：小节标签 + 四颗快捷胶囊。返回内容底边（面板局部 y）。

    `chips` ∈ [0,1] 是**这块引导的显形程度**（第 17 轮需求①）。用户一开口打字，
    它就往 0 走 —— 「推荐指令提示区在用户开始输入文字后即视为已完成引导使命，
    应自动收起」。收起的是**整块**（连"你可以这样开始"那句小节标签一起）：
    留一句光秃秃的标题在那儿，读起来像坏了，不像收起。

    行业做法一致：建议胶囊（starter chips）只在**静止态**渲染 —— 线程为空、
    输入框为空、没有在跑（MUI X Chat `ChatSuggestions`、elizaOS、Chromium
    会话启动器都是这一条）。开始打字就整体撤掉。
    """
    k = min(1.0, max(0.0, float(chips)))
    if k <= 0.001:
        return BODY_Y0                     # 收干净：既不画，也不占内容高
    op = p.opacity()
    p.setOpacity(op * k)
    p.translate(0, (1.0 - k) * -12)        # 顺带往上飘一点，读作"让位给输入"
    _text(p, QRectF(PAD_X, BODY_Y0 + 6, BODY_X1 - PAD_X, 28),
          '想从哪里开始？', 20, W(A_TEXT),
          Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, bold=True)
    _text(p, QRectF(PAD_X, SECTION_CY - 12, BODY_X1 - PAD_X, 24),
          SAMPLE["section_empty"], FONT_LABEL, W(A_LABEL),
          Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    bottom = SECTION_CY + 12
    y = CHIP_Y0
    for name, label in SAMPLE["chips"]:
        _round(p, PAD_X, y, BODY_X1 - PAD_X, CHIP_H, 10,
               D(.30), W(.20), 1.0)
        _icon(p, name, PAD_X + 21, y + CHIP_H / 2, 17, W(.74))
        _icon(p, 'chevron', BODY_X1 - 17, y + CHIP_H / 2, 13, W(.43))
        _text(p, QRectF(PAD_X + 42, y, BODY_X1 - PAD_X - 70, CHIP_H), label,
              FONT_BODY, W(0.88),
              Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, wrap=True)
        bottom = y + CHIP_H
        y += CHIP_H + CHIP_GAP
    p.setOpacity(op)
    return bottom


def _wrapped(p, text, width, px=FONT_BODY):
    """按宽度折行后文字实际占的矩形（相对 0,0）。三个地方都要算这个，抽出来。"""
    fm = QFontMetricsF(_font(px))
    return fm.boundingRect(QRectF(0, 0, width, 1e5),
                           int(Qt.TextFlag.TextWordWrap), text), fm


def _bubble(p, text, top, maxw, right_side, px=FONT_BODY):
    """一个气泡，返回它的高度。右对齐的是用户说的，左对齐的是 AI 说的。"""
    r, fm = _wrapped(p, text, maxw - 24, px)
    w = min(maxw, max(r.width(), fm.horizontalAdvance(text)) + 24)
    h = r.height() + 20
    x = BODY_X1 - w if right_side else PAD_X
    if right_side:
        _round(p, x, top, w, h, 14, _surf("card"))
    _text(p, QRectF(x + 12, top + 10, w - 24, h - 20),
          text, px, W(A_TEXT),
          Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, wrap=True)
    return h


def _body_chat(p, items=None):
    """绘制实际对话并返回内容底边；缺少数据时保持空白，不使用样例。"""
    if items is None:
        items = []
    y = BODY_Y0 + 14
    bottom = y
    for role, text, opts in items:
        if opts == CHAT_OPERATION:
            label = '你' if role == 'user' else '指路'
            line = f'{label}：{text}'
            width = BODY_X1 - PAD_X
            r, fm = _wrapped(p, line, width, FONT_OPERATION)
            h = max(r.height(), fm.height())
            _text(p, QRectF(PAD_X, y, width, h), line, FONT_OPERATION, QColor(COLOR_OPERATION),
                  Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, wrap=True)
            bottom = y + h
            y = bottom + 4
        elif role == "user":
            hh = _bubble(p, text, y, BODY_X1 - PAD_X - 44, True)
            bottom = y + hh
            y += hh + 14
        elif role == "ai":
            _text(p, QRectF(PAD_X, y, BODY_X1 - PAD_X, 18), '指路', FONT_LABEL,
                  W(A_LABEL), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            y += 24
            r, fm = _wrapped(p, text, BODY_X1 - PAD_X)
            h = max(r.height(), fm.height())
            _text(p, QRectF(PAD_X, y, BODY_X1 - PAD_X, h), text, FONT_BODY, W(A_TEXT),
                  Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, wrap=True)
            bottom = y + h
            y += h + 14
        elif role == "ask":
            # 可多选的确认选项（PRD §4.2）。text 为空就只出选项，不再占一行小标题
            if text:
                _text(p, QRectF(PAD_X, y, BODY_X1 - PAD_X, 22), text, FONT_BODY,
                      W(A_TEXT), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                bottom = y + 22
                y += 30
            for o in (opts or []):
                _round(p, PAD_X, y, 14, 14, 4, None, W(0.45), 1.4)
                _text(p, QRectF(PAD_X + 22, y - 3, BODY_X1 - PAD_X - 22, 20), o,
                      FONT_BODY, W(0.82),
                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                bottom = y + 17          # 勾选框 y..y+14、文字 y-3..y+17，取大的那个
                y += 26
            y += 8
    return bottom


def _body_steps(p, items=None, completion=''):
    """绘制实际建议步骤；无建议时说明空态，不使用演示流程。"""
    if items is None:
        items = []
    if completion:
        _text(p, QRectF(PAD_X, BODY_Y0 + 8, BODY_X1 - PAD_X, 26),
              '任务已完成 · 当前画面依据', FONT_LABEL, W(A_SECOND),
              Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        r, fm = _wrapped(p, completion, BODY_X1 - PAD_X)
        height = max(r.height(), fm.height())
        _text(p, QRectF(PAD_X, BODY_Y0 + 42, BODY_X1 - PAD_X, height), completion,
              FONT_BODY, W(A_TEXT), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, wrap=True)
        return BODY_Y0 + 42 + height
    if not items:
        message = '当前没有操作步骤。可以先描述你要完成的任务。'
        rect = QRectF(PAD_X, BODY_Y0 + 16, BODY_X1 - PAD_X, 80)
        _text(p, rect, message, FONT_BODY, W(A_SECOND),
              Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, wrap=True)
        return BODY_Y0 + 96
    _text(p, QRectF(PAD_X, BODY_Y0 + 8, BODY_X1 - PAD_X, 26),
          '建议流程 · 尚未核实完成', FONT_LABEL, W(A_SECOND),
          Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    y = BODY_Y0 + 42
    bottom = y
    for num, text, done in items:
        c = W(A_TEXT if not done else 0.55)
        _round(p, PAD_X, y + 1, 26, 26, 9, _surf("card") if not done else None,
               None if not done else W(0.28), 1.4)
        if done:
            _icon(p, "check", PAD_X + 13, y + 14, 15, W(0.75))
        else:
            _text_at(p, PAD_X + 13, y + 14, str(num), 15, W(0.85))
        r, fm = _wrapped(p, text, BODY_X1 - PAD_X - 40)
        h = max(r.height(), fm.height())
        _text(p, QRectF(PAD_X + 40, y + 2, BODY_X1 - PAD_X - 40, h), text, FONT_BODY, c,
              Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, wrap=True)
        bottom = max(y + 27, y + 2 + h)
        y = bottom + 20
    return bottom


def _loader_k(t):
    """四格各自的动画进度 k ∈ [0,1]。照 CSS 的 alternate 折返。"""
    out = []
    for d in LOADER_DELAY:
        tl = (t - d) % LOADER_PERIOD
        k = tl * 2.0 if tl < 0.5 else (1.0 - tl) * 2.0
        out.append(k)
    return out


def _body_loading(p, t, y1=BODY_Y1,label=None):
    """装载态。返回内容底边 —— 它**永远等于可视底边**：居中一个动画不是可滚的列表。

    ⚠️ 中心线要跟着 y1 走（第 17 轮）。写死 `(BODY_Y0+BODY_Y1)/2` 的话，
       输入区把内容区压到 330-dh 之后，装载机的文字会掉到裁剪线下面被切掉 ——
       四态里只有它一个会被 dh 砸到，因为另外三态都是从 BODY_Y0 往下排的。
    """
    total = LOADER_CELL * 2 + LOADER_GAP
    cx = PANEL_W / 2
    cy = (BODY_Y0 + y1) / 2 - 16
    ks = _loader_k(t)
    old = p.transform()
    for i, k in enumerate(ks):
        col, row = i % 2, i // 2
        gx = cx - total / 2 + col * (LOADER_CELL + LOADER_GAP) + LOADER_CELL / 2
        gy = cy - total / 2 + row * (LOADER_CELL + LOADER_GAP) + LOADER_CELL / 2
        # CSS: 0% opacity .5 scale .5 rotate 20deg → 50% opacity 1 scale 1 rotate 0
        op = 0.5 + 0.5 * k
        sc = 0.5 + 0.5 * k
        rot = 20.0 * (1.0 - k)
        p.save()
        p.translate(gx, gy)
        p.rotate(rot)
        p.scale(sc, sc)
        c = W(0.95)
        c.setAlphaF(c.alphaF() * op)
        _round(p, -LOADER_CELL / 2, -LOADER_CELL / 2,
               LOADER_CELL, LOADER_CELL, 2.5, c)
        p.restore()
    p.setTransform(old)
    _text_at(p, PANEL_W / 2, cy + total / 2 + 26, label or SAMPLE["loading"],
             FONT_BODY, W(0.55))
    return y1


def scrollbar_thumb(y1=BODY_Y1, content_h=0.0, scroll_px=0.0):
    """滚动条拇指的面板局部矩形；**内容装得下时返回 None**（那就是"不画"）。

    ★ 这是拇指几何的**唯一正本**：画（`_paint_scrollbar`）和命中判定
      （glass_engine 判"这一按落没落在拇指上"）都走它。两处各算一遍，
      表现就是"看得见拇指但拖不动"，或者拖到一半拇指和内容分家。

    三个量是同一组数，必须一处出：
        拇指长 = 轨道长 × 可视/总高        （可视/总高 就是"这一屏占全文的几成"）
        拇指位 = 轨道余量 × 偏移/最大偏移

    第 16 轮之前这里写死 `frac = 0.42`，那条滚动条**和信息无关** —— 装得下也画、
    装不下也画，拇指永远一样长。看着"有"，其实什么都没说。
    """
    view = max(0.0, float(y1) - BODY_Y0)
    total = max(0.0, float(content_h))
    if view <= 0.0 or total <= view + 0.5:
        return None                        # 装得下 ⇒ 没有可滚的东西
    y0, y1t = BODY_Y0 + 6, float(y1) - 6
    track = y1t - y0
    if track <= 6:
        return None
    frac = view / total
    th = min(track, max(10.0, track * frac))     # 太短的拇指没法按，给个下限
    span = track - th
    k = min(1.0, max(0.0, float(scroll_px) / (total - view))) if total > view else 0.0
    return QRectF(SCROLL_X0, y0 + k * span, SCROLL_X1 - SCROLL_X0, th)


def _paint_scrollbar(p, st, y1=BODY_Y1, content_h=0.0):
    """滚动条。**装得下就整条不画** —— 画一条滚不动的条，等于骗用户"下面还有"。"""
    th = scrollbar_thumb(y1, content_h, st.get("scroll_px", 0.0))
    if th is None:
        return
    _round(p, SCROLL_X0, BODY_Y0 + 6, SCROLL_X1 - SCROLL_X0,
           max(0.0, (float(y1) - 6) - (BODY_Y0 + 6)), 3, _surf("sunk"))
    _round(p, th.x(), th.y(), th.width(), th.height(), 3, _surf("btn"))


def body_font():
    """正文那号字。那个独立输入框小窗要用和面板**一模一样**的字 ——
    两边各建一次 QFont，字号抗锯齿一差就是"输入框里的字和面板上的字不像一套"。"""
    return _font(FONT_BODY)


def placeholder_color():
    """占位文字的颜色。同上，两边共用一个来源。"""
    return W(A_PLACE)


def input_slot_rect(h=PANEL_H, dh=0.0):
    """整块输入容器共用的绘制与点击区域，按钮由调用方优先处理。"""
    top = INPUT_Y0 + float(h) - PANEL_H - max(0.0, float(dh))
    return QRectF(PAD_X, top, RIGHT - PAD_X, h - INPUT_TAIL - top)


def input_text_rect(h=PANEL_H, dh=0.0):
    """输入框里**可编辑那块**的局部矩形（面板局部逻辑像素）。

    ★ 这是这个矩形的**唯一正本**。三处都要它，谁都不许再算一遍：
      · 本文件画占位文字（下面 `_paint_input`）
      · `glass_engine` 拿它摆那个真的输入小窗
      · `_inputprobe.py` / `_growprobe.py` 拿它核对位置
    算两遍就会漂移，漂移的表现是"字的框和玻璃的框错开半行"—— 只在某些
    缩放比下才露出来，最难查。仓库里为这个亏吃过两次（_ball_close_center、
    _sync_plate 的注释里都记着）。

    为什么不是整个槽：槽里下面那 40 像素是工具行（+ / 模式 / 更多 / 麦克风 /
    发送），那是一排**按钮**，不是文字。可编辑的只有上面这一块。

    h  = 面板此刻的高度。**照传调用者控件当前的高度，不要写死 PANEL_H** ——
         收起动画那 110 毫秒里面板正在缩，可编辑区的底边是**底锚**的，
         写死会让小窗停在原地、被正在变小的面板从下面裁掉。
    dh = 输入区从内容区手里抢走的像素数（第 17 轮）。它让**顶边**往上走；
         底边不动。h = PANEL_H、dh = 0 时高的正好是 28，和第一版一模一样。
    上限由 `glass_engine` 那边夹，这里只负责算。

    ⚠️ dh 必须带默认值 0：`InputBox._base_rect_h()` 拿它当"基准 28"的正本，
       那次调用问的是基准、不是此刻，不该被迫传参。
    """
    top = INPUT_Y0 + float(h) - PANEL_H + INPUT_TEXT_DY - max(0.0, float(dh))
    bottom = h - TOOL_TAIL - 20
    return QRectF(PAD_X + 12, top, RIGHT - PAD_X - 24, max(0.0, bottom - top))


def _paint_input(p, h, st, dh=0.0):
    # 输入区是个**槽**，不是卡片 —— 它要读作"嵌进面板里的一块凹地"，
    # 里面那两颗胶囊和两个圆钮才是浮在上面的。上一版这里 0.07 比里头的胶囊 0.08
    # 还淡，父子关系整个是反的，看着就是三块并排的板。
    #
    # 槽高：**顶 = 338-dh 往上走**、底 = h-18 钉在底上。工具行钉在底上（h-34）不动。
    tool_cy = h - TOOL_TAIL
    slot = input_slot_rect(h, dh)
    slot_y0 = slot.top()
    fill = QLinearGradient(0, slot_y0, 0, h - INPUT_TAIL)
    fill.setColorAt(0, D(.34))
    fill.setColorAt(1, D(.22))
    _round(p, PAD_X, slot_y0, RIGHT - PAD_X, (h - INPUT_TAIL) - slot_y0, 14,
           QBrush(fill), W(.20), 1.0)
    # 占位文字只在**没有真输入框**时画。
    # 真输入框是另一个窗口，它自己画自己的占位符；这边再画一遍，两层叠在一起
    # 就是重影（而且两边字体渲染方式不同，越看越糊）。
    if not st.get("live_input"):
        _text(p, input_text_rect(h, dh),
              SAMPLE["placeholder"], FONT_BODY, W(A_PLACE),
              Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    if st.get('task_controls') is not None:
        controls = st['task_controls']
        voice = controls.get('voice_state', 'idle')
        message = controls.get('voice_message', '')
        hint = '取消录音' if voice == 'recording' else ('取消转写' if voice == 'transcribing' else
                ('转写失败，请重试' if message and not message.startswith('已转写') else
                 ('请检查后发送' if message else '回车发送')))
        if voice == 'idle' and controls.get('records_message'):
            hint = controls['records_message']
        if voice != 'idle' or not st.get('native_composer'):
            _text(p, QRectF(PAD_X + 12, tool_cy - 16, RIGHT - 202 - PAD_X, 32), hint,
                  FONT_LABEL, W(A_SECOND), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if st.get('native_composer'):
            return
        vr = task_control_rect('voice', h)
        sr = task_control_rect('send', h)
        _round(p, vr.x(), vr.y(), vr.width(), vr.height(), 10,
               W(.24 if voice == 'recording' else .10), W(.12))
        if voice == 'recording':
            _round(p, vr.center().x() - 5, tool_cy - 5, 10, 10, 2, W(.95))
        else:
            _icon(p, 'mic', vr.center().x(), tool_cy, 18,
                  W(.85 if controls.get('voice_enabled', True) else .3))
        enabled = st['task_controls'].get('scope_enabled', True)
        _round(p, sr.x(), sr.y(), sr.width(), sr.height(), 10,
               W(.28) if enabled else D(.26), W(.24) if enabled else W(.08))
        _icon(p, 'send', sr.center().x(), tool_cy, 16, W(1.0 if enabled else .3))
        return

    _icon(p, "plus", 36, tool_cy, 18, W(A_SECOND))
    _line(p, 56, tool_cy - 10, 56, tool_cy + 10, W(0.12), 1.0)

    for x0, x1, label in ((66, 142, SAMPLE["mode"]), (152, 208, SAMPLE["more"])):
        _round(p, x0, tool_cy - 12, x1 - x0, 24, 12, _surf("card"))
        _text_at(p, (x0 + x1) / 2 + (4 if label == SAMPLE["mode"] else 0),
                 tool_cy, label, FONT_BODY, W(0.75))
    _icon(p, "chevron", 134, tool_cy, 14, W(0.60))

    _round(p, 250 - 14, tool_cy - 14, 28, 28, 14, _surf("btn"))
    _icon(p, "mic", 250, tool_cy, 19, W(0.85))

    _round(p, 286 - 14, tool_cy - 14, 28, 28, 14, _surf("primary"))
    _icon(p, "send", 286, tool_cy, 16, W(1.0))


# ==================== 入口 ====================


def _paint_attachments(p, st):
    """★ 附件预览条（第 19 轮 A5-14）—— 实现中。

    契约（调用方已按这个接好，改签名要两边一起改）：
      · 读 `st["att_items"]`（[(路径, 是不是图片), …]，顺序＝画出来的顺序）、
        `st["att_n"]`、`st["att_scroll_px"]`、`st["dh"]`
      · 用 `att_view_rect(dh, att_n)` 取可视区、`att_chip_rect(i, …)` 取每个 chip、
        `att_del_rect(i, …)` 拿删除叉的位置、`att_content_w` / `att_max_scroll`
        算横向滚动条
      · **必须**先 `p.save()` + `p.setClipRect(att_view_rect(...))` 再画 chip，
        画完 `p.restore()` —— chip 滚出可视区时靠这个裁，不要自己去夹矩形
      · `att_n == 0` 时**什么都不画**（那时 band 的矩形本身是空的）
    """
    n = int(st.get("att_n", 0))
    if n <= 0:
        return                          # 没挂附件：带子、chip、滚动条，一个像素都不画

    dh     = st.get("dh", 0.0)
    scroll = float(st.get("att_scroll_px", 0.0))
    items  = st.get("att_items", [])
    h = st.get('panel_h', PANEL_H)
    view   = att_view_rect(dh, n, h)
    if view.isEmpty():
        return

    TX    = 4                       # 缩略图左边距
    TGAP  = 6                       # 缩略图 ↔ 文件名
    X_PAD = ATT_X_D + ATT_X_INSET + 2   # 右边给删除叉留的位：命中方块 + 内缩 + 2 容错
    RAD   = 6                       # chip 圆角半径
    thm   = float(ATT_THUMB)

    def _file_icon(r, c):
        """折角纸片：矩形 + 右上角切角 + 两条横线。r 是 32×32 的画区。

        ★ 为什么现画而不是用 emoji / 图标文件：本文件**所有**图标都是 QPainter
          现画的（见「图标」那一节）。混进来一个位图或 emoji，字重和风格立刻跟
          别人不像一套。两条横线是"读作一份文件"的关键，光一个方框会像空白缩略图。
        """
        x0, y0 = r.left() + 4, r.top() + 4
        w, h = r.width() - 8, r.height() - 8
        fold = w * 0.34
        path = QPainterPath()
        path.moveTo(x0, y0)
        path.lineTo(x0 + w - fold, y0)
        path.lineTo(x0 + w, y0 + fold)      # 右上角被切掉的那一刀
        path.lineTo(x0 + w, y0 + h)
        path.lineTo(x0, y0 + h)
        path.closeSubpath()
        p.setPen(QPen(c, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        for k in (0.55, 0.76):
            _line(p, x0 + w * 0.20, y0 + h * k, x0 + w * 0.80, y0 + h * k, c, 1.2)

    def _del_cross(cx, cy, c):
        """删除叉：两条斜线。**画出来的**叉要留在命中方块（ATT_X_D=16）里面，
        点歪一点也算数 —— 半臂长 4.5 ⇒ 包围盒 9×9。"""
        d = 4.5
        _line(p, cx - d, cy - d, cx + d, cy + d, c, 1.6)
        _line(p, cx + d, cy - d, cx - d, cy + d, c, 1.6)

    # ---- chip 段：先 save + setClipRect 再画。滚出可视区的 chip 靠这一刀裁掉，
    #      **不要**去夹 `att_chip_rect` 返回的矩形（夹了它会"粘"在视口边上不动）----
    p.save()
    p.setClipRect(view)
    for i in range(n):
        path_s, is_img = items[i] if i < len(items) else ("", False)
        chip = att_chip_rect(i, dh, n, scroll, h)

        # chip 本体：只描边、**不填实底**。面板底下是磨砂玻璃，填一块实底就把通透感
        # 毁了 —— 这正是本文件末尾「面板内半透明内容的合成陷阱」那节记下的教训。
        _round(p, chip.x(), chip.y(), chip.width(), chip.height(), RAD,
               None, W(A_DIV), 1.0)

        # 左边 32×32：是图片就出缩略图，其余（含坏图 / 文件没了）一律退回文件图标。
        # thumb_pixmap 自己从主屏取 dpr 并写进返回的 QPixmap（签名里没有 dpr 这一位），
        # 所以不传；下面用带目标矩形的 drawPixmap 重载，dpr 由 Qt 从 pixmap 上读。
        tx = chip.left() + TX
        ty = chip.top() + (chip.height() - thm) / 2
        thumb = QRectF(tx, ty, thm, thm)
        pm = (attachments.thumb_pixmap(path_s, ATT_THUMB) if is_img is True else
              is_img if is_img else None)
        if pm is not None:
            p.drawPixmap(thumb, pm, QRectF(pm.rect()))
        else:
            _file_icon(thumb, W(A_SECOND))

        # 右边一行文件名：中间省略，**绝不许画出 chip 外**（可用宽把删除叉那份让出去）
        name = os.path.basename(path_s)
        tw   = max(0.0, chip.width() - TX - thm - TGAP - X_PAD)
        f    = _font(FONT_LABEL)
        el   = QFontMetricsF(f).elidedText(name, Qt.TextElideMode.ElideMiddle, tw)
        p.setFont(f)
        p.setPen(QPen(W(A_TEXT)))
        p.drawText(QRectF(tx + thm + TGAP, chip.top(), tw, chip.height()),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), el)

        # 右上角删除叉：位置只认 att_del_rect 的中心，不自己从 chip 推
        dp = att_del_rect(i, dh, n, scroll, h).center()
        _del_cross(dp.x(), dp.y(), W(A_SECOND))
    p.restore()

    # ---- 横向滚动条：**排得下就整条不画** ----
    # 画一条滚不动的条，等于骗用户"右边还有"——这是本文件 `_paint_scrollbar` 已经
    # 写下的同一条规矩，照它。滚动条本来就在可视区里，所以放在裁剪外面画也出不去。
    mx = att_max_scroll(dh, n, h)
    if mx > 0.0:
        track_w = view.width()
        total   = max(1.0, att_content_w(n))
        th_w    = max(10.0, track_w * view.width() / total)   # 太短的拇指没法按
        span    = max(0.0, track_w - th_w)
        k       = min(1.0, max(0.0, scroll / mx))
        ty      = view.bottom() - float(ATT_SCROLL_H)
        _round(p, view.left(), ty, track_w, float(ATT_SCROLL_H), 2.0, _surf("sunk"))
        _round(p, view.left() + k * span, ty, th_w, float(ATT_SCROLL_H), 2.0,
               _surf("btn"))


DROP_HOT_TEXT = "松手就加上"    # ★ D2 的用户口径原文就是这五个字，别改写成别的说法


def _paint_drop_hot(p, st):
    """D2：拖拽正悬停在面板上 ⇒ 整块面板加亮边 + 文案「松手就加上」。

    契约：`st["drop_hot"]` 为假时**什么都不画** —— 这是常态，每帧都走这一支，
    所以第一句必须是无条件的早退（开一次 QPainterPath 都是白花的）。

    ⚠️ 用户口径 D2 原话：「拖拽悬停高亮为**整块面板**增加亮边，附带文字「松手就加上」」。

    两个决定的理由：
      · **亮边只描一圈，不铺蒙版**。面板底下是磨砂玻璃，铺一层半透明蒙版会把
        磨砂的质感糊掉（本文件末尾「面板内半透明内容的合成陷阱」那一节记的账）。
        而且用户说的是"加亮边"，不是"变暗"。
      · **文案摆在内容区正中**，不摆在条该出现的位置。条那一格只有 46 像素高，
        而且**已经挂着的附件就画在那儿** —— 摆那儿会和 chip 叠在一起。
        内容区正中是面板里唯一一块必定空着、又正好在视线中心的地方。
        文字下面垫一颗小胶囊：不垫的话，空态那四颗快捷胶囊会从字底下穿过去，
        两种字号叠在一起谁都读不清。
    """
    if not st.get("drop_hot", False):
        return

    # ---- ① 整块面板的亮边 ----
    INSET = 3.0
    _round(p, INSET, INSET, PANEL_W - 2 * INSET, PANEL_H - 2 * INSET,
           PANEL_R - INSET, None, W(0.85), 2.0)

    # ---- ② 内容区正中的提示胶囊 ----
    f  = _font(FONT_LABEL)
    fm = QFontMetricsF(f)
    tw = fm.horizontalAdvance(DROP_HOT_TEXT)
    th = fm.height()
    pw, ph = tw + 28.0, th + 12.0
    cx = PANEL_W / 2.0
    cy = (BODY_Y0 + body_y1(st.get("dh", 0.0), st.get("att_n", 0), st.get('task_actions'), st.get('panel_h', PANEL_H))) / 2.0
    if cy - ph / 2.0 < BODY_Y0 + 2.0:
        # 内容区被输入框挤到很扁时，胶囊不许探出内容区（探出去就压在 tab 上）。
        # 夹一下而不是不画：这时候"松手就加上"正是最该看见的一句。
        cy = BODY_Y0 + 2.0 + ph / 2.0
    _round(p, cx - pw / 2.0, cy - ph / 2.0, pw, ph, ph / 2.0,
           _surf("sunk"), _surf("chip_edge"), 1.0)
    _text(p, QRectF(cx - pw / 2.0, cy - ph / 2.0, pw, ph),
          DROP_HOT_TEXT, FONT_LABEL, W(A_TEXT))


# 被拒理由（W3-8）文字块的折行宽上限：胶囊总宽（文字 + 左右各 14，同 `_paint_drop_hot`
# 那个 28）= 内容区宽（`PAD_X` 到 `BODY_X1`），即胶囊恰好不探出内容区。
REFUSAL_MAX_W = (BODY_X1 - PAD_X) - 28.0


def _paint_refusal(p, st):
    """W3-8：被拒了就**把理由说出来**（模型合计好的那一句），不是一声不吭。

    契约：`st["refusal"]` 为空时**什么都不画** —— 这是常态（每帧都走这一支），
    所以第一句必须是无条件的早退。

    位置与层次借 `_paint_drop_hot` ② 那颗正中胶囊：同一处、同一组表面色
    （`sunk` 填 + `chip_edge` 描边）。它是同一个场景（投放）里唯一一块必定空着、
    又正好在视线中心的地方；文字底下不垫胶囊的话，空态那四颗快捷胶囊会从字底下
    穿过去，两种字号叠在一起谁都读不清 —— 和 D2 那条账是同一条。

    ⚠️ 与悬停胶囊的两点不同：
      · 文字**要折行**：合计句最长三十来字（"有 3 个没加上：…"这类），一行
        330px 放不下。折行量法照抄 `_wrapped`（`TextWordWrap`、**不带对齐** ——
        对齐会让包围盒的 x/y 带偏移，这里只要尺寸）。
      · 两种胶囊**正常不会同帧**：悬停是"正拖着"、被拒是"刚松手"，`_drop_enter`
        会把旧理由清掉。真同帧（拖新一批时旧理由还没到期）由 `render_panel` 的
        次序定：理由先画、悬停后画 —— 新一次拖拽的"松手就加上"压住旧账。

    ⚠️ 寿命不归这一层管：挂多久是覆盖层 `REFUSAL_HOLD_S` 的事，这里只管画。
    """
    s = str(st.get("refusal") or "")
    if not s:
        return

    f  = _font(FONT_LABEL)
    fm = QFontMetricsF(f)
    r, _ = _wrapped(p, s, REFUSAL_MAX_W, FONT_LABEL)
    tw = min(REFUSAL_MAX_W, max(r.width(), fm.horizontalAdvance(s)))
    th = max(r.height(), fm.height())
    pw, ph = tw + 28.0, th + 12.0
    cx = PANEL_W / 2.0
    cy = (BODY_Y0 + body_y1(st.get("dh", 0.0), st.get("att_n", 0), st.get('task_actions'), st.get('panel_h', PANEL_H))) / 2.0
    if cy - ph / 2.0 < BODY_Y0 + 2.0:
        # 同 `_paint_drop_hot`：内容区被挤扁时胶囊不许探出内容区，夹一下而不是不画
        # —— 被拒的理由正是此刻最该看见的一句。
        cy = BODY_Y0 + 2.0 + ph / 2.0
    _round(p, cx - pw / 2.0, cy - ph / 2.0, pw, ph, ph / 2.0,
           _surf("sunk"), _surf("chip_edge"), 1.0)
    _text(p, QRectF(cx - pw / 2.0, cy - ph / 2.0, pw, ph),
          s, FONT_LABEL, W(A_TEXT), wrap=True)


def render_panel(p, w, h, st):
    """把整个面板画进 painter 的 (0,0)-(w,h)。坐标系是面板局部逻辑像素。

    顶栏 / 标题 / tab 用的是模块常量（顶锚，跟着面板顶边走）；**输入区**读传进来的
    h —— 它是底锚的（槽底、工具行钉在面板底边）。w 只当裁剪框用，保证字体量出来的
    行高再离谱也不会画到面板外面去。

    ★ 返回**内容区里内容实际占的总高**（逻辑像素）。滚动夹取和滚动条都吃它 ——
      这是唯一一处能同时知道"内容多高"和"窗口多高"的地方（两者都在这一趟排版里
      才算得出来），所以由它回传，而不是让调用者再排一遍。

    st: {"tab": 0|1, "kind": "empty"|"chat"|"steps"|"loading",
         "t": 装载机时间(秒), "dh": 输入区抢走多少, "scroll_px": 滚动偏移,
         "chips": 空态引导的显形程度 0..1}
    """
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    st = dict(st, panel_h=h)
    dh = st.get("dh", 0.0)
    p.save()
    p.setClipRect(QRectF(0, 0, w, h))
    _paint_topbar(p, st)
    _paint_divider(p)
    _paint_task_controls(p, st)
    _paint_tabs(p, st)
    shift = BODY_Y0 - body_y0(h)
    p.save()
    p.translate(0, -shift)
    content_h = _paint_body(p, dict(st, panel_h=h + shift))
    p.restore()
    _paint_feedback_actions(p, st)
    _paint_attachments(p, st)          # 预览条：画在内容区**和**输入槽之间那一格里
    _paint_input(p, h, st, dh)
    action = st.get('pressed_action') or st.get('hover_action')
    if action and action not in st.get('task_actions', {}) and action not in ('brief', 'detailed'):
        rect = task_control_rect(action, h)
        if not rect.isEmpty() and not action.startswith('starter'):
            _round(p, rect.x(), rect.y(), rect.width(), rect.height(), 8,
                   W(.065 if st.get('pressed_action') else .035 * st.get('hover_amount', 1)))
    # 被拒理由（W3-8）先画、悬停亮边（D2）后画：拖新一批时旧理由还没到期的话，
    # 新一次拖拽的"松手就加上"要压住它 —— 新承诺比上一发的旧账更该被看见。
    _paint_refusal(p, st)
    _paint_drop_hot(p, st)             # D2：拖拽悬停的亮边 + 文案，压在最上面
    p.restore()
    return content_h


def sample_state(kind="empty", t=0.0, scroll_px=0.0, live_input=False,
                 dh=0.0, chips=1.0, att_items=None, att_scroll_px=0.0, drop_hot=False,
                 refusal="", chat=None, steps=None, completion='', plan_rows=None,
                 step_notes=None, review_step=None, step_notice=''):
    """一帧的绘制状态。

    `live_input` = 面板上那块地方此刻**有真的输入框小窗压着**。为真时本文件
    不画占位文字（小窗自己画），其余一切照旧。

    ⚠️ `dh` / `chips` / `scroll_px` 这三个**时刻在变**的量，真正的来源是
       `PanelContent` 的字段（由 GlassOverlay 每帧推），`paintEvent` 每次覆盖进去。
       这里给默认值只是为了让"直接调 render_panel 出静帧"的探针不必逐个传
       （_panelprobe.py 那一批就是这么用的）。别把 `_st` 当成这三个量的家 ——
       `set_state()` 会把 `_st` 整个换掉，而探针在调它。
    """
    tab = 1 if kind == "steps" else 0
    items = list(att_items or [])
    return {"tab": tab, "kind": kind, "t": t, "scroll_px": scroll_px,
            "live_input": live_input, "dh": dh, "chips": chips,
            # ---- 附件预览条（第 19 轮 A5-14）----
            # `att_items`：[(原始路径, 是不是图片), …]，**顺序就是画出来的顺序**。
            #   ★ 只存路径、不复制副本（D7）；图片与否由 `attachments.is_image` 判好再传进来，
            #     这里不再自己按后缀判一次 —— 判两遍就会有两套答案。
            # `att_n` 由它推出来，别单独传（两个能不一致的量就是 bug 的入口）。
            "att_items": items, "att_n": len(items),
            "att_scroll_px": float(att_scroll_px),
            # `drop_hot`：拖拽正悬停在面板上（D2）。真时画整块面板的亮边 +「松手就加上」。
            "drop_hot": bool(drop_hot),
            # `refusal`：上一次投放被拒的**合计理由**（W3-8）。非空时画成一次性提示，
            # 寿命由覆盖层（`REFUSAL_HOLD_S`）管 —— 这一层只管画，不管它什么时候消失。
            "refusal": str(refusal or ""),
            # ---- 真内容（2026-10-08 接 AI）----
            # `chat` / `steps`：对话与步骤的**真数据**，键序与 `SAMPLE["chat"]` /
            #   `SAMPLE["steps"]` 一致。**默认 None = 不是"空"，是"没有真数据"**
            #   ⇒ `_body_*` 回落到样例（探针出静帧用的就是这条）。
            #   ★ 为什么内容不做成 `sample_state` 的一部分而是新加参数：这个函数是
            #     `kind` → `tab` + 拼 dict 的**纯函数**，内容历来由 `_paint_body`
            #     从模块级 `SAMPLE` 取；这里只开一个"能被喂进来的口"。
            "chat": chat, "steps": steps, 'completion': completion, 'plan_rows': plan_rows,
            'step_notes': step_notes, 'review_step': review_step, 'step_notice': step_notice}


# ==================== 控件外壳 ====================

class ComposerButton(QAbstractButton):
    """原生圆环按钮；动效参考 Uiverse clever-crab-26，以 Qt 重写并适配灰蓝玻璃。"""

    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action
        self.recording = False
        self._hover = 0.0
        self._motion = QVariantAnimation(self)
        self._motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._motion.valueChanged.connect(self._animate)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        name = {'send':'发送', 'voice':'说一句', 'clip':'截取画面', 'attach':'添加本机文件'}[action]
        self.setAccessibleName(name)
        self.setToolTip('截取画面（左键截主屏，右键拖动框选）' if action == 'clip' else name)

    def _animate(self, value):
        self._hover = float(value)
        self.update()

    def _transition(self, hovered):
        self._motion.stop()
        self._motion.setDuration(280 if hovered else 220)
        self._motion.setStartValue(self._hover)
        self._motion.setEndValue(1.0 if hovered and self.isEnabled() else 0.0)
        self._motion.start()

    def enterEvent(self, event):
        self._transition(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._transition(False)
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._motion.stop()
        self._hover = 0.0
        super().hideEvent(event)

    def _draw_symbol(self, painter, cx, cy, color):
        if self.action == 'send':
            painter.setPen(QPen(color, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(cx - 6, cy), QPointF(cx + 6, cy))
            painter.drawLine(QPointF(cx + 1, cy - 5), QPointF(cx + 6, cy))
            painter.drawLine(QPointF(cx + 6, cy), QPointF(cx + 1, cy + 5))
        elif self.action == 'clip':
            _icon(painter, 'capture', cx, cy, 16, color)
        elif self.action == 'attach':
            path = QPainterPath(QPointF(cx - 7, cy - 4))
            for x, y in ((-2,-4),(0,-2),(7,-2),(7,5),(-7,5),(-7,-4)):
                path.lineTo(cx+x, cy+y)
            painter.setPen(QPen(color, 1.5))
            painter.drawPath(path)
        elif self.recording:
            _round(painter, cx - 4, cy - 4, 8, 8, 2, color)
        else:
            _icon(painter, 'mic', cx, cy, 17, color)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2, self.height() / 2
        active = self.isEnabled()
        phase = self._hover if active else 0.0
        radius = 14.5 - (.7 if self.isDown() else 0)
        fill = QColor(147, 174, 197, (22 if self.action == 'send' else 10) if active else 4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawEllipse(QPointF(cx, cy), radius, radius)
        p.setBrush(Qt.BrushStyle.NoBrush)
        # 默认细环向内隐去，灰蓝选中环由外向内收拢；不增加光晕。
        base = QColor(181, 203, 220, round((105 if active else 35) * (1 - phase)))
        p.setPen(QPen(base, 1.15))
        p.drawEllipse(QPointF(cx, cy), radius * (1 - .22 * phase), radius * (1 - .22 * phase))
        accent = QColor(144, 195, 211, round(175 * phase))
        p.setPen(QPen(accent, 1.35))
        scale = 1.18 - .18 * phase
        p.drawEllipse(QPointF(cx, cy), radius * scale, radius * scale)
        color = QColor(229, 239, 247, 240 if active else 70)
        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), 12.5, 12.5)
        p.setClipPath(clip)
        # 两份相同图标接力滑动，保留各自的语音／发送含义。
        if self.recording:
            self._draw_symbol(p, cx, cy, color)
        else:
            self._draw_symbol(p, cx - 27 * phase, cy, color)
            self._draw_symbol(p, cx + 27 * (1 - phase), cy, color)
        p.end()


class ConversationView(QTextBrowser):
    """支持局部选字，也可从右键菜单复制当前页全部文字。"""

    def mousePressEvent(self, event):
        address = self.anchorAt(event.position().toPoint())
        self._pressed_step = address if event.button() == Qt.MouseButton.LeftButton and address.startswith('zhilu-step:') else ''
        if self._pressed_step:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        address = getattr(self, '_pressed_step', '')
        self._pressed_step = ''
        if address and event.button() == Qt.MouseButton.LeftButton:
            if self.anchorAt(event.position().toPoint()) == address:
                self.anchorClicked.emit(QUrl(address))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        if not self.property('stepMode'):
            super().paintEvent(event)
            if self.property('pending'):
                y = self.document().size().height() - self.verticalScrollBar().value() - 17
                painter = QPainter(self.viewport())
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                pen = QPen(QColor('#8bc9d4'), 2)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.drawArc(QRectF(3, y, 12, 12), -int(self.parent()._t * 360 * 16), 240 * 16)
                painter.end()
            return
        frames = self.document().rootFrame().childFrames()
        if not frames:
            return super().paintEvent(event)
        # 装饰画在原生文本后方，选字、复制、滚动仍由 QTextBrowser 处理。
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        points = []
        for index, frame in enumerate(frames):
            rect = self.document().documentLayout().frameBoundingRect(frame)
            rect.translate(0, -self.verticalScrollBar().value())
            points.append(QPointF(rect.left() + 12, rect.top() + 18))
            if index == 0:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(159, 184, 207, 38))
                painter.drawRoundedRect(rect, 10, 10)
        if len(points) > 1:
            painter.setPen(QPen(QColor(154, 178, 199, 48), 1))
            painter.drawLine(points[0], points[-1])
        painter.setPen(Qt.PenStyle.NoPen)
        for index, point in enumerate(points):
            painter.setBrush(QColor('#68d5e5') if index == 0 else QColor('#758697'))
            painter.drawEllipse(point, 4.5, 4.5)
        painter.end()
        super().paintEvent(event)

    def copy_all_text(self):
        text = self.toPlainText()
        if text:
            QApplication.clipboard().setText(text)

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu()
        menu.addSeparator()
        action = menu.addAction('复制全部文字')
        action.setEnabled(bool(self.toPlainText()))
        action.triggered.connect(self.copy_all_text)
        menu.exec(event.globalPos())
        menu.deleteLater()


class PanelContent(QWidget):
    """原生可交互面板：沿用玻璃排版，正文由可选择的文本控件承载。"""

    step_requested = pyqtSignal(int, int)

    def nativeEvent(self, event_type, message):
        if is_mouse_activate(event_type, message):
            point = QCursor.pos()
            reader_point = self.reader.viewport().mapFromGlobal(point)
            action = self._action_at(self.mapFromGlobal(point).toPointF())
            if self.reader.anchorAt(reader_point).startswith('zhilu-step:') or action in ('locate', 'delegate'):
                return True, 3
        # PyQt6 的原生回调要求 LRESULT 为整数，未处理时也不能返回基类的 None。
        return False, 0

    def __init__(self, parent=None):
        # 与输入框相同：真正独立于全屏 OpenGL 窗口，避免显隐牵动其原生合成层。
        super().__init__(None)
        self.owner = parent
        self.setWindowTitle('指路 · 对话面板')
        if parent is not None:
            self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.reader = ConversationView(self)
        self.reader.setOpenLinks(False)
        self.reader.anchorClicked.connect(self._click_step_link)
        self.reader.setAcceptDrops(False)
        self.setAcceptDrops(True)
        self.reader.setStyleSheet('QTextBrowser{background:transparent;border:0;color:#dce5ef;'
                                  'font-family:"Microsoft YaHei";font-size:15px;}'
                                  'QScrollBar:vertical{width:5px;background:transparent;}'
                                  'QScrollBar::handle:vertical{background:#718293;min-height:24px;border-radius:2px;}'
                                  'QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}'
                                  'QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:transparent;}')
        self.reader.document().setDocumentMargin(0)
        self.reader.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                           | Qt.TextInteractionFlag.TextSelectableByKeyboard
                                           | Qt.TextInteractionFlag.LinksAccessibleByMouse
                                           | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.reader.hide()
        self._reader_key = None
        self._rendered_chat = None
        self._chat_scroll_timer = QTimer(self)
        self._chat_scroll_timer.setSingleShot(True)
        self._chat_scroll_timer.timeout.connect(self._scroll_chat_to_latest)
        self.composer_buttons = {}
        for action in ('clip', 'attach', 'voice', 'send'):
            button = ComposerButton(action, self)
            button.clicked.connect(lambda checked=False, action=action: self._control_click(action))
            button.hide()
            self.composer_buttons[action] = button
        self.text_only_button = QPushButton('只问文字', self)
        self.text_only_button.setCheckable(True)
        self.text_only_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.text_only_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.text_only_button.setGeometry(task_control_rect('text_only').toAlignedRect())
        self.text_only_button.setStyleSheet('''
            QPushButton {
                color: #c2d4e5; background: rgba(14, 23, 35, 55);
                border: 1px solid rgba(187, 210, 233, 63); border-radius: 14px;
                font-family: "Microsoft YaHei UI"; font-size: 12px;
            }
            QPushButton:hover { color: #eff7ff; background: rgba(147, 178, 206, 46); }
            QPushButton:checked {
                color: #d8f6fa; background: rgba(64, 156, 174, 63);
                border-color: rgba(127, 215, 227, 148);
            }
            QPushButton:checked:hover { background: rgba(64, 156, 174, 95); }
            QPushButton:pressed { border-color: #b4e4ed; }
            QPushButton:disabled { color: rgba(190, 209, 228, 115); }
        ''')
        self.text_only_button.clicked.connect(lambda: self._control_click('text_only'))
        self.text_only_button.hide()
        self.follow_button = QPushButton('跟进这项任务', self)
        self.follow_button.setCheckable(True)
        self.follow_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.follow_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.follow_button.setStyleSheet(self.text_only_button.styleSheet())
        self.follow_button.clicked.connect(lambda: self._control_click('toggle_follow'))
        self.follow_button.hide()
        self._native_drag = False
        self.setMouseTracking(True)
        self._hover_action = None
        self._pressed_action = None
        self._hover_amount = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(120)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._set_hover_amount)
        self._st = sample_state("empty")
        self._op = 0.0
        self._t = 0.0
        # 面板上那块地方有没有真的输入框小窗压着。由 GlassOverlay 推 ——
        # 和几何一样，这个控件自己**不判断**自己该不该画占位文字。
        self.live_input = False
        self.task_actions = {}
        self.task_controls = None
        self.panel_pinned = False
        # 三个"时刻在变"的绘制参数，同样由 GlassOverlay 推，paintEvent 覆盖进 _st。
        # 不放进 _st 的持久字段：set_state() 会把 _st 整个换掉，而探针在调它。
        self.dh    = 0.0          # 输入区从内容区抢走的像素数
        self.chips = 1.0          # 空态引导的显形程度 0..1
        # 附件预览条（第 19 轮 A5-14）。同样由 GlassOverlay 每帧推。
        # `att_items` 是 [(原始路径, 是不是图片)]，**顺序＝画出来的顺序**；
        # `att_n` 由它推（不进字段，见 sample_state 那句"别单独传"）。
        # `att_scroll_px` 是**绝对量**，夹取归覆盖层（它才是持家那一方）。
        self.att_items     = []
        self.att_scroll_px = 0.0
        self.drop_hot      = False
        # 上一次投放被拒的**合计理由**（W3-8，P3b 笔 2）。同样由 GlassOverlay 每帧推；
        # 空串 = 没有要说的（常态）。寿命由覆盖层管（`REFUSAL_HOLD_S`）。
        self.refusal       = ""
        # 滚动：偏移 + 上一帧排出来的两个高。**夹取只在这一处发生** ——
        # 覆盖层只发增量（scroll_by），绝对量和边界都留在这儿，这样拖动不会出现
        # "拖到边界后反向拖半天才动"的死区（那种死区就是两处各夹一半造成的）。
        self._scroll_px = 0.0
        self._content_h = 0.0
        self._view_h    = 0.0
        self._stick     = False   # 有新内容进来、待处理（见 stick_to_bottom）
        self._timer = QTimer(self)
        self._timer.setInterval(16)          # 约 60Hz，和装载机 1 秒一圈的节奏比足够
        self._timer.timeout.connect(self._advance)

    # ---- 数据入口：只换状态，不碰几何 ----

    def _control_click(self, action):
        if self.owner is not None:
            QTimer.singleShot(0, lambda: self.owner._task_control_action(action))

    def _sync_composer(self):
        controls = getattr(self, 'task_controls', None)
        self.text_only_button.setVisible(controls is not None and self._op > .004)
        self.follow_button.setGeometry(task_control_rect('toggle_follow', self.height()).toAlignedRect())
        self.follow_button.setVisible(controls is not None and self._op > .004
                                      and controls.get('voice_state', 'idle') == 'idle')
        for action, button in self.composer_buttons.items():
            button.setGeometry(task_control_rect(action, self.height()).toAlignedRect())
            button.setVisible(controls is not None and self._op > .004)
            if controls is not None:
                button.setEnabled(bool(controls.get('scope_enabled', True) if action != 'voice'
                                       else controls.get('voice_enabled', True)))
                if action == 'voice':
                    recording = controls.get('voice_state') == 'recording'
                    if button.recording != recording:
                        button.recording = recording
                        button.update()
                    button.setToolTip('停止录音' if button.recording else '说一句：点击开始，再点停止')

    def _sync_reader(self):
        kind = self._st.get('kind')
        bar = self.reader.verticalScrollBar()
        old = bar.value()
        at_bottom = old >= bar.maximum() - 3
        visible = kind in ('chat', 'steps')
        pending = kind == 'chat' and self._st.get('pending', False)
        self.reader.setProperty('pending', pending)
        plan_rows = self._st.get('plan_rows')
        review = self._st.get('review_step')
        self.reader.setProperty('stepMode', kind == 'steps' and plan_rows is None and not self._st.get('completion'))
        self.reader.setToolTip('以下为当前建议，尚未核实完成；确认整个任务结束请点“我已完成”。'
                               if kind == 'steps' and plan_rows is None else '')
        self.reader.setVisible(visible)
        self.reader.setGeometry(PAD_X, int(body_y0(self.height())), int(BODY_X1 - PAD_X),
                                max(1, int(body_y1(self.dh, len(self.att_items),
                                                  self.task_actions, self.height()) - body_y0(self.height()))))
        key = repr((kind, self._st.get('chat'), self._st.get('steps'), self._st.get('completion'),
                    pending, plan_rows, review, self._st.get('step_notes'), self._st.get('step_notice')))
        if not visible or key == self._reader_key:
            if kind == 'chat' and at_bottom:
                bar.setValue(bar.maximum())
            return
        self._reader_key = key
        def text(value):
            return escape(str(value)).replace('\n', '<br>')
        if kind == 'chat':
            chat = (self._st.get('chat'), pending)
            new_chat = chat != self._rendered_chat
            self._rendered_chat = chat
            blocks = []
            for role, message, *options in self._st.get('chat') or []:
                label = '你' if role == 'user' else '指路'
                if options and options[0] == CHAT_OPERATION:
                    blocks.append(f'<p style="color:{COLOR_OPERATION};font-size:{FONT_OPERATION}px;'
                                  f'margin:2px 0">{label}：{text(message)}</p>')
                else:
                    blocks.append(f'<p style="color:#9eb2c6">{label}</p>'
                                  f'<p style="margin-bottom:18px">{text(message)}</p>')
            html = ''.join(blocks)
            if pending:
                html += '<p style="margin:0">&nbsp;</p>'
        elif plan_rows is not None:
            html = self._step_list_html(plan_rows, text)
        else:
            html = '<p style="font-size:17px;font-weight:600;margin-top:0">建议流程</p>'
            for index, item in enumerate(self._st.get('steps') or []):
                color = '#70d9e8' if index == 0 else '#8295a7'
                content = str(item[1]).split('\n', 1)
                step_text = text(content[0])
                if len(content) == 2:
                    step_text = f'<b>{step_text}</b><br><span style="color:#bdcbd9;font-size:14px">{text(content[1])}</span>'
                html += (f'<table width="100%" cellspacing="0" cellpadding="6">'
                         f'<tr><td width="14"></td><td style="color:#e2eaf3"><span style="color:{color};font-weight:600">'
                         f'{text(item[0])}.</span> {step_text}</td></tr></table>'
                         '<p style="font-size:3px;margin:0">&nbsp;</p>')
            if self._st.get('completion'):
                html = '<p>任务已完成 · 当前画面依据</p><p>' + text(self._st['completion']) + '</p>'
            elif not self._st.get('steps'):
                html += '<p>当前没有建议步骤。</p>'
        cursor = self.reader.textCursor()
        start, end = cursor.anchor(), cursor.position()
        selected = cursor.selectedText()
        self.reader.setHtml(html)
        if selected and max(start, end) < self.reader.document().characterCount():
            cursor = self.reader.textCursor()
            cursor.setPosition(start)
            cursor.setPosition(end, cursor.MoveMode.KeepAnchor)
            if cursor.selectedText() == selected:
                self.reader.setTextCursor(cursor)
        bar.setValue(bar.maximum() if (kind == 'chat' and new_chat) or
                     (at_bottom and plan_rows is None) else old)
        if kind == 'chat' and new_chat:
            # Qt 可能在正文替换后的下一轮事件中才更新滚动范围。
            self._chat_scroll_timer.start(0)
        if plan_rows is not None and review:
            self.reader.scrollToAnchor(f'review-{review[0]}')

    def _step_list_html(self, rows, text):
        if not rows:
            return '<p>' + text(self._st.get('step_notice') or '当前还没有操作步骤。') + '</p>'
        notes = self._st.get('step_notes') or {}
        html = '<p style="font-weight:600;margin:4px 0 8px">接下来这样做：</p>'
        if self._st.get('step_notice'):
            html += f'<p style="color:#b8c9d9;font-size:13px">{text(self._st["step_notice"])}</p>'
        for (number, sub), instruction in rows.items():
            marker = chr(0x2460 + sub - 1) if 1 <= sub <= 20 else f'（{sub}）' if sub else f'{number}.'
            key = f'{number}-{sub}'
            indent = '<td width="14"></td>' if sub else ''
            marker = f'<span style="color:#9bdae4">{marker}</span>'
            if not sub:
                marker = f'<a name="review-{number}">{marker}</a>'
            html += (f'<table width="100%" cellspacing="0" cellpadding="4"><tr>{indent}'
                     f'<td>{marker} {text(instruction)}</td>'
                     f'<td width="68" align="right"><a href="zhilu-step:{key}" '
                     f'style="color:#99dce4;font-size:13px">指出步骤</a></td></tr></table>')
            if not sub and notes.get(number):
                html += f'<p style="margin:2px 0 4px 18px;color:#b8c9d9;font-size:13px">{text(notes[number])}</p>'
        return html

    def _click_step_link(self, url):
        key = self._step_key(url)
        if key is not None:
            self.step_requested.emit(*key)

    @staticmethod
    def _step_key(url):
        if url.scheme() != 'zhilu-step':
            return None
        parts = url.path().split('-')
        if len(parts) == 2 and all(part.isascii() and part.isdigit() for part in parts):
            return int(parts[0]), int(parts[1])
        return None

    def step_key_at(self, global_point):
        viewport = self.reader.viewport()
        point = viewport.mapFromGlobal(global_point)
        if self.reader.isVisible() and viewport.rect().contains(point):
            return self._step_key(QUrl(self.reader.anchorAt(point)))
        return None

    def mousePressEvent(self, event):
        self._pressed_action = self._action_at(event.position())
        self.update()
        owner = self.owner
        if owner is None or event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        point = owner.mapFromGlobal(event.globalPosition().toPoint())
        if owner._ball_close_hit(point):
            owner.collapse_panel()
        elif owner._panel_pin_hit(point):
            owner._panel_pinned = not owner._panel_pinned
            self.set_panel_pinned(owner._panel_pinned)
            owner._dirty = True
        elif task_control_rect('delegate', self.height()).contains(event.position()):
            QTimer.singleShot(0, lambda: owner._task_control_action('delegate'))
        elif (control := owner._task_control_hit(point)) is not None:
            QTimer.singleShot(0, lambda: owner._task_control_action(control))
        elif (action := owner._task_feedback_hit(point)) is not None:
            QTimer.singleShot(0, lambda: owner._task_feedback(action))
        elif (index := owner._att_del_hit(point)) >= 0:
            owner._att_remove(index)
        elif owner._att_band_hit(point):
            self._native_drag = 'attachment'
            owner._native_panel_drag = True
            owner._att_grab(point)
        elif input_slot_rect(self.height(), self.dh).contains(event.position()):
            global_point = event.globalPosition().toPoint()
            QTimer.singleShot(0, lambda: owner._focus_input_at(global_point))
        elif event.position().y() < 44:
            self._native_drag = True
            owner._native_panel_drag = True
            owner._ball_grab(point)
        event.accept()

    def mouseMoveEvent(self, event):
        action = self._action_at(event.position())
        if action != self._hover_action:
            self._hover_action = action
            self._hover_anim.stop()
            self._hover_anim.setStartValue(0.0)
            self._hover_anim.setEndValue(1.0 if action else 0.0)
            self._hover_anim.start()
            self.update()
        cursor = (Qt.CursorShape.PointingHandCursor if action else
                  Qt.CursorShape.IBeamCursor if input_slot_rect(self.height(), self.dh).contains(event.position())
                  else Qt.CursorShape.ArrowCursor)
        if self.cursor().shape() != cursor:
            self.setCursor(cursor)
        if self._native_drag:
            move = self.owner._att_move if self._native_drag == 'attachment' else self.owner._ball_move
            move(self.owner.mapFromGlobal(event.globalPosition().toPoint()))
        event.accept()

    def mouseReleaseEvent(self, event):
        self._pressed_action = None
        self.update()
        if self._native_drag and event.button() == Qt.MouseButton.LeftButton:
            release = self.owner._att_release if self._native_drag == 'attachment' else self.owner._ball_release
            self._native_drag = False
            self.owner._native_panel_drag = False
            release()
        event.accept()

    def _action_at(self, pos):
        if task_control_rect('pin').contains(pos):
            return 'pin'
        action = (feedback_action_at(pos, self.dh, len(self.att_items), self.task_actions, self.height())
                  or task_control_at(pos, self.height(), self._scroll_px))
        if action == 'cancel_voice' and (self.task_controls or {}).get('voice_state', 'idle') == 'idle':
            return None
        return action

    def leaveEvent(self, event):
        self._hover_anim.stop()
        self._hover_amount = 0.0
        self._hover_action = self._pressed_action = None
        self.update()
        super().leaveEvent(event)

    def _set_hover_amount(self, value):
        self._hover_amount = float(value)
        self.update()

    def dragEnterEvent(self, event):
        self.owner._drop_forward(self, 'enter', event)

    def dragMoveEvent(self, event):
        self.owner._drop_forward(self, 'move', event)

    def dragLeaveEvent(self, event):
        self.owner._drop_forward(self, 'leave', event)

    def dropEvent(self, event):
        self.owner._drop_forward(self, 'drop', event)

    def set_panel_pinned(self, pinned):
        self.panel_pinned = bool(pinned)
        self.update()

    def set_task_actions(self, actions):
        if self.task_actions != actions:
            self.task_actions = dict(actions)
            self.update()

    def set_task_controls(self, state):
        if self.task_controls != state:
            self.task_controls = dict(state)
            following = state.get('follow_active', False)
            self.follow_button.setChecked(following)
            self.follow_button.setEnabled(state.get('follow_enabled', False))
            self.follow_button.setText('跟进中' if following else '跟进这项任务')
            self.follow_button.setToolTip(state.get('follow_hint', ''))
            text_only = state.get('scope') == 'text'
            self.text_only_button.setChecked(text_only)
            self.text_only_button.setEnabled(bool(state.get('scope_enabled')))
            self.text_only_button.setToolTip(
                '自动读取屏幕' if text_only else '自动读取屏幕已开启，点击切换到只问文字')
            self._sync_composer()
            self.update()

    def set_state(self, kind, **kw):
        pending = kw.pop('pending', False)
        if kind == 'steps' and kw.get('plan_rows') is not None and self._st.get('kind') != 'steps':
            self.reader.verticalScrollBar().setValue(0)
        if (kind != self._st.get('kind') or
                (kind == 'steps' and kw.get('steps') != self._st.get('steps'))):
            self._scroll_px = 0.0
            self._stick = False
        self._st = sample_state(kind, t=self._t, **kw)
        self._st['pending'] = pending
        self._sync_reader()
        # 换了一态就是换了一份内容 ⇒ 旧的偏移可能越界（比如从长列表切回空态）
        self._clamp_scroll()
        # 只有装载机在动。其余三态是静止的，让定时器停着 —— 否则整块全屏覆盖层
        # 会被这个 16ms 定时器拖着 60fps 空转
        if pending or kind == "loading":
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    # ---- 三个时变量：都由 GlassOverlay 每帧推，控件自己不算 ----

    def set_dh(self, v):
        """输入区从内容区抢走多少（第 17 轮）。变了才重绘。"""
        v = max(0.0, float(v))
        if abs(v - self.dh) > 0.01:
            self.dh = v
            self._clamp_scroll()          # 内容区被抢走 ⇒ 可视高变小 ⇒ 可能要收回一点
            self.update()

    def set_chips(self, k):
        """空态引导（"你可以这样开始" + 四颗胶囊）的显形程度 0..1。"""
        k = min(1.0, max(0.0, float(k)))
        if abs(k - self.chips) > 0.004:
            self.chips = k
            self.update()

    def set_att(self, items, scroll_px, drop_hot, refusal=""):
        """附件预览条（第 19 轮 A5-14）+ 拖放的两个一次性状态（P3b 笔 2）。四个量一起推：

        · `items`     [(原始路径, 是不是图片)]，顺序＝画出来的顺序
        · `scroll_px` 横向偏移。**绝对量**，不是增量 —— 夹取在覆盖层那一处发生，
                      这一层只负责画（和内容区竖向滚动**正好相反**：那个的家在这儿）。
        · `drop_hot`  D2 的悬停高亮开不开。
        · `refusal`   W3-8 的被拒理由（合计好的一句）。空串 = 没话要说。

        ⚠️ 附件数从 `len(items)` 推，**不单独传** —— 两个能不一致的量就是 bug 的入口，
          而它不一致的表现是"条画了 3 个但内容区只让了 2 个的位置"。
        ⚠️ 附件数一变，内容区底边就变（`body_y1` 要减 `att_h`）⇒ 要重新夹一次滚动。
        """
        items = list(items or [])
        changed = (items != self.att_items
                   or abs(float(scroll_px) - self.att_scroll_px) > 0.01
                   or bool(drop_hot) != self.drop_hot
                   or str(refusal or "") != self.refusal)
        if not changed:
            return
        n_before, n_after = len(self.att_items), len(items)
        self.att_items     = items
        self.att_scroll_px = float(scroll_px)
        self.drop_hot      = bool(drop_hot)
        self.refusal       = str(refusal or "")
        if n_after != n_before:
            self._clamp_scroll()      # 内容区被条抢走一块 ⇒ 旧的偏移可能越界
        self.update()

    # ---- 滚动：只发增量，绝对量和夹取都留在这一处 ----

    def max_scroll(self):
        """此刻最多能滚多少。用**上一帧**排出来的两个高。

        排版才知道内容多高，而"能不能滚"要在下一次绘制**之前**就答得上来。
        滞后一帧，肉眼看不出来；换来的好处是夹取只有这一处。
        """
        return max(0.0, self._content_h - self._view_h)

    def scroll_by(self, dy):
        """按增量滚。返回夹取之后的偏移。"""
        if self._st.get('kind') in ('chat', 'steps'):
            bar = self.reader.verticalScrollBar()
            bar.setValue(bar.value() + round(dy))
            return bar.value()
        before = self._scroll_px
        self._scroll_px = min(self.max_scroll(), max(0.0, before + float(dy)))
        if abs(self._scroll_px - before) > 0.01:
            self.update()
        return self._scroll_px

    def scroll_by_thumb(self, dy):
        """按住**拇指**拖了 dy 像素 ⇒ 偏移该走多少。

        拇指在轨道上走 dy，内容就得走 dy × (总高−可视)/轨道余量 —— 这是拇指和内容
        之间**唯一**的换算。所以它和 `scrollbar_thumb` 贴在一起：两处各推一遍的话，
        拇指拖到头的那一刻，拇指位置和内容位置就分家了（看得见、对不上）。

        轨道那三个数（起点、终点、余量）和 `scrollbar_thumb` 里是同一组，
        这里重算而不是导出一个模块常量：轨道是 `y1` 的函数，`y1` 随 dh 每帧在变，
        写死成常量反而会漂。
        """
        th = self.thumb_rect()
        if th is None:
            return self._scroll_px
        track = (body_y1(self.dh, len(self.att_items), self.task_actions, self.height()) - 6) - (body_y0(self.height()) + 6)
        span = track - th.height()
        if span <= 0.5:
            return self._scroll_px              # 拇指占满轨道 ⇒ 没得拖
        return self.scroll_by(float(dy) * (self._content_h - self._view_h) / span)

    def scroll_to_bottom(self):
        self._scroll_px = self.max_scroll()
        self.update()

    def at_bottom(self):
        """用户此刻是不是贴在底部。行业硬规矩：只有贴着底才跟随新内容 ——
        人正翻着上面的消息，新消息一来就把他拽回底部，是最招骂的一条。"""
        return self._scroll_px >= self.max_scroll() - 0.5

    def thumb_rect(self):
        """滚动条拇指此刻的局部矩形（装得下 ⇒ None）。给覆盖层做命中判定用。

        ★ 必须和 `_paint_scrollbar` 用**同一个** y1（含附件预览条那一份）——
          差一份的表现是"看得见拇指、按上去却拖不动"，或者反过来。
        """
        shift = BODY_Y0 - body_y0(self.height())
        thumb = scrollbar_thumb(body_y1(self.dh, len(self.att_items), self.task_actions, self.height()) + shift,
                                self._content_h, self._scroll_px)
        if thumb is not None:
            thumb.translate(0, -shift)
        return thumb

    def _clamp_scroll(self):
        self._scroll_px = min(self.max_scroll(), max(0.0, self._scroll_px))

    def set_opacity(self, k):
        """跟着 _frost 走：内容随磨砂一起浮出来，收起时一起走。"""
        k = min(1.0, max(0.0, float(k)))
        if abs(k - self._op) > 0.004:
            visibility_changed = (k > .004) != (self._op > .004)
            self._op = k
            if visibility_changed:
                self._sync_composer()
            self.update()

    def _advance(self):
        self._t = (self._t + 0.016) % LOADER_PERIOD
        self._st["t"] = self._t
        if self._st.get('pending'):
            self.reader.viewport().update()
            return
        self.update()

    def set_live_input(self, on):
        """有没有真输入框压在这块地方。变了才重绘。"""
        on = bool(on)
        if on != self.live_input:
            self.live_input = on
            self.update()

    def paintEvent(self, ev):
        if self._op <= 0.004:
            return
        # ★ 贴底规则要的"**当时**贴不贴底"，必须在排版**之前**问。
        #   这两个高是**上一帧**排出来的，也就是"新内容进来之前"的那个视口 ——
        #   正是我们要的那个时刻。放到 render_panel 之后问，答案已经变成
        #   "新内容进来之后"了，那这个规则就退化成"永远跟随"。
        was_bottom = self.at_bottom()
        self._st["live_input"] = self.live_input
        self._st['task_controls'] = self.task_controls
        self._st['panel_pinned'] = self.panel_pinned
        self._st['task_actions'] = self.task_actions
        self._st['hover_action'] = self._hover_action
        self._st['pressed_action'] = self._pressed_action
        self._st['hover_amount'] = self._hover_amount
        self._st["dh"]         = self.dh
        self._st["chips"]      = self.chips
        self._st["scroll_px"]  = self._scroll_px
        # 附件预览条（第 19 轮）：同样每帧覆盖进 _st。att_n **和 att_items 一起
        # 从同一个 len() 推** —— 分开写就会出现"条画了 3 个、内容区只让了 2 个"。
        self._st["att_items"]     = self.att_items
        self._st["att_n"]         = len(self.att_items)
        self._st["att_scroll_px"] = self.att_scroll_px
        self._st["drop_hot"]      = self.drop_hot
        self._st["refusal"]       = self.refusal
        self._sync_reader()
        self._sync_composer()
        self._st['native_body'] = True
        self._st['native_composer'] = True
        p = QPainter(self)
        # Windows 分层窗口的全透明像素会穿透；极低透明度底层保留玻璃又能接收点击。
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(24, 32, 44, 2))
        p.drawRoundedRect(QRectF(self.rect()), 18, 18)
        p.setOpacity(self._op)
        # 可视高要**和排版用同一个 y1**（`_paint_body` 走的是同一个式子）——
        # 这里少减预览条的话，"要不要画滚动条"和"内容有没有被裁"会各算各的。
        self._view_h    = max(0.0, body_y1(self.dh, len(self.att_items), self.task_actions, self.height()) - body_y0(self.height()))
        self._content_h = render_panel(p, self.width(), self.height(), self._st)
        p.end()
        # 夹一次。dh 变大（内容区被抢走）会让同一个偏移越界，而**这一帧已经按越界
        # 画完了** —— 所以夹取只能放在 end() 之后，并且改了就得补一帧。
        want = min(self.max_scroll(), max(0.0, self._scroll_px))
        if abs(want - self._scroll_px) > 0.01:
            self._scroll_px = want
            self.update()
        # 新内容 → 贴底（第 17 轮需求③的行业硬规矩）。见 stick_to_bottom。
        if self._stick:
            self._stick = False
            if was_bottom and abs(self._scroll_px - self.max_scroll()) > 0.01:
                self._scroll_px = self.max_scroll()
                self.update()

    # ---- 新内容到来时的贴底规则 ----

    def stick_to_bottom(self):
        """主动回到当前页面的底部，例如用户发送消息后。"""
        if self._st.get('kind') in ('chat', 'steps'):
            self.reader.verticalScrollBar().setValue(self.reader.verticalScrollBar().maximum())
        self._stick = True
        self.update()

    def _scroll_chat_to_latest(self):
        if self._st.get('kind') == 'chat':
            bar = self.reader.verticalScrollBar()
            bar.setValue(bar.maximum())


# ============================================================================
# ⚠️ 半透明内容在屏上的实际合成 —— 调色块之前**必读**
# ============================================================================
#
# 2026-09-24 第六轮屏上实测（`_chipalpha.py` / `2` / `3` / `4`）。结论一句话：
#
#     本文件画的**所有半透明像素**，在屏上都不按"盖在面板上"合成，
#     而按"盖在一张**纯黑壁纸**的面板上"合成：
#
#         out = 源色×a + (32,33,36)×(1−a)          # a ≳ 0.26 时逐点吻合
#
#     (32,33,36) 正好是面板盖在纯黑壁纸上的颜色。a 越小偏得越狠。
#
# 后果：
#   · 半透明内容**完全看不见壁纸**。亮壁纸上，面板内部是 89，但只要那块地方
#     画了半透明内容，底色立刻掉到"纯黑壁纸"的 32 —— **内容所到之处壁纸被切掉**
#   · 所以**暗壁纸上这些颜色是对的，亮壁纸上偏暗**
#   · 文字（A_TEXT=0.92，源色主导）几乎看不出来；**色块层次整个是塌的**
#     （alpha 0.13~0.38 这一档）。用户那句「各个色块之间的层次不是很明显」根因在这
#   · **不透明像素（a=1.0）在屏上逐位精确** —— 所以只看不透明的地方永远发现不了
#
# 证据：屏上实测五条，把范围夹死在"子控件半透明像素盖在 QOpenGLWidget 上"这一环 ——
# 不透明像素逐位精确；白 13% 的胶囊把面板**压暗**了 5.7 灰阶（白色只能提亮，
# 任何正确的合成都做不出这个）；同一 alpha 连画三次逐位相同（不是累积重绘）；
# 不含 QOpenGLWidget 的纯 Qt 透明窗偏差 0.0；同一控件内部半透明盖不透明偏差 0.0。
#
# 连带作废：`_hierprobe.py` 那张层次表的"实测灰阶"列是**离线**画的
# （`QImage(BG)` + `QPainter` + `pixelColor`），从没经过窗口合成，屏上不存在那组数。
#
# 本轮的色块值都是按**上面这条屏上规律**挑的，不是按理论上"盖在面板上"算的。
#
# ⚠️ 两个连带约束，改色块前先看：
#   · `PANEL_BASE_A`（glass_engine.py）一动，这里的 (32,33,36) 就变，配好的值要重算
#   · 屏上灰阶 ≈ 19.8·a_dark + 33.0·(1−a)；**同色相深浅描边的分离度**
#     只有 13.3 ×(描边a − 填充a)，1px 宽上超过 ~15 灰阶才看得出
#   · WCAG 1.4.11 的 3:1 在这面板上**只有不透明纯黑**到得了（3.04:1），
#     冷黑即使 a=1.0 也只有 2.68:1

