"""手动推进的离线检查；不采集桌面、不联网、不安装全局钩子。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtWidgets import QApplication
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample import pipeline as P
from zhilu_sample import guidance
from zhilu_sample.inline_guide import InlineGuide
from zhilu_sample.panel import content as panel


class GuidanceFeedbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or QApplication([])

    def test_feedback_preserves_original_goal_and_requires_fresh_verification(self):
        note = guidance.feedback_note('打开开始菜单', {'say': '点击开始按钮。'}, 'refresh')
        self.assertIn('原始任务：打开开始菜单', note)
        self.assertIn('按新画面重新判断', note)
        self.assertIn('可能有误', note)
        self.assertNotEqual(note, guidance.feedback_note('打开开始菜单', {}, 'refresh'))
        self.assertEqual(guidance.feedback_note('', {}, 'done'), '')
        self.assertIn('接受确认', guidance.feedback_note('原任务', {}, 'done'))

    def test_search_binding_requires_a_known_query_and_same_named_result_next(self):
        step = {'label':'查找', 'current_action':'点「查找」输入框，输入 SUM'}
        following = {'current_action':'在函数列表找到 SUM'}
        self.assertEqual(guidance.search_query(step, following), 'SUM')
        self.assertEqual(guidance.search_query(dict(step, current_action='在「查找」框输入函数名', input_text='SUM'), following), 'SUM')
        self.assertEqual(guidance.search_query(step, {'current_action':'在函数列表中找到 SUMIF'}), '')
        self.assertEqual(guidance.search_query(dict(step, label='密码'), following), '')
        self.assertEqual(guidance.search_query(dict(step, current_action='在查找输入 SUM，再按回车', input_text='SUM'), following), '')

    def test_card_actions_use_real_callbacks_without_changing_generated_text(self):
        selected = []
        card = InlineGuide(on_action=selected.append)
        self.addCleanup(card.close)
        card.set_answer('开始', '点击任务栏上的开始按钮。', QRect(100,100,30,30), QRect(0,0,1280,720))
        card.set_actions({'done': True, 'refresh': True, 'missing': True})
        card.action_buttons['done'].click()
        self.assertEqual(selected, ['done'])
        self.assertEqual(card.body.text(), '点击任务栏上的开始按钮。')
        card.set_actions({'done': False, 'refresh': False, 'missing': False})
        card.action_buttons['missing'].click()
        self.assertEqual(selected, ['done'])

    def test_panel_action_geometry_reserves_space_above_input_and_attachments(self):
        actions = {'done':True,'refresh':True,'missing':True}
        for attachments in (0, 2):
            dh = panel.dh_max(attachments, actions=True)
            content_bottom = panel.body_y1(dh, attachments, actions=True)
            for action in actions:
                rect = panel.feedback_button_rect(action, dh, attachments, actions)
                self.assertGreater(rect.top(), content_bottom)
                self.assertLessEqual(rect.bottom(), panel.body_y1(dh, attachments))
                self.assertEqual(panel.feedback_action_at(rect.center(), dh, attachments, actions), action)

    def test_feedback_blocked_during_pause_busy_selection_or_shutdown(self):
        for fields in ({'_task_paused':True},{'_worker':object()},{'_selecting':True},{'_closing':True}):
            host = SimpleNamespace(_task_goal='原任务',_task_reply={'say':'先点菜单','steps':['点菜单']},
                                   _task_paused=False,_worker=None,_selecting=False,_closing=False,
                                   isVisible=lambda:True,_input_submit=Mock())
            for key,value in fields.items():setattr(host,key,value)
            host._task_actions_state=lambda:GlassOverlay._task_actions_state(host)
            GlassOverlay._task_feedback(host,'done')
            host._input_submit.assert_not_called()

    def test_feedback_enters_same_request_pipeline_and_does_not_increment_step(self):
        host = SimpleNamespace(_task_goal='原任务',_task_reply={'say':'点菜单','steps':['点菜单']},
                               _task_paused=False,_worker=None,_selecting=False,_closing=False,
                               isVisible=lambda:True,_input_submit=Mock())
        host._task_actions_state=lambda:GlassOverlay._task_actions_state(host)
        GlassOverlay._task_feedback(host,'missing')
        host._input_submit.assert_called_once_with('没找到', feedback='missing')
        self.assertEqual(host._task_goal,'原任务')

    def test_task_note_reaches_model_request_and_is_frozen_in_worker(self):
        from PIL import Image
        note = guidance.feedback_note('打开开始菜单', {'say':'点击开始按钮'}, 'refresh')
        worker = P.GroundingWorker('重新查看', task_note=note)
        shot = P._capture.CaptureResult(Image.new('RGB',(300,150),'white'),'primary',(0,0),1,0)
        client = Mock()
        client.complete.return_value=SimpleNamespace(text='offline')
        parsed=P._schemas.GroundingResponse(found=False,say='开始菜单还没有打开。')
        from zhilu.llm import product_config
        settings={'protocol':'ark-chat','base_url':'https://offline.invalid/v3',
                  'model':'vision-test-model','api_key':'offline-test-key'}
        with patch.object(product_config,'product_settings',return_value=settings),patch.object(P._llm,'ModelClient',return_value=client) as factory,patch.object(worker,'_parse_or_problem',return_value=(parsed,None,False)),patch.object(worker,'_shape',return_value={}):
            worker._ask(shot)
        self.assertIn(note, client.complete.call_args.args[0])
        self.assertEqual(factory.call_args.kwargs['protocol'],'ark-chat')
        self.assertEqual(factory.call_args.kwargs['model'],'vision-test-model')

    def test_real_submission_and_resume_keep_original_goal_and_feedback_snapshot(self):
        host = SimpleNamespace(_closing=False,_selecting=False,_worker=None,
                               SETTINGS_ORG='offline',SETTINGS_APP='offline',INPUT_KEY='history',INPUT_KEEP=20,
                               _remember_target_window=Mock(),_clear_arrow=Mock(),_snap_anim=Mock(),
                               _blank_for_shot=Mock(),glass=SimpleNamespace(sel=None),_guide=None,
                               _ai_thread=[],_capture_scope='selection',_capture_selection=(100,100,300,150),
                               _answer_style='detailed',_request_epoch=0)
        def create_worker(goal, **kwargs):
            kwargs.pop('parent')
            worker=P.GroundingWorker(goal,**kwargs)
            worker.start=Mock()
            return worker
        host._input_submit=lambda text,**kw:GlassOverlay._input_submit(host,text,**kw)
        host._confirm_cloud_use=lambda kind:True
        settings=Mock();settings.value.return_value=[]
        with patch('zhilu_sample.overlay.QSettings',return_value=settings),patch('zhilu_sample.overlay._load_pipeline',return_value=SimpleNamespace(GroundingWorker=create_worker)):
            host._input_submit('打开开始菜单')
            host._worker=None
            host._task_reply={'say':'点击开始按钮','steps':['点击开始按钮']}
            host._input_submit('重新查看',feedback='refresh')
            self.assertEqual(host._task_goal,'打开开始菜单')
            self.assertEqual(host._worker.capture_scope,'selection')
            note=host._worker.task_note
            self.assertIn('原始任务：打开开始菜单',note)
            host._worker=None
            GlassOverlay._retry_request(host)
            self.assertEqual(host._worker.task_note,note)
            host._worker=None
            host._input_submit('下一步')
            self.assertEqual(host._task_goal,'打开开始菜单')
            self.assertIn('接受确认',host._worker.task_note)
            self.assertEqual(host._worker.completed_steps, ('点击开始按钮',))
            self.assertEqual(host._blank_for_shot.call_count,4)
            host._worker = None
            host._task_reply = {'say': '点击开始', 'rect_logical': [10, 20, 30, 40],
                                'found': True, 'has_box': True}
            host._input_submit('这个选项是什么意思')
            self.assertEqual(host._request_task['goal'], '打开开始菜单')
            self.assertNotIn('rect_logical', host._request_task['reply'])
            GlassOverlay._apply_task_reply(host, {'task_relation': 'aside', 'say': '这是搜索选项。'})
            self.assertTrue(host._aside_active)
            self.assertEqual(host._task_goal, '打开开始菜单')
            host._worker = None
            host._task_control_state = lambda: GlassOverlay._task_control_state(host)
            GlassOverlay._resume_previous_task(host)
            self.assertEqual(host._task_goal, '打开开始菜单')
            self.assertFalse(host._aside_active)
            self.assertIn('原始任务：打开开始菜单', host._worker.task_note)
            self.assertEqual(host._blank_for_shot.call_count, 6)

    def test_snapshot_never_contains_old_coordinates_or_image(self):
        snapshot = guidance.task_snapshot('打开设置',
            {'say': '点击设置', 'steps': ['点开始'], 'rect_phys': [1,2,3,4],
             'image': object(), 'found': True}, 'window', None)
        self.assertEqual(set(snapshot['reply']), {'say', 'steps'})

    def test_only_explicit_new_relation_switches_and_archives_original_goal(self):
        saved = guidance.task_snapshot('打开设置', {'say': '点开始'}, 'window', None)
        for relation in ('continue', 'aside', 'unknown', 'new'):
            host = SimpleNamespace(_request_task=saved, _task_goal='打开设置',
                                   _ai_goal='解释这个选项', _previous_tasks=[])
            GlassOverlay._apply_task_reply(host, {'task_relation': relation, 'say': '本轮回答'})
            self.assertEqual(host._task_goal, '解释这个选项' if relation == 'new' else '打开设置')
            self.assertEqual(len(host._previous_tasks), 1 if relation == 'new' else 0)
            if relation in ('aside', 'unknown'):
                self.assertEqual(host._task_reply['say'], '点开始')
                self.assertEqual(host._display_reply['say'], '本轮回答')

    def test_task_relation_is_validated_and_rendered_in_model_prompt(self):
        import msgspec
        from zhilu.llm.schemas import parse_response
        from zhilu.llm.prompts import build_grounding_prompt
        self.assertEqual(parse_response('{"found":false,"task_relation":"aside"}').task_relation, 'aside')
        with self.assertRaises(msgspec.ValidationError):
            parse_response('{"found":false,"task_relation":"guess"}')
        self.assertIn('task_relation', build_grounding_prompt('解释选项', image_size=(300,150)))

    def test_explicit_new_task_wins_over_wrong_model_classification(self):
        host = SimpleNamespace(_request_task=guidance.task_snapshot('打开设置', {}, 'window', None),
                               _task_goal='打开设置', _ai_goal='换个任务，调整音量', _previous_tasks=[])
        GlassOverlay._apply_task_reply(host, {'task_relation':'continue', 'say':'调整音量'})
        self.assertEqual(host._task_goal, '换个任务，调整音量')
        self.assertEqual(host._previous_tasks[0]['goal'], '打开设置')

    def test_inline_actions_enable_after_worker_finishes_and_hide_with_main_panel(self):
        card=InlineGuide()
        self.addCleanup(card.close)
        card.set_answer('开始','点击开始按钮',QRect(100,100,30,30),QRect(0,0,1280,720))
        card.show()
        host=SimpleNamespace(_task_goal='原任务',_task_reply={'found':True,'has_box':True},
                             _task_paused=False,_worker=object(),_selecting=False,_closing=False,
                             _inline_guide=card,_frost=0,isVisible=lambda:True)
        host._task_actions_state=lambda:GlassOverlay._task_actions_state(host)
        host._sync_inline_actions=lambda:GlassOverlay._sync_inline_actions(host)
        host._sync_inline_actions()
        self.assertFalse(card.action_buttons['done'].isEnabled())
        GlassOverlay._on_pipeline_finished(host)
        self.assertTrue(card.action_buttons['done'].isEnabled())
        host._frost=1
        host._sync_inline_actions()
        self.assertTrue(card.actions.isHidden())


if __name__ == '__main__': unittest.main()
