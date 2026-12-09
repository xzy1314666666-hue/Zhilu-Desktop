"""模型设置、能力检查与切换的离线回归。"""

from dataclasses import replace
import os
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QPoint, QTimer
from PyQt6.QtWidgets import QApplication, QLineEdit, QMessageBox, QWidget
from zhilu_sample import model_service as service
from zhilu_sample.overlay import GlassOverlay
from zhilu.llm import LLMError


class ModelServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.profile = service.ModelProfile('openai', 'gpt-5.4-mini', 'fixture-key')
        self.owner = QWidget()
        self.before, self.after = Mock(), Mock()

    def dialog(self, active=None):
        with patch.object(service, 'active_profile', return_value=active):
            dialog = service.ModelServiceDialog(self.owner, self.before, self.after)
        self.addCleanup(dialog.close)
        return dialog

    def test_three_visible_presets_and_no_key_reuse_across_endpoints(self):
        active = service.ModelProfile('qwen', 'qwen3-vl-plus', 'fixture-key', 'old-workspace')
        dialog = self.dialog(active)
        self.assertEqual(dialog.provider.count(), 3)
        self.assertTrue(dialog.test.isEnabled())
        self.assertEqual(dialog.key.text(), '')
        self.assertEqual(dialog.key.echoMode(), QLineEdit.EchoMode.Password)
        dialog.workspace.setText('new-workspace')
        self.assertFalse(dialog.test.isEnabled())
        dialog.provider.setCurrentIndex(dialog.provider.findData('openai'))
        self.assertFalse(dialog.test.isEnabled())
        self.assertEqual(dialog.model.text(), 'gpt-5.4-mini')
        self.assertIn('api.openai.com', dialog.address.text())

    def test_acquisition_buttons_use_selected_providers_official_url(self):
        dialog = self.dialog(self.profile)
        urls = {
            'ark': 'https://ark.volcengine.com/region:cn-beijing/apikey',
            'openai': 'https://platform.openai.com/api-keys',
            'qwen': 'https://bailian.console.aliyun.com/cn-beijing/model/settings/api-key',
        }
        with patch.object(service.QDesktopServices, 'openUrl', return_value=True) as launch, \
                patch.object(QApplication, 'clipboard') as clipboard, \
                patch.object(service.QToolTip, 'showText') as feedback:
            for provider, url in urls.items():
                with self.subTest(provider=provider):
                    dialog.provider.setCurrentIndex(dialog.provider.findData(provider))
                    dialog.key.setText('fixture-unsaved-key')
                    dialog.open_key_page.click()
                    self.assertEqual(launch.call_args.args[0].toString(), url)
                    dialog.copy_key_page.click()
                    self.assertEqual(clipboard.return_value.setText.call_args.args, (url,))
                    self.assertEqual(feedback.call_args.args[1], '已复制链接')
                    self.assertEqual(dialog.key.text(), 'fixture-unsaved-key')
        self.assertIn('OpenAI', dialog.current.text())
        self.before.assert_not_called()
        self.after.assert_not_called()

    def test_browser_open_failure_offers_the_copy_action(self):
        dialog = self.dialog()
        with patch.object(service.QDesktopServices, 'openUrl', return_value=False), \
                patch.object(service.QToolTip, 'showText') as feedback:
            dialog.open_key_page.click()
        self.assertIn('复制链接', feedback.call_args.args[1])

    def test_gear_menu_links_model_service_and_keeps_history_action(self):
        menu = Mock()
        host = SimpleNamespace(_new_panel_menu=Mock(return_value=menu), _show_model_service=Mock(),
                               _request_clear_records=Mock(), _ball_shape=lambda: (0, 0, 0, 0, 0),
                               mapToGlobal=QPoint)
        GlassOverlay._show_records_menu(host)
        host._new_panel_menu.assert_called_once_with('records')
        self.assertEqual(menu.addAction.call_args_list[0].args, ('模型服务…', host._show_model_service))
        self.assertEqual(menu.addAction.call_args_list[1].args, ('清除本机对话记录…', host._request_clear_records))

    def test_closing_settings_returns_to_the_panel_window(self):
        panel = self.owner.content = QWidget()
        self.addCleanup(panel.close)
        self.owner._end_task = self.before
        self.owner._model_service_changed = self.after
        panel.show()
        for route in ('button', 'title_bar'):
            with self.subTest(route=route):
                observed = []

                def dismiss():
                    dialog = self.owner._model_service_dialog
                    observed.append(dialog.windowHandle().transientParent())
                    if route == 'button':
                        dialog.close_button.click()
                    else:
                        dialog.close()

                with patch.object(service, 'active_profile', return_value=None):
                    QTimer.singleShot(0, dismiss)
                    GlassOverlay._show_model_service(self.owner)
                self.assertEqual(observed, [panel.windowHandle()])
                self.assertIsNone(self.owner._model_service_dialog)
                self.before.assert_not_called()
                self.after.assert_not_called()

    def test_success_applies_by_button_and_failed_replacement_keeps_current(self):
        dialog = self.dialog()
        dialog.provider.setCurrentIndex(dialog.provider.findData('openai'))
        dialog.key.setText('fixture-key')
        profile = replace(self.profile, vision=True, voice=True)
        with patch.object(service, 'Thread') as thread, patch.object(service, 'save_profile') as save:
            dialog.test.click()
            self.assertFalse(dialog.test.isEnabled())
            thread.return_value.start.assert_called_once()
            dialog._finish((profile, '', ''), '')
            save.assert_called_once_with(profile)
            self.before.assert_called_once()
            self.after.assert_called_once_with(profile)
            self.assertEqual(dialog.key.text(), '')
            dialog.test.click()
            dialog._finish(None, '请检查 API Key。')
            self.assertEqual(dialog.status.text(), '请检查 API Key。')
            save.assert_called_once()
        self.assertIn('OpenAI', dialog.current.text())

    def test_text_only_requires_explicit_enable_and_can_disconnect(self):
        dialog = self.dialog()
        dialog._check = Event()
        with patch.object(service, 'save_profile') as save:
            dialog._finish((self.profile, '定位失败', '语音失败'), '')
            save.assert_not_called()
            self.assertEqual(dialog.test.text(), '启用文字问答')
            dialog.test.click()
            save.assert_called_once_with(self.profile)
        dialog.provider.setCurrentIndex(dialog.provider.findData('ark'))
        with patch.object(QMessageBox, 'question', side_effect=(QMessageBox.StandardButton.No,
                                                               QMessageBox.StandardButton.Yes)) as confirm, \
                patch.object(service, 'remove_profile') as remove:
            self.assertEqual(dialog.disconnect.text(), '移除本机密钥')
            dialog.disconnect.click()
            remove.assert_not_called()
            dialog.disconnect.click()
        remove.assert_called_once()
        self.assertIn('OpenAI', confirm.call_args.args[2])
        self.assertIn('服务平台撤销', confirm.call_args.args[2])
        self.assertEqual(confirm.call_args.args[-1], QMessageBox.StandardButton.No)
        self.assertFalse(dialog.disconnect.isEnabled())
        self.after.assert_called_with(None)

    def test_cancelled_check_cannot_apply_late_result(self):
        dialog = self.dialog()
        dialog._check = Event()
        dialog.reject()
        with patch.object(service, 'save_profile') as save:
            dialog._finish((replace(self.profile, vision=True), '', ''), '')
        save.assert_not_called()

    def test_failed_storage_does_not_end_the_current_task(self):
        dialog = self.dialog(self.profile)
        with patch.object(service, 'save_profile', side_effect=OSError):
            self.assertFalse(dialog._activate(replace(self.profile, vision=True)))
        self.before.assert_not_called()
        self.after.assert_not_called()
        self.assertEqual(dialog._active, self.profile)

    def test_synthetic_vision_must_locate_red_and_voice_must_match(self):
        client = Mock()
        client.complete.side_effect = [
            SimpleNamespace(text='123456'),
            SimpleNamespace(text='[0.075,0.385,0.3,0.58]'),
        ]
        with patch.object(service, 'ModelClient', return_value=client), \
                patch.object(service.random, 'randint', return_value=123456), \
                patch.object(service.random, 'shuffle'), \
                patch.object(service, 'transcribe_wav', return_value='Hello, world.') as voice:
            profile, vision_note, voice_note = service.check_service(self.profile, lambda: False, Mock())
        self.assertTrue(profile.vision)
        self.assertTrue(profile.voice)
        self.assertEqual((vision_note, voice_note), ('', ''))
        self.assertEqual(client.complete.call_args.kwargs['images'][0].size, (480, 280))
        self.assertEqual(voice.call_args.args[0][:4], b'RIFF')

        def place_red_middle(colors):
            colors[0], colors[1] = colors[1], colors[0]

        client.complete.side_effect = [SimpleNamespace(text='123456'), SimpleNamespace(text='[0,0,1,1]')]
        with patch.object(service, 'ModelClient', return_value=client), \
                patch.object(service.random, 'randint', return_value=123456), \
                patch.object(service.random, 'shuffle', side_effect=place_red_middle), \
                patch.object(service, 'transcribe_wav', side_effect=LLMError('offline', '语音失败')):
            profile, vision_note, voice_note = service.check_service(self.profile, lambda: False, Mock())
        self.assertFalse(profile.vision)
        self.assertFalse(profile.voice)
        self.assertTrue(vision_note)
        self.assertEqual(voice_note, '语音失败')

    def test_submission_gate_prompts_setup_and_checks_capabilities(self):
        host = SimpleNamespace(_show_model_service=Mock(), _sync_task_controls=Mock(),
                               SETTINGS_ORG='test', SETTINGS_APP='test')
        with patch('zhilu.llm.product_config.active_profile', return_value=None):
            self.assertFalse(GlassOverlay._confirm_cloud_use(host, 'screen'))
        host._show_model_service.assert_called_once()
        with patch('zhilu.llm.product_config.active_profile', return_value=self.profile), \
                patch('zhilu_sample.cloud_notice.ensure_cloud_use', return_value=True) as consent:
            self.assertFalse(GlassOverlay._confirm_cloud_use(host, 'screen'))
            self.assertFalse(GlassOverlay._confirm_cloud_use(host, 'voice'))
            consent.assert_not_called()
            self.assertTrue(GlassOverlay._confirm_cloud_use(host, 'text'))
            self.assertIn('api.openai.com', consent.call_args.kwargs['destination'])
            self.assertTrue(GlassOverlay._confirm_cloud_use(host, 'text_materials'))
            self.assertFalse(GlassOverlay._confirm_cloud_use(host, 'materials'))


if __name__ == '__main__':
    unittest.main()
