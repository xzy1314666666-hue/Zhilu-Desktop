"""代办的顺序、暂停和确认控制；采集与输入由调用方提供，不自行操作桌面。"""
from dataclasses import dataclass, replace
import math


IMPORTANT = frozenset(('delete', 'overwrite', 'send', 'submit', 'payment', 'permission', 'review'))
KINDS = frozenset(('click', 'double_click', 'type', 'press', 'scroll', 'wait'))
KEYS = frozenset(('CTRL', 'ALT', 'SHIFT', 'WIN', 'ENTER', 'TAB', 'ESC', 'SPACE',
                  'BACKSPACE', 'DELETE', 'HOME', 'END', 'UP', 'DOWN', 'LEFT', 'RIGHT',
                  'PAGEUP', 'PAGEDOWN')) | frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')
KEYS = KEYS | frozenset(f'F{index}' for index in range(1, 25))

IMPORTANT_LABELS = {
    '删除': 'delete', '删除所选': 'delete', '清空': 'delete', 'remove': 'delete', 'delete': 'delete',
    '覆盖': 'overwrite', '替换': 'overwrite', '保存': 'overwrite', 'overwrite': 'overwrite', 'replace': 'overwrite',
    '发送': 'send', '发送消息': 'send', 'send': 'send',
    '提交': 'submit', '发布': 'submit', 'submit': 'submit', 'publish': 'submit',
    '付款': 'payment', '支付': 'payment', 'pay': 'payment',
    '授权': 'permission', '允许': 'permission', 'allow': 'permission',
}


@dataclass(frozen=True)
class Action:
    kind: str
    summary: str
    target: str = ''
    risk: str = 'uncertain'
    box: tuple | None = None
    text: str = ''
    keys: tuple = ()
    amount: int = 0
    subject: str = ''

    def __post_init__(self):
        if (not isinstance(self.kind, str) or not isinstance(self.risk, str)
                or self.kind not in KINDS or self.risk not in IMPORTANT | {'ordinary', 'uncertain'}):
            raise ValueError('不支持的动作或后果分类')
        if not isinstance(self.summary, str) or not self.summary.strip():
            raise ValueError('动作必须有用户可读的说明')
        if not isinstance(self.target, str) or not isinstance(self.text, str) or len(self.text) > 12000:
            raise ValueError('动作文字无效或过长')
        if (not isinstance(self.subject, str) or len(self.summary) > 500 or len(self.target) > 300
                or len(self.subject) > 1000 or (self.risk in IMPORTANT and not self.subject.strip())):
            raise ValueError('重要操作必须明确对象，说明文字不能过长')
        if self.box is not None:
            if (not isinstance(self.box, tuple) or len(self.box) != 4
                    or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1
                           for v in self.box)
                    or not (self.box[0] < self.box[2] and self.box[1] < self.box[3])):
                raise ValueError('目标边界无效')
        if self.kind in ('click', 'double_click', 'scroll') and (not self.box or not self.target.strip()):
            raise ValueError('鼠标动作必须明确目标和边界')
        if not isinstance(self.keys, tuple) or any(not isinstance(key, str) or key not in KEYS for key in self.keys):
            raise ValueError('不支持的按键')
        if self.kind == 'press' and (not 1 <= len(self.keys) <= 4 or len(set(self.keys)) != len(self.keys)):
            raise ValueError('按键组合无效')
        if self.kind == 'type' and not self.text:
            raise ValueError('输入文字不能为空')
        if type(self.amount) is not int or (self.kind == 'scroll' and not 0 < abs(self.amount) <= 1200):
            raise ValueError('滚动距离无效')
        if self.kind == 'wait' and not 1 <= self.amount <= 10:
            raise ValueError('等待时长无效')

    def identity(self, window_id):
        # 不授权旧坐标；重新观察后允许重新定位同一个已确认的语义动作。
        return (window_id, self.kind, self.target, self.risk, self.text, self.keys, self.amount,
                self.subject, self.summary if self.risk in IMPORTANT else '')


@dataclass(frozen=True)
class Observation:
    window_id: str
    screen_token: str
    say: str
    action: Action | None = None
    complete: bool = False
    evidence: str = ''


def require_local_confirmation(action):
    """本机可辨认的按键和界面用词也进入确认，不依赖模型的 ordinary 标签。"""
    if action.risk != 'ordinary':
        return action
    risk = None
    if action.kind == 'press':
        keys = set(action.keys)
        if keys & {'DELETE', 'BACKSPACE'}:
            risk = 'delete'
        elif {'CTRL', 'S'} <= keys:
            risk = 'review'
        elif 'ENTER' in keys or 'SPACE' in keys or any({'CTRL', key} <= keys for key in ('X', 'V', 'Z', 'Y')):
            risk = 'review'
    elif action.kind in ('click', 'double_click'):
        label = action.target.strip().casefold().rstrip('….。:：').strip()
        risk = IMPORTANT_LABELS.get(label)
    if risk:
        subject = action.subject.strip() or action.target.strip() or '当前窗口中获得焦点的内容'
        return replace(action, risk=risk, subject=subject)
    return action


class Delegation:
    def __init__(self, *, observe, execute, cancel, context_valid, notify):
        self._observe = observe
        self._execute = execute
        self._cancel = cancel
        self._context_valid = context_valid
        self._notify = notify
        self.state = 'idle'
        self.ticket = 0
        self.goal = ''
        self.pending = None
        self._grant = None
        self._last_action = None
        self._executing = None
        self._one_step = False
        self._finish_after_check = False

    def _state(self, state, message):
        self.state = state
        self._notify(state, message)

    def start(self, goal, *, one_step=False):
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError('代办目标不能为空')
        self.stop()
        self.goal = goal
        self._one_step = one_step
        self._fresh()

    def _fresh(self):
        self.ticket += 1
        self.pending = None
        ticket = self.ticket
        self._state('observing', '正在查看当前画面')
        if ticket != self.ticket or self.state != 'observing':
            return
        try:
            self._observe(ticket, self.goal)
        except Exception:
            if ticket == self.ticket and self.state == 'observing':
                self.pause('没有取得当前画面，请重新查看或接回操作。')

    def pause(self, reason='已暂停代办'):
        self.ticket += 1
        ticket = self.ticket
        self.pending = self._grant = self._executing = None
        self.state = 'paused'
        self._cancel()
        if ticket == self.ticket and self.state == 'paused':
            self._notify('paused', reason)

    def stop(self):
        self.ticket += 1
        ticket = self.ticket
        self.goal = ''
        self.pending = self._grant = self._last_action = self._executing = None
        self._finish_after_check = False
        self.state = 'idle'
        self._cancel()
        if ticket == self.ticket and self.state == 'idle':
            self._notify('idle', '由你操作')

    def resume(self):
        if self.state != 'paused' or not self.goal:
            return
        self._finish_after_check = False
        self._fresh()

    def confirm(self, ticket):
        if ticket != self.ticket or self.state != 'confirming' or self.pending is None:
            return
        self._grant = self.pending.action.identity(self.pending.window_id)
        self._fresh()

    def accept(self, ticket, observation):
        if ticket != self.ticket or self.state != 'observing':
            return
        try:
            valid = (isinstance(observation, Observation) and isinstance(observation.window_id, str)
                     and bool(observation.window_id) and isinstance(observation.screen_token, str)
                     and bool(observation.screen_token) and isinstance(observation.say, str)
                     and type(observation.complete) is bool and isinstance(observation.evidence, str)
                     and (observation.action is None or isinstance(observation.action, Action))
                     and self._context_valid(observation))
        except Exception:
            valid = False
        if ticket != self.ticket or self.state != 'observing':
            return
        if not valid:
            self.pause('目标窗口或画面已失效，请重新查看。')
            return
        if observation.complete:
            if observation.action is not None or not observation.evidence.strip():
                self.pause('完成判断缺少依据或仍有待执行动作，请核实。')
            else:
                self._grant = None
                self._state('completed', observation.say)
            return
        if self._finish_after_check:
            self.pause('这一步已执行并重新查看，请核对结果；可继续代办或接回操作。')
            return
        action = observation.action
        if action is None or action.risk == 'uncertain':
            self.pause(observation.say or '无法可靠判断下一步，请确认目标或接回操作。')
            return
        action = require_local_confirmation(action)
        observation = replace(observation, action=action)
        identity = action.identity(observation.window_id)
        if self._last_action == (identity, observation.screen_token):
            self.pause('上次动作后画面没有变化，已停止重复操作，请检查。')
            return
        if action.risk in IMPORTANT and self._grant != identity:
            self.pending = observation
            self._state('confirming', action.summary)
            return
        self._grant = None
        self._executing = (identity, observation.screen_token)
        self._state('executing', action.summary)
        if ticket != self.ticket or self.state != 'executing':
            return
        try:
            self._execute(ticket, action, observation)
        except Exception:
            if ticket == self.ticket and self.state == 'executing':
                self.pause('代办动作没有完成，请检查后继续或接回操作。')

    def action_finished(self, ticket, *, error=''):
        if ticket != self.ticket or self.state != 'executing':
            return
        if error:
            self.pause(error)
            return
        self._last_action = self._executing
        self._executing = None
        self._finish_after_check = self._one_step
        self._fresh()
