"""手动反馈的文字与请求上下文，不截图、不执行桌面动作。"""
FEEDBACK_LABELS = {'follow': '跟进这项任务', 'locate': '指出位置', 'back': '上一步', 'next': '下一步', 'done': '这步已完成 →', 'refresh': '重新判断', 'missing': '没找到', 'finish': '结束任务'}


def is_step_confirmation(text):
    """只接受明确确认，避免把“点了但没反应”误记成成功。"""
    import re
    text = re.sub(r'[\s，,。！!？?]+', '', str(text))
    if text in ('下一步','继续下一步','我已完成','已完成','这步已完成','这一步已完成','已完成这一步'):
        return True
    return bool(re.fullmatch(r'(?:我已经|我已|已经|已).{1,60}(?:下一步|继续下一步)', text)
                and not any(word in text for word in ('没','未','不','无法','失败','错','取消','撤销',
                                                       '异常','出问题','卡住','但是','然而')))


def confirmed_steps(task):
    goal, items = getattr(task, '_step_confirmations', ('', []))
    return list(items) if goal == getattr(task, '_task_goal', '') else []


def verified_steps(task):
    goal, items = getattr(task, '_step_verifications', ('', {}))
    return dict(items) if goal == getattr(task, '_task_goal', '') else {}


def task_obstacles(task):
    goal, items = getattr(task, '_task_obstacles', ('', ()))
    return list(items) if goal == getattr(task, '_task_goal', '') else []


def record_obstacle(task, reply, guidance):
    goal = getattr(task, '_task_goal', '')
    action = step_action(reply)
    if goal and action and guidance:
        entry = (action, guidance)
        items = task_obstacles(task)
        if entry not in items:
            task._task_obstacles = (goal, [*items, entry][-8:])


def step_action(reply):
    reply = reply or {}
    return str(reply.get('current_action') or reply.get('label') or reply.get('say') or '').strip()[:200]


def confirm_step(task, reply):
    """只记录用户确认的当前动作，不把整段建议或后续计划记成已完成。"""
    action = step_action(reply)
    if action in verified_steps(task):
        return
    items = confirmed_steps(task)
    if action and action not in items:
        items.append(action)
    task._step_confirmations = (getattr(task, '_task_goal', ''), items[-30:])


def verify_step(task, reply, evidence):
    action = step_action(reply)
    if action and evidence:
        items = verified_steps(task)
        items[action] = evidence
        task._step_verifications = (getattr(task, '_task_goal', ''), dict(list(items.items())[-30:]))


def progress_note(task):
    import json
    notes = []
    items = confirmed_steps(task)
    if items:
        notes.append('\n用户已确认完成的步骤（接受确认，不能因画面细节不清要求重做；'
                     '不是系统亲自验证的结果；不得从确认中推断整个任务完成。'
                     '已关闭的临时菜单或入口允许重新打开以继续任务，需要说明当前可见的恢复依据）：\n'
                     + json.dumps(items, ensure_ascii=False))
    verified = verified_steps(task)
    if verified:
        notes.append('\n指路本地核实的动作和当时的结果（继续尚未完成的动作；入口若已关闭，需有当前依据才建议重开）：\n'
                     + json.dumps(verified, ensure_ascii=False))
    return ''.join(notes)


def step_instruction(instruction, input_text='', completion_condition=''):
    """把已知内容和结束条件带到说明卡，保留具体文字和换行。"""
    text = str(instruction).strip()
    if input_text and input_text not in text:
        text += '\n\n输入内容：\n' + input_text
    if completion_condition and completion_condition not in text:
        text += '\n\n' + completion_condition
    return text


def visible_actions(items, primary, completed=(), *, current_index=None, total_steps=None):
    """额外标记必须是截图内有限的明确操作，不能沿用已完成动作或重复框。"""
    import math
    result, seen = [], {tuple(primary or [])}
    if total_steps is not None and (type(current_index) is not int or not 1 <= current_index <= total_steps):
        return result
    for position, item in enumerate((items or [])[:5]):
        if len(result) >= 4 or not isinstance(item, dict):
            break
        if total_steps is not None:
            step_index = item.get('step_index')
            if position == 0 and step_index == current_index:
                continue
            expected = current_index + len(result) + 1
            if type(step_index) is not int or step_index != expected or step_index > total_steps:
                break
        action, box = item.get('action'), item.get('bbox')
        if not isinstance(action, str) or not action.strip() or action in completed:
            break
        instruction = item.get('instruction', action)
        input_text = item.get('input_text', '')
        completion = item.get('completion_condition', '')
        if not all(isinstance(value, str) for value in (instruction, input_text, completion)):
            break
        gesture = item.get('gesture', 'confirm')
        if box is None:
            if not instruction.strip():
                break
            result.append({'action': action.strip()[:80], 'bbox': None, 'gesture': 'confirm',
                           'step_index': item.get('step_index'),
                           'instruction': step_instruction(instruction, input_text, completion),
                           'input_text': input_text, 'completion_condition': completion})
            continue
        if not isinstance(box, list) or len(box) != 4:
            break
        if not all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1000 for v in box):
            break
        # 与主目标一样，修正模型偶尔输出的小数与千分制混用。
        # 1 到 10 的小数更像越界；仅还原明确的整数千分坐标。
        if any(1 < v < 10 or (v > 1 and int(v) != v) for v in box):
            break
        box = [v / 1000 if v > 1 else v for v in box]
        if not (box[0] < box[2] and box[1] < box[3]):
            break
        if tuple(box) in seen and not (item.get('instruction') and gesture == 'confirm'):
            break
        seen.add(tuple(box))
        if input_text:
            gesture = 'confirm'
        if gesture not in ('click', 'drag', 'confirm'):
            break
        result.append({'action': action.strip()[:80], 'bbox': box, 'gesture': gesture,
                       'step_index': item.get('step_index'),
                       'instruction': step_instruction(instruction, input_text, completion),
                       'action_kind': 'entry' if item.get('action_kind') == 'entry' and gesture == 'click' else 'operation',
                       'input_text': input_text, 'completion_condition': completion})
    return result


def task_phase(task):
    """任务展示和跟进共用的状态判定，优先级集中在这里。"""
    if getattr(task, '_closing', False):
        return 'closing'
    if getattr(getattr(task, '_voice', None), 'state', 'idle') != 'idle':
        return 'voice'
    for attribute, phase in (('_task_stopping', 'stopping'), ('_task_paused', 'paused'),
                             ('_selecting', 'selecting')):
        if getattr(task, attribute, False):
            return phase
    if getattr(task, '_worker', None) is not None:
        return 'thinking'
    for attribute, phase in (('_task_completed', 'complete'), ('_awaiting_completion', 'confirm'),
                             ('_guidance_stale', 'stale'),
                             ('_aside_active', 'aside')):
        if getattr(task, attribute, False):
            return phase
    return 'waiting' if getattr(task, '_task_goal', '') or getattr(task, '_ai_goal', '') else 'idle'


def needs_careful_review(task):
    """纠错中的任务保持主模型复查，直到结束，不以快速复查覆盖用户纠正。"""
    goal = getattr(task, '_task_goal', '')
    corrected_goal, corrections = getattr(task, '_task_corrections', ('', []))
    missing_goal, count = getattr(task, '_missing_feedback', ('', 0))
    return bool(goal and (confirmed_steps(task) or verified_steps(task) or (corrected_goal == goal and corrections)
                         or (missing_goal == goal and count >= 2)))


def confirmed_completion(reply):
    """检查完成回答的字段一致性；语义仍取决于模型对当前画面的判断。"""
    return bool(reply.get('task_complete') is True
                and isinstance(reply.get('completion_evidence'), str)
                and reply['completion_evidence'].strip()
                and isinstance(reply.get('say'), str) and reply['say'].strip()
                and not reply.get('found') and not reply.get('has_box')
                and not reply.get('bbox_norm') and not reply.get('rect_logical')
                and not reply.get('expects_click') and not reply.get('steps')
                and not reply.get('current_action') and not reply.get('input_text')
                and not reply.get('visible_actions') and not reply.get('current_step_index')
                and reply.get('action_gesture') not in ('click', 'drag'))


def _saved_step(reply):
    fields = ('say', 'reason', 'steps', 'branches', 'label', 'current_action', 'current_step_index',
              'input_text', 'completion_condition', 'action_kind', 'action_gesture', 'capture_scope', 'verified_evidence')
    saved = {key: reply[key] for key in fields if key in reply}
    if isinstance(saved.get('steps'), list):
        saved['steps'] = list(saved['steps'])
    if isinstance(saved.get('branches'), list):
        saved['branches'] = plan_branches(saved['branches'], len(saved.get('steps') or []))
    return saved


def task_snapshot(goal, reply, scope, selection, completed=(), *, window=None, plan=None, verified=None, obstacles=()):
    """只保存恢复所需的文字和范围；丢弃坐标、截图及请求状态。"""
    identity = {key: window[key] for key in ('hwnd', 'pid', 'root_hwnd') if key in window} if window else None
    saved = {'goal': goal, 'reply': _saved_step(reply or {}), 'completed': list(completed), 'window': identity,
             'scope': scope, 'selection': tuple(selection) if selection else None}
    if verified:
        saved['verified'] = dict(verified)
    if obstacles:
        saved['obstacles'] = list(obstacles)
    if plan:
        items, index = plan
        saved['plan'] = ([_saved_step(item) for item in items], index)
    return saved


def plan_branches(items, total_steps):
    """保留能挂在实际步骤上的简短条件分支。"""
    result = []
    for item in (items or [])[:4]:
        if not isinstance(item, dict):
            continue
        index = item.get('after_step')
        condition, instruction = item.get('condition'), item.get('instruction')
        if (type(index) is int and 1 <= index <= total_steps
                and isinstance(condition, str) and condition.strip()
                and isinstance(instruction, str) and instruction.strip()):
            result.append({'after_step': index, 'condition': condition.strip()[:120],
                           'instruction': instruction.strip()[:240]})
    return result


def step_with_branches(text, index, branches):
    notes = [f"↳ 若{item['condition']} → {item['instruction']}"
             for item in branches if item['after_step'] == index]
    return '\n'.join([text, *notes])


def unlocated_step(reply):
    """保留操作说明，撤下只适用于旧画面的定位。"""
    return dict(reply, found=False, has_box=False, expects_click=False,
                rect_logical=None, rect_phys=None, bbox_norm=None, control_position=None)


def search_query(reply, following):
    """只从明确的搜索词与相邻结果步骤绑定本地核对。"""
    import re
    from .control_evidence import control_name, mentions_control
    field = reply.get('label') or ''
    if control_name(field) not in ('查找', '搜索', '筛选', 'search', 'find', 'filter'):
        return ''
    action = reply.get('current_action') or ''
    if not mentions_control(action, field) or not any(word in action for word in ('输入', '键入')):
        return ''
    if re.search(r'(?:然后|接着|并|再|[，,；;。])\s*(?:按下|按|点击|双击|选择|提交|保存|导出)', action):
        return ''
    query = (reply.get('input_text') or '').strip()
    if not query:
        tail = re.search(r'(?:输入|键入)\s*(?:「([^」]+)」|“([^”]+)”|([a-zA-Z0-9][a-zA-Z0-9 _.+\-]*?))\s*[。.]?$', action)
        query = next((part for part in tail.groups() if part), '').strip() if tail else ''
    if not 0 < len(query) <= 64 or not query.isprintable():
        return ''
    result = following.get('current_action') or ''
    return query if any(word in result for word in ('结果', '列表')) and mentions_control(result, query) else ''


def written_steps_after(reply):
    """从有明确顺序的计划中取出后续文字步骤。"""
    steps = reply.get('steps') or []
    index = reply.get('current_step_index')
    if type(index) is not int or not 1 <= index <= len(steps):
        action = str(reply.get('current_action') or reply.get('label') or '').strip()
        matches = [i for i, text in enumerate(steps, 1)
                   if action and isinstance(text, str) and text.strip() == action]
        if len(matches) != 1:
            return []
        index = matches[0]
    branches = plan_branches(reply.get('branches'), len(steps))
    remainder = []
    for i, text in enumerate(steps[index:], index + 1):
        if not isinstance(text, str) or not text.strip():
            break
        action = text.strip()
        remainder.append(unlocated_step(dict(
            reply, current_action=action, label=action, current_step_index=i,
            say=step_with_branches(action, i, branches), visible_actions=[],
            input_text='', completion_condition='', action_kind='operation', action_gesture='confirm',
            control_check=None, entry_origin=None, verified_evidence='')))
    return remainder


def step_items(reply, completed=(), verified=None):
    """明确区分用户确认的动作和模型尚未验证的建议。"""
    reply = reply or {}
    steps = reply.get('steps') or []
    current = reply.get('current_step_index')
    branches = plan_branches(reply.get('branches'), len(steps))
    verified = verified or {}
    items = [(text + '（指路已核实）', True) for text in verified]
    items += [(text + '（你已确认）', True) for text in completed if text not in verified]
    for index, text in enumerate(steps, 1):
        if not isinstance(text, str) or not text.strip() or text.strip() in completed or text.strip() in verified:
            continue
        label = '当前建议 · ' if index == current else ''
        items.append((step_with_branches(label + text.strip(), index, branches), False))
    return [(index, text, done) for index, (text, done) in enumerate(items, 1)]


def feedback_note(goal, reply, action):
    if not goal or action not in ('done','refresh','missing'):
        return ''
    instructions = {
        'done': '用户明确确认当前这一步已经完成。接受确认并指导下一项未完成的操作，不要再检查或要求重做这一步；如下一步确有前置障碍，解释具体障碍，不循环要求点击旧入口。这不是结束整个任务，也不代表系统已验证结果。',
        'refresh': '用户要求重新查看。按新画面重新判断当前步骤，不假定用户已经完成操作，不沿用旧坐标。',
        'missing': '用户没有找到上一建议的目标。结合新画面纠正位置或提供更明确的可见入口；不要重复相同的无效建议，看不到或不明确时如实说明并简短澄清。',
    }
    reply = reply or {}
    previous = str(reply.get('say') or reply.get('reason') or '')[:1000]
    return (f'原始任务：{goal}\n'
            f'上一轮建议（尚未验证，可能有误）：{previous}\n'
            f'本次反馈：{FEEDBACK_LABELS[action]}。{instructions[action]}')


def feedback_actions(reply):
    """有操作目标或步骤时提供推进／纠错；纯解释和失败仍可重新查看。"""
    reply = reply or {}
    if reply.get('capture_scope') == 'text':
        return ('refresh',)
    if reply.get('steps') or reply.get('current_action') or (reply.get('found') and reply.get('has_box')):
        return ('done', 'refresh', 'missing')
    return ('refresh',)
