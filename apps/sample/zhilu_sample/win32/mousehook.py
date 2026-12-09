"""全局低级鼠标钩子（WH_MOUSE_LL）：覆盖层永远穿透，鼠标输入改从这里来。"""
import ctypes
import threading
import time
from ctypes import wintypes
from . import DELEGATE_INPUT_MAGIC

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_MOUSE_LL = 14
HC_ACTION = 0

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020B, 0x020C
WM_MOUSEHWHEEL = 0x020E

# 我们**会**考虑吞掉的消息。其余一律放行，连判都不判。
BUTTON_MSGS = frozenset((
    WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN, WM_RBUTTONUP,
    WM_MBUTTONDOWN, WM_MBUTTONUP, WM_XBUTTONDOWN, WM_XBUTTONUP,
))

IDC_CROSS = 32515        # 十字光标（框选态用）

# 自检注入的签名，塞进 MOUSEINPUT.dwExtraInfo。见 inject_liveness_probe()。
# 取一个显眼的魔数：万一有别的程序也在塞 dwExtraInfo，撞上的概率可以忽略。
SELF_MAGIC = 0x5A4C5548          # "ZLUH"

MOUSEEVENTF_MOVE = 0x0001


class MSLLHOOKSTRUCT(ctypes.Structure):
    """`WH_MOUSE_LL` 回调 lParam 指向的东西。x64 下 sizeof 应为 32（已实测）。"""
    _fields_ = [("pt", wintypes.POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", wintypes.WPARAM)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                              wintypes.WPARAM, wintypes.LPARAM)


# --- SendInput 的最小定义：只为了自检注入（见 inject_liveness_probe）---------
# 验证脚手架。两份都短，且 sizeof(INPUT)==40 由 env_probe 实测钉住过。
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", wintypes.WPARAM)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


INPUT_MOUSE = 0
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC,
                                     ctypes.c_void_p, wintypes.DWORD]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                  wintypes.WPARAM, wintypes.LPARAM]
# ★ GetModuleHandleW 在 kernel32 里（不在 user32）。全局钩子的 hMod 必须非空，
#   传 0 会失败（err=1428）。踩过一次。
kernel32.GetModuleHandleW.restype = ctypes.c_void_p
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.SetCursor.argtypes = [ctypes.c_void_p]
user32.SetCursor.restype = ctypes.c_void_p
user32.LoadCursorW.restype = ctypes.c_void_p
user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

# ---------------------------------------------------------------------------
# 模块状态。回调跑在装钩子的线程（＝ Qt 主线程）上，所以这些字段不需要锁。
# ---------------------------------------------------------------------------
_hook = 0                 # HHOOK
_proc = None              # ★ 必须钉住：ctypes 回调被 GC = 系统跳进已释放内存 = 崩溃
_cb = None                # 用户回调 (msg, x, y) -> bool（True = 吞掉）
_last_pt = None           # 最近一次事件的**物理**坐标
_seen = 0                 # 回调一共被调到几次
_swallowed = 0
_cross = None             # 十字光标句柄的缓存（None = 还没取过）

# ★ 用户回调抛异常的次数 + 第一次的原文。
#   为什么必须记：下面 `_hook_proc` 的兜底 `except` 会把**任何**异常变成"放行"。
#   放行本身是安全的选择（总比拖垮全系统鼠标好），但它**没有任何痕迹** ——
#   用户看到的是"球突然点不动了"，而我们连"回调里炸过"都不知道。
#   2026-09-23 加：`v2_click_probe` 的 F3 就是从这个盲区里冒出来的。
_exc_count = 0
_exc_first = None

# ★ `SetWindowsHookExW` 成功过几次。
#   为什么句柄不够用：**Windows 会复用句柄值**，所以"拆了又装、拿回同一个数"
#   在句柄上是看不出来的。而重装有一个**真实的空窗**（`UnhookWindowsHookEx` 之后、
#   新的生效之前），落在空窗里的鼠标事件会**绕过我们的回调直接送给下层窗口**
#   —— 一次点击的"按下"和"抬起"被拆到空窗两边，用户看到的就是"点了球，
#   球下面那个程序却收到了点击"。计数器才说得清这件事发生没发生。
_install_count = 0

# ★ 诊断用的事件记录器。**默认 None（关着）**；验证脚本在关键那一发前后打开。
#   为什么要它：`seen` 只告诉我们"钩子被调了几次"，说不出**是哪几发** —— 而
#   "一次点击的按下/抬起里少了一发"这件事，只有把消息号列出来才看得见。
#   常开是**不行**的：钩子回调做多余的事会拖慢全系统鼠标，拖过头还会触发
#   `LowLevelHooksTimeout`（那时系统静默摘钩子）。
#
#   ★★ 2026-09-23 补洞：记的是**字典**，而且**在函数最开头就 append**。
#     原来记的是五元组、append 在 `nCode != HC_ACTION` 那条早退**之后** ——
#     于是走那条路的事件**既不进 `_seen`、也不留痕**，而它恰恰好是"原样放行给
#     下层窗口"。`v2_click_probe` 的 F3 红起来时读数是「钩子只看到抬起、没看到按下，
#     按下却到了背后窗口」—— **这个读数跟"走了早退那条路"长得一模一样**，
#     而量具看不见那条路。这就是「读数是量具的性质」那条纪律的又一次实例：
#     不是现象诡异，是尺子缺一格。
#     现在每条都带 `n`(nCode) / `flags` / `mt`(系统事件时间) / `t`(perf_counter)。
_trace = None
MSG_NAMES = {0x0200: "MOUSEMOVE", 0x0201: "LBUTTONDOWN", 0x0202: "LBUTTONUP",
             0x0204: "RBUTTONDOWN", 0x0205: "RBUTTONUP", 0x0207: "MBUTTONDOWN",
             0x0208: "MBUTTONUP", 0x020A: "MOUSEWHEEL"}

LLMHF_INJECTED = 0x00000001        # `flags` 位：这一发是注入的（不是真鼠标）


# ★ `inject_liveness_probe()` 一共打过几发。
#   为什么要记：这个函数也用 `SendInput`，而它**和钩子跑在同一个线程上**。
#   "从装钩子的线程注入"正是本模块已知的失败模式（见文件头），所以
#   "自检本身有没有在关键那一发附近开火"必须是个能读出来的数，不能靠猜。
_probe_count = 0
_probe_ms = []            # 每发自检注入的 SendInput 耗时（毫秒）。诊断用。


def trace_on() -> list:
    """打开事件记录器，返回那个 list（边记边看）。"""
    global _trace
    _trace = []
    return _trace


def trace_off():
    """关掉记录器，返回记下来的内容。"""
    global _trace
    t, _trace = _trace, None
    return t


def _hook_proc(nCode, wParam, lParam):
    """低级鼠标钩子本体。**必须极短、绝不抛异常。**

    ★ 抛异常出去会打断整条输入链：轻则全系统鼠标卡顿，重则 Windows 在
      `LowLevelHooksTimeout`（默认 300ms）后**静默摘掉钩子**，而且不报错。
      所以这里一律兜住，兜不住就当"放行"处理 —— 放行最多是"没吞到"，
      比拖垮用户的鼠标好得多。

    ★★ 记录器的那次 append **必须在这里、`try` 之前**：它是唯一能看见
      「nCode 异常」和「函数被调过但中途早退」的地方。放到后面就等于
      "只在一切正常时才留痕" —— 那种量具查不出异常。
    """
    global _last_pt, _seen, _swallowed, _exc_count, _exc_first
    # ---- 留痕（默认关着；关着时开销就是一次 `is not None`）----
    rec = None
    if _trace is not None:
        rec = {"n": int(nCode), "msg": int(wParam), "pt": None, "mine": None,
               "flags": None, "mt": None, "md": None, "swallow": None,
               "t": time.perf_counter()}
        _trace.append(rec)
    try:
        if nCode != HC_ACTION:
            # nCode < 0 时必须原样往下传（文档明确要求）
            # ★ 这里**原样放行**，所以下层窗口会收到这一发 —— 与"钩子没被调到"
            #   在下游看起来完全一样。记录器里它是一条 `n != 0` 的孤条。
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
        msg = int(wParam)
        pt = (int(ms.pt.x), int(ms.pt.y))
        mine = (int(ms.dwExtraInfo) == SELF_MAGIC)
        delegated = int(ms.dwExtraInfo) == DELEGATE_INPUT_MAGIC and bool(int(ms.flags) & LLMHF_INJECTED)

        _seen += 1
        if not mine:
            # ★ 自检注入的事件**不更新** `_last_pt`：它是 ±1 像素的抖动，
            #   记进来会让"钩子最后报的位置"比真实光标偏 1~2 像素。
            _last_pt = pt

        # 只对"可能要吞"的消息去问回调。横向滚轮等其余消息一律直接放行 ——
        # 少一次 Python 调用，就是少一分拖慢全系统鼠标的风险。
        # ★ 2026-10-07（合仓 P3）：白名单加 WM_MOUSEWHEEL —— 面板内容区的滚动需要
        #   它（此前该常量存在、但从不送达回调）。`mouseData` 高 16 位是**有符号**
        #   delta，原样当第 4 个参数给回调，提取归调用方（产品那侧的口径注释见
        #   `overlay._on_hook_event`；本层不解释它的含义）。
        # ★ 自检注入（mine）也直接放行、**不进回调**：它只是用来确认"钩子还活着"，
        #   进去的话会在用户拖球拖到一半时把球抖 1~2 像素。
        swallow = False
        # 代办输入只更新位置与活性，不触发指路自己的球、退出药丸和目标点击跟进。
        if not mine and not delegated and (msg in BUTTON_MSGS or msg in (WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_MOUSEHWHEEL)):
            swallow = bool(_cb and _cb(msg, pt[0], pt[1], int(ms.mouseData)))
            if swallow:
                _swallowed += 1

        if rec is not None:
            rec["pt"] = pt
            rec["mine"] = mine
            rec["flags"] = int(ms.flags)
            rec["mt"] = int(ms.time)
            rec["md"] = int(ms.mouseData)
            rec["swallow"] = swallow

        if swallow:
            return 1                          # 非 0 = 吞掉，不再往下传
        return user32.CallNextHookEx(None, nCode, wParam, lParam)
    except Exception as e:                    # noqa: BLE001
        # ★ 这里**不打印**：钩子回调里做 I/O 会拖慢全系统鼠标，而拖慢触发
        #   `LowLevelHooksTimeout` 之后系统会**静默摘掉钩子** —— 那就是拿一个
        #   小故障换一个大故障。只计数、只留第一次的原文，让调用方去报。
        _exc_count += 1
        if _exc_first is None:
            _exc_first = repr(e)
        return user32.CallNextHookEx(None, nCode, wParam, lParam)


def install(cb) -> bool:
    """装全局低级鼠标钩子。`cb(msg, x, y, data) -> bool`，返回 True 表示吞掉这一发。

    `data` = `MSLLHOOKSTRUCT.mouseData` 原样（滚轮消息里高 16 位是有符号 delta；
    其余消息恒 0）。

    ★ 回调**跑在主线程的消息泵里**：必须快、不许抛、不许重绘。
      要改界面状态就只改状态位，让下一次 `_tick` 去画。

    返回 False ⇒ 钩子装不上，**球的鼠标输入完全没有**（桌面仍然安全）。
    调用方必须把这件事**大声报出来**，不能静默。
    """
    global _hook, _proc, _cb, _install_count
    if _hook:
        return True
    ctypes.set_last_error(0)
    _cb = cb
    _proc = HOOKPROC(_hook_proc)              # 模块级钉住，防 GC
    h = user32.SetWindowsHookExW(WH_MOUSE_LL, _proc,
                                 kernel32.GetModuleHandleW(None), 0)
    if not h:
        _hook, _proc, _cb = 0, None, None
        return False
    _hook = int(h)
    _install_count += 1
    return True


def uninstall() -> None:
    """摘掉钩子。进程退出时系统也会自动摘，但显式摘更干净。"""
    global _hook, _proc, _cb
    if _hook:
        user32.UnhookWindowsHookEx(ctypes.c_void_p(_hook))
    _hook, _proc, _cb = 0, None, None


def is_installed() -> bool:
    return bool(_hook)


def last_pt():
    """最近一次事件的**物理**坐标（没收到过就是 None）。启动自检用。"""
    return _last_pt


def seen() -> int:
    """回调累计被调到几次。"""
    return _seen


def swallowed() -> int:
    return _swallowed


def installs() -> int:
    """`SetWindowsHookExW` 一共成功过几次。

    ★ 判"这一段时间里钩子有没有被拆了又装"**必须用这个数，不能用句柄比大小** ——
      Windows 会复用句柄值，"拆了又装拿回同一个数"是可能的，那时句柄看起来没变。
      而重装中间有一个空窗，落在空窗里的事件会绕过回调直接送到下层窗口。
    """
    return _install_count


def exceptions() -> tuple:
    """用户回调里抛过几次异常，以及第一次的原文。`(次数, repr 或 None)`。

    ★ 抛异常 = 那一发被**静默放行**。这是 `_hook_proc` 有意选的兜底（宁可漏吞，
      不能拖垮全系统鼠标），但**没有痕迹**就等于"球突然点不动且毫无线索"。
      所以调用方要把它当成一件**要报出来的事**，不能让它烂在计数里。
    """
    return _exc_count, _exc_first


def cursor_physical():
    """真实光标的物理位置（Win32 真值，不经过 Qt）。"""
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return (p.x, p.y)


def injections() -> int:
    """`inject_liveness_probe()` 打过几发。"""
    return _probe_count


def probe_times() -> list:
    """每一发自检注入的 `SendInput` 耗时（毫秒），按发生顺序。

    ★ 这个数是**产品自己**在关键路径上的停顿：它跑在 `_tick` 里、也就是主线程。
      一个 1000ms 的读数就是"界面卡了一秒"，而且卡住期间钩子回调也叫不动
      （回调要跑在主线程上）—— 那期间用户的真实点击会被原样放行。
    """
    return list(_probe_ms)


def inject_liveness_probe() -> int:
    """打一发**带签名、净位移为零**的注入，用来直接确认钩子还活着。"""
    base = _seen
    global _probe_count
    _probe_count += 1
    arr = (INPUT * 2)(
        INPUT(INPUT_MOUSE, _INPUTUNION(
            mi=MOUSEINPUT(1, 0, 0, MOUSEEVENTF_MOVE, 0, SELF_MAGIC))),
        INPUT(INPUT_MOUSE, _INPUTUNION(
            mi=MOUSEINPUT(-1, 0, 0, MOUSEEVENTF_MOVE, 0, SELF_MAGIC))),
    )
    # ★ **不等它**：等就等于把主线程又堵回去了。`base` 是注入**前**读的，
    #   所以异步不影响调用方那套"过几拍再看 `seen` 涨没涨"的判法
    #   （它本来就留了 `HOOK_STRIKES` 拍的余量）。
    threading.Thread(target=_send_probe_async, args=(arr,), daemon=True).start()
    return base


def _send_probe_async(arr) -> None:
    """工作线程里那一发自检注入。见 `inject_liveness_probe` 里"为什么"。"""
    t0 = time.perf_counter()
    user32.SendInput(2, arr, ctypes.sizeof(INPUT))
    _probe_ms.append(round((time.perf_counter() - t0) * 1000.0, 2))


def set_cross_cursor() -> None:
    """把光标设成十字（框选态用）。框选态每次移动都会调它。 ★ 2026-10-10：拖动/框选的移动已改为**放行**（原来吞掉），本调用保留 —— 放行后光标形状多半由下层窗口的 WM_SETCURSOR 说了算，本函数是否还有 可见效果随之变成**未实测**（老账见下）。"""
    global _cross
    if _cross is None:
        _cross = user32.LoadCursorW(None, ctypes.c_void_p(IDC_CROSS)) or 0
    if _cross:
        user32.SetCursor(ctypes.c_void_p(_cross))
