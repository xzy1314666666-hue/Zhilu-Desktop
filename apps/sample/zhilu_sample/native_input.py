"""带窗口校验的 Windows 输入；仅在代办控制器明确执行时调用。"""
import ctypes
from ctypes import wintypes as W
import os
import math

from PyQt6.QtCore import QObject, QTimer
from .window_target import Windows, snapshot_valid
from .win32 import DELEGATE_INPUT_MAGIC


class Mouse(ctypes.Structure):
    _fields_ = [('dx',W.LONG),('dy',W.LONG),('data',W.DWORD),('flags',W.DWORD),
                ('time',W.DWORD),('extra',W.WPARAM)]


class Keyboard(ctypes.Structure):
    _fields_ = [('vk',W.WORD),('scan',W.WORD),('flags',W.DWORD),('time',W.DWORD),('extra',W.WPARAM)]


class InputUnion(ctypes.Union):
    _fields_ = [('mouse',Mouse),('key',Keyboard)]


class Input(ctypes.Structure):
    _fields_ = [('kind',W.DWORD),('data',InputUnion)]


class GuiInfo(ctypes.Structure):
    _fields_ = [('size',W.DWORD),('flags',W.DWORD),('active',W.HWND),('focus',W.HWND),
                ('capture',W.HWND),('menu',W.HWND),('move',W.HWND),('caret',W.HWND),('rect',W.RECT)]


VK = {'CTRL':0x11,'SHIFT':0x10,'ALT':0x12,'WIN':0x5B,'ENTER':13,'TAB':9,'ESC':27,
      'SPACE':32,'BACKSPACE':8,'DELETE':46,'HOME':36,'END':35,'UP':38,'DOWN':40,
      'LEFT':37,'RIGHT':39,'PAGEUP':33,'PAGEDOWN':34}
VK.update({char:ord(char) for char in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'})
VK.update({f'F{i}':0x6F+i for i in range(1,25)})
EXTENDED = frozenset((0x5B,33,34,35,36,37,38,39,40,46))


def key_event(vk=0, scan=0, *, up=False, unicode=False):
    flags = (2 if up else 0) | (4 if unicode else (1 if vk in EXTENDED else 0))
    return Input(1, InputUnion(key=Keyboard(vk,scan,flags,0,DELEGATE_INPUT_MAGIC)))


def mouse_event(flags, x=0, y=0, data=0):
    return Input(0, InputUnion(mouse=Mouse(x,y,data & 0xFFFFFFFF,flags,0,DELEGATE_INPUT_MAGIC)))


class NativeAPI(Windows):
    def __init__(self):
        super().__init__()
        self.user.SendInput.argtypes = [W.UINT,ctypes.POINTER(Input),ctypes.c_int]
        self.user.SendInput.restype = W.UINT
        self.user.SetForegroundWindow.argtypes = [W.HWND]
        self.user.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self.user.GetAsyncKeyState.restype = ctypes.c_short
        self.user.GetGUIThreadInfo.argtypes = [W.DWORD,ctypes.POINTER(GuiInfo)]
        self.user.WindowFromPhysicalPoint.argtypes = [W.POINT]
        self.user.WindowFromPhysicalPoint.restype = W.HWND
        self.user.GetAncestor.argtypes = [W.HWND,W.UINT]
        self.user.GetAncestor.restype = W.HWND

    def focus(self, hwnd):
        thread = self.user.GetWindowThreadProcessId(hwnd, None)
        info = GuiInfo()
        info.size = ctypes.sizeof(info)
        if not self.user.GetGUIThreadInfo(thread, ctypes.byref(info)):
            return 0
        return int(info.focus or 0)

    def usable(self, hwnd):
        return super().usable(hwnd) and bool(self.user.IsWindowEnabled(hwnd))

    def activate(self, hwnd):
        self.user.SetForegroundWindow(hwnd)

    def modifiers(self):
        return any(self.user.GetAsyncKeyState(vk) & 0x8000 for vk in (1,2,4,0x10,0x11,0x12,0x5B,0x5C))

    def virtual_rect(self):
        return tuple(self.user.GetSystemMetrics(code) for code in (76,77,78,79))

    def hit_target(self, hwnd, x, y, *, popups=()):
        hit = int(self.user.WindowFromPhysicalPoint(W.POINT(x,y)) or 0)
        root = int(self.user.GetAncestor(hit,2) or 0) if hit else 0
        if root == hwnd:
            return True
        # 仅放行本轮截图实际包含、身份和归属仍有效的菜单，不泛化为同进程任意窗口。
        for popup in popups:
            if root == popup['hwnd']:
                return bool(self.pid(root) == popup['pid'] and self.owned_by(root,hwnd)
                            and tuple(self.rect(root)) == tuple(popup['rect']))
        return False

    def send(self, events):
        inputs = (Input * len(events))(*events)
        sent = self.user.SendInput(len(events), inputs, ctypes.sizeof(Input))
        if sent != len(events):
            # 只释放这批已送出的按下事件，避免部分失败后留下 Ctrl 等按键。
            releases = []
            for event in events[:sent]:
                if event.kind == 1 and not event.data.key.flags & 2:
                    key = event.data.key
                    releases.append(key_event(key.vk,key.scan,up=True,unicode=bool(key.flags & 4)))
                elif event.kind == 0 and event.data.mouse.flags & 2:
                    releases.append(mouse_event(4))
            if releases:
                cleanup = (Input * len(releases))(*releases)
                self.user.SendInput(len(releases),cleanup,ctypes.sizeof(Input))
            raise OSError('Windows没有接收完整输入')


class ActionInput(QObject):
    def __init__(self, parent=None, *, api=None, schedule=None):
        super().__init__(parent)
        self.api = api
        self.schedule = schedule or QTimer.singleShot
        self._epoch = 0
        self._batches = None

    def cancel(self):
        self._epoch += 1
        self._batches = None

    def _guard(self, snapshot, *, keyboard=False):
        api = self.api
        if not snapshot_valid(snapshot, api=api):
            raise ValueError('目标窗口已变化，请重新查看。')
        foreground = api.foreground()
        if foreground != snapshot['hwnd']:
            if not foreground or api.pid(foreground) != os.getpid():
                raise ValueError('请先切回代办的窗口。')
            api.activate(snapshot['hwnd'])
        if api.foreground() != snapshot['hwnd'] or api.modifiers():
            raise ValueError('窗口未就绪，或鼠标/修饰键仍被按住，请松开后继续。')
        if keyboard and (not snapshot.get('focus') or api.focus(snapshot['hwnd']) != snapshot['focus']):
            raise ValueError('输入位置已变化，请重新查看。')

    def execute(self, action, snapshot, region, done):
        self.cancel()
        if self.api is None:
            self.api = NativeAPI()
        epoch = self._epoch
        try:
            if action.kind == 'wait':
                if not snapshot_valid(snapshot,api=self.api):
                    raise ValueError('目标窗口已变化，请重新查看。')
                self.schedule(action.amount*1000,lambda: done('') if epoch == self._epoch else None)
                return
            if action.kind == 'press':
                keys = set(action.keys)
                if ('WIN' in keys or ('ALT' in keys and bool(keys & {'TAB','ESC'}))
                        or keys == {'CTRL','ESC'} or keys == {'CTRL','ALT','DELETE'}
                        or ('CTRL' in keys and 'SHIFT' in keys and bool(keys & {'P','Q','Z','X','C'}))):
                    raise ValueError('该快捷键涉及系统切换或被指路占用，请改用菜单入口或接回操作。')
            left,top,width,height = region
            sx,sy,sw,sh = snapshot['rect']
            if not (width > 0 and height > 0 and sx <= left and sy <= top
                    and left+width <= sx+sw and top+height <= sy+sh):
                raise ValueError('操作范围与当前窗口不一致。')
            self._guard(snapshot, keyboard=action.kind in ('type','press'))
            point = self._target_point(action,region) if action.kind in ('click','double_click','scroll') else None
            self._batches = iter(self._events(action, region))
        except Exception as exc:
            done(str(exc) if isinstance(exc, ValueError) else '输入环境未就绪，请检查后继续。')
            return
        self._step(epoch, action, snapshot, done, point=point)

    @staticmethod
    def _target_point(action, region):
        left,top,width,height = region
        return (math.floor(left+(action.box[0]+action.box[2])*width/2),
                math.floor(top+(action.box[1]+action.box[3])*height/2))

    def _events(self, action, region):
        if action.kind in ('click','double_click','scroll'):
            x,y = self._target_point(action,region)
            for _ in range(2 if action.kind == 'double_click' else 1):
                vx,vy,vw,vh = self.api.virtual_rect()
                if not (vw > 1 and vh > 1 and vx <= x < vx+vw and vy <= y < vy+vh):
                    raise ValueError('目标超出可操作屏幕范围。')
                move = mouse_event(0x8000|0x4000|1,round((x-vx)*65535/(vw-1)),round((y-vy)*65535/(vh-1)))
                # 移动和一次完整点击在同批发送，避免用户移动鼠标后点到其新位置。
                # 双击分成两个完整批次，第二下之前允许暂停并重新检查遮挡。
                if action.kind == 'scroll':
                    yield [move,mouse_event(0x0800,data=action.amount)]
                else:
                    yield [move,mouse_event(2),mouse_event(4)]
        elif action.kind == 'type':
            # 小批次输入，每批之间允许暂停；不使用剪贴板，不打印文字。
            for start in range(0,len(action.text),8):
                raw = action.text[start:start+8].encode('utf-16-le')
                units = [int.from_bytes(raw[i:i+2],'little') for i in range(0,len(raw),2)]
                yield [event for unit in units for event in
                       (key_event(scan=unit,unicode=True),key_event(scan=unit,unicode=True,up=True))]
        elif action.kind == 'press':
            keys = [VK[key] for key in action.keys]
            yield ([key_event(key) for key in keys] + [key_event(key,up=True) for key in reversed(keys)])

    def _step(self, epoch, action, snapshot, done, *, point=None):
        if epoch != self._epoch or self._batches is None:
            return
        try:
            events = next(self._batches, None)
            if events is None:
                self._batches = None
                delay = action.amount*1000 if action.kind == 'wait' else 650
                self.schedule(delay, lambda: done('') if epoch == self._epoch else None)
                return
            self._guard(snapshot, keyboard=action.kind in ('type','press'))
            if point is not None and not self.api.hit_target(snapshot['hwnd'],*point,
                                                            popups=snapshot.get('popups',())):
                raise ValueError('目标位置被其他窗口遮挡，已停止操作。请移开遮挡后继续。')
            self.api.send(events)
            self.schedule(20, lambda: self._step(epoch,action,snapshot,done,point=point))
        except Exception as exc:
            self._batches = None
            done(str(exc) if isinstance(exc, ValueError) else '输入没有完整执行，已停止；请检查当前结果。')
