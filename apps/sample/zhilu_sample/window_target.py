"""只读取目标窗口身份和物理边界，不截图、不改变前台窗口。"""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import os
from ntpath import basename

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)

@dataclass(frozen=True)
class WindowRef:
    hwnd: int
    pid: int
    root_hwnd: int = field(default=0, compare=False)


class Windows:
    def __init__(self):
        self.user = ctypes.WinDLL('user32', use_last_error=True)
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        for name in ('IsWindow', 'IsWindowVisible', 'IsIconic', 'IsWindowEnabled'):
            getattr(self.user, name).argtypes = [wintypes.HWND]
        self.user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.GetWindow.argtypes = [wintypes.HWND,wintypes.UINT]
        self.user.GetWindow.restype = wintypes.HWND
        self.user.WindowFromPhysicalPoint.argtypes = [wintypes.POINT]
        self.user.WindowFromPhysicalPoint.restype = wintypes.HWND
        self.user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetAncestor.restype = wintypes.HWND
        self.user.EnumWindows.argtypes = [_EnumWindowsProc,wintypes.LPARAM]
        self.dwm = ctypes.WinDLL('dwmapi')
        self.dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        self.dwm.DwmGetWindowAttribute.restype = ctypes.c_long
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                           ctypes.POINTER(wintypes.DWORD)]
        self.kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    def foreground(self): return int(self.user.GetForegroundWindow() or 0)

    def title(self, hwnd):
        buffer = ctypes.create_unicode_buffer(180)
        self.user.GetWindowTextW(hwnd, buffer, len(buffer))
        return buffer.value

    def top_window_at(self, x, y):
        child = self.user.WindowFromPhysicalPoint(wintypes.POINT(x, y))
        return int(self.user.GetAncestor(child, 2) or 0) if child else 0

    def pid(self, hwnd):
        pid = wintypes.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def executable(self, pid):
        """只返回进程文件名，避免把用户的安装路径交给更上层。"""
        process = self.kernel.OpenProcess(0x1000, False, pid)
        if not process:
            return ''
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if self.kernel.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                return basename(buffer.value).casefold()
            return ''
        finally:
            self.kernel.CloseHandle(process)

    def usable(self, hwnd):
        return bool(self.user.IsWindow(hwnd) and self.user.IsWindowVisible(hwnd) and not self.user.IsIconic(hwnd))

    def enabled(self, hwnd):
        return bool(self.user.IsWindowEnabled(hwnd))

    def desktop(self, hwnd):
        name = ctypes.create_unicode_buffer(256)
        self.user.GetClassNameW(hwnd, name, len(name))
        return name.value in ('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd')

    def tooltip(self, hwnd):
        name = ctypes.create_unicode_buffer(256)
        self.user.GetClassNameW(hwnd, name, len(name))
        return name.value.lower() == 'tooltips_class32'

    def rect(self, hwnd):
        bounds = wintypes.RECT()
        # DWM 可见框为物理坐标，不含 GetWindowRect 的不可见调整大小边缘。
        result = self.dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(bounds), ctypes.sizeof(bounds))
        if result != 0 and not self.user.GetWindowRect(hwnd, ctypes.byref(bounds)):
            raise ValueError('无法读取目标窗口位置')
        return bounds.left, bounds.top, bounds.right - bounds.left, bounds.bottom - bounds.top

    def owned_by(self, hwnd, owner):
        seen = set()
        while hwnd and hwnd not in seen:
            seen.add(hwnd)
            hwnd = int(self.user.GetWindow(hwnd,4) or 0)
            if hwnd == owner:
                return True
        return False

    def root_owner(self, hwnd):
        """沿同进程 owner 链找任务主窗口；不同文档窗口不因 PID 相同就合并。"""
        pid, seen = self.pid(hwnd), set()
        while hwnd and hwnd not in seen:
            seen.add(hwnd)
            owner = int(self.user.GetWindow(hwnd, 4) or 0)
            if not owner or self.pid(owner) != pid:
                return hwnd
            hwnd = owner
        raise ValueError('无法核实窗口归属')

    def owned_popups(self, hwnd):
        """只列当前窗口可见、同进程、owner 链相属的窗口，顺序为从后到前。"""
        pid = self.pid(hwnd)
        left,top,width,height = self.rect(hwnd)
        result, errors = [], []
        @_EnumWindowsProc
        def collect(child, extra):
            try:
                if (child != hwnd and self.pid(child) == pid and Windows.usable(self,child)
                        and self.owned_by(child,hwnd)
                        and not self.tooltip(child)):
                    x,y,w,h = self.rect(child)
                    if w > 0 and h > 0 and x < left+width and left < x+w and y < top+height and top < y+h:
                        result.append({'hwnd':int(child),'pid':pid,'rect':[x,y,w,h]})
                return True
            except (ValueError,OSError):
                errors.append(True)
                return False
        if not self.user.EnumWindows(collect,0) or errors:
            raise ValueError('无法核实当前窗口的弹出菜单，请重新查看')
        return list(reversed(result))

    def menu_layer(self, hwnd, root):
        """为 UIA 已从任务窗口读到的同线程菜单核对独立原生窗口。"""
        if (not hwnd or hwnd == root or not self.usable(hwnd) or self.pid(hwnd) != self.pid(root)
                or self.user.GetWindow(hwnd, 4)
                or self.user.GetWindowThreadProcessId(hwnd, None)
                != self.user.GetWindowThreadProcessId(root, None)):
            return None
        name = ctypes.create_unicode_buffer(180)
        self.user.GetClassNameW(hwnd, name, len(name))
        if name.value != '#32768' and not (name.value.startswith('Qt') and 'QWindowPopup' in name.value):
            return None
        return {'hwnd': hwnd, 'rect': list(self.rect(hwnd))}


_api = None


def api_instance():
    global _api
    if _api is None: _api = Windows()
    return _api


def foreground_target(*, api=None, own_pid=None):
    api = api or api_instance()
    hwnd = api.foreground()
    own_pid = os.getpid() if own_pid is None else own_pid
    pid = api.pid(hwnd) if hwnd else 0
    if not hwnd or not pid or pid == own_pid or not api.usable(hwnd) or api.desktop(hwnd):
        return None
    root = api.root_owner(hwnd) if hasattr(api, 'root_owner') else 0
    return WindowRef(hwnd, pid, root)


def _transient_focus_over_visible_target(api, foreground, hwnd):
    """小窗切换时可能暂失前台，或由同应用的提示接到焦点。"""
    if foreground and not api.desktop(foreground) and not (
            api.pid(foreground) == api.pid(hwnd) and api.tooltip(foreground)):
        return False
    x, y, w, h = api.rect(hwnd)
    return any(api.top_window_at(x + w * part // 4, y + h // 2) == hwnd
               for part in (2, 1, 3))


def target_rect(ref, *, api=None, allow_own_focus=False, step_request=False):
    api = api or api_instance()
    foreground = api.foreground()
    if (ref is None or not api.usable(ref.hwnd) or api.pid(ref.hwnd) != ref.pid
            or (foreground != ref.hwnd and not (
                (allow_own_focus and foreground and api.pid(foreground) == os.getpid())
                or (step_request and _transient_focus_over_visible_target(api, foreground, ref.hwnd))))):
        raise ValueError('请切回要询问的窗口，再向指路提问；桌面和任务栏请选择当前屏幕')
    if ref.root_hwnd and (api.pid(ref.root_hwnd) != ref.pid or api.root_owner(ref.hwnd) != ref.root_hwnd):
        raise ValueError('目标窗口归属发生变化，请重新查看')
    rect = api.rect(ref.hwnd)
    if rect[2] <= 0 or rect[3] <= 0:
        raise ValueError('目标窗口没有可截图的区域')
    return rect


def popup_snapshot(ref, *, api=None):
    return (api or api_instance()).owned_popups(ref.hwnd)


def snapshot_valid(snapshot, *, api=None, own_pid=None, check_popups=True):
    """只校验窗口身份、前台归属与边界；指路自身获得焦点不视为目标切换。"""
    api = api or api_instance()
    own_pid = os.getpid() if own_pid is None else own_pid
    try:
        hwnd, pid, rect = snapshot['hwnd'], snapshot['pid'], tuple(snapshot['rect'])
        if not api.usable(hwnd) or api.pid(hwnd) != pid:
            return False
        foreground = api.foreground()
        if foreground != hwnd and (not foreground or api.pid(foreground) != own_pid) and not (
                snapshot.get('step_request') and _transient_focus_over_visible_target(api, foreground, hwnd)):
            return False
        if tuple(api.rect(hwnd)) != rect:
            return False
        if 'title' in snapshot and api.title(hwnd) != snapshot['title']:
            return False
        root = snapshot.get('root_hwnd')
        if root and (api.pid(root) != pid or api.root_owner(hwnd) != root):
            return False
        if check_popups and 'popups' in snapshot:
            layers = api.owned_popups(hwnd)
            marker = snapshot.get('marker_rect')
            if marker:
                x, y, w, h = marker
                def relevant(layer):
                    px, py, pw, ph = layer['rect']
                    return px < x+w and x < px+pw and py < y+h and y < py+ph
                if [p for p in layers if relevant(p)] != [p for p in snapshot['popups'] if relevant(p)]:
                    return False
            elif layers != snapshot['popups']:
                return False
        if check_popups and any(api.menu_layer(item['hwnd'], hwnd) != item
                                for item in snapshot.get('menu_layers', ())):
            return False
        return True
    except (KeyError, TypeError, ValueError, OSError):
        return False


def _belongs_to_task(hwnd, snapshot, api):
    if not hwnd or api.pid(hwnd) != snapshot['pid'] or not api.usable(hwnd):
        return False
    root = snapshot.get('root_hwnd')
    if root:
        return api.pid(root) == snapshot['pid'] and api.root_owner(hwnd) == root
    target = snapshot['hwnd']
    return bool(hwnd == target or (hasattr(api, 'owned_by') and
                (api.owned_by(hwnd, target) or api.owned_by(target, hwnd))))


def task_window_at(snapshot, x, y, *, api=None):
    """按物理落点核对窗口归属，覆盖任务窗口的其他应用不会触发跟进。"""
    api = api or api_instance()
    try:
        hit = api.top_window_at(x, y)
        if _belongs_to_task(hit, snapshot, api):
            return True
        return bool(api.pid(snapshot['hwnd']) == snapshot['pid'] and any(
            layer['hwnd'] == hit and api.menu_layer(hit, snapshot['hwnd']) == layer
            for layer in snapshot.get('menu_layers', ())))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def follow_context_valid(snapshot, *, api=None, own_pid=None):
    """点击后的复查允许同应用页面／弹窗变化，但不能跟到别的应用。"""
    api = api or api_instance()
    own_pid = os.getpid() if own_pid is None else own_pid
    try:
        foreground = api.foreground()
        if not foreground:
            return False
        if api.pid(foreground) == snapshot['pid']:
            return _belongs_to_task(foreground, snapshot, api)
        return bool(api.pid(foreground) == own_pid and api.usable(snapshot['hwnd'])
                    and api.pid(snapshot['hwnd']) == snapshot['pid'])
    except (KeyError, TypeError, ValueError, OSError):
        return False
