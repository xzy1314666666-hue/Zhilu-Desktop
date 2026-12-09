"""离屏验证面板点击边界；不安装钩子、不采集、不发送系统输入。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from contextlib import ExitStack
from pathlib import Path
import sys
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QInputMethodEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.panel.content import task_control_rect, input_text_rect
from zhilu_sample.win32 import mousehook


class PanelInteractionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: default
        self.stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
        self.stack.enter_context(patch.object(mousehook, 'install', side_effect=AssertionError('禁止全局钩子')))
        self.stack.enter_context(patch.object(mousehook, 'uninstall', side_effect=AssertionError('禁止全局钩子')))
        self.overlay = GlassOverlay(windowed=True)
        self.overlay.resize(1280, 800)
        self.overlay.glass.resize(1280, 800)
        self.addCleanup(self.overlay.close)
        self.stack.enter_context(patch.object(GlassOverlay, 'isVisible', return_value=True))
        self.stack.enter_context(patch.object(self.overlay, '_remember_target_window'))
        self.overlay._ball_c = QPoint(400, 300)
        self.overlay._ball_v = self.overlay._ball_v_to = self.overlay._frost = 1.0
        self.overlay._coord_checked = True
        self.overlay._dpr = 1.0

    def point(self, x, y):
        left, top, _, _, _ = self.overlay._ball_shape()
        return self.overlay.mapToGlobal(QPoint(round(left + x), round(top + y)))

    def event(self, message, point):
        return self.overlay._on_hook_event(message, point.x(), point.y())

    def click(self, point):
        return (self.event(mousehook.WM_LBUTTONDOWN, point),
                self.event(mousehook.WM_LBUTTONUP, point))

    def test_coordinate_check_uses_the_current_cursor_during_a_pending_move(self):
        self.overlay._dpr = 1.25
        for position, warns in ((QPoint(1166, 678), False), (QPoint(980, 570), True)):
            with self.subTest(warns=warns):
                self.overlay._coord_checked = False
                with patch.object(mousehook, 'cursor_physical', return_value=(1458, 848)), \
                        patch('zhilu_sample.overlay.QCursor.pos', return_value=position), \
                        patch('builtins.print') as report:
                    self.assertFalse(self.event(mousehook.WM_MOUSEMOVE, QPoint(1099, 662)))
                    self.assertTrue(self.overlay._coord_checked)
                    self.assertEqual(report.called, warns)

    def test_panel_blank_and_text_do_not_collapse_or_pass_through(self):
        for x, y in ((180, 22), (180, 188), (10, 400), (370, 300)):
            with self.subTest(point=(x, y)):
                self.assertEqual(self.click(self.point(x, y)), (True, True))
                self.assertEqual(self.overlay._ball_v_to, 1.0)

    def test_outside_click_collapses_and_reaches_underlying_app(self):
        self.assertEqual(self.click(self.point(-30, 180)), (False, False))
        self.assertEqual(self.overlay._ball_v_to, 0.0)

    def test_click_in_guided_task_reaches_application_without_collapsing_panel(self):
        self.overlay._task_goal = '另存为 PNG'
        snapshot = {'hwnd': 10, 'pid': 20}
        self.overlay._answer_window_snapshot = snapshot
        point = self.point(-30, 180)
        with patch('zhilu_sample.window_target.task_window_at', return_value=True) as at:
            self.assertFalse(self.event(mousehook.WM_LBUTTONDOWN, point))
        at.assert_called_once_with(snapshot, point.x(), point.y())
        self.assertEqual(self.overlay._ball_v_to, 1.0)

    def test_hidden_overlay_finishes_swallowed_button_pair(self):
        self.overlay._hook_grab = 'L'
        with patch.object(self.overlay, 'isVisible', return_value=False):
            self.assertTrue(self.event(mousehook.WM_LBUTTONUP, QPoint(20,20)))
        self.assertIsNone(self.overlay._hook_grab)
        location = self.point(-55, 120)
        self.assertFalse(self.event(mousehook.WM_RBUTTONDOWN, location))
        self.assertFalse(self.event(mousehook.WM_RBUTTONUP, location))

    def test_rebuilding_gl_releases_owned_press_and_passes_new_clicks(self):
        self.overlay._hook_grab = 'L'
        self.overlay._ball_bp = {'moved': True}
        ball = self.overlay.mapToGlobal(self.overlay._ball_c)
        self.overlay.glass.invalidate_frame()
        self.assertTrue(self.event(mousehook.WM_LBUTTONUP, ball))
        self.assertIsNone(self.overlay._hook_grab)
        self.assertIsNone(self.overlay._ball_bp)
        self.assertEqual(self.click(ball), (False, False))

    def test_more_menu_scrolls_inside_a_short_panel(self):
        self.overlay._sync_content()
        self.overlay._task_control_action('more')
        menu = self.overlay._scope_menu
        self.overlay.content.resize(380, 250)
        menu.popup(self.point(260,90))
        self.app.processEvents()
        self.assertLess(menu.geometry().bottom(), self.overlay.content.height())
        self.assertGreater(menu._scroll.verticalScrollBar().maximum(), 0)

    def test_pin_toggle_preserves_panel_and_manual_close_remains_available(self):
        pin = task_control_rect('pin').center()
        self.assertFalse(task_control_rect('pin').isEmpty())
        self.assertEqual(self.click(self.point(pin.x(), pin.y())), (True, True))
        self.assertTrue(self.overlay._panel_pinned)
        self.assertEqual(self.click(self.point(-30, 180)), (False, False))
        self.assertEqual(self.overlay._ball_v_to, 1.0)
        self.click(self.point(pin.x(), pin.y()))
        self.assertFalse(self.overlay._panel_pinned)
        self.click(self.point(-30, 180))
        self.assertEqual(self.overlay._ball_v_to, 0.0)
        self.overlay._ball_v_to = 1.0
        self.click(self.point(pin.x(), pin.y()))
        self.click(self.point(358, 22))
        self.assertEqual(self.overlay._ball_v_to, 0.0)

    def test_input_and_product_popup_are_internal(self):
        editor = input_text_rect(h=self.overlay._ball_shape()[3])
        input_rect = QRect(self.point(editor.left(), editor.top()), self.point(editor.right(), editor.bottom()))
        with patch.object(self.overlay, '_input_box_rect', return_value=input_rect):
            self.assertEqual(self.click(input_rect.center()), (False, False))
        popup = Mock()
        popup.isVisible.return_value = True
        popup.geometry.return_value = QRect(self.point(-80, 200), self.point(-10, 260))
        self.overlay._scope_menu = popup
        self.assertEqual(self.click(popup.geometry().center()), (False, False))
        self.assertEqual(self.overlay._ball_v_to, 1.0)
        self.click(self.point(-150, 180))
        self.assertEqual(self.overlay._ball_v_to, 0.0)

    def test_drag_keeps_panel_open(self):
        point = self.point(110, 22)
        initial = QPoint(self.overlay._ball_c)
        self.assertTrue(self.event(mousehook.WM_LBUTTONDOWN, point))
        self.assertFalse(self.event(mousehook.WM_MOUSEMOVE, point + QPoint(35, 25)))
        self.assertTrue(self.event(mousehook.WM_LBUTTONUP, point + QPoint(35, 25)))
        self.assertEqual(self.overlay._ball_v_to, 1.0)
        self.assertNotEqual(self.overlay._ball_c, initial)

    def test_more_menu_keeps_end_explicit_and_disabled_when_idle(self):
        self.overlay._task_control_action('more')
        menu = self.overlay._scope_menu
        items = {item.text(): item for item in menu.actions()}
        self.assertEqual(list(items),
                         ['联动练习', '按住看刚才 · 记一次操作', '拖线问关系', '原位比划', '钉住内容 · 切窗再问',
                          '选择 Obsidian Vault…', '从笔记复练…', '拿我的作品试一下…', '任务跟进与代办…',
                          '返回上一任务', '结束当前任务'])
        self.assertFalse(items['联动练习'].isEnabled())
        self.assertTrue(items['按住看刚才 · 记一次操作'].isEnabled())
        self.assertFalse(items['结束当前任务'].isEnabled())
        with patch.object(self.overlay, '_screen_action') as screen_action:
            items['拖线问关系'].trigger()
            screen_action.assert_called_once_with('line')
            screen_action.reset_mock()
            items['从笔记复练…'].trigger()
            screen_action.assert_called_once_with('replay')
        items['拿我的作品试一下…'].trigger()
        self.addCleanup(self.overlay._door_lab.close)
        self.assertTrue(self.overlay._door_lab.isVisible())
        self.assertFalse(menu.isVisible())
        self.overlay._door_lab.close()

        self.overlay._task_goal = '测试任务'
        self.overlay._task_control_action('more')
        menu = self.overlay._scope_menu
        self.assertTrue(menu.actions()[-1].isEnabled())
        self.assertEqual(self.overlay._task_goal, '测试任务')
        with patch.object(self.overlay, '_end_task') as end:
            menu.actions()[-1].trigger()
            end.assert_called_once()
        menu.close()

    def test_scope_trigger_toggles_and_other_trigger_switches_menu(self):
        self.overlay._sync_content()
        self.overlay._task_control_action('scope')
        first = self.overlay._scope_menu
        self.assertTrue(first.isVisible())
        self.overlay._task_control_action('scope')
        self.assertFalse(first.isVisible())
        self.assertIs(self.overlay._scope_menu, first)
        self.overlay._task_control_action('scope')
        self.assertTrue(self.overlay._scope_menu.isVisible())
        self.overlay._task_control_action('records')
        self.assertEqual(self.overlay._scope_menu.trigger, 'records')
        self.assertTrue(self.overlay._scope_menu.isVisible())
        self.overlay._scope_menu.close()

    def test_text_only_header_button_preserves_and_restores_screen_preference(self):
        self.overlay._sync_content()
        button = self.overlay.content.text_only_button
        self.assertTrue(button.isVisible())
        self.assertFalse(button.isChecked())
        self.assertFalse(button.geometry().intersects(task_control_rect('records').toAlignedRect()))
        self.assertLess(button.geometry().right(),
                        self.overlay.PANEL_W_PX - self.overlay.PANEL_PAD_PX - self.overlay.PANEL_X_HIT_PX)
        with patch.object(self.overlay, '_blank_for_shot') as capture:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertEqual(self.overlay._capture_scope, 'text')
            self.assertTrue(button.isChecked())
            self.assertEqual(button.toolTip(), '自动读取屏幕')
            self.overlay._task_control_action('scope')
            window, screen = self.overlay._scope_menu.actions()
            self.assertTrue(window.isChecked())
            screen.trigger()
            self.assertEqual(self.overlay._capture_scope, 'text')
            self.assertEqual(self.overlay._task_control_state()['screen_scope'], 'screen')
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertEqual(self.overlay._capture_scope, 'screen')
            self.assertFalse(button.isChecked())
            capture.assert_not_called()

    def test_screenshot_button_remains_available_for_another_selection(self):
        self.overlay._sync_content()
        button = self.overlay.content.composer_buttons['clip']
        self.assertTrue(button.isVisible())
        with patch.object(self.overlay, '_pick_draft_region') as picker:
            for expected in (1, 2):
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.app.processEvents()
                self.assertEqual(picker.call_count, expected)

    def test_internal_menu_trigger_closes_without_reopening_or_native_popup(self):
        self.overlay._sync_content()
        self.overlay._task_control_action('scope')
        menu = self.overlay._scope_menu
        self.assertFalse(menu.isWindow())
        self.assertIs(menu.window(), self.overlay.content)
        self.assertIsNone(QApplication.activePopupWidget())
        rect = task_control_rect('scope', self.overlay.content.height())
        QTest.mouseClick(self.overlay.content, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        QTest.qWait(10)
        self.assertFalse(menu.isVisible())
        self.assertIs(self.overlay._scope_menu, menu)

    def test_send_button_submits_once_without_enter(self):
        submit = Mock()
        self.overlay.input_box._on_submit = submit
        self.overlay.input_box.setPlainText('点击箭头直接发送')
        panel = self.overlay.content
        panel.resize(self.overlay.PANEL_W_PX, self.overlay.PANEL_H_PX)
        panel.set_opacity(1)
        panel.set_task_controls(self.overlay._task_control_state())
        panel.show()
        self.app.processEvents()
        QTest.mouseClick(panel.composer_buttons['send'], Qt.MouseButton.LeftButton)
        QTest.qWait(10)
        submit.assert_called_once_with('点击箭头直接发送')
        self.assertEqual(self.overlay.input_box.toPlainText(), '')

    def test_card_correction_is_retained_for_later_automatic_review(self):
        from types import SimpleNamespace
        from test_product_flow import OfflineWorker
        overlay = self.overlay
        overlay._task_goal = '导出JPG'
        overlay._task_reply = {'found': True, 'has_box': True, 'steps': ['选JPG']}
        with patch.object(overlay, '_confirm_cloud_use', return_value=True), \
             patch('zhilu_sample.overlay._load_pipeline', return_value=SimpleNamespace(GroundingWorker=OfflineWorker)), \
             patch.object(overlay, '_blank_for_shot'), patch.object(overlay, '_snap_anim'):
            self.assertTrue(overlay._submit_guide_feedback('只有All Files，没有JPG'))
            worker = overlay._worker
            self.assertIn('只有All Files，没有JPG', worker.options['task_note'])
            worker.finished.emit()
            overlay._input_submit('检查操作结果', feedback='refresh', task_note='核实新画面', automatic_follow=True)
            self.assertIn('只有All Files，没有JPG', overlay._worker.options['task_note'])
            self.assertFalse(overlay._worker.options['automatic_follow'])
            overlay._worker.finished.emit()

    def test_internal_menu_escape_returns_focus_and_outside_click_closes_when_pinned(self):
        self.overlay._sync_content()
        editor = self.overlay.input_box
        editor.focus_for_typing()
        self.app.processEvents()
        self.overlay._task_control_action('scope')
        menu = self.overlay._scope_menu
        QTest.keyClick(menu, Qt.Key.Key_Escape)
        self.assertFalse(menu.isVisible())
        self.assertTrue(editor.hasFocus())
        self.overlay._task_control_action('scope')
        self.overlay._panel_pinned = True
        self.overlay._collapse_on_outside_click()
        self.assertFalse(self.overlay._scope_menu.isVisible())
        self.assertEqual(self.overlay._ball_v_to, 1.0)

    def test_click_editor_area_when_panel_is_above_it_restores_keyboard_focus(self):
        self.overlay._sync_content()
        panel, editor = self.overlay.content, self.overlay.input_box
        panel.raise_()
        panel.activateWindow()
        editor.clearFocus()
        self.app.processEvents()
        rect = input_text_rect(panel.height())
        QTest.mouseClick(panel, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        QTest.qWait(10)
        self.assertTrue(editor.hasFocus())
        QTest.keyClicks(self.app.focusWidget(), 'abc')
        self.assertEqual(editor.toPlainText(), 'abc')

    def test_click_input_padding_or_hint_also_focuses_editor(self):
        from zhilu_sample.panel import content
        self.overlay._sync_content()
        panel, editor = self.overlay.content, self.overlay.input_box
        points = [QPoint(content.PAD_X + 3, content.INPUT_Y0 + 3),
                  QPoint(content.PAD_X + 40, panel.height() - content.TOOL_TAIL)]
        for point in points:
            with self.subTest(point=point):
                panel.activateWindow()
                editor.clearFocus()
                self.app.processEvents()
                QTest.mouseClick(panel, Qt.MouseButton.LeftButton, pos=point)
                QTest.qWait(10)
                self.assertTrue(editor.hasFocus())

    def test_layout_sync_does_not_activate_or_raise_editor_repeatedly(self):
        self.overlay._sync_content()
        editor = self.overlay.input_box
        with patch.object(editor, 'focus_for_typing') as focus, \
             patch.object(editor, 'activateWindow') as activate, \
             patch.object(editor, 'raise_') as raise_editor:
            for _ in range(3):
                self.overlay._sync_content()
            focus.assert_not_called()
            activate.assert_not_called()
            raise_editor.assert_not_called()

    def test_editor_and_drop_handling_share_panel_window_after_reopen(self):
        for _ in range(3):
            self.overlay._sync_content()
            editor, panel = self.overlay.input_box, self.overlay.content
            self.assertIs(editor.parentWidget(), panel)
            self.assertIs(editor.window(), panel)
            self.assertFalse(editor.isWindow())
            self.assertFalse(self.overlay.dropsink.isVisible())
            self.assertTrue(panel.acceptDrops())
            self.assertTrue(panel.rect().contains(editor.geometry()))
            panel.hide()
            self.assertFalse(editor.isVisible())

    def test_right_click_task_area_schedules_follow_without_consuming_click(self):
        point = self.point(-40, 180)
        with patch.object(GlassOverlay, '_observe_task_operation') as observe:
            self.assertFalse(self.event(mousehook.WM_RBUTTONDOWN, point))
            observe.assert_not_called()
            self.assertFalse(self.event(mousehook.WM_RBUTTONUP, point))
            observe.assert_called_once()

    def test_task_scroll_reaches_unified_observer_without_consuming_scroll(self):
        point = self.point(-40, 180)
        with patch.object(GlassOverlay, '_observe_task_operation', return_value=True) as observe:
            self.assertFalse(self.overlay._on_hook_event(mousehook.WM_MOUSEWHEEL, point.x(), point.y(), 120 << 16))
            observe.assert_called_once()

    def test_send_button_commits_input_method_before_reading_text(self):
        submit = Mock()
        editor = self.overlay.input_box
        editor._on_submit = submit
        self.app.sendEvent(editor, QInputMethodEvent('nihao', []))
        self.assertTrue(editor._composing)
        def commit():
            event = QInputMethodEvent()
            event.setCommitString('你好')
            self.app.sendEvent(editor, event)
        panel = self.overlay.content
        panel.resize(self.overlay.PANEL_W_PX, self.overlay.PANEL_H_PX)
        panel.set_opacity(1)
        panel.set_task_controls(self.overlay._task_control_state())
        panel.show()
        self.app.processEvents()
        with patch('zhilu_sample.panel.inputbox.QApplication.inputMethod') as input_method:
            input_method.return_value.commit.side_effect = commit
            QTest.mouseClick(panel.composer_buttons['send'], Qt.MouseButton.LeftButton)
            for _ in range(100):
                if submit.called:
                    break
                QTest.qWait(10)
            input_method.return_value.commit.assert_called_once()
        submit.assert_called_once_with('你好')

    def test_closing_editor_cancels_pending_input_method_send(self):
        editor = self.overlay.input_box
        submit = editor._on_submit = Mock()
        self.app.sendEvent(editor, QInputMethodEvent('nihao', []))
        def commit():
            event = QInputMethodEvent()
            event.setCommitString('你好')
            self.app.sendEvent(editor, event)
        with patch('zhilu_sample.panel.inputbox.QApplication.inputMethod') as input_method:
            input_method.return_value.commit.side_effect = commit
            editor.submit_from_button()
            editor.close()
            self.app.processEvents()
        submit.assert_not_called()
        self.assertEqual(editor.toPlainText(), '你好')

    def test_microphone_button_uses_voice_action_without_sending_draft(self):
        panel = self.overlay.content
        panel.resize(self.overlay.PANEL_W_PX, self.overlay.PANEL_H_PX)
        panel.set_opacity(1)
        panel.set_task_controls(self.overlay._task_control_state())
        panel.show()
        self.app.processEvents()
        with patch.object(self.overlay, '_toggle_voice') as voice, \
             patch.object(self.overlay.input_box, 'submit_from_button') as submit:
            QTest.mouseClick(panel.composer_buttons['voice'], Qt.MouseButton.LeftButton)
            QTest.qWait(10)
            voice.assert_called_once()
            submit.assert_not_called()

    def test_pin_and_panel_hit_at_125_percent_scale(self):
        self.overlay._dpr = 1.25
        pin = task_control_rect('pin').center()
        logical = self.point(pin.x(), pin.y())
        physical = QPoint(round(logical.x() * 1.25), round(logical.y() * 1.25))
        self.assertEqual(self.click(physical), (True, True))
        self.assertTrue(self.overlay._panel_pinned)
        self.assertEqual(self.overlay._ball_v_to, 1.0)
        self.assertTrue(self.overlay.content.panel_pinned)

    def test_right_click_inside_is_consumed_and_outside_collapses(self):
        point = self.point(180, 188)
        self.assertTrue(self.event(mousehook.WM_RBUTTONDOWN, point))
        self.assertTrue(self.event(mousehook.WM_RBUTTONUP, point))
        self.assertEqual(self.overlay._ball_v_to, 1.0)
        self.assertFalse(self.event(mousehook.WM_RBUTTONDOWN, self.point(-30, 180)))
        self.assertEqual(self.overlay._ball_v_to, 0.0)

    def test_middle_and_extra_buttons_do_not_pass_through_panel(self):
        for down, up in ((mousehook.WM_MBUTTONDOWN, mousehook.WM_MBUTTONUP),
                         (mousehook.WM_XBUTTONDOWN, mousehook.WM_XBUTTONUP)):
            point = self.point(180, 188)
            self.assertTrue(self.event(down, point))
            self.assertTrue(self.event(up, point))
            self.assertIsNone(self.overlay._hook_grab)
            self.assertEqual(self.overlay._ball_v_to, 1.0)


if __name__ == '__main__':
    unittest.main()
