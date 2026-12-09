"""本机重复启动的锁和消息验证；不启动产品窗口、钩子、截图或模型。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import sys
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication
from zhilu_sample.instance import AppInstance, InstanceError
import run


class InstanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_second_instance_notifies_first_then_lock_can_be_reused(self):
        with TemporaryDirectory() as tmp:
            first = AppInstance(directory=tmp)
            try:
                self.assertTrue(first.claim())
                received = QSignalSpy(first.requested)
                # 真实重复启动来自另一进程；主进程的 Qt 循环必须能接受管道。
                code = ('import sys, run; '
                        'from zhilu_sample.instance import AppInstance; '
                        'run.AppInstance=lambda parent: AppInstance(parent, directory=sys.argv[1]); '
                        'assert run.main() == 0; '
                        'assert "zhilu_sample.overlay" not in sys.modules; '
                        'assert "OpenGL.GL" not in sys.modules; print("notified")')
                child = subprocess.Popen([sys.executable, '-B', '-c', code, tmp],
                                         cwd=str(Path(__file__).resolve().parents[1]),
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.addCleanup(lambda: child.kill() if child.poll() is None else None)
                if not received:
                    self.assertTrue(received.wait(3000))
                stdout, stderr = child.communicate(timeout=3)
                self.assertEqual(child.returncode, 0, stderr.decode(errors='replace'))
                self.assertEqual(stdout.strip(), b'notified')
                self.assertEqual(len(received), 1)
                first.close()
                third = AppInstance(directory=tmp)
                try:
                    self.assertTrue(third.claim())
                finally:
                    third.close()
            finally:
                first.close()

    def test_failed_listen_releases_lock_for_next_attempt(self):
        with TemporaryDirectory() as tmp:
            instance = AppInstance(directory=tmp)
            with patch('zhilu_sample.instance.QLocalServer') as factory:
                factory.return_value.listen.return_value = False
                with self.assertRaises(InstanceError):
                    instance.claim()
            retry = AppInstance(directory=tmp)
            try:
                self.assertTrue(retry.claim())
            finally:
                retry.close()

    def test_crashed_process_does_not_leave_an_unusable_lock(self):
        with TemporaryDirectory() as tmp:
            code = ('import os,sys; from PyQt6.QtCore import QCoreApplication; '
                    'from zhilu_sample.instance import AppInstance; '
                    'app=QCoreApplication([]); instance=AppInstance(directory=sys.argv[1]); '
                    'instance.claim(); os._exit(0)')
            result = subprocess.run([sys.executable, '-B', '-c', code, tmp],
                                    cwd=str(Path(__file__).resolve().parents[1]),
                                    capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertTrue((Path(tmp) / 'instance.lock').exists())
            recovered = AppInstance(directory=tmp)
            try:
                self.assertTrue(recovered.claim())
            finally:
                recovered.close()

    def test_duplicate_main_does_not_construct_overlay_or_register_hooks(self):
        with patch.object(sys, 'argv', ['指路.exe']), \
             patch.object(run, 'QApplication', return_value=Mock()), \
             patch.object(run, 'AppInstance') as instance, \
             patch('zhilu_sample.overlay.GlassOverlay') as overlay, \
             patch.object(run, 'register_hotkeys') as hotkeys:
            instance.return_value.claim.return_value = False
            self.assertEqual(run.main(), 0)
            overlay.assert_not_called()
            hotkeys.assert_not_called()

    def test_reveal_preserves_paused_task_without_starting_work(self):
        overlay = SimpleNamespace(_closing=False, _hwnd=123, _task_paused=True,
                                  setVisible=Mock(), _input_submit=Mock(), _toggle_voice=Mock())
        with patch.object(run, 'reassert_topmost') as top:
            run.show_existing(overlay)
        overlay.setVisible.assert_called_once_with(True)
        top.assert_called_once_with(123)
        self.assertTrue(overlay._task_paused)
        overlay._input_submit.assert_not_called()
        overlay._toggle_voice.assert_not_called()


if __name__ == '__main__':
    unittest.main()
