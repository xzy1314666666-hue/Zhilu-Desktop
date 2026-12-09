"""分步推进、任务隔离和编号指引的离线验收；不采集桌面、不联网。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from contextlib import ExitStack
from unittest import TestCase, main
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from PIL import Image
from zhilu_sample import guidance as G, pipeline as P
from zhilu_sample.control_evidence import (
    CheckboxCheck, CheckboxIntent, CheckboxObservation, ControlPosition, DialogCheck, DialogObservation, MenuCheck,
    SearchCheck, SearchObservation, TabCheck,
)
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.inline_guide import InlineGuide
from zhilu_sample.win32 import mousehook
from zhilu_sample.window_target import WindowRef
from test_product_flow import OfflineWorker


class StepProgressTest(TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or QApplication([])

    def planned_overlay(self, *, native_tab=False, single_step=False, menu=False, dialog=False, checkbox=False,
                        goal='核对本月预算', steps=None, follow=True):
        OfflineWorker.created = []
        stack = ExitStack()
        self.addCleanup(stack.close)
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: default
        stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
        stack.enter_context(patch('zhilu_sample.overlay._load_pipeline', return_value=NS(GroundingWorker=OfflineWorker)))
        for method in ('snapshot_valid', 'follow_context_valid', 'task_window_at'):
            stack.enter_context(patch(f'zhilu_sample.window_target.{method}', return_value=True))
        if menu:
            stack.enter_context(patch('zhilu_sample.window_target.api_instance', return_value=NS(enabled=lambda _: True)))
        overlay = GlassOverlay(windowed=True)
        stack.callback(overlay.close)
        for method in ('_remember_target_window', '_snap_anim', '_blank_for_shot', 'guide_begin', 'guide_end'):
            stack.enter_context(patch.object(overlay, method))
        stack.enter_context(patch.object(overlay, '_confirm_cloud_use', return_value=True))
        stack.enter_context(patch.object(overlay, 'isVisible', return_value=True))
        overlay._target_window = NS(hwnd=10, pid=20, root_hwnd=10)
        snapshot = {'hwnd': 10, 'pid': 20, 'rect': [80, 80, 640, 480]}
        steps = steps or ['切到预算表', '核对 B2 的总额', '把差额记在 A3']
        if menu:
            steps = ['打开视图菜单', '点击时间线', '查看时间线面板']
        if dialog:
            steps = ['点击导出', '在导出设置里展开更多设置', '查看展开的格式选项']
        if checkbox:
            dialog = True
            steps = ['点击导出', '勾选更多设置', '找到颜色范围']
        if single_step:
            steps = steps[:1]
        check = None
        if native_tab:
            before = {'box': (120, 400, 180, 418), 'group_box': (90, 400, 290, 418),
                      'identity': ((7,), (8,)), 'selected': False, 'active_name': '概览'}
            check = TabCheck('预算表', snapshot, before)
        elif menu:
            opener = (90, 80, 128, 102)
            check = MenuCheck('视图', '时间线', snapshot, tuple(snapshot['rect']), opener,
                              (opener, (129, 80, 165, 102)))
        elif dialog:
            intent = CheckboxIntent(True, ('checkbox','颜色范围')) if checkbox else None
            check = DialogCheck('导出', '导出设置', '更多设置', 'checkbox', snapshot, (90, 80, 128, 102), checkbox=intent)
        overlay._input_submit(goal)
        first = OfflineWorker.created[-1]
        first.ok.emit(dict(found=True, has_box=True, confidence=.9, rect_logical=[120, 400, 60, 18],
                           current_action=steps[0], current_step_index=1, action_kind='entry',
                           label=check.name if check else '预算表', say=steps[0], steps=steps,
                           window_snapshot=snapshot, control_check=check))
        first.finished.emit()
        if follow:
            overlay._task_control_action('toggle_follow')
        overlay._coord_checked = True
        return overlay, snapshot, steps

    def click_step_link(self, panel, address):
        self.app.processEvents()
        reader = panel.reader
        document = reader.document()
        cursor = document.find('指出步骤')
        while not cursor.isNull() and cursor.charFormat().anchorHref() != address:
            cursor = document.find('指出步骤', cursor)
        self.assertFalse(cursor.isNull(), address)
        cursor.setPosition(cursor.selectionStart() + 1)
        reader.setTextCursor(cursor)
        reader.ensureCursorVisible()
        point = reader.cursorRect(cursor).center()
        self.assertEqual(reader.anchorAt(point), address)
        QTest.mouseClick(reader.viewport(), Qt.MouseButton.LeftButton, pos=point)

    def test_step_link_waits_for_current_request_then_locates_the_same_row(self):
        overlay, _, _ = self.planned_overlay()
        overlay._set_step_panel_visible(True)
        overlay._task_control_action('steps')
        overlay._worker = OfflineWorker.created[0]
        overlay._step_mode.enter((2, 0))
        self.assertIn('当前请求结束后', overlay.content.reader.toPlainText())
        self.assertFalse(overlay._step_mode.active)
        overlay._on_pipeline_finished()
        self.app.processEvents()
        self.assertTrue(overlay._step_mode.active)
        worker = OfflineWorker.created[-1]
        self.assertEqual(worker.step_mode_request['selected'], (2, 0))
        worker.finished.emit()

    def test_native_mode_button_can_open_a_paused_plan_and_locate_on_demand(self):
        from zhilu_sample.panel.content import task_control_rect
        overlay, _, _ = self.planned_overlay()
        overlay._set_step_panel_visible(True)
        overlay._task_paused = True
        panel = overlay.content
        QTest.mouseClick(panel, Qt.MouseButton.LeftButton,
                         pos=task_control_rect('delegate', panel.height()).center().toPoint())
        self.app.processEvents()
        self.assertTrue(overlay._step_mode.active)
        self.assertEqual(len(OfflineWorker.created), 1)
        overlay._inline_guide.action_buttons['locate'].click()
        worker = OfflineWorker.created[-1]
        self.assertEqual(worker.step_mode_request['action'], 'locate')
        self.assertFalse(overlay._task_paused)
        worker.finished.emit()

    def test_step_mode_reopens_at_first_repair_and_every_row_can_be_located(self):
        if not QFontDatabase.families():
            QFontDatabase.addApplicationFont('C:/Windows/Fonts/msyh.ttc')
        overlay, snapshot, _ = self.planned_overlay(goal='画一个蓝色矩形', follow=False,
                                                    steps=['点击「矩形」工具', '选中蓝色色块', '拖动鼠标画出蓝色矩形'])
        overlay._set_step_panel_visible(True)
        overlay._task_control_action('steps')
        panel = overlay.content
        self.assertEqual(panel.reader.toPlainText().count('指出步骤'), 3)
        self.click_step_link(panel, 'zhilu-step:2-0')
        self.assertTrue(overlay._step_mode.active)
        self.assertFalse(panel.isVisible())
        locate = OfflineWorker.created[-1]
        self.assertEqual(locate.step_mode_request['selected'], (2, 0))
        self.assertEqual(locate.step_mode_request['action'], 'locate')
        locate.ok.emit({'found': False, 'step_target': [2, 0], 'window_snapshot': snapshot,
                        'say': '当前颜色区域没有独立的蓝色色块。',
                        'repair_steps': ['点击编辑颜色', '在基本颜色中选择蓝色']})
        locate.finished.emit()
        self.assertFalse(overlay._step_mode.active)
        self.assertTrue(panel.isVisible())
        self.assertEqual(overlay._panel_tab, 'steps')
        rendered = panel.reader.toPlainText()
        self.assertEqual(rendered.count('指出步骤'), 5)
        self.assertLess(rendered.index('① 点击编辑颜色'), rendered.index('② 在基本颜色中选择蓝色'))
        self.assertIn('3. 拖动鼠标画出蓝色矩形', rendered)

        overlay._task_control_action('delegate')
        self.assertEqual(overlay._step_mode.selected, (2, 1))
        self.assertEqual(len(OfflineWorker.created), 2)
        card = overlay._inline_guide
        keys = ('locate', 'back', 'next', 'missing', 'refresh')
        buttons = [card.action_buttons[key] for key in keys]
        self.assertEqual([button.text() for button in buttons], ['指出来', '上一步', '下一步', '没找到', '核对进度'])
        self.assertEqual(sorted(buttons, key=lambda button: (button.y(), button.x())), buttons)
        self.assertTrue(card.mode_button.isVisible())
        card.action_buttons['next'].click()
        self.assertEqual(overlay._step_mode.selected, (2, 2))
        card.action_buttons['next'].click()
        self.assertEqual(overlay._step_mode.selected, (3, 0))
        self.assertEqual(len(OfflineWorker.created), 2)
        card.mode_button.click()
        self.click_step_link(panel, 'zhilu-step:2-2')
        child = OfflineWorker.created[-1]
        self.assertEqual(child.step_mode_request['selected'], (2, 2))
        with patch.object(overlay, '_step_location_visible', return_value=True):
            child.ok.emit({'found': True, 'has_box': True, 'confidence': .92, 'step_target': [2, 2],
                           'rect_logical': [180, 158, 100, 22], 'window_snapshot': snapshot,
                           'say': '选择基本颜色中的蓝色。'})
        child.finished.emit()
        overlay.guide_begin.assert_called_once()
        overlay._guide = marker = {}
        GlassOverlay._retract_operation_location(overlay, marker)
        self.assertTrue(card.isVisible())
        self.assertEqual(overlay._step_mode.selected, (2, 2))
        self.assertIsNone(overlay._step_mode.location_snapshot)

    def test_step_mode_judgment_can_jump_and_unknown_returns_to_steps(self):
        overlay, snapshot, steps = self.planned_overlay()
        overlay._task_control_action('delegate')
        mode, card = overlay._step_mode, overlay._inline_guide
        self.assertEqual(mode.selected, (1, 0))
        self.assertEqual(len(OfflineWorker.created), 1)
        card.action_buttons['refresh'].click()
        worker = OfflineWorker.created[-1]
        self.assertEqual(worker.step_mode_request['action'], 'judge')
        worker.ok.emit({'found': False, 'step_state': 'current', 'step_target': [3, 0],
                        'say': '现在可以记录差额。', 'follow_evidence': '差额已算出。',
                        'window_snapshot': snapshot})
        worker.finished.emit()
        self.assertTrue(mode.active)
        self.assertEqual(mode.selected, (3, 0))
        self.assertIn(steps[2], card.body.text())
        self.assertIn('差额已算出', card.body.text())
        card.action_buttons['refresh'].click()
        worker = OfflineWorker.created[-1]
        worker.ok.emit({'found': False, 'step_state': 'unknown', 'say': '需要看到预算表。'})
        worker.finished.emit()
        self.assertFalse(mode.active)
        self.assertEqual(overlay._panel_tab, 'steps')
        self.assertIn('需要看到预算表。', overlay.content.reader.toPlainText())
        overlay._task_control_action('chat')
        overlay._task_feedback('locate')
        retry = OfflineWorker.created[-1]
        self.assertEqual(retry.step_mode_request['selected'], (3, 0))
        retry.finished.emit()

    def test_window_failure_retries_original_step_without_adding_a_repair(self):
        overlay, _, _ = self.planned_overlay(steps=['选择矩形', '在颜色区域点击一个蓝色色块'])
        mode = overlay._step_mode
        mode.enter((2, 0))
        worker = OfflineWorker.created[-1]
        self.assertEqual(overlay._inline_guide.title.text(), '选择蓝色')
        worker.fail.emit('请切回要询问的窗口，再向指路提问')
        worker.finished.emit()
        self.assertEqual(mode.resume, (2, 0))
        self.assertIn('标题栏', mode.notes[2])
        self.assertEqual(mode.repairs, {})
        self.assertEqual(overlay._panel_tab, 'steps')
        mode.enter()
        self.assertEqual(mode.selected, (2, 0))

    def test_canvas_location_requires_visible_tool_state_before_dragging(self):
        overlay, snapshot, _ = self.planned_overlay(steps=['拖动鼠标画出蓝色矩形'])
        mode = overlay._step_mode
        mode.enter((1, 0))
        worker = OfflineWorker.created[-1]
        worker.ok.emit({'found': True, 'has_box': True, 'step_target': [1, 0],
                        'say': '在这里拖动。', 'rect_logical': [100, 200, 300, 200],
                        'window_snapshot': snapshot})
        worker.finished.emit()
        self.assertFalse(mode.active)
        self.assertIn('先核对画图工具栏', overlay.content.reader.toPlainText())

    def test_step_mode_sends_feedback_and_reopens_steps_before_reply(self):
        overlay, snapshot, _ = self.planned_overlay()
        overlay._task_control_action('delegate')
        card = overlay._inline_guide
        card.feedback_input.setText('没有这个选项，菜单里只有查看。')
        card.feedback_send.click()
        worker = OfflineWorker.created[-1]
        self.assertFalse(card.isVisible())
        self.assertEqual(overlay._panel_tab, 'steps')
        self.assertEqual(worker.step_mode_request['feedback'], '没有这个选项，菜单里只有查看。')
        worker.ok.emit({'found': False, 'step_state': 'blocked', 'step_target': [1, 0],
                        'say': '先从查看菜单切换到预算表。', 'repair_steps': ['点击查看菜单'],
                        'window_snapshot': snapshot})
        worker.finished.emit()
        self.assertIn('① 点击查看菜单', overlay.content.reader.toPlainText())
        overlay._task_control_action('delegate')
        self.assertEqual(overlay._step_mode.selected, (1, 1))

    def test_chat_locate_after_feedback_retries_fourth_step(self):
        steps = ['选蓝色', '选择矩形', '画出矩形', '点击文字工具 A', '输入指定文字']
        cases = (
            ({'step_target': [4, 0], 'say': '文字工具是工具栏的 A 图标。'}, (4, 0)),
            ({'step_target': [4, 0], 'repair_steps': ['展开工具栏后选择 A']}, (4, 1)),
            ({'step_target': [1, 0], 'repair_steps': ['重新选择蓝色']}, (4, 0)),
        )
        for result, expected in cases:
            with self.subTest(result=result):
                overlay, _, _ = self.planned_overlay(steps=steps, follow=False)
                mode = overlay._step_mode
                mode.enter((4, 0))
                OfflineWorker.created[-1].finished.emit()
                overlay._inline_guide.action_buttons['missing'].click()
                feedback = OfflineWorker.created[-1]
                self.assertEqual(feedback.step_mode_request['selected'], (4, 0))
                feedback.ok.emit(result)
                feedback.finished.emit()
                self.assertEqual(overlay._panel_tab, 'steps')
                self.assertEqual(overlay._task_reply['current_step_index'], 1)
                self.assertNotIn(1, mode.repairs)
                overlay._task_control_action('chat')
                overlay._task_feedback('locate')
                retry = OfflineWorker.created[-1]
                self.assertEqual(mode.selected, expected)
                self.assertEqual(retry.step_mode_request['action'], 'locate')
                self.assertEqual(retry.step_mode_request['selected'], expected)
                retry.finished.emit()

    def test_followup_keeps_main_plan_and_explicit_alternative_only_changes_its_step(self):
        initial = ['打开桌面微信', '打开联系人对话', '发送消息']
        overlay, snapshot, _ = self.planned_overlay(goal='在微信发送消息', steps=initial, follow=False)
        mode = overlay._step_mode
        for question, kind, repairs in (
            ('电脑没装桌面客户端，这一步卡住了。', 'keep', ['检查系统应用列表里是否有微信']),
            ('能不能换个方法？', 'replace', ['在浏览器打开可用的微信客户端', '登录微信']),
        ):
            overlay._input_submit(question)
            worker = OfflineWorker.created[-1]
            self.assertEqual(worker.task_plan_request['requested_edit'], kind)
            worker.ok.emit(dict(found=False, window_snapshot=snapshot, task_relation='continue',
                                step_target=[1, 0], step_edit=kind, repair_steps=repairs,
                                replacement_step='打开浏览器中的微信', say='这是当前步骤的处理方法。',
                                steps=['模型误生成的新任务清单']))
            worker.finished.emit()
            self.assertNotIn('模型误生成', overlay.content.reader.toPlainText())
            self.assertEqual(mode.steps[1:], tuple(initial[1:]))
            if kind == 'keep':
                self.assertEqual(mode.steps, tuple(initial))
                self.assertIn((1, 1), mode.rows())
        self.assertEqual(mode.steps[0], '打开浏览器中的微信')
        self.assertEqual(mode.resume, (1, 1))
        overlay._input_submit('换个任务，整理文件')
        self.assertEqual(len(OfflineWorker.created), 3)
        self.assertEqual(overlay._task_goal, '在微信发送消息')

    def test_save_commit_is_not_marked_when_folder_and_name_are_wrong(self):
        overlay, snapshot, _ = self.planned_overlay(goal='另存为指定的 PNG 文件',
                                                    steps=['把图片保存为 PNG'], follow=False)
        overlay._task_control_action('delegate')
        overlay._inline_guide.action_buttons['locate'].click()
        worker = OfflineWorker.created[-1]
        checks = {'directory': False, 'filename': False, 'format': True}
        worker.ok.emit(dict(found=True, has_box=True, step_target=[1, 0], confidence=.98,
                            label='保存(S)', target_kind='save_commit', save_checks=checks,
                            rect_logical=[180, 158, 100, 22], window_snapshot=snapshot,
                            say='请先修改文件名和保存目录。'))
        worker.finished.emit()
        overlay.guide_begin.assert_not_called()
        self.assertIn('保存前请先核对目录、文件名和格式', overlay.content.reader.toPlainText())
        self.assertTrue(any(row[0] == 'user' and '指出第 1 步' in row[1] for row in overlay._ai_thread))

    def test_skip_requires_user_intent_and_preserves_numbered_plan(self):
        overlay, _, initial = self.planned_overlay(follow=False)
        mode = overlay._step_mode
        result = {'step_target': [2, 0], 'step_edit': 'skip'}
        self.assertFalse(mode.apply_update(mode.make_request('ask', (2, 0), '请不要跳过这一步'), result))
        self.assertTrue(mode.apply_update(mode.make_request('ask', (2, 0), '能不能跳过这一步？'), result))
        self.assertEqual(mode.steps, tuple(initial))
        self.assertEqual(mode.resume, (3, 0))
        self.assertEqual(mode.skipped, {2})

    def test_save_verification_demands_directory_filename_and_format(self):
        overlay, _, _ = self.planned_overlay(goal='另存为指定 PNG',
                                             steps=['把图片保存到桌面'], follow=False)
        overlay._task_control_action('delegate')
        overlay._inline_guide.action_buttons['refresh'].click()
        worker = OfflineWorker.created[-1]
        worker.ok.emit(dict(found=False, step_state='complete', follow_evidence='画图标题已显示 PNG 文件名。',
                            say='已保存。', save_checks={'directory': False, 'filename': True, 'format': True}))
        worker.finished.emit()
        self.assertFalse(overlay._step_mode.active)
        self.assertIn('目前只能确认部分结果', overlay.content.reader.toPlainText())
        self.assertNotIn('已核实任务结果', overlay._ai_thread[-1][1])

    def test_step_model_confidence_alias_does_not_discard_valid_location(self):
        data = P._schemas.parse_response(
            '{"found":true,"step_target":[1,0],"bbox":[0.1,0.2,0.3,0.4],'
            '"target_kind":"control","conf":0.92,"replacement_step":null}')
        self.assertEqual(data.confidence, .92)
        self.assertEqual(data.step_target, [1, 0])
        self.assertFalse(P._schemas.check_ranges(data))

    def test_location_button_routes_click_pair_without_sending_mouse_to_menu(self):
        overlay, _, _ = self.planned_overlay(follow=False)
        overlay._task_control_action('delegate')
        tip = overlay._inline_guide
        button = tip.action_buttons['locate']
        point = button.mapToGlobal(button.rect().center())
        scale = overlay._dpr or 1
        x, y = round(point.x() * scale), round(point.y() * scale)
        self.assertTrue(overlay._on_hook_event(mousehook.WM_LBUTTONDOWN, x, y))
        self.assertEqual(len(OfflineWorker.created), 1)
        self.assertTrue(overlay._on_hook_event(mousehook.WM_LBUTTONUP, x, y))
        self.app.processEvents()
        worker = OfflineWorker.created[-1]
        self.assertEqual(worker.step_mode_request['action'], 'locate')
        self.assertEqual(tip.action_buttons['refresh'].text(), '取消识别')
        tip.action_buttons['refresh'].click()
        worker.cancel.assert_called_once()
        worker.finished.emit()

    def click_tab(self, overlay, *points):
        callbacks = []
        with patch('zhilu_sample.overlay.QTimer.singleShot', side_effect=lambda _, cb: callbacks.append(cb)):
            for x, y in points:
                self.assertFalse(overlay._on_hook_event(mousehook.WM_LBUTTONUP, x, y))
        for callback in callbacks:
            callback()
        return OfflineWorker.created[-1]

    def test_native_tab_verification_advances_known_step_and_marks_evidence(self):
        overlay, _, steps = self.planned_overlay(native_tab=True)
        worker = self.click_tab(overlay, (140, 407), (145, 408))
        self.assertEqual(len(OfflineWorker.created), 2)

        self.assertEqual(worker.control_check.name, '预算表')
        self.assertEqual(overlay._task_control_state()['status'], '正在核实切页结果')
        worker.ok.emit({'control_state': dict(worker.control_check.before, selected=True, active_name='预算表')})
        worker.finished.emit()
        self.assertEqual(G.verified_steps(overlay), {steps[0]: '已切到「预算表」。'})
        self.assertEqual(G.confirmed_steps(overlay), [])
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertIsNone(overlay._display_reply['control_check'])
        self.assertIn('已核实', overlay._ai_thread[-1][1])
        self.assertIn(steps[1], overlay._ai_thread[-1][1])
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_manual_window_continue_keeps_panel_visible_and_only_requests_unknown_step(self):
        overlay, _, steps = self.planned_overlay()
        self.assertEqual(OfflineWorker.created[0].options['capture_scope'], 'window')
        self.assertTrue(OfflineWorker.created[0].capture_allow_own_focus)
        overlay._blank_for_shot.assert_not_called()
        for next_step in steps[1:]:
            overlay._task_feedback('next')
            self.assertEqual(overlay._display_reply['current_action'], next_step)
        self.assertEqual(len(OfflineWorker.created), 1)
        overlay._task_feedback('next')
        self.assertEqual(len(OfflineWorker.created), 2)
        self.assertEqual(OfflineWorker.created[-1].options['capture_scope'], 'window')
        self.assertTrue(OfflineWorker.created[-1].capture_allow_own_focus)
        overlay._blank_for_shot.assert_not_called()
        OfflineWorker.created[-1].mark_blanked.assert_not_called()
        self.assertEqual(G.confirmed_steps(overlay), steps)
        self.assertEqual(G.verified_steps(overlay), {})
        OfflineWorker.created[-1].finished.emit()

    def test_native_tab_wrong_selection_keeps_the_step(self):
        overlay, _, steps = self.planned_overlay(native_tab=True)
        worker = self.click_tab(overlay, (100, 407))
        worker.ok.emit({'control_state': dict(worker.control_check.before, active_name='概览')})
        worker.finished.emit()
        self.assertEqual(overlay._display_reply['current_action'], steps[0])
        self.assertEqual(G.verified_steps(overlay), {})
        self.assertIn('当前是「概览」', overlay._inline_guide.body.text())
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_unknown_next_step_failure_keeps_local_back_and_forward(self):
        overlay, snapshot, steps = self.planned_overlay()
        for _ in steps:
            overlay._task_feedback('next')
        request = OfflineWorker.created[-1]
        request.fail.emit('模型请求超时，请稍后再试。')
        request.finished.emit()
        self.assertIn('进度已保留', overlay._ai_thread[-1][1])
        self.assertEqual(overlay._task_reply['current_action'], steps[-1])
        self.assertFalse(overlay._display_reply['has_box'])
        overlay._task_feedback('back')
        self.assertEqual(overlay._display_reply['current_action'], steps[-2])
        overlay._task_feedback('next')
        self.assertEqual(overlay._display_reply['current_action'], steps[-1])
        self.assertEqual(len(OfflineWorker.created), 2)
        self.assertEqual(G.confirmed_steps(overlay), steps)
        self.assertEqual(G.verified_steps(overlay), {})
        overlay._task_feedback('next')
        self.assertEqual(len(OfflineWorker.created), 3)
        retry = OfflineWorker.created[-1]
        action = '保存预算表'
        retry.ok.emit({'say': '把预算表保存到当前文件。', 'current_action': action,
                       'window_snapshot': snapshot, 'task_relation': 'continue'})
        retry.finished.emit()
        self.assertEqual(overlay._display_reply['current_action'], action)
        overlay._task_feedback('back')
        self.assertEqual(overlay._display_reply['current_action'], steps[-1])
        overlay._task_feedback('next')
        self.assertEqual(overlay._display_reply['current_action'], action)
        self.assertEqual(len(OfflineWorker.created), 3)

    def test_pause_and_resume_unknown_next_step_returns_to_plan_without_another_request(self):
        overlay, _, steps = self.planned_overlay()
        for _ in steps:
            overlay._task_feedback('next')
        request = OfflineWorker.created[-1]
        overlay.toggle_pause()
        request.cancel.assert_called_once()
        overlay.toggle_pause()
        request.ok.emit({'say': '已取消的回复', 'current_action': '旧提示'})
        request.finished.emit()
        self.assertFalse(overlay._task_paused)
        self.assertEqual(len(OfflineWorker.created), 2)
        self.assertIn('已恢复任务', overlay._ai_thread[-1][1])
        self.assertEqual(overlay._display_reply['current_action'], steps[-1])
        overlay._task_feedback('back')
        self.assertEqual(overlay._display_reply['current_action'], steps[-2])
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_native_menu_uses_the_same_evidence_for_the_next_step_and_reopening(self):
        overlay, snapshot, steps = self.planned_overlay(menu=True)
        popup = {'hwnd': 22, 'rect': [92, 104, 130, 170]}
        first = ControlPosition((100, 130, 140, 155), dict(snapshot, menu_layers=[popup]), 22)
        worker = self.click_tab(overlay, (100, 90))
        self.assertEqual(overlay._task_control_state()['status'], '正在找菜单项「时间线」')
        with patch.object(ControlPosition, 'state', return_value='visible'):
            worker.ok.emit({'control_state': first})
            worker.finished.emit()
        self.assertEqual(G.verified_steps(overlay), {steps[0]: '菜单里出现了「时间线」。'})
        self.assertFalse(G.confirmed_steps(overlay))
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertEqual(overlay._display_reply['rect_phys'], [100, 130, 40, 25])
        self.assertIs(overlay._display_reply['control_position'], first)
        overlay.guide_begin.assert_called_once()

        with patch.object(ControlPosition, 'state', return_value='gone'), \
             patch('zhilu_sample.window_target.foreground_target', return_value=None):
            GlassOverlay._remember_target_window(overlay)
        self.assertFalse(overlay._display_reply['has_box'])
        self.assertIsNone(overlay._display_reply['control_position'])
        self.assertIn('重开「视图」菜单', overlay._inline_guide.body.text())
        self.assertEqual(overlay._page_plan[1], 1)

        self.click_tab(overlay, (145, 90))
        self.assertEqual(len(OfflineWorker.created), 2)
        self.assertIn('点「视图」', overlay._inline_guide.body.text())
        self.assertEqual(overlay._page_plan[1], 1)
        reopened = ControlPosition((110, 140, 150, 165), dict(snapshot, menu_layers=[dict(popup, hwnd=23)]), 23)
        worker = self.click_tab(overlay, (100, 90))
        with patch.object(ControlPosition, 'state', return_value='visible'):
            worker.ok.emit({'control_state': reopened})
            worker.finished.emit()
        self.assertIs(overlay._display_reply['control_position'], reopened)
        self.assertEqual(overlay._page_plan[1], 1)
        self.assertEqual(list(G.verified_steps(overlay)), steps[:1])
        self.assertEqual(len(OfflineWorker.created), 3)

        token = object()
        overlay._guide = token
        overlay.guide_end.side_effect = lambda *_: setattr(overlay, '_guide', None)
        with patch.object(ControlPosition, 'hit', return_value=True):
            self.click_tab(overlay, (120, 150))
        self.assertIsNone(overlay._display_reply['control_position'])
        self.assertEqual(overlay._page_plan[1], 1)
        self.assertIn('生效后，点「下一步」', overlay._inline_guide.body.text())
        self.assertEqual(len(OfflineWorker.created), 3)
        overlay._task_feedback('next')
        self.assertEqual(overlay._display_reply['current_action'], steps[2])
        self.assertEqual(G.confirmed_steps(overlay), [steps[1]])
        self.assertEqual(len(OfflineWorker.created), 3)

    def test_wrong_menu_invalidates_a_pending_check_from_the_right_menu(self):
        overlay, snapshot, steps = self.planned_overlay(menu=True)
        worker = self.click_tab(overlay, (100, 90))
        self.click_tab(overlay, (145, 90))
        worker.cancel.assert_called_once()
        with patch.object(ControlPosition, 'state', return_value='visible'):
            worker.ok.emit({'control_state': ControlPosition((100, 130, 140, 155), snapshot, 22)})
            worker.finished.emit()
        self.assertFalse(G.verified_steps(overlay))
        self.assertEqual(overlay._display_reply['current_action'], steps[0])
        self.assertIn('点「视图」', overlay._inline_guide.body.text())
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_menu_check_explains_when_a_dialog_blocks_the_target_window(self):
        overlay, _, steps = self.planned_overlay(menu=True)
        worker = self.click_tab(overlay, (100, 90))
        with patch('zhilu_sample.window_target.api_instance', return_value=NS(enabled=lambda _: False)):
            worker.ok.emit({'control_state': None})
            worker.finished.emit()
        self.assertFalse(G.verified_steps(overlay))
        self.assertEqual(overlay._display_reply['current_action'], steps[0])
        self.assertIn('先处理原软件的弹窗', overlay._inline_guide.body.text())
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_dialog_check_verifies_new_window_and_uses_the_same_read_to_mark_the_next_item(self):
        overlay, snapshot, steps = self.planned_overlay(dialog=True)
        self.click_tab(overlay, (145, 90))
        self.assertEqual(len(OfflineWorker.created), 1)
        worker = self.click_tab(overlay, (100, 90))
        first = ControlPosition((100, 130, 140, 155), dict(snapshot, hwnd=22, root_hwnd=10), 22)
        with patch.object(ControlPosition, 'state', return_value='visible'):
            worker.ok.emit({'control_state': DialogObservation(first.snapshot, first, '更多设置', 'checkbox')})
            worker.finished.emit()
        self.assertEqual(G.verified_steps(overlay), {steps[0]: '「导出设置」已打开。'})
        self.assertFalse(G.confirmed_steps(overlay))
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertIs(overlay._display_reply['control_position'], first)
        self.assertEqual(overlay._follow_window_snapshot['hwnd'], 22)
        self.assertEqual(len(OfflineWorker.created), 2)
        overlay.guide_begin.assert_called_once()

        with patch.object(ControlPosition, 'state', return_value='gone'), \
             patch('zhilu_sample.window_target.foreground_target', return_value=None), \
             patch('zhilu_sample.window_target.snapshot_valid', return_value=False):
            GlassOverlay._remember_target_window(overlay)
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertFalse(overlay._display_reply['has_box'])
        self.assertEqual(overlay._follow_window_snapshot['hwnd'], 10)
        self.assertIn('点「导出」重开', overlay._inline_guide.body.text())

    def test_manual_next_then_locate_uses_dialog_check_without_adding_a_verified_step(self):
        overlay, snapshot, steps = self.planned_overlay(dialog=True)
        overlay._follow_mode = 'manual'
        overlay._task_feedback('next')
        self.assertEqual(G.confirmed_steps(overlay), steps[:1])
        self.assertEqual(len(OfflineWorker.created), 1)
        overlay._show_requested_location()
        worker = OfflineWorker.created[-1]
        self.assertTrue(worker.control_position_requested)
        position = ControlPosition((110, 145, 165, 178), dict(snapshot, hwnd=22, root_hwnd=10), 22)
        with patch.object(ControlPosition, 'state', return_value='visible'):
            worker.ok.emit({'control_state': DialogObservation(position.snapshot, position, '更多设置', 'checkbox')})
            worker.finished.emit()
        self.assertIs(overlay._display_reply['control_position'], position)
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertFalse(G.verified_steps(overlay))
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_dialog_is_verified_without_inventing_a_location_for_an_unknown_control(self):
        overlay, snapshot, steps = self.planned_overlay(dialog=True)
        worker = self.click_tab(overlay, (100, 90))
        new_window = dict(snapshot, hwnd=22, root_hwnd=10)
        worker.ok.emit({'control_state': DialogObservation(new_window, None)})
        worker.finished.emit()
        self.assertEqual(G.verified_steps(overlay), {steps[0]: '「导出设置」已打开。'})
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertFalse(overlay._display_reply['has_box'])
        self.assertIn('暂时没核实到「更多设置」', overlay._inline_guide.body.text())
        self.assertEqual(overlay._follow_window_snapshot, new_window)
        self.assertEqual(len(OfflineWorker.created), 2)

    def checkbox_dialog(self, *, already_checked=False):
        overlay, snapshot, steps = self.planned_overlay(checkbox=True)
        worker = self.click_tab(overlay, (100, 90))
        dialog = dict(snapshot, hwnd=22, root_hwnd=10)
        visible = patch.object(ControlPosition, 'state', return_value='visible')
        visible.start()
        self.addCleanup(visible.stop)
        checkbox = ControlPosition((100, 132, 155, 152), dialog, 22)
        following = ControlPosition((280, 150, 420, 175), dialog, 22)
        before = CheckboxObservation(checkbox, (42,19), int(already_checked), following if already_checked else None)
        worker.ok.emit({'control_state': DialogObservation(dialog, checkbox, '更多设置', 'checkbox', before)})
        worker.finished.emit()
        return overlay, steps, before, following

    def test_checkbox_uses_actual_state_and_advances_to_the_location_in_the_same_observation(self):
        overlay, steps, before, following = self.checkbox_dialog()
        self.assertIsInstance(overlay._display_reply['control_check'], CheckboxCheck)
        worker = self.click_tab(overlay, (110, 140))
        worker.ok.emit({'control_state': CheckboxObservation(before.position, before.identity, 2)})
        worker.finished.emit()
        self.assertIn('部分勾选', overlay._inline_guide.body.text())
        self.assertEqual(set(G.verified_steps(overlay)), {steps[0]})
        worker = self.click_tab(overlay, (110, 140))
        worker.ok.emit({'control_state': CheckboxObservation(before.position, before.identity, 1, following)})
        worker.finished.emit()
        self.assertEqual(overlay._display_reply['current_action'], steps[2])
        self.assertIs(overlay._display_reply['control_position'], following)
        self.assertIn('当前已勾选', G.verified_steps(overlay)[steps[1]])
        self.assertFalse(G.confirmed_steps(overlay))

    def test_opening_dialog_skips_checkbox_only_when_it_is_already_in_the_requested_state(self):
        overlay, steps, _, following = self.checkbox_dialog(already_checked=True)
        self.assertEqual(overlay._display_reply['current_action'], steps[2])
        self.assertIs(overlay._display_reply['control_position'], following)
        self.assertEqual(set(G.verified_steps(overlay)), set(steps[:2]))
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_reopening_checkbox_dialog_restores_the_current_step_and_detects_a_reset(self):
        overlay, steps, before, _ = self.checkbox_dialog(already_checked=True)
        verified = dict(G.verified_steps(overlay))
        source = overlay._task_reply['entry_origin'].dialog
        with patch('zhilu_sample.window_target.foreground_target', return_value=None), \
             patch('zhilu_sample.window_target.api_instance', return_value=NS(
                 usable=lambda _: False, top_window_at=lambda *_: 10)), \
             patch.object(ControlPosition, 'state', return_value='gone'):
            GlassOverlay._remember_target_window(overlay)
        self.assertFalse(overlay._task_reply['has_box'])
        self.assertIn('点「导出」重开，继续当前步骤', overlay._inline_guide.body.text())
        self.assertEqual(overlay._follow_window_snapshot['hwnd'], 10)
        with patch('zhilu_sample.window_target.api_instance', return_value=NS(top_window_at=lambda *_: 99)):
            self.click_tab(overlay, (100, 90))
        self.assertEqual(len(OfflineWorker.created), 2)
        with patch('zhilu_sample.window_target.api_instance', return_value=NS(top_window_at=lambda *_: 10)):
            worker = self.click_tab(overlay, (100, 90))
        self.assertEqual(len(OfflineWorker.created), 3)
        self.assertIs(worker.control_check, source)
        fresh_snapshot = dict(before.position.snapshot, hwnd=23)
        checkbox = ControlPosition((130, 140, 170, 165), fresh_snapshot, 23)
        reset = CheckboxObservation(checkbox, (42, 20), 0)
        worker.ok.emit({'control_state': DialogObservation(fresh_snapshot, checkbox, source.item, source.role, reset)})
        worker.finished.emit()
        self.assertIs(overlay._task_reply['control_position'], checkbox, overlay._inline_guide.body.text())
        self.assertEqual(overlay._task_reply['current_action'], steps[2])
        self.assertIn('当前未勾选', overlay._inline_guide.body.text())
        self.assertEqual(G.verified_steps(overlay), verified)
        worker = self.click_tab(overlay, (140, 150))
        self.assertEqual(worker.control_check.before.identity, reset.identity)
        following = ControlPosition((295, 165, 445, 185), fresh_snapshot, 23)
        worker.ok.emit({'control_state': CheckboxObservation(checkbox, reset.identity, 1, following)})
        worker.finished.emit()
        self.assertIs(overlay._task_reply['control_position'], following)
        self.assertEqual(overlay._task_reply['current_action'], steps[2])
        self.assertEqual(G.verified_steps(overlay), verified)
        self.assertFalse(G.confirmed_steps(overlay))

    def test_locate_after_reopen_uses_the_original_dialog_under_panel_focus(self):
        overlay, steps, before, _ = self.checkbox_dialog(already_checked=True)
        overlay._follow_mode = 'manual'
        source = overlay._task_reply['entry_origin'].dialog
        GlassOverlay._forget_control_position(overlay, show_hint=False)
        overlay._target_window = WindowRef(23, 20, 10)
        overlay._show_requested_location()
        worker = OfflineWorker.created[-1]
        self.assertIs(worker.control_check, source)
        self.assertTrue(worker.control_position_requested)
        self.assertEqual(worker.remembered_dialog, 23)
        snapshot = dict(before.position.snapshot, hwnd=23)
        checkbox = ControlPosition(before.position.box, snapshot, 23)
        following = ControlPosition((295, 165, 445, 185), snapshot, 23)
        observed = CheckboxObservation(checkbox, (42, 20), 1, following)
        worker.ok.emit({'control_state': DialogObservation(snapshot, checkbox, source.item, source.role, observed)})
        worker.finished.emit()
        self.assertIs(overlay._task_reply['control_position'], following)
        self.assertEqual(overlay._task_reply['current_action'], steps[2])

    def test_return_to_original_checkbox_dialog_reads_once_and_ignores_sibling_documents(self):
        overlay, steps, before, following = self.checkbox_dialog(already_checked=True)
        source = overlay._task_reply['entry_origin'].dialog
        actual = WindowRef(22, 20, 10)
        sibling = WindowRef(90, 20, 90)
        overlay._target_window = actual
        with patch('zhilu_sample.window_target.foreground_target', side_effect=[sibling, actual, actual]), \
             patch('zhilu_sample.window_target.target_rect', return_value=before.position.snapshot['rect']), \
             patch('zhilu_sample.window_target.api_instance', return_value=NS(usable=lambda _: True, pid=lambda _: 20)), \
             patch('zhilu_sample.window_target.follow_context_valid', return_value=False), \
             patch.object(ControlPosition, 'state', return_value='gone'):
            GlassOverlay._remember_target_window(overlay)
        self.assertFalse(overlay._task_reply['has_box'])
        self.assertEqual(len(OfflineWorker.created), 2)
        callbacks = []
        with patch('zhilu_sample.window_target.foreground_target', return_value=actual), \
             patch('zhilu_sample.window_target.target_rect', return_value=before.position.snapshot['rect']), \
             patch('zhilu_sample.overlay.QTimer.singleShot', side_effect=lambda _, cb: callbacks.append(cb)):
            GlassOverlay._remember_target_window(overlay)
            GlassOverlay._remember_target_window(overlay)
        self.assertEqual(len(callbacks), 1)
        callbacks[0]()
        worker = OfflineWorker.created[-1]
        self.assertIs(worker.control_check, source)
        worker.ok.emit({'control_state': DialogObservation(before.position.snapshot, before.position,
                                                          source.item, source.role, before)})
        worker.finished.emit()
        self.assertIs(overlay._task_reply['control_position'], following)
        self.assertEqual(overlay._task_reply['current_action'], steps[2])

    def test_other_click_while_checkbox_check_is_queued_prevents_stale_follow(self):
        overlay, steps, _, _ = self.checkbox_dialog()
        self.click_tab(overlay, (110, 140), (650, 480))
        self.assertEqual(len(OfflineWorker.created), 2)
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertEqual(set(G.verified_steps(overlay)), {steps[0]})

    def test_search_events_merge_and_only_verify_a_visible_exact_result(self):
        overlay, original, _ = self.planned_overlay()
        snapshot = dict(original, hwnd=22, root_hwnd=10)
        field = ControlPosition((250,122,350,150), snapshot, 22, 'edit')
        row = ControlPosition((250,180,350,208), snapshot, 22, 'result')
        typed, next_step = '在「查找」输入 SUM', '在函数列表找 SUM'
        actions = [{'label':'查找', 'current_action':typed, 'say':typed},
                   {'label':'SUM', 'current_action':next_step, 'say':next_step}]
        api = NS(foreground=Mock(return_value=22), pid=lambda _: 20, top_window_at=lambda *_: 22)
        watcher = Mock()
        with patch('zhilu_sample.window_target.api_instance', return_value=api), \
             patch('zhilu_sample.win32.shell.SearchValueWatch', return_value=watcher), \
             patch.object(ControlPosition, 'visible', return_value=True):
            GlassOverlay._show_control_step(overlay, actions, 0, actions[0], snapshot, field)
            self.assertIsInstance(overlay._task_reply['control_check'], SearchCheck)
            watcher.set_target.assert_called_with(22, 20)

            def notify(*, twice=False):
                callbacks = []
                with patch('zhilu_sample.overlay.QTimer.singleShot', side_effect=lambda _, cb: callbacks.append(cb)):
                    overlay._on_search_change()
                    if twice:
                        overlay._on_search_change()
                for callback in callbacks:
                    callback()
                return OfflineWorker.created[-1]

            worker = notify(twice=True)
            self.assertEqual(len(OfflineWorker.created), 2)
            worker.ok.emit({'control_state': SearchObservation(field, 'different', row)})
            worker.finished.emit()
            self.assertEqual(overlay._task_reply['current_action'], typed)
            self.assertIn('查找词与这一步不同', overlay._inline_guide.body.text())
            self.assertFalse(G.verified_steps(overlay))
            worker = notify()
            with patch.object(ControlPosition, 'visible', new=lambda position: position is field):
                worker.ok.emit({'control_state': SearchObservation(field, 'match', row)})
                worker.finished.emit()
            self.assertEqual(overlay._task_reply['current_action'], typed)
            self.assertFalse(G.verified_steps(overlay))
            worker = notify()
            worker.ok.emit({'control_state': SearchObservation(field, 'match', row)})
            worker.finished.emit()
            self.assertIs(overlay._task_reply['control_position'], row)
            self.assertEqual(overlay._task_reply['current_action'], next_step)
            self.assertIn('结果列表显示', G.verified_steps(overlay)[typed])
            self.assertFalse(G.confirmed_steps(overlay))
            api.foreground.return_value = 99
            self.assertIs(notify(), worker)
            self.assertEqual(len(OfflineWorker.created), 4)
            GlassOverlay._sync_search_watch(overlay)
            watcher.set_target.assert_called_with()
            api.foreground.return_value = 22
            overlay._task_paused = True
            GlassOverlay._sync_search_watch(overlay)
            watcher.set_target.assert_called_with()
            overlay._task_paused = False
            with patch.object(overlay, '_input_submit') as submit:
                overlay._retry_request()
            submit.assert_not_called()
            resumed = OfflineWorker.created[-1]
            self.assertIsInstance(resumed.control_check, SearchCheck)
            self.assertTrue(resumed.control_position_requested)
            resumed.finished.emit()

    def test_manual_next_can_cancel_native_read_and_late_proof_is_ignored(self):
        overlay, _, steps = self.planned_overlay(native_tab=True)
        worker = self.click_tab(overlay, (140, 407))
        overlay._task_feedback('next')
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        worker.cancel.assert_called_once()
        worker.ok.emit({'control_state': dict(worker.control_check.before, selected=True)})
        worker.finished.emit()
        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertEqual(G.verified_steps(overlay), {})
        self.assertEqual(G.confirmed_steps(overlay), steps[:1])
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_second_tab_operation_supersedes_inflight_evidence(self):
        overlay, _, steps = self.planned_overlay(native_tab=True)
        first = self.click_tab(overlay, (140, 407))
        callbacks = []
        with patch('zhilu_sample.overlay.QTimer.singleShot', side_effect=lambda _, cb: callbacks.append(cb)):
            self.assertFalse(overlay._on_hook_event(mousehook.WM_LBUTTONUP, 100, 407))
        first.cancel.assert_called_once()
        first.ok.emit({'control_state': dict(first.control_check.before, selected=True)})
        first.finished.emit()
        self.assertFalse(G.verified_steps(overlay))
        self.assertEqual(overlay._display_reply['current_action'], steps[0])
        for callback in callbacks:
            callback()
        latest = OfflineWorker.created[-1]
        self.assertIsNot(first, latest)
        latest.ok.emit({'control_state': latest.control_check.before})
        latest.finished.emit()
        self.assertFalse(G.verified_steps(overlay))
        self.assertIn('当前是「概览」', overlay._inline_guide.body.text())
        self.assertEqual(len(OfflineWorker.created), 3)

    def test_popup_during_tab_result_keeps_known_instruction_and_explains_what_changed(self):
        overlay, _, steps = self.planned_overlay(native_tab=True)
        worker = self.click_tab(overlay, (140, 407))
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=False):
            worker.ok.emit({'control_state': dict(worker.control_check.before, selected=True)})
            worker.finished.emit()
        self.assertEqual(G.verified_steps(overlay), {})
        self.assertEqual(overlay._display_reply['current_action'], steps[0])
        self.assertIn('窗口或弹窗有变化', overlay._inline_guide.body.text())
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_switching_to_other_application_drops_native_feedback(self):
        overlay, _, steps = self.planned_overlay(native_tab=True)
        worker = self.click_tab(overlay, (140, 407))
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=False), \
             patch('zhilu_sample.window_target.follow_context_valid', return_value=False):
            worker.ok.emit({'control_state': dict(worker.control_check.before, selected=True)})
            worker.finished.emit()
        self.assertFalse(G.verified_steps(overlay))
        self.assertEqual(overlay._display_reply['current_action'], steps[0])
        self.assertIsNone(getattr(overlay, '_inline_guide', None))

    def test_verified_last_known_step_is_not_rechecked_until_requested(self):
        overlay, _, steps = self.planned_overlay(native_tab=True, single_step=True)
        worker = self.click_tab(overlay, (140, 407))
        worker.ok.emit({'control_state': dict(worker.control_check.before, selected=True)})
        worker.finished.emit()
        self.assertEqual(G.verified_steps(overlay), {steps[0]: '已切到「预算表」。'})
        self.assertIn('需要后续做法', overlay._ai_thread[-1][1])
        self.click_tab(overlay, (145, 408), (639, 125))
        self.assertEqual(len(OfflineWorker.created), 2)
        overlay._task_feedback('next')
        self.assertEqual(len(OfflineWorker.created), 3)
        worker = OfflineWorker.created[-1]
        self.assertEqual(worker.options['completed_steps'], [])
        self.assertEqual(list(worker.options['verified_steps']), steps)
        self.assertIn('已切到「预算表」', worker.options['task_note'])

    def test_continue_next_consumes_local_feedback_once(self):
        overlay, _, steps = self.planned_overlay()
        overlay._observe_task_operation(141, 409)
        overlay._input_submit('继续下一步')
        self.assertEqual(len(OfflineWorker.created), 1)

        self.assertEqual(overlay._display_reply['current_action'], steps[1])
        self.assertFalse(overlay._display_reply['has_box'])

        tip = overlay._inline_guide
        tip.feedback_input.setText('这步已完成')
        QTest.mouseClick(tip.feedback_send, Qt.MouseButton.LeftButton)
        self.assertEqual(tip.feedback_input.text(), '')
        self.assertEqual(overlay._display_reply['current_action'], steps[2])
        self.assertEqual(G.confirmed_steps(overlay), steps[:2])
        self.assertEqual(len(OfflineWorker.created), 1)

    def test_native_sheet_switch_goal_stops_at_the_verified_sheet(self):
        overlay, _, steps = self.planned_overlay(native_tab=True, single_step=True, goal='切换到「预算表」工作表')
        worker = self.click_tab(overlay, (140, 407))
        overlay._guidance_stale = True
        worker.ok.emit({'control_state': dict(worker.control_check.before, selected=True)})
        worker.finished.emit()
        self.assertEqual(G.verified_steps(overlay), {steps[0]: '已切到「预算表」。'})
        self.assertIn('可以结束任务', overlay._ai_thread[-1][1])
        self.assertTrue(overlay._task_actions_state()['finish'])
        self.assertNotIn('next', overlay._task_actions_state())
        overlay._task_feedback('next')
        overlay._input_submit('继续下一步')
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_tab_practice_continues_to_existing_guidance_without_new_capture_or_model(self):
        from zhilu_sample import practice
        from zhilu_sample.screen_interactions import ScreenInteractions

        overlay, snapshot, steps = self.planned_overlay(native_tab=True)
        check = overlay._task_reply['control_check']
        screen = overlay._screen_interactions = ScreenInteractions(overlay)
        self.addCleanup(screen.close)

        def deliver(worker, handler):
            worker.ok.connect(handler)
            worker.run()
            worker.deleteLater()

        def ready_after_click():
            for _ in range(100):
                if screen.card.next_step.text() == '继续下一步':
                    return
                QTest.qWait(10)
            self.fail('未收到练习核实结果')

        with patch.object(screen, 'target', return_value=overlay._target_window), \
             patch.object(screen, 'start_worker', side_effect=deliver), \
             patch('zhilu_sample.screen_interactions.capture_contains', return_value=True), \
             patch('zhilu_sample.window_target.api_instance', return_value=NS(top_window_at=lambda *_: snapshot['hwnd'])), \
             patch.object(practice, 'snapshot_valid', return_value=True), \
             patch.object(practice, 'key_down', return_value=False), \
             patch.object(practice.PracticeWorker, '_capture_for_request') as capture, \
             patch.object(practice.PracticeWorker, 'model_response') as model, \
             patch('zhilu_sample.control_evidence.read_controls',
                   side_effect=([check.before], [dict(check.before, selected=True)])):
            overlay._confirm_cloud_use.reset_mock()
            screen.begin('practice')
            self.assertEqual(screen.practice.plan.tab_name, '预算表')
            screen.mouse(mousehook.WM_LBUTTONDOWN, 140, 408)
            screen.mouse(mousehook.WM_LBUTTONUP, 140, 408)
            ready_after_click()
            screen.card.next_step.click()
            self.assertEqual(overlay._display_reply['current_action'], steps[1])
            self.assertFalse(overlay._display_reply['has_box'])
            self.assertEqual(G.verified_steps(overlay), {steps[0]: '已切到「预算表」。'})
            self.assertFalse(G.confirmed_steps(overlay))
            self.assertEqual(len(OfflineWorker.created), 1)
            self.assertTrue(screen.practice.session.has_notes)
            self.assertFalse(screen.card.isVisible())
            capture.assert_not_called()
            model.assert_not_called()
            overlay._confirm_cloud_use.assert_not_called()

    def test_input_practice_confirmation_advances_known_step_without_verifying_the_input(self):
        from test_screen_interactions import evidence
        from zhilu_sample import practice
        from zhilu_sample.screen_interactions import ScreenInteractions

        overlay, snapshot, steps = self.planned_overlay()
        action = '在项目名输入框填写练习项目名'
        pages, index = overlay._page_plan
        pages = list(pages)
        pages[index] = dict(pages[index], current_action=action, input_text='练习项目名', action_gesture='confirm')
        overlay._page_plan = (pages, index)
        overlay._task_reply = overlay._display_reply = pages[index]
        screen = overlay._screen_interactions = ScreenInteractions(overlay)
        self.addCleanup(screen.close)
        shot, _ = evidence()
        plan = practice.parse_plan({'kind': 'type', 'source': [.1, .2, .3, .4],
                                    'instruction': action, 'expected': '项目名已输入'}, shot)

        def show(worker, handle):
            handle({'plan': plan, 'shot': shot, 'snapshot': snapshot})
            worker.deleteLater()

        with patch.object(screen, 'target', return_value=overlay._target_window), \
             patch.object(screen, 'start_worker', side_effect=show) as workers, \
             patch.object(practice, 'snapshot_valid', return_value=True), \
             patch.object(practice, 'key_down', return_value=False), \
             patch('zhilu_sample.screen_interactions.capture_contains', return_value=True), \
             patch.object(practice.PracticeWorker, 'model_response') as model, \
             patch.object(practice.PracticeWorker, '_capture_for_request') as capture:
            screen.begin('practice')
            self.assertFalse(overlay._advance_from_input_practice(overlay._task_goal, overlay._page_plan,
                                                                action, dict(snapshot, hwnd=99)))
            self.assertFalse(overlay._advance_from_input_practice(overlay._task_goal, overlay._page_plan,
                                                                '输入别的字段', snapshot))
            x, y = (plan.source[0] + plan.source[2]) // 2, (plan.source[1] + plan.source[3]) // 2
            screen.mouse(mousehook.WM_LBUTTONDOWN, x, y)
            screen.mouse(mousehook.WM_LBUTTONUP, x, y)
            self.app.processEvents()
            self.assertEqual(screen.card.next_step.text(), '我已完成输入')
            screen.card.next_step.click()
            self.assertEqual(overlay._display_reply['current_action'], steps[1])
            self.assertFalse(overlay._display_reply['has_box'])
            self.assertEqual(G.confirmed_steps(overlay), [action])
            self.assertFalse(G.verified_steps(overlay))
            self.assertEqual(screen.practice.session.confirmed_inputs, 1)
            self.assertFalse(screen.practice.session.verified)
            self.assertEqual(len(OfflineWorker.created), 1)
            workers.assert_called_once()
            model.assert_not_called()
            capture.assert_not_called()

    def test_location_after_page_switch_only_updates_current_step(self):
        overlay, snapshot, steps = self.planned_overlay()
        overlay._observe_task_operation(141, 409)
        overlay._task_feedback('next')
        GlassOverlay._show_requested_location(overlay)
        locate = OfflineWorker.created[-1]
        self.assertEqual(overlay._task_control_state()['status'], '正在找这一步的位置')
        self.assertIn('你：指出当前操作的位置', overlay.content.reader.toPlainText())
        locate.ok.emit(dict(found=True, has_box=True, confidence=.91, rect_logical=[180, 158, 100, 22],
                            rect_phys=[180, 158, 100, 22], window_snapshot=snapshot,
                            current_action=steps[1], say='B2 在这里。', task_relation='continue'))
        locate.finished.emit()
        self.assertIn('你：指出当前操作的位置\n指路：已标出这一步的位置。',
                      overlay.content.reader.toPlainText())
        self.assertEqual(overlay._display_reply['say'], steps[1])
        self.assertTrue(overlay._display_reply['has_box'])
        overlay.guide_begin.assert_called_once()
        overlay._task_feedback('back')
        self.assertEqual(overlay._display_reply['current_action'], steps[0])
        self.assertFalse(overlay._display_reply['has_box'])
        overlay._task_feedback('next')
        overlay._task_feedback('next')
        self.assertEqual(overlay._display_reply['current_action'], steps[2])
        self.assertEqual(G.confirmed_steps(overlay), steps[:2])
        self.assertEqual(len(OfflineWorker.created), 2)

    def test_location_rejects_other_step_and_covered_target_without_losing_plan(self):
        overlay, snapshot, steps = self.planned_overlay()
        overlay._observe_task_operation(141, 409)
        overlay._task_feedback('next')
        result = dict(found=True, has_box=True, confidence=.91, rect_logical=[180, 158, 100, 22],
                      rect_phys=[180, 158, 100, 22], window_snapshot=snapshot, say='新位置。')
        GlassOverlay._show_requested_location(overlay)
        wrong = OfflineWorker.created[-1]
        wrong.ok.emit(dict(result, current_action='去设置菜单'))
        wrong.finished.emit()
        self.assertEqual(overlay._display_reply['say'], steps[1])

        GlassOverlay._show_requested_location(overlay)
        covered = OfflineWorker.created[-1]
        with patch('zhilu_sample.window_target.task_window_at', return_value=False):
            covered.ok.emit(dict(result, current_action=steps[1]))
        covered.finished.emit()
        overlay.guide_begin.assert_not_called()
        self.assertIn('目标位置被挡住了', overlay._ai_thread[-1][1])
        self.assertFalse(overlay._display_reply['has_box'])
        overlay._task_feedback('next')
        self.assertEqual(overlay._display_reply['current_action'], steps[2])
        self.assertEqual(len(OfflineWorker.created), 3)

    def test_return_from_two_asides_restores_instructions_without_reanalysis(self):
        overlay, snapshot, steps = self.planned_overlay()
        overlay._task_feedback('next')
        for question in ('这个总额图标是什么意思？', '预算和实付有什么差别？'):
            overlay._input_submit(question)
            aside = OfflineWorker.created[-1]
            aside.ok.emit(dict(found=False, say='这是补充解释。', task_relation='aside', window_snapshot=snapshot))
            aside.finished.emit()
        overlay._input_submit('继续下一步')
        self.assertEqual(len(OfflineWorker.created), 3)
        self.assertEqual(overlay._display_reply['say'], steps[1])
        self.assertFalse(overlay._display_reply.get('has_box'))
        self.assertEqual(G.confirmed_steps(overlay), steps[:1])
        overlay._task_feedback('next')
        self.assertEqual(overlay._display_reply['current_action'], steps[2])
        self.assertEqual(len(OfflineWorker.created), 3)

    def test_confirmation_is_atomic_and_isolated_by_goal(self):
        host = NS(_task_goal='画蓝色矩形')
        reply = dict(current_action='选择矩形工具', say='选择矩形，再选蓝色，再拖动', steps=['选择矩形','选蓝色','拖动'])
        G.confirm_step(host, reply)
        G.confirm_step(host, reply)
        self.assertEqual(G.confirmed_steps(host), ['选择矩形工具'])
        self.assertIn('不是系统亲自验证', G.progress_note(host))
        recovery = '目标被遮挡。移开挡住的窗口后再操作。'
        G.record_obstacle(host, reply, recovery)
        G.record_obstacle(host, reply, recovery)
        saved = G.task_snapshot(host._task_goal, reply, 'window', None, G.confirmed_steps(host),
                                obstacles=G.task_obstacles(host))
        host._task_goal = '保存文件'
        self.assertEqual(G.confirmed_steps(host), [])
        self.assertEqual(G.task_obstacles(host), [])
        self.assertEqual(saved['obstacles'], [('选择矩形工具', recovery)])
        self.assertEqual(saved['completed'], ['选择矩形工具'])
        self.assertNotIn('rect_logical', saved['reply'])

    def test_explicit_confirmation_does_not_accept_failed_clicks(self):
        for text in ('下一步','我已经选好了，下一步','我已经选中矩形，继续下一步'):
            self.assertTrue(G.is_step_confirmation(text))
        for text in ('我已经点了但没反应，下一步','如果已经完成就下一步','没找到','还没选好',
                     '我已经点错了，下一步','我已经取消了，下一步','我已经遇到异常，下一步'):
            self.assertFalse(G.is_step_confirmation(text))

    def test_next_step_records_confirmation_and_keeps_task_then_finish_stops(self):
        with ExitStack() as stack:
            settings = Mock(); settings.value.side_effect = lambda key,default=None:default
            stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
            stack.enter_context(patch.object(GlassOverlay, '_confirm_cloud_use', return_value=True))
            stack.enter_context(patch('zhilu_sample.overlay._load_pipeline', return_value=NS(GroundingWorker=OfflineWorker)))
            overlay = GlassOverlay(windowed=True); stack.callback(overlay.close)
            for name in ('_blank_for_shot','_snap_anim','_remember_target_window','_clear_arrow','expand'):
                stack.enter_context(patch.object(overlay, name))
            overlay._task_goal = overlay._ai_goal = '画蓝色矩形'
            overlay._task_reply = dict(current_action='选择矩形工具', label='矩形', found=True,
                has_box=True, expects_click=True, say='点击矩形', steps=['选择矩形','选蓝色','绘制矩形'])
            overlay._input_submit('下一步')
            worker = overlay._worker
            self.assertEqual(worker.options['completed_steps'], ['选择矩形工具'])
            self.assertIn('接受确认', worker.options['task_note'])
            self.assertEqual(overlay._task_goal, '画蓝色矩形')
            worker.ok.emit(dict(found=False,say='选择蓝色',task_relation='continue',current_action='选择蓝色'))
            worker.finished.emit()
            overlay._input_submit('结束任务')
            self.assertEqual(overlay._task_goal, '')
            self.assertEqual(G.confirmed_steps(overlay), [])
            self.assertIsNone(overlay._worker)

    def test_manual_mode_invalidates_pending_auto_but_keeps_progress(self):
        host = NS(_follow_mode='auto',_follow_pending=True,_follow_version=7,
                  _task_goal='绘制',_step_confirmations=('绘制',['选择矩形']),
                  _sync_task_controls=Mock(),_sync_inline_actions=Mock())
        GlassOverlay._set_follow_mode(host,'manual')
        self.assertEqual(host._follow_version,8)
        self.assertEqual(G.confirmed_steps(host),['选择矩形'])
        host.isVisible=lambda:True
        self.assertFalse(GlassOverlay._can_observe_task(host))
        host._request_epoch=1;host._worker=None;host._task_paused=False
        host._closing=False;host._retry_request=Mock()
        with patch('zhilu_sample.overlay.QTimer.singleShot') as timer:
            GlassOverlay._queue_auto_observe(host, {'hwnd':1})
        timer.assert_not_called()

    def test_manual_operation_retracts_markers_without_request_and_keeps_buttons(self):
        card=InlineGuide();self.addCleanup(card.close)
        card.set_answer('矩形','选好后继续',QRect(100,100,30,30),QRect(0,0,800,600))
        card.show()
        host=NS(_follow_mode='manual',isVisible=lambda:True,_task_goal='绘制',_guide=object(),
                _task_reply=dict(found=True,has_box=True,expects_click=True,confidence=.9),
                _clear_arrow=Mock(),_sync_task_controls=Mock(),_sync_inline_actions=Mock(),
                _clear_inline_answer=card.hide, _inline_guide=card,guide_end=Mock(side_effect=lambda reason:card.hide()))
        with patch('zhilu_sample.overlay.QTimer.singleShot') as timer:
            marker = host._guide
            GlassOverlay._retract_operation_location(host, marker)
        timer.assert_not_called()
        host.guide_end.assert_called_once()
        self.assertFalse(card.isVisible())

    def test_aside_next_returns_without_confirming_original_step(self):
        host=NS(_closing=False,_worker=None,_task_goal='绘制',_capture_scope='window',
                _selecting=False,_aside_active=True,_task_completed=False,_awaiting_completion=False,
                _follow_pending=False,_cancel_voice=Mock(),_confirm_cloud_use=lambda kind:True,
                SETTINGS_ORG='offline',SETTINGS_APP='offline',INPUT_KEY='h',INPUT_KEEP=10,
                _resume_previous_task=Mock())
        settings=Mock();settings.value.return_value=[]
        with patch('zhilu_sample.overlay.QSettings',return_value=settings):
            GlassOverlay._input_submit(host,'下一步')
        host._resume_previous_task.assert_called_once()
        self.assertFalse(hasattr(host,'_step_confirmations'))

    def test_new_task_may_repeat_old_action_but_step_confirmation_cannot_be_reclassified(self):
        parsed=P._schemas.GroundingResponse(found=True,say='选择矩形',current_action='选择矩形工具',task_relation='new')
        worker=P.GroundingWorker('新任务',completed_steps=['选择矩形工具'])
        self.assertIsNone(worker._progress_problem(parsed))
        worker.advancing=True
        self.assertIsNotNone(worker._progress_problem(parsed))

    def test_repeated_confirmed_action_is_corrected_once_then_not_drawn(self):
        client=Mock()
        reply=json.dumps(dict(found=True,say='点击矩形',current_action='选择矩形工具',
                              bbox=[.1,.1,.2,.2],expects_click=True,confidence=.9))
        client.complete.return_value=NS(text=reply,latency_ms=1,attempts=1)
        worker=P.GroundingWorker('画蓝色矩形',completed_steps=['选择矩形工具'])
        shot=NS(image=Image.new('RGB',(400,200)),size=(400,200))
        def shaped(shot,parsed,result,sent):
            return dict(found=parsed.found,say=parsed.say,bbox=parsed.bbox,action=parsed.current_action)
        with patch.object(P._llm,'ModelClient',return_value=client),patch.object(worker,'_shape',side_effect=shaped):
            result=worker._ask(shot)
        self.assertEqual(client.complete.call_count,2)
        self.assertFalse(result['found'])
        self.assertIsNone(result['bbox'])
        self.assertIn('无需重复',result['say'])
        self.assertIn('选择矩形工具',client.complete.call_args_list[0].args[0])

    def test_extra_targets_filter_invalid_duplicate_and_completed_actions(self):
        primary=[.1,.1,.2,.2]
        self.assertEqual(G.visible_actions([dict(action='重复',bbox=primary),
                          dict(action='越界',bbox=[0,0,2,1])],primary),[])
        self.assertEqual(G.visible_actions([dict(action='选蓝色',bbox=[.3,.1,.4,.2])],primary,
                                           ['选蓝色']),[])
        result=G.visible_actions([dict(action='选蓝色',bbox=[.3,.1,.4,.2]),
                                 dict(action='绘制矩形',bbox=[.1,.4,.8,.9])],primary)
        self.assertEqual(len(result),2)

    def test_complete_instructions_preserve_content_across_common_tasks(self):
        cases = [
            ('填写联系表单','依次填写姓名与备注，然后检查。','测试用户\n需要回电','填好后点下一步'),
            ('搜索帮助','在搜索框输入关键词，再执行搜索。','如何导出图片','看到搜索结果后继续'),
            ('保存副本','填写文件名并选择格式。','季度报告副本.png','确认文件名和格式后继续'),
            ('调整设置','选择深色主题，再调整字号。','','完成两项设置后继续'),
            ('建立文本框并输入文字','在画布拖出文本框，输入下方内容。','验收文字','点击文本框外结束编辑后继续'),
        ]
        for title,instruction,value,condition in cases:
            with self.subTest(title=title):
                result=G.visible_actions([dict(action=title,instruction=instruction,
                    input_text=value,completion_condition=condition,bbox=None,gesture='click')],None)
                self.assertEqual(len(result),1)
                self.assertEqual(result[0]['gesture'],'confirm')
                self.assertIn(instruction,result[0]['instruction'])
                self.assertIn(condition,result[0]['instruction'])
                if value:self.assertIn(value,result[0]['instruction'])
                self.assertEqual(result[0]['input_text'],value)

    def test_current_step_repeated_in_model_plan_does_not_drop_following_fields(self):
        items = [
            dict(step_index=1,action='填写姓名',input_text='测试用户',bbox=[.1,.1,.2,.2]),
            dict(step_index=2,action='填写备注',instruction='填写备注并检查。',
                 input_text='请下午回电',bbox=[.3,.3,.4,.4]),
            dict(step_index=3,action='核对内容',instruction='检查两项内容。',bbox=None),
        ]
        result=G.visible_actions(items,[.1,.1,.2,.2],current_index=1,total_steps=3)
        self.assertEqual(len(result),2)
        self.assertIn('请下午回电',result[0]['instruction'])
        self.assertEqual(result[1]['bbox'],None)

    def test_scrolling_or_popup_change_keeps_complete_confirm_instruction(self):
        reply=dict(current_action='填写表单',label='填写表单',say='填写姓名：测试用户\n备注：请下午回电',
                   action_gesture='confirm',has_box=False,rect_logical=None)
        host=NS(_page_plan=([reply],0),_answer_window_snapshot=None,_task_paused=False,
                _clear_inline_answer=Mock(),_clear_arrow=Mock(),guide_end=Mock(),
                _sync_task_controls=Mock(),_show_unlocated_answer=Mock(),_input_submit=Mock())
        GlassOverlay._invalidate_window_guide(host)
        host._show_unlocated_answer.assert_called_once_with(reply['say'],reply['label'])
        self.assertTrue(host._guidance_stale)
        host._input_submit.assert_not_called()

    def test_known_input_stays_until_confirmation_even_with_visible_target(self):
        result=G.visible_actions([dict(action='填写名称',instruction='填写名称并检查。',
            input_text='完整名称',completion_condition='检查后继续',gesture='click',bbox=[.3,.3,.5,.5])],
            [.1,.1,.2,.2])
        self.assertEqual(result[0]['gesture'],'confirm')
        self.assertIn('完整名称',result[0]['instruction'])

    def test_text_only_step_and_its_contents_can_be_revisited_without_request(self):
        snapshot={'hwnd':1,'pid':2,'rect':[0,0,800,600]}
        first=dict(current_action='打开输入工具',has_box=True,rect_logical=[10,10,30,30],window_snapshot=snapshot)
        text=dict(current_action='填写内容',label='填写内容',has_box=False,rect_logical=None,
                  action_gesture='confirm',say='在新输入区填写：多行\n测试内容',window_snapshot=snapshot)
        host=NS(_page_plan=([first,text],0),_guidance_stale=False,_task_goal='录入信息',
                _task_actions_state=lambda:{'next':True,'back':True},_input_submit=Mock(),
                _logical_rect_to_local=lambda rect:rect,_clear_arrow=Mock(),guide_begin=Mock(),
                guide_element=lambda rect:rect,_show_inline_answer=Mock(),_sync_task_controls=Mock(),
                guide_end=Mock(),_show_unlocated_answer=Mock())
        with patch('zhilu_sample.window_target.snapshot_valid',return_value=True):
            GlassOverlay._page_move(host,1)
            self.assertEqual(host._task_reply['say'],text['say'])
            host.guide_begin.assert_not_called()
            GlassOverlay._page_move(host,-1)
            GlassOverlay._page_move(host,1)
            self.assertEqual(host._task_reply['say'],text['say'])
        host._input_submit.assert_not_called()

    def test_complete_text_from_model_advances_when_later_target_has_no_box(self):
        snapshot = {'hwnd': 1, 'pid': 2, 'rect': [0, 0, 800, 600]}
        reply = dict(current_action='打开设置', current_step_index=1, say='点击打开设置',
                     found=True, has_box=True, confidence=.95, rect_logical=[10, 10, 20, 30],
                     window_snapshot=snapshot, steps=['打开设置', '在显示页选择夜间模式'],
                     visible_actions=[])
        host = NS(_task_goal='打开夜间模式', _task_paused=False, _input_submit=Mock(),
                  _display_reply=None, _clear_arrow=Mock(), _clear_inline_answer=Mock(),
                  guide_end=Mock(), _push_ai_reply=Mock(), _sync_task_controls=Mock(),
                  _task_actions_state=lambda: {'next': True, 'back': True})
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=True):
            GlassOverlay._on_pipeline_ok(host, reply)
            GlassOverlay._page_move(host, 1)
        self.assertEqual(host._display_reply['current_action'], '在显示页选择夜间模式')
        self.assertFalse(host._display_reply['has_box'])
        host._input_submit.assert_not_called()

    def test_page_change_keeps_known_steps_and_drops_old_boxes_without_request(self):
        snapshot = {'hwnd': 1, 'pid': 2, 'rect': [0, 0, 800, 600]}
        items = [
            dict(current_action=step, say=step, found=True, has_box=True,
                 rect_logical=[20, 20, 20, 20], rect_phys=[20, 20, 20, 20],
                 bbox_norm=[.1, .1, .2, .2], window_snapshot=snapshot)
            for step in ('打开设置', '选择显示分类')
        ]
        host = NS(_page_plan=(items, 0), _guidance_stale=True, _task_goal='显示设置',
                  _task_actions_state=lambda: {'next': True, 'back': True},
                  _input_submit=Mock(), _clear_arrow=Mock(), guide_end=Mock(),
                  _sync_task_controls=Mock(), guide_begin=Mock())
        GlassOverlay._page_move(host, 1)
        self.assertEqual(host._display_reply['say'], '选择显示分类')
        self.assertIsNone(host._display_reply['rect_logical'])
        self.assertIsNone(host._display_reply['rect_phys'])
        self.assertIsNone(host._answer_window_snapshot)
        GlassOverlay._page_move(host, -1)
        self.assertIsNone(host._display_reply['rect_logical'])
        self.assertEqual(G.confirmed_steps(host), ['打开设置'])
        host._input_submit.assert_not_called()

    def test_same_page_plan_stops_before_missing_text_step(self):
        items = [
            dict(step_index=3, action='拖出矩形', gesture='drag', bbox=[.025,.295,.782,900]),
            dict(step_index=4, action='选择文字工具', gesture='click', bbox=[.216,118,.234,164]),
            dict(step_index=6, action='打开文件菜单', gesture='click', bbox=[.016,55,.044,94]),
        ]
        primary = [.584,.116,.6,.148]
        result = G.visible_actions(items, primary, current_index=2, total_steps=6)
        self.assertEqual([item['action'] for item in result], ['拖出矩形', '选择文字工具'])
        self.assertEqual(G.visible_actions(items, primary, total_steps=6), [])

    def test_same_page_plan_repairs_real_mixed_coordinates_in_order(self):
        items = G.visible_actions([
            dict(action='在画布绘制矩形', gesture='drag', bbox=[.025,.295,.782,900]),
            dict(action='选择文字工具', gesture='click', bbox=[.216,118,.234,164]),
            dict(action='打开文件菜单', gesture='click', bbox=[.016,55,.044,94]),
        ], [.584,.116,.6,.148])
        self.assertEqual([item['gesture'] for item in items], ['drag','click','click'])
        self.assertEqual(items[0]['bbox'], [.025,.295,.782,.9])
        self.assertEqual(items[1]['bbox'], [.216,.118,.234,.164])
        self.assertEqual(items[2]['bbox'], [.016,.055,.044,.094])

    def test_automatic_stagnation_retracts_target_and_offers_explicit_progress(self):
        previous=dict(current_action='选择矩形工具',found=True,has_box=True,bbox_norm=[.1,.1,.2,.2])
        host=NS(_task_goal='绘制',_task_reply=previous,_repeated_guidance=('绘制',1),
                _task_paused=False,_clear_inline_answer=Mock(),_push_ai_reply=Mock(),
                _clear_arrow=Mock(),guide_end=Mock(),_show_unlocated_answer=Mock())
        reply=dict(previous,automatic_follow=True,expects_click=True,rect_logical=[100,100,40,40],
                   say='再次点击矩形',task_relation='continue',visible_actions=[{'action':'选蓝色'}])
        GlassOverlay._on_pipeline_ok(host,reply)
        self.assertFalse(host._task_reply['found'])
        self.assertFalse(host._task_reply['expects_click'])
        self.assertEqual(host._task_reply['visible_actions'],[])
        self.assertIn('done',G.feedback_actions(host._task_reply))
        self.assertIn('不会继续反复标记',host._task_reply['say'])
        host._task_reply=dict(previous,current_action='',label='矩形工具')
        host._repeated_guidance=('绘制',1)
        GlassOverlay._on_pipeline_ok(host,dict(reply,current_action='',label='矩形工具'))
        self.assertIn('done',G.feedback_actions(host._task_reply))
        self.assertIn('missing',G.feedback_actions(host._task_reply))

    def test_page_plan_advances_and_rewinds_locally_then_requests_at_end(self):
        snapshot = {'hwnd':1,'pid':2,'rect':[0,0,800,600]}
        items = [dict(current_action=label,rect_logical=[i*40,10,30,30],window_snapshot=snapshot)
                 for i,label in enumerate(('选矩形','选蓝色','画矩形'),1)]
        host=NS(_page_plan=(items,0),_guidance_stale=False,_task_goal='绘图',
                _task_actions_state=lambda:{'next':True,'back':True},_input_submit=Mock(),
                _logical_rect_to_local=lambda rect:rect,_clear_arrow=Mock(),guide_begin=Mock(),guide_end=Mock(),
                guide_element=lambda rect:rect,_show_inline_answer=Mock(),_sync_task_controls=Mock())
        with patch('zhilu_sample.window_target.snapshot_valid',return_value=True):
            GlassOverlay._page_move(host,1)
            self.assertEqual(host._task_reply['current_action'],'选蓝色')
            self.assertEqual(G.confirmed_steps(host),['选矩形'])
            GlassOverlay._page_move(host,-1)
            self.assertEqual(host._task_reply['rect_logical'],items[0]['rect_logical'])
            GlassOverlay._page_move(host,1)
            GlassOverlay._page_move(host,1)
            host._input_submit.assert_not_called()
            GlassOverlay._page_move(host,1)
        self.assertEqual(G.confirmed_steps(host),['选矩形','选蓝色','画矩形'])
        host._input_submit.assert_called_once()
        self.assertEqual(host._page_plan[1], 2)

    def test_group_markers_follow_card_and_hide_together(self):
        card=InlineGuide();self.addCleanup(card.close)
        card.set_connector_enabled(True)
        extras=[QRect(400,100,40,30),QRect(500,200,80,40)]
        card.set_answer('① 选择矩形','② 选择蓝色\n③ 绘制矩形',QRect(100,100,30,30),
                        QRect(0,0,1000,700),extra_targets=extras)
        card.show();self.app.processEvents()
        self.assertEqual(len(card._connector._markers),3)
        card.move(card.x()+5,card.y()+5);self.app.processEvents()
        self.assertEqual(len(card._connector._markers),3)
        card.hide();self.assertFalse(card._connector.isVisible())


if __name__=='__main__': main()
