"""离屏走四种屏幕交互的入口、证据和取消链路。"""
import os
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageDraw
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QImage, QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from zhilu_sample import pipeline, screen_interactions as interaction
from zhilu.capture.screen import CaptureResult
from zhilu_sample.observation import ObservedFrame
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.win32 import mousehook as mouse
from zhilu_sample.window_target import WindowRef


class Host(QWidget):
    _worker = None
    _dpr = 1.0
    _task_goal = '把金额字段拖到汇总区'
    _target_window = WindowRef(10, 20)

    def isVisible(self):
        return True

    def _remember_target_window(self):
        pass

    def collapse_panel(self):
        pass

    def _clear_inline_answer(self):
        pass

    def _confirm_cloud_use(self, kind):
        return True


def evidence(hwnd=10, pid=20, color='#ffffff', changed=False):
    image = Image.new('RGB', (320, 230), color)
    if changed:
        ImageDraw.Draw(image).rectangle((210, 44, 290, 200), fill='#567293')
    snapshot = {'hwnd': hwnd, 'pid': pid, 'rect': [20, 30, 320, 230], 'popups': []}
    return CaptureResult(image, 'primary', (20, 30), 1, 0), snapshot


class ScreenInteractionsTests(unittest.TestCase):
    def test_first_line_prompt_does_not_load_capture_or_model_modules(self):
        program = """
import sys
from PyQt6.QtWidgets import QApplication, QWidget
from zhilu_sample.screen_interactions import ScreenInteractions

class Host(QWidget):
    _worker = None
    _dpr = 1.0

    def _remember_target_window(self):
        pass

    def collapse_panel(self):
        pass

    def _clear_inline_answer(self):
        pass

app = QApplication([])
owner = Host()
owner.show()
flow = ScreenInteractions(owner)
flow.begin('line')
app.processEvents()
assert flow.card.isVisible() and '按住左键' in flow.card.message.text()
assert flow.worker is None
assert not {'PIL.Image', 'httpx', 'zhilu.capture', 'zhilu_sample.pipeline'} & sys.modules.keys()
flow.close()
"""
        run = subprocess.run([sys.executable, '-c', program], cwd=Path(__file__).resolve().parents[1],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.owner = Host()
        self.flow = interaction.ScreenInteractions(self.owner)
        self.addCleanup(self.flow.close)
        target = patch.object(self.flow, 'target', return_value=self.owner._target_window)
        target.start()
        self.addCleanup(target.stop)
        for name in ('snapshot_valid', 'task_window_at', 'capture_contains'):
            patched = patch.object(interaction, name, return_value=True)
            patched.start()
            self.addCleanup(patched.stop)
        key = patch.object(interaction, 'key_down', return_value=False)
        key.start()
        self.addCleanup(key.stop)

    def wait_for(self, condition):
        for _ in range(100):
            if condition():
                return
            QTest.qWait(10)
        self.fail('未收到预期界面状态')

    def test_card_can_move_out_of_the_way_without_jumping_back_on_feedback(self):
        card = self.flow.card
        monitor = QRect(0, 0, 1000, 680)
        application = QRect(450, 0, 550, 680)
        card.present('在原软件里完成复练', monitor, avoid=(application,), replay_check='核对结果')
        self.assertFalse(card.geometry().intersects(application))
        start = card.pos()
        local = QPoint(13, 12)
        global_point = card.message.mapToGlobal(local)
        travel = QPoint(30, 160)
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton

        def send(kind, delta, button, buttons):
            event = QMouseEvent(kind, QPointF(local + delta), QPointF(global_point + delta),
                                button, buttons, Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(card.message, event)

        send(QEvent.Type.MouseButtonPress, QPoint(), left, left)
        send(QEvent.Type.MouseMove, travel, none, left)
        send(QEvent.Type.MouseButtonRelease, travel, left, none)
        self.assertEqual(card.pos(), start + travel)
        card.present('同一个任务的新反馈', monitor, replay_check='核对结果')
        self.assertEqual(card.pos(), start + travel)
        target = QRect(card.geometry().center() - QPoint(15,15), card.geometry().center() + QPoint(15,15))
        card.present('请在这里继续', monitor, target=target.center(), avoid=(target,))
        self.assertFalse(card.geometry().intersects(target))

    def test_expanded_examples_stay_inside_a_short_screen(self):
        card = self.flow.card
        monitor = QRect(0, 0, 850, 420)
        source = QRect(60, 80, 100, 40)
        sample = QImage(270, 116, QImage.Format.Format_RGB32)
        sample.fill(0xff88ccee)
        card.present('把当前素材拖进时间轴，用标出的目标轨道确认落点。' * 4, monitor, target=source,
                     action_help='收起动作', reason='操作说明写了触发以后该观察的位置。' * 6,
                     examples=(('起点', sample), ('目标', sample)))
        self.app.processEvents()
        self.assertTrue(monitor.contains(card.geometry()))
        self.assertGreater(card.detail_scroll.verticalScrollBar().maximum(), 0)
        self.assertTrue(card.action_help.isVisible())

    def gesture(self, start, end):
        self.assertTrue(self.flow.mouse(mouse.WM_LBUTTONDOWN, *start))
        self.assertFalse(self.flow.mouse(mouse.WM_MOUSEMOVE, *end))
        self.assertTrue(self.flow.mouse(mouse.WM_LBUTTONUP, *end))
        self.app.processEvents()

    def test_one_action_rewind_is_passive_and_releases_overlay(self):
        samples = iter((evidence(), evidence(changed=True)))
        with patch.object(self.flow, 'target', return_value=WindowRef(10, 20)), \
                patch.object(self.flow, 'capture', side_effect=lambda _target, callback: callback(next(samples))):
            self.flow.begin('rewind')
            self.assertEqual(self.flow.mode, 'watch')
            self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONDOWN, 70, 75))
            self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONUP, 70, 75))
            self.wait_for(lambda: self.flow.rewind is not None)
        self.flow.card.peek_pressed.emit()
        self.assertEqual(self.flow.drawing.kind, 'rewind')
        self.assertEqual(self.flow.drawing.points[0], QPoint(70, 75))
        self.flow.card.peek_released.emit()
        self.assertFalse(self.flow.drawing.isVisible())
        self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONDOWN, 80, 80))
        self.assertFalse(self.flow.show_rewind())

    def test_line_targets_are_precise_and_cancel_consumes_paired_release(self):
        self.flow.begin('line')
        self.assertTrue(self.flow.mouse(mouse.WM_LBUTTONDOWN, 45, 75))
        self.flow.dismiss()
        with patch.object(self.flow, 'capture') as capture:
            self.assertTrue(self.flow.mouse(mouse.WM_LBUTTONUP, 88, 95))
            self.app.processEvents()
            capture.assert_not_called()
        self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONUP, 88, 95))
        start, end = (45, 75), (240, 140)
        self.flow.begin('line')
        with patch.object(self.flow, 'capture', side_effect=lambda _target, callback, **_: callback(evidence())), \
                patch.object(self.flow, 'ask_relation') as ask:
            self.gesture(start, end)
        images, snapshot, points = ask.call_args.args
        self.assertEqual(snapshot['hwnd'], 10)
        self.assertEqual(points, (QPoint(*start), QPoint(*end)))
        self.assertEqual(len(images), 2)
        self.assertTrue(all(image.size < (320, 230) for image in images))

    def test_line_rejects_window_switch_before_any_capture(self):
        self.flow.begin('line')
        self.assertTrue(self.flow.mouse(mouse.WM_LBUTTONDOWN, 45, 75))
        with patch.object(self.flow, 'target', return_value=WindowRef(31, 32)), \
                patch.object(self.flow, 'capture') as capture:
            self.assertTrue(self.flow.mouse(mouse.WM_LBUTTONUP, 210, 110))
            self.app.processEvents()
            capture.assert_not_called()

    def test_failed_line_capture_can_retry_same_points_without_a_model_until_capture_succeeds(self):
        shot, snapshot = evidence()
        target = self.owner._target_window
        api = SimpleNamespace(title=lambda _: '原软件')
        results = iter((pipeline._capture.CaptureFailed('全黑画面'), shot))

        def read(worker):
            item = next(results)
            if isinstance(item, Exception):
                raise item
            worker.window_snapshot = snapshot
            return item

        with patch.object(interaction, 'api_instance', return_value=api), \
             patch.object(interaction, 'target_rect', return_value=snapshot['rect']), \
             patch.object(interaction, 'popup_snapshot', return_value=[]), \
             patch.object(interaction, 'in_target', return_value=True), \
             patch.object(pipeline.WindowEvidenceWorker, '_capture_for_request', autospec=True, side_effect=read) as capture, \
             patch.object(self.flow, 'ask_relation') as ask:
            self.flow.begin('line')
            self.flow.finish_selection(self.flow.generation, target, (28, 60), (140, 65))
            self.wait_for(lambda: self.flow.card.next_step.text() == '重试取图')
            ask.assert_not_called()
            self.flow.card.next_step.click()
            self.wait_for(lambda: ask.call_count == 1)
            self.assertEqual(capture.call_count, 2)
            self.assertEqual(ask.call_args.kwargs['probe'].start, (28, 60))
            self.assertEqual(ask.call_args.kwargs['probe'].end, (140, 65))

    def test_scrolling_after_failed_capture_invalidates_retry(self):
        _, snapshot = evidence()
        target = self.owner._target_window
        with patch.object(interaction, 'api_instance', return_value=SimpleNamespace(title=lambda _: '原软件')), \
             patch.object(interaction, 'target_rect', return_value=snapshot['rect']), \
             patch.object(interaction, 'popup_snapshot', return_value=[]), \
             patch.object(interaction, 'in_target', return_value=True), \
             patch.object(pipeline.WindowEvidenceWorker, '_capture_for_request',
                          side_effect=pipeline._capture.CaptureFailed('全黑画面')) as capture, \
             patch.object(self.flow, 'ask_relation') as ask:
            self.flow.begin('line')
            self.flow.finish_selection(self.flow.generation, target, (28, 60), (140, 65))
            self.wait_for(lambda: self.flow.card.next_step.text() == '重试取图')
            self.flow.mouse(mouse.WM_MOUSEHWHEEL, 60, 80)
            self.flow.tick()
            self.assertIn('画面已变化', self.flow.card.message.text())
            self.assertFalse(self.flow.card.next_step.isVisible())
            capture.assert_called_once()
            ask.assert_not_called()

    def test_task_rewind_reuses_recent_frames_without_new_capture(self):
        before, old = evidence()
        after, new = evidence(changed=True)
        original = ObservedFrame.from_shot(before, old)
        changed = replace(ObservedFrame.from_shot(after, new), captured_at=int(time.time() * 1000))
        self.owner._task_frames = [(original, {'revision': 4}), (changed, {'revision': 5})]
        self.owner._observation_revision = 5
        with patch.object(self.flow, 'capture') as capture:
            self.flow.recall_key()
            self.assertEqual(self.flow.drawing.kind, 'rewind')
            self.assertIsNone(self.flow.drawing.points)
            capture.assert_not_called()

    def test_reference_keeps_original_crop_and_reuses_it_in_a_new_window(self):
        self.flow.begin('pin')
        api = SimpleNamespace(title=lambda hwnd: '报价单')
        with patch.object(interaction, 'api_instance', return_value=api), \
                patch.object(interaction, 'target_rect', return_value=evidence()[1]['rect']), \
                patch.object(interaction, 'popup_snapshot', return_value=[]), \
                patch.object(self.flow, 'capture', side_effect=lambda _target, callback, **_: callback(evidence(color='#dddddd'))):
            self.gesture((35, 55), (160, 105))
        original = self.flow.reference
        self.assertEqual(original.size, (126, 51))
        self.assertTrue(self.flow.reference_card.isVisible())
        receiver = WindowRef(31, 32)
        samples = iter((None, evidence(31, 32), None))

        def read(_target, callback, *, on_error):
            frame = next(samples)
            if frame is None:
                on_error('这次没能读取窗口。')
            else:
                callback(frame)

        with patch.object(self.flow, 'target', return_value=receiver), \
                patch.object(interaction, 'api_instance', return_value=api), \
                patch.object(interaction, 'target_rect', return_value=evidence()[1]['rect']), \
                patch.object(interaction, 'popup_snapshot', return_value=[]), \
                patch.object(self.flow, 'capture', side_effect=read) as capture, \
                patch.object(self.flow, 'ask_relation') as ask:
            source = self.flow.reference_card.mapToGlobal(QPoint(12, self.flow.reference_card.height() - 18))
            self.gesture((source.x(), source.y()), (115, 75))
            ask.assert_not_called()
            self.assertIs(self.flow.reference, original)
            self.assertEqual(self.flow.card.next_step.text(), '重试取图')
            self.flow.card.next_step.click()
            self.assertEqual(capture.call_args.args[0], receiver)
            self.assertEqual(capture.call_count, 2)
            ask.assert_called_once()
            images, snapshot, points = ask.call_args.args
            self.assertIs(images[0], original)
            self.assertEqual(snapshot['hwnd'], 31)
            self.assertEqual(points[1], QPoint(115, 75))
            self.assertTrue(ask.call_args.kwargs['across'])

            self.gesture((source.x(), source.y()), (125, 80))
            with patch.object(interaction, 'snapshot_valid', return_value=False):
                self.flow.tick()
            self.assertIn('引用仍在屏幕边', self.flow.card.message.text())
            self.assertFalse(self.flow.card.next_step.isVisible())
            self.assertIs(self.flow.reference, original)
            self.assertEqual(capture.call_count, 3)
            ask.assert_called_once()
        self.flow.cancel(clear=True)
        self.assertIsNone(self.flow.reference)
        self.assertTrue(self.flow.reference_card.preview.pixmap().isNull())

    def test_demo_uses_verified_frame_and_stops_when_user_clicks(self):
        shot, snapshot = evidence()
        frame = ObservedFrame.from_shot(shot, snapshot)
        points = (60, 90, 245, 160)
        self.flow.play_demo(evidence(changed=True), frame, points, '拖进汇总区', self.flow.revision)
        self.assertIsNone(self.flow.demo)
        self.flow.play_demo((shot, snapshot), frame, points, '拖进汇总区', self.flow.revision)
        self.assertEqual(self.flow.drawing.kind, 'demo')
        self.assertEqual(self.flow.drawing.points, (QPoint(60, 90), QPoint(245, 160)))
        self.wait_for(lambda: self.flow.drawing.progress > 0)
        self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONDOWN, 245, 160))
        self.wait_for(lambda: not self.flow.drawing.isVisible())

    def test_local_capture_worker_returns_to_gui_and_keeps_frames_in_memory(self):
        shot, snapshot = evidence()

        def acquire(worker):
            worker.window_snapshot = snapshot
            return shot

        received = []
        with patch.object(pipeline.WindowEvidenceWorker, '_capture_for_request', acquire):
            self.flow.capture(WindowRef(10, 20), received.append)
            self.wait_for(lambda: received)
        self.assertEqual(received, [(shot, snapshot)])
        self.assertIsNone(self.flow.worker)

    def test_line_question_reaches_model_with_only_the_two_selected_crops(self):
        images = (Image.new('RGB', (50, 30), '#aaaaaa'), Image.new('RGB', (80, 30), '#eeeeee'))
        shot, snapshot = evidence()
        result = SimpleNamespace(text='{"found":false,"say":"A 对应 B"}', latency_ms=1, attempts=1)
        with patch.object(pipeline._llm, 'ModelClient') as model, \
                patch.object(pipeline.GroundingWorker, '_dump'):
            model.return_value.complete.return_value = result
            self.flow.ask_relation(images, snapshot, (QPoint(50, 55), QPoint(190, 110)), across=True)
            self.wait_for(lambda: self.flow.worker is None)
        kwargs = model.return_value.complete.call_args.kwargs
        self.assertEqual(kwargs['images'], list(images))
        self.assertEqual(len(kwargs['image_labels']), 2)
        self.assertIn('切窗前', kwargs['image_labels'][0])
        self.assertIn('截图推测', self.flow.card.message.text())
        self.assertIn('A 对应 B', self.flow.card.message.text())

    def test_line_can_verify_a_real_change_near_b_with_one_passive_click(self):
        for change_capture in (3, 4, None):
            with self.subTest(change_capture=change_capture), \
                    patch.object(pipeline.WindowEvidenceWorker, '_capture_for_request', autospec=True) as capture, \
                    patch.object(pipeline._llm, 'ModelClient') as model, \
                    patch.object(pipeline.GroundingWorker, '_dump'):
                def acquire(worker):
                    shot, worker.window_snapshot = evidence(changed=capture.call_count == change_capture)
                    return shot
                capture.side_effect = acquire
                model.return_value.complete.return_value = SimpleNamespace(
                    text='{"say":"A 可能影响 B","can_verify":true}', latency_ms=1, attempts=1)
                start, end = (55, 85), (265, 150)
                self.flow.begin('line')
                self.gesture(start, end)
                self.wait_for(lambda: '截图推测' in self.flow.card.message.text())
                self.assertTrue(self.flow.card.verify.isVisible())
                self.flow.card.verify.click()
                self.wait_for(lambda: '点 A 一次' in self.flow.card.message.text())
                self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONDOWN, *start))
                self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONUP, *start))
                changed = change_capture is not None
                expected = 'B 附近观察到变化' if changed else 'B 附近未观察到变化'
                self.wait_for(lambda: expected in self.flow.card.message.text())
                self.assertEqual(self.flow.card.peek.isVisible(), changed)
                self.assertEqual(capture.call_count, 3 if change_capture == 3 else 4)
                model.return_value.complete.assert_called_once()

    def test_b_comparison_excludes_nearby_a_and_ignores_the_caret(self):
        before, snapshot = evidence()
        probe = interaction.RelationProbe(snapshot, (100, 100), (126, 100), 1)
        after, _ = evidence()
        paint = ImageDraw.Draw(after.image)
        paint.rectangle((75, 62, 85, 78), fill='black')
        paint.line((106, 63, 106, 80), fill='black')
        self.assertIsNone(interaction.relation_change(before, after, probe))
        paint.rectangle((110, 68, 116, 73), fill='black')
        self.assertIsNotNone(interaction.relation_change(before, after, probe))

    def test_relation_capture_retries_keep_the_same_points_and_the_users_single_click(self):
        start, end = (55, 85), (265, 150)
        frames = iter((evidence(), None, evidence(), None, evidence(changed=True)))

        def read(worker):
            frame = next(frames)
            if frame is None:
                raise pipeline._capture.CaptureFailed('全黑画面')
            shot, worker.window_snapshot = frame
            return shot

        with patch.object(pipeline.WindowEvidenceWorker, '_capture_for_request', autospec=True, side_effect=read) as capture, \
             patch.object(pipeline._llm, 'ModelClient') as model, \
             patch.object(pipeline.GroundingWorker, '_dump'):
            model.return_value.complete.return_value = SimpleNamespace(
                text='{"say":"A 可能影响 B","can_verify":true}', latency_ms=1, attempts=1)
            self.flow.begin('line')
            self.gesture(start, end)
            self.wait_for(lambda: '截图推测' in self.flow.card.message.text())
            probe = self.flow.relation_probe
            self.flow.card.verify.click()
            self.wait_for(lambda: '重试取图' in self.flow.card.message.text())
            self.assertIs(self.flow.relation_probe, probe)
            self.assertIsNone(self.flow.before)
            self.flow.card.verify.click()
            self.wait_for(lambda: '点 A 一次' in self.flow.card.message.text())
            baseline = self.flow.before
            self.flow.mouse(mouse.WM_LBUTTONDOWN, *start)
            self.flow.mouse(mouse.WM_LBUTTONUP, *start)
            self.wait_for(lambda: '重试对照' in self.flow.card.message.text())
            self.assertIs(self.flow.before, baseline)
            self.flow.card.next_step.click()
            self.wait_for(lambda: 'B 附近观察到变化' in self.flow.card.message.text())
            self.assertTrue(self.flow.card.peek.isVisible())
            self.assertEqual(capture.call_count, 5)
            model.return_value.complete.assert_called_once()

    def test_other_operation_discards_a_failed_relation_comparison(self):
        shot, snapshot = evidence()
        start, end = (55, 85), (265, 150)
        self.flow.relation_probe = interaction.RelationProbe(snapshot, start, end, self.flow.revision)
        self.flow.arm_relation_check((shot, snapshot))
        with patch.object(pipeline.WindowEvidenceWorker, '_capture_for_request',
                          side_effect=pipeline._capture.CaptureFailed('全黑画面')) as capture:
            self.flow.mouse(mouse.WM_LBUTTONDOWN, *start)
            self.flow.mouse(mouse.WM_LBUTTONUP, *start)
            self.wait_for(lambda: '重试对照' in self.flow.card.message.text())
            self.flow.mouse(mouse.WM_MOUSEHWHEEL, 115, 140)
            self.flow.tick()
            self.assertIsNone(self.flow.before)
            self.assertIsNone(self.flow.relation_retry)
            self.assertFalse(self.flow.card.next_step.isVisible())
            capture.assert_called_once()

    def test_relation_aborts_before_ascribing_changes_to_multiple_clicks(self):
        before, snapshot = evidence()
        for interruption in ('another_click', 'scroll', 'wrong_point', 'switch_window', 'escape'):
            with self.subTest(interruption=interruption), patch.object(self.flow, 'capture') as capture:
                self.flow.relation_probe = interaction.RelationProbe(snapshot, (50, 85), (250, 140), self.flow.revision)
                self.flow.deadline = time.monotonic() + 5
                self.flow.arm_relation_check((before, snapshot))
                if interruption == 'wrong_point':
                    self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONDOWN, 140, 100))
                else:
                    self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONDOWN, 50, 85))
                    self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONUP, 50, 85))
                    if interruption == 'another_click':
                        self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONDOWN, 50, 85))
                        self.assertIsNone(self.flow.mouse(mouse.WM_LBUTTONUP, 50, 85))
                    elif interruption == 'scroll':
                        self.assertIsNone(self.flow.mouse(mouse.WM_MOUSEWHEEL, 70, 85))
                    else:
                        name = 'key_down' if interruption == 'escape' else 'snapshot_valid'
                        with patch.object(interaction, name, return_value=interruption == 'escape'):
                            self.flow.tick()
                self.wait_for(lambda: self.flow.relation_probe is None)
                self.assertFalse(self.flow.drawing.isVisible())
                capture.assert_not_called()

    def test_lookup_does_not_reuse_current_markers_after_switching_away_and_back(self):
        _, snapshot = evidence()
        start, end = (50, 75), (240, 140)
        points = tuple(QPoint(*point) for point in (start, end))
        probe = interaction.RelationProbe(snapshot, start, end, self.flow.revision)
        image = Image.new('RGB', (50, 30), '#dddddd')
        with patch.object(self.flow, 'start_worker') as started:
            self.flow.ask_relation((image, image), snapshot, points, probe=probe)
        worker, receive = started.call_args.args
        self.addCleanup(worker.deleteLater)
        self.assertTrue(self.flow.drawing.isVisible())
        with patch.object(interaction, 'snapshot_valid', return_value=False):
            self.flow.tick()
        receive({'say': 'A 可能控制 B'})
        self.assertFalse(self.flow.card.verify.isVisible())
        self.assertFalse(self.flow.drawing.isVisible())
        self.assertIn('先前截图的推测', self.flow.card.message.text())

    def test_text_only_pair_has_no_action_to_verify_and_stale_card_stays_near_the_selection(self):
        _, snapshot = evidence()
        start, end = (53, 81), (242, 145)
        points = tuple(QPoint(*point) for point in (start, end))
        probe = interaction.RelationProbe(snapshot, start, end, self.flow.revision)
        image = Image.new('RGB', (50, 30), '#dddddd')
        with patch.object(self.flow, 'start_worker') as started:
            self.flow.ask_relation((image, image), snapshot, points, probe=probe)
        worker, receive = started.call_args.args
        self.addCleanup(worker.deleteLater)
        self.assertEqual(self.flow.drawing.kind, 'points')
        self.assertLess(self.flow.drawing.geometry().width(), self.flow.screen().width())
        painted = self.flow.drawing.grab().toImage()
        midpoint = (points[0] + points[1]) / 2 - self.flow.drawing.pos()
        self.assertEqual(painted.pixelColor(midpoint).alpha(), 0)
        pending_position = self.flow.card.pos()
        answer = {'say': '这两处暂时看不出关联。', 'can_verify': False}
        receive(answer)
        self.assertFalse(self.flow.card.verify.isVisible())
        card = self.flow.card.grab().toImage()
        self.assertEqual(card.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(card.pixelColor(10, card.height() - 11).alpha(), 255)
        self.flow.revision += 1
        receive(answer)
        self.assertFalse(self.flow.card.verify.isVisible())
        self.assertFalse(self.flow.drawing.isVisible())
        self.assertEqual(self.flow.card.pos(), pending_position)

    def test_complete_relation_from_the_more_menu_with_an_interactive_sample_window(self):
        target = WindowRef(10, 20)
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: default
        start, end = QPoint(55, 85), QPoint(265, 150)
        with ExitStack() as stack:
            stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
            stack.enter_context(patch.object(GlassOverlay, 'isVisible', return_value=True))
            stack.enter_context(patch.object(GlassOverlay, '_remember_target_window'))
            stack.enter_context(patch.object(GlassOverlay, '_confirm_cloud_use', return_value=True))
            stack.enter_context(patch.object(interaction, 'foreground_target', return_value=target))
            for name in ('install', 'uninstall'):
                stack.enter_context(patch.object(mouse, name, side_effect=AssertionError('禁止注册真实鼠标钩子')))
            overlay = GlassOverlay(windowed=True)
            stack.callback(overlay.close)
            overlay._target_window = target
            overlay._dpr = 1.0
            overlay._coord_checked = True
            overlay._frost = 0.0
            overlay._ball_c = QPoint(700, 550)
            overlay.content.hide()
            sample = QPushButton('背景虚化')
            sample.setCheckable(True)
            stack.callback(sample.close)
            state = {'checked': False}
            sample.toggled.connect(lambda checked: state.update(checked=checked))

            def acquire(worker):
                shot, worker.window_snapshot = evidence(changed=state['checked'])
                return shot

            captures = stack.enter_context(patch.object(pipeline.WindowEvidenceWorker, '_capture_for_request',
                                                       autospec=True, side_effect=acquire))
            model = stack.enter_context(patch.object(pipeline._llm, 'ModelClient'))
            model.return_value.complete.return_value = SimpleNamespace(
                text='{"say":"A 可能会让预览里的背景变模糊。","can_verify":true}', latency_ms=1, attempts=1)
            stack.enter_context(patch.object(pipeline.GroundingWorker, '_dump'))
            overlay._show_panel_more_menu()
            action = next(item for item in overlay._scope_menu.actions() if item.text() == '拖线问关系')
            action.trigger()
            flow = overlay._screen_interactions
            self.assertEqual(flow.mode, 'line')
            self.assertTrue(overlay._on_hook_event(mouse.WM_LBUTTONDOWN, start.x(), start.y()))
            self.assertTrue(overlay._on_hook_event(mouse.WM_LBUTTONUP, end.x(), end.y()))
            self.wait_for(flow.card.verify.isVisible)
            self.assertIn('截图推测', flow.card.message.text())
            self.assertFalse(flow.card.geometry().contains(start))
            self.assertFalse(flow.card.geometry().contains(end))
            QTest.mouseClick(flow.card.verify, Qt.MouseButton.LeftButton)
            self.wait_for(lambda: flow.mode == 'watch')
            self.assertFalse(flow.card.geometry().contains(start))
            self.assertFalse(overlay._on_hook_event(mouse.WM_LBUTTONDOWN, start.x(), start.y()))
            self.assertFalse(overlay._on_hook_event(mouse.WM_LBUTTONUP, start.x(), start.y()))
            QTest.mouseClick(sample, Qt.MouseButton.LeftButton)
            self.assertTrue(state['checked'])
            self.wait_for(flow.card.peek.isVisible)
            self.assertIn('B 附近观察到变化', flow.card.message.text())
            QTest.mousePress(flow.card.peek, Qt.MouseButton.LeftButton)
            self.assertEqual(flow.drawing.kind, 'rewind')
            self.assertTrue(flow.drawing.patch[0].contains(end))
            self.assertFalse(flow.drawing.patch[0].contains(start))
            QTest.mouseRelease(flow.card.peek, Qt.MouseButton.LeftButton)
            self.assertFalse(flow.drawing.isVisible())
            self.assertEqual(captures.call_count, 3)
            model.return_value.complete.assert_called_once()

    def test_demo_prompt_and_prediction_map_to_capture_geometry(self):
        worker = pipeline.GroundingWorker('拖动金额字段', capture_scope='window', panel_reply=True)
        worker.demonstration = True
        shot, worker.window_snapshot = evidence()
        prediction = ('{"found":true,"say":"拖过去","action_gesture":"drag",'
                      '"demo_path":[0.25,0.5,0.75,0.5],"confidence":0.92}')
        with patch.object(pipeline._llm, 'ModelClient') as model, \
                patch('zhilu_sample.control_evidence.read_controls', return_value=[]):
            model.return_value.complete.return_value = SimpleNamespace(text=prediction, latency_ms=1, attempts=1)
            result = worker._ask(shot)
        prompt = model.return_value.complete.call_args.args[0]
        self.assertIn('每个数除以对应截图宽高', prompt)
        self.assertNotIn('不要输出坐标', prompt)
        self.assertEqual(result['demo_path_phys'], (100, 145, 260, 145))


if __name__ == '__main__':
    unittest.main()
