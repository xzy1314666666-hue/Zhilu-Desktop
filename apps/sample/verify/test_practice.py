"""模拟剪辑器里的失败、解锁、成功和落笔记，不操作真实桌面。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from test_screen_interactions import Host, evidence
from zhilu_sample import practice
from zhilu_sample import screen_interactions as screens
from zhilu_sample.learning_notes import LearningSession, draft_for, note_uri, write_note
from zhilu_sample.win32 import mousehook as mouse


class PracticeTest(unittest.TestCase):
    def test_task_note_preserves_native_evidence_and_separates_confirmations(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from zhilu_sample.learning_notes import read_replay_recipe

        with TemporaryDirectory() as directory:
            vault = Path(directory).resolve()
            (vault / '.obsidian').mkdir()
            session = LearningSession.from_task('在 Calc 查找 SUM', {'输入 SUM': '结果列表显示 SUM。'},
                                                ['输入 SUM', '检查计算范围'],
                                                [('输入 SUM', '查找词与这一步不同。在查找框输入 SUM。')] * 2)
            note = draft_for(vault, session)
            self.assertTrue(write_note(note))
            self.assertIn('## 自己确认的步骤\n\n- 检查计算范围', note.text)
            self.assertEqual(note.text.count('查找词与这一步不同'), 1)
            recipe = read_replay_recipe(vault, note.path)
            self.assertEqual(recipe.steps, ('输入 SUM。',))
            self.assertEqual(recipe.evidence, ('结果列表显示 SUM。',))
            self.assertTrue(draft_for(vault, session).existing)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_mouse_inputs_require_target_and_expected_action(self):
        shot, _ = evidence()
        payload = {'source': [.1, .2, .3, .4], 'target': [.6,.6,.9,.9],
                   'result': [.5,.5,1,1], 'application': 'Kdenlive',
                   'instruction': '按这一步操作', 'expected': '轨道出现片段'}
        start, end = (88, 96), (260, 190)
        for kind in practice.LABELS:
            if kind in ('shortcut', 'hover'):
                continue
            with self.subTest(kind=kind):
                plan = practice.parse_plan(dict(payload, kind=kind, modifier='Shift', direction='down',
                                                hold_ms=650), shot)
                flow = practice.GestureInput(plan)
                if kind == 'wheel':
                    self.assertEqual(flow.feed(mouse.WM_MOUSEWHEEL,start,0,True),'')
                    self.assertEqual(flow.feed(mouse.WM_MOUSEWHEEL,start,120<<16,True),'wrong_wheel')
                    self.assertEqual(flow.feed(mouse.WM_MOUSEWHEEL,start,((-120)&65535)<<16,True),'verify')
                    self.assertEqual(flow.feed(mouse.WM_MOUSEWHEEL,end,((-120)&65535)<<16,True),'outside_source')
                else:
                    press, release = practice.BUTTONS[kind]
                    self.assertEqual(flow.feed(press, end, 0, True), 'outside_source')
                    self.assertEqual(flow.feed(release, start, 0, True), '')
                    if kind == 'chord':
                        self.assertEqual(flow.feed(press, start, 0, False), 'needs_modifier')
                    self.assertEqual(flow.feed(press, start, 0, True, when=4.0), 'moving')
                    expected_point = end if kind in practice.MOVING else start
                    if kind == 'double_click':
                        self.assertEqual(flow.feed(release, start, 0, True, when=4.01), 'one_click')
                        self.assertEqual(flow.feed(press, start, 0, True, when=4.02), 'moving')
                    when = 5.0 if kind == 'hold' else 4.03
                    self.assertEqual(flow.feed(release, expected_point, 0, True, when=when), 'verify')
        self.assertIsNone(practice.parse_plan(dict(payload, kind='drag', target=[0,0,2,2]), shot))
        scaled = dict(payload, kind='click', source=[100,200,300,400], result=[500,500,1000,1000])
        self.assertEqual(practice.parse_plan(scaled, shot), practice.parse_plan(dict(payload, kind='click'), shot))
        self.assertIsNone(practice.parse_plan(dict(scaled, source=[.1,200,300,400]), shot))

    def test_menu_opens_each_level_without_a_screenshot_or_model_request(self):
        self.check_menu_handoff(has_owner=True)

    def test_each_gesture_stays_unverified_when_covered_and_can_be_cancelled(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        point = (80, 105)
        box = (70, 95, 160, 145)
        active = screen.practice = practice.Practice(screen)
        active.session = LearningSession('练习当前动作')
        with patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(mouse, 'cursor_physical', return_value=point), \
                patch.object(screens, 'capture_contains', return_value=False), \
                patch.object(active, 'queue_check') as check, \
                patch.object(screen, 'start_worker') as worker:
            for kind in practice.LABELS:
                with self.subTest(kind=kind):
                    screen.mode = 'practice'
                    plan = practice.PracticePlan(kind, box, box, box, '操作目标', '出现结果', '测试',
                                                 direction='down', modifier='Ctrl' if kind == 'chord' else '',
                                                 hold_ms=650, keys=('CTRL', 'F'))
                    active.show_plan(plan, shot, snapshot)
                    if kind == 'shortcut':
                        active.check_shortcut()
                    elif kind == 'wheel':
                        screen.mouse(mouse.WM_MOUSEWHEEL, *point, ((-120) & 65535) << 16)
                    elif kind != 'hover':
                        screen.mouse(practice.BUTTONS[kind][0], *point)
                    self.wait_for(lambda: '被遮住' in screen.card.message.text())
                    self.assertFalse(screen.drawing.isVisible())
                    screen.card.close_button.click()
                    self.assertEqual(screen.mode, '')
                    self.assertFalse(screen.card.isVisible())
                    self.assertFalse(active.session.verified)
            check.assert_not_called()
            worker.assert_not_called()

    def test_qt_menu_without_a_win32_owner_uses_the_main_window_control_tree(self):
        self.check_menu_handoff(has_owner=False)

    def test_switching_a_sheet_uses_local_selection_before_another_capture(self):
        owner = Host()
        owner._task_goal = '切到预算工作表'
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        payload = {'kind': 'click', 'source': [.17,.76,.4,.93], 'result': [.1,.1,.95,.95],
                   'instruction': '点击底部的预算标签', 'expected': '切到预算工作表', 'select_tab': '预算',
                   'tab_completes_goal': True}
        tab = {'box': (82, 217, 127, 243), 'identity': ((11,), (22,)), 'selected': False}

        def capture(worker):
            worker.window_snapshot = snapshot
            return shot

        def run(worker, handle):
            worker.ok.connect(handle)
            worker.run()
            worker.deleteLater()

        api = SimpleNamespace(top_window_at=lambda *_: snapshot['hwnd'])
        with patch.object(screen, 'target', return_value=owner._target_window), \
                patch.object(screen, 'start_worker', side_effect=run), \
                patch.object(screens, 'capture_contains', return_value=True), \
                patch('zhilu_sample.window_target.snapshot_valid', return_value=True), \
                patch('zhilu_sample.window_target.api_instance', return_value=api), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(practice.PracticeWorker, '_capture_for_request', autospec=True,
                             side_effect=capture) as get_frame, \
                patch('zhilu_sample.control_evidence.read_controls',
                      side_effect=([tab], [dict(tab, selected=True)])) as controls, \
                patch.object(practice.PracticeWorker, 'model_response', return_value=payload) as model:
            screen.begin('practice')
            self.assertEqual(screen.practice.plan.source, tab['box'])
            screen.mouse(mouse.WM_LBUTTONDOWN, 100, 226)
            screen.mouse(mouse.WM_LBUTTONUP, 100, 226)
            self.wait_for(lambda: screen.card.message.text().startswith('已核实'))
            self.assertIn('已切到「预算」', screen.card.message.text())
            self.assertEqual(screen.practice.session.verified, [(payload['instruction'], '已切到「预算」。')])
            note = screen.practice.session.note()
            self.assertIn('核实依据：已切到「预算」。', note)
            self.assertNotIn('## 自己确认的步骤', note)
            self.assertFalse(screen.card.next_step.isVisible())
            self.assertTrue(screen.card.finish_step.isVisible())
            self.assertEqual(controls.call_count, 2)
            self.assertTrue(all(call.kwargs['tab_name'] == '预算' for call in controls.call_args_list))
            get_frame.assert_called_once()
            model.assert_called_once()

    def test_guided_tab_handoff_does_not_capture_or_call_the_model(self):
        owner = Host()
        owner._task_goal = '切到预算工作表'
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        _, snapshot = evidence()
        tab = {'box': (82, 217, 127, 243), 'group_box': (45, 217, 190, 243),
               'identity': ((11,), (22,)), 'selected': False}
        moved_tab = dict(tab, box=(88, 216, 135, 242))
        action = '点击底部的预算标签'
        owner._task_reply = {'current_action': action, 'control_check': practice.TabCheck('预算', snapshot, tab)}

        def run(worker, handle):
            worker.ok.connect(handle)
            worker.run()
            worker.deleteLater()

        api = SimpleNamespace(top_window_at=lambda *_: snapshot['hwnd'])
        with patch.object(screen, 'target', return_value=owner._target_window), \
                patch.object(screen, 'start_worker', side_effect=run), \
                patch.object(screens, 'capture_contains', return_value=True), \
                patch('zhilu_sample.window_target.snapshot_valid', return_value=True), \
                patch('zhilu_sample.window_target.api_instance', return_value=api), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(owner, '_confirm_cloud_use') as consent, \
                patch.object(practice.PracticeWorker, '_capture_for_request') as capture, \
                patch('zhilu_sample.control_evidence.read_controls', side_effect=(
                    [tab], [tab], [dict(tab, active_name='概览')], [dict(tab, selected=True)], [dict(tab, selected=True)],
                    [tab], [moved_tab], [dict(moved_tab, selected=True)])), \
                patch.object(practice.PracticeWorker, 'model_response') as model:
            screen.begin('practice')
            self.assertEqual(screen.practice.before, (None, snapshot))
            self.assertEqual(screen.practice.plan.source, tab['box'])
            screen.mouse(mouse.WM_LBUTTONDOWN, 160, 180)
            self.wait_for(lambda: screen.card.next_step.text() == '恢复提示')
            screen.card.next_step.click()
            self.assertEqual(screen.practice.phase, 'ready')
            for x, expected in ((160, '当前是「概览」'), (100, '已核实 · 已切到「预算」')):
                screen.mouse(mouse.WM_LBUTTONDOWN, x, 226)
                screen.mouse(mouse.WM_LBUTTONUP, x, 226)
                self.wait_for(lambda: expected in screen.card.message.text())
                self.assertEqual(screen.practice.plan.source, tab['box'])
            self.assertEqual(screen.practice.session.verified, [(action, '已切到「预算」。')])
            self.assertFalse(screen.card.next_step.isVisible())
            self.assertTrue(screen.card.finish_step.isVisible())
            screen.begin('practice')
            self.assertIn('已核实 · 当前已切到「预算」', screen.card.message.text())
            self.assertFalse(screen.card.next_step.isVisible())
            self.assertEqual(screen.practice.session.verified, [(action, '已切到「预算」。')])
            screen.begin('practice')
            screen.mouse(mouse.WM_LBUTTONDOWN, 160, 180)
            self.wait_for(lambda: screen.card.next_step.text() == '恢复提示')
            screen.card.next_step.click()
            self.assertEqual(screen.practice.plan.source, moved_tab['box'])
            screen.mouse(mouse.WM_LBUTTONDOWN, 160, 180)
            self.wait_for(lambda: screen.card.next_step.text() == '恢复提示')
            screen.card.next_step.click()
            self.assertIn('已核实 · 当前已切到「预算」', screen.card.message.text())
            self.assertFalse(screen.card.next_step.isVisible())
            self.assertFalse(screen.drawing.isVisible())
            self.assertEqual(screen.practice.session.verified, [(action, '已切到「预算」。')])
            self.assertEqual(screen.practice.session.obstacles,
                             [(action, '当前是「概览」。切到「预算」后再核对。')])
            self.assertIn(f'{action} · 当前是「概览」。切到「预算」后再核对。', screen.practice.session.note())
            capture.assert_not_called()
            model.assert_not_called()
            consent.assert_not_called()

    def test_goal_already_on_screen_does_not_offer_another_recognition(self):
        owner = Host()
        owner._task_goal = '切到预算工作表'
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()

        def deliver(worker, handle):
            worker.window_snapshot = snapshot
            handle(worker._ask(shot))
            worker.deleteLater()

        with patch.object(screen, 'target', return_value=owner._target_window), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(screen, 'start_worker', side_effect=deliver) as run, \
                patch.object(practice.PracticeWorker, 'model_response', return_value={
                    'kind': 'done', 'observed': '预算工作表现在处于选中状态'}) as model:
            screen.begin('practice')
            self.assertIn('当前画面看起来已符合目标', screen.card.message.text())
            self.assertIn('预算工作表现在处于选中状态', screen.card.message.text())
            self.assertFalse(screen.card.next_step.isVisible())
            self.assertFalse(screen.drawing.isVisible())
            self.assertFalse(screen.practice.session.has_notes)
            run.assert_called_once()
            model.assert_called_once()

    def test_unreliable_tab_state_never_reports_verified_by_itself(self):
        shot, snapshot = evidence()
        box = (82, 217, 127, 243)
        before = {'box': box, 'identity': ((11,), (22,)), 'selected': False}
        plan = practice.PracticePlan('click', box, box, box, '点击预算', '切到预算', '表格',
                                     tab_name='预算', tab_before=before)
        worker = practice.PracticeWorker('切到预算', object(), None, before=(shot, snapshot), plan=plan)
        after = dict(before, selected=True)
        for case in (None, before, dict(after, identity=((11,), (50,))), dict(after, box=(88, 217, 128, 243))):
            with self.subTest(case=case), patch.object(worker, '_tab_state', return_value=case), \
                    patch.object(practice.GroundingWorker, 'run') as fallback:
                worker.run()
                fallback.assert_called_once()

    def check_menu_handoff(self, *, has_owner):
        owner = Host()
        owner._task_goal = '显示时间线'
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        before, snapshot = evidence()
        after, _ = evidence(changed=True)
        opener = {'kind': 'click', 'source': [.1,.1,.2,.2], 'result': [.5,.1,.95,.95],
                  'instruction': '打开视图菜单', 'expected': '时间线面板可见',
                  'menu_path': [{'label': '显示', 'kind': 'hover'}, {'label': '时间线', 'kind': 'click'}]}
        first = {'hwnd': 21, 'pid': 20, 'rect': [103,75,92,65]}
        second = {'hwnd': 22, 'pid': 20, 'rect': [200,80,111,75]}
        popups = []
        cursor = [68, 65]
        captures = []

        def hit(x, y):
            for popup in reversed(popups):
                l, t, w, h = popup['rect']
                if l <= x < l+w and t <= y < t+h:
                    return popup['hwnd']
            return snapshot['hwnd']

        def capture(worker):
            worker.window_snapshot = dict(snapshot, popups=list(popups))
            captures.append(worker.plan)
            return before if len(captures) == 1 else after

        def controls(_snapshot, _cancelled, *, popup_handles, **kwargs):
            self.assertEqual(popup_handles, (popups[-1]['hwnd'],) if has_owner else None)
            self.assertTrue(kwargs['menu_only'])
            if len(popups) == 1:
                return [{'name':'显&示', 'type':'menuitem', 'bbox':[300,230,490,330]}]
            return [{'name':'时间线', 'type':'menuitem', 'bbox':[595,260,880,390]}]

        def run(worker, handle):
            worker.ok.connect(handle)
            worker.run()
            worker.deleteLater()

        def menu_layer(hwnd, root):
            for popup in popups:
                if not has_owner and root == snapshot['hwnd'] and hwnd == popup['hwnd']:
                    return {'hwnd': hwnd, 'rect': popup['rect']}
            return None

        api = SimpleNamespace(top_window_at=hit, menu_layer=menu_layer)
        replies = [opener, {'status':'verified', 'observed':'时间线面板可见', 'complete':True}]
        with patch.object(screen, 'target', return_value=owner._target_window), \
                patch.object(screen, 'start_worker', side_effect=run), \
                patch.object(practice.PracticeWorker, '_capture_for_request', capture), \
                patch('zhilu_sample.window_target.target_rect', return_value=snapshot['rect']), \
                patch('zhilu_sample.window_target.popup_snapshot', side_effect=lambda _target: list(popups) if has_owner else []), \
                patch('zhilu_sample.window_target.api_instance', return_value=api), \
                patch('zhilu_sample.window_target.snapshot_valid', return_value=True), \
                patch.object(screens, 'api_instance', return_value=api), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch('zhilu_sample.control_evidence.read_controls', side_effect=controls), \
                patch.object(mouse, 'cursor_physical', side_effect=lambda: tuple(cursor)), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(practice, 'ModelClient') as client:
            client.return_value.complete.side_effect = [
                SimpleNamespace(text=json.dumps(reply, ensure_ascii=False)) for reply in replies]
            screen.begin('practice')
            self.assertIn('显示', screen.card.message.text())
            screen.mouse(mouse.WM_LBUTTONDOWN, *cursor)
            screen.mouse(mouse.WM_LBUTTONUP, *cursor)
            popups.append(first)
            self.wait_for(lambda: screen.practice.plan and screen.practice.plan.kind == 'hover')
            self.assertIn('把鼠标停在「显示」上', screen.card.message.text())
            cursor[:] = [150, 90]
            active = screen.practice
            self.assertEqual(active.menu_hover(1), 0.0)
            cursor[:] = [190, 100]
            self.assertEqual(active.menu_hover(1.5), 0.0)
            self.assertEqual(active.phase, 'ready')
            cursor[:] = [150, 90]
            active.menu_hover(2)
            active.menu_hover(2.4)
            popups.append(second)
            self.wait_for(lambda: active.plan and active.plan.menu_label == '时间线')
            self.assertIn('点击「时间线」', screen.card.message.text())
            if not has_owner:
                self.assertEqual([item['hwnd'] for item in active.before[1]['menu_layers']], [21,22])
            self.assertEqual(len(captures), 1)
            self.assertEqual(client.return_value.complete.call_count, 1)
            screen.mouse(mouse.WM_LBUTTONDOWN, 240, 100)
            screen.mouse(mouse.WM_LBUTTONUP, 240, 100)
            popups.clear()
            self.wait_for(lambda: screen.card.message.text().startswith('已核实'))
            self.assertEqual(len(captures), 2)
            self.assertEqual(client.return_value.complete.call_count, 2)
            self.assertEqual(len(active.session.verified), 3)

    def test_menu_visual_fallback_requires_the_exact_requested_item(self):
        shot, snapshot = evidence()
        after, _ = evidence(changed=True)
        plan = practice.parse_plan({
            'kind': 'right', 'source': [.1,.2,.3,.4], 'result': [.2,.3,.4,.5],
            'instruction': '右键打开菜单', 'expected': '出现目标面板',
            'menu_path': [{'label':'时间线', 'kind':'click'}],
        }, shot)
        worker = practice.PracticeWorker('打开时间线', None, None, before=(shot, snapshot), plan=plan)
        worker.window_snapshot = snapshot
        with patch.object(practice, 'ModelClient') as client:
            finish = client.return_value.complete
            for label, expected in (('时间', 'unknown'), ('时间线', 'verified')):
                finish.return_value = SimpleNamespace(text=json.dumps(
                    {'status':'verified', 'complete':True, 'menu_item':{'label':label,'source':[.6,.3,.85,.4]}},
                    ensure_ascii=False))
                result = worker._ask(after)
                self.assertEqual(result['status'], expected)
                self.assertFalse(result.get('complete'))
            self.assertEqual(result['menu_plan'].menu_label, '时间线')

    def test_menu_entry_control_corrects_model_coordinates_that_hit_the_next_menu(self):
        shot, snapshot = evidence()
        owner = Host()
        self.addCleanup(owner.close)
        worker = practice.PracticeWorker('从 View 隐藏时间线', owner._target_window, None)
        worker.window_snapshot = snapshot
        response = {'kind':'click', 'menu_entry':'View', 'source':[230,75,310,170],
                    'result':'点击 Timeline 后底部时间线消失', 'instruction':'点击 View', 'expected':'时间线消失',
                    'menu_path':[{'label':'Timeline','kind':'click'}]}
        controls = [{'name':'&View','type':'menuitem','bbox':[140,75,220,170]},
                    {'name':'Media','type':'menuitem','bbox':[230,75,310,170]}]
        with patch.object(practice, 'ModelClient') as client, \
                patch.object(practice, 'read_controls', return_value=controls):
            client.return_value.complete.return_value = SimpleNamespace(text=json.dumps(response))
            output = worker._ask(shot)['plan']
            self.assertEqual(output.source, practice.physical_box(controls[0]['bbox'], shot))
            self.assertEqual(output.target, output.source)
            self.assertEqual(output.result, practice.physical_box([0,0,1000,1000], shot))

    def test_shortcut_reads_only_the_current_combination_in_the_target_window(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        payload = {'kind': 'shortcut', 'source': [.1, .2, .3, .4], 'result': [.5, .5, .9, .9],
                   'instruction': '按 Ctrl + F 搜索', 'expected': '出现搜索框'}
        for bad in (['WIN', 'F'], ['F', 'CTRL'], ['ESC'], ['CTRL', 'CTRL'], ['CTRL', {}]):
            self.assertIsNone(practice.parse_plan(dict(payload, keys=bad), shot))
        active = practice.Practice(screen)
        screen.practice = active
        active.session = LearningSession('打开搜索框')
        active.plan = practice.parse_plan(dict(payload, keys=['Ctrl', 'F']), shot)
        active.before, active.phase, screen.mode = (shot, snapshot), 'ready', 'practice'
        pressed = set()
        api = SimpleNamespace(foreground=lambda: snapshot['hwnd'])
        with patch.object(practice, 'api_instance', return_value=api), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(screens, 'capture_contains', return_value=True) as visible, \
                patch.object(practice, 'key_down', side_effect=lambda key: key in pressed) as state, \
                patch.object(active, 'queue_check') as check:
            pressed.update((0x11, ord('F')))
            active.poll_shortcut()
            check.assert_not_called()  # 用户在提示出现前就按着 F
            pressed.clear()
            active.poll_shortcut()
            pressed.add(ord('F'))
            active.poll_shortcut()
            check.assert_not_called()
            self.assertIn('照框旁的按键顺序', screen.card.message.text())
            pressed.clear()
            active.poll_shortcut()
            pressed.add(0x11)
            active.poll_shortcut()
            self.assertEqual(active.shortcut_cue, '再按 F')
            pressed.add(ord('F'))
            active.poll_shortcut()
            self.assertEqual(active.phase, 'shortcut_pressed')
            self.assertEqual(active.shortcut_cue, '松开 F')
            active.poll_shortcut()
            check.assert_not_called()
            pressed.remove(ord('F'))
            active.poll_shortcut()
            check.assert_called_once_with(260)
            self.assertEqual(active.phase, 'settling')
            self.assertEqual({call.args[0] for call in state.call_args_list},
                             {ord('F'), 0x10, 0x11, 0x12, 0x5B, 0x5C})
            self.assertEqual(visible.call_count, 2)

            active.phase = 'ready'
            api.foreground = lambda: 999
            state.reset_mock()
            active.poll_shortcut()
            state.assert_not_called()
            api.foreground = lambda: snapshot['hwnd']
            active.poll_shortcut()
            visible.return_value = False
            pressed.add(ord('F'))
            active.poll_shortcut()
            self.assertEqual(active.phase, 'restore')
            check.assert_called_once_with(260)
            screen.dismiss()
            self.assertFalse(active.shortcut_timer.isActive())

    def test_shortcut_rejects_window_switch_or_new_cover_before_release(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        box = (70, 95, 160, 145)
        plan = practice.PracticePlan('shortcut', box, box, box, '按 Ctrl + F', '出现搜索框', '测试', keys=('CTRL', 'F'))
        active = screen.practice = practice.Practice(screen)
        active.session = LearningSession('打开搜索框')
        api = SimpleNamespace(foreground=lambda: snapshot['hwnd'])
        screen.mode = 'practice'
        with patch.object(practice, 'api_instance', return_value=api), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(screens, 'capture_contains', return_value=True) as visible, \
                patch.object(active, 'queue_check') as check:
            for situation in ('切窗', '遮挡'):
                with self.subTest(situation=situation):
                    visible.return_value = True
                    api.foreground = lambda: snapshot['hwnd']
                    active.show_plan(plan, shot, snapshot)
                    active.check_shortcut(wait_for_release=True)
                    self.assertEqual(active.phase, 'shortcut_pressed')
                    if situation == '切窗':
                        api.foreground = lambda: 999
                    else:
                        visible.return_value = False
                    active.poll_shortcut()
                    self.wait_for(lambda: active.phase == 'restore' and screen.card.next_step.text() == '恢复提示')
                    api.foreground = lambda: snapshot['hwnd']
                    active.poll_shortcut()
                    check.assert_not_called()

    def test_text_entry_confirmation_keeps_ime_keys_and_never_captures_input(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        plan = practice.parse_plan({
            'kind': 'type', 'source': [.1, .2, .3, .4],
            'instruction': '在表名框填入测试表名', 'expected': '表名修改',
        }, shot)
        active = practice.Practice(screen)
        screen.practice = active
        active.session = LearningSession('重命名工作表')
        active.plan, active.before, active.gesture = plan, (shot, snapshot), practice.GestureInput(plan)
        active.phase = 'ready'
        screen.mode = 'practice'
        with patch.object(screens, 'capture_contains', return_value=True), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=True) as key_state, \
                patch.object(screen, 'start_worker') as worker:
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONDOWN, 80, 105))
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONUP, 80, 105))
            self.wait_for(screen.card.next_step.isVisible)
            self.assertEqual(screen.card.next_step.text(), '我已完成输入')
            active.tick()
            key_state.assert_not_called()
            screen.card.next_step.click()
            self.assertEqual(active.session.confirmed_inputs, 1)
            self.assertFalse(active.session.verified)
            self.assertIn('由你确认', screen.card.message.text())
            self.assertIn('自己确认的步骤', active.session.note())
            worker.assert_not_called()

    def test_shortcut_with_no_visible_result_retries_at_the_same_target_without_cloud(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        plan = practice.parse_plan({
            'kind': 'shortcut', 'source': [.1, .2, .3, .4], 'result': [.5, .5, .9, .9],
            'keys': ['F2'], 'instruction': '按 F2 进入编辑', 'expected': '出现编辑光标',
        }, shot)
        worker = practice.PracticeWorker('进入编辑', None, None, before=(shot, snapshot),
                                         plan=plan, check_obstacle=True)
        worker.window_snapshot = snapshot
        with patch.object(practice, 'ModelClient') as client:
            result = worker._ask(shot)
            self.assertEqual(result['status'], 'unchanged')
            client.assert_not_called()

        active = practice.Practice(screen)
        screen.practice = active
        active.session = LearningSession('进入编辑')
        active.plan, active.before, active.phase, active.retry = plan, (shot, snapshot), 'checking', 1
        with patch.object(practice, 'snapshot_valid', return_value=True):
            active.checked(result, active.operation_revision)
            self.assertEqual(active.phase, 'ready')
            self.assertTrue(active.shortcut_timer.isActive())
            self.assertIn('再按一次', screen.card.message.text())
            self.assertFalse(active.session.verified)

    def test_double_click_respects_the_system_interval_and_bounds(self):
        shot, _ = evidence()
        plan = practice.parse_plan({
            'kind': 'double_click', 'source': [.1, .1, .5, .5], 'result': [.5, .5, .8, .9],
            'instruction': '双击素材', 'expected': '预览窗口出现素材',
        }, shot)
        with patch.object(practice, 'double_click_settings', return_value=(.5, 4, 4)):
            flow = practice.GestureInput(plan)

        def click(point, start):
            self.assertEqual(flow.feed(mouse.WM_LBUTTONDOWN, point, 0, True, when=start), 'moving')
            return flow.feed(mouse.WM_LBUTTONUP, point, 0, True, when=start + .02)

        self.assertEqual(click((70, 90), 1), 'one_click')
        self.assertEqual(click((70, 90), 1.6), 'one_click')
        self.assertEqual(click((83, 90), 1.7), 'one_click')
        self.assertEqual(click((84, 91), 1.8), 'verify')

    def test_continued_scroll_discards_old_result_and_unchanged_scroll_stays_local(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        plan = practice.parse_plan({
            'kind': 'wheel', 'source': [80, 80, 650, 710], 'result': [80, 80, 650, 710],
            'direction': 'down', 'instruction': '在列表中向下滚', 'expected': '看到下一组项目',
        }, shot)
        active = screen.practice = practice.Practice(screen)
        screen.mode = 'practice'
        active.window = owner._target_window
        active.session = LearningSession('找到下一组项目')
        pending = []

        def queue(worker, apply, *, on_error):
            screen.worker = worker
            worker.window_snapshot = snapshot
            pending.append((worker, apply))

        with patch.object(practice, 'snapshot_valid', return_value=True), \
             patch.object(practice, 'key_down', return_value=False), \
             patch.object(screens, 'capture_contains', return_value=True), \
             patch.object(screen, 'start_worker', side_effect=queue), \
             patch.object(practice.PracticeWorker, 'model_response') as model:
            active.show_plan(plan, shot, snapshot)
            x = (plan.source[0] + plan.source[2]) // 2
            y = (plan.source[1] + plan.source[3]) // 2
            screen.mouse(mouse.WM_MOUSEWHEEL, x, y, (-60 & 0xffff) << 16)
            self.wait_for(lambda: len(pending) == 1)
            original, stale = pending[0]
            for _ in range(3):
                screen.mouse(mouse.WM_MOUSEWHEEL, x, y, (-60 & 0xffff) << 16)
                QTest.qWait(25)
            self.assertTrue(original._cancelled())
            stale({'status': 'verified', 'observed': '旧画面', 'snapshot': snapshot})
            self.assertFalse(active.session.verified)
            self.assertEqual(active.phase, 'settling')
            QTest.qWait(310)
            self.assertEqual(len(pending), 1)
            screen.worker = None
            self.wait_for(lambda: len(pending) == 2)
            for count in (2, 3):
                worker, apply = pending[-1]
                self.assertIs(worker.before[0], shot)
                screen.worker = None
                apply(worker._ask(shot))
                if count == 2:
                    self.wait_for(lambda: len(pending) == 3)
            self.assertEqual(active.phase, 'ready')
            self.assertIn('目标区域没有滚动', screen.card.message.text())
            self.assertFalse(screen.card.next_step.isVisible())
            screen.mouse(mouse.WM_MOUSEWHEEL, x, y, 120 << 16)
            self.wait_for(lambda: '刚才向上滚了' in screen.card.message.text())
            with TemporaryDirectory() as folder:
                vault = Path(folder).resolve()
                (vault / '.obsidian').mkdir()
                draft = draft_for(vault, active.session)
                self.assertTrue(write_note(draft))
                saved = draft.path.read_text(encoding='utf-8')
                self.assertIn('在列表中向下滚 · 刚才向上滚了。这一步要向下滚。', saved)
                self.assertIn('这次练习没有核实到成功结果', saved)
            self.assertFalse(active.session.verified)
            model.assert_not_called()

    def test_live_modifier_and_mouse_cues_follow_press_and_release(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        active = screen.practice = practice.Practice(screen)
        active.session = LearningSession('把指定项目加到选区')
        screen.mode = 'practice'
        payload = {'source': [80, 80, 650, 710], 'result': [80, 80, 650, 710],
                   'instruction': '在列表中选中指定项目', 'expected': '列表中出现选中状态'}
        plan = practice.parse_plan(dict(payload, kind='chord', modifier='Ctrl'), shot)
        x = (plan.source[0] + plan.source[2]) // 2
        y = (plan.source[1] + plan.source[3]) // 2
        pressed = set()

        def cue():
            return screen.drawing.practice[-1][0][1]

        with patch.object(practice, 'snapshot_valid', return_value=True), \
             patch.object(practice, 'key_down', side_effect=pressed.__contains__) as keys, \
             patch.object(screens, 'capture_contains', return_value=True), \
             patch.object(practice, 'task_window_at', return_value=True), \
             patch.object(screen, 'start_worker') as worker:
            active.show_plan(plan, shot, snapshot)
            self.assertIn('按住 Ctrl 再单击', cue())
            pressed.add(practice.MODIFIERS['Ctrl'])
            active.tick()
            self.assertEqual(cue(), '保持 Ctrl 按住，在框内点一下')
            screen.mouse(mouse.WM_LBUTTONDOWN, x, y)
            active.tick()
            self.assertEqual(cue(), '松开左键，继续按住 Ctrl')
            pressed.clear()
            active.tick()
            self.assertIn('Ctrl 已松开', cue())
            pressed.add(practice.MODIFIERS['Ctrl'])
            active.tick()
            self.assertIn('松开左键后重试', cue())
            screen.mouse(mouse.WM_LBUTTONUP, x, y)
            self.wait_for(lambda: screen.card.next_step.text() == '恢复提示')
            self.assertIn('单击完成后再松开', screen.card.message.text())

            right = practice.parse_plan(dict(payload, kind='right'), shot)
            active.show_plan(right, shot, snapshot)
            self.assertEqual(cue(), '右键点一下')
            screen.mouse(mouse.WM_RBUTTONDOWN, x, y)
            active.tick()
            self.assertEqual(cue(), '松开右键')
            self.assertLessEqual({call.args[0] for call in keys.call_args_list}, {0x1B, practice.MODIFIERS['Ctrl']})
            worker.assert_not_called()

    def test_hold_releases_early_or_moves_without_verifying(self):
        shot, _ = evidence()
        payload = {'kind': 'hold', 'source': [.1, .1, .5, .5], 'result': [.5, .5, .8, .9],
                   'instruction': '长按素材', 'expected': '菜单出现'}
        self.assertIsNone(practice.parse_plan(payload, shot))
        plan = practice.parse_plan(dict(payload, hold_ms=650), shot)
        flow = practice.GestureInput(plan)
        start = (70, 90)
        self.assertEqual(flow.feed(mouse.WM_LBUTTONDOWN, start, 0, True, when=1), 'moving')
        self.assertEqual(flow.feed(mouse.WM_LBUTTONUP, start, 0, True, when=1.3), 'short_hold')
        self.assertEqual(flow.feed(mouse.WM_LBUTTONDOWN, start, 0, True, when=2), 'moving')
        self.assertEqual(flow.feed(mouse.WM_MOUSEMOVE, (110, 90), 0, True, when=2.1), 'moved_hold')
        self.assertEqual(flow.feed(mouse.WM_LBUTTONUP, start, 0, True, when=3), '')

    def test_hold_hides_its_countdown_when_a_foreign_window_covers_the_unchanged_pointer(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        plan = practice.parse_plan({'kind': 'hold', 'source': [.1, .2, .4, .5], 'result': [.5, .5, .9, .9],
                                    'instruction': '长按素材', 'expected': '菜单出现', 'hold_ms': 650}, shot)
        active = screen.practice = practice.Practice(screen)
        screen.mode = 'practice'
        active.session = LearningSession('长按素材')
        with patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(screens, 'capture_contains', return_value=True), \
                patch.object(practice, 'task_window_at', return_value=True) as at, \
                patch.object(active, 'queue_check') as check:
            active.show_plan(plan, shot, snapshot)
            screen.mouse(mouse.WM_LBUTTONDOWN, 80, 105)
            active.tick()
            self.assertTrue(screen.drawing.isVisible())
            at.return_value = False
            active.tick()
            self.wait_for(lambda: '目标位置被遮住' in screen.card.message.text())
            self.assertFalse(screen.drawing.isVisible())
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONUP, 80, 105))
            check.assert_not_called()

    def test_switching_away_discards_the_in_progress_hold_but_keeps_a_local_restore(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        box = (70, 95, 160, 145)
        plan = practice.PracticePlan('hold', box, box, box, '长按素材', '菜单出现', '测试', hold_ms=650)
        active = screen.practice = practice.Practice(screen)
        active.window = owner._target_window
        active.session = LearningSession('长按素材')
        screen.mode = 'practice'
        foreground = True

        def restore(worker, show):
            self.assertTrue(worker.restore_only)
            self.assertEqual(worker.target_window, owner._target_window)
            show({'plan': plan, 'shot': shot, 'snapshot': snapshot})

        with patch.object(practice, 'snapshot_valid', side_effect=lambda *_args, **_options: foreground), \
                patch.object(practice, 'follow_context_valid', side_effect=lambda *_args: foreground), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(screens, 'capture_contains', return_value=True), \
                patch.object(screen, 'start_worker', side_effect=restore) as worker, \
                patch.object(active, 'queue_check') as check:
            active.show_plan(plan, shot, snapshot)
            screen.mouse(mouse.WM_LBUTTONDOWN, 80, 105)
            self.assertEqual(active.phase, 'moving')
            foreground = False
            active.tick()
            self.wait_for(lambda: '切回原窗口' in screen.card.message.text())
            active.tick()
            self.assertFalse(screen.drawing.isVisible())
            screen.card.next_step.click()
            screen.mouse(mouse.WM_LBUTTONUP, 80, 105)
            worker.assert_not_called()
            check.assert_not_called()

            foreground = True
            screen.card.next_step.click()
            self.assertEqual(active.phase, 'ready')
            self.assertTrue(screen.drawing.isVisible())
            self.assertIsNone(active.gesture.started)
            worker.assert_called_once()
            check.assert_not_called()

    def test_double_click_first_release_shows_the_next_press_and_cancel_stops_it(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        plan = practice.parse_plan({
            'kind': 'double_click', 'source': [.1, .2, .3, .4], 'result': [.5, .5, .9, .9],
            'instruction': '双击素材', 'expected': '预览窗口出现素材',
        }, shot)
        active = practice.Practice(screen)
        screen.practice = active
        active.session = LearningSession('预览素材')
        active.plan, active.before, active.gesture = plan, (shot, snapshot), practice.GestureInput(plan)
        active.phase = 'ready'
        screen.mode = 'practice'
        with patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(screens, 'capture_contains', return_value=True) as belongs, \
                patch.object(active, 'queue_check') as check:
            screen.mouse(mouse.WM_LBUTTONDOWN, 80, 105)
            screen.mouse(mouse.WM_LBUTTONUP, 80, 105)
            active.tick()
            self.assertEqual(screen.drawing.practice[-1][0][1], '再点一次')
            check.assert_not_called()
            # 第二下之前目标被别的窗口挡住。鼠标原样交给系统，不参与核实。
            belongs.return_value = False
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONDOWN, 80, 105))
            self.wait_for(lambda: '目标位置被遮住' in screen.card.message.text())
            check.assert_not_called()
            screen.dismiss()
            self.assertFalse(screen.drawing.isVisible())
            screen.mouse(mouse.WM_LBUTTONDOWN, 80, 105)
            screen.mouse(mouse.WM_LBUTTONUP, 80, 105)
            check.assert_not_called()

    def wait_for(self, check):
        for _ in range(150):
            if check():
                return
            QTest.qWait(10)
        self.fail('未收到预期练习状态')

    def test_wrong_button_restores_the_step_with_only_a_local_frame(self):
        self.check_restoring_a_step(changed=False)

    def test_action_details_use_the_current_frame_and_close_when_user_starts(self):
        owner = Host()
        owner._task_goal = '把海岸素材放到 V2'
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        payload = {'kind': 'drag', 'source': [100,200,300,400], 'target': [600,400,900,900],
                   'result': [600,400,900,900], 'instruction': '把海岸素材拖到 V2',
                   'expected': 'V2 出现海岸片段', 'reason': '落在哪一行，就放进哪条轨道。'}

        def run(worker, handle):
            worker.window_snapshot = snapshot
            handle(worker._ask(shot))
            worker.deleteLater()

        with patch.object(screen, 'target', return_value=owner._target_window), \
                patch.object(screen, 'start_worker', side_effect=run) as task, \
                patch.object(screens, 'capture_contains', return_value=True), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(practice.PracticeWorker, 'model_response', return_value=payload) as model:
            screen.begin('practice')
            self.assertTrue(screen.card.action_help.isVisible())
            self.assertNotIn(payload['reason'], screen.card.message.text())
            self.assertFalse(screen.card.examples[0][1].isVisible())
            screen.card.action_help.click()
            self.assertEqual(screen.card.action_help.text(), '收起动作')
            self.assertEqual(screen.card.reason.text(), payload['reason'])
            for title, picture in screen.card.examples:
                self.assertTrue(title.isVisible())
                self.assertTrue(picture.isVisible())
                self.assertFalse(picture.pixmap().isNull())
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONDOWN, 80, 105))
            self.assertEqual(screen.practice.phase, 'moving')
            self.wait_for(lambda: not screen.card.examples[0][1].isVisible())
            task.assert_called_once()
            model.assert_called_once()

    def test_changed_frame_keeps_the_instruction_and_hides_the_old_box(self):
        self.check_restoring_a_step(changed=True)

    def test_covered_target_stays_unmarked_when_restoring(self):
        self.check_restoring_a_step(changed=False, covered=True)

    def check_restoring_a_step(self, *, changed, covered=False):
        owner = Host()
        owner._task_goal = '在素材区预览片段'
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        before, snapshot = evidence()
        after, _ = evidence(changed=changed)
        payload = {'kind': 'click', 'source': [.1,.2,.3,.4], 'result': [.5,.5,.9,.9],
                   'instruction': '点素材一次打开预览', 'expected': '右侧出现预览'}
        frames = iter((before, after))

        def capture(worker):
            worker.window_snapshot = snapshot
            return next(frames)

        def deliver(worker, handle):
            worker.ok.connect(handle)
            worker.run()
            worker.deleteLater()

        with patch.object(screen, 'target', return_value=owner._target_window), \
                patch.object(screen, 'start_worker', side_effect=deliver), \
                patch.object(screens, 'capture_contains', return_value=True) as visible, \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(practice.PracticeWorker, '_capture_for_request', autospec=True,
                             side_effect=capture) as get_frame, \
                patch.object(practice.PracticeWorker, 'model_response', return_value=payload) as model:
            screen.begin('practice')
            self.assertTrue(screen.drawing.isVisible())
            self.assertIsNone(screen.mouse(mouse.WM_RBUTTONDOWN, 80, 105))
            self.assertIsNone(screen.mouse(mouse.WM_RBUTTONUP, 80, 105))
            self.wait_for(screen.card.next_step.isVisible)
            self.assertIn('刚才按了右键', screen.card.message.text())
            self.assertIn('左键', screen.card.message.text())
            self.assertEqual(screen.card.next_step.text(), '恢复提示')
            self.assertFalse(screen.drawing.isVisible())
            get_frame.assert_called_once()
            visible.return_value = not covered
            screen.card.next_step.click()
            self.assertEqual(get_frame.call_count, 2)
            model.assert_called_once()
            if covered:
                self.wait_for(lambda: '目标位置还被遮住' in screen.card.message.text())
                self.assertFalse(screen.drawing.isVisible())
                self.assertEqual(screen.card.next_step.text(), '恢复提示')
                return
            self.assertIn(payload['instruction'], screen.card.message.text())
            if changed:
                self.assertIn('画面有变化', screen.card.message.text())
                self.assertFalse(screen.drawing.isVisible())
                self.assertEqual(screen.card.next_step.text(), '重新判断')
            else:
                self.assertTrue(screen.drawing.isVisible())
                self.assertEqual(screen.practice.phase, 'ready')
                self.assertFalse(screen.card.next_step.isVisible())
            self.assertFalse(screen.practice.session.verified)

    def test_drag_released_on_practice_card_does_not_stay_in_dragging_state(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        plan = practice.parse_plan({
            'kind': 'drag', 'source': [.1, .2, .3, .4], 'target': [.6, .4, .93, .9],
            'result': [.6, .4, .93, .9], 'instruction': '把素材拖到轨道', 'expected': '轨道出现片段',
        }, shot)
        active = practice.Practice(screen)
        screen.practice = active
        active.session = LearningSession('把素材拖到轨道')
        active.plan, active.before, active.gesture = plan, (shot, snapshot), practice.GestureInput(plan)
        active.phase = 'ready'
        screen.mode = 'practice'
        screen.status(plan.instruction)
        screen.card.setGeometry(QRect(195, 50, 230, 84))
        card_point = screen.card.geometry().center()
        source = 80, 105
        release = card_point.x(), card_point.y()
        with patch.object(screens, 'capture_contains', return_value=True), \
                patch.object(active, 'queue_check') as check:
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONDOWN, *source))
            self.assertEqual(active.phase, 'moving')
            self.assertFalse(screen.mouse(mouse.WM_RBUTTONUP, *release))
            self.assertEqual(active.phase, 'moving')
            self.assertFalse(screen.mouse(mouse.WM_LBUTTONUP, *release))
            self.assertEqual(active.phase, 'restore')
            self.assertIsNone(active.gesture.started)
            self.wait_for(screen.card.next_step.isVisible)
            self.assertEqual(screen.card.next_step.text(), '恢复提示')
            check.assert_not_called()

    def test_drop_shows_acknowledgement_before_result_capture(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        shot, snapshot = evidence()
        plan = practice.parse_plan({
            'kind': 'drag', 'source': [.1,.2,.3,.4], 'target': [.6,.4,.93,.9],
            'result': [.6,.4,.93,.9], 'instruction': '把素材拖到轨道', 'expected': '轨道出现片段',
        }, shot)
        active = practice.Practice(screen)
        screen.practice = active
        active.session = LearningSession('把素材拖到轨道')
        active.plan, active.before, active.gesture = plan, (shot, snapshot), practice.GestureInput(plan)
        screen.mode = 'practice'
        active.set_status(plan.instruction, phase='ready')
        with patch.object(screens, 'capture_contains', return_value=True), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(active, 'queue_check') as check:
            active.tick()
            screen.mouse(mouse.WM_LBUTTONDOWN, 80, 105)
            screen.mouse(mouse.WM_LBUTTONUP, 250, 155)
            QTest.qWait(20)
            self.assertIn('已松手', screen.card.message.text())
            self.assertIn('核对', screen.card.message.text())
            self.assertFalse(screen.drawing.isVisible())
            self.assertFalse(active.session.verified)
            check.assert_called_once_with(260)

    def test_drag_draws_the_actual_path_only_after_press(self):
        drawing = screens.ScreenDrawing()
        self.addCleanup(drawing.close)
        screen = QRect(0, 0, 320, 230)
        source = QRect(20, 30, 40, 30)
        target = QRect(160, 130, 110, 60)
        plan = SimpleNamespace(kind='drag')
        midpoint = QPoint(106, 95)

        drawing.draw_practice(screen, source, target, plan, 'ready', None, .5)
        ready = drawing.grab().toImage()
        self.assertEqual(ready.pixelColor(midpoint - drawing.pos()).alpha(), 0)

        pointer = QPoint(174, 147)
        drawing.draw_practice(screen, source, target, plan, 'moving', pointer, 1.0)
        moving = drawing.grab().toImage()
        self.assertGreater(moving.pixelColor(pointer + QPoint(7, 0) - drawing.pos()).alpha(), 0)

    def test_wheel_animates_its_direction_label_outside_the_scroll_region(self):
        drawing = screens.ScreenDrawing()
        self.addCleanup(drawing.close)
        screen = QRect(0, 0, 420, 300)
        region = QRect(50, 80, 250, 140)
        for direction, offset in [('up', QPoint(0, -3)), ('down', QPoint(0, 3)),
                                  ('left', QPoint(-3, 0)), ('right', QPoint(3, 0))]:
            with self.subTest(direction=direction):
                plan = SimpleNamespace(kind='wheel', direction=direction)
                drawing.draw_practice(screen, region, region, plan, 'ready', None, 0)
                stationary = drawing.practice[-1][0][0]
                drawing.draw_practice(screen, region, region, plan, 'scrolling', None, .5)
                cue = drawing.practice[-1][0][0]
                self.assertEqual(cue.topLeft() - stationary.topLeft(), offset)
                self.assertFalse(cue.intersects(region))

    def test_hold_demo_waits_until_the_configured_time_to_show_release(self):
        drawing = screens.ScreenDrawing()
        self.addCleanup(drawing.close)
        screen = QRect(0, 0, 420, 300)
        region = QRect(50, 80, 120, 40)
        plan = SimpleNamespace(kind='hold', hold_ms=1600)
        for elapsed, cue in ((0.1, '按住别动'), (1.81, '继续按住'), (1.90, '现在松手')):
            drawing.draw_action_demo(screen, region, region, plan, elapsed, animate=True)
            self.assertEqual(drawing.practice[-1][0][1], cue)

    def test_practice_tags_avoid_edge_targets_and_each_other(self):
        drawing = screens.ScreenDrawing()
        self.addCleanup(drawing.close)
        screen = QRect(-420, 20, 420, 300)
        tall = QRect(-280, 22, 130, 294)
        drawing.draw_practice(screen, tall, tall, SimpleNamespace(kind='right'), 'ready', None, 0)
        [(tag, _)] = drawing.practice[-1]
        self.assertTrue(screen.contains(tag))
        self.assertFalse(tag.intersects(tall))

        source = QRect(-270, 70, 80, 35)
        target = QRect(-275, 43, 110, 25)
        drawing.draw_practice(screen, source, target, SimpleNamespace(kind='drag'), 'ready', None, 0)
        tags = [box for box, _ in drawing.practice[-1]]
        self.assertEqual(len(tags), 2)
        self.assertFalse(tags[0].intersects(tags[1]))
        self.assertTrue(all(screen.contains(tag) and not tag.intersects(source) and not tag.intersects(target)
                            for tag in tags))

        drawing.draw_practice(screen, screen, screen, SimpleNamespace(kind='wheel', direction='down'),
                              'scrolling', None, .5)
        self.assertEqual(drawing.practice[-1], [])

    def test_slider_release_outside_the_groove_reaches_result_verification(self):
        shot, _ = evidence()
        plan = practice.parse_plan({
            'kind': 'slider', 'source': [100, 400, 170, 480], 'target': [600, 400, 670, 480],
            'result': [710, 380, 890, 500], 'instruction': '拖到 75', 'expected': '数值显示 75',
        }, shot)
        origin, landing = (61, 130), (220, 157)
        self.assertFalse(practice.contains(plan.target, landing))
        gesture = practice.GestureInput(plan)
        self.assertEqual(gesture.feed(mouse.WM_LBUTTONDOWN, origin, 0, True), 'moving')
        self.assertEqual(gesture.feed(mouse.WM_LBUTTONUP, landing, 0, True), 'verify')

    def test_wrong_slider_value_carries_the_correction_from_the_same_result(self):
        owner = Host()
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        before, snapshot = evidence()
        after, _ = evidence(changed=True)
        payload = {'kind': 'slider', 'source': [100,400,170,480], 'target': [600,400,670,480],
                   'result': [610,380,890,560], 'instruction': '把滑块拖到 75', 'expected': '数值显示 75'}
        plan = practice.parse_plan(payload, before)
        worker = practice.PracticeWorker('调到 75', None, None, before=(before, snapshot), plan=plan)
        worker.window_snapshot = snapshot
        correction = dict(kind='slider', source=[480,400,541,480], target=payload['target'], result=payload['result'])
        raw = {'status': 'wrong_value', 'observed': '当前数值是 60。', 'next_step': correction, 'complete': True}
        with patch.object(worker, 'model_response', return_value=raw):
            wrong = worker._ask(after)
        self.assertEqual(wrong['status'], 'wrong_value')
        self.assertFalse(wrong['complete'])
        active = practice.Practice(screen)
        screen.practice = active
        active.plan, active.before = plan, (before, snapshot)
        active.window = owner._target_window
        active.session = LearningSession('调到 75')

        def confirm(worker, callback, *, on_error):
            self.assertTrue(worker.restore_only)
            worker.window_snapshot = snapshot
            callback(worker._ask(fresh))

        for fresh, visible in ((after, True), (after, False), (before, True)):
            with self.subTest(fresh=fresh is after, visible=visible):
                active.plan, active.before = plan, (before, snapshot)
                with patch.object(practice, 'snapshot_valid', return_value=True), \
                        patch.object(practice, 'key_down', return_value=False), \
                        patch.object(screens, 'capture_contains', return_value=visible), \
                        patch.object(screen, 'start_worker', side_effect=confirm) as request, \
                        patch.object(practice.PracticeWorker, 'model_response') as model:
                    active.checked(wrong, active.operation_revision)
                    request.assert_called_once()
                    model.assert_not_called()
                self.assertIn(raw['observed'], screen.card.message.text())
                if fresh is after and visible:
                    self.assertEqual(active.phase, 'ready')
                    self.assertEqual(active.before, (after, snapshot))
                    self.assertIn('把当前滑块向右拖到目标框。', screen.card.message.text())
                    self.assertEqual(active.plan.expected, payload['expected'])
                    self.assertFalse(screen.card.next_step.isVisible())
                else:
                    self.assertEqual(active.phase, 'message')
                    self.assertIn('修正位置已变化或被遮住', screen.card.message.text())
                    self.assertEqual(screen.card.next_step.text(), '重新判断')
        self.assertFalse(active.session.verified)

    def test_drag_outside_suggested_box_checks_the_landing_area(self):
        before, snapshot = evidence()
        after, _ = evidence(changed=True)
        plan = practice.parse_plan({
            'kind': 'drag', 'source': [.1, .1, .2, .2],
            'target': [.5, .4, .52, .42], 'result': [.5, .4, .52, .42],
            'instruction': '把素材放到 V2', 'expected': 'V2 出现素材',
        }, before)
        origin, landing = (65, 65), (260, 150)
        self.assertFalse(practice.contains(plan.target, landing))
        gesture = practice.GestureInput(plan)
        self.assertEqual(gesture.feed(mouse.WM_LBUTTONDOWN, origin, 0, True), 'moving')
        self.assertEqual(gesture.feed(mouse.WM_LBUTTONUP, landing, 0, True), 'verify')
        worker = practice.PracticeWorker('把素材放到 V2', None, None,
                                         before=(before, snapshot), plan=plan, drop_point=landing)
        worker.window_snapshot = snapshot
        with patch.object(practice, 'ModelClient') as client:
            unchanged = worker._ask(before)
            self.assertEqual(unchanged['status'], 'unchanged')
            client.assert_not_called()
            client.return_value.complete.return_value = SimpleNamespace(
                text='{"status":"verified","observed":"V2 出现素材","complete":true}')
            outcome = worker._ask(after)
            self.assertEqual(outcome['status'], 'verified')
            self.assertTrue(outcome['complete'])
            call = client.return_value.complete.call_args.kwargs
            self.assertEqual(len(call['images']), 5)
            self.assertNotEqual(call['images'][2].tobytes(), call['images'][3].tobytes())

    def test_drag_does_not_record_a_clip_on_a_different_named_track(self):
        before, snapshot = evidence()
        after, _ = evidence(changed=True)
        plan = practice.parse_plan({
            'kind': 'drag', 'source': [.1, .1, .2, .2],
            'target': [.5, .4, .52, .42], 'result': [.5, .4, .52, .42],
            'instruction': '把素材放到 V2', 'expected': 'V2 出现素材', 'destination': 'V2',
        }, before)
        worker = practice.PracticeWorker('把素材放到 V2', None, None,
                                         before=(before, snapshot), plan=plan, drop_point=(260, 150))
        worker.window_snapshot = snapshot
        with patch.object(practice, 'ModelClient') as client:
            client.return_value.complete.return_value = SimpleNamespace(
                text=json.dumps({
                    'status': 'verified', 'observed': '素材出现在 V1',
                    'actual_destination': 'V1', 'complete': True,
                    'next_step': {
                        'kind': 'drag', 'source': [.68, .45, .84, .58],
                        'target': [.5, .25, .88, .37], 'destination': 'V2',
                        'instruction': '把 V1 上的片段拖到 V2', 'expected': 'V2 出现片段',
                    },
                }))
            rejected = worker._ask(after)
            self.assertEqual(rejected['status'], 'wrong_destination')
            self.assertFalse(rejected.get('complete', False))
            self.assertIn('V1', rejected['observed'])
            recovery = practice.PracticeWorker('把素材放到 V2', None, None, prepared=rejected['prepared'])
            recovery.window_snapshot = snapshot
            self.assertEqual(recovery._ask(after)['plan'].instruction, '把 V1 上的片段拖到 V2')
            self.assertEqual(client.return_value.complete.call_count, 1)
            client.return_value.complete.return_value = SimpleNamespace(
                text='{"status":"verified","observed":"素材出现在 V2","actual_destination":"V2","complete":true}')
            accepted = worker._ask(after)
            self.assertEqual(accepted['status'], 'verified')
            self.assertTrue(accepted['complete'])

    def test_named_kdenlive_wrong_track_guide_aligns_start_and_end_and_rejects_other_rows(self):
        before, snapshot = evidence()
        after, _ = evidence(changed=True)
        goal = '把 Coast.mpg 从项目素材库拖到 V2 视频轨道'
        plan = practice.parse_plan({
            'kind': 'drag', 'source': [.1, .1, .2, .2], 'target': [.4, .35, .95, .48],
            'result': [.5, .15, .95, .9], 'instruction': goal, 'expected': 'V2 出现 Coast.mpg',
            'application': 'Kdenlive', 'destination': 'V2',
        }, before)
        worker = practice.PracticeWorker(goal, None, None, before=(before, snapshot), plan=plan)
        worker.window_snapshot = snapshot
        repair = {'kind': 'drag', 'source': [.68, .6, .84, .75], 'target': [.4, .36, .95, .48],
                  'result': [.4, .36, .95, .48], 'destination': 'V2',
                  'instruction': '拖到另一轨', 'expected': '片段出现在 V2'}
        value = {'status': 'unknown', 'observed': '在 V1 看到片段', 'actual_destination': 'V1', 'next_step': repair}
        with patch.object(worker, 'model_response', return_value=value):
            answer = worker._ask(after)
            aligned = answer['prepared'].plan
            self.assertEqual(aligned.source[::2], aligned.target[::2])
            self.assertIn('向上直拖', aligned.instruction)
            self.assertLess(aligned.target[3], aligned.source[1])
            self.assertFalse(answer['complete'])
            value['next_step'] = dict(repair, target=[.4, .8, .95, .89])
            self.assertNotIn('prepared', worker._ask(after))

    def test_drag_into_locked_track_does_not_count_a_selection_tint_as_an_item(self):
        before, snapshot = evidence()
        selected, _ = evidence(color='#253c4b')
        added, _ = evidence(color='#253c4b', changed=True)
        plan = practice.parse_plan({
            'kind': 'drag', 'source': [.1, .1, .2, .2], 'target': [.5, .4, .94, .85],
            'result': [.5, .3, .94, .85], 'instruction': '把素材放到 V2',
            'expected': 'V2 出现素材', 'destination': 'V2', 'visual_change': 'item',
        }, before)
        worker = practice.PracticeWorker('把素材放到 V2', None, None, before=(before, snapshot),
                                         plan=plan, drop_point=(265, 150))
        worker.window_snapshot = snapshot
        with patch.object(practice, 'ModelClient') as client:
            client.return_value.complete.return_value = SimpleNamespace(
                text='{"status":"verified","observed":"V2 出现素材","actual_destination":"V2","complete":true}')
            self.assertEqual(worker._ask(selected)['status'], 'unchanged')
            client.assert_not_called()
            self.assertTrue(worker._ask(added)['complete'])
            worker.check_obstacle = True
            client.return_value.complete.return_value = SimpleNamespace(
                text='{"status":"blocked","observed":"V2 的锁是关闭的","complete":false}')
            self.assertEqual(worker._ask(selected)['status'], 'blocked')
            labels = client.return_value.complete.call_args.kwargs['image_labels']
            self.assertIn('状态图标', labels[0])

    def test_locked_drop_requires_recovery_before_writing_the_confirmed_result(self):
        owner = Host()
        owner._task_goal = '把海岸素材放到视频轨道'
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        before, snapshot = evidence()
        changed, _ = evidence(changed=True)
        shots = iter((before, before, before, before, changed, before, changed))
        drag = {'kind':'drag','source':[.1,.2,.3,.4],'target':[.6,.4,.93,.9],'result':[.6,.4,.93,.9],
                'instruction':'将海岸素材拖到视频轨道','expected':'视频轨道上出现海岸片段','application':'Kdenlive'}
        unlock = dict(drag, kind='click', source=[.6,.4,.93,.9], instruction='点击轨道的锁图标',
                      expected='锁图标变为解锁状态')
        replies = iter((drag, {'status':'blocked','observed':'目标轨道已锁定'}, unlock,
                        {'status':'verified','observed':'目标轨道已解锁'}, drag,
                        {'status':'verified','complete':True,'observed':'轨道出现海岸片段'}))

        def model(*args, **kwargs):
            return SimpleNamespace(text=json.dumps(next(replies), ensure_ascii=False))

        def worker_result(worker, handle):
            worker.window_snapshot = snapshot
            handle(worker._ask(next(shots)))
            worker.deleteLater()

        with patch.object(screen,'target',return_value=owner._target_window), \
                patch.object(screens,'capture_contains',return_value=True), \
                patch.object(practice,'snapshot_valid',return_value=True), \
                patch.object(practice,'key_down',return_value=False), \
                patch.object(practice,'ModelClient') as client, \
                patch.object(screen,'start_worker',side_effect=worker_result):
            client.return_value.complete.side_effect = model
            start, end = (80, 100), (250, 160)
            screen.begin('practice')
            self.assertEqual(screen.drawing.kind, 'practice')
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONDOWN, *start))
            self.assertIsNone(screen.mouse(mouse.WM_MOUSEMOVE, *end))
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONUP, *end))
            self.wait_for(lambda: '轨道已锁定' in screen.card.message.text())
            self.assertEqual(screen.card.next_step.text(), '重新判断')
            self.assertFalse(screen.practice.session.verified)
            screen.card.next_step.click()
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONDOWN, *end))
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONUP, *end))
            self.wait_for(lambda: '已解锁' in screen.card.message.text())
            screen.card.next_step.click()
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONDOWN, *start))
            self.assertIsNone(screen.mouse(mouse.WM_LBUTTONUP, *end))
            self.wait_for(lambda: screen.card.message.text().startswith('已核实')
                          and '出现海岸片段' in screen.card.message.text())
            self.assertFalse(screen.card.next_step.isVisible())
            self.assertTrue(screen.card.finish_step.isVisible())
            self.assertEqual(len(screen.practice.session.verified),2)
            with TemporaryDirectory() as directory:
                (Path(directory)/'.obsidian').mkdir()
                draft = draft_for(directory, screen.practice.session)
                self.assertFalse(draft.review)
                self.assertTrue(write_note(draft))
                content = draft.path.read_text(encoding='utf-8')
                self.assertIn('目标轨道已锁定',content)
                self.assertIn('轨道出现海岸片段',content)
                self.assertIn('下次独立复做',content)

    def test_next_step_reuses_verified_screen_without_a_third_model_call(self):
        owner = Host()
        owner._task_goal = '解锁后把素材放到 V2'
        screen = screens.ScreenInteractions(owner)
        self.addCleanup(screen.close)
        self.addCleanup(owner.close)
        before, snapshot = evidence()
        after, _ = evidence(changed=True)
        first = {'kind': 'click', 'source': [.6,.4,.9,.9], 'result': [.6,.4,.9,.9],
                 'instruction': '点击锁图标', 'expected': 'V2 解锁'}
        following = {'kind': 'drag', 'source': [.1,.2,.3,.4], 'target': [.6,.4,.9,.9],
                     'destination': 'V2', 'instruction': '把素材拖到 V2', 'expected': 'V2 出现素材'}
        replies = iter((first, {'status': 'verified', 'observed': 'V2 已解锁', 'next_step': following},
                        dict(following, result=following['target'], visual_change='item')))
        captures = iter((before, after, after))

        def worker_result(worker, handle):
            worker.window_snapshot = snapshot
            handle(worker._ask(next(captures)))
            worker.deleteLater()

        with patch.object(screen, 'target', return_value=owner._target_window), \
                patch.object(screens, 'capture_contains', return_value=True), \
                patch.object(practice, 'snapshot_valid', return_value=True), \
                patch.object(practice, 'key_down', return_value=False), \
                patch.object(practice, 'ModelClient') as client, \
                patch.object(screen, 'start_worker', side_effect=worker_result) as capture:
            client.return_value.complete.side_effect = lambda *_, **__: SimpleNamespace(
                text=json.dumps(next(replies), ensure_ascii=False))
            screen.begin('practice')
            screen.mouse(mouse.WM_LBUTTONDOWN, 260, 155)
            screen.mouse(mouse.WM_LBUTTONUP, 260, 155)
            self.wait_for(screen.card.next_step.isVisible)
            screen.card.next_step.click()
            self.assertEqual(screen.practice.plan.instruction, following['instruction'])
            self.assertTrue(screen.practice.plan.item_expected)
            self.assertEqual(screen.practice.plan.result, screen.practice.plan.target)
            self.assertEqual(len(screen.practice.session.verified), 1)
            self.assertEqual(capture.call_count, 3)
            self.assertEqual(client.return_value.complete.call_count, 2)

    def test_drag_preview_with_a_named_target_still_needs_its_actual_result_area(self):
        shot, _ = evidence()
        base = {'kind': 'drag', 'source': [.1,.2,.3,.4], 'target': [.6,.4,.9,.9],
                'destination': '背景', 'instruction': '把蓝色色样拖到背景', 'expected': '预览变蓝',
                'visual_change': 'appearance'}
        self.assertIsNone(practice.parse_plan(base, shot))
        self.assertIsNone(practice.parse_plan(dict(base, result=[1,1,0,0]), shot))
        plan = practice.parse_plan(dict(base, result=[.5,.4,.9,.9]), shot)
        self.assertFalse(plan.item_expected)
        self.assertNotEqual(plan.target, plan.result)

    def test_obsidian_retry_and_review_never_overwrite_existing_note(self):
        with TemporaryDirectory() as directory:
            (Path(directory)/'.obsidian').mkdir()
            session = LearningSession('放入轨道',application='Kdenlive')
            session.record('解锁','看到解锁图标')
            first = draft_for(directory,session)
            self.assertTrue(write_note(first))
            self.assertTrue(note_uri(first).startswith('obsidian://open?'))
            edited = first.text + '\n我的补充。\n'
            first.path.write_text(edited, encoding='utf-8')
            self.assertTrue(draft_for(directory,session).existing)
            with self.assertRaises(FileExistsError):
                write_note(first)
            session.record('拖到轨道','看到新片段')
            update = draft_for(directory,session)
            self.assertTrue(update.review)
            self.assertNotEqual(update.path, first.path)
            self.assertIn('原学习笔记 [[',update.text)
            self.assertTrue(write_note(update))
            self.assertEqual(first.path.read_text(encoding='utf-8'),edited)
            self.assertTrue(draft_for(directory,session).existing)

    def test_obsidian_uri_uses_percent_encoding_for_windows_paths(self):
        with TemporaryDirectory() as directory:
            vault = Path(directory) / '测试 Vault + # 1'
            (vault / '.obsidian').mkdir(parents=True)
            session = LearningSession('海岸 + 公路')
            session.record('拖放', '已入轨')
            draft = draft_for(vault,session)
            uri = note_uri(draft)
            self.assertIn('%20', uri)
            self.assertIn('%2B', uri)
            self.assertIn('%23', uri)
            self.assertNotIn('+', uri)
            self.assertEqual(parse_qs(urlsplit(uri).query)['path'], [str(draft.path)])
