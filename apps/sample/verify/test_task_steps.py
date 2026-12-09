"""步骤页只展示真实建议，不推定完成；不启动产品、不读取桌面。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtWidgets import QApplication
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.guidance import step_items
from zhilu_sample.panel.content import task_control_at, task_control_rect


class TaskStepsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_clicking_tabs_changes_only_panel_without_request(self):
        host = SimpleNamespace(content=Mock(), _task_reply={'steps':['打开开始','搜索记事本']})
        for tab in ('steps', 'chat'):
            self.assertEqual(task_control_at(task_control_rect(tab).center()), tab)
            GlassOverlay._task_control_action(host, tab)
            self.assertEqual(host._panel_tab, tab)
        self.assertEqual(host.content.set_state.call_args.args, ('empty',))

    def test_steps_use_actual_plan_and_never_infer_completion(self):
        host = SimpleNamespace(content=Mock(), _panel_tab='steps',
                               _task_reply={'steps':['打开开始','搜索记事本']})
        GlassOverlay._refresh_panel_body(host)
        host.content.set_state.assert_called_once_with('steps', steps=[(1,'打开开始',False),(2,'搜索记事本',False)])
        self.assertEqual(step_items(None), [])

    def test_finished_request_preserves_steps_tab_and_updates_plan(self):
        host = SimpleNamespace(content=Mock(), _panel_tab='steps', _worker=object(),
                               _task_reply={'steps':['点击新入口']}, _sync_inline_actions=Mock())
        GlassOverlay._on_pipeline_finished(host)
        self.assertEqual(host.content.set_state.call_args.kwargs['steps'], [(1,'点击新入口',False)])
        self.assertEqual(host._panel_tab, 'steps')

    def test_empty_steps_are_explicit_and_stopping_does_not_keep_loading(self):
        host = SimpleNamespace(content=Mock(), _panel_tab='steps', _task_reply=None)
        GlassOverlay._refresh_panel_body(host)
        host.content.set_state.assert_called_with('steps', steps=[])
        host._panel_tab='chat'
        host._worker=object()
        host._task_stopping=True
        GlassOverlay._refresh_panel_body(host)
        self.assertEqual(host.content.set_state.call_args.args, ('empty',))


if __name__ == '__main__': unittest.main()
