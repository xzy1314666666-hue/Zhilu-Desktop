"""主面板真实控件事件检查；离屏、不注入系统输入、不获取屏幕。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import subprocess
import sys
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import Qt, QPoint, QRect, QSize, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget
from zhilu_sample.panel.content import CHAT_OPERATION, PanelContent, task_control_rect


class NativePanelTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.owner = QWidget()
        self.panel = PanelContent(self.owner)
        self.addCleanup(self.owner.close)
        self.addCleanup(self.panel.close)
        self.panel.resize(380, 520)

    def test_windows_can_create_the_panel_and_guide_native_windows(self):
        # 访问冲突会终止整个进程，因此在独立进程中验证真实 Windows 窗口回调。
        script = """
from PyQt6.QtWidgets import QApplication
from zhilu_sample.panel.content import PanelContent
from zhilu_sample.inline_guide import InlineGuide
from zhilu_sample.materials import RegionPicker

app = QApplication([])
for widget in (PanelContent(), InlineGuide(), RegionPicker(app.primaryScreen())):
    assert widget.winId()
    assert not widget.isVisible()
    app.processEvents()
"""
        result = subprocess.run(
            [sys.executable, '-X', 'faulthandler', '-c', script],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, 'QT_QPA_PLATFORM': 'windows'},
            capture_output=True, text=True, errors='replace', timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_screenshot_picker_left_click_keeps_the_entire_main_screen_as_draft(self):
        from zhilu_sample.materials import RegionPicker
        screen = Mock()
        screen.geometry.return_value = QRect(0, 0, 380, 280)
        screen.grabWindow.return_value = QPixmap(760, 560)
        picker = RegionPicker(screen)
        self.addCleanup(picker.close)
        picker.show()
        QTest.mouseClick(picker, Qt.MouseButton.LeftButton, pos=QPoint(90, 80))
        self.assertEqual(picker.result(), picker.DialogCode.Accepted)
        screen.grabWindow.assert_not_called()
        self.assertEqual(picker.capture(screen).size(), QSize(760, 560))

    def test_screenshot_picker_right_drag_crops_in_physical_pixels(self):
        from zhilu_sample.materials import RegionPicker
        screen = Mock()
        screen.geometry.return_value = QRect(0, 0, 380, 280)
        image = QPixmap(760, 560)
        image.setDevicePixelRatio(2)
        screen.grabWindow.return_value = image
        picker = RegionPicker(screen)
        self.addCleanup(picker.close)
        picker.show()
        QTest.mouseClick(picker, Qt.MouseButton.RightButton, pos=QPoint(90, 80))
        self.assertTrue(picker.isVisible())
        QTest.mousePress(picker, Qt.MouseButton.RightButton, pos=QPoint(150, 160))
        QTest.mouseMove(picker, QPoint(110, 120))
        QTest.mouseRelease(picker, Qt.MouseButton.RightButton, pos=QPoint(110, 120))
        self.assertEqual(picker.result(), picker.DialogCode.Accepted)
        self.assertEqual(picker.region, QRect(110, 120, 40, 40))
        screen.grabWindow.assert_not_called()
        self.assertEqual(picker.capture(screen).size(), QSize(80, 80))

    def test_periodic_topmost_check_does_not_reorder_existing_topmost_windows(self):
        from zhilu_sample.win32 import shell
        with patch.object(shell.user32,'GetWindowLongPtrW',return_value=8), \
             patch.object(shell.user32,'SetWindowPos') as place:
            shell.reassert_topmost(123,only_if_needed=True)
            place.assert_not_called()
            shell.reassert_topmost(123)
            place.assert_called_once()

    def test_periodic_topmost_check_restores_lost_topmost_style(self):
        from zhilu_sample.win32 import shell
        with patch.object(shell.user32,'GetWindowLongPtrW',return_value=0), \
             patch.object(shell.user32,'SetWindowPos') as place:
            shell.reassert_topmost(123,only_if_needed=True)
            place.assert_called_once()

    def test_real_top_level_panel_and_selectable_plain_text(self):
        self.assertTrue(self.panel.isWindow())
        self.assertIsNone(self.panel.parentWidget())
        self.assertFalse(self.panel.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.panel.set_state('chat', chat=[('user', '如何选择？', {}),
                                          ('ai', '先打开列表\n再选择 <目标> & 确认', {})])
        self.panel.reader.selectAll()
        selected = self.panel.reader.textCursor().selectedText()
        self.assertIn('如何选择？', selected)
        self.assertIn('<目标> & 确认', selected)
        menu = self.panel.reader.createStandardContextMenu()
        self.addCleanup(menu.close)
        self.assertTrue(any('Ctrl+C' in a.text() and a.isEnabled() for a in menu.actions()))

    def test_pending_question_and_answer_preserve_readable_selection(self):
        chat = [('ai', '保留选中文字', {})]
        self.panel.set_state('chat', chat=chat)
        self.panel.reader.selectAll()
        chat.append(('user', '新问题', None))
        self.panel.set_state('chat', chat=chat, pending=True)
        self.assertFalse(self.panel.reader.isHidden())
        self.assertIn('新问题', self.panel.reader.toPlainText())
        self.assertTrue(self.panel._timer.isActive())
        self.panel.set_state('chat', chat=chat + [('ai', '新回答', None)])
        self.assertIn('保留选中文字', self.panel.reader.textCursor().selectedText())
        self.assertFalse(self.panel._timer.isActive())

    def test_copy_all_includes_question_answer_and_original_line_breaks(self):
        self.panel.set_state('chat', chat=[('user', '如何操作？', {}),
                                         ('ai', '第一行\n第二行 <原文>', {})])
        clipboard = Mock()
        with patch('zhilu_sample.panel.content.QApplication.clipboard',return_value=clipboard):
            self.panel.reader.copy_all_text()
        copied = clipboard.setText.call_args.args[0]
        self.assertIn('如何操作？', copied)
        self.assertIn('第一行\n第二行 <原文>', copied)

    def test_operation_rows_use_compact_gray_text_and_keep_step_reply_full_size(self):
        instructions = '接下来这样做：\n1. 打开视图\n2. 勾选时间线\n3. 检查时间线区域'
        self.panel.set_state('chat', chat=[('user', '时间线怎么打开？', None),
                                          ('ai', instructions, None),
                                          ('user', '指出当前操作的位置', CHAT_OPERATION),
                                          ('ai', '已标出这一步的位置。', CHAT_OPERATION)])
        doc = self.panel.reader.document()
        command = doc.find('你：指出当前操作的位置')
        confirmation = doc.find('指路：已标出这一步的位置。')
        normal = doc.find('接下来这样做：')
        for row in (command, confirmation):
            self.assertFalse(row.isNull())
            self.assertEqual(row.charFormat().foreground().color().name(), '#a6adb6')
            self.assertLess(row.charFormat().font().pixelSize(), normal.charFormat().font().pixelSize())
            self.assertLess(row.blockFormat().bottomMargin(), normal.blockFormat().bottomMargin())
        self.assertIn('指路\n' + instructions, doc.toPlainText())

    def test_empty_copy_does_not_clear_existing_clipboard(self):
        with patch('zhilu_sample.panel.content.QApplication.clipboard') as clipboard:
            self.panel.reader.copy_all_text()
        clipboard.assert_not_called()

    def test_native_pin_button_receives_qt_event(self):
        self.owner.mapFromGlobal = lambda p: p
        self.owner._ball_close_hit = lambda p: False
        self.owner._panel_pin_hit = lambda p: True
        self.owner._panel_pinned = False
        QTest.mouseClick(self.panel, Qt.MouseButton.LeftButton, pos=task_control_rect('pin').center().toPoint())
        self.assertTrue(self.owner._panel_pinned)
        self.assertTrue(self.panel.panel_pinned)

    def test_steps_are_selectable_and_content_is_read_only(self):
        self.panel.set_state('steps', steps=[(1, '选择线路', False)])
        self.panel.reader.selectAll()
        self.assertIn('1. 选择线路', self.panel.reader.textCursor().selectedText())
        self.assertTrue(self.panel.reader.isReadOnly())

    def test_conditional_hint_appears_under_its_step_in_selectable_panel(self):
        from zhilu_sample.guidance import step_items
        from zhilu_sample.overlay import _answer_text
        reply = {'say': '打开文件菜单。', 'steps': ['打开菜单', '选择格式', '填写文件名'],
                 'current_step_index': 2,
                 'branches': [{'after_step': 2, 'condition': '列表没有 PNG',
                               'instruction': '先保存原格式，再转换。'},
                              {'after_step': 99, 'condition': '无效', 'instruction': '不显示'}]}
        self.panel.set_state('steps', steps=step_items(reply))
        text = self.panel.reader.toPlainText()
        self.assertLess(text.index('当前建议 · 选择格式'), text.index('列表没有 PNG'))
        self.assertLess(text.index('列表没有 PNG'), text.index('填写文件名'))
        self.assertNotIn('不显示', text)
        self.assertIn('↳ 若列表没有 PNG → 先保存原格式，再转换。', _answer_text(reply))

    def test_input_wheel_chain_scrolls_real_document(self):
        self.panel.set_state('chat', chat=[('ai', '一行文字\n' * 200, {})])
        self.panel.show()
        self.app.processEvents()
        bar = self.panel.reader.verticalScrollBar()
        self.panel.stick_to_bottom()
        before = bar.value()
        self.assertGreater(before, 100)
        self.panel.scroll_by(-100)
        self.assertEqual(bar.value(), before - 100)

    def test_chat_follows_sent_message_and_answer_from_history(self):
        self.panel.show()
        thread = [('ai', '旧消息\n' * 120)]
        self.panel.set_state('chat', chat=thread)
        self.app.processEvents()
        bar = self.panel.reader.verticalScrollBar()
        for extra, pending in (([('user', '新问题')], True), ([('ai', '新回答\n' * 10)], False)):
            bar.setValue(0)
            thread = thread + extra
            self.panel.set_state('chat', chat=thread, pending=pending)
            self.app.processEvents()
            self.assertGreater(bar.maximum(), 100)
            self.assertEqual(bar.value(), bar.maximum())

    def test_native_composer_does_not_repaint_panel_continuously_when_idle(self):
        class CountPanel(PanelContent):
            def paintEvent(self, event):
                self.frames = getattr(self, 'frames', 0) + 1
                super().paintEvent(event)
        panel = CountPanel()
        self.addCleanup(panel.close)
        panel.resize(380, 620)
        panel.set_opacity(1)
        panel.set_task_controls({'scope': 'window', 'scope_enabled': True, 'voice_enabled': True})
        panel.show()
        QTest.qWait(60)
        before = panel.frames
        QTest.qWait(80)
        self.assertLessEqual(panel.frames - before, 2)
        for button in panel.composer_buttons.values():
            button._transition(True)
        QTest.qWait(320)
        before = panel.frames
        QTest.qWait(80)
        self.assertLessEqual(panel.frames - before, 2)

    def test_capture_clear_restores_independent_panel_repeatedly(self):
        from zhilu_sample.overlay import GlassOverlay
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: default
        with patch('zhilu_sample.overlay.QSettings', return_value=settings):
            overlay = GlassOverlay(windowed=True)
        self.addCleanup(overlay.close)
        overlay.resize(1280,720)
        overlay.glass.resize(1280,720)
        overlay._frost = overlay._ball_v = overlay._ball_v_to = 1
        overlay._ball_c = QPoint(400,300)
        overlay._poll = QTimer(overlay)
        with patch.object(overlay, 'isVisible', return_value=True), \
             patch.object(overlay.glass, 'repaint'):
            for _ in range(3):
                overlay._sync_content()
                self.assertTrue(overlay.content.isVisible())
                overlay._blank_for_shot()
                self.assertFalse(overlay.content.isVisible())
                self.assertFalse(overlay._poll.isActive())
                overlay._restore_after_shot()
                # 不等下一拍GL，也不移动鼠标，内容和输入窗口应立即恢复。
                self.assertTrue(overlay.content.isVisible())
                self.assertTrue(overlay.input_box.isVisible())
                self.assertTrue(overlay._poll.isActive())
            overlay._poll.stop()

    def test_cold_start_stays_transparent_until_the_first_valid_composited_frame(self):
        from zhilu_sample.overlay import GlassOverlay
        overlay = GlassOverlay(intro=True)
        self.addCleanup(overlay.close)
        with patch.object(overlay, 'show') as show, patch.object(overlay, 'showFullScreen') as fullscreen, \
             patch.object(overlay, '_install_hook'), patch('zhilu_sample.overlay.set_click_through'):
            show.side_effect = lambda: self.assertEqual(overlay.windowOpacity(), 0.0)
            overlay.start()
            fullscreen.assert_not_called()
            show.assert_called_once()
        self.addCleanup(overlay._poll.stop)
        self.addCleanup(overlay._top.stop)
        self.addCleanup(overlay._watch.stop)
        self.assertEqual(overlay.windowOpacity(), 0.0)
        with patch.object(overlay, 'isVisible', return_value=True), \
                patch.object(overlay, 'windowHandle') as window, patch.object(overlay, '_play_intro') as intro:
            window.return_value.format.return_value.hasAlpha.return_value = False
            overlay.glass._frame_has_alpha = True
            overlay.glass.frameSwapped.emit()
            self.assertEqual(overlay.windowOpacity(), 0.0)
            window.return_value.format.return_value.hasAlpha.return_value = True
            overlay.glass._frame_has_alpha = False
            overlay.glass.frameSwapped.emit()
            self.assertEqual(overlay.windowOpacity(), 0.0)
            overlay.glass._frame_has_alpha = True
            overlay.glass.frameSwapped.emit()
            self.assertEqual(overlay.windowOpacity(), 1.0)
            ball = QPoint(360, 280)
            overlay._ball_c = ball
            overlay.glass.aboutToResize.emit()
            overlay.glass.frameSwapped.emit()
            self.assertEqual(overlay.windowOpacity(), 0.0)
            overlay.glass._frame_has_alpha = True
            overlay.glass.frameSwapped.emit()
            self.assertEqual(overlay.windowOpacity(), 1.0)
            self.assertEqual(overlay._ball_c, ball)
            intro.assert_called_once()


if __name__ == '__main__':
    main()
