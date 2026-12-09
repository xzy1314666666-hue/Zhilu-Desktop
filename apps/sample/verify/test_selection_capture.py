"""选区采集与解释接线的离线检查；不截图、不联网、不安装鼠标钩子。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication
from zhilu_sample import pipeline as P
from zhilu_sample.overlay import GlassOverlay


class SelectionHost:
    MIN_SEL_PX = 8
    _worker = None
    _capture_scope = 'window'
    _capture_selection = None
    _dpr = 1.25
    _finish_sel = GlassOverlay._finish_sel
    _freeze_selection = GlassOverlay._freeze_selection
    def __init__(self):
        self._sel_rect = (20, 30, 200, 100)
        self._drag = QPoint(20, 30)
        self.calls = []
    def mapToGlobal(self, point): return point + QPoint(160, 120)
    def _norm_rect(self, start, end): return (20, 30, 200, 100)
    def end_select(self): self._sel_rect = None
    def guide_element(self, rect): return {'rect': rect}
    def guide_begin(self, elem, steps_total=None): self.calls.append(elem)
    def _sync_task_controls(self): pass


class SelectionCaptureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or QApplication([])

    def test_window_local_selection_maps_to_physical_screen(self):
        host = SelectionHost()
        host._finish_sel(QPoint(220, 130))
        self.assertEqual(host._capture_selection, (225, 187, 250, 126))
        self.assertEqual(host._capture_scope, 'selection')

    def test_tiny_selection_does_not_replace_existing_capture_scope(self):
        host = SelectionHost()
        host._sel_rect = (20, 30, 2, 2)
        host._finish_sel(QPoint(22, 32))
        self.assertEqual(host._capture_scope, 'window')
        self.assertIsNone(host._capture_selection)

    def test_worker_freezes_rectangle_instead_of_sharing_mutable_list(self):
        rect = [100, 200, 300, 150]
        worker = P.GroundingWorker('解释选区', capture_scope='selection', selection_rect=rect)
        rect[0] = 900
        self.assertEqual(worker.selection_rect, (100, 200, 300, 150))

    def test_capture_is_exact_selection_not_screen_or_window(self):
        worker = P.GroundingWorker('解释选区', capture_scope='selection', selection_rect=(100, 200, 300, 150))
        mon = SimpleNamespace(bounds=P._coords.Rect(0, 0, 1920, 1080), is_primary=True)
        with patch.object(P._coords, 'ensure_dpi_awareness'), patch.object(P._coords, 'enumerate_monitors', return_value=[mon]), patch.object(P._capture, 'capture_region', return_value='selected') as capture, patch.object(P._capture, 'capture_primary') as full:
            self.assertEqual(worker._capture_for_request(), 'selected')
            self.assertEqual(capture.call_args.args[0], P._coords.Rect(100, 200, 300, 150))
            full.assert_not_called()

    def test_missing_invalid_or_offscreen_selection_never_expands_scope(self):
        for rect in (None, (100, 100, 0, 40), (-10, 100, 300, 150),
                     (100, 100, float('nan'), 40), (100, 100, 3000, 150)):
            worker = P.GroundingWorker('解释选区', capture_scope='selection', selection_rect=rect)
            mon = SimpleNamespace(bounds=P._coords.Rect(0, 0, 1920, 1080), is_primary=True)
            with self.subTest(rect=rect), patch.object(P._coords, 'ensure_dpi_awareness'), patch.object(P._coords, 'enumerate_monitors', return_value=[mon]), patch.object(P._capture, 'capture_region') as capture, patch.object(P._capture, 'capture_primary') as full, patch.object(worker, '_ask') as ask:
                worker.run()
                capture.assert_not_called(); full.assert_not_called(); ask.assert_not_called()

    def test_payload_records_user_region_separately_from_model_box(self):
        from PIL import Image
        worker = P.GroundingWorker('解释内容', capture_scope='selection', selection_rect=(200, 100, 800, 600))
        shot = P._capture.CaptureResult(Image.new('RGB', (800, 600), 'white'), 'primary', (200, 100), 1.25, 0)
        parsed = P._schemas.GroundingResponse(found=False, say='这是字幕设置区域。')
        mon = P._coords.MonitorInfo('primary', P._coords.Rect(0, 0, 1920, 1080), P._coords.Rect(0, 0, 1920, 1040), 120, True)
        with patch.object(worker, '_primary', return_value=mon):
            data = worker._shape(shot, parsed, SimpleNamespace(latency_ms=1, attempts=1), shot.size)
        self.assertEqual(data['selection_rect_logical'], [160, 80, 640, 480])
        self.assertFalse(data['has_box'])
        self.assertIsNone(data['bbox_norm'])

    def test_new_selection_discards_previous_region_without_capturing(self):
        host = SimpleNamespace(_worker=None, _capture_selection=(10, 10, 200, 100),
                               _clear_inline_answer=Mock(), _clear_arrow=Mock(),
                               glass=SimpleNamespace(sel=None))
        with patch('zhilu_sample.overlay.mousehook.set_cross_cursor'), patch.object(P._capture, 'capture_region') as capture:
            GlassOverlay.begin_select(host)
        self.assertIsNone(host._capture_selection)
        self.assertTrue(host._selecting)
        capture.assert_not_called()

    def test_model_is_told_image_is_user_selection_and_can_explain_content(self):
        from PIL import Image
        worker = P.GroundingWorker('这是什么意思', capture_scope='selection',
                                  selection_rect=(100, 100, 300, 150))
        shot = P._capture.CaptureResult(Image.new('RGB', (300, 150), 'white'),
                                       'primary', (100, 100), 1, 0)
        client = Mock()
        client.complete.return_value = SimpleNamespace(text='offline answer')
        parsed = P._schemas.GroundingResponse(found=False, say='这是选区内容的解释。')
        with patch.object(P._llm, 'ModelClient', return_value=client), patch.object(worker, '_parse_or_problem', return_value=(parsed, None, False)), patch.object(worker, '_shape', return_value={}):
            worker._ask(shot)
        prompt = client.complete.call_args.args[0]
        self.assertIn('用户主动框选', prompt)
        self.assertIn('解释内容', prompt)
        self.assertIn('不是整屏', prompt)

    def test_continue_during_selection_cannot_capture_previous_screen_scope(self):
        host = SimpleNamespace(_selecting=True, _task_paused=True, _ai_goal='解释这里',
                               _worker=None, _resume_pending=False,
                               _capture_scope='screen', _input_submit=Mock(),
                               isVisible=lambda: True)
        GlassOverlay.toggle_pause(host)
        self.assertTrue(host._task_paused)
        host._input_submit.assert_not_called()

    def test_submit_during_selection_does_not_start_request(self):
        host = SimpleNamespace(_selecting=True, _closing=False,
                               input_box=SimpleNamespace(setPlainText=Mock()))
        with patch('zhilu_sample.overlay.QTimer.singleShot') as later:
            GlassOverlay._input_submit(host, '解释这里')
        later.assert_called_once()


if __name__ == '__main__': unittest.main()
