"""步骤页和步骤小窗共用的清单及按需观察状态。"""

import re

WINDOW_RECOVERY = '请先点任务窗口的标题栏，再重试这一步的「指出步骤」。'


def step_title(instruction):
    action = re.search(r'(点击|点选|选择|打开|输入|拖动|创建|勾选|设置|保存|检查|确认|切回)([^，。；]*)', instruction)
    if action:
        verb, target = action.groups()
        named = re.search(r'[「“【"]([^」”】"]{1,16})[」”】"]', target)
        if named:
            return named[1]
        color = re.search(r'([红橙黄绿青蓝紫黑白灰粉]色)色?块', target)
        if color:
            return '选择' + color[1]
        if target:
            return target.strip(' ：')[:16]
    return instruction.split('，')[0].strip('。； ')[:16]


def requested_edit(text):
    """只有用户明确请求改变做法，才允许模型改动主步骤。"""
    if re.search(r'(?:不要|别|不想|(?<!能)不能)\s*(?:直接)?(?:跳过|省略|删掉|删除|换|改)', text):
        return 'keep'
    if re.search(r'(?:能否|能不能|可不可以|可以|要|帮我|请|想)\s*(?:直接)?(?:跳过|省略|删掉|删除|不做|不用)|(?:这一步|这步).{0,8}(?:能跳过|不做)', text):
        return 'skip'
    if re.search(r'换(?:一个|一种|个|种|条|个别的)?(?:方法|办法|方式|做法|流程|方案|路线|途径)|(?:改用|改成|改为|改走|有没有别的办法|还有其他方法)', text):
        return 'replace'
    return 'keep'


class StepMode:
    def __init__(self, owner):
        self.owner = owner
        self.reset()

    def reset(self):
        self.goal = ''
        self.steps = ()
        self.repairs = {}
        self.skipped = set()
        self.notes = {}
        self.selected = None
        self.verified = None
        self.resume = None
        self.review = None
        self.notice = ''
        self.active = False
        self.location_snapshot = None
        self.pending_entry = None

    def update_plan(self):
        owner = self.owner
        goal = owner._task_goal
        if goal != self.goal:
            self.reset()
            self.goal = goal
        if not goal or self.steps:
            return
        reply = owner._task_reply or {}
        steps = tuple(text.strip() for text in reply.get('steps') or ()
                      if isinstance(text, str) and text.strip())
        if not steps:
            action = str(reply.get('current_action') or '').strip()
            instruction = str(reply.get('say') or action).strip()
            if action or reply.get('expects_click'):
                steps = (instruction,) if instruction else ()
        self.steps = steps
        if steps:
            self.notice = ''

    def rows(self):
        rows = []
        for number, text in enumerate(self.steps, 1):
            rows.append(((number, 0), text))
            rows.extend(((number, sub), line) for sub, line in enumerate(self.repairs.get(number, ()), 1))
        return dict(rows)

    def current_key(self):
        """优先继续步骤模式记住的条目，主面板的旧建议仅供首次定位参考。"""
        rows = self.rows()
        reply = self.owner._task_reply or {}
        remembered = self.selected if self.active else self.resume
        for key in (remembered, (reply.get('current_step_index'), 0), self.selected):
            if key in rows and key[0] not in self.skipped:
                return key
        return next((key for key in rows if key[0] not in self.skipped), None)

    def make_request(self, action, key, feedback=''):
        return {'action': action, 'goal': self.goal, 'selected': key, 'feedback': feedback,
                'requested_edit': requested_edit(feedback),
                'rows': [{'id': row, 'instruction': text, 'skipped': row[0] in self.skipped}
                         for row, text in self.rows().items()]}

    def _record(self, role, text, *, compact=True):
        self.owner._append_step_chat(role, text, compact=compact)

    def enter(self, key=None):
        owner = self.owner
        if self.active or owner._closing:
            return
        if (owner._selecting or getattr(getattr(owner, '_delegate', None), 'active', False)
                or getattr(getattr(owner, '_voice', None), 'state', 'idle') != 'idle'):
            self._record('ai', '请先结束当前的框选、语音或代办，再进入步骤模式。')
            return
        self.update_plan()
        rows = self.rows()
        if owner._worker is not None:
            self.pending_entry = (self.goal, key, rows.get(key))
            self.notice = '当前请求结束后，进入步骤模式' + ('并指出这一条。' if key else '。')
            owner._task_control_action('steps')
            return
        if not rows:
            self.notice = '先在输入框说说你要完成什么，指路会把做法列在这里。'
            owner._task_control_action('steps')
            return
        if key is not None and key not in rows:
            self.notice = '这一条已更新，请重新选择。'
            owner._refresh_panel_body()
            return
        first = next((row for row in rows if row[0] not in self.skipped), None)
        if first is None:
            self.notice = '清单上的步骤都已跳过，可以在对话里核对目标是否完成。'
            owner._task_control_action('steps')
            return
        owner._remember_target_window()
        owner._end_step_marker()
        owner._follow_mode = 'off'
        owner._follow_version += 1
        self.selected = key or self.resume or first
        if key is not None and self.resume is not None and key[0] not in self.skipped:
            self.resume = key
        self.active = True
        self.notice = ''
        owner._set_step_panel_visible(False)
        self.present()
        if key is not None:
            self.request('locate')
        else:
            self._record('user', '进入步骤模式')

    def finish_pending_entry(self):
        pending = self.pending_entry
        self.pending_entry = None
        if pending is None or not self.owner.isVisible():
            return
        goal, key, instruction = pending
        self.update_plan()
        if self.goal != goal or (key is not None and self.rows().get(key) != instruction):
            self.notice = '步骤清单已更新，请选择要查看的步骤。'
            self.owner._refresh_panel_body()
        else:
            self.enter(key)

    def leave(self, *, expand=True, review=False):
        owner = self.owner
        self.active = False
        if not review:
            owner._cancel_step_request()
            self._record('user', '返回普通模式' if expand else '收起步骤小窗')
        owner._end_step_marker()
        if review:
            owner._panel_tab = 'steps'
        owner._set_step_panel_visible(expand, show_ball=not expand)
        owner._refresh_panel_body()

    def _neighbours(self):
        rows = self.rows()
        if self.selected not in rows:
            return None, None
        route = [key for key in rows if key == self.selected or
                 (key[0] not in self.skipped and (key[1] or key[0] not in self.repairs))]
        index = route.index(self.selected)
        return (route[index - 1] if index > 0 else None,
                route[index + 1] if index + 1 < len(route) else None)

    def sync_card(self, card):
        previous, following = self._neighbours()
        worker = self.owner._worker
        busy = worker is not None
        can_cancel = busy and getattr(worker, 'step_mode_request', None) and not getattr(worker, 'step_cancelled', False)
        card.set_step_mode(True)
        card.set_progress_button(bool(can_cancel))
        card.set_actions({'locate': not busy, 'back': bool(previous) and not busy,
                          'next': bool(following) and not busy, 'missing': not busy,
                          'refresh': not busy or bool(can_cancel)})
        card.set_feedback_enabled(not busy)

    def present(self, message='', *, result=None, pending=False):
        owner = self.owner
        number, sub = self.selected
        instruction = self.rows()[self.selected]
        result = result or {}
        body = f'{instruction}\n\n{message}' if pending else message or instruction
        data = dict(result, say=body)
        if result.get('has_box'):
            self.location_snapshot = result.get('window_snapshot')
            if self.location_snapshot and result.get('rect_phys'):
                self.location_snapshot = dict(self.location_snapshot, marker_rect=result['rect_phys'])
            owner._render_requested_location(data)
        else:
            data['label'] = step_title(instruction)
            x, y, width, height, _ = owner._ball_shape()
            owner._show_inline_answer(data, (x, y, width, height))
        card = owner._inline_guide
        if card is not None:
            status = f'查看 {number}/{len(self.steps)}' + (f' · 补救 {sub}' if sub else '')
            if self.verified:
                status += ' · 核对后应做 ' + '.'.join(str(value) for value in self.verified if value)
            card.status.setText(status)
            card.status.setToolTip('浏览步骤只移动查看位置；核对进度会根据画面确认当前应该做什么。')

    def action(self, action):
        if not self.active:
            return
        if self.owner._worker is not None:
            if action == 'refresh' and self.owner._cancel_step_request():
                self._record('user', '取消本次识别')
                self.present('已取消本次识别，当前步骤已保留。')
            return
        if action in ('back', 'next'):
            previous, following = self._neighbours()
            target = previous if action == 'back' else following
            if target is not None:
                self.selected = target
                if self.resume is not None:
                    self.resume = target
                self.owner._end_step_marker()
                self.present()
                self._record('user', '上一步' if action == 'back' else '下一步')
        elif action == 'locate':
            self.request('locate')
        elif action == 'refresh':
            self.request('judge')
        elif action == 'missing':
            self.request('repair', '没有找到这一步的目标。')

    def request(self, action, feedback=''):
        owner = self.owner
        if not self.active or owner._worker is not None:
            return False
        if owner._capture_scope == 'text':
            self.show_issue('当前范围是「只问文字」。切换到窗口、主屏或选区后，可以指出步骤。')
            return False
        if not owner._confirm_cloud_use('screen'):
            self.present('查看屏幕需要确认本次识别权限。需要时可再试。')
            return False
        # 主动按下识别按钮只恢复这次请求，步骤模式仍保持按需查看。
        owner._task_paused = False
        owner._resume_pending = False
        request = self.make_request(action, self.selected, feedback)
        number, sub = self.selected
        label = f'第 {number} 步' + (f'的补救 {sub}' if sub else '')
        if owner._request_step_mode(request):
            if action == 'repair':
                self._record('user', feedback, compact=feedback == '没有找到这一步的目标。')
            else:
                self._record('user', '核对进度' if action == 'judge' else f'指出{label}')
            if action == 'repair':
                self.show_issue('正在核对这一条的补救做法…')
            elif owner._shot_saved is None:
                self.present('正在核对任务进度…' if action == 'judge' else '正在找这一条的位置…', pending=True)
            return True
        self.show_issue('暂时无法开始识别，请稍后再试。')
        return False

    def apply_update(self, request, result):
        """只对请求对应的条目增补做法，显式请求才允许替换或跳过。"""
        key = tuple(result.get('step_target') or ())
        if key not in self.rows() or key[0] in self.skipped:
            return False
        number, _ = key
        edit = result.get('step_edit')
        replacement = (result.get('replacement_step') or '').strip()
        permission = request.get('requested_edit', 'keep')
        if edit == 'skip' and permission == 'skip':
            self.skipped.add(number)
            self.repairs.pop(number, None)
            self.notes[number] = '已按你的要求跳过。'
            self.review = (number, 0)
            following = next((index for index in range(number + 1, len(self.steps) + 1)
                              if index not in self.skipped), None)
            self.resume = (following, int(bool(self.repairs.get(following)))) if following else None
            return True
        if edit == 'replace' and permission == 'replace' and replacement:
            self.steps = self.steps[:number - 1] + (replacement,) + self.steps[number:]
            self.repairs.pop(number, None)
            self.notes.pop(number, None)
            self.review = self.resume = (number, 0)
        elif edit in ('skip', 'replace'):
            return False
        repairs = tuple(result.get('repair_steps') or ())
        # 同一项的补救可累积。复查给出相同动作时保留现有编号。
        old = self.repairs.get(number, ())
        added = tuple(dict.fromkeys(line for line in repairs if line not in old and line != self.steps[number - 1]))
        if added:
            self.repairs[number] = old + added
            self.review = self.resume = (number, len(old) + 1)
            self.notes.pop(number, None)
        return bool(added) or (edit == 'replace' and permission == 'replace' and bool(replacement))

    def show_issue(self, message, key=None, repairs=()):
        key = key or self.selected
        if key not in self.rows():
            return
        if not (repairs and self.apply_update({}, {'step_target': key, 'repair_steps': repairs})):
            self.review = self.resume = key
            self.notes[key[0]] = message
        if self.active:
            self.leave(review=True)
        else:
            self.owner._refresh_panel_body()

    def receive(self, request, result, *, failed=False):
        action = request['action']
        selected = tuple(request['selected'])
        if not self.active and action != 'repair':
            return
        if selected not in self.rows():
            return
        if failed:
            if '切回' in result and '窗口' in result:
                self.notes = {number: note for number, note in self.notes.items() if note != WINDOW_RECOVERY}
                result = WINDOW_RECOVERY
            self._record('ai', result, compact=False)
            self.show_issue(result, selected)
            return

        message = result.get('say', '').strip()
        key = tuple(result.get('step_target') or ())
        evidence = result.get('follow_evidence', '').strip()
        state = result.get('step_state')
        repairs = result.get('repair_steps') or ()
        checks = result.get('save_checks') or {}
        save_ready = all(checks.get(field) is True for field in ('directory', 'filename', 'format'))
        target_label = (result.get('label') or '').strip()
        label = re.sub(r'[\W_]+', '', target_label).casefold()
        save_commit = result.get('target_kind') == 'save_commit' or label in ('保存', '保存s', 'save')
        remaining = [name for field, name in (('directory', '保存目录'), ('filename', '文件名'),
                                               ('format', '保存格式')) if checks.get(field) is not True]
        self.notes = {number: note for number, note in self.notes.items() if note != WINDOW_RECOVERY}
        if action == 'locate':
            self.owner._clear_inline_answer()
            instruction = self.rows()[selected]
            drawing = '拖' in instruction and bool(re.search(r'画出|绘制|画成|画一个', instruction))
            if drawing and result.get('found') and (state != 'current' or not evidence):
                message = '请先核对画图工具栏里选中的工具和颜色，再在画布上拖动。'
                self._record('ai', message, compact=False)
                self.show_issue(message, selected, repairs if key == selected else ())
                return
            if key == selected and save_commit and not save_ready:
                message = '保存前请先核对目录、文件名和格式。当前需要确认：' + '、'.join(remaining) + '。'
                self._record('ai', message, compact=False)
                self.show_issue(message, selected, repairs)
                return
            if key == selected and state != 'blocked' and self.steps[selected[0] - 1].startswith(('核对', '检查', '确认')) and not selected[1]:
                message = message or '这一条用于核对结果。请点「核对进度」查看是否满足要求。'
                self._record('ai', message, compact=False)
                self.present(message)
                return
            if key == selected and state != 'blocked' and self.owner._step_location_visible(result):
                if any(checks.values()) and not save_ready and target_label:
                    message = f'请操作标出的「{target_label}」。保存前仍需核对' + '、'.join(remaining) + '。'
                self._record('ai', '已标出这一步的位置。')
                self.notes.pop(selected[0], None)
                if message:
                    self._record('ai', message, compact=False)
                self.present(f'{evidence}\n{message}' if drawing and evidence else message, result=result)
                return
            if (result.get('found') and state != 'blocked') or key != selected:
                message, repairs = '', ()
            message = message or '暂时没能确认这一条的位置。露出相关控件后可以再试。'
            self._record('ai', message, compact=False)
            self.show_issue(message, selected, repairs)
        elif action == 'repair' or state == 'blocked':
            known = key in self.rows() and key[0] not in self.skipped
            repair_matches = action == 'repair' and known and key[0] == selected[0]
            if action == 'repair' and key and not repair_matches:
                message = '暂时没能核实这一条的补救办法，可以从原步骤再试。'
                key, repairs = selected, ()
            elif not known or (action == 'judge' and not evidence):
                key, repairs = selected, ()
            message = message or '请确认当前画面是否已经打开这一步需要的菜单或对话框。'
            self._record('ai', message, compact=False)
            if repair_matches and self.apply_update(request, result):
                self.owner._refresh_panel_body()
                return
            self.show_issue(message, key,
                            repairs if result.get('step_edit') not in ('replace', 'skip') else ())
        elif state == 'current' and key in self.rows() and key[0] not in self.skipped and evidence:
            self.selected = self.verified = self.resume = key
            instruction = self.rows()[key]
            conclusion = f'画面依据：{evidence}\n接下来：{instruction}'
            self._record('ai', conclusion, compact=False)
            self.present(conclusion)
        elif (state == 'complete' and evidence
              and (not any(re.search(r'保存|另存为|导出', line) for line in (self.goal, *self.steps)) or save_ready)):
            self.resume = None
            message = f'已核实任务结果。{evidence}'
            self._record('ai', message, compact=False)
            self.present(message)
        else:
            if state == 'complete':
                message = '目前只能确认部分结果。请露出目标文件夹、文件名和格式后再核对。'
            message = message or '目前的画面不足以判断进度。请露出能看到操作结果的区域，再点「核对进度」。'
            self._record('ai', message, compact=False)
            self.show_issue(message, selected)
