"""记录清除、并发和凭据遮盖检查；仅使用临时文件和临时设置。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from contextlib import ExitStack
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMessageBox
from zhilu_sample import records
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.win32 import mousehook
from test_product_flow import OfflineWorker


STEM = 'ai_20261114_102030_123'


class RecordsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def settings(self, root):
        return QSettings(str(root / 'settings.ini'), QSettings.Format.IniFormat)

    def test_clear_only_owned_records_and_prompt_history(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = self.settings(root)
            settings.setValue('questions', ['打开菜单'])
            settings.setValue('answer_style', 'detailed')
            settings.setValue('cloud_notice_v2_screen', True)
            directory = root / 'ai'
            directory.mkdir()
            owned = [STEM + '.json', STEM + '_2_fail.json']
            preserved = ['sample.json', 'ai_notes.json', STEM + '.png', 'cleanup-backup.zip']
            for name in owned + preserved:
                (directory / name).write_text('temporary fixture', encoding='utf-8')
            (directory / 'nested').mkdir()
            (directory / 'nested' / (STEM + '.json')).write_text('{}')
            self.assertEqual(records.clear_records(settings, 'questions', directory), 0)
            self.assertIsNone(settings.value('questions'))
            self.assertEqual(settings.value('answer_style'), 'detailed')
            self.assertTrue(settings.value('cloud_notice_v2_screen', type=bool))
            self.assertTrue(all(not (directory / name).exists() for name in owned))
            self.assertTrue(all((directory / name).exists() for name in preserved))
            self.assertTrue((directory / 'nested' / (STEM + '.json')).exists())

    def test_partial_failure_is_reported_and_keeps_other_preferences(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = self.settings(root)
            file = root / (STEM + '.json')
            file.write_text('{}')
            with patch.object(Path, 'unlink', side_effect=PermissionError):
                self.assertEqual(records.clear_records(settings, 'questions', root), 1)
            self.assertTrue(file.exists())

    def test_settings_failure_still_attempts_file_clear(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / (STEM + '.json')).write_text('{}')
            settings = Mock()
            settings.sync.side_effect = OSError('无法保存设置')
            self.assertEqual(records.clear_records(settings, 'questions', root), 1)
            self.assertEqual(list(root.iterdir()), [])

    def test_record_redacts_common_credentials_without_mutating_payload(self):
        fake = 'sk-' + 'test' * 10
        payload = {'goal': '请解释 ' + fake, 'nested': [{'api_key': 'local-fixture'}],
                   'say': '保留有用的解释', 'steps': ['打开菜单']}
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records.write_record(directory, lambda: STEM, payload, lambda: False)
            saved = json.loads((directory / (STEM + '.json')).read_text(encoding='utf-8'))
            self.assertNotIn(fake, str(saved))
            self.assertEqual(saved['nested'][0]['api_key'], '[已隐藏凭据]')
            self.assertEqual(saved['say'], '保留有用的解释')
            self.assertIn(fake, payload['goal'])
            self.assertEqual(payload['nested'][0]['api_key'], 'local-fixture')

    def test_cancelled_writer_waiting_for_clear_cannot_recreate_record(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = self.settings(root)
            cancelled, entered = threading.Event(), threading.Event()
            def write():
                entered.set()
                records.write_record(root, lambda: STEM, {'goal': '旧请求'}, cancelled.is_set)
            with records.LOCK:
                thread = threading.Thread(target=write)
                thread.start()
                self.assertTrue(entered.wait(2))
                cancelled.set()
                records.clear_records(settings, 'questions', root)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertFalse((root / (STEM + '.json')).exists())

    def test_clearing_waits_for_in_progress_write_then_removes_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            writing, release, clearing = threading.Event(), threading.Event(), threading.Event()
            errors = []
            settings = Mock()
            settings.status.return_value = QSettings.Status.NoError
            def stem():
                writing.set()
                if not release.wait(2):
                    raise TimeoutError('测试没有释放写入')
                return STEM
            def clear():
                clearing.set()
                errors.append(records.clear_records(settings, 'questions', root))
            writer = threading.Thread(target=lambda: records.write_record(root, stem, {}, lambda: False))
            clearer = threading.Thread(target=clear)
            writer.start()
            self.assertTrue(writing.wait(2))
            clearer.start()
            self.assertTrue(clearing.wait(2))
            release.set()
            writer.join(2)
            clearer.join(2)
            self.assertFalse(writer.is_alive() or clearer.is_alive())
            self.assertEqual(errors, [0])
            self.assertFalse((root / (STEM + '.json')).exists())

    def test_confirmation_cancel_does_not_end_task_or_clear_records(self):
        for confirm in (False, True):
            host = SimpleNamespace(_clear_local_records=Mock())
            dialog = Mock()
            clear, cancel = object(), object()
            dialog.addButton.side_effect = [clear, cancel]
            dialog.clickedButton.return_value = clear if confirm else cancel
            with patch('zhilu_sample.overlay.QMessageBox', return_value=dialog) as factory:
                factory.ButtonRole = QMessageBox.ButtonRole
                GlassOverlay._request_clear_records(host)
            self.assertEqual(host._clear_local_records.call_count, int(confirm))
            dialog.setDefaultButton.assert_called_once_with(cancel)
            self.assertIsNone(host._records_notice)

    def test_actual_overlay_clear_cancels_voice_task_and_rejects_late_reply(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            settings = self.settings(root)
            stack.enter_context(patch.object(mousehook, 'install', side_effect=AssertionError('禁止钩子')))
            stack.enter_context(patch.object(mousehook, 'uninstall', side_effect=AssertionError('禁止钩子')))
            stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
            stack.enter_context(patch.object(records, 'DIRECTORY', root / 'ai'))
            stack.enter_context(patch.object(records, 'LEGACY_DIRECTORY', root / 'legacy'))
            stack.enter_context(patch.object(GlassOverlay, '_confirm_cloud_use', return_value=True))
            stack.enter_context(patch('zhilu_sample.overlay._load_pipeline', return_value=SimpleNamespace(GroundingWorker=OfflineWorker)))
            overlay = GlassOverlay(windowed=True)
            stack.callback(overlay.close)
            for name in ('_blank_for_shot', '_snap_anim', '_remember_target_window', 'guide_end'):
                stack.enter_context(patch.object(overlay, name))
            overlay._ai_thread = [('user', '旧问题', None), ('ai', '旧回答', None)]
            overlay._previous_tasks = [{'goal': '旧任务'}]
            overlay._aside_task = {'goal': '插问之前的任务'}
            overlay._input_submit('等待中的新问题')
            worker = overlay._worker
            voice = SimpleNamespace(state='recording')
            voice.cancel = Mock(side_effect=lambda: setattr(voice, 'state', 'idle'))
            overlay._voice = voice
            overlay.input_box.setPlainText('草稿')
            overlay._clear_local_records()
            worker.cancel.assert_called_once()
            voice.cancel.assert_called_once()
            worker.ok.emit({'found': False, 'say': '迟到回答不可恢复'})
            worker.finished.emit()
            self.assertEqual(overlay._ai_thread, [])
            self.assertEqual(overlay._previous_tasks, [])
            self.assertIsNone(overlay._aside_task)
            self.assertEqual(overlay.input_box.toPlainText(), '')
            self.assertIsNone(settings.value(overlay.INPUT_KEY))
            self.assertEqual(overlay.content._st['kind'], 'empty')
            self.assertEqual(overlay._task_control_state()['status'], '未观察')
            self.assertEqual(overlay._records_message, '本机对话已清除')


if __name__ == '__main__':
    unittest.main()
