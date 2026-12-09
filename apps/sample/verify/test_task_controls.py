"""任务控制的离线交互检查；不获取桌面、不联网、不注册全局钩子。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QPoint, QPointF, QRect, Qt
from PyQt6.QtWidgets import QApplication, QWidget
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.inline_guide import TaskControls
from zhilu_sample.panel import content as panel


class TaskControlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def host(self, **fields):
        state = dict(_worker=None, _task_paused=False, _resume_pending=False,
                     _selecting=False, _closing=False, _capture_scope='window',
                     _task_goal='', _ai_goal='', _frost=1,
                     isVisible=lambda: True, _ball_shape=lambda: (100, 200, panel.PANEL_W, panel.PANEL_H, 18))
        state.update(fields)
        host = SimpleNamespace(**state)
        host._task_control_state = lambda: GlassOverlay._task_control_state(host)
        return host

    def test_controls_map_panel_offset_and_do_not_cover_tabs(self):
        host = self.host()
        for action in ('scope', 'pause'):
            rect = panel.task_control_rect(action)
            point = rect.center() + QPointF(100, 200)
            self.assertEqual(GlassOverlay._task_control_hit(host, point), action)
            self.assertLess(rect.bottom(), panel.task_control_rect('chat').top())
        host._frost = 0
        self.assertIsNone(GlassOverlay._task_control_hit(host, point))

    def test_header_and_composer_targets_remain_separate(self):
        self.assertEqual((panel.PANEL_W, panel.PANEL_H),
                         (GlassOverlay.PANEL_W_PX, GlassOverlay.PANEL_H_PX))
        actions = ('more', 'records', 'scope', 'delegate',
                   'pause', 'chat', 'steps', 'voice', 'send', 'cancel_voice')
        bounds = panel.QRectF(0, 0, panel.PANEL_W, panel.PANEL_H)
        for index, action in enumerate(actions):
            rect = panel.task_control_rect(action)
            self.assertTrue(bounds.contains(rect), action)
            for other in actions[index + 1:]:
                self.assertFalse(rect.intersects(panel.task_control_rect(other)), (action, other))
        for action in ('voice', 'send', 'cancel_voice'):
            self.assertFalse(panel.input_text_rect().intersects(panel.task_control_rect(action)))
        self.assertGreaterEqual(panel.BODY_Y1 - panel.BODY_Y0, 240)

    def test_shared_phase_prioritizes_pause_over_pending_review(self):
        host = self.host(_task_goal='导出图片', _follow_pending=True, _task_paused=True)
        state = host._task_control_state()
        self.assertEqual(state['phase'], 'paused')
        self.assertIn('已暂停', state['compact_status'])
        self.assertFalse(GlassOverlay._can_observe_task(host))

        host._task_paused = False
        host._task_completed = True
        self.assertEqual(host._task_control_state()['phase'], 'complete')
        self.assertFalse(GlassOverlay._can_observe_task(host))

    def test_repeated_missing_requires_careful_review_only_for_its_task(self):
        from zhilu_sample.guidance import needs_careful_review
        host = self.host(_task_goal='保存图片', _missing_feedback=('保存图片', 2))
        self.assertTrue(needs_careful_review(host))
        host._task_goal = '另一个任务'
        self.assertFalse(needs_careful_review(host))


    def test_very_short_screen_retains_reading_area_and_separate_controls(self):
        for height in (360, 400, 479):
            with self.subTest(height=height):
                bottom = panel.body_y1(0, 1, True, h=height)
                self.assertGreaterEqual(bottom - panel.body_y0(height), 40)
                targets = [panel.task_control_rect(action, height)
                           for action in ('scope', 'delegate', 'pause', 'chat', 'steps')]
                for index, rect in enumerate(targets):
                    self.assertLessEqual(rect.bottom(), panel.body_y0(height))
                    for other in targets[index + 1:]:
                        self.assertFalse(rect.intersects(other))
                self.assertLess(panel.feedback_button_rect('done', 0, 1, {'done': True}, height).bottom(),
                                panel.att_band_rect(0, 1, height).top())

    def test_composer_buttons_stay_inside_input_slot_at_all_panel_heights(self):
        for height in (360, 480, 620):
            with self.subTest(height=height):
                top = panel.INPUT_Y0 + height - panel.PANEL_H
                slot = panel.QRectF(panel.PAD_X, top, panel.RIGHT - panel.PAD_X,
                                   height - panel.INPUT_TAIL - top)
                voice, send = [panel.task_control_rect(action, height) for action in ('voice', 'send')]
                for rect in (voice, send):
                    self.assertTrue(slot.contains(rect))
                    self.assertFalse(panel.input_text_rect(height).intersects(rect))
                self.assertEqual(voice.size(), send.size())
                self.assertEqual(voice.center().y(), send.center().y())
                self.assertGreater(send.left() - voice.right(), 0)
                self.assertGreater(slot.right() - send.right(), 0)

    def test_panel_opening_has_no_long_pause_and_settles_at_different_frame_rates(self):
        for fps in (60, 120):
            host = SimpleNamespace(_ball_hover=0., _ball_show=1., _ball_show_to=1.,
                                   _dh=0., _dh_target=0., _dh_max=lambda: panel.dh_max(),
                                   _chips=1., _chips_target=1., _ball_bp=None,
                                   _ball_v=0., _ball_v_to=.5, _ball_hold_t=-1.,
                                   _frost=0., _ball_p=0.,
                                   EXPAND_MS=GlassOverlay.EXPAND_MS,
                                   HOLD_MS=GlassOverlay.HOLD_MS,
                                   FROST_IN_MS=GlassOverlay.FROST_IN_MS,
                                   FROST_OUT_MS=GlassOverlay.FROST_OUT_MS)
            elapsed = 0.
            while host._frost < .999 and elapsed < .45:
                GlassOverlay._ball_step(host, 1 / fps, False)
                elapsed += 1 / fps
            self.assertEqual(host._ball_v, 1., fps)
            self.assertAlmostEqual(host._frost, 1., places=3, msg=str(fps))
            self.assertLess(elapsed, .42, fps)

    def test_small_screen_keeps_editor_and_send_inside_panel(self):
        shape_host = SimpleNamespace(BALL_D_PX=52, BALL_GROW_PX=3, _ball_hover=0,
                                     _ball_c=QPoint(762, 240), _ball_v=1.,
                                     PANEL_W_PX=panel.PANEL_W, PANEL_H_PX=panel.PANEL_H,
                                     PANEL_R_PX=panel.PANEL_R,
                                     glass=SimpleNamespace(width=lambda: 800, height=lambda: 480))
        shape = GlassOverlay._ball_shape(shape_host)
        self.assertEqual(shape[3], 480)
        self.assertLessEqual(shape[1] + shape[3], 480)
        for attachments, actions in ((0, False), (1, True)):
            growth = panel.dh_max(attachments, actions, h=480)
            self.assertGreaterEqual(panel.body_y1(growth, attachments, actions, h=480)
                                    - panel.BODY_Y0, panel.BODY_MIN_H)
            editor = panel.input_text_rect(480, growth)
            send = panel.task_control_rect('send', 480)
            self.assertGreater(editor.height(), 20)
            self.assertLessEqual(send.bottom(), 480)
            self.assertFalse(editor.intersects(send))
        host = self.host(_ball_shape=lambda: shape)
        local = panel.task_control_rect('send', 480).center()
        self.assertEqual(GlassOverlay._task_control_hit(host, local + QPointF(shape[0], shape[1])), 'send')

    def test_idle_and_busy_actions_do_not_send_or_change_scope(self):
        host = self.host(_worker=object())
        host.toggle_pause, host._show_scope_menu = Mock(), Mock()
        GlassOverlay._task_control_action(host, 'scope')
        host._show_scope_menu.assert_not_called()
        host._worker = None
        GlassOverlay._task_control_action(host, 'pause')
        host.toggle_pause.assert_not_called()
        self.assertEqual(host._task_control_state()['status'], '未观察')
        self.assertFalse(host._task_control_state()['pause_enabled'])

    def test_pause_is_available_during_request_and_scope_is_blocked(self):
        host = self.host(_worker=object(), _task_goal='打开设置')
        host.toggle_pause, host._show_scope_menu = Mock(), Mock()
        GlassOverlay._task_control_action(host, 'pause')
        host.toggle_pause.assert_called_once()
        self.assertFalse(host._task_control_state()['scope_enabled'])
        host._task_paused = True
        host._resume_pending = True
        self.assertEqual(host._task_control_state()['pause_label'], '取消')

    def test_scope_menu_switch_uses_existing_scope_path_without_request(self):
        host = QWidget()
        self.addCleanup(host.close)
        host._screen_scope = 'window'
        host._ball_shape = lambda: (0, 0, 330, 420, 18)
        host._choose_screen_scope = Mock()
        host._new_panel_menu = lambda trigger: GlassOverlay._new_panel_menu(host, trigger)
        GlassOverlay._show_scope_menu(host)
        self.addCleanup(host._scope_menu.close)
        window, screen = host._scope_menu.actions()
        self.assertEqual([window.text(), screen.text()], ['当前窗口', '当前主屏'])
        self.assertTrue(window.isChecked())
        self.assertFalse(screen.isChecked())
        screen.trigger()
        host._choose_screen_scope.assert_called_once_with('screen')

    def test_visible_menu_prevents_periodic_raising_of_overlay_and_input(self):
        host = self.host(_hwnd=123, input_box=Mock(), dropsink=Mock(),
                         _scope_menu=SimpleNamespace(isVisible=lambda:True))
        host.input_box.hasFocus.return_value=False
        host.input_box.isVisible.return_value=False
        host.dropsink.isVisible.return_value=False
        with patch('zhilu_sample.overlay.reassert_topmost') as raise_window:
            for _ in range(3):
                GlassOverlay._keep_top(host)
        raise_window.assert_not_called()

    def test_delegate_menu_is_topmost_and_its_choices_reach_the_start_action(self):
        host=QWidget()
        self.addCleanup(host.close)
        host._ball_shape=lambda:(0,0,330,420,18)
        host._start_delegate=Mock()
        host._new_panel_menu = lambda trigger: GlassOverlay._new_panel_menu(host, trigger)
        GlassOverlay._show_delegate_menu(host)
        self.addCleanup(host._scope_menu.close)
        self.assertFalse(host._scope_menu.isWindow())
        self.assertIs(host._scope_menu.window(), host)
        next(action for action in host._scope_menu.actions() if action.text() == '这一步你来').trigger()
        host._start_delegate.assert_called_once_with(True)

    def test_compact_controls_never_duplicate_scope_selector(self):
        from PyQt6.QtWidgets import QComboBox, QPushButton
        controls = TaskControls(Mock())
        self.addCleanup(controls.close)
        controls.set_state('已暂停 · 停止观察', True)
        self.assertEqual(controls.findChildren(QComboBox), [])
        self.assertNotIn('框选', [button.text() for button in controls.findChildren(QPushButton)])
        self.assertEqual(controls.pause.text(), '继续')

    def test_compact_pause_position_is_stable_when_recheck_becomes_available(self):
        controls = TaskControls(Mock(), on_end=Mock(), on_refresh=Mock())
        self.addCleanup(controls.close)
        controls.set_state('正在等待回答', False)
        controls.show()
        self.app.processEvents()
        before = controls.pause.mapTo(controls, QPoint())
        controls.refresh.show()
        controls.set_state('窗口已变化，请重新查看当前画面后继续操作。', False)
        self.app.processEvents()
        self.assertEqual(controls.pause.mapTo(controls, QPoint()), before)
        self.assertEqual(controls.width(), 380)
        self.assertTrue(controls.rect().contains(QRect(controls.end.mapTo(controls, QPoint()), controls.end.size())))

    def test_input_hit_surface_follows_multiline_resize(self):
        from zhilu_sample.panel.inputbox import InputBox
        box = InputBox()
        self.addCleanup(box.close)
        box.show()
        box.resize(316, 140)
        self.app.processEvents()
        self.assertEqual(box._pad.geometry(), box.rect())
        box.resize(250, 36)
        self.app.processEvents()
        self.assertEqual(box._pad.geometry(), box.rect())

    def test_expanded_panel_hides_external_controls_and_updates_header(self):
        host = self.host(_task_controls=Mock(), content=Mock(), _shot_saved=None)
        GlassOverlay._sync_task_controls(host)
        host._task_controls.hide.assert_called_once()
        host.content.set_task_controls.assert_called_once_with(host._task_control_state())

    def test_end_task_cancels_request_preserves_chat_and_rejects_late_result(self):
        worker = SimpleNamespace(cancel=Mock())
        conversation = [('user', '打开设置', None)]
        host = self.host(_worker=worker, _task_goal='打开设置', _ai_goal='我已完成',
                         _ai_thread=list(conversation), _request_epoch=4,
                         _resume_pending=True, _task_paused=True,
                         glass=SimpleNamespace(sel=(10, 20, 30, 40)), content=Mock())
        host._restore_after_shot = Mock()
        host._clear_inline_answer = Mock()
        host._clear_arrow = Mock()
        host.guide_end = Mock()
        host._sync_task_controls = Mock()
        host._on_pipeline_ok = Mock()
        GlassOverlay._end_task(host)
        worker.cancel.assert_called_once()
        GlassOverlay._deliver_request(host, worker, 4, 'ok', {'say': '迟到结果'})
        host._on_pipeline_ok.assert_not_called()
        self.assertEqual(host._ai_thread, conversation)
        self.assertEqual(host._task_goal, '')
        self.assertFalse(host._resume_pending)
        self.assertIsNone(host.glass.sel)
        self.assertEqual(host._task_control_state()['status'], '正在停止')
        self.assertFalse(host._task_control_state()['pause_enabled'])
        host._sync_inline_actions = Mock()
        GlassOverlay._on_pipeline_finished(host)
        self.assertEqual(host._task_control_state()['status'], '未观察')
        self.assertFalse(host._task_control_state()['end_enabled'])

    def test_typed_stop_does_not_capture_or_call_model_even_when_busy(self):
        host = self.host(_worker=object(), _end_task=Mock(), _task_goal='原任务', _push_ai_reply=Mock())
        GlassOverlay._input_submit(host, '结束任务')
        host._end_task.assert_called_once()

    def test_explicit_pause_text_is_local_and_idempotent(self):
        for text in ('等一下', '先暂停！', '暂停任务。'):
            host = self.host(_worker=object(), toggle_pause=Mock())
            GlassOverlay._input_submit(host, text)
            host.toggle_pause.assert_called_once()
            host._task_paused = True
            host.toggle_pause.reset_mock()
            GlassOverlay._input_submit(host, text)
            host.toggle_pause.assert_not_called()

    def test_return_is_disabled_while_request_is_active(self):
        host = self.host(_worker=object(), _previous_tasks=[{'goal':'原目标'}],
                         _resume_previous_task=Mock())
        GlassOverlay._task_control_action(host, 'return')
        host._resume_previous_task.assert_not_called()

    def test_send_button_uses_real_input_submission(self):
        from zhilu_sample.panel.inputbox import InputBox
        sent = []
        box = InputBox(on_submit=sent.append)
        self.addCleanup(box.close)
        host = self.host(input_box=box)
        box.setPlainText('解释这个界面')
        GlassOverlay._task_control_action(host, 'send')
        self.app.processEvents()
        self.assertEqual(sent, ['解释这个界面'])
        self.assertEqual(box.toPlainText(), '')

    def test_suggestions_fill_draft_without_submission_or_capture(self):
        host = self.host(input_box=Mock(), _input_submit=Mock(), _begin_region_select=Mock())
        GlassOverlay._task_control_action(host, 'starter0')
        host.input_box.setPlainText.assert_called_with('这个界面可以做什么？')
        host._input_submit.assert_not_called()
        host._begin_region_select.assert_not_called()
        GlassOverlay._task_control_action(host, 'starter2')
        host._begin_region_select.assert_called_once()
        host._input_submit.assert_not_called()

    def test_busy_blocks_send_selection_and_suggestions(self):
        host = self.host(_worker=object(), input_box=Mock(), _begin_region_select=Mock())
        for action in ('send','select','starter0'):
            GlassOverlay._task_control_action(host, action)
        host.input_box._submit.assert_not_called()
        host.input_box.setPlainText.assert_not_called()
        host._begin_region_select.assert_not_called()

    def test_hidden_suggestions_do_not_steal_clicks_from_conversation(self):
        host = self.host(_chips=1, _ai_thread=[('ai','真实回答',None)])
        point = panel.task_control_rect('starter0').center() + QPointF(100,200)
        self.assertIsNone(GlassOverlay._task_control_hit(host, point))

    def test_explicit_resume_text_uses_existing_resume_control(self):
        for text in ('继续任务', '恢复任务。'):
            host = self.host(_task_paused=True, toggle_pause=Mock())
            GlassOverlay._input_submit(host, text)
            host.toggle_pause.assert_called_once()

    def test_repeated_resume_keeps_pending_resume_but_pause_cancels_it(self):
        host = self.host(_task_paused=True, _resume_pending=True, toggle_pause=Mock())
        GlassOverlay._input_submit(host, '恢复任务')
        host.toggle_pause.assert_not_called()
        GlassOverlay._input_submit(host, '先暂停')
        host.toggle_pause.assert_called_once()

    def test_end_task_exits_selection_without_changing_saved_capture_scope(self):
        host = self.host(_selecting=True, _capture_scope='selection',
                         _ai_thread=[], glass=SimpleNamespace(sel=None), content=Mock())
        host.end_select = Mock()
        host._restore_after_shot = Mock()
        host._clear_inline_answer = Mock()
        host._clear_arrow = Mock()
        host.guide_end = Mock()
        host._sync_task_controls = Mock()
        GlassOverlay._end_task(host)
        host.end_select.assert_called_once()
        self.assertEqual(host._capture_scope, 'selection')


if __name__ == '__main__':
    unittest.main()
