"""透明桌面覆盖层：管理窗口状态、交互手势与面板，保持全屏层鼠标穿透。
渲染由 glass 包完成，系统窗口操作由 win32 包完成。"""
import math
import time

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSettings, QSize, Qt, QTimer
from PyQt6.QtGui import QCursor, QGuiApplication, QTextCursor
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QVBoxLayout, QWidget

from .glass.renderer import LiquidGlassWidget
from .glass.shaders import (ARROW_HEAD_BACK_K, ARROW_HEAD_SPREAD_K, ARROW_LEN_MM,
                            ARROW_W_MM, INNER_MM, anim_state, clamp_rect_to_screen,
                            frame_rect, sd_round_rect, smoothstep, target_frame)
from . import attach as AT
# 面板排版与真输入框（合仓 P3 接线；P1 的落位件至此第一次有生产调用方）
from .panel.content import (CHAT_OPERATION, PanelContent, att_band_rect, att_del_rect,
                            att_max_scroll, att_view_rect, feedback_action_at,
                            dh_max as pc_dh_max, input_text_rect, task_control_at, task_control_rect,
                            scroll_notch_px)
from .panel.dropsink import DropSink
from .panel.inputbox import InputBox
from .step_mode import StepMode
from .guidance import (FEEDBACK_LABELS, confirmed_completion, feedback_actions, feedback_note,
                       task_snapshot, step_items, task_phase, needs_careful_review,
                       confirm_step, confirmed_steps, progress_note, is_step_confirmation,
                       unlocated_step, search_query, written_steps_after, step_action, verified_steps, verify_step,
                       record_obstacle, task_obstacles)
from .win32 import mousehook
from .win32.shell import (reassert_topmost, screen_px_per_mm,
                          set_click_through)


from .panel.menu import PanelMenu


def _load_pipeline():
    """把后台管线模块拿进来。**故意做成函数、不在文件顶层 import。**

    ★ 这是一条被量过的取舍，不是洁癖。`overlay.py` 是**每一个探针都会 import**
      的文件；顶层 `from .pipeline import …` 会顺着把 sidecar 的 `zhilu` 包
      （连带 httpx / anthropic / mss / PIL）拖进**所有**探针的进程里。后果有两条，
      都在本项目量过：
        ① `v4_idle_cost` 量的就是进程 CPU（I1 那条已知红）—— 多 import 一坨东西
           会改变它的读数，"和基线一字不差"这句话当场失效；
        ② `pipeline.py` 第一行 `from . import _paths` 会往 `sys.path` 插一条
           sidecar 的 src，全项目每个探针的 import 解析环境都被动过一遍。
      ⇒ 只在**真的有人按了回车**这条路上 import。代价是第一次提问多花两三百毫秒
      （httpx 等首次 import），而那一下正好发生在用户刚按下回车、屏幕还没清的时候，
      看得见的是"面板在转"，不是卡顿。
    """
    from . import pipeline
    return pipeline


def _answer_text(d):
    """管线读数 → 给用户看的那段话（含末尾的步骤清单）。"""
    say = (d.get("say") or "").strip()
    if say:
        text = say
    elif d.get("found"):
        label = (d.get("label") or "").strip()
        if d.get("has_box"):
            text = (f"找到了「{label}」，可点“指出位置”查看。" if label
                    else "找到了，可点“指出位置”查看。")
        # found=true 但没给 bbox：模型只说了中心点。**不画框** —— 拿点造框是编数据。
        else:
            text = (f"看到「{label}」了，但它没有清楚的边界，没敢框。" if label
                    else "看到了，但它没有清楚的边界，没敢框。")
    else:
        reason = (d.get("reason") or "").strip()
        text = reason or "屏幕上没有找到。"
    # 步骤块。★ 不拿 `found` 当门：拒答但顺手给出流程（"没找到，不过你可以这样做：…"）
    #   是合法且有用的回答；该不该给由模型自己决定（契约里写了"没有就填 []"）。
    steps = d.get("steps")
    if isinstance(steps, list):
        from .guidance import plan_branches, step_with_branches
        branches = plan_branches(d.get('branches'), len(steps))
        clean = [f'{i}. {step_with_branches(step.strip(), i, branches)}'
                 for i, step in enumerate(steps, 1) if isinstance(step, str) and step.strip()]
        if clean:
            text += '\n\n接下来这样做：\n' + '\n'.join(clean)
    return text


# ★ 用户 live 原话：「我问他还有没有屏幕中的PowerShell他跟我说输入框，**一点上下文都没有**
#   可不行」。此前每一问都是孤立的一句：`history_note` 这个口子在 prompts 里早备好了，
#   产品侧**零接线**（`_ask` 只传 goal 与 image_size）。
# 对话面板保留本次会话记录；发给模型的上下文只取最近几轮。
HISTORY_TURNS       = 3     # 回喂几轮（一问一答算一轮）
HISTORY_ENTRY_CHARS = 200   # 单条最多留几个字（一轮里问和答各算一条）


def _clip_one_line(s: str, limit: int = HISTORY_ENTRY_CHARS) -> str:
    """压成一行再截长。★ 折行是必须的：提示词里"用户问：/你答："靠换行分条，
    一条里带着换行会把结构撑断（`say` + 步骤块天生是多行的）。"""
    s = " ".join(str(s).split())
    return s if len(s) <= limit else s[:limit - 1] + "…"


def _history_note(thread, turns: int = HISTORY_TURNS) -> str:
    """`_ai_thread` 的尾巴 → 给模型的「之前聊过什么」。没有可用历史 ⇒ `""`（整段不渲染）。

    ★ 失败轮**不算"你答"**：`_push_ai_reply` 会给失败那条的第三槽写上 `"fail"`，
      历史上就记成「你上一轮没答成功（当时的提示是…）」。不标的话，模型会以为
      「模型响应超时了，稍后再试。」是自己说过的话，接着往下编。
    ★ 拼装时机在 `_input_submit` 里、worker 之前：此刻**本轮问题还没进线程**
      （它在回答落地时才 append）⇒ 历史天然不含本轮，模型不会把本轮问题当历史。
    """
    pairs: list[tuple[str, str, object]] = []
    pending: str | None = None
    for it in (thread or []):
        try:
            role, text, opts = it
        except (TypeError, ValueError):     # 不是三元组 = 不是我们放的，跳过
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        if role == "user":
            pending = text                 # 悬空的 user（后面没跟 ai）会在下一轮被顶掉
        elif role == "ai" and pending is not None:
            pairs.append((pending, text, opts))
            pending = None
    pairs = pairs[-turns:]                 # 只留最近 N 轮（上限见上面那段注释）
    if not pairs:
        return ""
    lines = ["以下是你和用户**之前**的对话（最近的排在最后）。这次要回答的问题写在"
             "「你的任务」里，**不是**这里的任何一句 —— 看清楚再接话：别重复已经答过的。",
             # ★ 2026-11-05 live 复验（三问）：第二问「还有呢」被答成「在这个输入框里
             #   输入『还有呢』」—— 原句「也别把上一轮的目标当成这一轮的目标」把
             #   省略式追问的回指路径堵死了。这里改成**明确要求顺着上一轮补全**。
             "★ 如果本轮问题是个**省略式追问**（比如「还有呢」「那个呢」「不对」「第二个呢」），"
             "先顺着上一轮的问题把它补全（问的仍然是同一件事的后续），再回答；"
             "不要把它当成一段要输入给别的软件的文字，也不要当作全新的问题重头理解。"]
    for q, a, opts in pairs:
        lines.append(f"用户问：{_clip_one_line(q)}")
        if opts == "fail":
            lines.append(f"你上一轮没答成功（当时给用户的提示是：{_clip_one_line(a)}）")
        else:
            lines.append(f"你答：{_clip_one_line(a)}")
    return "\n".join(lines)


class GlassOverlay(QWidget):
    """全屏透明玻璃覆盖层：置顶、不进任务栏、永远鼠标穿透"""

    # 关闭按钮的尺寸/位置，必须和着色器里的 BTN_*_PX 保持一致（都是逻辑像素）
    BTN_W, BTN_H, BTN_TOP = 120, 34, 8
    BTN_PAD = 6   # 热区比按钮外扩这么多，留一点容错

    DURATION_MS   = 280    # 框定位与展开保留过渡，同时及时让出操作画面
    # 扫掠亮带转速：约 9 秒一圈。注意**看上去**的周期是它的一半（约 4.5 秒）：
    # 带子过框心之后图案是中心对称的，转过半圈两个斑就回到出发时的位置（_bands.py
    # 实测相位 0 与 0.5 完全相同）。所以这一个数管的是 4.5 秒的视觉节奏，
    # 不是 9 秒——"不抢注意力"要的是 4.5 秒这个数。
    TURNS_PER_SEC = 0.11
    SPIN_FPS      = 60     # 收缩态的重绘上限。扫掠不需要 125Hz
    MIN_SEL_PX    = 8      # 小于这个尺寸的选区当误触

    #   另一件事，见 `glass/shaders.py` 里 ARROW_* 那段的出处说明）。画多大的三个
    #   数（笔画半宽/头展宽/头回折/杆长）在着色器源码里，这里只管"摆哪儿"。
    ARROW_SMALL_SIDE_PX = 64   # 出箭头的判据：min(宽, 高) < 这个数（逻辑像素）
    ARROW_GAP_MM        = 3.0  # 箭头离选区的净空(毫米)。框环从选区边界往外占
    #   INNER_MM(3mm) + 外侧半条光带(RIM_MM≈0.86mm)，这 3mm 把它们全让开，
    #   还留出约 2mm 的视觉间隙 —— 箭头既不压目标，也不压在框环上
    ARROW_MIN_LEN_PX    = 14   # 贴边兜底时杆长的下限（逻辑像素），见 `_arrow_fallback`

    # 提问历史最多留几条（一问一答算两条）。留着的理由与 `INPUT_KEEP` 同一条：
    # 只留最新一条等于每次都在覆盖，回头看不出"它到底收到过什么"。

    # ---- 悬浮球（产品需求文档 §2.1 / §6.4）。全是逻辑像素 ----
    # 球画在同一个全屏着色器里，不开第二个窗口：全屏覆盖层本来就一直在、本来就置顶、
    # 本来就每 8ms 轮询一次光标位置，也已经有一套「光标进热区就临时关穿透」的机制。
    # 再开一个窗口等于把这些重写一遍，还要处理两个 GL 上下文。
    BALL_D_PX     = 52     # 球直径
    BALL_MARGIN   = 12     # 吸边后球离屏幕边缘留的余量
    BALL_GROW_PX  = 3      # 悬停时半径胀这么大的量（按住的反馈靠呼吸圈，不靠胀大）
    LONG_PRESS_MS = 350    # 按住超过这么久算长按（→ 直接拉出搜索框并进入录音态）
    DRAG_SLOP_PX  = 5      # 位移超过这么远就判为拖动，不再是点击
    PANEL_W_PX    = 380    # 展开后功能面板的宽，与排版模块共用尺寸
    PANEL_H_PX    = 620    # 任务摘要、分页、正文、输入依次排布；低屏高仍会自动夹取
    PANEL_R_PX    = 18     # 面板圆角（比药丸小，长成面板时圆角要收一点才像面板）
    PANEL_PAD_PX  = 22     # 面板内边距：关闭 ✕ 中心距面板右上角
    PANEL_X_PX    = 9      # 关闭 ✕ 的半臂长。必须和着色器里 sdSegment 那两行一致
    PANEL_X_HIT_PX = 18    # ✕ 的命中半径（比 ✕ 本身大，否则很难点中）
    EXPAND_MS     = 120    # 保留球、输入条、面板的连续形态，缩短等待
    HOLD_MS       = 16     # 只衔接一帧，不在两段之间明显停顿
    # 磨砂的淡入/淡出时长。**磨砂只在面板长成（v 到 1）之后才开始升**。
    # ★ 合仓批注：Demo 原注释后半「升的同时 BlurPlate 的窗口透明度跟着从 0 到 1 ——
    #   系统那层模糊就是靠这个连续淡入的（_fadespike.py 实测：台阶 7→131→255 连续，
    #   且拨回来可逆）」**不落地** —— BlurPlate/真模糊按红线②不进合仓。这里驱动的是
    #   着色器里那层磨砂视觉本身（3a 落位的底板层/玻璃斜边层，门控 = u_frost > 0.001）。
    # 淡出比淡入快：收起时磨砂要赶紧让开，否则缩回去的框后面拖着一块糊。
    FROST_IN_MS   = 100
    FROST_OUT_MS  = 70
    REC_BREATH_S  = 1.1    # 长按录音时呼吸一圈的秒数

    # ---- 真输入框（合仓 P3）----
    # QSettings 的键值与 Demo 侧**同名同值**（`glass_engine.py:1626-1631`）：合仓
    # 前后读写的是同一份历史，合并那一步不断档。
    # ★ Demo 那边的 `SETTINGS_KEY`（球位置落盘，W2-9）**不搬** —— 那是另一本账，
    #   等它在 Pro 立项时再一起做；这里只搬输入框这一组。
    SETTINGS_ORG  = "Zhilu"
    SETTINGS_APP  = "Zhilu"
    INPUT_KEY     = "input/history"
    INPUT_KEEP    = 20     # 留最近 20 条，够回头看出它收到过什么

    # ---- 钩子健康检查 ----
    # 连续这么多拍都发现「光标停着、钩子最后报的位置却在别处」才判定钩子死了。
    # 取 3 而不是 1：单次抖动（比如验证脚本用 SetCursorPos 搬光标）不该触发重装。
    HOOK_STRIKES  = 3

    # ★ 连续判「被摘掉」到第这么多次就**停止重装**，只喊一声，等它自己恢复。
    #   为什么要这个上限（2026-10-05 实测）：存在一种状态 —— **全屏游戏占前台**时 ——
    #   里，钩子**装得好好的**（`SetWindowsHookExW` 成功、`is_installed()` 为真、
    #   `SendInput` 也进队），却**连一个事件都收不到**：真鼠标 0 条、自检注入 0 条；
    #   游戏一退，同样的代码立刻收到 4272 条真事件。
    #   那种状态下这套判据每 ~50ms 就定一次罪、重装一次，而**重装治不了它**
    #   （15 秒实测 267 条警告），且每次重装都留一段真实空窗（这期间球真的点不动）。
    #   ⇒ 判死到顶后不再重装：球照样点不动，但不再空窗、不再刷屏，也不再白费那次注入；
    #     `seen()` 一涨（钩子又出声了）就整个复位，回到正常判死与重装。
    HOOK_REINSTALL_MAX = 5

    # 启动自检的容差（逻辑像素）。20 这个数是有来处的，不能凭感觉调小：
    # 钩子报的是**事件**的位置，QCursor.pos() 报的是**此刻**的位置，鼠标快速移动时
    # 两者天然会差几个像素。取小了会把**好**的换算判成坏的。而真正要抓的那个缺陷
    # （忘了除 dpr）在主屏上会偏 250 像素以上 —— 20 抓得住它，且抓不住噪声。
    COORD_TOL_PX  = 20

    # ---- 引导框的样式（S2）----
    # ★ 这三个数**全部抄自着色器**，不是这里另定的：`shaders.py:337-338` 画选区亮边用的
    #   就是 `sA = sLine*0.60 + sGlow*0.10` 与 `sCol = vec3(0.62, 0.86, 1.00)`。
    #   写成一份是为了让 `guide_element()` 能把"元素长什么样"完整说清楚（阶段 2 的
    #   元素表要的就是这个）；★ 但它**不是** GPU 那侧的真相来源 —— 真正的颜色仍由
    #   着色器决定。两边一旦漂移，改的应该是这里去对齐着色器。
    GUIDE_STYLE = {
        "line": (0.62, 0.86, 1.00),   # = shaders.py:338 的 sCol
        "line_alpha": 0.70,           # = 亮线峰值 0.60 + 柔光 0.10（shaders.py:337）
        "fill_alpha": 0.0,            # ★ 硬不变量：内部一点 alpha 都不给（shaders.py:331-332）
    }

    # ★ 2026-10-06（R2(a)）：外沿越界记录只留最近这么多笔。一次引导/一次拉框只写一笔，
    #   但这东西随会话**无界增长**（用户反复拉到屏边就反复写）⇒ 必须有上限。
    #   读数取用时看**最后一笔**（当场那一次），前面的是上下文。
    GUIDE_OVERSHOOT_MAX = 32

    # ---- 拖放通道（合仓 P3b 笔 2）----
    # 悬停亮边的**兜底复原**时限（秒）。用户半路松手时 `dragLeave` 未必到，
    # 不来就是一圈永远亮着的边（Demo 第 17 轮就抓的是这个）。同值照搬。
    DROP_HOT_TIMEOUT = 0.35
    # 被拒理由在屏上挂多久（秒）。Demo 只存不显示，这个寿命是 Pro 新定的：
    # 合计那句最长三十来字，给够读完的时间，又别赖着不走。
    REFUSAL_HOLD_S = 4.0

    def __init__(self, windowed=False, intro=False):
        super().__init__(None)
        self.windowed = windowed
        # ★ 2026-10-11（P4b，缺口 C）：启动动画（玻璃从球长开到全屏）总开关。
        # 由入口显式启用；组件和标准测试默认不播放启动动画。
        self._intro = intro

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint          # Windows 上透明的硬性前提
            | Qt.WindowType.WindowStaysOnTopHint       # W2-3 显示在所有普通窗口之上
            | Qt.WindowType.Tool                       # → WS_EX_TOOLWINDOW，W2-4 不进任务栏
            | Qt.WindowType.WindowDoesNotAcceptFocus   # → WS_EX_NOACTIVATE，点击不抢焦点
            | Qt.WindowType.WindowTransparentForInput
        )
        # 必须在 native window 创建（show）之前设，show 之后再设无效
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._closing = False
        self._waiting_for_gl = False
        self._shown_valid_surface = False
        self.glass = LiquidGlassWidget(self)
        self.glass.frame_invalidated.connect(self._hold_gl_surface)
        self.glass.frameSwapped.connect(self._reveal_gl_surface)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.glass)

        # ---- 面板排版子控件（合仓 P3）----
        # 直接给父、**不进 layout**、几何自管：与 glass 同一坐标系（layout margins=0，
        # 覆盖层全屏钉在屏幕原点 ⇒ 控件坐标 == 屏逻辑坐标）。挂法出处：Demo
        # `_childprobe.py`（a=1 那半）＋ 本仓 `z_composite_alpha_ab.py`（半透明那半，
        # P0 读数为「合成正确」）。整轮 WA_TransparentForMouseEvents（类内置）⇒
        # 鼠标照常穿到覆盖层，_tick 的热区逻辑与 ✕ 判定一行不用改。
        self.content = PanelContent(self)
        self.content.hide()

        # 输入与正文共用一个原生面板窗口，几何使用面板局部坐标。
        self.input_box = InputBox(on_submit=self._input_submit,
                                  on_empty_return=lambda: self._task_feedback('next'),
                                  on_focus_out=self._keep_top,
                                  on_wheel=self._input_wheel,
                                  on_drop=self._input_drop, parent=self.content)
        self.input_box.hide()
        self.input_box.textChanged.connect(self.content._sync_composer)
        # ★ 这根线必须接：控件自己的 textChanged 只标它**自己**的高度缓存脏，
        #   而面板要不要长高是覆盖层的事。不接，用户光打字不动鼠标时 `_tick` 里
        #   `if self._dirty` 那一支整个不跑（打字不会让覆盖层变脏），`_dh_target`
        #   永远停在旧值 —— 表现就是"面板不长"（Demo 第 17 轮 `_growprobe.py` 抓出来的）。
        self.input_box.textChanged.connect(self._input_text_changed)

        # 暂留旧调用的兼容对象；生产拖放由原生面板接收，不再显示此窗口。
        self.dropsink = DropSink(on_drop=self._sink_drop)
        self.dropsink.hide()

        # ---- 接 AI（S3/S4，2026-10-08）----
        # 飞行中的后台管线。**单引用就是重入护栏本身**：非 None 时再按回车直接挡掉。
        self._worker     = None
        self._task_paused = False
        self._resume_pending = False
        self._request_epoch = 0
        self._follow_version = 0
        self._capture_scope = 'window'
        self._screen_scope = 'window'
        self._capture_selection = None
        self._answer_style = 'brief'
        self._step_mode = StepMode(self)
        self._pointer_location = None
        self.content.step_requested.connect(lambda number, sub: self._step_mode.enter((number, sub)))
        self._target_window = None
        self._answer_window_snapshot = None
        self._follow_window_snapshot = None
        self._guidance_stale = False
        self._last_target_check = 0.0
        self._task_controls = None
        self._voice = None
        self._voice_message = ''
        # 清屏前的现场快照（`_blank_for_shot` 存、`_restore_after_shot` 还）。
        # None = 此刻没在清屏。它同时是"恢复"这一步的幂等闸。
        self._shot_saved = None
        # 提问历史 [(role, text, opts), …]，与 `SAMPLE["chat"]` 同形 —— 直接喂给
        # `set_state("chat", chat=…)`。★ 记在覆盖层而不是控件里：`set_state` 每次
        # 都把 `_st` 整个换掉，状态存在控件里会被自己冲掉。
        self._ai_thread  = []
        self._panel_tab = 'chat'
        # 图钉只控制本次会话的面板收起，不扩大观察或任务授权。
        self._panel_pinned = False
        # 这一问的原文。`fail` 那条路上要拿它画 user 气泡 —— 那时 worker 可能已经
        # 收了尾，从 `self._worker.goal` 取是**时序赌注**，不如当场记下来。
        self._ai_goal    = ""
        self._task_goal = ''
        self._task_corrections = ('', [])
        self._step_confirmations = ('', [])
        self._step_verifications = ('', {})
        self._task_obstacles = ('', [])
        self._follow_mode = 'off'
        self._task_frames = []
        self._observation_revision = 0
        self._help_cache = None
        self._pending_help = None
        self._missing_feedback = ('', 0)
        self._task_capture_scope = None
        self._task_completed = False
        self._awaiting_completion = False
        self._task_reply = None
        self._previous_tasks = []
        self._last_feedback = None
        self._last_task_note = ''

        # 输入区从内容区抢走的像素数（第 17 轮口径：面板高**恒为** PANEL_H_PX，
        # 空间从面板内部出）。`_dh_target` 由 `_sync_input_box` 每帧从输入框**拉**；
        # 缓动与夹取在 `_ball_step` 里。
        self._dh        = 0.0
        self._dh_target = 0.0
        # 空态引导的显形程度：输入框里一有字就往 0 走（字进一寸、引导退一寸）。
        self._chips        = 1.0
        self._chips_target = 1.0

        # ---- 附件（P3a 接空模型，P3b 笔 1 接交互）----
        # `_att_n`/`_att_items` 都从这一个模型取 —— 排版、`dh` 上限共用一个答案。
        # `_att_scroll`/`_drop_hot` 是横向偏移与拖放悬停：笔 1 起 `_att_scroll`
        # **真的会动**（条带横向拖动），笔 2 起 `_drop_hot` 也真的会动（拖放通道）。
        self._atts       = AT.Attachments()
        self._draft_region = None
        self._att_scroll = 0.0
        # `_drop_hot` 从笔 2 起**真的会动**（拖放悬停，D2）。`_drop_hot_at` 是最近
        # 一次拖放事件的时刻，兜底复原用（见 `_tick`）；`_refusal`/`_refusal_at`
        # 是被拒的那句话与它的时刻（W3-8，`_drop_done` 写、`_tick` 到期清）。
        self._drop_hot   = False
        self._drop_hot_at = 0.0
        self._refusal    = ""
        self._refusal_at = 0.0
        # 附件条上的横向拖动：{p0, last, moved}，形态与 `_ball_bp` 同款但**互斥**
        # （一次按下只进一支）。None = 没在拖。
        self._att_bp     = None

        self._hwnd        = None
        self._last_pos    = None
        self._btn         = 0.0
        self._btn_target  = 0.0
        self._dirty       = True

        # ---- 鼠标钩子 ----
        self._dpr          = 1.0    # 物理 → Qt 逻辑的除数，start() 里从屏幕取
        self._screen_key   = None   # 上一拍看到的主屏 (宽, 高, dpr)，见 _watch_screen
        self._coord_checked = False # 启动自检只做一次
        self._hook_grab    = None   # None / "L" / "R"：这一手鼠标归我们了就吞到底
        self._want_quit    = False  # 点了关闭药丸。**不立刻 quit**，回 _tick 再走
        self._hook_strikes = 0      # 连续几拍看着"可疑"
        self._hook_dead_n  = 0      # 连续判「被摘掉」了几次。**任何事件进来就清零**
        self._hook_gave_up = False  # 判死到 HOOK_REINSTALL_MAX ⇒ 降级：不再重装
        self._seen_prev    = mousehook.seen()  # 上一拍的回调计数：发现"钩子又出声了"
        self._cursor_prev  = None   # 上一拍的物理光标位，用来只判"静止"的那种拍
        self._probe_base   = None   # 自检注入前的回调计数；None = 没有在等的自检
        self._probe_wait   = 0      # 自检打出去之后等了几拍

        # ---- 收缩动画。收缩和展开是同一套代码，只是 from/to 对调 ----
        self._anim_dir    = 0        # 0 停 / +1 收缩 / -1 展开
        self._t_raw       = 0.0      # 线性进度 0..1
        self._from        = None     # p 空间矩形
        self._to          = None
        self._r_from      = 0.0      # 圆角半径的起止值(p 空间)
        self._r_to        = 0.0
        self._shrink_from = 0.0      # u_shrink 的起止值
        self._shrink_to   = 0.0
        self._phase       = 0.0      # 扫掠亮带相位(圈)
        self._spin_acc    = 0.0      # 重绘节流用
        self._last_tick   = time.monotonic()

        # ---- 框选模式 ----
        self._selecting   = False
        self._drag        = None     # 拖拽起点(逻辑像素 QPoint)
        self._sel_rect    = None     # 当前预览选区(逻辑像素元组)

        # ---- 引导框（2026-10-01，S2）----
        # None = 没有引导框。否则 {"elem": guide_element 的返回,
        #                          "steps_total": int|None, "step_i": int}
        # ★ **不复用 `_selecting`**：那是瞬态（球淡出、光标被夺），而引导态要求
        #   球和光标都正常 —— 用户要能点被圈住的那个目标。见 guide_element 那段。
        self._guide       = None
        # ★ 2026-10-06（R2(a)）：外沿越界的流水账。`guide_element()` 明写"越界的框应当被
        #   上层看到并记录" —— 这里就是那个上层（见 `_target_for` / `_note_overshoot`）。
        #   ★ 记的是**画出来的框**越界多少，**元素矩形原样不动**（`coords.py:314-326` 的口径）。
        #   累积不重置：它是流水账，不是状态 —— 谁看过、看过几次，本身就是读数。
        self.guide_overshoots = []
        self._guide_exit  = None     # 上一次出口的原因（"用户" / "步数用尽"）。
        # None = 没有箭头。否则 {"slot": "左上"…"右"|"贴左"…, "fallback": bool,
        #                        "tail": (x,y), "tip": (x,y), "len_px": float}
        # （逻辑像素）。★ 画出来的那份在 `glass.arrow`（p 空间）—— 和球/选区同一条
        # 分工：这边管"摆哪、为什么"，控件那边只管"读 uniform → 画图"。
        self._arrow_info  = None
        #   ★ 产品自己不读它 —— 加它只有一个理由：验证脚本要能分辨"是谁关的"。
        #     和 `_pill_clicked` 抽成方法是同一种让步，见那边的注释。

        # ---- 悬浮球 ----
        # 球心用屏幕逻辑像素（和 QCursor 同一个坐标系），只在喂着色器时才转 p 空间。
        # 开机位置在 start() 里给：__init__ 时窗口还没几何，self.width() 是 0。
        self._ball_c      = QPoint(0, 0)   # 球心(逻辑像素)
        self._ball_v      = 0.0   # 展开进度：0 = 球，0.5 = 搜索框，1 = 面板
        self._ball_v_to   = 0.0   # 目标进度，每帧朝它推
        self._ball_hover  = 0.0   # 悬停程度 0..1，驱动胀大
        self._ball_show   = 1.0   # 显形程度 0..1（框选时淡出到 0，别挡住拉框）
        self._ball_show_to = 1.0
        self._ball_p      = 0.0   # 按住/录音程度 0..1（长按时由时间驱动呼吸）
        self._ball_bp     = None  # 按下中的手势：{起点, 时刻, 是否已判为拖动, 是否已判为长按}
        self._ball_hold_t = 0.0   # 单击第一段结束后还要停多久才进第二段（秒）
        # 磨砂显现程度 0..1（u_frost），由 _ball_step 每帧推进、_push_ball 同步给控件。
        # ★ 合仓 P2-3b 起真的会动（3a 里恒 0）；可见门 = u_frost + u_ball_panel。
        self._frost       = 0.0

    # ---------- 生命周期 ----------

    def start(self):
        # 普通无边框窗口铺满主屏，避开 Windows 的全屏切换和首帧未初始化的表面。
        screen = QGuiApplication.primaryScreen()
        self.glass.invalidate_frame()
        self.setScreen(screen)
        if self.windowed:
            self.setGeometry(160, 120, 1280, 720)
        else:
            self.setGeometry(screen.geometry())

        self._hwnd = int(self.winId())
        # ★ 全类唯一一次写穿透位。此后谁都不许再写 —— 这是本方案买的那条不变量，
        #   验证脚本 v2_clickthrough.py 会从头到尾盯着这一位没变过。
        set_click_through(self._hwnd, True)   # W2-5 启动即穿透
        # ★ 2026-10-06（R2(b)）：dpr==0 是防御性挡（Qt 正常恒 ≥1），与
        #   `_primary_wh_dpr` 的 `d <= 0.0` 同一口径；用量点本来就有 `or 1.0`。
        self._dpr = float(screen.devicePixelRatio()) or 1.0
        self._last_tick = time.monotonic()

        # 鼠标入口。覆盖层收不到鼠标事件，所以这是球**唯一**的输入来源。
        self._install_hook()

        # 穿透状态下收不到任何鼠标事件，只能轮询 QCursor.pos()
        self._poll = QTimer(self)
        self._poll.setInterval(8)             # 约 120Hz，GetCursorPos 是用户态读取
        self._poll.timeout.connect(self._tick)
        self._poll.start()

        # 任务栏会抢 topmost，定期压回来
        self._top = QTimer(self)
        self._top.setInterval(1000)
        self._top.timeout.connect(self._keep_top)
        self._top.start()

        # 主屏几何 / dpr 会变（拔屏、改缩放）：半秒一拍看着它，变了就把球夹回来。
        # ★ 用独立低频定时器、不搭在 120Hz 的 `_poll` 上：判据 C3 只要求 ≤2 秒，
        #   没必要给每帧的热路径加活（v4 的空闲开销 I1 已经是已知红点）。
        self._screen_key = self._primary_wh_dpr()
        self._watch = QTimer(self)
        self._watch.setInterval(500)
        self._watch.timeout.connect(self._watch_screen)
        self._watch.start()
        self.show()

    def _hold_gl_surface(self):
        if self._waiting_for_gl or self._closing:
            return
        self._waiting_for_gl = True
        self.setWindowOpacity(0.0)

    def _reveal_gl_surface(self):
        if not self._waiting_for_gl or not self.isVisible() or self._closing:
            return
        window = self.windowHandle()
        if not self.glass._frame_has_alpha or window is None or not window.format().hasAlpha():
            return
        self._waiting_for_gl = False
        if not self._shown_valid_surface:
            self._shown_valid_surface = True
            self._place_ball_default()
            if self._intro:
                self._play_intro()
        self._dirty = True
        self.setWindowOpacity(1.0)

    # ---------- 主屏变化监视（2026-10-04，R2(c) 实施）----------
    #   · 改缩放（T2）：Qt 把窗口与 glass 自己跟过去了（滞后 0.49–0.98 s），但产品
    #     自己记的 `_dpr` 和球位**两路都不跟**；
    #   · 拔屏（T3）：窗口**也不跟**（240 秒纹丝不动）⇒ 几何一律取"当前主屏的逻辑
    #     几何"，**不能读 `glass.width()/height()`**（T3 下它是旧的）。
    # ★ 只夹球：不重建窗口、不重排 UI（§9.5）；本来就在屏内 ⇒ 逐位不动（C4）。

    def _primary_wh_dpr(self):
        """当前主屏的逻辑宽高与 dpr。读不到（正换屏 / 主屏暂时为空）返回 None。"""
        s = QGuiApplication.primaryScreen()
        if s is None:
            return None
        g, d = s.geometry(), float(s.devicePixelRatio())
        if g.width() <= 0 or g.height() <= 0 or d <= 0.0:
            return None                 # dpr == 0 会让物理→逻辑的除法炸掉
        return (g.width(), g.height(), d)

    def _watch_screen(self):
        """主屏几何 / dpr 变了 ⇒ 重取 dpr + 重算 px_per_mm + 把球夹回屏内。

        （C1 / C2 / C5；px_per_mm 重算是 R2(b)，2026-10-06 用户拍「甲」。）
        """
        cur = self._primary_wh_dpr()
        if cur is None:
            # 读不到：只在"从能读变成读不到"的那一次喊一声，别每半秒刷屏
            if self._screen_key is not None:
                print("[指路] ★ 警告：读不到主屏几何 / dpr —— 这一轮球不会跟着换屏走")
                self._screen_key = None
            return
        if cur == self._screen_key:
            return
        was = self._screen_key
        self._screen_key = cur
        self._dpr = cur[2]                            # C2：坐标换算改用新 dpr
        if not self.windowed:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                self.setScreen(screen)
                self.setGeometry(screen.geometry())
        # ★ 2026-10-06（R2(b)）：毫米换算基准跟同一拍重算 —— 它原来只在
        #   initializeGL 算一次（renderer.py:51），屏换 / 改缩放后框的毫米族
        #   （光带 / 外扩 / 圆角）会按旧屏算（T2 改档偏差 = dpr 比）。用户
        #   2026-10-06 拍「甲」：跟着重算（让已有元素画对，不是新行为）。
        #   读旧值用 getattr：initializeGL 理论上可能还没跑过（它一跑就有值）。
        old_pxmm = getattr(self.glass, "px_per_mm", None)
        self.glass.px_per_mm = screen_px_per_mm()
        if was is not None:
            old_show = f"{old_pxmm:.6f}" if old_pxmm is not None else "未初始化"
            print(f"[指路] 主屏变化：{was} → {cur} —— 重取 dpr + 重算 px_per_mm"
                  f"（{old_show} → {self.glass.px_per_mm:.6f}）+ 球夹回屏内")
        before = (self._ball_c.x(), self._ball_c.y())
        self._ball_clamp(cur[0], cur[1])              # C1：W2-12 的「拉回可见区域」
        after = (self._ball_c.x(), self._ball_c.y())
        if after != before:
            print(f"[指路] 球 {before} → {after}（主屏 {cur[0]}×{cur[1]}）")
        self._dirty = True

    # ---------- 交互 ----------

    def button_rect(self) -> QRect:
        """按钮本体，和着色器画出来的药丸完全重合"""
        r = self.rect()
        return QRect((r.width() - self.BTN_W) // 2, self.BTN_TOP, self.BTN_W, self.BTN_H)

    def hot_rect(self) -> QRect:
        """热区 = 按钮外扩一圈。**只用来控制按钮的淡入淡出**。

        ★ 2026-09-23 起它不再影响鼠标穿透（位永远开着）。所以这块区域只是"光标
          走近就把按钮显出来"的视觉预告，**不吃任何点击** —— 用户在屏幕顶部正中
          点浏览器标签时不会再被吃掉。真正会被吞掉的只有按钮本体（`button_rect`）
          和球/面板自己的形状，见 `_on_hook_event`。
        """
        return self.button_rect().adjusted(-self.BTN_PAD, -self.BTN_PAD,
                                           self.BTN_PAD, self.BTN_PAD)

    # ---------- 几何换算 ----------

    def _p_rect(self, x, y, w, h):
        """逻辑像素矩形 → p 空间 (cx, cy, halfW, halfH)。

        uv.y 在 GL 里向上是 0、向下是 1，所以要翻；p.x 乘了 aspect，宽也要乘。
        用 glass 的尺寸而不是 self 的：着色器的 u_resolution 传的是前者，
        两者一旦不一致（布局改动、加了边距），整个映射就静默错位。
        """
        W, H = self.glass.width(), self.glass.height()
        aspect = W / H
        return (((x + w * 0.5) / W - 0.5) * 2.0 * aspect,
                (1.0 - (y + h * 0.5) / H - 0.5) * 2.0,
                (w / W) * aspect,
                (h / H))

    def _px_in_p(self) -> float:
        """一个逻辑像素在 p 空间里有多长。和着色器里的 px = 2.0 / u_resolution.y 同源。

        悬浮球的半径、悬停胀大量、关闭 ✕ 的臂长都是逻辑像素，转 p 空间全走这里。
        另写一个 2.0 / 720 之类的常数，换分辨率后球的尺寸就不对了。
        """
        return 2.0 / self.glass.height()

    def _target_for(self, rect):
        """选区矩形(逻辑像素) → 收缩目标 (p 空间矩形, 圆角半径)。"""
        W, H = self.glass.width(), self.glass.height()
        px   = self.glass.px_per_mm
        f, over = frame_rect(rect, W, H, px)
        if any(over):
            self._note_overshoot(rect, f, over)
        return target_frame(rect, W, H, px)

    def _note_overshoot(self, sel, frame, over):
        """外沿越界 ⇒ 记一笔 + 印一行。**只在真的越界时被调**（不越界一个字不印）。

        记录三样：元素矩形原样（`rect`）、越界多少（`over`，左/右/上/下，逻辑像素）、
        夹完之后在哪（`clamped`）—— 最后一栏是"画之前夹回屏内"那一步的**当场证据**，
        与 `target_frame` 内部走的是同一个 `clamp_rect_to_screen`，不会各说各话。
        """
        clamped = clamp_rect_to_screen(frame, self.glass.width(), self.glass.height())
        self.guide_overshoots.append({"rect": tuple(sel), "over": tuple(over),
                                      "clamped": clamped, "t": time.monotonic()})
        del self.guide_overshoots[:-self.GUIDE_OVERSHOOT_MAX]   # len ≤ 上限时是空切片
        print(f"[guide] 外沿越界 左{over[0]:.1f} 右{over[1]:.1f} "
              f"上{over[2]:.1f} 下{over[3]:.1f} 逻辑像素 —— 已记录，画之前夹回屏内"
              f"（元素矩形原样 x={sel[0]:.0f} y={sel[1]:.0f} "
              f"w={sel[2]:.0f} h={sel[3]:.0f}）")

    # ---------- 悬浮球：几何 ----------

    def _place_ball_default(self):
        """开机位置：主屏右边缘、垂直居中。

        文档只说「屏幕中出现一个可移动的玻璃小球」，没指定位置。放右边缘正中
        对多数界面遮挡最小，而且它本来就能拖、能吸边。位置不落盘，每次启动都回这里。
        """
        W, H = self.glass.width(), self.glass.height()
        self._ball_c = QPoint(W - self.BALL_D_PX // 2 - self.BALL_MARGIN, H // 2)

    def _ball_shape(self):
        """当前这一帧球/面板的矩形 (x, y, w, h, r)，逻辑像素（左上角 + 宽高）。

        三个关键帧用同一个进度 v ∈ [0, 1] 插出来：

            v = 0.0   球           —— 圆
            v = 0.5   搜索文本框   —— 右端钉住，向左拉成一条药丸
            v = 1.0   功能面板     —— 底边钉住，整体向上长成长方形

        三态都是「矩形 + 圆角」，所以两段之间形状是连续的，看不到接缝——这正是
        不让着色器分两套画法的原因。缓动只在段内做，跨段用同一个 v，所以单击的
        两段动画中间停顿一下也不会跳。

        三个关键帧一律用**边**写，不写中心。球心是 (cx, cy)，而矩形记的是左上角，
        两种写法混在一处必然错一次 —— 第一版就是这样：球心的 y 当成了左上角、
        右端写成 right - 宽/2，于是球整个偏出屏幕 18 像素。它被下面的夹取悄悄挪了
        回来，屏幕上看着"有球"，但画出来的位置和 _ball_c 差了 18 像素，命中判定
        跟着一起错（按住球心点不中）。写成边，这种错一眼能看出来。

        画和命中判定都走这一个函数，不可能对不上。
        """
        R = self.BALL_D_PX * 0.5 + self.BALL_GROW_PX * self._ball_hover
        cx, cy = self._ball_c.x(), self._ball_c.y()
        right  = cx + R      # 球 / 搜索框 / 面板三者右端对齐
        bottom = cy + R      # 搜索框 → 面板时底边钉住，所以是"向上"长

        k0 = (cx - R, cy - R, 2.0 * R, 2.0 * R, R)                       # 球
        k1 = (right - self.PANEL_W_PX, cy - R,                            # 搜索文本框
              self.PANEL_W_PX, 2.0 * R, R)
        # 小屏只压缩中间正文，底部输入和点击几何随同一实际高度移动。
        panel_h = min(self.PANEL_H_PX, self.glass.height())
        k2 = (right - self.PANEL_W_PX, bottom - panel_h,
              self.PANEL_W_PX, panel_h, self.PANEL_R_PX)

        v = min(1.0, max(0.0, self._ball_v))
        if v <= 0.5:
            a, b, u = k0, k1, smoothstep(0.0, 1.0, v / 0.5)
        else:
            a, b, u = k1, k2, smoothstep(0.0, 1.0, (v - 0.5) / 0.5)
        x, y, w, h, r = (a[i] + (b[i] - a[i]) * u for i in range(5))

        # 拉出面板后可能顶出屏幕（球贴着上边或左边时），整体挪回来。
        # 挪而不是裁：面板必须是完整的，裁掉的控件等于不存在。
        #
        # 余量取 0 而不是留几个像素：球悬停时会胀大 3 像素，任何正余量都会在
        # 鼠标移到球上的那一瞬间把它往屏内推一下 —— 表现为"鼠标一碰球，球跳一下"。
        # 夹取只该在真的出屏时兜底，不该跟悬停动画打架。
        W, H = self.glass.width(), self.glass.height()
        x = min(max(x, 0.0), max(0.0, W - w))
        y = min(max(y, 0.0), max(0.0, H - h))
        return (x, y, w, h, r)

    def _ball_close_center(self):
        """面板关闭 ✕ 的中心（逻辑像素）。位置从这里出，传给着色器的 u_ball_x。

        着色器不在自己那边另算一遍这个点：两处各算一遍，一旦漂移就是
        「看得见 ✕ 但点不中」，而且只有面板恰好长到某个尺寸时才露出来。
        """
        x, y, w, h, _ = self._ball_shape()
        return (x + w - self.PANEL_PAD_PX, y + self.PANEL_PAD_PX)

    def _ball_hit(self, pt) -> bool:
        """光标是否落在球/面板上。用画出来的同一个形状判。"""
        if self._ball_show < 0.5 or self._selecting:
            return False
        x, y, w, h, r = self._ball_shape()
        return sd_round_rect(pt.x(), pt.y(), x + w * 0.5, y + h * 0.5,
                             w * 0.5, h * 0.5, r) <= 0.0

    def _ball_close_hit(self, pt) -> bool:
        """光标是否落在面板的关闭 ✕ 上。只在面板基本长成之后才算数。"""
        if self._ball_v < 0.9 or self._ball_show < 0.5:
            return False
        ex, ey = self._ball_close_center()
        return math.hypot(pt.x() - ex, pt.y() - ey) <= self.PANEL_X_HIT_PX

    def _ball_clamp(self, W, H):
        """把球心夹进 W×H 这块屏 —— **只夹，不吸边**。"""
        R, m = self.BALL_D_PX * 0.5, self.BALL_MARGIN
        cx, cy = self._ball_c.x(), self._ball_c.y()
        self._ball_c = QPoint(min(max(cx, int(R + m)), int(W - R - m)),
                              min(max(cy, int(R + m)), int(H - R - m)))

    def _ball_uniform(self):
        """把球的状态翻成着色器要的那几个 uniform。没球可画时返回 None。

        返回 (u_ball, u_ball_r, u_ball_a, u_ball_p, u_ball_icon, u_ball_panel, u_ball_x)。
        手指图标和面板 ✕ 的淡入淡出**在这里算**，不丢给着色器按 v 猜：两条曲线
        互不重叠（v ≥ 0.5 时图标已归零），但那是巧合，写成两处很脆弱。
        """
        if self._ball_show <= 0.001:
            return None
        x, y, w, h, r = self._ball_shape()
        ex, ey = self._ball_close_center()
        rect  = self._p_rect(x, y, w, h)      # (cx, cy, halfW, halfH)，p 空间
        xp    = self._p_rect(ex, ey, 0.0, 0.0)[:2]
        v = min(1.0, max(0.0, self._ball_v))
        return (rect,
                r * self._px_in_p(),                       # 圆角半径，逻辑像素 → p 空间
                self._ball_show,
                self._ball_p,
                min(1.0, max(0.0, 1.0 - v / 0.4)),         # 手指图标：展开就淡出
                min(1.0, max(0.0, (v - 0.5) / 0.5)),       # 关闭 ✕：面板长成后才出现
                xp)

    @staticmethod
    def _norm_rect(a, b):
        x0, x1 = sorted((a.x(), b.x()))
        y0, y1 = sorted((a.y(), b.y()))
        return (x0, y0, x1 - x0, y1 - y0)

    # ---------- 收缩 / 展开 ----------

    def shrink_to(self, rect):
        """rect: 逻辑像素选区 → 启动收缩"""
        self._from           = self.glass.frame_uniform()
        self._to, self._r_to = self._target_for(rect)
        self._r_from         = self.glass.radius
        # ★★ 2026-10-01（S2）修：原来写死 0.0，它假设"这一趟一定从全屏态出发"。
        #    而**移动**是从**已收缩态**出发的（引导框移动 = 换个 rect 重新收缩）⇒
        #    u_shrink 会从 0 再涨一次，**扫掠亮带重新淡入一遍**。
        #    改成从当前值出发；全屏态下 `glass.shrink` 逐位就是 0.0，所以
        #    「用户拉框」这条老路径**一个数都不变** —— 这是这条改动敢做的前提。
        #    它有自己的正对照（v5 的 G3 / PC-G3）：不然就是一条"没量过的修改"。
        self._shrink_from    = self.glass.shrink
        self._shrink_to      = 1.0
        self._t_raw          = 0.0
        self._anim_dir       = 1
        self._last_tick      = time.monotonic()   # 别让上一帧停顿时攒下的 dt 一次冲进来
        self._dirty          = True

    def expand(self):
        """展开回全屏"""
        #    它分不清「**已经**在全屏了」与「收缩**刚起步**」—— 后者在缓动跑过第一拍
        #    之前 `glass.shrink` **也还是 0.0**（`_step_anim` 要等第一拍才写值）。
        #    那个约 16ms 的窗口里提交/结束引导 ⇒ 这里早退 ⇒ 动画被掐死在起点、
        #    `_snap_anim()` 于是落到**收缩端**，环留在旧目标上而引导状态已经没了
        #    ⇒ 下一问的截图会拍到旧框（探针 H3d-b 复现，读数曾落在 `dry_A20`）。
        #    加 `_anim_dir == 0`（当前没有动画在跑）把"能从这儿早退"收紧成
        #    "真正的全屏静止态"。同款判据同文件 `_tick` 里已有一处（清箭头那段）。
        if self._anim_dir == 0 and self.glass.shrink <= 0.001:
            return
        self._from        = self.glass.frame_uniform()
        self._to          = self._p_rect(0, 0, self.glass.width(), self.glass.height())
        self._r_from      = self.glass.radius
        self._r_to        = 0.0
        # ★ 同 shrink_to 那一处：原来写死 1.0。落定态下 `glass.shrink` 就是 1.0，
        #   逐位相同；而**动画途中**再按一次「框选」键时它才不会让画面跳一下。
        self._shrink_from = self.glass.shrink
        self._shrink_to   = 0.0
        self._t_raw       = 0.0
        self._anim_dir    = -1
        self._last_tick   = time.monotonic()
        self._dirty       = True

    def _step_anim(self, dt) -> bool:
        """推进一步动画，返回是否需要重绘。收缩和展开共用这一套，只是 from/to 对调。"""
        if self._anim_dir == 0:
            return False

        self._t_raw = min(1.0, self._t_raw + dt * 1000.0 / self.DURATION_MS)

        if self._t_raw >= 1.0:
            # 落定态直接赋目标值，不靠插值逼近：f + (r-f)*1.0 在浮点下不精确等于 r，
            # 会让静止的框长期停在一个差 1ulp 的位置上
            self.glass.frame  = self._to
            self.glass.radius = self._r_to
            self.glass.shrink = self._shrink_to
            self._anim_dir    = 0
        else:
            (self.glass.frame, self.glass.radius,
             self.glass.shrink) = anim_state(self._from, self._to,
                                             self._r_from, self._r_to,
                                             self._shrink_from, self._shrink_to,
                                             self._t_raw)
        return True

    def _snap_anim(self) -> bool:
        """把正在跑的收缩/展开**当场落定**（跳到动画终点），不播完 520ms。"""
        if self._anim_dir == 0:
            return False
        self._t_raw = 1.0
        self._step_anim(0.0)
        self._dirty = True

    # ---------- 启动动画（P4b / 缺口 C）----------

    def _play_intro(self):
        """玻璃从球的形状长开到全屏 —— 启动第一帧不再是"啪"一下整屏玻璃。"""
        x, y, w, h, r = self._ball_shape()              # v=0 ⇒ 圆（右边缘居中的球位）
        self.glass.frame  = self._p_rect(x, y, w, h)
        self.glass.radius = r * self._px_in_p()         # 半径：逻辑像素 → p 空间
        self.glass.shrink = 1.0                         # 收缩态外观（发光小块）
        self.expand()                                   # 从上面这三个值出发，长回全屏
        return True

    #
    # 「只给小目标出箭头」= 选区短边 < `ARROW_SMALL_SIDE_PX`。大目标维持原样（只有
    # 框环）。起因是用户反馈「框选的框太小，很难发现」—— 箭头是给"小到看不清框"
    # 的那一类目标加的路标。
    #
    # 摆位全在这一节（着色器只吃尾点/头点两个点）：八档候选按
    # 左上→右上→左下→右下→上→下→左→右 取第一个"整支放得下"的；八档都不行
    # ⇒ 贴余量最大的那条边兜底，并在 `_arrow_info` 里留痕（哪一档兜的、杆缩到多短）。
    # ★ 不压住目标是**结构性**的，不是"看起来没盖住"：箭头整体在框外 —— 尖端离
    #   选区至少 INNER_MM + ARROW_GAP_MM，比框环外沿还远一截。
    # ★ 生命周期：放 = `_on_pipeline_ok`（大目标显式收走）；收 = `begin_select` /
    #   `_input_submit` ④ / 展开动画落定（见 `_tick`）。展开期间不硬切 ——
    #   箭头靠 `u_shrink` 随框一起淡出（`shaders.py` 里 aArrow 那两行）。

    def _clear_arrow(self):
        """收走箭头：状态位与画面**同一步**落下（两处都写，不许只写一半）。"""
        self._arrow_info   = None
        self.glass.arrow   = None
        self.glass.arrow_a = 0.0

    def _set_arrow(self, sel):
        """给一个选区（窗口局部逻辑像素）摆箭头；大目标显式收走。

        `sel` 与 `guide_element` 收的是同一个坐标系 —— 调用方先做
        `_logical_rect_to_local`，这里不重复换算（一份换算只留一处，见那儿）。
        """
        x, y, w, h = (float(v) for v in sel)
        if min(w, h) >= self.ARROW_SMALL_SIDE_PX:
            self._clear_arrow()
            return

        W, H = self.glass.width(), self.glass.height()
        pxmm   = self.glass.px_per_mm                     # 逻辑像素 / 毫米
        hw     = ARROW_W_MM * pxmm                        # 笔画半宽
        spread = hw * ARROW_HEAD_SPREAD_K                 # 头展宽（垂直于杆）
        back   = hw * ARROW_HEAD_BACK_K                   # 头回折（沿杆往尾方向）
        L      = ARROW_LEN_MM * pxmm                      # 杆长
        gap    = (INNER_MM + self.ARROW_GAP_MM) * pxmm    # 尖端离选区的净空

        def fits(tail, tip):
            """整支箭头在窗口内的**精确**判据：三段线段的端点包围盒，各方向再撑 hw。

            为什么精确：线段并集的包围盒 = 端点包围盒；圆头等于把盒子各方向撑 hw。
            四个端点里两个"头"的端点由 `back`/`spread` 算出来，所以头展宽也在里面。
            方向仍然是"宁可判放不下"（换下一档）：屏外露一截的箭头比换个位置糟得多。
            """
            dx, dy = tip[0] - tail[0], tip[1] - tail[1]
            ln = math.hypot(dx, dy)
            if ln <= 0.0:
                return False
            ux, uy = dx / ln, dy / ln                     # 杆方向；垂向 = (-uy, ux)
            pts = (tail, tip,
                   (tip[0] - ux * back - uy * spread, tip[1] - uy * back + ux * spread),
                   (tip[0] - ux * back + uy * spread, tip[1] - uy * back - ux * spread))
            xs = [q[0] for q in pts]
            ys = [q[1] for q in pts]
            return (min(xs) - hw >= 0.0 and min(ys) - hw >= 0.0
                    and max(xs) + hw <= W and max(ys) + hw <= H)

        diag = math.sqrt(0.5)
        cx, cy = x + w * 0.5, y + h * 0.5
        # (档名, 杆的方向 —— 从尾点指向头点 = 从外指向选区, 尖端落点)
        cands = (
            ("左上", ( diag,  diag), (x - gap * diag,      y - gap * diag)),
            ("右上", (-diag,  diag), (x + w + gap * diag,  y - gap * diag)),
            ("左下", ( diag, -diag), (x - gap * diag,      y + h + gap * diag)),
            ("右下", (-diag, -diag), (x + w + gap * diag,  y + h + gap * diag)),
            ("上",   (0.0,   1.0),   (cx,                  y - gap)),
            ("下",   (0.0,  -1.0),   (cx,                  y + h + gap)),
            ("左",   (1.0,   0.0),   (x - gap,             cy)),
            ("右",   (-1.0,  0.0),   (x + w + gap,         cy)),
        )
        chosen = None
        for slot, (ux, uy), tip in cands:
            tail = (tip[0] - ux * L, tip[1] - uy * L)
            if fits(tail, tip):
                chosen = (slot, tail, tip, False)
                break
        if chosen is None:
            chosen = self._arrow_fallback(x, y, w, h, W, H, gap, L, hw, spread)

        slot, tail, tip, fallback = chosen
        self._arrow_info = {"slot": slot, "fallback": fallback, "tail": tail, "tip": tip,
                            "len_px": math.hypot(tip[0] - tail[0], tip[1] - tail[1])}
        # 两点各走一次 `_p_rect`（它收的是左上角 + 宽高，给 0 尺寸就是"这个点"）。
        # 不自己乘 aspect/翻 y —— 那份换算是 `_p_rect` 一处的事
        self.glass.arrow = (self._p_rect(tail[0], tail[1], 0.0, 0.0)[:2]
                            + self._p_rect(tip[0], tip[1], 0.0, 0.0)[:2])
        self.glass.arrow_a = 1.0
        if fallback:
            print(f"  [指路] 箭头：八档都放不下 ⇒ 贴{slot[1:]}兜底"
                  f"（杆长缩到 {self._arrow_info['len_px']:.0f}px）")
        self._dirty = True

    def _arrow_fallback(self, x, y, w, h, W, H, gap, L, hw, spread):
        """八档都不行 ⇒ 贴余量最大的那条边摆：杆长缩到放得下。

        余量 = 窗口四边到选区对应边的距离；沿选边摆时另一轴按头展宽夹进窗口。
        ★ 这是一条**兜底**，不是常规路径：出箭头的判据是短边 < 64，那种选区在四边
          里总有一边余量 ≫ 净空+杆长（八档里必然有一档成立）。真走到这儿，说明
          "小目标"这个前提本身被改过了 —— 所以它留痕（档名带"贴"字、`fallback=True`）。
        """
        m = (x, W - (x + w), y, H - (y + h))                    # 左 / 右 / 上 / 下
        i = max(range(4), key=lambda k: m[k])
        slot = ("贴左", "贴右", "贴上", "贴下")[i]
        if i < 2:                                               # 杆横着：左 / 右
            cy  = min(max(y + h * 0.5, spread + hw), H - spread - hw)
            tx  = (x - gap) if i == 0 else (x + w + gap)
            ln  = max(1.0, min(L, (tx - hw) if i == 0 else (W - tx - hw)))
            tail, tip = ((tx - ln, cy), (tx, cy)) if i == 0 else ((tx + ln, cy), (tx, cy))
        else:                                                   # 杆竖着：上 / 下
            cxx = min(max(x + w * 0.5, spread + hw), W - spread - hw)
            ty  = (y - gap) if i == 2 else (y + h + gap)
            ln  = max(1.0, min(L, (ty - hw) if i == 2 else (H - ty - hw)))
            tail, tip = ((cxx, ty - ln), (cxx, ty)) if i == 2 else ((cxx, ty + ln), (cxx, ty))
        return (slot, tail, tip, True)

    # ---------- 框选模式 ----------

    def begin_select(self):
        """进入框选模式。

        ★ 2026-09-23 起**不碰穿透位**：位永远开着，右键从钩子来。以前这里要
          `set_click_through(False)`，而框选态是当时唯一一个"整屏可点"的窗口 ——
          那正是最危险的窗口。现在它整个不存在了。
        """
        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active and not runtime.prepare_selection():
            return
        if self._worker is not None:
            return
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active:
            mode.leave(expand=False)
        self._clear_inline_answer()
        self._capture_selection = None
        self._selecting = True
        self._drag      = None
        self._sel_rect  = None
        # 兜底基线（2026-10-06）：上一拍记下的光标位。None = 还没落基线。
        # 见 `_tick` 里那段 —— 那里是它唯一的读者。
        self._sel_fb_last = None
        self.glass.sel  = None
        self._clear_arrow()   # 用户要自己拉框了 —— 上一次 AI 的箭头收走（记号只有一个）
        # 球淡出：它悬在最上层，会盖住正在框的那块。手里那个手势也一并作废
        self._ball_show_to = 0.0
        self._ball_bp      = None
        self._ball_p       = 0.0
        # 十字光标。★ 窗口收不到鼠标事件，`setCursor()` 已经没用了（那是"鼠标在我
        #   窗口上时显示什么"），只能直接 SetCursor。而且必须在**每一次**吞掉的
        #   移动上重申 —— 光标是共享资源，别的东西会把它改回去。
        #   ★ 这条是**未实测的假设**，见 mousehook.set_cross_cursor 的说明。
        mousehook.set_cross_cursor()
        self._dirty = True

    def end_select(self):
        self._selecting = False
        self._drag      = None
        self.glass.sel  = None
        self._ball_show_to = 1.0
        # 不 unsetCursor：光标形状由下层窗口随下一次移动自己恢复（它在我们的钩子
        # 放行之后会收到 WM_MOUSEMOVE → WM_SETCURSOR）。这里多写一次没有意义，
        # 而且窗口根本不持有光标。
        self._dirty = True

    def toggle_select(self):
        """一个键管三态：全屏态→进框选；框选中→取消；已收缩→展开回全屏。

        热键不用裸 Esc 的原因：这个窗口带 WindowDoesNotAcceptFocus（穿透要靠它），
        永远不取焦点，收不到键盘；而注册全局的裸 Esc 会把所有其它程序的 Esc 抢走。
        """
        GlassOverlay._cancel_screen_interaction(self)
        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active and not runtime.prepare_selection():
            return
        if self._worker is not None:
            return
        if self._selecting:
            self.end_select()
        elif self._guide is not None:
            # ★ 2026-10-01（S2）新增的这一支。原来没有它，引导态会掉进下面的
            #   `expand()` 分支 —— 屏幕上看着一样（框收起来了），但 `_guide` 会
            #   留在原地：一个"已经不在屏上、状态位却说它在"的框。下一个
            #   `guide_step` 会拿它当活着的框继续走。
            # ★ 2026-10-08：这一支现在有了 AI 侧的常客 —— AI 答到目标后（进了引导
            self.guide_end("用户")
        elif self.glass.shrink > 0.001:
            # 这一支留着：`guide_end()` 之后展开动画还在跑（520ms）时再按一次
            # 「框选」键，走的就是这里。那时 `_guide` 已经是 None，直接展开是幂等的。
            self.expand()
        else:
            self.begin_select()

    def _update_sel_rect(self, pos):
        self._sel_rect = self._norm_rect(self._drag, pos)
        self.glass.sel = self._p_rect(*self._sel_rect)
        self._dirty    = True

    # ---------- 引导框：元素形状 + 生命周期（S2）----------
    # ★ 缺口 F 已拍 **A**（2026-10-01）：用户拉的框与 AI 的引导框**不能同时在场**。
    #   「框」= **一个**"当前关注区" —— 用户拉框**定义**它，AI 分步指引时**移动**它，
    #   代码上的样子：**「用户重新定义」与「AI 移动」走的是同一个操作**
    #   （`shrink_to` 到一个新的 rect）—— 所以这里**不需要**为"用户覆盖 AI 的框"
    #   写任何特殊分支。那个"强信号"本身就是形状对不对的判据。
    #
    # ★ 为什么元素形状是"一个元素（矩形 + 样式）"而不是"一个框"：
    #   计划 :369-370 的元素表要的是 `u_elem_rect` / `u_elem_style`，阶段 2 换的只是
    #   现在写死成"一个框"，阶段 2 就得回来拆一遍。
    #
    # ★ 为什么**不复用** `_selecting`（那是看起来最省事的位置，而它是错的）：
    #   `_selecting` 是瞬态 —— 期间球淡出（`_ball_hit:312` 直接返回 False）、
    #   光标被夺（`begin_select:445`）。而引导框态**必须**让球和光标都正常：
    #   用户要能点被圈住的那个目标。★ 这一点由 S1 买下的"穿透位永不翻转"白送
    #   （`start()` 里置一次，此后谁都不再写）—— 引导框**天然可点**，
    #   这正是 Pro 比 Demo 近的那一步。姐妹项目独立读码量到同一条，理由不同

    def guide_element(self, rect, style=None) -> dict:
        """逻辑像素矩形 + 样式 → **元素描述**。纯函数：不改任何状态，可单测。

        返回 `{"kind", "rect", "style", "p"}`：
          - `rect` 是**逻辑像素**的 (x, y, w, h) —— "我要的那个矩形"
          - `p`    是喂着色器的那一套（`_p_rect` 的输出）—— "着色器要的那个矩形"
        ★ 两个都落盘，是因为它们是两件事，混成一件以后就分不开了（计划 :369/:435
          把 `u_elem_rect` 说成"控件逻辑像素"，而实际 `u_frame`/`u_sel`/`u_ball`
          收的是 p 空间 —— 这处口径要在阶段 2 上元素表之前对齐，见 S2 交接项）。
        ★ 这里**不做任何夹取/校验**：越界的框应当被上层看到并记录，而不是被悄悄夹住
          —— 与 `coords.py:314-326` 同一条口径。
        """
        x, y, w, h = rect
        return {
            "kind": "focus",
            "rect": (float(x), float(y), float(w), float(h)),
            "style": dict(self.GUIDE_STYLE if style is None else style),
            "p": self._p_rect(x, y, w, h),
        }

    def guide_begin(self, elem, steps_total=None):
        """出生：框出现在 `elem` 上。`steps_total=None` = 只有用户这一个出口。"""
        self._guide      = {"elem": elem, "steps_total": steps_total, "step_i": 0}
        self._guide_exit = None
        self.shrink_to(elem["rect"])

    def guide_step(self, elem) -> bool:
        """移动：框挪到 `elem`。返回 False = 步数已用尽（此时**已经**自动退出）。

        ★ 走的是和"用户重新定义"**同一个** `shrink_to` —— 见这一段开头那条。
        ★ 没有引导框时返回 False 且什么都不做（调用方不该在没出生时走步）。
        """
        g = self._guide
        if g is None:
            return False
        g["step_i"] += 1
        if g["steps_total"] is not None and g["step_i"] >= g["steps_total"]:
            self.guide_end("步数用尽")
            return False
        g["elem"] = elem
        self.shrink_to(elem["rect"])
        return True

    def guide_end(self, reason):
        """撤下本轮框和说明；撤下提示不等于结束整个任务。"""
        self._clear_inline_answer()
        if self._guide is None:
            return
        self._guide      = None
        self._guide_exit = reason
        self.expand()

    # ---------- 主循环 ----------

    def stop_mouse_hook(self):
        """退出时摘钩子。不摘也行（进程结束时系统会摘），但显式摘更干净。"""
        mousehook.uninstall()
        runtime = getattr(self, '_delegate', None)
        if runtime is not None:
            runtime.stop()

    def _install_hook(self):
        """装上钩子，并把结果**大声**报出来 —— 失败绝不能静默。"""
        if mousehook.install(self._on_hook_event):
            print("[指路] 鼠标钩子已装上（球可拖可点；穿透位常开，桌面不会被点死）")
        else:
            # 后果要说清楚，否则用户看到的是"球突然点不动了"而毫无线索。
            print("[指路] ★ 警告：鼠标钩子装不上 —— 悬浮球将**完全点不动**。"
                  "桌面不受影响。常见原因是安全软件拦了 WH_MOUSE_LL。")

    def _pill_clicked(self):
        """关闭药丸被点中。★ 抽成方法是为了让验证脚本能拦住它。

        以前 `QApplication.quit()` 直接写在 mousePressEvent 里，脚本只能靠覆写
        整个鼠标事件处理函数来拦 —— 那等于把被测的那段代码换掉了。
        """
        QApplication.quit()

    # ---------- 鼠标钩子：产品唯一的鼠标入口 ----------
    # 覆盖层永远 WS_EX_TRANSPARENT ⇒ 收不到任何鼠标事件 ⇒ 所有鼠标输入都从
    # win32/mousehook.py 的全局钩子来，这里是**唯一**的路由。
    #
    # ★ `_on_hook_event` 跑在**主线程的消息泵里**：必须快、不许抛异常、不许重绘。
    #   它只改状态位，真正画出来是下一个 _tick 的事。

    def _on_hook_event(self, msg, x_phys, y_phys, data=0) -> bool:
        """钩子回调。返回 True = 吞掉这一发（下层窗口收不到）。

        ★ 坐标：钩子报的是**物理**像素，Qt 要的是**逻辑**像素（见 §1 实测：
          主屏上 逻辑 = 物理 / devicePixelRatio）。忘了除 dpr 的失败形态是
          「看得见球、但点不中」，所以 start() 之后第一次收到事件时会自检一次。

        `data` = `MSLLHOOKSTRUCT.mouseData` 原样（只有滚轮用得上：高 16 位是有符号
        delta，见 WM_MOUSEWHEEL 分支）。默认 0 ⇒ 不传的调用方（探针的假回调）不炸。
        """
        waiting_for_gl = getattr(self, '_waiting_for_gl', False)
        screen = getattr(self, '_screen_interactions', None)
        if screen is not None and screen.grab is not None and msg == mousehook.WM_LBUTTONUP:
            return screen.mouse(msg, x_phys, y_phys, data)
        grab = getattr(self, '_hook_grab', None)
        release = {'L': mousehook.WM_LBUTTONUP, 'R': mousehook.WM_RBUTTONUP}.get(grab, grab)
        if grab is not None and msg == release:
            self._hook_grab = None
            location = getattr(self, '_pointer_location', None)
            self._pointer_location = None
            if waiting_for_gl or not self.isVisible() or getattr(self, '_picking_material', False):
                self._att_bp = self._ball_bp = None
                if grab == 'R' and self._selecting:
                    self.end_select()
            elif grab == 'L':
                if location is not None:
                    scale = self._dpr or 1
                    point = QPoint(round(x_phys / scale), round(y_phys / scale))
                    if location == GlassOverlay._capture_action_at(self, point):
                        QTimer.singleShot(0, lambda: GlassOverlay._run_capture_click(self, location))
                    return True
                if self._att_bp is not None:
                    self._att_release()
                if self._ball_bp is not None:
                    self._ball_release()
            elif grab == 'R' and self._selecting:
                dpr = self._dpr or 1.0
                self._finish_sel(self.mapFromGlobal(QPoint(round(x_phys / dpr), round(y_phys / dpr))))
            return True
        if waiting_for_gl or not self.isVisible():
            # 热键（显示/隐藏）把覆盖层藏起来了。`_ball_hit` 不看可见性，
            # 所以这一条必须在这里判 —— 否则藏起来之后球还在偷吃点击。
            return False

        if getattr(self, '_picking_material', False):
            return False
        if not self._coord_checked:
            self._coord_check()

        dpr = self._dpr or 1.0
        # 全局逻辑坐标（顶层小窗的几何在这个坐标系里），再换覆盖层局部坐标（球/
        # 面板几何用后者）。同一个点只从原始读数算一次、得到两个视图，不各算各的。
        gp = QPoint(int(round(x_phys / dpr)), int(round(y_phys / dpr)))
        pt = self.mapFromGlobal(gp)
        if screen is not None and screen.grab is not None:
            decision = screen.mouse(msg, x_phys, y_phys, data)
            if decision is not None:
                return decision
        content = getattr(self, 'content', None)
        if (grab is None and msg == mousehook.WM_LBUTTONDOWN and not getattr(self, '_selecting', False)
                and (location := GlassOverlay._capture_action_at(self, gp)) is not None):
            self._hook_grab, self._pointer_location = 'L', location
            return True  # 由我们处理这一对事件，画图菜单收不到菜单外点击。
        if (getattr(self, '_native_panel_drag', False) or
                (content is not None and content.isVisible() and content.geometry().contains(gp))):
            return False  # 真窗口由 Qt 投递，钩子不能抢走选字、按钮和拖动事件。
        # 说明框是独立可点击小窗；钩子让出其事件，不翻转全屏覆盖层的穿透位。
        if self._hook_grab is None and GlassOverlay._panel_aux_hit(self, gp):
            return False
        if self._hook_grab is None and screen is not None and screen.grab is None:
            decision = screen.mouse(msg, x_phys, y_phys, data)
            if decision is not None:
                return decision

        # --- 这一手鼠标已经归我们了：吞按下与抬起 ---
        # 按下被吞了，随后的**抬起**也必须吞 —— 下层窗口没收到按下，
        # 却收到抬起，会变成一次"幽灵点击"。**移动不吞**（2026-10-10 改）：
        # 幽灵点击的防线只靠按下/抬起，而光标能跟手走 —— 账见下一段。
        grab = self._hook_grab
        if grab is not None:
            if msg == mousehook.WM_MOUSEMOVE:
                # ★ 2026-10-10（live 复测「拖不动」的收口）：拖动期移动**放行**。
                #   旧口径"按下吞了 ⇒ 移动/抬起也必须吞"里，强制吞的只有**抬起**
                #   （下层没收按下却收抬起 = 一次完整点击）；移动不产生点击。
                #   而吞移动的代价是**光标冻在按下点**：用户推鼠标 → 光标不动 →
                #   以为没拖上 → 缩手 → 物体 1:1 跟手又缩回 → 观感"吸住/拖不动"。
                #   （10-09 live 两轮旁路探针：他推了 55px，全程 cursor 冻结。）
                #   代价（已记账）：拖动那一两秒，光标划过的下层窗口会做悬停高亮、
                #   把自己的光标形状设回去 —— 观感脏，但不是点击。
                if grab == "R":
                    self._update_sel_rect(pt)
                    mousehook.set_cross_cursor()
                elif self._att_bp is not None:
                    # 附件条横向拖动（合仓 P3b 笔 1）。与 `_ball_bp` **互斥**
                    # （一次按下只进一支），顺序照 Demo 的 mouseMoveEvent：条在前。
                    self._att_move(pt)
                elif self._ball_bp is not None:
                    self._ball_move(pt)
                return False
            # 另一颗鼠标键和滚轮继续交给原软件。
            return ((grab == 'L' and msg == mousehook.WM_LBUTTONDOWN)
                    or (grab == 'R' and msg == mousehook.WM_RBUTTONDOWN))

        if msg == mousehook.WM_MOUSEWHEEL:
            # ★ 2026-10-07（合仓 P3，接线点 4）：滚轮在 Pro 里原来**没有任何通道**
            #   （mousehook 只转 BUTTON/MOUSEMOVE，`WM_MOUSEWHEEL` 有常量、永不送达）。
            #   规则：面板态（磨砂升起）+ 光标压在球/面板上 ⇒ 这一格归内容区
            #   （吞掉 + 滚），其余一律放行给下层窗口。
            #   delta：高 16 位、**有符号**（+ = 向前滚，与 Qt angleDelta 同向）；
            #   逐发折算，不按"一格 120"取整 —— 高精度滚轮/触摸板的 delta 不是 120 的倍数。
            #
            # ★ 2026-10-07（合仓 P3a，用户回报「文字输入满的时候，没有滚轮查看上下文的
            #   效果」）：**框上那一片必须先豁免**。展开态 `_ball_hit` 命中的是**整块面板
            #   矩形**（含输入框那一片的槽），而 `WH_MOUSE_LL` 比投递**早** ⇒ 压在框上的
            #   滚轮**先被这一层吞走**、改去滚内容区，框自己的滚动链（自滚 → 滚到头经
            #   `_input_wheel` 转交内容区）永远收不到这一发。
            #   （本条原先写着「光标压在输入框小窗上时滚轮不经过这里」—— **写反了**。）
            #   ⇒ 照抄 WM_LBUTTONDOWN 的同款豁免：落在输入框矩形里的一律放行，
            #     让 Windows 正常投递给框，由框把这一发滚进它自己的滚动链。
            #   ★ 前提：框那一整块**可命中**（2026-10-07 另给框加了一只 alpha=1/255 的
            #     整窗垫底子控件，见 `panel/inputbox.py` 类注释坑 4）—— 框上若只有"字"
            #     可命中，放行会直接穿到后面的程序去，比吞掉更糟。两处改动是一套，
            #     不许只留一处。
            if self._frost > 0.001 and self._input_box_rect().contains(gp):
                return False
            if self._frost > 0.001 and self._ball_hit(pt):
                d = (int(data) >> 16) & 0xFFFF
                if d >= 0x8000:
                    d -= 0x10000
                self.content.scroll_by(-d / 120.0 * scroll_notch_px())
                self._dirty = True
                return True
            GlassOverlay._observe_task_operation(self, x_phys, y_phys)
            return False

        if msg == mousehook.WM_MOUSEMOVE:
            if self._selecting:
                # ★ 2026-10-10：框选态**不再吞**移动（原来吞：防下层悬停高亮/改光标
                #   形状）。用户 live 原话"鼠标像被吸附固定在某个点" —— 框选态连
                #   平时移动都被冻住，正是这句观感的来源。放行后光标跟手；代价同
                #   grab 块那段账（高亮/形状由下层管，十字更难保）。
                mousehook.set_cross_cursor()
            return False

        if msg == mousehook.WM_LBUTTONDOWN:
            if self._selecting:
                # 框选态左键**放行**。以前框选态是"整屏可点"的危险窗口，现在它
                # 不再关穿透位；而拉框只用右键，左键没有理由占着。
                return False
            # 面板右上角的 ✕ 先判：它整个压在面板里面，顺序反了就永远点不到
            if self._ball_close_hit(pt):
                self.collapse_panel()
                self._hook_grab = "L"
                return True
            if GlassOverlay._panel_pin_hit(self, pt):
                self._panel_pinned = not getattr(self, '_panel_pinned', False)
                self.content.set_panel_pinned(self._panel_pinned)
                self._dirty = True
                self._hook_grab = 'L'
                return True
            control = self._task_control_hit(pt)
            if control is not None:
                QTimer.singleShot(0, lambda control=control: self._task_control_action(control))
                self._hook_grab = 'L'
                return True
            action = self._task_feedback_hit(pt)
            if action is not None:
                QTimer.singleShot(0, lambda action=action: self._task_feedback(action))
                self._hook_grab = 'L'
                return True
            # ★ 2026-10-07（合仓 P3，接线点 1）：输入框小窗是覆盖层上第一个"真可点"
            #   的东西。它自己是独立顶层窗、本来收得到点击 —— 但这一层把整屏的
            #   按下先吞了（钩子比投递早），不在这里放行，事件根本到不了它。
            #   ⇒ 落在输入框矩形里的左键**放行**（return False），让 Windows 正常投递。
            #   只在磨砂升起时判（判据与 `_sync_input_box` 的显隐同一个）。
            if self._frost > 0.001 and self._input_box_rect().contains(gp):
                return False
            # ★ 2026-10-07（合仓 P3b 笔 1）：附件预览条的两条路由。位置在
            #   `_ball_hit` **之前** —— 展开态的 `_ball_hit` 命中**整块面板**，
            #   顺序反了就成了"点删除叉去拖整块面板"。叉在前、条在后（照 Demo：
            #   叉压在卡片右上角上，两个命中区不重叠，但顺序摆错，将来谁调了几何
            #   就会变成"点叉去滚了条"）。
            #   两条都在按下时就完成动作（删除 / 进拖动），与 Demo 同序：
            #   ✕ → 叉 → 条 → 面板。
            i = self._att_del_hit(pt)
            if i >= 0:
                self._att_remove(i)
                self._hook_grab = "L"   # 按下吞了 ⇒ 随后的移动/抬起也必须吞
                return True
            if self._att_band_hit(pt):
                self._att_grab(pt)
                self._hook_grab = "L"
                return True
            if self._ball_hit(pt):
                self._ball_grab(pt)
                self._hook_grab = "L"
                return True
            # 关闭药丸。★ 用按钮**本体**判，不用热区：热区比按钮大一圈，用热区
            #   等于"点偏几像素就把玻璃层关掉"。热区边缘那几像素放行给下层窗口，
            #   这也顺手修掉了"屏幕顶部正中点不动浏览器标签"的老毛病。
            if self.button_rect().contains(pt):
                self._want_quit = True   # 不在钩子里 quit：Qt 退出路径不走在消息泵里
                self._hook_grab = "L"
                return True
            GlassOverlay._collapse_on_outside_click(self, (x_phys, y_phys))
            return False

        if msg in (mousehook.WM_LBUTTONUP, mousehook.WM_RBUTTONUP):
            GlassOverlay._observe_task_operation(self, x_phys, y_phys, left_click=msg == mousehook.WM_LBUTTONUP)
            return False

        if msg == mousehook.WM_RBUTTONDOWN:
            if self._selecting:
                self._drag = pt
                self._hook_grab = "R"
                return True

        # 面板底层始终穿透，非左键也要成对截住，避免右键菜单落到底层应用。
        releases = {mousehook.WM_RBUTTONDOWN: mousehook.WM_RBUTTONUP,
                    mousehook.WM_MBUTTONDOWN: mousehook.WM_MBUTTONUP,
                    mousehook.WM_XBUTTONDOWN: mousehook.WM_XBUTTONUP}
        if msg in releases and not self._selecting:
            if self._frost > .001 and self._input_box_rect().contains(gp):
                return False
            if self._ball_hit(pt):
                self._hook_grab = releases[msg]
                return True
            GlassOverlay._collapse_on_outside_click(self, (x_phys, y_phys))

        return False

    def _capture_action_at(self, global_point):
        mode = getattr(self, '_step_mode', None)
        if mode is None or getattr(self, '_cloud_notice', None) is not None:
            return None
        tip = getattr(self, '_inline_guide', None)
        if tip is not None and tip.isVisible():
            actions = ('locate', 'refresh', 'missing') if mode.active else ('locate',)
            for action in actions:
                button = tip.action_buttons[action]
                if button.isVisible() and button.isEnabled() and button.rect().contains(button.mapFromGlobal(global_point)):
                    return ('current', action)
        panel = getattr(self, 'content', None)
        if panel is not None and panel.isVisible() and panel.geometry().contains(global_point):
            key = panel.step_key_at(global_point)
            if key is not None:
                return ('row', key)
            if self._task_feedback_hit(self.mapFromGlobal(global_point)) == 'locate':
                return ('current', 'locate')
        return None

    def _run_capture_click(self, location):
        if location[0] == 'row':
            self._step_mode.enter(location[1])
        else:
            self._task_feedback(location[1])

    def _panel_aux_hit(self, global_point):
        """独立的产品小窗也属于内部；只放行窗口自身，不能豁免整个桌面。"""
        popup = QApplication.activePopupWidget()
        if popup is not None and popup.geometry().contains(global_point):
            return True
        for name in ('_inline_guide', '_scope_menu', '_task_controls', '_cloud_notice',
                     '_records_notice', '_delegate_notice', '_model_service_dialog'):
            widget = getattr(self, name, None)
            if widget is not None and widget.isVisible() and (
                    QRect(widget.mapToGlobal(QPoint()), widget.size()).contains(global_point)
                    if isinstance(widget, PanelMenu) else widget.geometry().contains(global_point)):
                return True
        return False

    def _panel_pin_hit(self, point):
        if getattr(self, '_frost', 0) <= .001:
            return False
        x, y, _, h, _ = self._ball_shape()
        return task_control_rect('pin', h).contains(QPointF(point.x() - x, point.y() - y))

    def _collapse_on_outside_click(self, physical_point=None):
        menu = getattr(self, '_scope_menu', None)
        if menu is not None and menu.isVisible():
            menu.close()
        if getattr(self, '_frost', 0) <= .001 or getattr(self, '_panel_pinned', False):
            return
        if physical_point is not None and getattr(self, '_task_goal', ''):
            from .window_target import task_window_at
            snapshot = (getattr(self, '_answer_window_snapshot', None)
                        or getattr(self, '_follow_window_snapshot', None)
                        or (getattr(self, '_task_reply', None) or {}).get('window_snapshot'))
            if snapshot and task_window_at(snapshot, *physical_point):
                return  # 点击任务里的按钮、菜单或对话框时，指引仍留在屏幕上。
        self.collapse_panel()

    def _can_observe_task(self, *, in_flight=False):
        phase = task_phase(self)
        screen = getattr(self, '_screen_interactions', None)
        return bool(getattr(self, '_follow_mode', None) == 'auto'
                    and getattr(self, '_capture_scope', None) == 'window'
                    and getattr(self, '_task_goal', '')
                    and (phase in ('waiting', 'stale') or (in_flight and phase == 'thinking'))
                    and not getattr(self, '_aside_active', False)
                    and not getattr(self, '_picking_material', False)
                    and getattr(self, '_model_service_dialog', None) is None
                    and not (getattr(self, '_task_reply', None) or {}).get('verified_evidence')
                    and not (screen and screen.engaging)
                    and getattr(getattr(self, '_worker', None), 'capture_scope', None) != 'materials'
                    and not getattr(getattr(self, '_delegate', None), 'active', False))

    def _note_task_interaction(self, worker):
        """截图后发生了新操作，废弃这次在途判断。"""
        if worker is getattr(self, '_dirty_frame_worker', None):
            return
        self._dirty_frame_worker = worker
        self._dirty_frame_epoch = self._request_epoch
        worker.cancel()
        self._dirty = True
        QTimer.singleShot(0, lambda: GlassOverlay._retract_changed_frame(self, worker))

    def _retract_changed_frame(self, worker):
        if worker is not getattr(self, '_dirty_frame_worker', None):
            return
        self._clear_inline_answer()
        self._clear_arrow()
        self.guide_end('分析期间画面被操作')

    def _observe_task_operation(self, x_phys, y_phys, *, left_click=False):
        """点击、拖动或滚动只提供一次待核实的窗口内操作线索。"""
        automatic = GlassOverlay._can_observe_task(self, in_flight=True)
        worker = getattr(self, '_worker', None)
        locating_control = getattr(worker, 'control_position_requested', False)
        guide = getattr(self, '_guide', None)
        inline = getattr(self, '_inline_guide', None)
        location_visible = guide is not None and inline is not None and inline.isVisible()
        locating = getattr(worker, 'location_requested', False)
        delegated_worker = getattr(getattr(self, '_delegate', None), '_worker', None)
        captured_request = bool(getattr(worker, 'window_snapshot', None)) and (
            getattr(worker, 'capture_scope', None) == 'window' and worker is not delegated_worker)
        if not (automatic or location_visible or locating or captured_request or locating_control):
            return
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active and location_visible and not captured_request:
            from .window_target import task_window_at
            if not mode.location_snapshot or task_window_at(mode.location_snapshot, x_phys, y_phys):
                QTimer.singleShot(0, lambda: GlassOverlay._retract_operation_location(self, guide))
            return
        snapshot = (getattr(worker, 'window_snapshot', None)
                    or getattr(self, '_follow_window_snapshot', None))
        from .window_target import api_instance, task_window_at
        if not snapshot or not task_window_at(snapshot, x_phys, y_phys):
            return
        reply = getattr(self, '_task_reply', None) or {}
        position = reply.get('control_position')
        picked_item = bool(left_click and position and position.hit(x_phys, y_phys))
        self._observation_revision = getattr(self, '_observation_revision', 0) + 1
        if location_visible or (guide is not None and position):
            QTimer.singleShot(0, lambda: GlassOverlay._retract_operation_location(self, guide, picked_item=picked_item))
        if automatic and (worker is None or getattr(worker, 'control_check', None)):
            if worker is not None:
                worker.cancel()
            from .control_evidence import CheckboxCheck, MenuCheck, SearchCheck
            origin = reply.get('entry_origin')
            candidates = (reply.get('control_check'), origin)
            check = next((candidate for candidate in candidates
                          if left_click and candidate and not isinstance(candidate, SearchCheck)
                          and candidate.snapshot['hwnd'] == snapshot['hwnd']
                          and candidate.snapshot['pid'] == snapshot['pid'] and candidate.contains(x_phys, y_phys)), None)
            dialog = (origin.dialog if isinstance(origin, CheckboxCheck) else
                      origin.opening if isinstance(origin, SearchCheck) else None)
            if (not check and left_click and dialog and dialog.contains(x_phys, y_phys)
                    and api_instance().top_window_at(x_phys, y_phys) == dialog.snapshot['hwnd']):
                check, snapshot = dialog, dialog.snapshot
            if check:
                if isinstance(check, MenuCheck) and not check.opens_at(x_phys, y_phys):
                    version = self._follow_version = getattr(self, '_follow_version', 0) + 1
                    QTimer.singleShot(0, lambda: GlassOverlay._show_entry_retry(self, check, version=version))
                else:
                    GlassOverlay._queue_auto_observe(self, snapshot, control_check=check)
            elif (not origin or picked_item) and not any(isinstance(item, SearchCheck) for item in candidates):
                GlassOverlay._queue_auto_observe(self, snapshot)
        elif locating_control:
            worker.cancel()
        elif worker is not None and (automatic or locating or captured_request):
            GlassOverlay._note_task_interaction(self, worker)

    def _retract_operation_location(self, guide, *, picked_item=False):
        if guide is not getattr(self, '_guide', None):
            return
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active:
            self._end_step_marker()
            mode.present()
            return
        current = getattr(self, '_task_reply', None) or {}
        if current.get('control_position'):
            from .control_evidence import CheckboxCheck, DialogCheck
            origin = current.get('entry_origin')
            dialog = isinstance(origin, DialogCheck)
            input_role = origin.role if dialog else ''
            instruction = current.get('say') or current.get('current_action') or ''
            if isinstance(origin, CheckboxCheck) and origin.intent.next_control:
                input_role = origin.intent.next_control[0]
                if not input_role and any(word in instruction for word in ('输入', '填写')):
                    input_role = 'edit'
            GlassOverlay._forget_control_position(self, show_hint=not (picked_item or dialog))
            if (picked_item and isinstance(current.get('control_check'), CheckboxCheck)
                    and GlassOverlay._can_observe_task(self, in_flight=True)):
                return  # 等本地读取开始后再在窗口外显示状态，避免卡片挡住新出现的控件。
            if (dialog and not picked_item) or input_role in ('edit', 'combobox'):
                self._show_unlocated_answer(instruction, current.get('label') or '当前操作', requested=True)
            elif picked_item and GlassOverlay._has_known_following(self):
                self._show_unlocated_answer('确认当前操作生效后，点「下一步」。', '核对结果', requested=True)
            return
        self._clear_inline_answer()
        self._clear_arrow()
        self.guide_end('目标窗口已操作')
        if GlassOverlay._has_known_following(self):
            items, index = self._page_plan
            step = items[index]
            self._show_unlocated_answer(step.get('say') or step.get('current_action'),
                                       step.get('label') or '当前操作', requested=True)
        elif getattr(self, '_task_goal', '') and getattr(self, '_follow_mode', None) == 'off':
            # 最后一步也可能包含多个动作，例如打开「文件」后仍需选择「另存为」。
            reply = getattr(self, '_display_reply', None) or current
            instruction = reply.get('say') or reply.get('current_action')
            if instruction:
                self._show_unlocated_answer(instruction, reply.get('label') or '当前操作', requested=True)
        self._sync_task_controls()

    def _search_binding(self):
        reply = getattr(self, '_task_reply', None) or {}
        candidates = (reply.get('control_check'), reply.get('entry_origin'))
        if any(candidates):
            from .control_evidence import SearchCheck
            return next((check for check in candidates if isinstance(check, SearchCheck)), None)
        return None

    def _sync_search_watch(self):
        watcher = getattr(self, '_search_watch', None)
        binding = GlassOverlay._search_binding(self)
        if binding and self.isVisible() and GlassOverlay._can_observe_task(self, in_flight=True):
            from .window_target import api_instance
            hwnd, pid = binding.snapshot['hwnd'], binding.snapshot['pid']
            api = api_instance()
            if api.foreground() == hwnd and api.pid(hwnd) == pid:
                if watcher is None:
                    from .win32.shell import SearchValueWatch
                    watcher = self._search_watch = SearchValueWatch(lambda: GlassOverlay._on_search_change(self))
                watcher.set_target(hwnd, pid)
                return
        if watcher:
            watcher.set_target()

    def _on_search_change(self):
        binding = GlassOverlay._search_binding(self)
        if not binding or not GlassOverlay._can_observe_task(self, in_flight=True):
            return
        from .window_target import api_instance
        if api_instance().foreground() != binding.snapshot['hwnd']:
            return
        worker = getattr(self, '_worker', None)
        if worker is not None:
            if getattr(worker, 'control_check', None) is not binding:
                return
            worker.cancel()
        self._observation_revision += 1
        GlassOverlay._queue_auto_observe(self, binding.snapshot, control_check=binding)

    def _has_known_following(self):
        plan = getattr(self, '_page_plan', None)
        return bool(plan and plan[1] + 1 < len(plan[0]))

    def _advance_from_tab_practice(self, goal, name, snapshot, evidence):
        """把练习核实到的切页结果接回已经写好的主任务。"""
        from .control_evidence import TabCheck
        from .window_target import snapshot_valid
        if (goal != self._task_goal or getattr(self, '_aside_active', False)
                or not GlassOverlay._has_known_following(self) or not self._task_actions_state().get('next')):
            return False
        pages, index = self._page_plan
        reply = pages[index]
        check = reply.get('control_check')
        if not isinstance(check, TabCheck) or check.name != name or check.snapshot != snapshot or not snapshot_valid(snapshot):
            return False
        verify_step(self, reply, evidence)
        pages = list(pages)
        pages[index] = unlocated_step(dict(reply, control_check=None, verified_evidence=evidence))
        self._page_plan = (pages, index)
        # 本次只证明页签选中，旧页面的框要重新核实位置后才能画。
        self._guidance_stale = True
        GlassOverlay._page_move(self, 1, evidence=evidence)
        return True

    def _advance_from_input_practice(self, goal, plan, instruction, snapshot):
        """沿用主引导下一步，用用户确认记录输入进度。"""
        if (goal != self._task_goal or plan is not getattr(self, '_page_plan', None)
                or getattr(self, '_aside_active', False) or not GlassOverlay._has_known_following(self)
                or not self._task_actions_state().get('next')):
            return False
        pages, index = plan
        reply = pages[index]
        bound = reply.get('window_snapshot') or getattr(self, '_follow_window_snapshot', None)
        if (not bound or any(bound.get(key) != snapshot.get(key) for key in ('hwnd', 'pid'))
                or not reply.get('input_text') or reply.get('action_gesture') != 'confirm'
                or step_action(reply).rstrip('。.!！') != instruction.rstrip('。.!！')):
            return False
        # 确认输入不核实新画面，下一步先呈现已有文字。
        self._guidance_stale = True
        GlassOverlay._page_move(self, 1)
        return True

    def _queue_auto_observe(self, snapshot=None, *, retry=False, control_check=None):
        """仅由任务操作触发，连续操作合并为一次复查；手动模式不排队。"""
        if (not control_check and GlassOverlay._has_known_following(self)) or not GlassOverlay._can_observe_task(
                self, in_flight=bool(getattr(getattr(self, '_worker', None), 'control_check', None))):
            return
        snapshot = snapshot or getattr(self, '_follow_window_snapshot', None)
        if not snapshot:
            return
        if retry:
            if getattr(self, '_auto_invalid_retry', 0) >= 1:
                return
            self._auto_invalid_retry = 1
        else:
            self._auto_invalid_retry = 0
        version = getattr(self, '_follow_version', 0) + 1
        self._follow_version = version
        epoch, goal = self._request_epoch, self._task_goal
        revision = getattr(self, '_observation_revision', 0)
        def observe():
            try:
                visible = self.isVisible()
            except RuntimeError:
                return
            if (not visible or version != self._follow_version or epoch != self._request_epoch
                    or revision != getattr(self, '_observation_revision', 0)
                    or goal != self._task_goal or (not control_check and GlassOverlay._has_known_following(self))
                    or not GlassOverlay._can_observe_task(self)):
                return
            from .window_target import follow_context_valid
            if not follow_context_valid(snapshot):
                return
            if control_check:
                GlassOverlay._start_control_check(self, control_check)
            else:
                GlassOverlay._request_follow_observation(self)
        from .control_evidence import CheckboxCheck, DialogCheck, MenuCheck, SearchCheck
        native = isinstance(control_check, (CheckboxCheck, DialogCheck, MenuCheck, SearchCheck))
        QTimer.singleShot(180 if native else 650, observe)

    def _request_follow_observation(self):
        note = feedback_note(self._task_goal, getattr(self, '_task_reply', None), 'refresh')
        note += '\n用户刚在任务窗口操作，或展开了新菜单。结合新画面继续原任务，已展开入口无需重开；点击仅为操作线索，不等于结果已完成。'
        self._input_submit('检查操作结果', feedback='refresh', task_note=note, automatic_follow=True)

    def _start_control_check(self, check, *, locate=False):
        worker = _load_pipeline().GroundingWorker(self._task_goal, capture_scope='window',
                                                  follow_request=True, parent=self)
        worker.control_check = check
        worker.control_position_requested = locate
        from .control_evidence import CheckboxCheck, DialogCheck, SearchCheck
        if locate and isinstance(check, DialogCheck):
            worker.remembered_dialog = getattr(getattr(self, '_target_window', None), 'hwnd', None)
        self._request_epoch += 1
        epoch = worker.observation_epoch = self._request_epoch
        worker.observation_goal = self._task_goal
        worker.observation_revision = self._observation_revision
        worker.follow_version = self._follow_version
        worker.ok.connect(lambda value: self._deliver_request(worker, epoch, 'ok', value))
        worker.fail.connect(lambda message: self._deliver_request(worker, epoch, 'fail', message))
        worker.finished.connect(lambda: self._request_finished(worker))
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        self._request_started_at = time.monotonic()
        origin = (getattr(self, '_task_reply', None) or {}).get('entry_origin')
        if ((isinstance(origin, CheckboxCheck) and check is origin.dialog)
                or (isinstance(origin, SearchCheck) and check is origin.opening)):
            self._clear_inline_answer()  # 旧卡片可能正好挡住重新打开的对话框。
        if isinstance(check, CheckboxCheck):
            from .window_target import WindowRef, target_rect
            scope = check.snapshot
            ref = WindowRef(scope['hwnd'], scope['pid'], scope.get('root_hwnd', 0))
            try:
                protected = target_rect(ref, allow_own_focus=True)
            except (OSError, ValueError):
                protected = scope['rect']
            self._show_unlocated_answer(check.status, '核对结果', requested=True, avoid_rect=protected)
        worker.start()
        self._sync_task_controls()
        self._sync_inline_actions()

    def _apply_control_check(self, worker):
        locate = getattr(worker, 'control_position_requested', False)
        active = self._task_actions_state().get('locate') if locate else GlassOverlay._can_observe_task(self)
        if (not getattr(worker, 'control_result_ready', False) or not active
                or worker.observation_epoch != self._request_epoch or worker.follow_version != self._follow_version
                or worker.observation_revision != self._observation_revision or not self.isVisible()):
            return
        reply = getattr(self, '_task_reply', None) or {}
        check = worker.control_check
        plan = getattr(self, '_page_plan', None)
        from .control_evidence import CheckboxCheck, DialogCheck, MenuCheck, SearchCheck
        origin = reply.get('entry_origin')
        reopening = isinstance(origin, CheckboxCheck) and origin.dialog is check
        restoring_search = isinstance(origin, SearchCheck) and origin.opening is check
        if not plan or (check is not reply.get('control_check') and check is not origin and not (reopening or restoring_search)):
            return
        if restoring_search:
            GlassOverlay._restore_search_dialog(self, origin, worker.control_state, locate=locate)
        elif reopening:
            from .window_target import snapshot_valid
            dialog = worker.control_state
            if not dialog:
                GlassOverlay._show_entry_retry(self, check, locate=locate)
            elif snapshot_valid(dialog.snapshot):
                if dialog.checkbox:
                    GlassOverlay._apply_checkbox_check(self, origin, dialog.checkbox, rebound=True)
                else:
                    self._show_unlocated_answer(f'「{check.title}」已打开。暂时没核实到「{origin.name}」的状态。',
                                               '继续当前步骤', requested=True)
        elif isinstance(check, SearchCheck):
            GlassOverlay._apply_search_check(self, check, worker.control_state, locate=locate)
        elif isinstance(check, CheckboxCheck):
            GlassOverlay._apply_checkbox_check(self, check, worker.control_state, locate=locate)
        elif isinstance(check, (DialogCheck, MenuCheck)):
            GlassOverlay._apply_entry_check(self, check, worker.control_state, locate=locate)
        else:
            GlassOverlay._apply_tab_check(self, check, worker.control_state)

    def _apply_tab_check(self, check, state):
        reply = self._task_reply
        from .control_evidence import same_tab
        from .learning_notes import sheet_name
        from .window_target import follow_context_valid, snapshot_valid
        if not snapshot_valid(check.snapshot):
            if follow_context_valid(check.snapshot):
                self._show_unlocated_answer(f'窗口或弹窗有变化。确认已切到「{check.name}」后，再点「下一步」。',
                                           '核对当前页', requested=True)
            return
        if not same_tab(check.before, state):
            if GlassOverlay._has_known_following(self):
                self._show_unlocated_answer(f'暂时没核实到切页。切到「{check.name}」后，可以点「下一步」。',
                                           '核对当前页', requested=True)
            else:
                GlassOverlay._request_follow_observation(self)
            return
        if not state['selected']:
            active = state.get('active_name')
            current = f'当前是「{active}」。' if active else '目标页签还没选中。'
            self._show_unlocated_answer(f'{current}点「{check.name}」页签。', '还没切到目标页', requested=True)
            return
        evidence = f'已切到「{check.name}」。'
        verify_step(self, reply, evidence)
        if sheet_name(self._task_goal) == check.name:
            self._page_plan = None
            self._guidance_stale = False
            self._answer_window_snapshot = None
            self._help_cache = None
            self._awaiting_completion = True
            completion = {'task_complete': True, 'completion_evidence': evidence,
                          'say': f'已核实 · {evidence}\n\n可以结束任务。'}
            GlassOverlay._show_plan_step(self, completion)
            return
        reply = unlocated_step(dict(reply, control_check=None, verified_evidence=evidence))
        items, index = self._page_plan
        items = list(items)
        items[index] = reply
        self._page_plan = (items, index)
        if GlassOverlay._has_known_following(self):
            GlassOverlay._page_move(self, 1, evidence=evidence)
        else:
            GlassOverlay._show_plan_step(self, reply,
                                         message=f'已核实 · {evidence}\n\n需要后续做法时，点「下一步」。')

    def _apply_entry_check(self, check, result, *, locate=False):
        from .control_evidence import CheckboxCheck, DialogCheck, mentions_control
        from .window_target import snapshot_valid
        current = self._task_reply
        dialog = result if isinstance(check, DialogCheck) else None
        if not result or (dialog and not snapshot_valid(dialog.snapshot)):
            GlassOverlay._show_entry_retry(self, check, locate=locate)
            return
        position = dialog.position if dialog else result
        if position and not position.visible():
            position = None
        if not position and not dialog:
            GlassOverlay._show_entry_retry(self, check, locate=locate)
            return
        items, index = self._page_plan
        opening = check is current.get('control_check')
        following = index + int(opening)
        if following >= len(items):
            return
        step = items[following]
        if not mentions_control((step.get('say') or '') + ' ' + (step.get('current_action') or ''), check.item):
            return
        items = [unlocated_step(item) for item in items]
        if dialog and position and dialog.item != check.item:
            import re
            from dataclasses import replace
            pattern = re.compile(re.escape(check.item), flags=re.IGNORECASE)
            for field in ('current_action', 'say'):
                items[following][field] = pattern.sub(dialog.item, step.get(field) or '')
            steps = list(step.get('steps') or [])
            number = step.get('current_step_index')
            if type(number) is int and 1 <= number <= len(steps):
                steps[number-1] = pattern.sub(dialog.item, steps[number-1])
                items = [dict(item, steps=steps) for item in items]
            step = items[following]
            check = replace(check, item=dialog.item, role=dialog.role)
        message, evidence = None, ''
        if opening:
            evidence = f'「{check.title}」已打开。' if dialog else f'菜单里出现了「{check.item}」。'
            verify_step(self, current, evidence)
            items[index] = dict(items[index], control_check=None, verified_evidence=evidence)
            message = f"{step.get('say') or step.get('current_action') or ''}\n\n已核实 · {evidence}"
        snapshot = dialog.snapshot if dialog else position.snapshot
        reply = dict(items[following], window_snapshot=snapshot, label=check.item, entry_origin=check)
        if position and dialog and dialog.checkbox:
            checkbox = CheckboxCheck(check.item, check.checkbox, dialog.checkbox, check)
            reply['control_check'] = checkbox
            if (not locate and dialog.checkbox.toggle_state == int(check.checkbox.checked)
                    and GlassOverlay._can_observe_task(self)):
                items[following] = reply
                self._page_plan = (items, following)
                self._task_reply = self._display_reply = reply
                GlassOverlay._apply_checkbox_check(self, checkbox, dialog.checkbox, prior_evidence=evidence)
                return
        if not position:
            message = f'「{check.title}」已打开。暂时没核实到「{check.item}」，可以点「重新判断」查看当前窗口。'
        GlassOverlay._show_control_step(self, items, following, reply, snapshot, position, message=message)

    def _apply_checkbox_check(self, check, result, *, locate=False, prior_evidence='', rebound=False):
        from dataclasses import replace
        from .control_evidence import mentions_control
        from .window_target import follow_context_valid
        if not result or (not rebound and result.identity != check.before.identity) or not result.position.visible():
            context = check.dialog.snapshot if rebound else check.snapshot
            if follow_context_valid(context):
                current = self._task_reply
                if current.get('control_position'):
                    GlassOverlay._forget_control_position(self, show_hint=False)
                self._show_unlocated_answer(f'暂时没核实到「{check.name}」的状态。露出控件后，可以再点「指出位置」。',
                                           '核对当前操作', requested=True)
            return
        items, index = self._page_plan
        items = list(items)
        step = items[index]
        snapshot = result.position.snapshot
        completing = check is self._task_reply.get('control_check')
        satisfied = result.toggle_state == int(check.intent.checked)
        action = '勾选' if check.intent.checked else '取消勾选'
        state = ('当前未勾选' if result.toggle_state == 0 else
                 '当前已勾选' if result.toggle_state == 1 else '当前是部分勾选')
        evidence = f'「{check.name}」{state}。'
        updated = replace(check, before=result)
        if not satisfied or (locate and completing):
            field = 'control_check' if completing else 'entry_origin'
            reply = dict(unlocated_step(step), label=check.name, **{field: updated})
            if satisfied:
                message = f'{evidence}可以继续下一步。'
            else:
                message = f'{evidence}请{action}「{check.name}」。'
            GlassOverlay._show_control_step(self, items, index, reply, snapshot, result.position, message=message)
            return
        if completing:
            verify_step(self, step, evidence)
            items[index] = unlocated_step(dict(step, control_check=None, verified_evidence=evidence))
            index += 1
            if index >= len(items):
                message = f'已核实 · {evidence}'
                GlassOverlay._show_control_step(self, items, index - 1, items[index - 1], snapshot, None, message=message)
                return
        reply = unlocated_step(items[index])
        next_control = check.intent.next_control
        position = None
        if next_control and mentions_control(reply.get('say') or reply.get('current_action') or '', next_control[1]):
            reply.update(label=next_control[1], entry_origin=updated)
            if result.next_position:
                self._clear_inline_answer()
                if result.next_position.visible():
                    position = result.next_position
        body = reply.get('say') or reply.get('current_action') or ''
        checks = f'{prior_evidence}{evidence}'
        message = f'{body}\n\n已核实 · {checks}' if completing else body
        if next_control and not position:
            message += f'\n暂时没看到「{next_control[1]}」的位置。'
        GlassOverlay._show_control_step(self, items, index, reply, snapshot, position, message=message)

    def _show_control_step(self, items, index, reply, snapshot, position, *, message=None):
        reply = dict(reply, window_snapshot=snapshot)
        if position:
            if position.role == 'edit' and index + 1 < len(items):
                query = search_query(reply, items[index + 1])
                if query:
                    from .control_evidence import SearchCheck
                    reply.update(control_check=SearchCheck(reply['label'], query, position, reply.get('entry_origin')),
                                 input_text=query)
            left, top, right, bottom = position.box
            pixels = [left, top, right-left, bottom-top]
            scale = self._dpr or 1.0
            reply.update(found=True, has_box=True, confidence=1.0, rect_phys=pixels, control_position=position,
                         rect_logical=[value / scale for value in pixels])
        items[index] = reply
        self._page_plan = (items, index)
        self._answer_window_snapshot = snapshot if position else None
        self._follow_window_snapshot = dict(snapshot)
        self._display_observation_revision = self._observation_revision
        self._guidance_stale = False
        self._help_cache = None
        GlassOverlay._show_plan_step(self, reply, message=message)

    def _apply_search_check(self, check, result, *, locate=False):
        from dataclasses import replace
        from .window_target import follow_context_valid
        instruction = f'在「{check.field}」输入 {check.query}。'
        if not result or not result.field.visible():
            if locate and follow_context_valid(check.snapshot):
                self._show_unlocated_answer(f'{instruction}点进输入框后，把查找词输完整。', '核对查找', requested=True)
            return
        items, index = self._page_plan
        items = list(items)
        current = self._task_reply
        checking = check is current.get('control_check')
        binding = replace(check, position=result.field)
        position = result.result if result.state == 'match' else None
        if position:
            self._clear_inline_answer()
            if not position.visible():
                position = None
        if position and (not checking or index + 1 < len(items)):
            evidence = f'结果列表显示「{check.query}」。'
            if checking:
                verify_step(self, current, evidence)
                items[index] = unlocated_step(dict(current, control_check=None, verified_evidence=evidence))
                index += 1
            reply = unlocated_step(dict(items[index], label=check.query, entry_origin=binding))
            body = reply.get('say') or reply.get('current_action') or ''
            if checking and not any(word in body for word in ('点击', '双击', '点「', '选择', '选中')):
                message = f'已核实 · {evidence}'
            else:
                message = f'{body}\n\n已核实 · {evidence}' if checking else body
            GlassOverlay._show_control_step(self, items, index, reply, result.field.snapshot, position, message=message)
            return
        if result.state == 'match':
            message = f'查找词已输入。列表里暂时没看到「{check.query}」。'
        elif result.state == 'different':
            message = f'查找词与这一步不同。{instruction}'
            record_obstacle(self, {'current_action': instruction}, message)
        else:
            message = instruction
        if not locate and not current.get('control_position') and current.get('search_feedback') == message:
            return
        key = 'control_check' if checking else 'entry_origin'
        reply = unlocated_step(dict(current, label=check.field, search_feedback=message, **{key: binding}))
        field = result.field if locate else None
        GlassOverlay._show_control_step(self, items, index, reply, result.field.snapshot, field, message=message)

    def _restore_search_dialog(self, search, dialog, *, locate=False):
        from dataclasses import replace
        from .control_evidence import CheckboxCheck
        from .window_target import snapshot_valid
        if not dialog:
            GlassOverlay._show_entry_retry(self, search.opening, locate=locate)
            return
        if not snapshot_valid(dialog.snapshot):
            return
        items, index = self._page_plan
        items = list(items)
        if index < 1:
            return
        previous = unlocated_step(dict(items[index-1], label=search.field, input_text=search.query,
                                       verified_evidence='', control_check=None))
        if search_query(previous, items[index]) != search.query:
            return
        source, position, message = search.origin, dialog.position, f'在「{search.field}」重新输入 {search.query}。'
        if isinstance(source, CheckboxCheck):
            if not dialog.checkbox:
                self._show_unlocated_answer(f'「{search.opening.title}」已打开。请检查「{source.name}」后继续查找。',
                                           '继续查找', requested=True)
                return
            source = replace(source, before=dialog.checkbox)
            if dialog.checkbox.toggle_state == int(source.intent.checked):
                position = dialog.checkbox.next_position
            else:
                previous['label'] = source.name
                action = '勾选' if source.intent.checked else '取消勾选'
                message = f'先{action}「{source.name}」，再到「{search.field}」输入 {search.query}。'
                state = ('未勾选', '已勾选', '部分勾选')[dialog.checkbox.toggle_state]
                record_obstacle(self, previous, f'重开后「{source.name}」处于{state}状态。{message}')
                position = dialog.checkbox.position
        previous['entry_origin'] = source
        if not position or not position.visible():
            self._show_unlocated_answer(message, '继续查找', requested=True)
            return
        GlassOverlay._show_control_step(self, items, index - 1, previous, dialog.snapshot, position, message=message)

    def _show_entry_retry(self, check, *, version=None, locate=False):
        from .control_evidence import CheckboxCheck, DialogCheck, SearchCheck
        from .window_target import api_instance, follow_context_valid
        current = getattr(self, '_task_reply', None) or {}
        origin = current.get('entry_origin')
        reopening = ((isinstance(origin, CheckboxCheck) and origin.dialog is check)
                     or (isinstance(origin, SearchCheck) and origin.opening is check))
        if ((version is not None and version != self._follow_version)
                or (check is not current.get('control_check') and check is not origin and not reopening)
                or (not locate and not GlassOverlay._can_observe_task(self, in_flight=True))
                or not follow_context_valid(check.snapshot)):
            return
        if current.get('control_position'):
            GlassOverlay._forget_control_position(self, show_hint=False)
        if isinstance(check, DialogCheck):
            if reopening:
                detail = f'回到原软件，点「{check.name}」打开「{check.title}」，继续当前步骤。'
            elif locate or origin:
                detail = f'在「{check.title}」找「{check.item}」。如果窗口已关闭，点「{check.name}」重开。'
            else:
                detail = f'暂时没核实到「{check.title}」。如果已经打开，点「下一步」继续。'
            self._show_unlocated_answer(detail, '核对当前窗口', requested=True)
            return
        if api_instance().enabled(check.snapshot['hwnd']):
            message = f'点「{check.name}」并保持菜单展开，再找「{check.item}」。'
        else:
            message = f'先处理原软件的弹窗，再点「{check.name}」。'
        self._show_unlocated_answer(message, '继续找菜单项', requested=True)

    def _forget_control_position(self, *, show_hint=True, covered=False):
        from .control_evidence import CheckboxCheck, DialogCheck, MenuCheck, SearchCheck
        from .window_target import api_instance, follow_context_valid, snapshot_valid
        current = getattr(self, '_task_reply', None) or {}
        origin = current.get('entry_origin')
        old_position = current.get('control_position')
        if not origin and not old_position:
            return
        context = origin.snapshot if origin else old_position.snapshot
        opening = (origin.dialog if isinstance(origin, CheckboxCheck) else
                   origin.opening if isinstance(origin, SearchCheck) else None)
        if opening and old_position and not covered:
            api = api_instance()
            if not api.usable(old_position.hwnd) or api.pid(old_position.hwnd) != old_position.snapshot['pid']:
                context = opening.snapshot
        reply = unlocated_step(dict(current, window_snapshot=None))
        self._display_reply = self._task_reply = reply
        plan = getattr(self, '_page_plan', None)
        if plan:
            items, index = plan
            items = list(items)
            items[index] = reply
            self._page_plan = (items, index)
        dialog = isinstance(origin, DialogCheck)
        if dialog and old_position and snapshot_valid(old_position.snapshot, check_popups=False):
            self._follow_window_snapshot = dict(old_position.snapshot)
        else:
            self._follow_window_snapshot = dict(context)
        self._answer_window_snapshot = None
        self._help_cache = None
        self._clear_inline_answer()
        self._clear_arrow()
        self.guide_end('控件位置已失效')
        if show_hint and not getattr(self, '_task_paused', False) and follow_context_valid(context):
            if opening and context is opening.snapshot:
                instruction = (f'在「{origin.field}」输入 {origin.query}。' if isinstance(origin, SearchCheck)
                               else '继续当前步骤。')
                message = f'「{opening.title}」已收起。点「{opening.name}」重开，{instruction}'
                self._show_unlocated_answer(message, '继续当前步骤', requested=True)
            elif dialog:
                message = (f'「{origin.item}」被挡住了。移开遮挡后，点「指出位置」。' if covered else
                           f'在「{origin.title}」找「{origin.item}」。如果窗口已关闭，点「{origin.name}」重开。')
                if old_position and not covered:
                    api = api_instance()
                    hwnd = old_position.hwnd
                    try:
                        if not api.usable(hwnd):
                            message = f'「{origin.title}」已关闭。点「{origin.name}」重开。'
                        elif (api.pid(hwnd) == old_position.snapshot['pid']
                              and tuple(api.rect(hwnd)) != tuple(old_position.snapshot['rect'])):
                            message = f'窗口位置变了。点「指出位置」，在新位置找「{origin.item}」。'
                    except (OSError, ValueError):
                        pass
                self._show_unlocated_answer(message, '继续当前操作', requested=True)
            elif isinstance(origin, MenuCheck):
                message = (f'「{origin.item}」被挡住了。移开遮挡。如果菜单收起，重开「{origin.name}」。'
                           if covered else f'重开「{origin.name}」菜单，再找「{origin.item}」。')
                self._show_unlocated_answer(message, '继续找菜单项', requested=True)
            else:
                label = current.get('label') or '当前控件'
                hint = '控件被挡住了。移开遮挡后，点「指出位置」。' if covered else '点「指出位置」可以重新找到控件。'
                self._show_unlocated_answer(hint, label, requested=True)
        self._sync_task_controls()

    def _page_move(self, direction, *, evidence=''):
        if not self._task_actions_state().get('next' if direction > 0 else 'back'):
            return
        plan = getattr(self, '_page_plan', None)
        if not plan:
            if direction > 0:
                self._input_submit('重新判断', feedback='refresh')
            return
        items, index = plan
        worker = getattr(self, '_worker', None)
        if getattr(worker, 'control_check', None):
            worker.cancel()
            self._request_epoch += 1
        if direction > 0:
            confirm_step(self, items[index])
        following = index + direction
        if not 0 <= following < len(items):
            if direction < 0:
                return
            # 新一步还没拿到，保留已知步骤的回看入口。
            self._guidance_stale = True
            self._answer_window_snapshot = None
            note = feedback_note(self._task_goal, items[index],
                                 'refresh' if step_action(items[index]) in verified_steps(self) else 'done')
            self._input_submit('下一步', feedback='refresh', task_note=note)
            return
        snapshot = items[following].get('window_snapshot')
        revision = getattr(self, '_observation_revision', 0)
        stale = (getattr(self, '_guidance_stale', False)
                 or getattr(self, '_display_observation_revision', revision) != revision)
        if snapshot and not stale:
            from .window_target import snapshot_valid
            stale = not snapshot_valid(snapshot)
        if stale:
            items = [unlocated_step(item) for item in items]
        self._guidance_stale = False
        self._answer_window_snapshot = snapshot if not stale else None
        self._page_plan = (items, following)
        # 手动翻到已知步骤后，不再执行刚才点击安排的同一轮自动复查。
        self._follow_version = getattr(self, '_follow_version', 0) + 1
        reply = items[following]
        cache = getattr(self, '_help_cache', None)
        if cache and cache.frame and cache.snapshot == snapshot and reply.get('has_box'):
            from dataclasses import replace
            self._help_cache = replace(cache, label=reply.get('label') or reply.get('current_action', ''),
                                       instruction=reply.get('say') or reply.get('current_action', ''))
        else:
            self._help_cache = None
        message = None
        if evidence:
            message = f"已核实 · {evidence}\n\n{reply.get('say') or reply.get('current_action') or ''}"
        GlassOverlay._show_plan_step(self, reply, message=message)

    def _show_plan_step(self, reply, *, message=None):
        """翻阅现有做法时更新说明，已核实位置的控件可以直接在原位标出。"""
        self._task_reply = self._display_reply = reply
        GlassOverlay._clear_inline_answer(self)
        self._clear_arrow()
        self.guide_end('显示已知步骤')
        body = (message if message is not None else (reply.get('say') or reply.get('current_action') or '')).strip()
        if body and getattr(self, 'content', None) is not None:
            self._panel_tab = 'chat'
            self._ai_thread.append(('ai', body, None))
            if reply.get('control_position'):
                GlassOverlay._render_requested_location(self, dict(reply, say=body))
            elif self._frost <= .001:
                title = reply.get('label') or reply.get('current_action') or '当前操作'
                self._show_unlocated_answer(body, title, requested=True)
        GlassOverlay._refresh_panel_body(self)
        self._sync_task_controls()

    def _finish_sel(self, pt):
        """右键松手：结束拉框。判定顺序和原来的 mouseReleaseEvent 一字不差。"""
        # ★ 2026-10-06 修（用户拍的甲）：矩形取**钩子累积出来的** `_sel_rect`。
        #   框选态把移动全吞了 ⇒ 松手这一发**按键事件**拿不到新坐标（`WM_RBUTTONUP`
        #   报的就是冻结的光标位 = 按下点）⇒ 旧算式恒得 0 尺寸 ⇒「误触，当取消」，
        #   一个框都拉不出来。旧算式只当"从按下起一发移动都没来过"（`_sel_rect`
        #   还是 None）时的回退 —— 那才是真·误触（点了一下没动）。
        r = self._sel_rect or self._norm_rect(self._drag, pt)
        self._drag = None
        self.end_select()
        if r[2] < self.MIN_SEL_PX or r[3] < self.MIN_SEL_PX:
            return          # 误触，当取消
        #   注意这里**没有**新开一个容器：`guide_begin` 就是 `shrink_to(r)` 加一个状态位，
        #   屏幕上发生的事与改之前**逐位相同**（唯一差别是 `_shrink_from` 那一处修正，
        #   而全屏态下那两行等价）。
        #   ★ `steps_total=None`：用户自己定义的框没有"共几步"这回事（AI 那条路
        #     现在会带上模型拆出来的步数，见 `_on_pipeline_ok`）⇒ 出口只有用户。
        if getattr(self, '_capture_scope', 'primary') != 'primary':
            self._freeze_selection(r)
            self._capture_scope = 'selection'
            self._ball_v_to = 1.0
        self.guide_begin(self.guide_element(r), steps_total=None)
        self._sync_task_controls()

    def _freeze_selection(self, rect):
        """把用户框选的窗口局部逻辑坐标固定为屏幕物理像素，向外取整。"""
        origin = self.mapToGlobal(QPoint(0, 0))
        scale = self._dpr or 1.0
        x, y, width, height = rect
        left = math.floor((origin.x() + x) * scale)
        top = math.floor((origin.y() + y) * scale)
        right = math.ceil((origin.x() + x + width) * scale)
        bottom = math.ceil((origin.y() + y + height) * scale)
        self._capture_selection = (left, top, right - left, bottom - top)

    def _begin_region_select(self):
        GlassOverlay._cancel_screen_interaction(self)
        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active and not runtime.prepare_selection():
            return
        if self._worker is not None:
            return
        GlassOverlay._cancel_voice(self)
        self._clear_inline_answer()
        self._clear_arrow()
        if self._guide is not None:
            self.guide_end('用户')
        self._snap_anim()
        self.begin_select()
        self._sync_task_controls()

    def _coord_check(self):
        """用同一时刻的 Win32 和 Qt 光标位置核对缩放换算。"""
        # 低级钩子先收到移动目标，系统光标此时可能仍在移动前的位置。
        physical = mousehook.cursor_physical()
        q = QCursor.pos()
        if mousehook.cursor_physical() != physical:
            return
        self._coord_checked = True
        dpr = self._dpr or 1.0
        logic = (round(physical[0] / dpr), round(physical[1] / dpr))
        dx, dy = abs(logic[0] - q.x()), abs(logic[1] - q.y())
        if dx > self.COORD_TOL_PX or dy > self.COORD_TOL_PX:
            print(f"[指路] ★ 警告：Win32 与 Qt 的光标坐标换算有偏差。"
                  f"Win32 {physical} ÷ dpr({dpr:.6f}) = {logic}，"
                  f"QCursor.pos() = ({q.x()}, {q.y()})，差 ({dx}, {dy})")

    def _check_hook_alive(self):
        """钩子还活着吗？"""
        if not mousehook.is_installed():
            self._probe_base = None
            return

        # ---- 恢复检测：`seen()` 是**任何**鼠标事件（含别人的）都会加的数 ----
        # ★ 必须排在判死前面：它既是"钩子又出声了"的唯一信号，也是"连续"二字的闸门
        #   —— 中间只要来过一条事件，之前那串判死就不连续了。降级态靠它出来。
        seen_now = mousehook.seen()
        if seen_now != self._seen_prev:
            self._seen_prev = seen_now
            self._hook_dead_n = 0
            if self._hook_gave_up:
                self._hook_gave_up = False
                print("[指路] 鼠标钩子又收到事件了 —— 恢复判死检测与重装。")

        # ---- 降级态：不重装、不打自检注入、不打印，只等上面那段把状态翻回来 ----
        if self._hook_gave_up:
            return

        # ---- 有一发自检在等结果吗？这一步必须排在"光标在动就跳过"前面 ----
        if self._probe_base is not None:
            if mousehook.seen() > self._probe_base:
                self._probe_base = None      # 钩子响了两声 ⇒ 活着，刚才是误报
                self._hook_strikes = 0
            elif self._probe_wait >= self.HOOK_STRIKES:
                self._probe_base = None
                self._hook_strikes = 0
                self._hook_dead_n += 1
                if self._hook_dead_n >= self.HOOK_REINSTALL_MAX:
                    # ★ 到顶：重装治不了这个状态，再装只是空窗 + 刷屏。停下来。
                    #   措辞只讲**量到的事**，不给定性（成因今天没钉死）。
                    self._hook_gave_up = True
                    print(f"[指路] ★ 警告：鼠标钩子连续 {self._hook_dead_n} 次自检都"
                          "收不到回响 —— **停止重装**（这个状态下重装也治不好）。"
                          "当前环境下钩子收不到输入：球点不动，桌面不受影响。"
                          "等它自己恢复 —— 只要它重新收到任何事件，这里会自动恢复。")
                else:
                    print("[指路] ★ 警告：鼠标钩子已被系统摘掉（自检注入也收不到回响）"
                          "—— 重装一次。球刚才会点不动。")
                    mousehook.uninstall()
                    self._install_hook()
            else:
                self._probe_wait += 1
            return

        # ---- ★★ 2026-10-09（用户报「右键拉框拉不出来」的根因）：我们在**有意吞**
        #   移动的时候，下面这套判据的触发条件（光标静止 + `last_pt` 离得远）**恒真**
        #   —— 那正是"吞"这个动作本身造成的，不是钩子哑了的证据。
        #   旧代码在这里每 3 拍（8ms 一拍 ⇒ 24ms）就打一发 ±1px 自检注入；而注入被
        #   `mousehook` 放行（`not mine` 才进回调，`mousehook.py:238-241`）⇒ **系统真
        #   挪光标 1px** ⇒ `_tick` 那条兜底（判据逐字"钩子还在吞 ⇒ 光标不可能动"，
        #   :1396-1412）每 24ms 被骗一次、用冻结位把 `_sel_rect` 写塌。
        #   实测（`verify\z_select_drag_truth.py` F2 腿，读数 `out\z_select_drag_truth.json`）：
        #   吞住时连拍 5 拍 ⇒ 注入 +1 发、`_sel_rect` 从 None 变成 `[614,461,1,0]`
        #   ⇒ 拖动时框一闪一闪，**手一停再松手就读到塌值** ⇒ `_finish_sel` 判"误触"
        #   ⇒ 一个框都拉不出来（用户 10-09 的 1.7）。
        #   ★ 关掉它**不丢保护**：吞掉期钩子若真被摘掉，移动就不再被吞 ⇒ 光标自己
        #   会动 ⇒ 上面"光标在动，这一拍不判"那条本来就会早退；而球拖动期
        #   `_ball_bp` 非空时 `_hook_grab` 必为 "L"（:1180/:1199/:1203/:1207/:1214）
        #   ⇒ 无需另立条件。
        if self._hook_grab is not None or self._selecting:
            return

        now_pt = mousehook.cursor_physical()
        if now_pt != self._cursor_prev:
            self._cursor_prev = now_pt
            return                      # 光标在动，这一拍不判

        lp = mousehook.last_pt()
        if lp is None:
            return                      # 还没收到过任何事件（刚启动）
        if abs(lp[0] - now_pt[0]) <= 4 and abs(lp[1] - now_pt[1]) <= 4:
            self._hook_strikes = 0
            return

        self._hook_strikes += 1
        if self._hook_strikes >= self.HOOK_STRIKES:
            self._hook_strikes = 0
            self._probe_base = mousehook.inject_liveness_probe()
            self._probe_wait = 0

    def _tick(self):
        now = time.monotonic()
        if self._worker is not None:
            second = int(now-getattr(self,'_request_started_at',now))
            if second != getattr(self,'_loading_second',-1):
                self._loading_second = second
                self._dirty = True
        if now - getattr(self, '_last_target_check', 0) >= .25:
            self._last_target_check = now
            self._remember_target_window()
        # 夹住 dt：窗口被挂起（锁屏、切用户）再回来时不要一次跳一大步
        dt = min(now - self._last_tick, 0.1)
        self._last_tick = now

        pos = self.mapFromGlobal(QCursor.pos())

        # 用户点了关闭药丸。放在这里而不是钩子里：钩子跑在消息泵里，
        # Qt 的退出路径不该在里面走。
        if self._want_quit:
            self._want_quit = False
            self._pill_clicked()

        self._check_hook_alive()

        # 悬停态：球的胀大、按钮的淡入。**这不再影响穿透位** —— 位由 start()
        # 置一次、永不改写。这两个量现在纯粹是视觉。
        # ★ 2026-10-07（用户拍的「拖动期钉住 hover」）：拖动期间悬停程度钉在 1 ——
        #   球跟着光标走，但拖快时光标会短暂滑出球面，不钉住的话球会一边被拖一边缩，
        #   看上去像"拖着拖着变小了"。
        hot_ball = self._ball_hit(pos) or (self._ball_bp is not None
                                           and self._ball_bp["moved"])
        self._btn_target = 1.0 if (not self._selecting
                                   and self.hot_rect().contains(pos)) else 0.0

        if self._ball_step(dt, hot_ball):
            self._dirty = True

        # 按钮淡入淡出
        if abs(self._btn - self._btn_target) > 0.002:
            self._btn += (self._btn_target - self._btn) * 0.3
            self._dirty = True
        elif self._btn != self._btn_target:
            self._btn = self._btn_target
            self._dirty = True

        if pos != self._last_pos:
            self._last_pos = pos
            self.glass.mouse_pos = pos
            self._dirty = True

        # 拉框的实时更新**主路径在钩子里**（每次移动事件都更一次，跟手）。
        # 下面这条只当**真兜底**：钩子被摘了/哑了的时候，让框还能用 Qt 的光标位置
        # 慢速跟上（8ms 一拍），而不是整个卡死。
        # ★ 判据 = **光标真的动了**（`_sel_fb_last` 基线法）：拉框时钩子吞掉所有移动
        #   ⇒ 只要钩子还在管，光标**不可能动**；光标动了 = 这一发没被吞 = 钩子没在管
        #   ⇒ `QCursor.pos()` 是活的、可用。落框第一拍只记基线不写（那一拍光标还在
        #   按下点，写了就是 0 尺寸）。
        #   ★ 别拿 `seen()` 几拍不涨当判据：手停住是"没有移动事件"、不是"钩子哑了",
        #     那样框会在手停住的每一拍被这条写塌成 0 尺寸 —— 正是下面这条老毛病。
        # ★ 2026-10-06 修（用户拍的甲）：原来这里**无条件**更一次 ⇒ 每 8ms 用**冻结的**
        #   光标位把钩子刚写下的跟手坐标盖掉，框选一个框都拉不出来。
        if self._drag is not None:
            if self._sel_fb_last is None:
                self._sel_fb_last = pos
            elif pos != self._sel_fb_last:
                self._sel_fb_last = pos
                self._update_sel_rect(pos)
        else:
            self._sel_fb_last = None

        if self._step_anim(dt):
            self._dirty = True
        # 展开落定 ⇒ 箭头的淡出也结束了（它靠 u_shrink 淡出，见 `_set_arrow` 一节）：
        # 状态位跟着画面一起落回"没有"。放在这里而不是 `_step_anim` 里 —— 动画引擎
        # 不认箭头。判据里的 `_anim_dir == 0` 是必须的：动画在跑时 shrink 可能还没
        # 离开 0（缓动起步那一拍），那时箭头正该淡入，不是"没有"。
        if self._anim_dir == 0 and self.glass.shrink <= 0.001 and self.glass.arrow is not None:
            self._clear_arrow()
            self._dirty = True

        # 拖放悬停的**兜底复原**：`dragLeave` 未必到（用户半路松手、拖到别的窗上
        # 松手），不来就是一圈永远亮着的边。任何拖放事件都会刷新 `_drop_hot_at`，
        # 所以这条只在"事件真的停了"之后才生效（Demo 第 17 轮同款）。
        if self._drop_hot and now - self._drop_hot_at > self.DROP_HOT_TIMEOUT:
            self._drop_hot = False
            self._dirty = True

        # 被拒理由的寿命：挂 REFUSAL_HOLD_S 秒自己走，不必等下一次交互。
        if self._refusal and now - self._refusal_at > self.REFUSAL_HOLD_S:
            self._refusal = ""
            self._dirty = True

        # 收缩态要连续重绘（扫掠亮带在动），全屏态只在 _dirty 时重绘——
        # 否则软件一启动就在 60fps 空转整屏。相位按真实 dt 推进，
        # 所以节流只影响帧率、不影响转速，转一圈的时间是准的
        if self.glass.shrink > 0.001:
            self._phase = (self._phase + dt * self.TURNS_PER_SEC) % 1.0
            self.glass.phase = self._phase
            self._spin_acc += dt
            if self._spin_acc >= 1.0 / self.SPIN_FPS:
                self._spin_acc = 0.0
                self._dirty = True

        if self._dirty:
            self._dirty = False
            self.glass.button = self._btn
            self._push_ball()
            # 面板排版 / 输入框小窗和球共享同一份几何（`_ball_shape`），而这一支
            # 覆盖了所有会让那几何动起来的路径：展开动画（`_ball_step` 返回 moved）、
            # 拖动、磨砂升降 —— 三者都会置 `_dirty`。所以**只在这一处调**；别处再调
            # 一次只是白做 setGeometry 的脏检查（Demo 第 17 轮的结论，照搬）。
            # 放 `_push_ball` 之后：这一帧的球位已经定死，几何源不再变。
            self._sync_content()
            self._sync_task_controls()
            self.glass.update()

    # ---------- 悬浮球：状态推进 ----------

    def _push_ball(self):
        """把球的状态写进渲染控件。球的量全部由 overlay 持有，控件只读。"""
        bu = self._ball_uniform()
        if bu is None:
            self.glass.ball = None
            self.glass.ball_r = self.glass.ball_a = 0.0
            self.glass.ball_p = self.glass.ball_icon = self.glass.ball_panel = 0.0
            self.glass.frost = self._frost
            return
        rect, r, ba, bp, icon, panel, xp = bu
        self.glass.ball       = rect
        self.glass.ball_r     = r
        self.glass.ball_a     = ba
        self.glass.ball_p     = bp
        self.glass.ball_icon  = icon
        self.glass.ball_panel = panel
        self.glass.ball_x     = xp
        self.glass.frost      = self._frost

    # ---------- 面板排版与真输入框（合仓 P3）----------
    # 三件事共用一条几何链：`_ball_shape()` → content 的 setGeometry / input_box
    # 的全局矩形。谁都不许自己再算一遍那一份几何 —— 本文件 `_ball_close_center`
    # 已经因为"两处各算一遍"吃过一次亏。

    def _sync_content(self):
        """把面板排版子控件摆到面板矩形上，显形程度跟着磨砂走。"""
        # 空态引导（"你可以这样开始" + 四颗胶囊）的显形程度：**输入框里一有字就往 0
        # 走**。判据取自输入框本身，不看 `_dh` —— dh 是缓动的，而且它到上限后会停住，
        # 那时框里还在打字。这一段放在 `_frost` 门控**外面**：面板收起时输入框的
        # 文本还在，重新打开时引导不该又冒出来一次。
        self._chips_target = 0.0 if (self.input_box.toPlainText() or getattr(self, '_task_goal', '')) else 1.0
        self.content.set_chips(self._chips)
        self.content.set_task_actions({} if getattr(self, '_panel_tab', 'chat') == 'steps' else self._task_actions_state())
        self.content.set_task_controls(self._task_control_state())
        self._sync_inline_actions()

        if self._frost > 0.001 and self.isVisible():
            x, y, w, h, _ = self._ball_shape()
            # 取整到整数逻辑像素。玻璃的弧是浮点的，子控件的位置只能是整数。
            # 取整还能顺带当脏检查用：展开那 200 毫秒里 w/h 每帧都在变，但磨砂
            # 那 180 毫秒里几何已经静止，geometry() 一比就跳过，不做无用的 setGeometry。
            origin = self.mapToGlobal(QPoint(int(round(x)), int(round(y))))
            r = QRect(origin.x(), origin.y(), int(round(w)), int(round(h)))
            if r != self.content.geometry():
                self.content.setGeometry(r)
            if not self.content.isVisible():
                self.content.show()
                # 只在第一次显形时抬一次。glass 自己永远不会被 raise，所以抬上去
                # 之后顺序就不会再变，不必每帧抬（每帧抬是白白的重排）。
                self.content.raise_()
            self.content.set_opacity(self._frost)
            # 输入区从内容区抢走了多少 —— 面板排版按它算槽顶和内容区底边。
            # 放在这一支里：面板没显形时排版控件根本不该被推。
            self.content.set_dh(self._dh)
            # 附件预览条。P3a 起走真实绘制路径；P3b 笔 1 起 `_att_scroll` 会动
            # （条带横向拖动），笔 2 起 `_drop_hot`（拖放悬停）与 `_refusal`
            # （被拒理由，W3-8）也由拖放通道驱动着。
            self.content.set_att(self._att_items(), self._att_scroll,
                                 self._drop_hot, self._refusal)
        elif self.content.isVisible():
            self.content.hide()

        # 同步子编辑器；兼容拖放窗始终隐藏。
        self._sync_drop_sink()
        self._sync_input_box()

    def _input_box_rect(self) -> QRect:
        """输入框小窗该待的**全局**矩形。

        几何 = 面板全局左上角 + 面板局部的那一行。两个来源都不在这儿算：
          · 面板左上角来自 `_ball_shape()`（画和命中判定都走它）
          · 那一行的局部矩形来自 `panel_content.input_text_rect()`（它的正本）
        本文件**一次都不重算**这两样 —— 算两遍就是漂移，漂移的表现是
        "输入的字和玻璃的框错开半行"，只在某些缩放比下露出来。
        """
        x, y, _, h, _ = self._ball_shape()
        tl = self.mapToGlobal(QPoint(int(round(x)), int(round(y))))
        # 面板局部那个矩形要两个参数：
        #   h  = 面板**此刻**的高度（**照传，不要写死 PANEL_H_PX**）—— 收起动画那
        #        110 毫秒里面板正在缩，可编辑区的底边是底锚的，写死会让小窗停在
        #        原地、被正在变小的面板从下面裁掉。
        #   dh = 输入区从内容区抢走多少 —— 它让顶边往上走。
        #        不传就退化成基准的 28，表现是"字打多了、框还停在原地"。
        r = input_text_rect(h, self._dh)
        return QRect(tl.x() + int(round(r.x())), tl.y() + int(round(r.y())),
                     int(round(r.width())), int(round(r.height())))

    def _sync_input_box(self):
        """把真输入框小窗摆到它该在的地方，并管它的显隐。

        门控和 content **同一个** `_frost`（**再串一道"覆盖层可见"**，见 `_sync_content`）：
        磨砂浮出来它才浮出来。
        两者分开判的话会出"框已经看得见了但字还没出来"这种中间帧。

        ★ 收起时**必须** hide() 而不是留着 —— 它是一个顶层窗口，留着会在屏幕上
          孤零零挂着一行字，而它背后的面板已经缩回球了。
        """
        if self._frost > 0.001 and self.isVisible():
            # 内容子控件此刻正画着占位文字，真框要上来了，得让它让位（否则重影）
            self.content.set_live_input(True)
            # 拉模型：面板每帧问一次"你该多高"，控件内部只在文本/宽度真变了时才重算。
            # 这样只有一个代码路径，而且**面板收起再打开时高度当场就是对的**
            # （不会先长成一行、再跳高）。缓动和夹取在 `_ball_step` 里。
            self._dh_target = self.input_box.desired_dh()
            r = input_text_rect(self.content.height(), self._dh).toAlignedRect()
            if r != self.input_box.geometry():
                self.input_box.setGeometry(r)
            if not self.input_box.isVisible():
                self.input_box.show()
                # show() 出来的新顶层窗会顶到置顶带最上面 —— 那正好是我们要的
                # （它得压在覆盖层上面）。但覆盖层的 `_keep_top` 每秒会把它压回去，
                # 所以 `_keep_top` 里也要摆它一次，见那里。
                self.input_box.raise_()
        else:
            self.content.set_live_input(False)
            if self.input_box.isVisible():
                self.input_box.hide()

    def _focus_input_at(self, global_point):
        """仅响应用户在输入容器内的点击，修复独立窗口遮挡和焦点丢失。"""
        if (self._frost <= .001 or not self.isVisible()
                or getattr(self, '_closing', False) or self._selecting):
            return
        self._sync_input_box()
        self.input_box.focus_for_typing(global_point)

    def _sync_drop_sink(self):
        """保持旧拖放窗口隐藏，清理收起后的悬停状态。"""
        # 原生面板和输入控件已直接接收拖放，兼容对象不再显示成独立窗口。
        if self.dropsink.isVisible():
            self.dropsink.hide()
        if self._frost <= .001 and (self._drop_hot or self._refusal):
            self._drop_hot = False
            self._refusal = ''
            self._dirty = True

    def _dh_max(self) -> float:
        """输入区最多能从内容区抢走多少（逻辑像素）。`_ball_step` 每帧拿它夹 `_dh`。

        面板高度恒定（PANEL_H_PX），所以这个上限和球在屏幕哪儿**无关** —— 从内容区
        的最低高度倒推，正本在 `panel_content.dh_max()`；附件条占走的那一块也在它
        里面扣（同一个 `body_y1`，不另算）。
        """
        return pc_dh_max(self._att_n(), actions=bool(self._task_actions_state()),
                         h=min(self.PANEL_H_PX, self.glass.height()))

    def _att_n(self) -> int:
        """此刻挂着的附件数。

        ★ 排版、命中、`dh` 上限三处**都从这一个函数取**，谁都不许自己去问
          `self._atts` 一次 —— 三处各问一次就是三个可能不一致的答案，而不一致的
          表现是"内容区底边和预览条对不上"，只在某些附件数下才露出来。
        """
        return len(self._atts) + int(getattr(self, '_draft_region', None) is not None)

    def _att_items(self):
        """给排版用的 [(原始路径, 是不是图片), …]。顺序＝画出来的顺序。

        `is_image` **在这里**判一次就随行带走，不让排版再按后缀判第二遍 ——
        两处各判一次就会有两套答案（比如将来 IMAGE_EXTS 改了而只改了一处）。
        """
        region = getattr(self, '_draft_region', None)
        label = getattr(self, '_draft_region_label', '框选画面')
        return ([(label, region)] if region is not None else []) + [(p, AT.is_image(p)) for p in self._atts.paths()]

    # ---------- 附件预览条：交互（合仓 P3b 笔 1）----------
    # 模型（`AT.Attachments`）与几何（`panel.content` 的 `att_*`）都不在这里 ——
    # 这一节只做**三件黏合的事**：把钩子报的坐标翻译成命中、把拖动译成偏移、
    # 把删除落进模型。逐条照 Demo 第 19 轮（`glass_engine.py` 的 `_att_*` 一族）。
    #
    #   ① 门用 `self._frost > 0.001` 而不是 Demo 的 `self._ball_v < 0.5`：
    #      Pro 的"面板开着"就是这一道门（与输入框豁免、滚轮分支、`_sync_content` 同一道）。
    #   ② 条带命中用 `att_band_rect`（整块面板宽，含左右各 16px 内边距）——
    #      Demo 用的就是它；计划 §10.2 写的 `att_view_rect` 是笔误，见计划页同日留痕。

    def _att_local(self, pos) -> QPointF:
        """覆盖层局部点 → **面板局部**坐标（排版的坐标系）。"""
        x, y, _w, _h, _ = self._ball_shape()
        return QPointF(pos.x() - x, pos.y() - y)

    def _att_del_hit(self, pos) -> int:
        """这一按是不是落在某个 chip 的**删除叉**里。是就返回那个 chip 的下标，否则 -1。

        ⚠️ 只在面板真的显形时判（`_frost`）—— 收起动画末尾那一两帧里 chip 的矩形
          还在（几何从 `_ball_shape()` 推得出来），但用户根本看不见它。
        ⚠️ 先问 `att_view_rect` 再问 chip：只认**落在可视区里**的 chip，否则会在
          空白处"删掉一个滚出去、看不见的"（正本注释见 `content.att_hit_index`）。
        """
        if self._frost <= 0.001 or self._att_n() <= 0:
            return -1
        lp = self._att_local(pos)
        h = self._ball_shape()[3]
        v = att_view_rect(self._dh, self._att_n(), h)
        if v.isEmpty() or not v.contains(lp):
            return -1                       # 落在条外面 / 落在被裁掉的那一段上
        for i in range(self._att_n()):
            if att_del_rect(i, self._dh, self._att_n(), self._att_scroll, h).contains(lp):
                return i
        return -1

    def _att_band_hit(self, pos) -> bool:
        """这一按落在预览条这一格里吗（含 chip 之间的空隙）。"""
        if self._frost <= 0.001 or self._att_n() <= 0:
            return False
        return att_band_rect(self._dh, self._att_n(), self._ball_shape()[3]).contains(self._att_local(pos))

    def _att_scroll_max(self) -> float:
        return att_max_scroll(self._dh, self._att_n(), self._ball_shape()[3])

    def _att_grab(self, pos):
        """预览条上按下：进入**横向**滚动拖动。面板一动不动，内容区也不动。"""
        self._att_bp = {"p0": pos, "last": pos, "moved": False}
        self._dirty = True

    def _att_move(self, pos):
        """横向拖动。写法照抄 `_ball_move`：slop 只用来判"这算不算拖动"，
        不用来扣像素 —— 起算点回到按下那一刻，手指和卡片之间不欠账。"""
        bp = self._att_bp
        if bp is None:
            return
        if not bp["moved"] and (pos - bp["p0"]).manhattanLength() >= self.DRAG_SLOP_PX:
            bp["moved"] = True
            bp["last"] = bp["p0"]
        if not bp["moved"]:
            return
        dx = pos.x() - bp["last"].x()
        bp["last"] = pos
        if not dx:
            return
        # 往右拖（dx>0）＝ 想看**左边**被挡住的那几个 ⇒ 偏移变小。
        self._att_scroll = min(self._att_scroll_max(),
                               max(0.0, self._att_scroll - dx))
        self._dirty = True

    def _att_release(self):
        self._att_bp = None
        self._dirty = True

    def _att_remove(self, i):
        """删掉第 i 个附件。

        ★ 删完要把横向偏移**夹回去**：删掉最后一个之后总宽变短，原来那个偏移
          可能已经越界，不夹的话条会空出一段（卡片都滑到左边贴着了，右边一片空白）。
        """
        if not (0 <= i < self._att_n()):
            return
        region = getattr(self, '_draft_region', None)
        if region is not None and i == 0:
            self._draft_region = None
        else:
            self._atts.remove(self._atts.paths()[i - int(region is not None)])
        self._att_scroll = min(self._att_scroll_max(), max(0.0, self._att_scroll))
        self._dirty = True

    # ---------- 接 AI：点球 → 提问 → 截图 → 模型 → 框（S3/S4，2026-10-08）----------
    #
    #    从整块屏幕周围收缩到框选区域的动画。demo 做的一样。」
    #    ⇒ AI 答到目标时**进 `guide_*` 状态机**（`shrink_to` 到「那个框」），按
    #    PRD §6.3「屏幕向该区域收缩」接线。本节原来记的是**相反**的决定（静态
    #    `glass.sel` 高亮、刻意不进引导态）；改判之后那两条理由逐条交代清楚 ——
    #    不是"偏好变了"，是它们各自被**读实/改判**了：
    #      · 理由①「`shrink_to` 会把**整块玻璃**收缩 ⇒ 面板底就没了 ⇒ 与'回答文字
    #        上屏'互斥」—— **读码推翻**：着色器里球/面板是**独立图元**（背板、玻璃
    #        斜边、颗粒全画在 `dq` 上，`u_ball_*`/`u_frost` 门控，`shaders.py:584-748`），
    #        而 `u_frame`/`u_shrink` 只驱动**框环**那一支（rim/bands/whirl，
    #        `shaders.py:368-536`、:614-700）；面板子控件（回答文字）按
    #        `_ball_shape()`（球心）定位（`_sync_content`），与 `glass.frame` 无关。
    #        ⇒ 收缩后框环飞到目标，**面板与文字原地不动**。终审不是这段注释，是
    #        一张合成屏 PNG 的人眼核（笔 2 判据）。残留观感照实记：面板画在框环
    #        **之后** ⇒ 目标正好在面板下方时，环会被面板压住一段（进人工对照⑥）。
    #      · 理由②「`toggle_select` 见到 `_guide` 非 None 就 `guide_end` ⇒ 用户
    #        随便按一下就**静默**结束引导，没法接着追问」—— **改判**：那一步正是
    #        记成了缺陷）；而"能接着追问"另有来源：`_sync_input_box` 的门控
    #        **只看 `_frost` 与覆盖层可见**，与 `_guide` 无关 ⇒ 收缩态下输入框照常
    #        能点、能打字，追问走 `_input_submit` 第④步（结束旧引导 + 落定）。
    #      就是 `shrink_to(一个 rect)`，用户重新拉框走的是**同一个操作**（见
    #      `guide_element` 上方那段）。
    #    ★ 不再写 `glass.sel`（AI 这条路径）：框环**内侧那条玻璃线本就落在选区
    #      边界上**（`target_frame`/`shaders.py:868` 把选区向外扩 `INNER_MM`，
    #      环半宽 0.86mm ⇒ 内沿 ≈ 选区边界、压线 ~3px），再设 sel = 同一条边
    #      描两遍（双描边 1-2px）。`u_sel` 留给用户拉框那条路。
    #    ★ 开销量级：收缩态=持续 60fps 自旋（`_tick` 末段），这是引导态既有行为。

    def _logical_rect_to_local(self, r):
        """主屏**逻辑像素**矩形 → **窗口局部**逻辑像素。

        ★ 中间那一步 `mapFromGlobal` 不能省：`--windowed` 下窗口在 (160,120) 而不是
          屏幕原点，不过这一步整块会偏掉 (160,120) —— 全屏态下它逐位等于原值，
          所以这个错只会在调窗口模式时露出来，正是最难查的那类。
        ★ 这一处换算是**两个消费者共用**的（`_logical_rect_to_p` 与
          `_on_pipeline_ok` 的 `guide_element`）—— 各写一份就是两份漂移。
        """
        x, y, w, h = (float(v) for v in r)
        tl = self.mapFromGlobal(QPoint(int(round(x)), int(round(y))))
        return (tl.x(), tl.y(), w, h)

    def _logical_rect_to_p(self, r):
        """主屏**逻辑像素**矩形 → p 空间（= `_logical_rect_to_local` + `_p_rect`）。"""
        return self._p_rect(*self._logical_rect_to_local(r))

    def _blank_for_shot(self):
        """把覆盖层整体清空 —— 截图要拍的是**桌面本身**，不是我们自己。

        计划 :584 的原话：截图时覆盖层还在屏幕上 ⇒ 先清空 → 强制重绘 → 等约 60ms
        让 DWM 合成稳定 → 再采集。

        ★★ **绝不许窗口级 `hide()`/`show()`**：`verify/v1_transparency.py:20-21` 记着
           实测教训 —— 六次显隐把 Windows 开始菜单激了出来，它给整屏加了一层变暗，
           基准当场作废。所以这里只动 uniform 与三个子控件的可见性。
        ★ 为什么 `_poll.stop()` 是必须的：8ms 心跳每帧把 ball/frost/mouse_pos 写回
           去，不停就等于没清。
        ★ 为什么清 `mouse_pos` 要挪到屏外：全屏态着色器里
           `local = mix(localCursor, …, u_shrink)`（`shaders.py:432`），而
           `localCursor` 由 `u_mouse` 的 proximity 驱动（:378）⇒ **没有全局 alpha
           开关**，把鼠标移到屏外是唯一能让整层归零的办法（v1 的 `set_empty()` 同招）。
        """
        menu = getattr(self, '_scope_menu', None)
        if menu is not None:
            menu.close()
        self._clear_inline_answer()
        controls = getattr(self, '_task_controls', None)
        if controls is not None:
            controls.hide()
        if self._shot_saved is not None:
            return                                  # 已经在清屏态，别把现场覆盖掉
        # ★ 2026-10-08：清场能力有边界 —— 上面的 `mouse_pos` 挪屏外**只对全屏态
        #   有效**（收缩态那个旋涡量不归零，见 `_snap_anim` 的说明）。到这里还带着
        #   收缩 ⇒ 框环会被**拍进截图**、静默污染下一问。`_input_submit` 第④步本来
        #   会先落定；这条是防线，响了就是那条路断了 —— 绝不静默。
        if self.glass.shrink > 0.001 or self._anim_dir != 0:
            print("  [指路] ★ 警告：清屏时收缩态没落定 —— 框环会被拍进这一张截图"
                  f"（shrink={self.glass.shrink:.3f}, anim_dir={self._anim_dir}）")
        self._poll.stop()
        gl = self.glass
        screen = getattr(self, '_screen_interactions', None)
        reference_visible = bool(screen and screen.reference_card.isVisible())
        if reference_visible:
            screen.reference_card.hide()
        self._shot_saved = {
            "sel":       gl.sel,
            "button":    gl.button,
            "mouse_pos": gl.mouse_pos,
            # 记录隐藏面板前的编辑焦点，截图恢复后按原状态归还。
            "focus":     self.input_box.hasFocus(),
            "screen_reference": reference_visible,
        }
        gl.mouse_pos = QPoint(-10000, -10000)
        gl.button    = 0.0
        gl.ball      = None
        gl.ball_r = gl.ball_a = gl.ball_p = gl.ball_icon = gl.ball_panel = 0.0
        gl.frost     = 0.0
        gl.sel       = None
        # 三个子控件（排版层 / 真输入框 / 拖放接收窗）一起退场 —— 它们与磨砂同一道
        # 门，但 `_poll` 停了就没人再推那道门，得手动关。
        self.content.hide()
        self.input_box.hide()
        self.dropsink.hide()
        gl.repaint()                                # 同步画完这一帧，不等下一次事件循环

    def _restore_after_shot(self):
        """截图落袋 ⇒ 把覆盖层原样请回来。"""
        sv = self._shot_saved
        if sv is None:
            return
        self._shot_saved = None
        gl = self.glass
        gl.sel    = sv["sel"]
        gl.button = sv["button"]
        # ★ 必须把 `mouse_pos` 写回**真光标位**：`_tick` 只在"光标动了"那一支才写它
        #   （`pos != self._last_pos`）⇒ 写回屏外的话，用户只要不动鼠标就**永远**不
        #   恢复，整层保持全透明。这是清屏这一步唯一一个会留下长期故障的坑。
        now_pos = QCursor.pos()
        gl.mouse_pos = now_pos
        self._last_pos = now_pos
        if sv["focus"] and self.input_box.isVisible():
            self.input_box.setFocus()
        self._poll.start()
        self._dirty = True                          # 下一拍把 ball/frost/子控件推回去
        # 独立原生面板不能依赖下一次 GL 重绘才恢复；成功、失败与取消均走此出口。
        self._sync_content()
        screen = getattr(self, '_screen_interactions', None)
        if sv.get('screen_reference') and screen is not None and screen.reference is not None and self.isVisible():
            screen.reference_card.show()
        if sv['focus'] and self.input_box.isVisible():
            self.input_box.setFocus()

    def _on_shot_done(self):
        """worker 说：图已经拍好了。⇒ 请回覆盖层，面板切「正在找」。"""
        self._capture_finished = True
        self._restore_after_shot()
        if getattr(self, '_task_paused', False):
            return
        # ★ 顺序是硬的：先 `set_state`（换内容）再置脏。`_sync_content`（`_tick` 的
        #   `_dirty` 支里唯一那处调用）**从不**调 `set_state`，它只管摆几何。
        GlassOverlay._refresh_panel_body(self)
        self._dirty = True

    def _push_ai_reply(self, answer, *, ok=True, operation_request='', operation_reply=False):
        """把"问 + 答"推进对话历史并让面板显示出来。成功与失败共用这一条。"""
        worker = getattr(self, '_worker', None)
        request_style = CHAT_OPERATION if operation_request or getattr(worker, 'chat_operation', False) else None
        reply_style = 'fail' if not ok else CHAT_OPERATION if operation_reply else None
        self._ai_thread.append(('user', operation_request or self._ai_goal, request_style))
        self._ai_thread.append(('ai', answer, reply_style))
        GlassOverlay._refresh_panel_body(self, waiting=False)
        self._dirty = True

    def _append_step_chat(self, role, text, *, compact=True):
        self._ai_thread.append((role, text, CHAT_OPERATION if compact else None))
        self._refresh_panel_body(waiting=False)
        self._dirty = True

    def _remember_target_window(self):
        # 只记窗口身份，不读图；产品窗口获得焦点时保留先前的外部窗口。
        if getattr(self, '_capture_scope', 'window') in ('primary', 'text'):
            return
        from .window_target import foreground_target
        try:
            target = foreground_target()
        except (ValueError, OSError):
            return
        previous_target = getattr(self, '_target_window', None)
        if target is not None:
            self._target_window = target
            context = getattr(self, '_follow_window_snapshot', None)
            if context and target.pid == context['pid']:
                from .window_target import target_rect, follow_context_valid
                try:
                    root = context.get('root_hwnd')
                    related = (target.root_hwnd == root if root and target.root_hwnd else
                               (target.hwnd == context['hwnd'] or follow_context_valid(context)))
                    if related:
                        self._follow_window_snapshot = dict(context, hwnd=target.hwnd,pid=target.pid,
                                                            rect=list(target_rect(target)))
                except (ValueError,OSError):
                    pass
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active:
            if mode.location_snapshot and self._guide is not None:
                from .window_target import snapshot_valid
                if not snapshot_valid(mode.location_snapshot):
                    self._end_step_marker()
                    mode.present('窗口或菜单已经变化，可以再次点「指出来」。')
            return
        snapshot = getattr(self, '_answer_window_snapshot', None)
        reply = getattr(self, '_task_reply', None) or {}
        position = reply.get('control_position')
        if position:
            state = position.state()
            if state != 'visible':
                GlassOverlay._forget_control_position(self, covered=state == 'covered')
        elif snapshot and getattr(self, '_guide', None) is not None:
            from .window_target import snapshot_valid
            if not snapshot_valid(snapshot, check_popups=False):
                GlassOverlay._invalidate_window_guide(self)
        elif target and previous_target and (target.pid, target.root_hwnd) != (
                previous_target.pid, previous_target.root_hwnd):
            from .control_evidence import CheckboxCheck, SearchCheck
            origin = reply.get('entry_origin')
            if (isinstance(origin, (CheckboxCheck, SearchCheck)) and target.hwnd == origin.snapshot['hwnd']
                    and target.pid == origin.snapshot['pid'] and GlassOverlay._can_observe_task(self)):
                check = origin.dialog if isinstance(origin, CheckboxCheck) else origin
                if check:
                    GlassOverlay._queue_auto_observe(self, check.snapshot, control_check=check)
        if getattr(self, '_search_watch', None) or GlassOverlay._search_binding(self):
            GlassOverlay._sync_search_watch(self)

    def _invalidate_window_guide(self):
        snapshot = getattr(self, '_answer_window_snapshot', None)
        if snapshot:
            self._follow_window_snapshot = dict(snapshot)
        self._answer_window_snapshot = None
        self._guidance_stale = True
        self._clear_inline_answer()
        self._clear_arrow()
        self.guide_end('目标窗口变化')
        self._dirty = True
        if getattr(self, '_page_plan', None) and not getattr(self, '_task_paused', False):
            items, index = self._page_plan
            current = items[index]
            if current.get('action_gesture') == 'confirm':
                self._show_unlocated_answer(current.get('say') or current.get('current_action'),
                                           current.get('label') or '当前操作')
            else:
                previous = current.get('say') or current.get('current_action') or ''
                if GlassOverlay._has_known_following(self):
                    hint = '做完这一步，点「下一步」继续。'
                elif getattr(self, '_follow_mode', 'auto') == 'auto':
                    hint = '保持新菜单或页面展开，操作边界会自动继续；也可按 Ctrl+Shift+Enter 查看。'
                else:
                    hint = ('保持菜单展开，按 Ctrl+Shift+Enter 查看下一步。'
                            if getattr(self, '_next_hotkey_available', False) else
                            '点“下一步”查看后续操作；若菜单收起，可重新打开。')
                self._show_unlocated_answer('刚才的操作：\n' + previous + '\n\n' + hint,
                                           '等待继续')
        self._sync_task_controls()

    def _set_capture_scope(self, scope):
        if self._worker is None and scope in ('window', 'screen', 'selection', 'text'):
            if scope in ('window', 'screen'):
                self._screen_scope = scope
                self._capture_selection = None
            if scope == self._capture_scope:
                return
            self._help_cache = self._pending_help = None
            self._display_reply = None
            self._page_plan = None
            self._follow_window_snapshot = None
            self._follow_version = getattr(self, '_follow_version', 0) + 1
            runtime = getattr(self, '_delegate', None)
            if runtime is not None and runtime.active:
                runtime.pause('观察范围已调整，代办保持暂停。')
            if scope == 'selection' and not self._capture_selection:
                self._begin_region_select()
                return
            if getattr(self, '_task_goal', ''):
                if scope == 'text' and self._capture_scope != 'text':
                    self._task_capture_scope = self._capture_scope
                elif scope != 'text':
                    self._task_capture_scope = scope
            self._capture_scope = scope
            self._guidance_stale = False
            self._answer_window_snapshot = None
            self._remember_target_window()
            self._clear_inline_answer()
            self._clear_arrow()
            self.guide_end('用户')
            self._sync_task_controls()

    def _choose_screen_scope(self, scope):
        if not self._task_control_state()['scope_enabled']:
            return
        if self._capture_scope == 'text':
            self._screen_scope = scope
            self._sync_task_controls()
        else:
            self._set_capture_scope(scope)

    def _task_actions_state(self):
        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active:
            return {}
        if not getattr(self, '_task_goal', ''):
            return {}
        enabled = (self.isVisible() and not getattr(self, '_task_paused', False)
                   and not getattr(self, '_selecting', False)
                   and not getattr(self, '_closing', False))
        enabled = enabled and getattr(getattr(self, '_voice', None), 'state', 'idle') == 'idle'
        worker = getattr(self, '_worker', None)
        checking_control = getattr(worker, 'control_check', None)
        actions = (('finish', 'refresh') if getattr(self, '_awaiting_completion', False)
                   else feedback_actions(getattr(self, '_display_reply', getattr(self, '_task_reply', None))))
        plan = getattr(self, '_page_plan', None)
        if plan and not getattr(self, '_aside_active', False):
            actions = (('back',) if plan[1] else ()) + ('next', 'refresh', 'missing')
        elif getattr(self, '_guidance_stale', False) and not getattr(self, '_aside_active', False):
            actions = ('next', 'refresh')
        mode = getattr(self, '_follow_mode', 'auto')
        reply = getattr(self, '_display_reply', None) or {}
        if not getattr(self, '_aside_active', False) and not getattr(self, '_awaiting_completion', False):
            if mode == 'off':
                actions = ('refresh',)
                if plan:
                    pages, index = plan
                    actions = (('back',) if index else ()) + (
                        ('next',) if index + 1 < len(pages) else ()) + actions
            can_locate = (getattr(self, '_capture_scope', None) != 'text'
                          and reply.get('capture_scope') not in ('text', 'materials')
                          and (reply.get('current_action') or reply.get('rect_logical')))
            if can_locate:
                actions = (*actions, 'locate')
        local = ()
        if checking_control and plan:
            local = (('back',) if plan[1] else ()) + (('next',) if GlassOverlay._has_known_following(self) else ())
        result = {action: enabled and (worker is None or action in local)
                  for action in actions if action != 'follow'}
        if (mode == 'auto' and getattr(self, '_capture_scope', None) == 'window'
                and not getattr(self, '_aside_active', False) and not getattr(self, '_awaiting_completion', False)):
            result['missing'] = (enabled and worker is None) or bool(
                getattr(worker, 'follow_request', False) and not checking_control and self.isVisible()
                and task_phase(self) == 'thinking' and not getattr(self, '_pending_help', None))
        return result

    def _task_control_state(self):
        busy = getattr(self, '_worker', None) is not None
        paused = getattr(self, '_task_paused', False)
        pending = getattr(self, '_resume_pending', False)
        selecting = getattr(self, '_selecting', False)
        closing = getattr(self, '_closing', False)
        stopping = getattr(self, '_task_stopping', False)
        voice_state = getattr(getattr(self, '_voice', None), 'state', 'idle')
        voice_busy = voice_state != 'idle'
        goal = bool(getattr(self, '_task_goal', '') or getattr(self, '_ai_goal', ''))
        completed = getattr(self, '_task_completed', False)
        phase = task_phase(self)
        if phase == 'voice':
            status = '正在录音' if voice_state == 'recording' else '正在转写'
        elif phase in ('stopping', 'closing'):
            status = '正在停止'
        elif phase == 'paused':
            status = '等待请求结束' if pending else '已暂停'
        elif phase == 'selecting':
            status = '正在框选'
        elif phase == 'thinking':
            seconds = max(0,int(time.monotonic()-getattr(self,'_request_started_at',time.monotonic())))
            status = ('正在回答' if (getattr(self,'_capture_scope',None) == 'text'
                                     or getattr(self._worker, 'capture_scope', None) == 'materials') else
                      ('正在判断下一步' if getattr(self,'_capture_finished',False) else '正在获取画面'))
            if getattr(self._worker, 'location_action', ''):
                status = '正在找这一步的位置'
            check = getattr(self._worker, 'control_check', None)
            if check:
                status = check.status
            if seconds:
                status += f' · {seconds}秒'
            if getattr(self, '_dirty_frame_worker', None) is getattr(self, '_worker', None):
                status = '画面已变化，等待本轮结束后重新判断'
            if getattr(self, '_pending_help', None):
                status = '已收到求助，正在核对当前画面'
        elif phase == 'complete':
            status = '任务已完成'
        elif phase == 'confirm':
            status = '请确认已完成'
        elif phase == 'stale':
            status = '需重新查看'
        else:
            if goal:
                reply = getattr(self, '_display_reply', getattr(self, '_task_reply', None))
                status = '由你操作' if reply and feedback_actions(reply) != ('refresh',) else '可继续问'
            else:
                status = '未观察'
        result = {'scope': getattr(self, '_capture_scope', 'window'), 'status': status,
                'screen_scope': getattr(self, '_screen_scope', 'window'),
                'scope_enabled': not (busy or selecting or closing or voice_busy),
                'voice_state': voice_state, 'voice_message': getattr(self, '_voice_message', ''),
                'records_message': getattr(self, '_records_message', ''),
                'voice_enabled': not (busy or selecting or closing or stopping or voice_state == 'transcribing'),
                'pause_enabled': ((goal and not completed) or busy or voice_busy) and not (selecting or closing or stopping),
                'end_enabled': ((goal and not completed) or busy or voice_busy) and not (closing or stopping),
                'return_enabled': bool(getattr(self, '_previous_tasks', []) or getattr(self, '_aside_active', False)) and not (busy or selecting or closing or voice_busy),
                'pause_label': '暂停' if voice_busy else ('取消' if pending else ('继续' if paused else '暂停'))}
        result['delegate_enabled'] = goal and not (busy or selecting or closing or voice_busy or completed)
        result['mode_enabled'] = not (selecting or closing or voice_busy or stopping)
        result['task_title'] = getattr(self, '_task_goal', '') or getattr(self, '_ai_goal', '')
        result['mode_label'] = {'off': '普通模式', 'manual': '手动推进', 'auto': '任务跟进'}[
            getattr(self, '_follow_mode', 'auto')]
        runtime = getattr(self, '_delegate', None)
        worker = getattr(self, '_worker', None)
        follow_worker = getattr(worker, 'follow_request', False) and not getattr(worker, 'control_position_requested', False)
        has_window_task = bool(
            getattr(self, '_task_goal', '') and result['scope'] == 'window'
            and getattr(self, '_follow_window_snapshot', None) and not completed
            and not getattr(self, '_awaiting_completion', False)
            and not getattr(self, '_aside_active', False))
        following = getattr(self, '_follow_mode', 'off') == 'auto'
        result['follow_active'] = following
        result['follow_enabled'] = bool(
            (following or (has_window_task and not paused))
            and not (selecting or closing or stopping or voice_busy or getattr(runtime, 'active', False))
            and (not busy or (following and follow_worker)))
        result['follow_hint'] = (
            '点击关闭自动跟进' if following else
            '在任务窗口操作后，指路会按需核对进度' if result['follow_enabled'] else
            '请先在「当前窗口」开始或继续一项操作任务')
        if runtime is not None and runtime.active:
            result['mode_label'] = '由 AI 代办'
            waiting = runtime.flow.state == 'paused'
            result.update(status='代办已暂停' if waiting else 'AI在代办',
                          pause_enabled=True,end_enabled=True,pause_label='继续代办' if waiting else '暂停代办',
                          scope_enabled=waiting and not busy and not voice_busy,
                          voice_enabled=waiting and result['voice_enabled'])
            if runtime._resume_requested:
                result.update(status='等待当前回答',pause_label='取消继续')
            if voice_busy:
                result.update(status='正在录音' if voice_state=='recording' else '正在转写',pause_label='停止语音')
        result['phase'] = phase
        result['compact_status'] = result['status']
        suffix = {'paused': '停止观察', 'stopping': '不再观察', 'complete': '停止观察',
                  'confirm': '等待你确认', 'stale': '请重新查看'}
        if phase in suffix:
            result['compact_status'] += ' · ' + suffix[phase]
        return result

    def _task_control_hit(self, point):
        if self._frost <= .001 or not self.isVisible():
            return None
        x, y, _, h, _ = self._ball_shape()
        local = QPointF(point.x() - x, point.y() - y)
        scroll = getattr(getattr(self, 'content', None), '_scroll_px', 0.0)
        action = task_control_at(local, h, scroll)
        if action == 'cancel_voice' and self._task_control_state()['voice_state'] == 'idle':
            return None
        if action and action.startswith('starter'):
            if (getattr(self, '_ai_thread', []) or getattr(self, '_panel_tab', 'chat') != 'chat'
                    or getattr(self, '_worker', None) is not None or getattr(self, '_chips', 0) < .99):
                return None
            from .panel.content import body_y0, body_y1
            if not body_y0(h) <= local.y() <= body_y1(getattr(self, '_dh', 0), h=h):
                return None
        return action

    def _task_control_action(self, action):
        if action in ('chat', 'steps'):
            self._panel_tab = action
            GlassOverlay._refresh_panel_body(self)
            self._dirty = True
            return
        state = self._task_control_state()
        if action == 'delegate' and state.get('mode_enabled', state['delegate_enabled']):
            runtime = getattr(self, '_delegate', None)
            if getattr(runtime, 'active', False):
                self._show_delegate_menu()
            elif getattr(self, '_step_mode', None) is not None:
                self._step_mode.enter()
            elif state['delegate_enabled']:
                self._show_delegate_menu()
        elif action == 'voice' and state['voice_enabled']:
            self._toggle_voice()
        elif action == 'cancel_voice' and state['voice_state'] != 'idle':
            GlassOverlay._cancel_voice(self)
        elif action == 'send' and state['scope_enabled']:
            self.input_box.submit_from_button()
        elif action == 'attach' and state['scope_enabled']:
            from PyQt6.QtWidgets import QFileDialog
            from .materials import FORMATS
            filters = '支持的资料 (' + ' '.join('*' + ext for ext in sorted(FORMATS)) + ')'
            picker = QFileDialog(self.content, '选择要随问题发送的资料')
            picker.setFileMode(QFileDialog.FileMode.ExistingFiles)
            picker.setNameFilter(filters)
            self._picking_material = True
            try:
                if picker.exec():
                    self._add_material_files(picker.selectedFiles())
            finally:
                self._picking_material = False
                picker.deleteLater()
            self.input_box.setFocus()
        elif action == 'clip' and state['scope_enabled']:
            self._pick_draft_region()
        elif action == 'toggle_follow' and state['follow_enabled']:
            self._set_follow_mode('off' if state['follow_active'] else 'auto')
        elif action == 'text_only' and state['scope_enabled']:
            if state['scope'] == 'text':
                scope = 'selection' if self._capture_selection else state['screen_scope']
            else:
                scope = 'text'
            self._set_capture_scope(scope)
        elif action.startswith('starter') and state['scope_enabled']:
            from .panel.content import SAMPLE
            index = int(action[-1])
            self.input_box.setPlainText(SAMPLE['chips'][index][1])
            if index == 2:
                self._begin_region_select()
            else:
                self.input_box.setFocus()
        elif action == 'pause' and state['pause_enabled']:
            self.toggle_pause()
        elif action == 'scope' and state['scope_enabled']:
            self._show_scope_menu()
        elif action == 'end' and state['end_enabled']:
            self._end_task()
        elif action == 'return' and state['return_enabled']:
            self._resume_previous_task()
        elif action == 'records' and not getattr(self, '_closing', False):
            self._show_records_menu()
        elif action == 'more' and not getattr(self, '_closing', False):
            self._show_panel_more_menu()

    def _pick_draft_region(self):
        GlassOverlay._cancel_screen_interaction(self)
        from .materials import RegionPicker
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        self._clear_arrow()
        self.guide_end('框选提问资料')
        self._snap_anim()
        self._blank_for_shot()
        self._picking_material = True
        try:
            picker = RegionPicker(screen)
            if not picker.exec():
                return
            from ctypes import windll
            windll.dwmapi.DwmFlush()
            image = picker.capture(screen)
            if image.isNull():
                self._refusal, self._refusal_at = '当前屏幕无法截图，请重试。', time.monotonic()
                return
            self._draft_region = image
            self._draft_region_label = '主屏截图' if picker.region is None else '框选画面'
            self._att_scroll = 0
        finally:
            self._picking_material = False
            self._restore_after_shot()
            self.input_box.setFocus()
            self._dirty = True

    def _new_panel_menu(self, trigger):
        """同一入口再次点击只收起，切换入口则关闭旧菜单再展开新菜单。"""
        old = getattr(self, '_scope_menu', None)
        if old is not None:
            same = old.isVisible() and getattr(old, 'trigger', None) == trigger
            old.close()
            if same:
                return None
            old.deleteLater()
        menu = PanelMenu(self, trigger)
        self._scope_menu = menu
        return menu

    def _show_panel_more_menu(self):
        """次要操作收进更多菜单，主面板保留稳定的任务层级。"""
        menu = self._new_panel_menu('more')
        if menu is None:
            return
        for kind, label in (('practice', '联动练习'), ('rewind', '按住看刚才 · 记一次操作'), ('line', '拖线问关系'),
                            ('demo', '原位比划'), ('pin', '钉住内容 · 切窗再问')):
            item = menu.addAction(label, lambda checked=False, kind=kind: self._screen_action(kind))
            if kind == 'practice':
                item.setEnabled(bool(getattr(self, '_task_goal', '')) and self._capture_scope == 'window')
        menu.addAction('选择 Obsidian Vault…', self._choose_learning_vault)
        menu.addAction('从笔记复练…', lambda: self._screen_action('replay'))
        screen = getattr(self, '_screen_interactions', None)
        practice = getattr(screen, 'practice', None)
        if practice and practice.session and practice.session.has_notes:
            menu.addAction('保存练习笔记…', screen.finish_practice)
        if verified_steps(self) or confirmed_steps(self) or task_obstacles(self):
            menu.addAction('保存本次操作笔记…', self._save_task_learning_note)
        menu.addAction('拿我的作品试一下…', self._open_door_lab)
        state = self._task_control_state()
        follow_menu = menu.addAction('任务跟进与代办…', lambda: self._show_delegate_menu())
        follow_menu.setEnabled(bool(state['delegate_enabled']))
        for action, label in (('return', '返回上一任务'), ('end', '结束当前任务')):
            item = menu.addAction(label)
            item.setEnabled(state[action + '_enabled'])
            item.triggered.connect(lambda checked=False, action=action: self._task_control_action(action))
        self._scope_menu = menu
        x, y, _, _, _ = self._ball_shape()
        anchor = task_control_rect('more').bottomLeft()
        menu.popup(self.mapToGlobal(QPoint(round(x + anchor.x()), round(y + anchor.y() + 4))))

    def _choose_learning_vault(self):
        from .learning_notes import pick_vault
        pick_vault(self)

    def _save_task_learning_note(self):
        from .learning_notes import LearningSession, export_session
        goal = getattr(self, '_task_goal', '')
        if goal:
            session = LearningSession.from_task(goal, verified_steps(self), confirmed_steps(self), task_obstacles(self))
            if session.has_notes:
                export_session(self, session)

    def _screen_action(self, kind):
        if not self.isVisible() or getattr(self, '_closing', False):
            return
        screen = getattr(self, '_screen_interactions', None)
        if screen is None:
            from .screen_interactions import ScreenInteractions
            screen = self._screen_interactions = ScreenInteractions(self)
        if kind == 'recall':
            screen.recall_key()
        else:
            screen.begin(kind)

    def _cancel_screen_interaction(self, *, clear=False):
        screen = getattr(self, '_screen_interactions', None)
        if screen is not None:
            screen.cancel(clear=clear)
            screen.card.hide()

    def _open_door_lab(self):
        from .door_lab import DoorLab

        if getattr(self, '_door_lab', None) is None:
            self._door_lab = DoorLab()
            QApplication.instance().aboutToQuit.connect(self._door_lab.close)
        self._door_lab.showNormal()
        self._door_lab.raise_()
        self._door_lab.activateWindow()

    def _show_records_menu(self):
        menu = self._new_panel_menu('records')
        if menu is None:
            return
        menu.addAction('模型服务…', self._show_model_service)
        menu.addSeparator()
        menu.addAction('清除本机对话记录…', self._request_clear_records)
        self._scope_menu = menu
        x, y, _, _, _ = self._ball_shape()
        anchor = task_control_rect('records').bottomLeft()
        menu.popup(self.mapToGlobal(QPoint(round(x + anchor.x()), round(y + anchor.y() + 4))))

    def _show_model_service(self):
        if getattr(self, '_model_service_dialog', None) is not None:
            return
        from .model_service import ModelServiceDialog

        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active and runtime.flow.state != 'paused':
            runtime.pause('已暂停代办，正在设置模型服务。')
        # Windows 关闭对话框时会激活其拥有者。让焦点回到小面板，避免激活全屏玻璃层。
        dialog = ModelServiceDialog(self.content, self._end_task, self._model_service_changed)
        self._model_service_dialog = dialog
        try:
            dialog.exec()
        finally:
            self._model_service_dialog = None
            dialog.deleteLater()

    def _model_service_changed(self, profile):
        self._ai_thread = []
        self._previous_tasks = []
        self._aside_task = None
        if profile is not None and not profile.vision:
            self._capture_scope = 'text'
        self._records_message = (f'已连接 {profile.preset.name}' if profile else '模型服务已断开')
        GlassOverlay._refresh_panel_body(self, waiting=False)
        self._dirty = True
        self._sync_task_controls()

    def _start_delegate(self, one_step=False):
        GlassOverlay._cancel_screen_interaction(self)
        runtime = getattr(self, '_delegate', None)
        if runtime is None:
            from .delegate_runtime import DelegateRuntime
            runtime = self._delegate = DelegateRuntime(self)
        runtime.start(one_step=one_step)

    def _delegate_takeover(self):
        runtime = getattr(self, '_delegate', None)
        if runtime is not None:
            runtime.takeover()

    def _show_delegate_menu(self):
        menu = self._new_panel_menu('delegate')
        if menu is None:
            return
        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active:
            if runtime.flow.state == 'paused':
                menu.addAction('继续代办',runtime.resume)
            menu.addAction('接回操作',runtime.takeover)
        else:
            for mode, label in (('off', '普通模式'), ('manual', '手动推进')):
                action = menu.addAction(label, lambda checked=False, mode=mode: self._set_follow_mode(mode))
                action.setCheckable(True)
                action.setChecked(getattr(self, '_follow_mode', 'auto') == mode)
            menu.addSeparator()
            menu.addAction('这一步你来',lambda:self._start_delegate(True))
            menu.addAction('后续任务你来',lambda:self._start_delegate(False))
        self._scope_menu = menu
        x,y,*_ = self._ball_shape()
        anchor = task_control_rect('delegate', self._ball_shape()[3]).bottomLeft()
        menu.popup(self.mapToGlobal(QPoint(round(x+anchor.x()),round(y+anchor.y()+4))))

    def _set_follow_mode(self, mode):
        if mode not in ('off', 'auto', 'manual'):
            return
        previous = getattr(self, '_follow_mode', 'off')
        self._follow_mode = mode
        # 作废已排队的自动复查，保留任务、已确认进度和当前说明。
        self._follow_version = getattr(self, '_follow_version', 0) + 1
        worker = getattr(self, '_worker', None)
        if (previous == 'auto' and mode != 'auto' and getattr(worker, 'follow_request', False)
                and not getattr(worker, 'control_position_requested', False)):
            self._request_epoch += 1
            worker.cancel()
            self._restore_after_shot()
        self._sync_task_controls()
        self._sync_inline_actions()

    def _request_clear_records(self):
        dialog = QMessageBox(self)
        dialog.setWindowTitle('指路 · 清除记录')
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,True)
        dialog.setText('清除本机对话记录？')
        dialog.setInformativeText('这会结束当前任务，清除当前对话和本机保存的提问、回答记录。服务凭据和使用偏好保留。')
        dialog.setStyleSheet('QMessageBox {background:#293646;color:#e5eefb;}'
                            'QLabel {color:#e5eefb;font-size:16px;}'
                            'QPushButton {padding:7px 18px;border-radius:10px;background:#455d75;'
                            'color:#e5eefb;border:1px solid #9aaec0;font-size:16px;}')
        clear = dialog.addButton('清除', QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        self._records_notice = dialog
        try:
            dialog.exec()
            if dialog.clickedButton() is clear:
                self._clear_local_records()
        finally:
            self._records_notice = None
            dialog.deleteLater()

    def _clear_local_records(self):
        from .records import DIRECTORY, LEGACY_DIRECTORY, clear_records
        practice = getattr(getattr(self, '_screen_interactions', None), 'practice', None)
        if practice is not None:
            practice.session = practice.context = None
        self._end_task()
        self._ai_thread = []
        self._previous_tasks = []
        self._aside_task = None
        if getattr(self, '_atts', None):
            self._atts.clear()
        self._draft_region = None
        self.input_box.clear()
        GlassOverlay._refresh_panel_body(self, waiting=False)
        try:
            errors = clear_records(QSettings(self.SETTINGS_ORG, self.SETTINGS_APP), self.INPUT_KEY, DIRECTORY,
                                   legacy=LEGACY_DIRECTORY)
        except Exception:
            errors = 1
        self._voice_message = ''
        self._records_message = '部分记录未清除，请重试' if errors else '本机对话已清除'
        self.content.setToolTip('部分本机记录未能清除，请稍后重试。' if errors else '本机对话记录已清除。')
        self._dirty = True
        self._sync_task_controls()

    def _toggle_voice(self):
        if (getattr(getattr(self, '_voice', None), 'state', 'idle') == 'idle'
                and not self._confirm_cloud_use('voice')):
            return
        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active:
            runtime.pause('已暂停代办，先处理语音提问。')
        if self._voice is None:
            from .voice_input import VoiceInput
            self._voice = VoiceInput(self)
            self._voice.changed.connect(self._voice_changed)
            self._voice.transcript.connect(self._voice_result)
        if self._voice.state == 'idle':
            GlassOverlay._cancel_screen_interaction(self)
            self._clear_inline_answer()  # 开始录音前停止朗读。
            self._remember_target_window()
        self._voice.toggle()

    def _confirm_cloud_use(self, kind):
        from . import _paths
        from .cloud_notice import ensure_cloud_use
        from zhilu.llm.product_config import active_profile

        if getattr(self, '_model_service_dialog', None) is not None:
            return False
        profile = active_profile()
        if profile is None:
            self._show_model_service()
            return False
        if kind == 'voice' and not profile.voice:
            self._records_message = '语音转写未通过。可在模型服务中重新测试。'
        elif kind in ('screen', 'materials') and not profile.vision:
            self._records_message = '当前模型未通过视觉测试，请切换到只问文字或更换模型。'
        else:
            return ensure_cloud_use(self, kind, QSettings(self.SETTINGS_ORG, self.SETTINGS_APP),
                                    destination=f'{profile.preset.name} · {profile.base_url}')
        self._dirty = True
        self._sync_task_controls()
        return False

    def _voice_changed(self, state, message):
        self._records_message = ''
        self._voice_message = message
        self.content.setToolTip(message or '点击麦克风说一句，再次点击结束；音频发送云端转写，结果检查后再发送问题。录音取消不上传，转写取消后丢弃结果。')
        self._dirty = True
        self._sync_task_controls()

    def _voice_result(self, text):
        if self._closing or not self.isVisible():
            return
        if self.input_box.textCursor().hasSelection():
            self.input_box.moveCursor(QTextCursor.MoveOperation.End)
        self.input_box.insertPlainText((' ' if self.input_box.toPlainText() else '') + text)
        self.input_box.setFocus()
        self._voice_message = '已转写，请检查后发送'
        self._dirty = True

    def _cancel_voice(self):
        voice = getattr(self, '_voice', None)
        if voice is not None:
            voice.cancel()

    def _refresh_panel_body(self, waiting=True):
        content = getattr(self, 'content', None)
        if content is None:
            return
        if getattr(self, '_panel_tab', 'chat') == 'steps':
            mode = getattr(self, '_step_mode', None)
            reply = getattr(self, '_task_reply', None)
            if mode is not None:
                mode.update_plan()
                content.set_state('steps', plan_rows=mode.rows(), step_notes=dict(mode.notes),
                                  review_step=mode.review, step_notice=mode.notice)
            elif getattr(self, '_task_completed', False):
                content.set_state('steps', steps=[], completion=(reply or {}).get('completion_evidence', ''))
            else:
                content.set_state('steps', steps=step_items(reply, confirmed_steps(self), verified_steps(self)))
        else:
            thread = list(getattr(self, '_ai_thread', []))
            worker = getattr(self, '_worker', None)
            pending = bool(waiting and worker and not getattr(worker, 'follow_request', False)
                           and not getattr(worker, 'step_mode_request', None)
                           and not getattr(self, '_task_stopping', False) and not getattr(self, '_task_paused', False))
            if pending:
                thread.append(('user', self._ai_goal, CHAT_OPERATION if getattr(worker, 'chat_operation', False) else None))
            content.set_state('chat' if thread else 'empty', chat=thread, pending=pending)

    def _resume_previous_task(self):
        """恢复原任务的文字进度，需要位置时再按当前画面核实。"""
        if not self._task_control_state()['return_enabled']:
            return
        saved = self._aside_task if getattr(self, '_aside_active', False) else self._previous_tasks.pop()
        self._aside_active = False
        self._aside_task = None
        self._task_completed = False
        self._task_goal = saved['goal']
        self._task_frames = []
        self._help_cache = self._pending_help = None
        self._step_confirmations = (saved['goal'], list(saved.get('completed', [])))
        self._step_verifications = (saved['goal'], dict(saved.get('verified', {})))
        self._task_obstacles = (saved['goal'], list(saved.get('obstacles', [])))
        self._task_capture_scope = saved['scope']
        self._task_reply = saved['reply']
        self._follow_window_snapshot = saved.get('window')
        self._answer_window_snapshot = None
        self._capture_scope = saved['scope']
        if self._capture_scope in ('window', 'screen'):
            self._screen_scope = self._capture_scope
        self._capture_selection = saved['selection']
        plan = saved.get('plan')
        if plan:
            self._ai_goal = saved['goal']
            self._last_feedback = None
            self._last_task_note = ''
            self._awaiting_completion = self._guidance_stale = False
            self._follow_version = getattr(self, '_follow_version', 0) + 1
            self._page_plan = plan
            items, index = plan
            GlassOverlay._show_plan_step(self, items[index])
            return
        self._input_submit('返回上个任务', feedback='refresh',
                           task_note=feedback_note(saved['goal'], saved['reply'], 'refresh'))

    def _end_task(self):
        mode = getattr(self, '_step_mode', None)
        if mode is not None:
            if mode.active:
                self._set_step_panel_visible(False, show_ball=True)
            mode.reset()
        screen = getattr(self, '_screen_interactions', None)
        if screen is not None and getattr(screen, 'practice', None) is not None:
            screen.finish_practice(current_task=True)
        GlassOverlay._cancel_screen_interaction(self, clear=True)
        self._follow_mode = 'off'
        self._task_frames = []
        self._help_cache = self._pending_help = None
        self._page_plan = None
        self._step_confirmations = ('', [])
        self._step_verifications = ('', {})
        self._task_obstacles = ('', [])
        self._repeated_guidance = ('', 0)
        tip = getattr(self, '_inline_guide', None)
        if tip is not None:
            tip.bind_feedback_task(None)
        """立即停止后续处理；已发请求可收尾，迟到结果不得恢复任务。"""
        GlassOverlay._cancel_voice(self)
        runtime = getattr(self, '_delegate', None)
        if runtime is not None:
            runtime.stop()
        self._request_epoch = getattr(self, '_request_epoch', 0) + 1
        worker = getattr(self, '_worker', None)
        self._task_stopping = worker is not None
        if getattr(self, '_selecting', False):
            self.end_select()
        self._resume_pending = False
        self._task_paused = False
        self._task_completed = False
        self._awaiting_completion = False
        self._task_goal = ''
        self._task_corrections = ('', [])
        self._missing_feedback = ('', 0)
        self._ai_goal = ''
        self._task_capture_scope = None
        self._task_reply = None
        self._display_reply = None
        self._answer_window_snapshot = None
        self._follow_window_snapshot = None
        self._guidance_stale = False
        self._aside_active = False
        self._request_task = None
        self._last_feedback = None
        self._last_task_note = ''
        if worker is not None:
            worker.cancel()
        self._restore_after_shot()
        menu = getattr(self, '_scope_menu', None)
        if menu is not None:
            menu.close()
        self._clear_inline_answer()
        self._clear_arrow()
        self.guide_end('用户结束任务')
        self.glass.sel = None
        GlassOverlay._refresh_panel_body(self)
        self._dirty = True
        self._sync_task_controls()

    def _show_scope_menu(self):
        menu = self._new_panel_menu('scope')
        if menu is None:
            return
        for scope, label in (('window', '当前窗口'), ('screen', '当前主屏')):
            item = menu.addAction(label)
            item.setCheckable(True)
            item.setChecked(scope == self._screen_scope)
            item.triggered.connect(lambda checked=False, scope=scope: self._choose_screen_scope(scope))
        self._scope_menu = menu
        x, y, _, _, _ = self._ball_shape()
        anchor = task_control_rect('scope', self._ball_shape()[3]).bottomLeft()
        menu.popup(self.mapToGlobal(QPoint(round(x + anchor.x()), round(y + anchor.y() + 4))))

    def _task_feedback_hit(self, point):
        if self._frost <= .001 or not self.isVisible() or getattr(self, '_panel_tab', 'chat') == 'steps':
            return None
        x, y, _, h, _ = self._ball_shape()
        return feedback_action_at(QPointF(point.x() - x, point.y() - y), self._dh,
                                  self._att_n(), self._task_actions_state(), h)

    def _complete_task_by_user(self):
        """用户确认即结束，不把结束按钮变成新一轮截图或模型核验。"""
        if not getattr(self,'_task_goal',''):
            return
        self._end_task()
        self._follow_window_snapshot = None
        self._push_ai_reply('已按你的确认结束当前任务。', operation_request='结束任务', operation_reply=True)

    def _task_feedback(self, action):
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active:
            mode.action(action)
            return
        if self._task_actions_state().get(action):
            if action == 'locate':
                if mode is not None:
                    mode.update_plan()
                if mode is not None and (key := mode.current_key()) is not None:
                    mode.enter(key)
                else:
                    GlassOverlay._show_requested_location(self)
            elif action in ('back', 'next'):
                if mode is not None:
                    self._append_step_chat('user', FEEDBACK_LABELS[action])
                GlassOverlay._page_move(self, -1 if action == 'back' else 1)
            elif action == 'finish':
                GlassOverlay._complete_task_by_user(self)
            elif action == 'done':
                self._input_submit('这步已完成', feedback='done')
            elif action == 'refresh' and not getattr(self, '_aside_active', False) and (search := GlassOverlay._search_binding(self)):
                GlassOverlay._start_control_check(self, search, locate=True)
            elif action == 'missing' and getattr(self, '_follow_mode', None) == 'auto':
                GlassOverlay._help_with_current_step(self)
            elif getattr(self, '_capture_scope', 'window') == 'text':
                self._input_submit(self._ai_goal)
            elif getattr(self, '_aside_active', False) and action == 'refresh':
                self._input_submit(self._ai_goal)
            elif getattr(self, '_aside_active', False) and action == 'missing':
                self._input_submit(f'没找到，针对刚才的问题：{self._ai_goal}')
            else:
                if action == 'missing':
                    old_goal, count = getattr(self, '_missing_feedback', ('', 0))
                    self._missing_feedback = (self._task_goal, count + 1 if old_goal == self._task_goal else 1)
                self._input_submit(FEEDBACK_LABELS[action], feedback=action)

    def _help_with_current_step(self):
        worker = getattr(self, '_worker', None)
        if worker is not None:
            self._pending_help = (worker, self._request_epoch)
            self._sync_task_controls()
            return
        # 用户主动求助优先，取消尚未开始的后台观察。
        self._follow_version = getattr(self, '_follow_version', 0) + 1
        cache = getattr(self, '_help_cache', None)
        self._help_cache = None
        if (cache and cache.goal == self._task_goal
                and cache.revision == getattr(self, '_observation_revision', 0)
                and not getattr(self, '_guidance_stale', False)):
            from .window_target import snapshot_valid
            if snapshot_valid(cache.snapshot):
                label, instruction = cache.label, cache.instruction
                hint = f'先找「{label}」。\n\n' if label and label not in instruction else ''
                self._panel_tab = 'chat'
                self._push_ai_reply(hint + instruction, operation_request='没找到')
                self._sync_task_controls()
                return
        old_goal, count = getattr(self, '_missing_feedback', ('', 0))
        self._missing_feedback = (self._task_goal, count + 1 if old_goal == self._task_goal else 1)
        self._input_submit('没找到', feedback='missing')

    def _show_requested_location(self):
        from .control_evidence import CheckboxCheck, DialogCheck, SearchCheck
        reply = getattr(self, '_display_reply', None) or {}
        origin = reply.get('entry_origin')
        if not origin and isinstance(reply.get('control_check'), (CheckboxCheck, SearchCheck)):
            origin = reply['control_check']
        if origin:
            position = reply.get('control_position')
            if position and position.visible():
                GlassOverlay._render_requested_location(self, reply)
            elif isinstance(origin, (CheckboxCheck, DialogCheck, SearchCheck)):
                if self._task_actions_state().get('locate'):
                    if position:
                        GlassOverlay._forget_control_position(self, show_hint=False)
                    check = (origin.dialog or origin) if isinstance(origin, CheckboxCheck) else origin
                    if isinstance(origin, SearchCheck) and origin.opening:
                        from .window_target import api_instance
                        api = api_instance()
                        hwnd, pid = origin.snapshot['hwnd'], origin.snapshot['pid']
                        if not api.usable(hwnd) or api.pid(hwnd) != pid:
                            check = origin.opening
                    GlassOverlay._start_control_check(self, check, locate=True)
            else:
                GlassOverlay._forget_control_position(self, covered=bool(position and position.state() == 'covered'))
            return
        snapshot = reply.get('window_snapshot')
        revision = getattr(self, '_observation_revision', 0)
        stale = (getattr(self, '_guidance_stale', False)
                 or getattr(self, '_display_observation_revision', revision) != revision
                 or not reply.get('has_box'))
        if getattr(self, '_follow_mode', None) in ('off', 'manual'):
            # 这两种模式没有持续采集，主动找位置时才能核实画面是否仍相同。
            stale = True
        if snapshot and not stale:
            from .window_target import snapshot_valid
            stale = not snapshot_valid(snapshot)
        if stale:
            self._input_submit('指出当前操作的位置', feedback='refresh', locate=True)
            return
        GlassOverlay._render_requested_location(self, reply)

    def _render_requested_location(self, reply):
        position = reply.get('control_position')
        if position:
            state = position.state()
            if state != 'visible':
                GlassOverlay._forget_control_position(self, covered=state == 'covered')
                return
        rect = reply.get('rect_logical')
        if reply.get('has_box') and reply.get('confidence', 0) >= .5 and rect and len(rect) == 4:
            local = self._logical_rect_to_local(rect)
            if position:
                x, y, width, height = local
                if not self.rect().contains(QPoint(round(x + width/2), round(y + height/2))):
                    GlassOverlay._forget_control_position(self, show_hint=False)
                    self._show_unlocated_answer(f"{reply.get('say', '')}\n\n把目标窗口移到主屏后，可以再查看位置。",
                                               reply.get('label') or '当前操作', requested=True)
                    return
            self.guide_begin(self.guide_element(local))
            self._show_inline_answer(reply, local)

    def _submit_guide_feedback(self, text):
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active:
            text = str(text).strip()
            return bool(text) and mode.request('repair', text)
        if not self._task_actions_state().get('refresh'):
            return False
        text = str(text).strip()
        if not text:
            return False
        if is_step_confirmation(text):
            plan = getattr(self, '_page_plan', None)
            self._input_submit(text, feedback='done')
            return (getattr(self, '_worker', None) is not None
                    or getattr(self, '_page_plan', None) is not plan)
        goal = self._task_goal
        saved_goal, corrections = getattr(self, '_task_corrections', ('', []))
        corrections = list(corrections) if saved_goal == goal else []
        corrections.append(text[:1500])
        self._task_corrections = (goal, corrections[-4:])
        self._input_submit(text, feedback='missing')
        return getattr(self, '_worker', None) is not None

    def _sync_inline_actions(self):
        tip = getattr(self, '_inline_guide', None)
        if tip is not None and tip.isVisible():
            mode = getattr(self, '_step_mode', None)
            if mode is not None and mode.active:
                mode.sync_card(tip)
                return
            tip.set_step_mode(False)
            tip.set_feedback_enabled(bool(self._task_actions_state().get('refresh')))
            # 展开主面板时用面板入口，收起后在说明框旁操作，避免重复两套按钮。
            tip.set_actions({} if getattr(self, '_frost', 0) > .001 else self._task_actions_state())
            text_mode = getattr(self, '_capture_scope', 'window') == 'text'
            tip.action_buttons['next'].setToolTip(
                'Ctrl+Shift+Enter：无需点击卡片，保持当前菜单展开并查看下一步。'
                if getattr(self, '_next_hotkey_available', False) else
                '下一步快捷键尚未启用；可点击此按钮继续。')
            tip.action_buttons['refresh'].setText('重新回答' if text_mode else '重新判断')
            tip.action_buttons['refresh'].setToolTip('只用文字重新回答，不获取屏幕。' if text_mode
                                                     else '按当前范围重新查看画面，再请求 AI 判断。')
            if getattr(getattr(self, '_worker', None), 'location_action', '') and not tip._speech.active:
                tip.status.setText('正在找这一步的位置')
                return
            check = getattr(getattr(self, '_worker', None), 'control_check', None)
            if check and not tip._speech.active:
                tip.status.setText(check.status)
                return
            if (text_mode or (getattr(self, '_display_reply', None) or {}).get('capture_scope') == 'text') and not tip._speech.active:
                tip.status.setText('文字回答 · 未看屏幕')
            elif getattr(self, '_page_plan', None) and not self._guidance_stale and not tip._speech.active:
                items, index = self._page_plan
                tip.status.setText(f'本页第 {index + 1}/{len(items)} 步')
            elif getattr(self, '_guidance_stale', False) and not tip._speech.active:
                tip.status.setText('任务已保留 · 等待查看新画面')
            elif GlassOverlay._can_observe_task(self) and not tip._speech.active:
                tip.status.setText('自动跟进 · 操作后按需分析')
            elif (getattr(self, '_follow_mode', 'auto') == 'manual'
                  and task_phase(self) in ('waiting', 'stale') and not tip._speech.active):
                tip.status.setText('手动推进 · 做好后点“这步已完成”')
            elif getattr(self, '_awaiting_completion', False):
                tip.status.setText('看起来已完成 · 请你确认')
            elif task_phase(self) in ('paused', 'stopping', 'closing', 'stale') and not tip._speech.active:
                tip.status.setText(GlassOverlay._task_control_state(self)['status'])
            elif getattr(self, '_worker', None) is not None:
                tip.status.setText('正在重新判断，请稍候…')
            elif not tip._speech.active and tip.status.text().startswith('正在重新判断'):
                tip.status.setText('等待反馈 · 可拖动')

    def _retry_request(self):
        plan = getattr(self, '_page_plan', None)
        if plan and getattr(self, '_ai_goal', '') == '下一步' and getattr(self, '_last_feedback', None) == 'refresh':
            GlassOverlay._restore_plan_after_interruption(self)
            GlassOverlay._show_plan_step(self, self._task_reply,
                                         message=f"{self._task_reply.get('say') or step_action(self._task_reply)}"
                                                 '\n\n已恢复任务。点「下一步」继续查看。')
            return
        search = GlassOverlay._search_binding(self)
        if search and not getattr(self, '_aside_active', False):
            GlassOverlay._start_control_check(self, search, locate=True)
            return
        action = getattr(self, '_last_feedback', None)
        if plan and getattr(self, '_task_goal', ''):
            self._input_submit('重新判断', feedback='refresh')
        elif action:
            self._input_submit(self._ai_goal, feedback=action, task_note=self._last_task_note)
        else:
            self._input_submit(self._ai_goal)
        if self._worker is None:
            # 用户取消首次说明或请求未能开始时，恢复仍保持暂停。
            self._task_paused = True
            self._sync_task_controls()

    def _sync_task_controls(self):
        GlassOverlay._sync_search_watch(self)
        controls = getattr(self, '_task_controls', None)
        state = self._task_control_state()
        self.content.set_task_controls(state)
        if (getattr(self, '_capture_scope', 'window') == 'primary' or not self.isVisible()
                or self._shot_saved is not None or getattr(self, '_closing', False)
                or getattr(getattr(self, '_step_mode', None), 'active', False)
                or self._selecting or getattr(self, '_frost', 0) > .001):
            if controls is not None: controls.hide()
            return
        need = bool(getattr(self, '_task_goal', '') or self._worker is not None or self._task_paused)
        if not need:
            if controls is not None: controls.hide()
            return
        if controls is None:
            from .inline_guide import TaskControls
            controls = TaskControls(self.toggle_pause, self._end_task,
                                    lambda: self._task_feedback('refresh'), self._delegate_takeover)
            self._task_controls = controls
        status = state['compact_status']
        controls.set_state(status, self._task_paused, self._resume_pending)
        runtime = getattr(self, '_delegate', None)
        delegated = runtime is not None and runtime.active
        controls.takeover.setVisible(delegated)
        if delegated:
            message = state['status'] if state['voice_state']!='idle' else runtime.message
            controls.status.setText(message)
            controls.status.setToolTip(message)
            controls.pause.setText(state['pause_label'])
        controls.refresh.setVisible(bool(getattr(self, '_guidance_stale', False)))
        controls.refresh.setEnabled(bool(self._task_actions_state().get('refresh')))
        controls.pause.setEnabled(state['pause_enabled'])
        controls.end.setEnabled(state['end_enabled'])
        controls.adjustSize()
        screen = QGuiApplication.primaryScreen()
        if screen:
            area = screen.availableGeometry()
            controls.move(area.right() - controls.width() - 16,
                          area.bottom() - controls.height() - 16)
            avoid = getattr(self, '_delegate_avoid_region', None)
            if delegated and avoid:
                scale = self._dpr or 1
                region = QRect(round(avoid[0]/scale),round(avoid[1]/scale),
                               max(1,round(avoid[2]/scale)),max(1,round(avoid[3]/scale)))
                for position in (QPoint(area.right()-controls.width()-16,area.bottom()-controls.height()-16),
                                 QPoint(area.left()+16,area.top()+16),
                                 QPoint(area.right()-controls.width()-16,area.top()+16),
                                 QPoint(area.left()+16,area.bottom()-controls.height()-16)):
                    if not QRect(position,controls.size()).intersects(region):
                        controls.move(position)
                        break
        controls.show()

    def toggle_pause(self):
        GlassOverlay._cancel_screen_interaction(self)
        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active and getattr(getattr(self,'_voice',None),'state','idle')!='idle':
            GlassOverlay._cancel_voice(self)
            runtime.pause('语音已停止，代办保持暂停。')
            return
        if runtime is not None and runtime.active:
            if runtime.flow.state == 'paused' and not runtime._resume_requested:
                runtime.resume()
            else:
                runtime.pause()
            return
        if getattr(getattr(self, '_voice', None), 'state', 'idle') != 'idle':
            GlassOverlay._cancel_voice(self)
            if getattr(self, '_task_paused', False):
                return
        else:
            GlassOverlay._cancel_voice(self)
        if getattr(self, '_task_stopping', False):
            return
        if getattr(self, '_task_completed', False) and self._worker is None:
            return
        if getattr(self, '_selecting', False):
            return
        if not getattr(self, '_ai_goal', '') and self._worker is None:
            return
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active:
            mode.leave(review=True)
        if getattr(self, '_task_paused', False):
            if self._resume_pending:
                self._resume_pending = False
            elif self._worker is not None:
                self._resume_pending = True
            elif self.isVisible():
                self._task_paused = False
                self._retry_request()
                return
        else:
            self._task_paused = True
            if mode is not None:
                mode.pending_entry = None
            self._resume_pending = False
            self._request_epoch = getattr(self, '_request_epoch', 0) + 1
            if self._worker is not None:
                self._worker.cancel()
            self._restore_after_shot()
            self._clear_inline_answer()
            self._clear_arrow()
            self.guide_end('用户')
            GlassOverlay._refresh_panel_body(self)
        self._sync_task_controls()

    def _deliver_request(self, worker, epoch, kind, value=None):
        if (worker is not self._worker or epoch != self._request_epoch
                or self._task_paused or self._closing):
            return
        if getattr(worker, 'control_check', None):
            worker.control_result_ready = True
            worker.control_state = value.get('control_state') if kind == 'ok' else None
            return
        if worker is getattr(self, '_dirty_frame_worker', None):
            if kind == 'captured':
                self._restore_after_shot()
                self._sync_task_controls()
            return
        if getattr(worker, 'step_mode_request', None):
            if kind in ('ok', 'fail'):
                worker.step_result_received = True
            self._deliver_step_mode(worker.step_mode_request, kind, value)
            return
        if kind == 'ok':
            if getattr(worker, 'capture_scope', '') == 'materials':
                for path in worker.material_paths:
                    if path in self._atts.paths():
                        self._atts.remove(path)
                if self._draft_region is worker.draft_region:
                    self._draft_region = None
                self._att_scroll = 0
            snapshot = value.get('window_snapshot')
            if snapshot:
                from .window_target import snapshot_valid
                current = snapshot_valid(snapshot)
                if (not current and getattr(worker, 'follow_request', False)
                        and getattr(worker, 'observation_goal', None) == getattr(self, '_task_goal', '')
                        and getattr(getattr(worker, 'observed_frame', None), 'snapshot', None) == snapshot
                        and confirmed_completion(value)):
                    # 返回期间菜单可已关闭。只保留当时看到的证据，等用户决定是否结束。
                    evidence = value['completion_evidence'].strip()
                    value = dict(value, window_snapshot=None, task_window_snapshot=snapshot,
                                 current_action='', visible_actions=[],
                                 say=f'刚才的任务画面显示：{evidence}\n如果已达到你的目标，点“结束任务”。')
                elif not current:
                    self._restore_after_shot()
                    self._guidance_stale = True
                    self._answer_window_snapshot = None
                    if not getattr(self, '_request_task', None):
                        self._follow_window_snapshot = dict(snapshot)
                    self._metadata_stale_request = (worker, snapshot, epoch)
                    if getattr(worker, 'location_action', ''):
                        GlassOverlay._show_plan_location_feedback(self, '窗口或菜单变了。想找位置时，请再点「指出位置」。')
                    elif getattr(self, '_follow_mode', 'auto') == 'off':
                        self._on_pipeline_fail('目标画面已变化。请在面板里点“重新判断”。')
                    elif getattr(self, '_task_goal', '') and not getattr(self, '_request_task', None):
                        self._clear_arrow()
                        self.guide_end('窗口校验失效')
                        self._show_unlocated_answer('画面已变化。请点“下一步”重新观察，任务进度已保留。', '等待继续')
                    else:
                        self._on_pipeline_fail('目标窗口已移动、切换或关闭，请重新查看后再继续。')
                    self._sync_task_controls()
                    return
            self._answer_window_snapshot = value.get('window_snapshot')
            self._guidance_stale = False
            if value.get('reused_location'):
                revision = getattr(self, '_observation_revision', 0)
                if getattr(worker, 'observation_revision', revision) == revision:
                    self._display_observation_revision = revision
                    GlassOverlay._render_requested_location(self, value['reused_location'])
            elif value.get('observation_unchanged'):
                cache = getattr(self, '_help_cache', None)
                if cache and cache.frame is not None and cache.frame is getattr(worker, 'previous_frame', None):
                    from dataclasses import replace
                    revision = getattr(worker, 'observation_revision', cache.revision)
                    self._help_cache = replace(cache, revision=revision)
                    self._display_observation_revision = revision
            elif getattr(worker, 'location_action', ''):
                GlassOverlay._apply_plan_location(self, worker, value)
            else:
                unrelated = (value.get('automatic_follow') and value.get('follow_state') == 'unrelated'
                             and value.get('follow_evidence'))
                if not unrelated:
                    if getattr(worker, 'location_requested', False) and not value.get('has_box'):
                        value = dict(value, say=(value.get('say') or '当前没有可定位的目标。'))
                    self._on_pipeline_ok(value)
                    revision = getattr(worker, 'observation_revision', getattr(self, '_observation_revision', 0))
                    self._display_observation_revision = revision
                    if (getattr(worker, 'location_requested', False)
                            and revision == getattr(self, '_observation_revision', 0)
                            and not getattr(self, '_aside_active', False)):
                        GlassOverlay._render_requested_location(self, value)
                    instruction = (value.get('say') or '').strip()
                    if (snapshot and instruction and (value.get('found') or value.get('current_action'))
                            and not value.get('task_complete') and not getattr(self, '_aside_active', False)):
                        from .observation import HelpEvidence
                        self._help_cache = HelpEvidence(self._task_goal, revision, snapshot, value.get('label', ''),
                                                        instruction, getattr(worker, 'observed_frame', None))
                    else:
                        self._help_cache = None
                GlassOverlay._remember_observation(self, worker, value)
        elif kind == 'fail':
            if getattr(worker, 'capture_scope', '') == 'materials' and not self.input_box.toPlainText():
                self.input_box.setPlainText(worker.goal)
            self._restore_after_shot()
            if getattr(worker, 'location_action', ''):
                self._guidance_stale = True
                GlassOverlay._show_plan_location_feedback(self, value)
            elif getattr(worker, 'keep_current_plan', False) and getattr(self, '_page_plan', None):
                index = GlassOverlay._restore_plan_after_interruption(self)
                action = '重新判断' if getattr(self, '_follow_mode', 'auto') == 'off' else '下一步'
                recovery = ('可点「上一步」回看，或点' if index else '可点') + f'「{action}」重试。'
                GlassOverlay._show_plan_location_feedback(self, f'{value}\n\n进度已保留。{recovery}')
            elif ((getattr(worker, 'follow_request', False) or getattr(worker, 'location_requested', False))
                    and getattr(self, '_task_reply', None)):
                self._guidance_stale = True
                self._push_ai_reply(value, ok=False)
            else:
                self._on_pipeline_fail(value)
        else: self._on_shot_done()
        self._sync_task_controls()

    def _apply_plan_location(self, worker, value):
        """独立定位只更新这一条的坐标，做法和进度继续由原计划提供。"""
        plan = getattr(self, '_page_plan', None)
        revision = getattr(self, '_observation_revision', 0)
        if not plan or worker.observation_revision != revision:
            self._answer_window_snapshot = None
            return
        items, index = plan
        items = [unlocated_step(dict(item, window_snapshot=None)) for item in items]
        reply = items[index]
        snapshot = value.get('window_snapshot')
        matches = str(value.get('current_action') or '').strip() == worker.location_action
        rect = value.get('rect_logical') or []
        located = bool(snapshot and matches and value.get('found') and value.get('has_box')
                       and not value.get('task_complete') and value.get('confidence', 0) >= .5 and len(rect) == 4)
        covered = False
        if located:
            physical = value.get('rect_phys') or []
            if len(physical) == 4:
                from .window_target import task_window_at
                covered = not task_window_at(snapshot, round(physical[0] + physical[2] / 2),
                                             round(physical[1] + physical[3] / 2))
            located = len(physical) == 4 and not covered
        self._answer_window_snapshot = snapshot if located else None
        self._display_observation_revision = revision
        self._help_cache = None
        if located:
            reply.update(found=True, has_box=True, confidence=value['confidence'], rect_logical=rect,
                         rect_phys=value.get('rect_phys'), bbox_norm=value.get('bbox_norm'), window_snapshot=snapshot)
            self._follow_window_snapshot = dict(snapshot)
            from .observation import HelpEvidence
            self._help_cache = HelpEvidence(self._task_goal, revision, snapshot, reply.get('label', ''),
                                            reply.get('say') or worker.location_action,
                                            getattr(worker, 'observed_frame', None))
        self._page_plan = (items, index)
        self._task_reply = self._display_reply = reply
        if located:
            self._push_ai_reply('已标出这一步的位置。', operation_reply=True)
            GlassOverlay._render_requested_location(self, reply)
        else:
            detail = (value.get('say') or '').strip()[:160] if matches and not value.get('found') else ''
            if covered:
                detail = '目标位置被挡住了。露出目标后，再点「指出位置」。'
            message = detail or '暂时没能定位这一步。你可以先按现有说明操作。'
            GlassOverlay._show_plan_location_feedback(self, message)

    def _show_plan_location_feedback(self, message):
        self._push_ai_reply(message, ok=False)
        if getattr(self, '_frost', 0) <= .001:
            reply = getattr(self, '_task_reply', None) or {}
            text = reply.get('say') or reply.get('current_action') or ''
            body = f'{text}\n\n{message}' if text else message
            self._show_unlocated_answer(body, reply.get('label') or '当前操作', requested=True)

    def _restore_plan_after_interruption(self):
        items, index = self._page_plan
        items = [unlocated_step(item) for item in items]
        self._page_plan = (items, index)
        self._task_reply = self._display_reply = items[index]
        self._guidance_stale = True
        self._answer_window_snapshot = None
        return index

    def _remember_observation(self, worker, value=None):
        frame = getattr(worker, 'observed_frame', None)
        if (frame is None or getattr(self, '_aside_active', False)
                or not getattr(self, '_task_goal', '')):
            return
        value = value or {}
        event = {'action': value.get('current_action', ''),
                 'instruction': value.get('say', ''),
                 'confirmed': confirmed_steps(self),
                 'state': value.get('follow_state', 'unknown') if value else 'unverified',
                 'evidence': value.get('follow_evidence', ''),
                 'revision': getattr(worker, 'observation_revision', None)}
        frames = getattr(self, '_task_frames', [])
        if frames and frames[-1][0].png == frame.png and frames[-1][0].snapshot == frame.snapshot:
            if value:
                frames[-1] = frame, event
        else:
            frames.append((frame, event))
            # 最近几帧足够支持跟进和回看。给长任务的画面留有固定内存上限。
            del frames[:-12]
            stored_bytes = sum(len(item.png) for item, _ in frames)
            while frames and stored_bytes > 32 * 1024 * 1024:
                stored_bytes -= len(frames.pop(0)[0].png)
        self._task_frames = frames
        worker.observed_frame = None

    def _request_finished(self, worker):
        if worker is not self._worker:
            return
        changed_frame = worker is getattr(self, '_dirty_frame_worker', None)
        changed_epoch = getattr(self, '_dirty_frame_epoch', -1)
        if changed_frame:
            GlassOverlay._retract_changed_frame(self, worker)
            self._dirty_frame_worker = None
        pending_help = getattr(self, '_pending_help', None)
        resume_help = pending_help == (worker, self._request_epoch)
        if pending_help and pending_help[0] is worker:
            self._pending_help = None
        if (getattr(worker, 'follow_request', False)
                and getattr(worker, 'observation_epoch', None) == self._request_epoch
                and getattr(worker, 'observation_goal', None) == getattr(self, '_task_goal', '')
                and not self._task_paused and not self._closing):
            # 拍到的实质变化仍留在任务内，但未获可靠结论的画面不能成为跳过分析的依据。
            GlassOverlay._remember_observation(self, worker)
        if hasattr(worker, 'observed_frame'):
            worker.observed_frame = worker.previous_frame = worker.context_frame = None
        self._restore_after_shot()
        self._on_pipeline_finished()
        if self._resume_pending and not self._closing and self.isVisible():
            self._resume_pending = False
            self._task_paused = False
            self._retry_request()
        else:
            self._resume_pending = False
            self._sync_task_controls()
        if (changed_frame and changed_epoch == self._request_epoch and self._worker is None
                and not self._task_paused and not self._closing and self.isVisible()
                and getattr(self, '_task_goal', '')):
            self._guidance_stale = True
            if getattr(worker, 'step_mode_request', None):
                self._step_mode.show_issue('识别期间画面发生了变化。请露出这一条所需的界面后再试。')
            elif getattr(worker, 'location_action', ''):
                GlassOverlay._show_plan_location_feedback(self, '画面变了。要看位置，请再点「指出位置」。')
            else:
                message = ('分析期间画面已变化，正在准备按新画面继续。'
                           if getattr(self, '_follow_mode', 'auto') == 'auto' else
                           '分析期间画面已变化。点“下一步”可重新观察。')
                self._show_unlocated_answer(message, '继续任务')
                GlassOverlay._queue_auto_observe(self, getattr(worker, 'window_snapshot', None))
            self._sync_task_controls()
        metadata_stale = getattr(self, '_metadata_stale_request', None)
        if metadata_stale and metadata_stale[0] is worker:
            self._metadata_stale_request = None
            if not changed_frame and metadata_stale[2] == self._request_epoch and not getattr(worker, 'location_action', ''):
                GlassOverlay._queue_auto_observe(self, metadata_stale[1], retry=True)
        if (resume_help and self._worker is None and not self._task_paused and not self._closing
                and getattr(self, '_follow_mode', None) == 'auto' and self._task_actions_state().get('missing')):
            GlassOverlay._help_with_current_step(self)
        runtime = getattr(self, '_delegate', None)
        if runtime is not None:
            runtime.on_owner_finished()
        if getattr(worker, 'control_check', None):
            GlassOverlay._apply_control_check(self, worker)

    def _clear_inline_answer(self):
        """新提问、失败、退出或收起指引时撤下旧说明。"""
        tip = getattr(self, '_inline_guide', None)
        if tip is not None:
            tip.hide()

    def _end_step_marker(self):
        self._step_mode.location_snapshot = None
        self._clear_inline_answer()
        self._clear_arrow()
        self.guide_end('切换步骤')
        self._snap_anim()

    def _set_step_panel_visible(self, expanded, *, show_ball=False):
        menu = getattr(self, '_scope_menu', None)
        if menu is not None:
            menu.close()
        self._ball_v = self._ball_v_to = self._frost = float(expanded)
        self._ball_show = self._ball_show_to = float(expanded or show_ball)
        self._ball_hold_t = 0.0
        self._dirty = True
        if self._shot_saved is None:
            self._sync_content()
        self._sync_task_controls()

    def _request_step_mode(self, request):
        GlassOverlay._cancel_voice(self)
        GlassOverlay._cancel_screen_interaction(self)
        self._remember_target_window()
        if self._capture_scope == 'window':
            snapshot = (self._task_reply or {}).get('window_snapshot') or self._follow_window_snapshot
            if snapshot and snapshot.get('hwnd') and snapshot.get('pid'):
                from .window_target import WindowRef
                root = snapshot.get('root_hwnd') or snapshot['hwnd']
                current = self._target_window
                if not current or current.pid != snapshot['pid'] or (
                        current.hwnd != snapshot['hwnd'] and current.root_hwnd != root):
                    self._target_window = WindowRef(snapshot['hwnd'], snapshot['pid'], snapshot.get('root_hwnd', 0))
        self._end_step_marker()
        try:
            pipe = _load_pipeline()
        except Exception:
            return False
        worker = pipe.GroundingWorker(self._task_goal, parent=self, capture_scope=self._capture_scope,
                                      target_window=self._target_window,
                                      selection_rect=self._capture_selection, panel_reply=False)
        worker.step_mode_request = request
        worker.step_mode_epoch = self._request_epoch + 1
        worker.capture_allow_own_focus = True
        if self._capture_scope in ('primary', 'screen', 'selection'):
            self._blank_for_shot()
            worker.mark_blanked()
        self._start_grounding_worker(worker)
        QTimer.singleShot(25000, lambda: self._step_request_timeout(worker))
        self._sync_task_controls()
        return True

    def _cancel_step_request(self):
        worker = self._worker
        if not getattr(worker, 'step_mode_request', None) or getattr(worker, 'step_cancelled', False):
            return False
        worker.step_cancelled = True
        self._request_epoch += 1
        worker.cancel()
        self._restore_after_shot()
        return True

    def _step_request_timeout(self, worker):
        if (self._worker is worker and worker.step_mode_epoch == self._request_epoch
                and not getattr(worker, 'step_result_received', False) and self._cancel_step_request()):
            self._step_mode.receive(worker.step_mode_request, '本次识别等待超时，可以从原步骤再试。', failed=True)

    def _deliver_step_mode(self, request, kind, value):
        mode = self._step_mode
        self._restore_after_shot()
        if kind == 'captured':
            self._capture_finished = True
            if mode.active:
                mode.present('正在核对任务进度…' if request['action'] == 'judge' else '正在找这一条的位置…', pending=True)
            return
        if kind == 'ok' and value.get('window_snapshot'):
            from .window_target import snapshot_valid
            snapshot = value['window_snapshot']
            if request['action'] == 'locate' and value.get('has_box') and value.get('rect_phys'):
                snapshot = dict(snapshot, marker_rect=value['rect_phys'])
            if not snapshot_valid(snapshot):
                kind, value = 'fail', '窗口或菜单已经变化。请露出这一条需要的界面后再试。'
        mode.receive(request, value, failed=kind == 'fail')

    def _step_location_visible(self, result):
        rect = result.get('rect_logical') or ()
        if not result.get('found') or not result.get('has_box') or len(rect) != 4:
            return False
        x, y, width, height = self._logical_rect_to_local(rect)
        if not self.rect().contains(QPoint(round(x + width / 2), round(y + height / 2))):
            return False
        snapshot = result.get('window_snapshot')
        if snapshot:
            from .window_target import task_window_at
            physical = result.get('rect_phys') or ()
            if len(physical) != 4:
                return False
            px, py, pw, ph = physical
            return task_window_at(snapshot, round(px + pw / 2), round(py + ph / 2))
        return True

    def _dismiss_inline_guide(self):
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active:
            mode.leave(expand=False)
            return
        self._clear_inline_answer()
        self._clear_arrow()
        self.guide_end('用户')

    def _show_inline_answer(self, data, local_rect):
        """只显示现有模型的当前回答；不另发请求，不把完整流程塞进局部说明。"""
        if not self.isVisible():
            return
        from .inline_guide import InlineGuide
        tip = getattr(self, '_inline_guide', None)
        if tip is None:
            tip = InlineGuide(on_dismiss=self._dismiss_inline_guide,
                              on_action=lambda action: self._task_feedback(action),
                              on_feedback=lambda text: self._submit_guide_feedback(text),
                              on_mode=lambda: self._step_mode.leave())
            self._inline_guide = tip
        tip.bind_feedback_task(getattr(self, '_task_goal', '') or getattr(self, '_ai_goal', ''))
        x, y, width, height = local_rect
        top_left = self.mapToGlobal(QPoint(round(x), round(y)))
        target = QRect(top_left, QSize(max(1, round(width)), max(1, round(height))))
        in_step_mode = getattr(getattr(self, '_step_mode', None), 'active', False)
        glass = getattr(self,'glass',None)
        if data.get('has_box') and glass is not None and getattr(glass,'px_per_mm',0) > 0:
            outer,_ = frame_rect(local_rect,glass.width(),glass.height(),glass.px_per_mm)
            outer = clamp_rect_to_screen(outer,glass.width(),glass.height())
            corner = self.mapToGlobal(QPoint(round(outer[0]),round(outer[1])))
            target = QRect(corner,QSize(max(1,round(outer[2])),max(1,round(outer[3]))))
        screen = (self.screen() if in_step_mode else QGuiApplication.screenAt(target.center())) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        content = getattr(self,'content',None)
        avoid = [content.geometry()] if content is not None and content.isVisible() else []
        position = data.get('control_position')
        current = {} if in_step_mode else getattr(self, '_task_reply', None) or {}
        check = current.get('entry_origin') or current.get('control_check')
        from .control_evidence import CheckboxCheck, DialogCheck, MenuCheck, SearchCheck
        if isinstance(check, CheckboxCheck):
            check = check.dialog
        elif isinstance(check, SearchCheck):
            check = check.opening
        protected_rects = [data['avoid_rect']] if data.get('avoid_rect') else []
        if isinstance(check, MenuCheck):
            left, top, right, bottom = zip(*check.triggers)
            protected_rects.append((min(left), min(top), max(right) - min(left), max(bottom) - min(top)))
        elif isinstance(check, DialogCheck):
            left, top, right, bottom = check.opener_box
            protected_rects.append((left, top, right - left, bottom - top))
        snapshot = position.snapshot if position else data.get('window_snapshot') if in_step_mode else None
        if snapshot:
            protected_rects.extend(layer['rect'] for layer in (*snapshot.get('popups', ()),
                                                              *snapshot.get('menu_layers', ())))
        protected = []
        if protected_rects:
            scale = self._dpr or 1
            for left, top, width, height in protected_rects:
                x, y = math.floor(left / scale), math.floor(top / scale)
                r, b = math.ceil((left + width) / scale), math.ceil((top + height) / scale)
                protected.append(QRect(x, y, r - x, b - y))
            avoid.extend(protected)
        if in_step_mode:
            self._step_mode.sync_card(tip)
        else:
            tip.set_step_mode(False)
            tip.set_actions({} if getattr(self, '_frost', 0) > .001 else self._task_actions_state())
        tip.set_connector_enabled(bool(data.get('found') and data.get('has_box')),avoid)
        tip.set_answer(data.get('label') or '', data.get('say') or '', target, screen.availableGeometry(),
                       action_title=data.get('current_action') or '')
        if not in_step_mode and any(tip.geometry().intersects(area) for area in protected):
            tip.hide()
            return
        tip.status.setText('用户选区 · 可拖动' if data.get('capture_scope') == 'selection'
                           else '当前说明 · 可拖动')
        if (getattr(self, '_display_reply', None) or {}).get('capture_scope') == 'text':
            tip.status.setText('文字回答 · 未看屏幕')
        if getattr(self, '_task_completed', False):
            tip.status.setText('任务已完成 · 可拖动')
        if GlassOverlay._can_observe_task(self):
            tip.status.setText('自动跟进 · 操作后按需分析')
        tip.show()
        self._sync_inline_actions()

    def _on_pipeline_ok(self, d):
        """更新面板说明和任务计划，定位结果留给用户主动使用。"""
        if getattr(self, '_task_paused', False):
            return
        previous = getattr(self, '_task_reply', None) or {}
        action = d.get('current_action') or d.get('label')
        box, old_box = d.get('bbox_norm') or [], previous.get('bbox_norm') or []
        same = bool(action and action == (previous.get('current_action') or previous.get('label'))
                    and len(box) == len(old_box) == 4
                    and max(abs(a-b) for a,b in zip(box,old_box)) <= .02)
        old_goal, count = getattr(self, '_repeated_guidance', ('', 0))
        count = count + 1 if same and old_goal == getattr(self, '_task_goal', '') else int(same)
        self._repeated_guidance = (getattr(self, '_task_goal', ''), count)
        if d.get('automatic_follow') and count >= 2 and d.get('found'):
            # 自动复查连续原地踏步时停止重画同一个框，交还明确的推进与纠错入口。
            d = dict(d, found=False, has_box=False, rect_logical=None, rect_phys=None,
                     current_action=action,
                     bbox_norm=None, visible_actions=[], expects_click=False,
                     say='暂时无法确认这一步的画面变化。若你已经操作好，请点“这步已完成”继续；若位置不对，请在下方反馈。我不会继续反复标记同一位置。')
        if d.get('automatic_follow') and not d.get('task_complete') and not d.get('steps') and previous.get('steps'):
            d = dict(d, steps=previous['steps'], branches=previous.get('branches', []),
                     current_step_index=(previous.get('current_step_index')
                                         if d.get('follow_state') == 'same_step' else None))
        self._clear_inline_answer()
        GlassOverlay._apply_task_reply(self, d)
        mode = getattr(self, '_step_mode', None)
        if mode is not None:
            mode.update_plan()
            request = getattr(getattr(self, '_worker', None), 'task_plan_request', None)
            if request and request['goal'] == mode.goal:
                mode.apply_update(request, d)
        worker = getattr(self, '_worker', None)
        previous_plan = (getattr(self, '_page_plan', None) if getattr(worker, 'keep_current_plan', False)
                         and getattr(worker, 'goal', '') == '下一步' else None)
        prefix = previous_plan[0][:previous_plan[1]+1] if previous_plan else []
        self._page_plan = None
        located = (d.get('has_box') and d.get('found') and len(d.get('rect_logical') or []) == 4
                   and d.get('confidence', 0) >= .5)
        written = d.get('current_action') and d.get('say') and d.get('visible_actions')
        planned_text = written_steps_after(d)
        if (not getattr(self, '_aside_active', False) and not d.get('task_complete')
                and d.get('window_snapshot') and (located or written or planned_text or d.get('control_check')
                                                 or (prefix and d.get('say')))
                and (d.get('current_action') or d.get('expects_click'))):
            first = dict(d, visible_actions=[])
            items = [first]
            for item in (d.get('visible_actions') or [])[:4]:
                items.append(dict(first, current_action=item['action'], label=item['action'],
                                  current_step_index=item.get('step_index'),
                                  say=item.get('instruction') or item['action'],
                                  input_text=item.get('input_text', ''),
                                  completion_condition=item.get('completion_condition', ''),
                                  has_box=bool(item['rect_logical']), rect_logical=item['rect_logical'],
                                  rect_phys=None, bbox_norm=item.get('bbox'),
                                  control_check=None, entry_origin=None,
                                  action_kind=item.get('action_kind', 'operation'),
                                  action_gesture=item['gesture'], expects_click=item['gesture'] == 'click'))
            items.extend(written_steps_after(items[-1]) if len(items) > 1 else planned_text)
            from .control_evidence import DialogCheck, mentions_control
            if len(items) > 1 and isinstance(d.get('control_check'), DialogCheck):
                origin = d['control_check']
                if mentions_control(items[1].get('say') or '', origin.item):
                    items[1]['entry_origin'] = origin
            new_actions = {step_action(item) for item in items}
            history = [unlocated_step(item) for item in prefix if step_action(item) not in new_actions]
            self._page_plan = (history + items, len(history))
        self._push_ai_reply((d.get('say') or '请说明要核对哪一步。')
                            if getattr(worker, 'task_plan_request', None) else _answer_text(d))
        rl = d.get('rect_logical')
        self._clear_arrow()
        self.guide_end('面板显示回答')
        if getattr(self, '_awaiting_completion', False):
            self._answer_window_snapshot = None
            self._follow_version = getattr(self, '_follow_version', 0) + 1
        print(f"  [管线] 找到={d.get('found')} 框={rl} "
              f"（模型 {d.get('latency_ms')}ms / 全程 {d.get('elapsed_ms')}ms）")

    def _on_pipeline_fail(self, msg):
        """失败：把话照原样上屏，**不画框**（旧框已经在这一问开始时清掉了）。

        ★ `ok=False`：这一条不是"回答"，`_history_note` 不许把它当成"你答"回喂。
        """
        if getattr(self, '_task_paused', False):
            return
        self._clear_inline_answer()
        pending = getattr(self, '_request_task', None)
        self._task_reply = pending['reply'] if pending else None
        self._display_reply = None
        self._aside_active = bool(pending)
        self._aside_task = pending
        self._clear_arrow()
        self.guide_end('请求失败')
        self._push_ai_reply(msg, ok=False)
        self._show_unlocated_answer(msg, '需要处理')
        print(f"  [管线] 没成：{msg}")

    def _show_unlocated_answer(self, text, label='当前说明', *, requested=False, avoid_rect=None):
        """以悬浮入口为摆放参照显示文字；不将参照当作识别目标画框。"""
        if not requested and getattr(self, '_follow_mode', 'auto') == 'off':
            return
        x, y, width, height, _ = self._ball_shape()
        self._show_inline_answer({'label': label, 'say': text, 'avoid_rect': avoid_rect}, (x, y, width, height))

    def _apply_task_reply(self, data):
        pending = getattr(self, '_request_task', None)
        relation = data.get('task_relation', 'unknown')
        mode = getattr(self, '_step_mode', None)
        requested_new = getattr(self, '_ai_goal', '').lstrip().startswith(('换个任务', '新任务', '开始新任务', '另一个任务'))
        if pending and (relation == 'new' or requested_new):
            if mode is not None and mode.steps:
                relation = 'aside'
            else:
                relation = 'new'
            if requested_new and relation == 'aside':
                data['say'] = '当前任务仍在进行。结束当前任务后，可以再开始新任务。'
                data['steps'] = []
        self._display_reply = dict(data)
        if pending and data.get('capture_scope') in ('text', 'materials') and not getattr(self, '_ai_goal', '').lstrip().startswith(
                ('换个任务', '新任务', '开始新任务', '另一个任务')):
            relation = 'aside'
        self._aside_active = bool(pending and relation in ('aside', 'unknown'))
        evidenced = bool(not self._aside_active and getattr(self, '_task_goal', '')
                         and confirmed_completion(data))
        self._task_completed = False
        self._awaiting_completion = evidenced
        if pending and relation == 'new':
            GlassOverlay._cancel_screen_interaction(self, clear=True)
            self._follow_mode = 'off'
            self._task_frames = []
            self._help_cache = self._pending_help = None
            previous = getattr(self, '_previous_tasks', [])
            previous.append(pending)
            self._previous_tasks = previous[-5:]
            self._task_goal = self._ai_goal
            self._step_confirmations = (self._ai_goal, [])
            self._step_verifications = (self._ai_goal, {})
            self._task_obstacles = (self._ai_goal, [])
            self._repeated_guidance = ('', 0)
            self._task_capture_scope = data.get('capture_scope') or getattr(self, '_capture_scope', pending['scope'])
        if self._aside_active:
            self._aside_task = pending
            self._task_reply = pending['reply']
        else:
            self._task_reply = dict(data)
            if 'window_snapshot' in data:
                snapshot = data.get('task_window_snapshot', data['window_snapshot'])
                self._follow_window_snapshot = dict(snapshot) if snapshot else None

    def _on_pipeline_finished(self):
        """`run()` 回来了。清引用 = 松开重入护栏。

        ★ 这个槽挂在 `finished` 上而不是 ok/fail 上：`run()` 里的兜底 except 万一
          漏了（或者将来有人加了一条 `return` 早退），ok/fail 就不发 —— 挂在它们
          身上的话护栏会**永久锁死**，用户再也问不了第二句。
        """
        self._worker = None
        self._task_stopping = False
        GlassOverlay._refresh_panel_body(self)
        self._dirty = True
        self._sync_inline_actions()
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.pending_entry is not None:
            QTimer.singleShot(0, mode.finish_pending_entry)

    def stop_pipeline(self):
        """退出时收线程。挂在 `aboutToQuit` 上（见 `apps/sample/run.py`）。

        不等它收敛的后果不是"少收一个线程"：`QThread` 对象被析构时若还在跑，Qt 会
        直接 abort 整个进程 —— 退出码变成崩溃，而不是 0。
        """
        self._closing = True
        dialog = getattr(self, '_model_service_dialog', None)
        if dialog is not None:
            dialog.reject()
        screen = getattr(self, '_screen_interactions', None)
        if screen is not None:
            screen.close()
        runtime = getattr(self, '_delegate', None)
        if runtime is not None:
            runtime.stop()
        GlassOverlay._cancel_voice(self)
        menu = getattr(self, '_scope_menu', None)
        if menu is not None: menu.close()
        self._resume_pending = False
        self._request_epoch = getattr(self, '_request_epoch', 0) + 1
        self._clear_inline_answer()
        controls = getattr(self, '_task_controls', None)
        if controls is not None: controls.close()
        self.hide()
        w = self._worker
        if w is None:
            return
        if callable(getattr(w, 'cancel', None)): w.cancel()
        else: w.requestInterruption()
        if not w.wait(5000):
            _load_pipeline().retire_worker(w)
            self._worker = None
            print('  [管线] 界面和输入已停止，正在等待已取消的网络请求收尾。')

    def _input_submit(self, text, *, feedback=None, task_note=None, automatic_follow=False, locate=False):
        """处理本地控制指令，或按当前范围提交问题。"""
        if getattr(self, '_closing', False):
            return
        user_message = feedback is None and not (automatic_follow or locate)
        if not automatic_follow:
            GlassOverlay._cancel_screen_interaction(self)
            self._auto_invalid_retry = 0
        GlassOverlay._cancel_voice(self)
        command = text.strip(' \t\r\n。！!')
        mode = getattr(self, '_step_mode', None)
        if (feedback is None and mode is not None and mode.steps
                and command.startswith(('换个任务', '新任务', '开始新任务', '另一个任务'))):
            self._append_step_chat('user', text, compact=False)
            self._append_step_chat('ai', '当前任务仍在进行。结束当前任务后，可以再开始新任务。', compact=False)
            return
        if (getattr(self, '_awaiting_completion', False) and not getattr(self, '_aside_active', False)
                and feedback in (None, 'done') and is_step_confirmation(command)):
            return
        plan = getattr(self, '_page_plan', None)
        known = bool(plan and (plan[1] > 0 if command == '上一步' else plan[1] + 1 < len(plan[0])))
        if ((getattr(self, '_follow_mode', 'auto') != 'off' or known)
                and not getattr(self, '_aside_active', False) and feedback in (None, 'done')
                and (plan or getattr(self, '_guidance_stale', False))):
            if command == '上一步' and feedback is None:
                GlassOverlay._page_move(self, -1)
                return
            if feedback == 'done' or is_step_confirmation(command):
                GlassOverlay._page_move(self, 1)
                return
        if feedback == 'finish' or command in ('结束任务','任务完成','整个任务已完成'):
            GlassOverlay._complete_task_by_user(self)
            return
        if command in ('这一步你来','这步你来','后面你来','后续任务你来','继续代办','暂停代办','接回操作'):
            runtime = getattr(self, '_delegate', None)
            if command in ('这一步你来','这步你来','后面你来','后续任务你来'):
                self._start_delegate(command in ('这一步你来','这步你来'))
            elif runtime is not None:
                if command == '接回操作': runtime.takeover()
                elif command == '暂停代办': runtime.pause()
                elif runtime.active and runtime.flow.state == 'paused': runtime.resume()
            return
        if command in ('结束任务', '停止任务', '取消任务'):
            self._end_task()
            return
        if command in ('暂停任务', '先暂停', '等一下'):
            if (not getattr(self, '_task_paused', False)
                    or getattr(self, '_resume_pending', False)):
                self.toggle_pause()
            return
        if command in ('继续任务', '恢复任务') and getattr(self, '_task_paused', False):
            if not getattr(self, '_resume_pending', False):
                self.toggle_pause()
            return
        runtime = getattr(self, '_delegate', None)
        if runtime is not None and runtime.active and runtime.flow.state != 'paused':
            runtime.pause('已暂停代办，先回答你的问题。')
            if self._worker is not None:
                runtime._question = text
                return
        if feedback is None and (command in ('返回上个任务', '回到原任务') or
                (getattr(self, '_aside_active', False) and (command == '继续' or is_step_confirmation(command)))):
            self._resume_previous_task()
            return
        if feedback is None and getattr(self, '_aside_active', False) and command in ('没找到', '不对'):
            text = f'{text}，针对刚才的问题：{self._ai_goal}'
        if getattr(self, '_selecting', False):
            QTimer.singleShot(0, lambda: self.input_box.setPlainText(text))
            print('  [输入框] 请先完成或取消框选，这次没有发出请求')
            return
        paths = ()
        region = None
        if feedback is None and not (automatic_follow or locate):
            attachments = getattr(self, '_atts', None)
            paths = tuple(attachments.paths()) if attachments else ()
            region = getattr(self, '_draft_region', None)
        materials = bool(paths or region is not None)
        if materials:
            visual = region is not None or any(AT.is_image(path) or path.lower().endswith('.pdf') for path in paths)
            cloud_kind = 'materials' if visual else 'text_materials'
        else:
            cloud_kind = 'text' if getattr(self, '_capture_scope', 'window') == 'text' else 'screen'
        if self._worker is None and not self._confirm_cloud_use(cloud_kind):
            QTimer.singleShot(0, lambda: self.input_box.setPlainText(text))
            return
        # 保存有限的本机提问历史，不在控制台打印提问正文。
        s = QSettings(self.SETTINGS_ORG, self.SETTINGS_APP)
        hist = s.value(self.INPUT_KEY) or []
        if isinstance(hist, str):        # 只剩一条时 QSettings 会退化成字符串
            hist = [hist]
        from .records import redact
        hist = redact(list(hist) + [text])
        s.setValue(self.INPUT_KEY, hist[-self.INPUT_KEEP:])
        print('  [输入框] 收到一条提问')

        # ② 重入护栏。★ 注意 `InputBox._submit` 是"先喊 on_submit、再 clear()"，
        #    所以在这儿往输入框里写回文字是白写（紧接着就被 clear 掉）—— 要延到
        #    下一次事件循环才落得住。
        if self._worker is not None:
            QTimer.singleShot(0, lambda: self.input_box.setPlainText(text))
            print("  [输入框] 上一条还在找 —— 这一条没发出去，字已经放回输入框")
            return

        self._task_completed = False
        self._awaiting_completion = False
        if feedback is None and getattr(self, '_task_goal', '') and self._capture_scope != 'text':
            feedback = {'重新查看': 'refresh', '重新判断': 'refresh',
                        '再看看': 'refresh', '继续': 'refresh',
                        '继续任务': 'refresh', '恢复任务': 'refresh',
                        '没找到': 'missing', '不对': 'missing'}.get(text.strip(' 。！!'))
            if is_step_confirmation(text):
                feedback = 'done'
        keep_plan = bool(plan and feedback == 'refresh' and not getattr(self, '_aside_active', False))
        if not (automatic_follow or locate or keep_plan):
            self._page_plan = None
        self._request_task = None
        if feedback:
            if feedback == 'done' and getattr(self, '_aside_active', False):
                # 插问上的“下一步”表示回到原任务，不能替原任务确认旧步骤。
                self._resume_previous_task()
                return
            if feedback == 'done' and not getattr(self, '_aside_active', False):
                confirm_step(self, getattr(self, '_task_reply', None))
            self._aside_active = False
            if task_note is None:
                task_note = feedback_note(getattr(self, '_task_goal', ''),
                                          getattr(self, '_task_reply', None), feedback)
            corrected_goal, corrections = getattr(self, '_task_corrections', ('', []))
            if corrected_goal == getattr(self, '_task_goal', '') and corrections:
                task_note = (task_note or '') + '\n用户对本任务的明确纠正（后续复查继续参考）：\n' + '\n'.join(corrections)
                task_note += '\n先核实这些反馈，重新评估上一建议是否可行；不能只换一种说法重复被否定的操作。'
            task_note = (task_note or '') + progress_note(self)
            missing_goal, missing_count = getattr(self, '_missing_feedback', ('', 0))
            if missing_goal == getattr(self, '_task_goal', '') and missing_count >= 2:
                task_note = (task_note or '') + f'\n用户已反馈{missing_count}次没找到。需要重新核实上一方案是否可行；不要仅重复入口位置。若缺少证据，请问一个具体澄清问题。'
        else:
            old_goal = getattr(self, '_task_goal', '')
            if old_goal and old_goal != text:
                previous_reply = getattr(self, '_task_reply', None) or {}
                saved_aside = getattr(self, '_aside_task', None) if getattr(self, '_aside_active', False) else None
                self._request_task = saved_aside or task_snapshot(
                    old_goal, previous_reply, getattr(self, '_task_capture_scope', None) or self._capture_scope,
                    getattr(self, '_capture_selection', None), confirmed_steps(self),
                    window=getattr(self, '_follow_window_snapshot', None) or previous_reply.get('window_snapshot'),
                    plan=plan, verified=verified_steps(self), obstacles=task_obstacles(self))
                task_note = (f'当前保留的任务目标：{old_goal}\n'
                             f'上一操作建议（未验证）：{self._request_task["reply"].get("say", "")}\n'
                             '请回答本轮问题，并用task_relation区分继续原目标、临时插问或明确新任务。'
                             '插问只解释，不擅自推进或宣布原任务完成。')
                task_note += '\n以下确认记录仅用于继续原任务，明确新任务时不适用：' + progress_note(self)
            else:
                self._task_goal = text
                self._task_frames = []
                self._help_cache = self._pending_help = None
                self._step_confirmations = (text, [])
                self._step_verifications = (text, {})
                self._task_obstacles = (text, [])
                self._repeated_guidance = ('', 0)
                self._task_capture_scope = self._capture_scope
                self._task_reply = None
                task_note = ''
        self._last_feedback = feedback
        self._last_task_note = task_note or ''
        chat_operation = locate or (bool(feedback) and (
            command == FEEDBACK_LABELS.get(feedback) or command in ('下一步', '这步已完成', '没找到', '不对')))

        # ③ 懒加载（理由见 `_load_pipeline`）。放在清屏**之前**：万一管线模块
        #    装不上（sidecar 的路径没了、依赖缺了），屏幕还没被清过，用户看到的
        #    是一句正常的话，而不是闪一下又回来。
        self._task_paused = False
        self._resume_pending = False
        self._remember_target_window()
        context = (getattr(self, '_follow_window_snapshot', None)
                   or (getattr(self, '_task_reply', None) or {}).get('window_snapshot'))
        if feedback and self._capture_scope == 'window' and context:
            from .window_target import follow_context_valid
            target = getattr(self, '_target_window', None)
            root = context.get('root_hwnd')
            related = (target is not None and target.pid == context['pid']
                       and (target.hwnd == context['hwnd'] or bool(root and target.root_hwnd == root)))
            if not related or not follow_context_valid(context):
                self._guidance_stale = True
                self._clear_arrow()
                self.guide_end('等待返回任务窗口')
                self._show_unlocated_answer('请先返回原任务窗口，再点“下一步”。', '等待继续')
                self._sync_task_controls()
                return
        try:
            pipe = _load_pipeline()
        except Exception as exc:                     # noqa: BLE001
            self._ai_goal = text
            self._push_ai_reply(f"后台模块没装上（{type(exc).__name__}），这一问没能发出去。",
                                ok=False, operation_request=text if chat_operation else '')
            return

        #   ★ 2026-10-08：AI 的回答改成**收缩**（`guide_*`，见 `_on_pipeline_ok`）
        #     之后，"收走"不再只是清 `glass.sel`（那一行留着：用户拉框那条路仍然
        #     用它），还要两件事：
        #     · `guide_end("用户")` —— **必须**。不结束的话，拒答腿会**举着旧框**
        #       （与已验收的「拒答无框」直接矛盾）；而"用户开了下一句 ⇒ 上一条
        #     · `_snap_anim()` —— **自污染防线**。`_blank_for_shot` 的清场只对全屏态
        #       有效；展开动画要 520ms，而清屏后 ~60ms 就采集 ⇒ 不等它，上一问的
        #       框环会被拍进这一问的截图。落定后状态 = 全屏 + 无引导。
        #     · 「框选」键落在清屏窗口（最长 30s×重试）里也安全：那时状态与"不空白时
        #       按「框选」"完全相同 ⇒ 走 `begin_select()`，与平时逐位一致，不会被吞掉。
        self.glass.sel = None
        self._clear_arrow()          # 箭头跟着旧框一起走（与 `glass.sel` 同一句的语义）
        if self._guide is not None:
            self.guide_end("用户")
        self._snap_anim()
        self._ai_goal  = text

        # 按句柄取得的独立窗口画面不包含指路面板。只在采集桌面像素前清场。
        blank_for_capture = not materials and self._capture_scope in ('primary', 'screen', 'selection')
        if blank_for_capture:
            self._blank_for_shot()

        previous_frame = context_frame = reuse_location = None
        request_note = self._last_task_note
        location_action = ''
        if locate and plan and self._capture_scope == 'window':
            items, index = plan
            location_action = (items[index].get('current_action') or items[index].get('label') or '').strip()
        if (self._capture_scope == 'window' and not location_action
                and (automatic_follow or locate or feedback == 'missing')):
            from .observation import task_context
            previous_frame, context_frame, evidence = task_context(
                getattr(self, '_task_frames', ()), getattr(self, '_target_window', None))
            if evidence:
                request_note += '\n本任务近期视觉线索，仅作参考，以当前截图为准：\n' + evidence
        if locate and self._capture_scope == 'window':
            reply = getattr(self, '_display_reply', None) or {}
            cache = getattr(self, '_help_cache', None)
            if (reply.get('has_box') and cache and cache.frame and cache.goal == self._task_goal
                    and reply.get('window_snapshot') == cache.snapshot):
                previous_frame = cache.frame
                reuse_location = dict(reply)
        w = pipe.GroundingWorker(text, previous_frame=previous_frame, context_frame=context_frame,
                                 history_note=_history_note(self._ai_thread),
                                 parent=self, capture_scope='materials' if materials else self._capture_scope,
                                 target_window=getattr(self, '_target_window', None),
                                 selection_rect=getattr(self, '_capture_selection', None),
                                 answer_style=getattr(self, '_answer_style', 'brief'),
                                 task_note=request_note,
                                 completed_steps=confirmed_steps(self),
                                 verified_steps=verified_steps(self),
                                 advancing=feedback == 'done',
                                 panel_reply=not locate,
                                 follow_request=automatic_follow,
                                 automatic_follow=automatic_follow and not needs_careful_review(self))
        if not automatic_follow and not materials and self._capture_scope == 'window':
            # 手动提交时输入框可能仍有焦点，继续按之前选定的窗口身份采集。
            w.capture_allow_own_focus = True
        if blank_for_capture:
            w.mark_blanked()
        if materials:
            w.material_paths = paths
            w.material_region = region.toImage() if region is not None else None
            w.draft_region = region
        w.observation_revision = getattr(self, '_observation_revision', 0)
        w.location_requested = locate
        w.location_action = location_action
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.steps and not automatic_follow and not locate:
            w.task_plan_request = mode.make_request('ask', mode.current_key(), text)
        w.chat_operation = chat_operation
        w.keep_current_plan = keep_plan
        w.reuse_location = reuse_location
        w.observation_epoch = self._request_epoch + 1
        w.observation_goal = self._task_goal
        content = getattr(self, 'content', None)
        if user_message and content is not None:
            self._panel_tab = 'chat'
        GlassOverlay._start_grounding_worker(self, w, capture_finished=materials or self._capture_scope == 'text')
        GlassOverlay._refresh_panel_body(self)
        if user_message and content is not None:
            content.stick_to_bottom()
        self._dirty = True

    def _start_grounding_worker(self, worker, *, capture_finished=False):
        self._request_epoch += 1
        epoch = self._request_epoch
        worker.captured.connect(lambda: self._deliver_request(worker, epoch, 'captured'))
        worker.ok.connect(lambda data: self._deliver_request(worker, epoch, 'ok', data))
        worker.fail.connect(lambda message: self._deliver_request(worker, epoch, 'fail', message))
        worker.finished.connect(lambda: self._request_finished(worker))
        self._worker = worker
        self._request_started_at = time.monotonic()
        self._capture_finished = capture_finished
        worker.start()


    def _input_text_changed(self):
        """输入框里的字变了 → 叫醒这一帧。

        只置脏，不在这儿读 `desired_dh()`：真正的拉取在 `_sync_input_box` 里，
        一个代码路径（在这儿也读一次就成了两处，迟早对不上）。
        """
        self._records_message = ''
        self._dirty = True

    def _input_wheel(self, dy):
        """输入框自己滚到头了，把这一格滚轮转交给内容区（滚动链，见 InputBox.wheelEvent）。

        ⚠️ **不要**在这儿判"光标在不在内容区上面"：用户就是把光标停在输入框上转的，
          判了等于把这一格又丢掉。这是"滚到边界往外传"，不是"光标在哪儿滚哪儿"。
        """
        self.content.scroll_by(-dy / 120.0 * scroll_notch_px())
        self._dirty = True

    # ---------- 拖放通道（合仓 P3b 笔 2）----------
    # 入口是两个顶层小窗的四个薄壳（`panel/dropsink.py` + `panel/inputbox.py` 各
    # 转发一份），判定与状态全在这儿 —— 与 Demo 的分工逐条一致。
    # ★ 四个处理器跑在**别的进程的 OLE 拖放循环**里：不许抛异常（护栏在薄壳那边，
    #   见 `dropsink.py` 文件头 ★★，输入框那边同款），也不许在这儿重绘 ——
    #   只改状态位，画是下一条 `_tick` 的事。

    def _sink_drop(self, kind, ev):
        """DropSink 的转发入口（薄壳只认得 kind 字符串）。"""
        self._drop_forward(self.dropsink, kind, ev)

    def _input_drop(self, kind, ev):
        """输入框的转发入口：那一行也是**整块面板**的一部分（W3-7 的用户口径）。"""
        self._drop_forward(self.input_box, kind, ev)

    def _drop_forward(self, src, kind, ev):
        if kind == "enter":
            self._drop_enter(src, ev)
        elif kind == "move":
            self._drop_move(src, ev)
        elif kind == "leave":
            self._drop_leave()
        else:
            self._drop_done(src, ev)

    def _drop_pt(self, src, ev) -> QPointF:
        """这一次拖放的落点 → **覆盖层局部**坐标（`_ball_hit` 吃的那一套）。

        （`src`/`ev` 不参与换算，保留只为四个处理器的调用签名统一。）

        ★ 为什么不读 `ev.position()`（Demo 的做法，`glass_engine.py:2985`）——
          坐标**空间**在 Pro 里有歧义：同一条拖放链上，事件可能落在三种原点不同的
          控件上（DropSink / 输入框的垫底，都在控件原点；或输入框的 viewport，
          原点在 (0, _dy)，差一条 4 像素）。Qt 把它递给谁由命中测试决定，
          **从事件对象反推不出**它在哪个空间 —— 差一条 `_dy` 的表现是"贴着面板
          上沿的一条窄带判错"。（合成事件实测：sendEvent 到 viewport 与到控件
          本身，两种空间的坐标都进得来。）
        ★ 而全局光标没有这个问题：拖放进行中 OLE 每帧都在更新它，它**就是**事件
          坐标的同一来源（Windows 的 IDropTarget 本来就把光标位当投放点）。
          且 `mapFromGlobal` 是全仓库**唯一**的"屏幕 → 覆盖层"通道（钩子事件、
          滚轮、悬停全走它）—— 少一条并行的换算路，就少一处会对不上的地方。
        """
        return QPointF(self.mapFromGlobal(QCursor.pos()))

    def _drop_ok(self, src, ev) -> bool:
        """这一发拖放我们接不接。两道门，都过了才接。

        ① `_frost > 0.001`（面板开着）—— ★ Demo 写的是 `_ball_v >= 0.5 且
           _frost > 0.001`；Pro 里 `_ball_v` 与 `_frost` 同源（磨砂只在面板长满后
           升），拿 `_frost` 一道门等价，而且与输入框豁免/滚轮路由/`_sync_content`
           用的**同一道门**（笔 1 的口径）。
        ② **必须带文件 URL**。★ 这是对 Demo 的一处刻意收紧：D2 的承诺是
           「松手就**加上**」—— 拖一段纯文本过来没有任何可加的东西，亮边亮起却
           什么都不发生 = 假承诺。拖文本到**输入框**那一行不归这里管（输入框只转发
           带 URL 的，纯文本照旧走 Qt 自己那套）。
        """
        if self._frost <= 0.001:
            return False                        # 面板没开着 ⇒ 这一发跟我们无关
        md = ev.mimeData()
        if md is None or not md.hasUrls():
            return False
        return self._ball_hit(self._drop_pt(src, ev))

    @staticmethod
    def _accept_copy(ev):
        """举手：接受这一发，并**钉死 Copy**。"""
        ev.setDropAction(Qt.DropAction.CopyAction)
        ev.accept()

    def _drop_enter(self, src, ev):
        if self._drop_ok(src, ev):
            self._accept_copy(ev)
            self._drop_hot = True
            self._drop_hot_at = time.monotonic()
            if self._refusal:                   # 新一次悬停开始 ⇒ 上次的理由让位
                self._refusal = ""
        else:
            # ★ `DragEnter` 是新一次拖拽的第一条：这里**必须**把 `_drop_hot` 落回
            #   假 —— 落在面板外就说明"这一次不在面板上"，不清的话上一圈亮边会
            #   一直挂着（探针 ⑮ 抓到的就是这个），骗用户"松手就会加上"。
            ev.ignore()
            self._drop_hot = False
        self._dirty = True

    def _drop_move(self, src, ev):
        # 每帧重判：拖出去就撤亮边。不重判 = 亮边挂到超时才掉，用户看着像卡了。
        if self._drop_ok(src, ev):
            self._accept_copy(ev)
            self._drop_hot = True
            self._drop_hot_at = time.monotonic()
        else:
            ev.ignore()
            self._drop_hot = False
        self._dirty = True

    def _drop_leave(self):
        # `QDragLeaveEvent` **没有** position()（探针读到的），所以这条不带 ev。
        self._drop_hot = False
        self._dirty = True

    def _drop_done(self, src, ev):
        """松手：把路径交给附件模型。**收下几个算几个**，其余合计成一句话（W3-8）。"""
        ok = self._drop_ok(src, ev)
        self._drop_hot = False
        self._dirty = True
        if not ok:
            ev.ignore()
            return
        md = ev.mimeData()
        paths = []
        if md is not None:
            for u in md.urls():
                p = u.toLocalFile()
                if p:                           # 非本地 URL（http:// …）没有本地路径
                    paths.append(p)
        added = self._add_material_files(paths)
        if added:
            self._accept_copy(ev)
        else:
            ev.ignore()

    def _add_material_files(self, paths):
        from pathlib import Path
        from .materials import FORMATS
        supported = [path for path in paths if Path(path).suffix.lower() in FORMATS]
        added, why = self._atts.add_many(supported)
        if len(supported) < len(paths):
            why = '部分文件格式暂不支持。' + why
        if added:
            # 新加进来的排在**末尾**，把它滚到看得见的地方 —— 否则用户拖了第 3 个，
            # 条里显示的还是前两个，看着像"没加上"（Demo 原话）。
            self._att_scroll = self._att_scroll_max()
        # 被拒的理由**由模型合计好一句话**再交上来（用户 2026-10-04 拍的「丙」；
        # 只递进来一个文件时回的是 `add()` 那句原话，逐字不变）。全部收下时 = ""。
        # ★ 与 Demo 的唯一不同：它只存不显示（`_last_refusal` 全文件没有读取点）——
        #   Pro 按 W3-8「不许一声不吭」把它画出来（`_paint_refusal`，挂
        #   REFUSAL_HOLD_S 秒）。
        self._refusal = why
        self._refusal_at = time.monotonic()
        self._dirty = True
        return added

    def _keep_top(self):
        """把覆盖层（以及正显示着的两个小窗）压回置顶带最上面。"""
        # 菜单和确认框打开时，不让定时置顶或输入框失焦回调打断弹出交互。
        for name in ('_scope_menu','_cloud_notice','_records_notice','_delegate_notice','_model_service_dialog'):
            popup = getattr(self,name,None)
            if popup is not None and popup.isVisible():
                return
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return
        # 打字期间：不跟输入法抢置顶带
        if self.input_box.hasFocus():
            return
        reassert_topmost(self._hwnd, only_if_needed=True)
        if self.dropsink.isVisible():
            reassert_topmost(int(self.dropsink.winId()), only_if_needed=True)
        if self.content.isVisible():
            reassert_topmost(int(self.content.winId()), only_if_needed=True)
        # 输入框现在是主面板子控件，不再单独创建和置顶原生窗口。
        tip = getattr(self, '_inline_guide', None)
        if tip is not None and tip.isVisible():
            reassert_topmost(int(tip.winId()), only_if_needed=True)
        controls = getattr(self, '_task_controls', None)
        if controls is not None and controls.isVisible():
            reassert_topmost(int(controls.winId()), only_if_needed=True)

    def showEvent(self, ev):
        """让重新显示的覆盖层尽快画出一帧可合成的画面。"""
        super().showEvent(ev)
        self._dirty = True
        if self._waiting_for_gl:
            self.glass.update()

    def _pause_current_request(self):
        """隐藏或暂停时直接作废普通请求，不把该动作误当成恢复代办。"""
        self._task_paused = True
        self._resume_pending = False
        self._request_epoch = getattr(self, '_request_epoch', 0) + 1
        worker = getattr(self, '_worker', None)
        if worker is not None:
            worker.cancel()
        self._restore_after_shot()

    def hideEvent(self, ev):
        """覆盖层消失时，那两个独立小窗得跟着消失。"""
        super().hideEvent(ev)
        mode = getattr(self, '_step_mode', None)
        if mode is not None and mode.active:
            mode.active = False
            self._ball_show_to = 1.0
        watcher = getattr(self, '_search_watch', None)
        if watcher:
            watcher.set_target()
        self._follow_version = getattr(self, '_follow_version', 0) + 1
        self.glass.invalidate_frame()
        GlassOverlay._cancel_screen_interaction(self, clear=True)
        self.content.hide()
        runtime = getattr(self, '_delegate', None)
        if runtime is not None:
            runtime.pause('指路已隐藏，代办保持暂停。')
        GlassOverlay._cancel_voice(self)
        menu = getattr(self, '_scope_menu', None)
        if menu is not None: menu.close()
        if getattr(self, '_worker', None) is not None and not getattr(self, '_task_paused', False):
            self._pause_current_request()
        controls = getattr(self, '_task_controls', None)
        if controls is not None: controls.hide()
        self._clear_inline_answer()
        if getattr(self, "dropsink", None) is not None and self.dropsink.isVisible():
            self.dropsink.hide()
        if getattr(self, "input_box", None) is not None and self.input_box.isVisible():
            self.input_box.hide()

    def closeEvent(self, ev):
        dialog = getattr(self, '_model_service_dialog', None)
        if dialog is not None:
            dialog.reject()
        GlassOverlay._cancel_screen_interaction(self, clear=True)
        watcher = getattr(self, '_search_watch', None)
        if watcher:
            watcher.set_target()
        self.content.close()
        super().closeEvent(ev)
        runtime = getattr(self, '_delegate', None)
        if runtime is not None:
            runtime.stop()
        GlassOverlay._cancel_voice(self)
        menu = getattr(self, '_scope_menu', None)
        if menu is not None: menu.close()
        if getattr(self, '_worker', None) is not None and not getattr(self, '_task_paused', False):
            self._pause_current_request()
        controls = getattr(self, '_task_controls', None)
        if controls is not None: controls.close()
        tip = getattr(self, '_inline_guide', None)
        if tip is not None:
            tip.close()
        if getattr(self, "dropsink", None) is not None:
            self.dropsink.close()
        if getattr(self, "input_box", None) is not None:
            self.input_box.close()

    def _ball_step(self, dt, hot_ball) -> bool:
        """推进球的所有连续量。返回 True 表示这一帧画面变了、需要重绘。

        分成三类：悬停/显形的插值、手势的时间判定、展开进度的推进。
        时间判定一律用 time.monotonic() 而不是帧计数——帧率会变（收缩态才连续重绘），
        按帧计数会让「按住多久算长按」跟着帧率漂。
        """
        moved = False

        tgt = 1.0 if hot_ball else 0.0
        if abs(self._ball_hover - tgt) > 0.01:
            self._ball_hover += (tgt - self._ball_hover) * (1.0 - math.exp(-dt / .045))
            moved = True
        elif self._ball_hover != tgt:
            self._ball_hover = tgt
            moved = True

        if abs(self._ball_show - self._ball_show_to) > 0.01:
            self._ball_show += (self._ball_show_to - self._ball_show) * (1.0 - math.exp(-dt / .040))
            moved = True
        elif self._ball_show != self._ball_show_to:
            self._ball_show = self._ball_show_to
            moved = True

        # 输入区从内容区抢走的高度 dh（第 17 轮）：字多了输入框往上长多少。
        # 写法照抄上面几处那个 `if 离得远就插值 elif 还没到位就吸附` —— 框是**平滑
        # 长高**，不是每折一行就跳 21 像素。
        # 目标 `_dh_target` 由 `_sync_input_box` 每帧从输入框**拉**（拉模型：面板问
        # 控件，控件不做 push 回调）。这里只管缓动 + 夹取。
        # 夹取：上限是**内容区最低高度**倒推的常数，和球在屏幕哪儿无关。
        dh_to = min(self._dh_target, self._dh_max())
        if abs(self._dh - dh_to) > 0.5:
            self._dh += (dh_to - self._dh) * (1.0 - math.exp(-dt / .045))
            moved = True
        elif self._dh != dh_to:
            self._dh = dh_to
            moved = True

        # 空态引导的收起（第 17 轮需求①）。缓动写法照抄上面几处。
        # 它跟着 `_dh` 一起推，两者本来就是同一件事的两半：字进一寸，引导退一寸。
        if abs(self._chips - self._chips_target) > 0.01:
            self._chips += (self._chips_target - self._chips) * (1.0 - math.exp(-dt / .040))
            moved = True
        elif self._chips != self._chips_target:
            self._chips = self._chips_target
            moved = True

        bp = self._ball_bp
        # 长按判定：按住不动超过 LONG_PRESS_MS → 立刻拉出搜索框并进入录音态。
        # 面板已经开着的时候不再判长按，否则「按住面板」会冒出一圈录音呼吸
        if bp is not None and not bp["long"] and not bp["moved"] and self._ball_v < 0.5:
            if (time.monotonic() - bp["t0"]) * 1000.0 >= self.LONG_PRESS_MS:
                bp["long"] = True
                self._ball_v_to   = 0.5
                self._ball_hold_t = 0.0
                moved = True

        # 展开进度。**先推进 v，再处理停顿**——顺序不能反，见下面停顿那段。
        if abs(self._ball_v - self._ball_v_to) > 1e-4:
            # 展开是两段（球→搜索框→面板），收起是一段（面板→球）。
            # 收起也按两段算的话要 2×EXPAND_MS，比展开的第一段还慢一倍，手感发黏。
            span = 2.0 if self._ball_v_to > self._ball_v else 1.0
            step = dt / (span * self.EXPAND_MS / 1000.0)
            if abs(self._ball_v_to - self._ball_v) <= step:
                self._ball_v = self._ball_v_to
            else:
                self._ball_v += step if self._ball_v_to > self._ball_v else -step
            moved = True
        elif self._ball_v != self._ball_v_to:
            # 把飞在 1e-4 以内的小残差**吸附**到目标上。
            #
            # 这一支不是洁癖，是防死锁：上面那个 clamp（`v = v_to`）长在 `> 1e-4` 的
            # 闸门**里面**，所以 v 一旦落进 (0, 1e-4) 这条缝，闸门就整个跳过 —— clamp
            # 再也没机会执行，v 永远差那么一点点到不了目标。而「单击第一段到位后停顿
            # HOLD_MS」那一条判的是 `v == 0.5` **精确相等**，于是停顿永不触发、第二段
            # 永不开始、moved 永远是 False、_dirty 永远不置 —— **动画就此永久停住**。
            #
            # 实测：EXPAND_MS=200、dt=8ms 时 v 冻在 0.499999998282874，hold_t 一直 -1。
            # 真实点击的步长约 0.02，残差落进这条缝的概率约 0.5%，症状是"点了没反应"。
            #
            # 写法照抄本文件 _ball_hover / _ball_show / _btn 三处一直在用的那个模式：
            # `if 离得远就插值  elif 还没到位就吸附`。吸附本身不会让画面动（差不到 1e-4），
            # 但必须报 moved，好让下面那些精确相等的时间判定在这一帧看到终点值。
            self._ball_v = self._ball_v_to
            moved = True

        # 磨砂显现程度。判据是 **v 有没有到顶**，不是 v_to：
        #   长成之前（v < 1）        → 目标 0，面板内部全透明，只有个框
        #   长成之后                  → 目标 1，磨砂升起来（同时 BlurPlate 的窗口
        #                              透明度跟着从 0 到 1，系统那层模糊就这么淡入）
        #   一开始收起（v 往下走）    → 目标 0，磨砂在 FROST_OUT_MS 内让开
        # ★ 合仓批注：上面「同时 BlurPlate 的窗口透明度…」那半**不落地**（红线②，
        #   不真模糊）⇒ 这里驱动的是着色器里那层磨砂视觉（3a 落位、u_frost 门控）。
        # 用 v 而不是 v_to，是为了收起那一段：松手时 v_to 立刻变 0，而 v 还在 1 附近，
        # 按 v_to 判的话磨砂当帧就没了 = 又硬切一下。按 v 判，面板刚开始往回缩的
        # 这 110 毫秒里磨砂还在往外渗，两边叠在一起，看不出接缝。
        #
        # _ball_show_to 那条是框选态：球/面板整体淡出时，磨砂窗口也不能留在那儿。
        frost_to = 1.0 if (self._ball_v >= 1.0 and self._ball_show_to > 0.5) else 0.0
        if abs(self._frost - frost_to) > 1e-4:
            ms   = self.FROST_IN_MS if frost_to > self._frost else self.FROST_OUT_MS
            fstep = dt / (ms / 1000.0)
            if abs(frost_to - self._frost) <= fstep:
                self._frost = frost_to
            else:
                self._frost += fstep if frost_to > self._frost else -fstep
            moved = True

        # 单击：第一段（拉出搜索框）到位后停 HOLD_MS，再进第二段（向上展开）。
        #
        # 停顿从"到位"那一刻开始数，不是从松手那一刻 —— 这是**先推进 v 再处理停顿**
        # 的原因。松手就开数的话，HOLD_MS(150) 比 EXPAND_MS(200) 还短，第一段才走到
        # 七成半计时就到点、目标当场改成 1.0，中间那一下停顿根本不会出现，两段糊成
        # 一条匀速的直线。这正是第一版的行为，肉眼看就是"没什么停顿"。
        #
        # _ball_hold_t 三种取值：<0 = 已松手、还在等第一段到位；>0 = 正在停；0 = 无事
        if self._ball_hold_t < 0.0:
            if self._ball_v == 0.5:
                self._ball_hold_t = self.HOLD_MS / 1000.0
        elif self._ball_hold_t > 0.0:
            self._ball_hold_t -= dt
            if self._ball_hold_t <= 0.0:
                self._ball_hold_t = 0.0
                self._ball_v_to   = 1.0
                moved = True

        # 录音呼吸：长按期间让 u_ball_p 在 0..1 之间来回摆。振荡在这里算，
        # 不丢给着色器——着色器里没有任何时间量，同一输入必须画出同一张图，
        # 否则量测脚本没法对着某一张图说清楚它是什么
        if bp is not None and bp["long"]:
            self._ball_p = 0.5 - 0.5 * math.cos(
                2.0 * math.pi * time.monotonic() / self.REC_BREATH_S)
            moved = True
        elif self._ball_p != 0.0:
            self._ball_p = 0.0
            moved = True

        return moved

    def collapse_panel(self):
        """收起面板回到球。"""
        GlassOverlay._cancel_voice(self)
        menu = getattr(self, '_scope_menu', None)
        if menu is not None: menu.close()
        self._ball_v_to   = 0.0
        self._ball_hold_t = 0.0
        self._dirty       = True

    # ---------- 悬浮球：三种手势 ----------
    # 单独拆成三个函数，而不是塞进事件处理里：量测脚本要直接调它们（构造一个真的
    # QMouseEvent 太绕，而这里的判定才是要测的东西）。
    # ★ 2026-09-23：调用者从三个 Qt 鼠标处理函数换成了 `_on_hook_event`，
    #   **这三个函数一行没改** —— 这正是当初把它们拆出来的回报。

    def _ball_grab(self, pos):
        self._remember_target_window()
        """按下：记住起点、按下时刻、以及抓取偏移。

        抓取偏移不能省：直接用光标位置当球心，球会在按下的一瞬间"跳"到光标正中。
        """
        self._ball_bp = {"p0": pos, "off": self._ball_c - pos,
                         "t0": time.monotonic(), "moved": False, "long": False}
        self._dirty = True

    def _ball_move(self, pos):
        """拖动中：位移超过 slop 才算拖动，之后球跟着光标走（保持抓取偏移）。

        slop 不能省：手抖一两像素就把单击判成了拖动，用户根本点不开面板。
        """
        bp = self._ball_bp
        if bp is None:
            return
        if not bp["moved"] and (pos - bp["p0"]).manhattanLength() >= self.DRAG_SLOP_PX:
            bp["moved"] = True
        if bp["moved"]:
            self._ball_c = pos + bp["off"]
            self._dirty   = True

    def _ball_release(self):
        """松手：按这一手的类型决定做什么。

        四种结局，顺序不能换：
          拖动过      → 夹回屏内（**不吸边**，拖到哪停哪）
          长按过      → 向上展开成完整面板
          面板已开着  → 保持展开，只有外部点击或关闭按钮收起
          其余（单击）→ 先向左拉出搜索框，停 HOLD_MS 再向上展开
        """
        bp = self._ball_bp
        if bp is None:
            return
        self._ball_bp = None
        self._ball_p  = 0.0
        if bp["moved"]:
            # 拖动松手：两态**同一套** —— 只夹回屏内（W2-12），不吸边。
            #
            # ★ 历史（别把吸边加回来）。球态吸边原是 SPEC W2-13 的明文要求：
            #   辅助触控（AssistiveTouch）惯例 + 目标用户（长辈/无障碍）对齐困难。
            #   2026-10-09 用户 live 实测报「球/面板都拖不住」；我们在**补齐上述
            #   全部出处之后重问过一次**，用户仍改判：**拖到哪就停哪，不吸边**。
            #   （zhilu 仓，不在本仓改）。展开态本来就不吸（同段 SPEC：面板一大块，
            #   吸边是抢用户的摆放）—— 现在两态一致。
            self._ball_clamp(self.glass.width(), self.glass.height())
        elif bp["long"]:
            self._ball_v_to = 1.0
        elif self._ball_v >= 0.5:
            self._ball_v_to = 1.0
        else:
            # -1 = 停顿从"第一段到位"开始数，不是从这一刻开始数（见 _ball_step）
            self._ball_v_to   = 0.5
            self._ball_hold_t = -1.0
        self._dirty = True

    # ---------- 鼠标 ----------
    # 这里**没有** mousePressEvent / mouseMoveEvent / mouseReleaseEvent，而且是故意的：
    # 覆盖层永远 WS_EX_TRANSPARENT，Qt 收不到任何鼠标事件，写了也不会被调用。
    # 三个处理函数于 2026-09-23 整体搬到了 `_on_hook_event`（见那边）。
    # 别把鼠标逻辑加回这里 —— 它不会报错，只会静默地永远不生效。
