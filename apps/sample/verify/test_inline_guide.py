"""目标旁说明框的离线验证；不截图、不联网、不启动产品或安装全局钩子。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from ctypes import addressof, wintypes
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QPoint, QRect, QSize, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import QApplication
from zhilu_sample.inline_guide import InlineGuide, place_card
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.win32 import mousehook


class CardPlacementTest(unittest.TestCase):
    def test_finds_a_clear_slot_when_default_positions_cover_the_drop_target(self):
        monitor = QRect(0, 0, 800, 800)
        source = QRect(52, 76, 65, 47)
        destination = QRect(212, 122, 107, 116)
        card = place_card(source, QSize(369, 134), monitor, (destination,))
        self.assertTrue(monitor.contains(card))
        self.assertFalse(card.intersects(source))
        self.assertFalse(card.intersects(destination))


class Host:
    """只替代覆盖层外围，不启动覆盖层、GL、钩子或后台管线。"""
    _clear_inline_answer = GlassOverlay._clear_inline_answer
    _show_inline_answer = GlassOverlay._show_inline_answer
    _dismiss_inline_guide = GlassOverlay._dismiss_inline_guide
    _task_actions_state = GlassOverlay._task_actions_state
    _sync_inline_actions = GlassOverlay._sync_inline_actions
    def _show_unlocated_answer(self, text, label='当前说明'):
        GlassOverlay._show_unlocated_answer(self, text, label)
    def _ball_shape(self): return (600, 400, 48, 48, 24)
    _inline_guide = None
    _shot_saved = None
    _anim_dir = 0
    _hook_grab = None
    _coord_checked = True
    _dpr = 1
    def __init__(self):
        self.answers = []
    def isVisible(self): return True
    def mapToGlobal(self, point): return point
    def mapFromGlobal(self, point): return point
    def _push_ai_reply(self, answer, **kwargs): self.answers.append(answer)
    def _logical_rect_to_local(self, rect): return rect
    def _set_arrow(self, rect): pass
    def _clear_arrow(self): pass
    def guide_element(self, rect): return {'rect': rect}
    def guide_begin(self, elem, steps_total=None): pass
    def guide_end(self, reason): self._clear_inline_answer()


class InlineGuideTest(unittest.TestCase):
    def test_native_button_click_does_not_activate_the_card(self):
        card = InlineGuide(on_feedback=lambda _: True)
        self.addCleanup(card.close)
        card.set_answer('另存为', '点击文件菜单中的另存为。', QRect(20, 20, 120, 90), QRect(0, 0, 800, 600))
        card.set_actions({'locate': True})
        card.show()
        button = card.action_buttons['locate']
        message = wintypes.MSG()
        message.message = 0x0021
        with patch('zhilu_sample.inline_guide.QCursor.pos', return_value=button.mapToGlobal(button.rect().center())):
            self.assertEqual(card.nativeEvent(b'windows_generic_MSG', addressof(message)), (True, 3))

    def test_feedback_row_sends_text_and_keeps_draft_when_busy_or_rejected(self):
        callback = Mock(return_value=True)
        tip = InlineGuide(on_feedback=callback)
        self.addCleanup(tip.close)
        tip.set_answer('保存类型', '请选择格式', QRect(100, 100, 50, 30), QRect(0, 0, 1280, 720))
        tip.show()
        self.app.processEvents()
        self.assertFalse(tip.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        tip.feedback_input.setText('这里只有 All Files')
        QTest.mouseClick(tip.feedback_send, Qt.MouseButton.LeftButton)
        callback.assert_called_once_with('这里只有 All Files')
        self.assertEqual(tip.feedback_input.text(), '')
        tip.feedback_input.setText('仍然没有')
        tip.set_feedback_enabled(False)
        QTest.keyClick(tip.feedback_input, Qt.Key.Key_Return)
        callback.assert_called_once()
        self.assertEqual(tip.feedback_input.text(), '仍然没有')

        callback.return_value = False
        tip.set_feedback_enabled(True)
        QTest.mouseClick(tip.feedback_send, Qt.MouseButton.LeftButton)
        self.assertEqual(tip.feedback_input.text(), '仍然没有')

    def test_feedback_draft_is_kept_for_same_task_and_cleared_on_switch_or_end(self):
        tip = InlineGuide(on_feedback=Mock(return_value=True))
        self.addCleanup(tip.close)
        tip.bind_feedback_task('任务A')
        tip.feedback_input.setText('A的问题')
        tip.bind_feedback_task('任务A')
        self.assertEqual(tip.feedback_input.text(), 'A的问题')
        tip.bind_feedback_task('任务B')
        self.assertEqual(tip.feedback_input.text(), '')
        tip.feedback_input.setText('B的问题')
        tip.bind_feedback_task(None)
        self.assertEqual(tip.feedback_input.text(), '')


    def test_card_margin_drags_but_text_and_read_button_keep_their_events(self):
        tip = InlineGuide()
        self.addCleanup(tip.close)
        tip.set_answer('选择 PNG', '这段文字可以选择复制。', QRect(100, 100, 50, 30), QRect(0, 0, 1280, 720))
        tip.show()
        self.app.processEvents()
        self.assertGreaterEqual(tip.status.height(), 24)
        origin = QPoint(tip.pos())
        QTest.mousePress(tip, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
        self.assertIsNotNone(tip._drag)
        QTest.mouseMove(tip, QPoint(25, 20))
        QTest.mouseRelease(tip, Qt.MouseButton.LeftButton, pos=QPoint(25, 20))
        self.assertIsNone(tip._drag)
        self.assertNotEqual(tip.pos(), origin)
        origin = QPoint(tip.pos())
        QTest.mousePress(tip.body, Qt.MouseButton.LeftButton, pos=QPoint(3, 5))
        QTest.mouseMove(tip.body, QPoint(70, 5))
        QTest.mouseRelease(tip.body, Qt.MouseButton.LeftButton, pos=QPoint(70, 5))
        self.assertEqual(tip.pos(), origin)
        self.assertIsNone(tip._drag)
        with patch.object(tip._speech, 'toggle') as read:
            QTest.mouseClick(tip.read_button, Qt.MouseButton.LeftButton)
            read.assert_called_once_with(tip._answer)
        self.assertEqual(tip.pos(), origin)

    def test_status_row_can_drag_without_taking_title_selection(self):
        tip = InlineGuide()
        self.addCleanup(tip.close)
        tip.set_answer('选择 PNG', '说明内容', QRect(100, 100, 50, 30), QRect(0, 0, 1280, 720))
        tip.show()
        self.app.processEvents()
        QTest.mousePress(tip.status, Qt.MouseButton.LeftButton, pos=QPoint(12, 6))
        self.assertIsNotNone(tip._drag)
        QTest.mouseRelease(tip.status, Qt.MouseButton.LeftButton, pos=QPoint(12, 6))
        self.assertIsNone(tip._drag)
        self.assertTrue(tip.title.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)

    def test_reading_label_does_not_overlap_title_or_reset_body_scroll(self):
        tip = InlineGuide()
        self.addCleanup(tip.close)
        tip.set_answer('这是一个需要换行展示的较长操作目标标题', '说明文字。' * 240,
                       QRect(100, 100, 50, 30), QRect(0, 0, 1280, 720))
        tip.show()
        self.app.processEvents()
        tip.scroll.verticalScrollBar().setValue(40)
        geometry = tip.read_button.geometry()
        tip._speech_changed(True, '')
        self.app.processEvents()
        self.assertEqual(tip.read_button.geometry(), geometry)
        self.assertEqual(tip.read_button.accessibleName(), '停止朗读')
        self.assertLess(tip.header.geometry().bottom(), tip.title.geometry().top())
        self.assertLess(tip.read_button.geometry().right(), tip.close_button.geometry().left())
        self.assertEqual(tip.close_button.geometry().right(), tip.header.rect().right())
        self.assertEqual(tip.scroll.verticalScrollBar().value(), 40)

    def test_duplicate_title_keeps_full_body_and_prefers_a_short_action_title(self):
        card = InlineGuide()
        self.addCleanup(card.close)
        body = '在菜单中查找并点击“时间线”（若名称不同，则选择“剪辑轨道/轨道”显示项）'
        target, bounds = QRect(100, 100, 50, 30), QRect(0, 0, 1280, 720)
        card.set_answer(body, body, target, bounds)
        self.assertEqual(card.title.text(), '点击「时间线」')
        self.assertEqual(card.body.text(), body)
        card.set_answer('时间线', body, target, bounds, action_title='显示时间线')
        self.assertEqual(card.title.text(), '显示时间线')
        self.assertEqual(card.body.text(), body)
        card.set_answer('点击保存', '点击保存。', target, bounds)
        self.assertEqual(card.title.text(), '操作说明')
        self.assertEqual(card.body.text(), '点击保存。')

    def test_page_actions_keep_full_labels_and_locate_is_third(self):
        card = InlineGuide(on_feedback=Mock())
        self.addCleanup(card.close)
        action_order = ('back', 'next', 'locate', 'refresh', 'missing')
        for screen_width in (1280, 280):
            with self.subTest(screen_width=screen_width):
                bounds = QRect(0, 0, screen_width, 520)
                card.set_answer('显示时间线', '打开视图菜单，勾选时间线。', QRect(50, 100, 30, 20), bounds)
                card.set_actions(dict.fromkeys(reversed(action_order), True))
                card.show()
                self.app.processEvents()
                visible = {key: button for key, button in card.action_buttons.items() if button.isVisible()}
                self.assertEqual(tuple(sorted(visible, key=lambda key: (
                    visible[key].y(), visible[key].x()))), action_order)
                self.assertEqual(visible['locate'].text(), '指出位置')
                for button in visible.values():
                    self.assertGreaterEqual(button.width(), button.sizeHint().width())
                    self.assertTrue(card.actions.rect().contains(button.geometry()))
                self.assertEqual(len({button.y() for button in visible.values()}), 1 if screen_width == 1280 else 2)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # Windows 的 offscreen 插件不枚举系统字体，仅在测试进程加载已有字体。
        if not QFontDatabase.families():
            QFontDatabase.addApplicationFont('C:/Windows/Fonts/msyh.ttc')

    def test_placement_stays_on_screen_without_covering_target(self):
        screen = QRect(0, 0, 1280, 720)
        for target in [QRect(10, 10, 30, 30), QRect(1220, 650, 40, 40),
                       QRect(600, 300, 40, 40), QRect(-1300, 100, 40, 40)]:
            bounds = screen if target.x() >= 0 else QRect(-1920, 0, 1920, 1080)
            card = place_card(target, QSize(330, 230), bounds)
            self.assertTrue(bounds.contains(card))
            self.assertFalse(card.intersects(target))

    def test_long_content_keeps_controls_outside_scroll_area(self):
        card = InlineGuide()
        self.addCleanup(card.close)
        card.set_answer('说明', '<b>按原文显示</b>。' + '这是很长的解释。' * 250,
                        QRect(600, 200, 50, 30), QRect(0, 0, 1280, 720))
        card.show()
        self.app.processEvents()
        self.assertGreater(card.scroll.verticalScrollBar().maximum(), 0)
        self.assertLess(card.close_button.mapTo(card, QPoint()).y(),
                        card.scroll.geometry().top())
        self.assertIn('<b>', card.body.text())

    def test_long_title_wraps_and_action_buttons_remain_visible(self):
        card = InlineGuide()
        self.addCleanup(card.close)
        title = '在导出设置中选择适合分享和继续编辑的文件格式'
        bounds = QRect(0, 0, 300, 600)
        card.set_answer(title, '这是完整的说明。' * 100,
                        QRect(360, 180, 36, 36), bounds)
        card.set_actions({'done': True, 'refresh': True, 'missing': True})
        card.show()
        self.app.processEvents()
        self.assertEqual(card.title.text(), title)
        self.assertGreater(card.title.height(), card.title.fontMetrics().height())
        self.assertTrue(bounds.contains(card.geometry()))
        self.assertLess(card.scroll.geometry().bottom(), card.actions.geometry().top())
        for button in card.action_buttons.values():
            if button.isHidden():
                continue
            self.assertTrue(card.rect().contains(QRect(button.mapTo(card, QPoint()), button.size())))

    def host_with_answer(self):
        host = Host()
        data = {'found': True, 'has_box': True, 'rect_logical': [100, 100, 30, 30],
                'label': '字幕', 'say': '点击这里。然后选择语言。', 'confidence': .95, 'steps': []}
        GlassOverlay._on_pipeline_ok(host, data)
        GlassOverlay._show_requested_location(host)
        self.addCleanup(host._inline_guide.close)
        return host, data

    def test_missing_target_replaces_previous_card_with_visible_explanation(self):
        host, data = self.host_with_answer()
        self.assertTrue(host._inline_guide.isVisible())
        self.assertEqual(host._inline_guide._answer, data['say'])
        GlassOverlay._on_pipeline_ok(host, {'found': False, 'has_box': False, 'say': '当前看不到。'})
        self.assertFalse(host._inline_guide.isVisible())
        self.assertEqual(host.answers[-1], '当前看不到。')

    def test_failed_answer_replaces_previous_card_with_visible_error(self):
        host, _ = self.host_with_answer()
        GlassOverlay._on_pipeline_fail(host, '网络没有接通。')
        self.assertTrue(host._inline_guide.isVisible())
        self.assertEqual(host._inline_guide._answer, '网络没有接通。')
        self.assertIsNone(host._task_reply)

    def test_pure_explanation_shows_full_text_without_inventing_target_or_action(self):
        host = Host()
        host.guide_begin, host._set_arrow = Mock(), Mock()
        data = {'found': False, 'has_box': False, 'say': '这个界面用于设置字体。',
                'steps': [], 'capture_scope': 'window'}
        GlassOverlay._on_pipeline_ok(host, data)
        self.assertIsNone(host._inline_guide)
        self.assertEqual(host.answers[-1], data['say'])
        host.guide_begin.assert_not_called()
        host._set_arrow.assert_not_called()

    def test_user_selection_gets_explanation_without_inventing_model_box(self):
        host = Host()
        data = {'found': False, 'has_box': False, 'capture_scope': 'selection',
                'selection_rect_logical': [100, 120, 220, 160],
                'say': '这里控制字幕的显示方式。第二句是详细解释。'}
        GlassOverlay._on_pipeline_ok(host, data)
        self.assertIsNone(host._inline_guide)
        self.assertEqual(host.answers[-1], data['say'])
        self.assertFalse(data['found'])
        self.assertFalse(data['has_box'])

    def test_capture_clear_hides_card_before_repaint(self):
        host, _ = self.host_with_answer()
        observed = []
        host.glass = SimpleNamespace(shrink=0, sel=None, button=0, mouse_pos=QPoint(),
                                     repaint=lambda: observed.append(host._inline_guide.isVisible()))
        host._poll = SimpleNamespace(stop=lambda: None)
        host.input_box = SimpleNamespace(hasFocus=lambda: False, hide=lambda: None)
        host.content = host.dropsink = SimpleNamespace(hide=lambda: None)
        GlassOverlay._blank_for_shot(host)
        self.assertEqual(observed, [False])

    def test_global_hook_yields_to_card_without_changing_transparency(self):
        host, _ = self.host_with_answer()
        card = host._inline_guide
        self.assertFalse(GlassOverlay._on_hook_event(host, mousehook.WM_LBUTTONDOWN,
                                                    card.x() + 15, card.y() + 15))

    def test_product_records_text_but_never_saves_screenshot(self):
        from zhilu_sample import pipeline
        image = SimpleNamespace(save=Mock())
        worker = pipeline.GroundingWorker('离线问题')
        with TemporaryDirectory() as directory, patch.object(pipeline, 'OUT_DIR', Path(directory)):
            worker._dump({'say': '说明内容'}, SimpleNamespace(image=image))
            image.save.assert_not_called()
            self.assertEqual(len(list(Path(directory).glob('*.json'))), 1)


if __name__ == '__main__':
    unittest.main()
