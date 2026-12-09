"""窗口元数据失效检查；假窗口API，不读取真实桌面或操纵前台。"""
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock,patch
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from zhilu_sample.window_target import WindowRef,snapshot_valid,follow_context_valid,task_window_at
from zhilu_sample.overlay import GlassOverlay


SNAPSHOT={'hwnd':10,'pid':20,'rect':[100,100,600,400]}


class WindowValidityTest(unittest.TestCase):
    def api(self,**values):
        defaults=dict(usable=lambda hwnd:True,pid=lambda hwnd:20 if hwnd==10 else 99,
                      foreground=lambda:10,rect=lambda hwnd:(100,100,600,400),
                      owned_by=lambda child, owner: child==12 and owner==10,
                      root_owner=lambda hwnd:10 if hwnd in (10,12) else hwnd)
        defaults.update(values)
        return SimpleNamespace(**defaults)

    def test_same_window_and_product_focus_keep_snapshot_valid(self):
        self.assertTrue(snapshot_valid(SNAPSHOT,api=self.api(),own_pid=99))
        self.assertTrue(snapshot_valid(SNAPSHOT,api=self.api(foreground=lambda:11),own_pid=99))

    def test_step_marker_tracks_only_popups_covering_target(self):
        snapshot = dict(SNAPSHOT, popups=[], marker_rect=[240, 180, 25, 25])
        popup = {'hwnd': 12, 'rect': [240, 207, 110, 28]}
        api = self.api(owned_popups=lambda hwnd: [popup])
        self.assertTrue(snapshot_valid(snapshot, api=api))
        popup['rect'][1] = 188
        self.assertFalse(snapshot_valid(snapshot, api=api))

    def test_step_capture_after_panel_hides_checks_visible_window(self):
        from zhilu_sample.window_target import target_rect
        api = self.api(foreground=lambda: 42, desktop=lambda hwnd: hwnd == 42,
                       top_window_at=lambda x, y: 10)
        ref = WindowRef(10, 20)
        self.assertEqual(target_rect(ref, api=api, step_request=True), tuple(SNAPSHOT['rect']))
        api.top_window_at = lambda x, y: 11
        with self.assertRaises(ValueError):
            target_rect(ref, api=api, step_request=True)

    def test_after_action_allows_changed_bounds_and_same_process_dialog_but_not_other_app(self):
        api=self.api(foreground=lambda:12,pid=lambda hwnd:20,
                     rect=lambda hwnd:(200,100,600,400))
        self.assertTrue(follow_context_valid(SNAPSHOT,api=api,own_pid=99))
        self.assertFalse(follow_context_valid(SNAPSHOT,api=self.api(
            foreground=lambda:12,pid=lambda hwnd:20 if hwnd==10 else 30),own_pid=99))
        self.assertFalse(follow_context_valid(SNAPSHOT,api=self.api(usable=lambda hwnd:False),own_pid=99))
        self.assertTrue(follow_context_valid(SNAPSHOT,api=self.api(
            foreground=lambda:12,pid=lambda hwnd:20,usable=lambda hwnd:hwnd==12),own_pid=99))

    def test_moved_reused_closed_or_other_foreground_rejects_snapshot(self):
        for changes in ({'rect':lambda hwnd:(200,100,600,400)}, {'usable':lambda hwnd:False},
                        {'pid':lambda hwnd:21},{'foreground':lambda:0},
                        {'foreground':lambda:12,'pid':lambda hwnd:20 if hwnd==10 else 30}):
            self.assertFalse(snapshot_valid(SNAPSHOT,api=self.api(**changes),own_pid=99))

    def test_follow_accepts_owned_dialog_and_return_to_root_but_not_sibling_document(self):
        snapshot = dict(SNAPSHOT, root_hwnd=10)
        api = self.api(foreground=lambda:12, pid=lambda hwnd:20)
        self.assertTrue(follow_context_valid(snapshot, api=api, own_pid=99))
        dialog_snapshot = dict(snapshot, hwnd=12)
        self.assertTrue(follow_context_valid(dialog_snapshot, api=self.api(), own_pid=99))
        unrelated = self.api(foreground=lambda:13, pid=lambda hwnd:20)
        self.assertFalse(follow_context_valid(snapshot, api=unrelated, own_pid=99))
        self.assertFalse(follow_context_valid(SNAPSHOT, api=unrelated, own_pid=99))

    def test_operation_checks_actual_window_even_inside_old_task_bounds(self):
        snapshot = dict(SNAPSHOT, root_hwnd=10)
        api = self.api(pid=lambda hwnd: 20 if hwnd in (10, 12, 13) else 30,
                       top_window_at=Mock(side_effect=[11, 13, 12, 0]))
        self.assertFalse(task_window_at(snapshot, 200, 220, api=api))
        self.assertFalse(task_window_at(snapshot, 200, 220, api=api))
        self.assertTrue(task_window_at(snapshot, 900, 220, api=api))
        self.assertFalse(task_window_at(snapshot, 550, 220, api=api))

    def test_operation_requires_the_same_window_for_an_ownerless_menu(self):
        menu = {'hwnd': 13, 'rect': [105, 125, 170, 260]}
        snapshot = dict(SNAPSHOT, root_hwnd=10, menu_layers=[menu])
        api = self.api(pid=lambda hwnd: 20 if hwnd in (10, 13) else 99, top_window_at=Mock(return_value=13),
                       menu_layer=Mock(return_value=menu))
        self.assertTrue(task_window_at(snapshot, 200, 220, api=api))
        api.menu_layer.return_value = dict(menu, rect=[120, 125, 170, 260])
        self.assertFalse(task_window_at(snapshot, 200, 220, api=api))
        api.top_window_at.return_value = 11
        self.assertFalse(task_window_at(snapshot, 200, 220, api=api))

    def test_owner_change_invalidates_coordinates_even_if_bounds_unchanged(self):
        snapshot = dict(SNAPSHOT, root_hwnd=10)
        api = self.api(root_owner=lambda hwnd:13)
        self.assertFalse(snapshot_valid(snapshot, api=api, own_pid=99))

    def test_tracker_preserves_root_binding_and_does_not_rebind_to_other_document(self):
        for target, expected in ((WindowRef(12,20,10),12), (WindowRef(13,20,13),10)):
            host = SimpleNamespace(_capture_scope='window', _answer_window_snapshot=None,
                                   _follow_window_snapshot=dict(SNAPSHOT, root_hwnd=10))
            with patch('zhilu_sample.window_target.foreground_target', return_value=target), \
                 patch('zhilu_sample.window_target.target_rect',return_value=(100,100,600,400)):
                GlassOverlay._remember_target_window(host)
            self.assertEqual(host._follow_window_snapshot['hwnd'],expected)
            self.assertEqual(host._follow_window_snapshot['root_hwnd'],10)

    def test_late_model_answer_for_changed_window_never_draws(self):
        worker=object()
        host=SimpleNamespace(_worker=worker,_request_epoch=2,_task_paused=False,_closing=False,
                             _on_pipeline_ok=Mock(),_on_pipeline_fail=Mock(),
                             _restore_after_shot=Mock(),_sync_task_controls=Mock())
        with patch('zhilu_sample.window_target.snapshot_valid',return_value=False):
            GlassOverlay._deliver_request(host,worker,2,'ok',{'window_snapshot':SNAPSHOT})
        host._on_pipeline_ok.assert_not_called()
        host._on_pipeline_fail.assert_called_once()
        self.assertTrue(host._guidance_stale)

    def test_metadata_change_retracts_guide_without_capture_or_request(self):
        host=SimpleNamespace(_capture_scope='window',_answer_window_snapshot=SNAPSHOT,
                             _guide=object(),_task_goal='原任务',_clear_inline_answer=Mock(),
                             _clear_arrow=Mock(),guide_end=Mock(),_sync_task_controls=Mock())
        with patch('zhilu_sample.window_target.foreground_target',return_value=WindowRef(11,30)), \
             patch('zhilu_sample.window_target.snapshot_valid',return_value=False):
            GlassOverlay._remember_target_window(host)
        host._clear_inline_answer.assert_called_once()
        host._clear_arrow.assert_called_once()
        self.assertIsNone(host._answer_window_snapshot)
        self.assertTrue(host._guidance_stale)
        self.assertEqual(host._task_goal,'原任务')

    def test_verified_follow_completion_survives_menu_closing_as_past_evidence(self):
        worker = SimpleNamespace(follow_request=True, observation_goal='查看格式',
                                 observed_frame=SimpleNamespace(snapshot=SNAPSHOT))
        host = SimpleNamespace(_worker=worker, _request_epoch=7, _task_goal='查看格式',
                               _task_paused=False, _closing=False, _on_pipeline_ok=Mock(),
                               _restore_after_shot=Mock(), _sync_task_controls=Mock(),
                               _clear_arrow=Mock(), guide_end=Mock(), _show_unlocated_answer=Mock())
        reply = dict(window_snapshot=SNAPSHOT, automatic_follow=True, task_complete=True,
                     completion_evidence='格式菜单中可见 PNG 图片。', say='保持菜单展开。',
                     current_action='', steps=[])
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=False), \
             patch.object(GlassOverlay, '_remember_observation'):
            GlassOverlay._deliver_request(host, worker, 7, 'ok', reply)
        applied = host._on_pipeline_ok.call_args.args[0]
        self.assertIn('刚才', applied['say'])
        self.assertIn(reply['completion_evidence'], applied['say'])
        self.assertNotIn('保持菜单展开', applied['say'])
        self.assertIsNone(applied['window_snapshot'])
        self.assertFalse(applied['current_action'])
        self.assertFalse(getattr(host, '_metadata_stale_request', None))
        self.assertEqual(applied['task_window_snapshot'], SNAPSHOT)
        GlassOverlay._apply_task_reply(host, applied)
        self.assertEqual(host._follow_window_snapshot, SNAPSHOT)
        host._on_pipeline_ok.reset_mock()
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=False):
            for bad in (dict(reply, has_box=True), dict(reply, completion_evidence='')):
                GlassOverlay._deliver_request(host, worker, 7, 'ok', bad)
            worker.observation_goal = '另一项任务'
            GlassOverlay._deliver_request(host, worker, 7, 'ok', reply)
        host._on_pipeline_ok.assert_not_called()

    def test_periodic_check_ignores_transient_popups(self):
        host = SimpleNamespace(_capture_scope='window', _answer_window_snapshot=SNAPSHOT,
                               _guide=object(), guide_end=Mock())
        with patch('zhilu_sample.window_target.foreground_target', return_value=WindowRef(10,20)), \
             patch('zhilu_sample.window_target.snapshot_valid', return_value=True) as valid:
            GlassOverlay._remember_target_window(host)
        valid.assert_called_once_with(SNAPSHOT, check_popups=False)
        host.guide_end.assert_not_called()


if __name__=='__main__':unittest.main()
