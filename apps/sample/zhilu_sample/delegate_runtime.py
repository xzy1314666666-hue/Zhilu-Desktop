"""把代办控制、按需观察和桌面输入接到当前覆盖层。"""
import time

from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtWidgets import QMessageBox
from PyQt6.QtCore import Qt

from .delegation import Action, Delegation, Observation, IMPORTANT
from .delegate_model import DelegateWorker, ActionCheckWorker, same_picture
from .native_input import ActionInput
from .window_target import foreground_target, snapshot_valid, follow_context_valid
from .records import DIRECTORY, write_record
from .appearance import DIALOG_STYLE


class DelegateRuntime(QObject):
    def __init__(self, owner, *, driver=None, planner=None, checker=None):
        super().__init__(owner)
        self.owner = owner
        self.driver = driver or ActionInput(self)
        self.planner = planner or DelegateWorker
        self.checker = checker or ActionCheckWorker
        self.flow = Delegation(observe=self._observe, execute=self._execute, cancel=self._cancel,
                               context_valid=self._valid, notify=self._notify)
        self._queued = None
        self._worker = None
        self._payload = None
        self._reference = None
        self._dialog = None
        self._allowed_window = None
        self._last_frame = None
        self._note = ''
        self._confirmed = ''
        self._question = None
        self._selection_pending = False
        self._resume_requested = False
        self.message = ''

    @property
    def attached(self):
        return bool(self.flow.goal and self.flow.goal == self.owner._task_goal and self.flow.state != 'idle')

    @property
    def active(self):
        return self.attached and self.flow.state != 'completed'

    def _ready(self):
        owner = self.owner
        return (owner._capture_scope == 'window' and not owner._selecting and owner.isVisible()
                and not owner._closing and getattr(getattr(owner,'_voice',None),'state','idle') == 'idle')

    def start(self, *, one_step=False):
        owner = self.owner
        if owner._capture_scope != 'window':
            owner._show_unlocated_answer('当前代办先支持当前窗口内的操作。请在范围菜单选择“当前窗口”，再开启代办。')
            return
        if owner._worker is not None or not owner._task_goal or owner._task_completed:
            owner._show_unlocated_answer('请先提交要完成的目标，等当前回答结束后再开启代办。')
            return
        owner._remember_target_window()
        target = getattr(owner, '_target_window', None)
        if target is None:
            owner._show_unlocated_answer('请先切到要操作的窗口，再开启代办。')
            return
        task_window = getattr(owner, '_follow_window_snapshot', None)
        if task_window and not follow_context_valid(task_window):
            owner._show_unlocated_answer('请切回这个任务的原窗口。要操作另一个文档，可以先发起新任务。')
            return
        if not owner._confirm_cloud_use('screen'):
            return
        self._allowed_window = {'hwnd': target.hwnd, 'pid': target.pid, 'root_hwnd': target.root_hwnd}
        self._note = self._confirmed = ''
        owner.collapse_panel()
        self.flow.start(owner._task_goal, one_step=one_step)

    def pause(self, reason='已暂停代办'):
        if self.active:
            if self.flow.state != 'paused':
                self.flow.pause(reason)
            elif self.owner._worker is not None and self.owner._worker is not self._worker:
                self.owner._pause_current_request()
            self._resume_requested = False
            self.message = reason
            self.owner._sync_task_controls()

    def resume(self):
        owner = self.owner
        if not self.active or self.flow.state != 'paused':
            return
        if not self._ready():
            self.message = '请先结束语音、完成或取消框选，并选回当前窗口，再继续代办。'
            owner._sync_task_controls()
            return
        if owner._worker is not None:
            self._resume_requested = True
            self.message = '等待当前回答结束后继续代办'
            owner._sync_task_controls()
            return
        self._resume_requested = False
        self.flow.resume()

    def prepare_selection(self):
        self.pause('已暂停代办，请框选要询问的区域。')
        if self._question:
            self.owner.input_box.setPlainText(self._question)
            self._question = None
        if self.owner._worker is not None:
            self._selection_pending = True
            return False
        return True

    def on_owner_finished(self):
        owner = self.owner
        if owner._worker is not None or owner._closing or not owner.isVisible():
            return
        if self._selection_pending:
            self._selection_pending = False
            ticket = self.flow.ticket
            QTimer.singleShot(0,lambda: owner._begin_region_select()
                              if ticket == self.flow.ticket and self.flow.state == 'paused' else None)
        elif self._resume_requested:
            self._resume_requested = False
            self.resume()

    def takeover(self):
        self.flow.stop()
        self.owner._task_paused = False
        self.owner._ball_show = self.owner._ball_show_to = 1
        self.owner._ball_v_to = 1
        self.owner._dirty = True
        self.owner._sync_task_controls()

    def stop(self):
        self.flow.stop()

    def _valid(self, observation):
        return bool(self._ready() and self._payload and self._reference is not None
                    and self._authorized(self._payload['window_snapshot'])
                    and follow_context_valid(self._allowed_window)
                    and snapshot_valid(self._payload['window_snapshot']))

    def _authorized(self, snapshot):
        allowed = self._allowed_window
        return bool(allowed and snapshot and allowed['pid'] == snapshot.get('pid')
                    and (allowed['hwnd'] == snapshot.get('hwnd') or (
                        allowed.get('root_hwnd') and allowed['root_hwnd'] == snapshot.get('root_hwnd'))))

    def _cancel(self):
        self._queued = None
        self._question = None
        self._selection_pending = False
        self._resume_requested = False
        self.driver.cancel()
        worker = self._worker
        if worker is not None:
            worker.cancel()
        self.owner._restore_after_shot()
        self._payload = self._reference = None
        self._last_frame = None
        if self._dialog is not None:
            self._dialog.reject()

    def _observe(self, ticket, goal):
        if not self._ready():
            self.flow.pause('观察范围已改变、正在语音或框选，代办保持暂停。')
            return
        if not self._allowed_window or not follow_context_valid(self._allowed_window):
            self.flow.pause('已离开原任务窗口。回到原窗口可以继续，或接回操作。')
            return
        target = foreground_target()
        if target is not None:
            if not self._authorized({'hwnd': target.hwnd, 'pid': target.pid, 'root_hwnd': target.root_hwnd}):
                self.flow.pause('已离开原任务窗口。回到原窗口可以继续，或接回操作。')
                return
            self.owner._target_window = target
        self._queued = ('plan',ticket,goal)
        self._pump()

    def _execute(self, ticket, action, observation):
        self._queued = ('check',ticket,action)
        self._pump()

    def _pump(self):
        owner = self.owner
        if self._queued is None or owner._worker is not None:
            return
        kind,ticket,data = self._queued
        self._queued = None
        if (ticket != self.flow.ticket or not self.active or not owner.isVisible()
                or getattr(owner,'_closing',False)):
            return
        if not self._ready():
            self.flow.pause('观察范围已改变、正在语音或框选，代办保持暂停。')
            return
        if not self._allowed_window or not follow_context_valid(self._allowed_window):
            self.flow.pause('已离开原任务窗口。回到原窗口可以继续，或接回操作。')
            return
        target = owner._target_window
        if target is None or not self._authorized({'hwnd': target.hwnd, 'pid': target.pid,
                                                   'root_hwnd': target.root_hwnd}):
            self.flow.pause('原任务窗口已变化，请回到原窗口再继续。')
            return
        owner._clear_inline_answer()
        owner._clear_arrow()
        owner.guide_end('代办重新观察')
        owner._snap_anim()
        owner._blank_for_shot()
        options = dict(parent=self,capture_scope='window',target_window=owner._target_window)
        if kind == 'plan':
            worker = self.planner(data,task_note=self._note,confirmed=self._confirmed,**options)
        else:
            worker = self.checker(self.flow.goal,reference=self._reference,
                                  important=data.risk in IMPORTANT,**options)
        self._worker = owner._worker = worker
        worker.mark_blanked()
        worker.captured.connect(lambda: owner._restore_after_shot())
        worker.ok.connect(lambda payload: self._deliver(ticket,kind,data,worker,payload))
        worker.fail.connect(lambda message: self._failed(ticket,message))
        worker.finished.connect(lambda: self._finished(worker))
        worker.start()
        owner._dirty = True
        owner._refresh_panel_body()
        owner._sync_task_controls()

    def _failed(self, ticket, message):
        if ticket == self.flow.ticket and self.active:
            self.flow.pause(message)

    def _deliver(self, ticket, kind, data, worker, payload):
        if (ticket != self.flow.ticket or worker is not self._worker or not self.active
                or not self.owner.isVisible() or getattr(self.owner,'_closing',False)):
            return
        if not self._ready():
            self.flow.pause('观察范围已改变、正在语音或框选，旧动作已停止。')
            return
        if kind == 'plan':
            self._reference = worker.reference
            raw = payload.get('action')
            action = None
            if raw:
                action = Action(raw['kind'],raw['summary'],raw.get('target',''),raw.get('risk','uncertain'),
                                tuple(raw['box']) if raw.get('box') else None,raw.get('text',''),
                                tuple(raw.get('keys') or ()),raw.get('amount',0),raw.get('subject',''))
            snapshot = payload['window_snapshot']
            window_id = f"{snapshot['hwnd']}:{snapshot['pid']}"
            token = payload['screen_token']
            last = self._last_frame
            if (last and last[0] == window_id and self._reference is not None
                    and same_picture(last[1], self._reference)):
                token = last[2]
            self._payload = dict(payload, screen_token=token)
            view = Observation(window_id,token,payload['say'],
                               action,payload.get('complete',False),payload.get('evidence',''))
            self._note = '上轮模型说明（不是成功证据）：'+payload['say']
            self.flow.accept(ticket,view)
        else:
            original = (self._payload or {}).get('window_snapshot')
            current = payload.get('window_snapshot')
            changed = [key for key in ('hwnd','pid','rect')
                       if not original or not current or key not in original or key not in current
                       or original[key] != current[key]]
            if original and current and original.get('popups',[]) != current.get('popups',[]):
                changed.append('popups')
            if not self._authorized(current):
                changed.append('owner')
            if not payload.get('unchanged') or changed:
                self._record_failure(ticket,'delegate_check_changed',{
                    'picture_changed':not bool(payload.get('unchanged')),'window_fields_changed':changed})
                self.flow.pause('执行前画面或窗口已变化，已停止旧动作。请重新查看后继续。')
                return
            self._note += '\n上次请求执行：'+data.summary+'。输入已发送不代表目标已完成，请核实新画面。'
            # 输入期间只保留独立的代办状态、暂停和接回入口。
            self.owner._ball_show = self.owner._ball_show_to = 0
            self.owner._delegate_avoid_region = self._payload['region'] if data.box is None else [
                self._payload['region'][0]+data.box[0]*self._payload['region'][2],
                self._payload['region'][1]+data.box[1]*self._payload['region'][3],
                (data.box[2]-data.box[0])*self._payload['region'][2],
                (data.box[3]-data.box[1])*self._payload['region'][3]]
            self.owner._sync_task_controls()
            self.driver.execute(data,original,self._payload['region'],
                                lambda error: self._input_finished(ticket,error))

    def _record_failure(self, ticket, code, detail):
        # 只补执行链路的失败信息，不保存截图、目标、输入内容或模型回答。
        stamp = time.time_ns()
        stem = time.strftime('ai_%Y%m%d_%H%M%S_')+f'{stamp//1000000%1000:03d}_{stamp}'
        try:
            write_record(DIRECTORY,lambda:stem,{'error':code,'detail':detail},
                         lambda:ticket != self.flow.ticket,failure=True)
        except Exception:
            pass  # 记录失败不能中断暂停或停止操作。

    def _input_finished(self, ticket, error):
        if ticket != self.flow.ticket or self.flow.state != 'executing':
            return
        if error:
            self._record_failure(ticket,'delegate_input_blocked',error)
        elif self._payload and self._reference is not None:
            snapshot = self._payload['window_snapshot']
            self._last_frame = (f"{snapshot['hwnd']}:{snapshot['pid']}", self._reference, self._payload['screen_token'])
        self.flow.action_finished(ticket,error=error)

    def _finished(self, worker):
        if worker is not self._worker:
            return
        self.owner._restore_after_shot()
        self._worker = None
        if self.owner._worker is worker:
            self.owner._on_pipeline_finished()
        question,self._question = self._question,None
        if question:
            ticket = self.flow.ticket
            QTimer.singleShot(0,lambda: self.owner._input_submit(question)
                              if ticket == self.flow.ticket and self.flow.state == 'paused'
                              and self.owner.isVisible() and not self.owner._closing else None)
        QTimer.singleShot(0,self._pump)
        self.on_owner_finished()
        worker.deleteLater()

    def _notify(self, state, message):
        owner = self.owner
        self.message = message
        owner._task_paused = state in ('paused','confirming')
        if state == 'idle':
            owner._task_stopping = self._worker is not None
        if state in ('observing','executing','confirming'):
            owner._ball_show = owner._ball_show_to = 0
        else:
            owner._ball_show = owner._ball_show_to = 1
            owner._delegate_avoid_region = None
        owner._dirty = True
        if state in ('paused','completed'):
            owner._task_completed = state == 'completed'
            if state == 'completed':
                owner._task_reply = owner._display_reply = {
                    'say':message,'steps':[],'found':False,'has_box':False,'task_complete':True,
                    'completion_evidence':(self._payload or {}).get('evidence','')}
            owner._ai_goal = self.flow.goal
            owner._push_ai_reply(message)
            owner._show_unlocated_answer(message,'代办已暂停' if state == 'paused' else '任务已完成')
        owner._sync_task_controls()
        if state == 'confirming':
            ticket = self.flow.ticket
            QTimer.singleShot(0,lambda: self._confirm(ticket))

    def _confirm(self, ticket):
        if ticket != self.flow.ticket or self.flow.state != 'confirming':
            return
        action = self.flow.pending.action
        dialog = QMessageBox(self.owner)
        dialog.setWindowTitle('指路 · 执行前确认')
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,True)
        dialog.setText('请确认这项操作')
        risks = {'delete':'删除','overwrite':'覆盖已有内容','send':'对外发送','submit':'正式提交',
                 'payment':'付款','permission':'改变权限','review':'可能修改内容或触发操作'}
        dialog.setInformativeText(action.summary+'\n\n对象：'+action.subject
                                  +'\n后果类型：'+risks[action.risk]
                                  + ('\n按键：'+' + '.join(action.keys) if action.keys else '')
                                  + ('\n内容：'+action.text[:400]+('…（完整内容见详情）' if len(action.text)>400 else '')
                                     if action.text else '')
                                  +'\n\n确认后会重新查看画面；对象或内容变化时会再次确认。')
        if len(action.text)>400:
            dialog.setDetailedText('完整内容：\n'+action.text)
        proceed = dialog.addButton('确认执行',QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton('保持暂停',QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setStyleSheet(DIALOG_STYLE)
        self._dialog = self.owner._delegate_notice = dialog
        try:
            dialog.exec()
            if dialog.clickedButton() is proceed:
                self._confirmed = action.summary
                self.flow.confirm(ticket)
            elif ticket == self.flow.ticket and self.flow.state == 'confirming':
                self.flow.pause('重要操作尚未确认，代办保持暂停。')
        finally:
            self._dialog = self.owner._delegate_notice = None
            dialog.deleteLater()
