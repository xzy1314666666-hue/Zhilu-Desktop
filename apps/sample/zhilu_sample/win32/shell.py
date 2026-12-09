"""Win32 外壳：鼠标穿透 / 置顶 / 全局热键 / 屏幕面板物理尺寸。"""
import ctypes
from ctypes import wintypes

from PyQt6.QtCore import QAbstractNativeEventFilter
from PyQt6.QtGui import QGuiApplication, QSurfaceFormat


def is_mouse_activate(event_type, message):
    """识别原生 WM_MOUSEACTIVATE。处理方可让鼠标事件继续投递而保留任务窗口焦点。"""
    return (bytes(event_type) == b'windows_generic_MSG'
            and wintypes.MSG.from_address(int(message)).message == 0x0021)


user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetDoubleClickTime.argtypes = []
user32.GetDoubleClickTime.restype = wintypes.UINT
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL

_ValueNoticeProc = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
                                     wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
user32.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, _ValueNoticeProc,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
user32.SetWinEventHook.restype = wintypes.HANDLE
user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND

gdi32 = ctypes.WinDLL("gdi32")
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
gdi32.GetDeviceCaps.restype = ctypes.c_int

HORZSIZE, HORZRES = 4, 8   # GetDeviceCaps 的索引：面板宽度(mm) / 水平分辨率(px)


def screen_px_per_mm() -> float:
    """屏幕上每毫米有多少逻辑像素。

    用面板自己报的物理尺寸，而不是假定 96dpi：在缩放的显示器上，两者的比值
    会差很多，着色器里的"4 毫米"就不是 4 毫米了。
    """
    hdc = user32.GetDC(None)
    try:
        mm = gdi32.GetDeviceCaps(hdc, HORZSIZE)
        px = gdi32.GetDeviceCaps(hdc, HORZRES)
    finally:
        user32.ReleaseDC(None, hdc)

    if mm <= 0 or px <= 0:
        print("  ⚠️  读不到面板物理尺寸，毫米按 96dpi 近似")
        return 96.0 / 25.4

    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen else 1.0
    if dpr <= 0.0:
        # ★ 2026-10-06（R2(b)）：上面挡了 None、没挡 0 —— 实测 dpr==0 会让下面
        #   的除法抛 ZeroDivisionError（产品的启动路径 renderer.py:51 会踩到）。
        #   Qt 正常恒 ≥1 ⇒ 这是防御分支；回退口径与 None 同路（1.0 = 按 100% 假设），
        #   并照上面"读不到物理尺寸"的形态打印一行。
        print("  ⚠️  屏幕缩放比读到 0，按 100% 近似")
        dpr = 1.0
    return (px / dpr) / mm

GWL_EXSTYLE       = -20
WS_EX_TRANSPARENT = 0x00000020
HWND_TOPMOST      = wintypes.HWND(-1)
SWP_NOSIZE        = 0x0001
SWP_NOMOVE        = 0x0002
SWP_NOACTIVATE    = 0x0010

WM_HOTKEY    = 0x0312
MOD_CONTROL  = 0x0002
MOD_ALT      = 0x0001
MOD_SHIFT    = 0x0004
MOD_NOREPEAT = 0x4000

#   热键从 F 系三组**换回** demo 那套四组，含 `Ctrl+Shift+C 恢复全屏`（HK_EXPAND 归位）。
#   09-25 换 F 系那条理由"Z 是设计软件的「重做」"**仍然存在**——这次是用户带着
#   为什么是**四**组：demo 语义里 C 是独立热键（直接恢复全屏，不管当前什么态），
#   与「框选」的"再按取消/已收缩时展开"三态逻辑不是一回事，保留。
#   ★ 换键只**降概率**、不消故障：IME / 键盘钩子注册的组合 RegisterHotKey 看不见
#   ★★ id 语义按 demo 排：TOGGLE=1 / QUIT=2 / SELECT=3 / EXPAND=4（本仓旧值是
#     TOGGLE=1/SELECT=2/QUIT=3）。合仓 B 段计划红线④逐字警告：「只搬键位不搬 id，
#     run.py 的 dispatch 会全错位」⇒ 两样一起搬；探针全部 import 常量名、不写死数字。
HK_TOGGLE    = 1
HK_QUIT      = 2
HK_SELECT    = 3
HK_EXPAND    = 4
HK_PAUSE     = 5
HK_NEXT      = 6
HK_RECALL    = 7
HK_RELATION  = 8


class SearchValueWatch:
    """只接收当前应用发出的控件值变化通知，回调不含输入内容。"""
    def __init__(self, on_change):
        self.on_change = on_change
        self.callback = _ValueNoticeProc(self._notify)
        self.handle = None
        self.scope = (0, 0)

    def set_target(self, hwnd=0, pid=0):
        if (hwnd, pid) == self.scope:
            return
        if self.handle:
            user32.UnhookWinEvent(self.handle)
            self.handle = None
        self.scope = hwnd, pid
        if hwnd and pid:
            # EVENT_OBJECT_VALUECHANGE，进程外通知，跳过指路自身。
            self.handle = user32.SetWinEventHook(0x800E, 0x800E, None, self.callback, pid, 0, 2)

    def _notify(self, hook, _event, hwnd, object_id, _child, _thread, _time):
        target, _pid = self.scope
        if (hook == self.handle and target and hwnd and object_id in (-4, 0)
                and (hwnd == target or user32.GetAncestor(hwnd, 2) == target)):
            self.on_change()


def key_down(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def double_click_settings():
    # SM_CXDOUBLECLK / SM_CYDOUBLECLK 是以第一次点击为中心的矩形全宽和全高。
    return (user32.GetDoubleClickTime() / 1000,
            user32.GetSystemMetrics(36) // 2, user32.GetSystemMetrics(37) // 2)


def client_animations_enabled():
    enabled = wintypes.BOOL()
    return bool(user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0) and enabled.value)


def set_click_through(hwnd: int, on: bool) -> None:
    """原地切换 WS_EX_TRANSPARENT。"""
    ex  = user32.GetWindowLongPtrW(wintypes.HWND(hwnd), GWL_EXSTYLE)
    new = (ex | WS_EX_TRANSPARENT) if on else (ex & ~WS_EX_TRANSPARENT)
    if new != ex:
        user32.SetWindowLongPtrW(wintypes.HWND(hwnd), GWL_EXSTYLE, new)


def click_through_on(hwnd: int) -> bool:
    """读当前 WS_EX_TRANSPARENT 位。"""
    ex = user32.GetWindowLongPtrW(wintypes.HWND(hwnd), GWL_EXSTYLE)
    return bool(ex & WS_EX_TRANSPARENT)


def reassert_topmost(hwnd: int, *, only_if_needed=False) -> None:
    """任务栏本身是 topmost，会抢 Z 序，需要定期把窗口重新压回去"""
    if only_if_needed and user32.GetWindowLongPtrW(wintypes.HWND(hwnd), GWL_EXSTYLE) & 0x00000008:
        return  # 已置顶时不要周期性重排玻璃层和独立内容窗，避免合成闪烁。
    user32.SetWindowPos(wintypes.HWND(hwnd), HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, on_hotkey):
        super().__init__()
        self._cb = on_hotkey

    def nativeEventFilter(self, eventType, message):
        et = bytes(eventType)
        # 两种 eventType 都匹配：RegisterHotKey 的 hwnd 传 NULL 或传自己的 winId 都能工作
        if et in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
            if msg.message == WM_HOTKEY:
                self._cb(int(msg.wParam))
                return True, 0
        # PyQt6 里必须返回 tuple，返回裸 False 会 TypeError
        return False, 0


def register_hotkeys() -> None:
    # VK 码：Z=0x5A、Q=0x51、X=0x58、C=0x43（同 `z_hotkey_scan.py`）。
    # ★ 表序按 id 排（1/2/3/4），与 demo 键位表逐行同序（`glass_engine.py:1546`）。
    combos = [(HK_TOGGLE, 0x5A, "Ctrl+Shift+Z  显示/隐藏"),
              (HK_QUIT,   0x51, "Ctrl+Shift+Q  退出"),
              (HK_SELECT, 0x58, "Ctrl+Shift+X  框选（再按取消；已收缩时展开回全屏）"),
              (HK_EXPAND, 0x43, "Ctrl+Shift+C  恢复全屏"),
              (HK_PAUSE, 0x50, "Ctrl+Shift+P  暂停/继续当前请求"),
              (HK_NEXT, 0x0D, "Ctrl+Shift+Enter  下一步（保持菜单展开）"),
              (HK_RECALL, 0x52, "Ctrl+Alt+Shift+R  按住看刚才"),
              (HK_RELATION, 0x47, "Ctrl+Alt+Shift+G  拖线问关系")]
    # ★★ 2026-09-25 更正：这里原写「退出/框选/恢复这条链上的热键必须全部注册成功，
    #    缺一个用户就可能被**卡在收缩态里出不来**（窗口永远不取焦点，收不到键盘 Esc）」——
    #    **整句假，前提不成立**。逐步核过四种注册失败组合，没有一种能让人卡住：
    #    收缩态**只能由「框选」那个键进**（`begin_select` 的唯一调用者是
    #    `toggle_select`，`toggle_select` 的唯一调用者是热键回调），
    #    而那个键自己就是出口 ⇒ 它要是没注册上，人**根本进不去**收缩态。
    #    ⇒ 注册失败的代价不是"卡住"，是"那个功能没了"——见下面那句的逐条精化。
    #    （2026-10-10 补正：上面"唯一调用者=热键回调"这一环，P4a 托盘落地后成了
    #     两个 —— 托盘的「框选」项走同一个 `do_action` ⇒ 它也是调用者。
    #     结论不变反而更强：出口更多了，更卡不住。）
    failed = []
    registered = set()
    for hk_id, vk, label in combos:
        alt = MOD_ALT if hk_id in (HK_RECALL, HK_RELATION) else 0
        if not user32.RegisterHotKey(None, hk_id, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT | alt, vk):
            err = ctypes.get_last_error()
            hint = "（被其它程序占用了）" if err == 1409 else ""
            print(f"  ⚠️  热键注册失败: {label}  err={err} {hint}")
            failed.append(label)
        else:
            registered.add(hk_id)
    if failed:
        print(f"  ⚠️  注册失败的键：{failed}")
        # ★ 2026-09-25 精化：这里原是一句「以下操作在界面上没有别的入口，注册失败就等于
        #   不可用」。**只对一半为真** —— 别整句推翻，也别跟前一段并成一句改：
        #     「显示/隐藏」：真。`setVisible` 在产品代码里只有热键那一处调用；
        #                   唯一的鼠标"收起"是把面板收回成球，不是隐藏覆盖层。
        #     「框选」    ：真。同上，`begin_select` 只有热键这一个调用者。
        #     「退出」    ：**假**。屏幕顶部正中的 ✕ 药丸就是鼠标入口，
        #                   全屏态、收缩态都能点（`overlay.py` 的 ✕ 判定只被
        #                   `if self._selecting` 挡着，与收缩进度无关）。
        # ★ 2026-10-07（P4a）再改一处：上面「没有别的入口」**从这一刀起不再成立** ——
        #   「在**覆盖层上**没有别的入口 ⇒ 兜底是托盘」，因为「入口数」变了、
        #   「为什么需要兜底」没变（`setVisible` 依旧只有一处调用，托盘走的也是它）。
        print( "     其中「显示/隐藏」和「框选」在**覆盖层上**没有别的入口 ——"
               "它们的兜底是**系统托盘**（`win32\\tray.py`，P4a）：托盘在 ⇒ 功能还在；"
               "只有启动时也打印过「系统托盘不可用」，这两个功能才是真的没了"
               "（`env_probe` 的前置闸门量得到前一半，"
               "量不到「组合被 IME / 键盘钩子占了」那后一半）。")
        print( "     「退出」**有**别的入口：屏幕顶部正中那个 ✕ 药丸照样能退，托盘菜单里也有一项。")
        print( "     「恢复全屏(C)」**有**等效入口：「框选」键在收缩态下按一次就展开"
               "（三态逻辑），托盘的「框选」项同理。")
    return registered


def unregister_hotkeys() -> None:
    for hk_id in (HK_TOGGLE, HK_QUIT, HK_SELECT, HK_EXPAND, HK_PAUSE, HK_NEXT, HK_RECALL, HK_RELATION):
        user32.UnregisterHotKey(None, hk_id)


def make_gl_format() -> QSurfaceFormat:
    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    # 关键：不设 alpha 缓冲，backing store 会退化成无 alpha 的 systemFormat() → 整屏黑
    fmt.setAlphaBufferSize(8)
    fmt.setDepthBufferSize(0)
    fmt.setStencilBufferSize(0)
    return fmt
