"""隐藏覆盖层的组合验证；替换截图和模型，不显示真实窗口、不安装钩子。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from contextlib import ExitStack
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QObject, QPoint, pyqtSignal
from PyQt6.QtWidgets import QApplication
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.panel.content import task_control_rect
from zhilu_sample.win32 import mousehook


class OfflineWorker(QObject):
    captured = pyqtSignal()
    ok = pyqtSignal(dict)
    fail = pyqtSignal(str)
    finished = pyqtSignal()
    created = []

    def __init__(self, goal, parent=None, **options):
        super().__init__(parent)
        self.goal, self.options = goal, options
        self.start = Mock()
        self.cancel = Mock()
        self.mark_blanked = Mock()
        self.created.append(self)


class ProductFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or QApplication([])

    def test_send_explain_return_and_end_through_actual_overlay(self):
        OfflineWorker.created = []
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: default
        with ExitStack() as stack:
            install = stack.enter_context(patch.object(mousehook, 'install', side_effect=AssertionError('禁止全局钩子')))
            stack.enter_context(patch.object(mousehook, 'uninstall', side_effect=AssertionError('禁止全局钩子')))
            stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
            stack.enter_context(patch.object(GlassOverlay, '_confirm_cloud_use', return_value=True))
            stack.enter_context(patch('zhilu_sample.overlay._load_pipeline', return_value=SimpleNamespace(GroundingWorker=OfflineWorker)))
            overlay = GlassOverlay(windowed=True)
            stack.callback(overlay.close)
            self.assertFalse(overlay.isVisible())
            self.assertFalse(overlay.input_box.isVisible())
            install.assert_not_called()
            self.assertIsNone(overlay._worker)
            # 仅替代系统、渲染边界，保留真实控件、信号、提交及任务状态。
            stack.enter_context(patch.object(GlassOverlay, 'isVisible', return_value=True))
            for method in ('_blank_for_shot','_snap_anim','_remember_target_window','guide_begin','guide_end','_set_arrow'):
                stack.enter_context(patch.object(overlay, method))
            overlay._ball_c = QPoint(400, 300)
            overlay._ball_v = overlay._frost = 1.0
            overlay._coord_checked = True
            overlay.input_box.setPlainText('打开记事本')
            x, y, _, panel_height, _ = overlay._ball_shape()
            center = task_control_rect('send',panel_height).center()
            point = overlay.mapToGlobal(QPoint(round(x + center.x()), round(y + center.y())))
            # 调用路由函数模拟一对事件，不向操作系统注入输入。
            self.assertTrue(overlay._on_hook_event(mousehook.WM_LBUTTONDOWN, point.x(), point.y()))
            self.assertTrue(overlay._on_hook_event(mousehook.WM_LBUTTONUP, point.x(), point.y()))
            self.app.processEvents()
            first = OfflineWorker.created[-1]
            self.assertEqual(first.goal, '打开记事本')
            self.assertEqual(overlay.input_box.toPlainText(), '')
            first.captured.emit()
            with patch('zhilu_sample.window_target.snapshot_valid',return_value=True):
                first.ok.emit({'found':True,'has_box':True,'rect_logical':[100,100,30,30],
                               'rect_phys':[100,100,30,30],
                               'say':'点击开始按钮','current_action':'点击开始','confidence':.95,
                               'window_snapshot':{'hwnd':10,'pid':20,'rect':[0,0,600,500]},
                               'steps':['点开始','搜索记事本'],'task_relation':'new'})
            first.finished.emit()
            self.assertEqual(overlay._follow_mode,'off')
            overlay.guide_begin.assert_not_called()
            self.assertIsNone(getattr(overlay,'_inline_guide',None))
            self.assertNotIn('follow', overlay._task_actions_state())
            self.assertTrue(overlay.content.follow_button.isEnabled())
            plan=overlay._page_plan
            target = SimpleNamespace(hwnd=10, pid=20, root_hwnd=10)
            overlay._target_window = target
            with patch('zhilu_sample.window_target.follow_context_valid',return_value=True):
                overlay._task_feedback('locate')
            locate = OfflineWorker.created[-1]
            self.assertIsNot(locate, first)
            overlay.guide_begin.assert_not_called()
            with patch('zhilu_sample.window_target.snapshot_valid',return_value=True), \
                 patch('zhilu_sample.window_target.task_window_at',return_value=True):
                locate.ok.emit(dict(overlay._display_reply, step_target=[1, 0]))
            locate.finished.emit()
            overlay.guide_begin.assert_called_once()
            self.assertTrue(overlay._step_mode.active)
            overlay._inline_guide.mode_button.click()
            plan=overlay._page_plan
            button = overlay.content.follow_button
            for expected in ('auto', 'off', 'auto'):
                button.click()
                self.app.processEvents()
                self.assertEqual(overlay._follow_mode, expected)
                self.assertEqual(button.isChecked(), expected == 'auto')
                self.assertIsNone(overlay._worker)
            self.assertEqual(overlay._follow_mode,'auto')
            self.assertIs(overlay._page_plan,plan)
            self.assertIsNone(overlay._worker)
            overlay._task_control_action('steps')
            self.assertEqual(overlay.content._st['plan_rows'], {(1, 0): '点开始', (2, 0): '搜索记事本'})
            overlay._target_window = SimpleNamespace(hwnd=11, pid=20, root_hwnd=11)
            overlay._ai_thread.extend(('ai', f'旧问题的解释 {i}', None) for i in range(40))
            overlay._input_submit('这个开始图标是什么意思')
            second = OfflineWorker.created[-1]
            bar = overlay.content.reader.verticalScrollBar()
            self.assertEqual(overlay._panel_tab, 'chat')
            self.assertGreater(bar.maximum(), 0)
            self.assertEqual(bar.value(), bar.maximum())
            self.assertIn('这个开始图标是什么意思', overlay.content.reader.toPlainText())
            with patch('zhilu_sample.window_target.snapshot_valid', return_value=True):
                second.ok.emit({'found':False,'has_box':False,'say':'这是 Windows 开始菜单入口。',
                                'steps':[],'task_relation':'aside',
                                'window_snapshot':{'hwnd':11,'pid':20,'root_hwnd':11,'rect':[0,0,600,500]}})
            second.finished.emit()
            self.assertEqual(overlay._task_goal, '打开记事本')
            self.assertIn('这是 Windows 开始菜单入口。',overlay._ai_thread[-1][1])
            self.assertFalse(overlay._inline_guide.isVisible())
            overlay._task_control_action('steps')
            self.assertEqual(overlay.content._st['plan_rows'][(1, 0)], '点开始')
            with patch('zhilu_sample.window_target.follow_context_valid', return_value=True):
                overlay._task_control_action('return')
                self.assertIs(OfflineWorker.created[-1], second)
                self.assertEqual(overlay._follow_window_snapshot['hwnd'], 10)
                overlay._target_window = target
                overlay._task_feedback('refresh')
            third = OfflineWorker.created[-1]
            self.assertIn('原始任务：打开记事本', third.options['task_note'])
            self.assertEqual(overlay._follow_window_snapshot['hwnd'], 10)
            before = list(overlay._ai_thread)
            overlay._task_control_action('end')
            third.cancel.assert_called_once()
            third.ok.emit({'say':'迟到的旧结果','found':False})
            third.finished.emit()
            self.assertEqual(overlay._ai_thread, before)
            self.assertEqual(overlay._task_goal, '')
            self.assertFalse(overlay._inline_guide.isVisible())
            self.assertEqual(overlay._task_control_state()['status'], '未观察')
            install.assert_not_called()


if __name__ == '__main__': unittest.main()
