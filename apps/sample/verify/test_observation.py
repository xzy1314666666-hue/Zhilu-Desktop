"""后台观察以本机输入事件和比较结果为依据，不使用真实屏幕或服务。"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from zhilu_sample import pipeline
from zhilu_sample.control_evidence import CheckboxIntent, ControlPosition, DialogCheck, MenuCheck, TabCheck
from zhilu_sample.observation import HelpEvidence, ObservedFrame, task_context
from zhilu_sample.window_target import WindowRef
from zhilu_sample.overlay import GlassOverlay


SNAPSHOT = {'hwnd': 1, 'pid': 2, 'root_hwnd': 1, 'rect': [0, 0, 100, 80], 'popups': []}


def shot(image=None):
    return pipeline._capture.CaptureResult(image or Image.new('RGB', (100, 80), '#282828'),
                                           'primary', (0, 0), 1, 100)


class ObservationTest(TestCase):
    def test_window_panel_answer_keeps_native_tab_baseline_only_in_memory(self):
        worker = pipeline.GroundingWorker('核对预算', capture_scope='window', panel_reply=True)
        worker.window_snapshot = SNAPSHOT
        state = {'box': (10, 60, 35, 78), 'identity': ((1,), (2,)), 'selected': False}
        answer = {'window_snapshot': SNAPSHOT, 'found': True, 'select_tab': '预算',
                  'current_action': '切到预算表', 'action_kind': 'entry', 'action_gesture': 'click'}
        results = []
        window_record = []
        worker.ok.connect(results.append)
        with patch.object(worker, '_capture_for_request', return_value=shot()), \
             patch.object(worker, '_ask', return_value=answer), \
             patch.object(worker, '_dump', side_effect=lambda payload, _: window_record.append(dict(payload))), \
             patch('zhilu_sample.control_evidence.read_tab_state', return_value=state) as native:
            worker.run()
        native.assert_called_once()
        self.assertEqual(results[0]['control_check'], TabCheck('预算', SNAPSHOT, state))
        self.assertNotIn('control_check', window_record[0])
        self.assertNotIn('select_tab', window_record[0])

    def test_native_tab_worker_returns_state_without_screenshot_or_model(self):
        worker = pipeline.GroundingWorker('核对预算', capture_scope='window', follow_request=True)
        before = {'box': (10, 60, 35, 78), 'identity': ((1,), (2,)), 'selected': False}
        state = dict(before, selected=True)
        worker.control_check = TabCheck('预算', SNAPSHOT, before)
        results = []
        worker.ok.connect(results.append)
        with patch.object(worker, '_capture_for_request') as capture, patch.object(worker, '_ask') as model, \
             patch('zhilu_sample.control_evidence.read_tab_state', return_value=state) as native:
            worker.run()
        native.assert_called_once()
        capture.assert_not_called()
        model.assert_not_called()
        self.assertEqual(results, [{'control_state': state}])

    def test_window_answer_keeps_menu_binding_only_for_an_explicit_next_item(self):
        worker = pipeline.GroundingWorker('显示时间线', capture_scope='window', panel_reply=True)
        worker.window_snapshot = SNAPSHOT
        menu = {'opener': '视图', 'next_item': '时间线'}
        answer = {'window_snapshot': SNAPSHOT, 'found': True, 'open_menu': menu,
                  'current_action': '打开视图菜单', 'current_step_index': 1,
                  'action_kind': 'entry', 'action_gesture': 'click', 'steps': ['打开视图菜单', '点击时间线']}
        controls = [{'type': 'menuitem', 'name': '&视图', 'bbox': [100, 0, 240, 125]},
                    {'type': 'menuitem', 'name': '编辑', 'bbox': [250, 0, 390, 125]}]
        results, saved = [], []
        worker.ok.connect(results.append)
        with patch.object(worker, '_capture_for_request', return_value=shot()), \
             patch.object(worker, '_ask', return_value=dict(answer)), \
             patch.object(worker, '_dump', side_effect=lambda payload, _: saved.append(dict(payload))), \
             patch('zhilu_sample.control_evidence.read_controls', return_value=controls) as native, \
             patch('zhilu_sample.window_target.task_window_at', return_value=True):
            worker.run()
            binding = results[0]['control_check']
            self.assertIsInstance(binding, MenuCheck)
            self.assertEqual(binding.item, '时间线')
            self.assertTrue(binding.opens_at(20, 5))
            self.assertTrue(binding.contains(30, 5))
            self.assertFalse(binding.opens_at(30, 5))
            self.assertNotIn('open_menu', saved[0])
            self.assertNotIn('control_check', saved[0])
            missing = dict(answer, steps=['打开视图菜单', '查看状态栏'])
            self.assertIsNone(worker._prepare_menu_check(missing, menu, SNAPSHOT, SNAPSHOT['rect']))
            native.assert_called_once()

    def test_native_menu_worker_returns_the_location_without_capture_or_model(self):
        worker = pipeline.GroundingWorker('显示时间线', capture_scope='window', follow_request=True)
        opener = (10, 0, 24, 10)
        worker.control_check = MenuCheck('视图', '时间线', SNAPSHOT, tuple(SNAPSHOT['rect']), opener, (opener,))
        position = ControlPosition((10, 12, 60, 25), SNAPSHOT, 6)
        answers = []
        worker.ok.connect(answers.append)
        with patch.object(worker, '_capture_for_request') as capture, patch.object(worker, '_ask') as model, \
             patch('zhilu_sample.control_evidence.locate_open_menu', return_value=position) as locate:
            worker.run()
        locate.assert_called_once()
        capture.assert_not_called()
        model.assert_not_called()
        self.assertEqual(answers, [{'control_state': position}])

    def test_window_answer_prepares_an_exact_dialog_check_without_persisting_metadata(self):
        worker = pipeline.GroundingWorker('改导出设置', capture_scope='window', panel_reply=True)
        worker.window_snapshot = SNAPSHOT
        meta = {'opener':'Render…', 'title':'Rendering', 'next_item':'More options', 'role':'checkbox'}
        answer = dict(found=True, current_action='点击 Render', action_gesture='click', action_kind='entry',
                      current_step_index=1, steps=['点击 Render', '勾选 More options'], window_snapshot=SNAPSHOT,
                      open_dialog=meta)
        bounds = (10, 12, 60, 25)
        rows = [{'name':'Render','type':'button','bbox':[100, 150, 600, 312]}]
        output, saved = [], []
        worker.ok.connect(output.append)
        with patch.object(worker, '_capture_for_request', return_value=shot()), \
             patch.object(worker, '_ask', return_value=answer), \
             patch.object(worker, '_dump', side_effect=lambda payload, _: saved.append(dict(payload))), \
             patch('zhilu_sample.control_evidence.read_controls', return_value=rows) as read, \
             patch('zhilu_sample.window_target.api_instance', return_value=SimpleNamespace(top_window_at=lambda *_: 1)):
            worker.run()
        read.assert_called_once()
        self.assertEqual(output[0]['control_check'], DialogCheck('Render…', 'Rendering', 'More options',
                                                                 'checkbox', SNAPSHOT, bounds, CheckboxIntent(True)))
        self.assertNotIn('open_dialog', saved[0])
        self.assertNotIn('control_check', saved[0])

    def test_missing_opener_is_inserted_when_the_dialog_plan_starts_with_the_named_next_item(self):
        raw = ('{"found":true,"say":"先点 Render。","current_action":"点击 Render 按钮",'
               '"action_gesture":"click","action_kind":"entry","current_step_index":1,'
               '"steps":["在 Rendering 勾选 More options","查看高级参数"],'
               '"open_dialog":{"opener":"Render","title":"Rendering","next_item":"More options","role":"checkbox"}}')
        parsed, problem, _ = pipeline.GroundingWorker._parse_or_problem(raw, panel_reply=True)
        self.assertIsNone(problem)
        worker = pipeline.GroundingWorker('展开导出高级设置', capture_scope='window', panel_reply=True)
        reply = worker._shape(shot(), parsed, Mock(latency_ms=1, attempts=1, model='offline'), (100, 80))
        self.assertEqual(reply['steps'], ['点击 Render 按钮', *parsed.steps])
        self.assertEqual(reply['current_step_index'], 1)
        parsed.steps = ['查看 More options panel', '点击 Render 按钮']
        self.assertEqual(worker._shape_steps(parsed)[0], parsed.steps)
        parsed.steps = ['查看 More optionsExtra', '查看高级参数']
        self.assertEqual(worker._shape_steps(parsed)[0], parsed.steps)

    def test_checkbox_metadata_requires_the_requested_state_and_an_adjacent_known_control(self):
        worker = pipeline.GroundingWorker('查看颜色选项', capture_scope='window', panel_reply=True)
        plan = dict(current_action='点击导出', current_step_index=1,
                    steps=['点击导出', '勾选更多设置', '查找颜色范围'])
        spec = {'name':'更多设置','state':'checked','next_item':'颜色范围','next_role':'checkbox'}
        name, intent = worker._checkbox_spec(plan, spec, offset=1)
        self.assertEqual((name, intent.checked, intent.next_control), ('更多设置', True, ('checkbox','颜色范围')))
        self.assertIsNone(worker._checkbox_spec(plan, dict(spec, state='unchecked'), offset=1))
        compound = dict(plan, steps=['点击导出', '勾选更多设置，然后输入 100', '查找颜色范围'])
        self.assertIsNone(worker._checkbox_spec(compound, spec, offset=1))
        self.assertIsNone(worker._checkbox_spec(plan, spec))
        _, intent = worker._checkbox_spec(plan, dict(spec, next_item='其他区域'), offset=1)
        self.assertIsNone(intent.next_control)
        direct = dict(plan, current_action='取消勾选更多设置')
        self.assertFalse(worker._checkbox_spec(direct, dict(spec, state='unchecked'))[1].checked)

    def test_dialog_recovers_checkbox_progress_from_the_models_plain_steps(self):
        worker = pipeline.GroundingWorker('查看全色域设置', capture_scope='window', panel_reply=True)
        plan = dict(current_action='点击 Render 按钮', current_step_index=1, steps=[
            '点击 Render 按钮，打开 Rendering 对话框', '勾选 More options 复选框',
            '在展开的更多选项中找到 Render full color range',
        ])
        name, intent = worker._checkbox_spec(plan, None, offset=1, known_name='More options')
        self.assertEqual((name, intent.checked, intent.next_control), ('More options', True, ('','Render full color range')))
        self.assertIsNone(worker._checkbox_spec(plan, None, offset=1, known_name='Other options'))

    def test_panel_reply_keeps_text_plan_even_when_model_sends_unused_coordinates(self):
        raw = ('{"found":true,"say":"填姓名。","current_action":"填姓名","current_step_index":1,'
               '"bbox":[10,20,30,40],"steps":["填姓名","核对"],'
               '"visible_actions":[{"step_index":2,"action":"核对","instruction":"核对姓名。"}]}')
        parsed, problem, repaired = pipeline.GroundingWorker._parse_or_problem(raw, panel_reply=True)
        self.assertIsNone(problem)
        self.assertFalse(repaired)
        worker = pipeline.GroundingWorker('填写表单', panel_reply=True)
        result = Mock(latency_ms=50, attempts=1, model='offline')
        reply = worker._shape(shot(), parsed, result, (100, 80))
        self.assertFalse(reply['has_box'])
        self.assertEqual(reply['steps'], ['填姓名', '核对'])
        self.assertEqual(reply['visible_actions'][0]['instruction'], '核对姓名。')

    def test_identical_capture_uses_no_model_or_disk_record(self):
        previous = ObservedFrame.from_shot(shot(), SNAPSHOT)
        worker = pipeline.GroundingWorker('继续任务', capture_scope='window',
                                          follow_request=True, previous_frame=previous)
        worker.window_snapshot = SNAPSHOT
        answers = []
        worker.ok.connect(answers.append)
        with patch.object(worker, '_capture_for_request', return_value=shot()), \
             patch.object(worker, '_ask') as model, patch.object(worker, '_dump') as persist:
            worker.run()
        model.assert_not_called()
        persist.assert_not_called()
        self.assertTrue(answers[0]['observation_unchanged'])

    def test_manual_location_reuses_a_box_on_an_identical_capture(self):
        previous = ObservedFrame.from_shot(shot(), SNAPSHOT)
        worker = pipeline.GroundingWorker('指出当前操作的位置', capture_scope='window',
                                          previous_frame=previous)
        worker.window_snapshot = SNAPSHOT
        worker.reuse_location = {'has_box': True, 'rect_logical': [10, 10, 25, 20]}
        answers = []
        worker.ok.connect(answers.append)
        with patch.object(worker, '_capture_for_request', return_value=shot()), \
                patch.object(worker, '_ask') as model, patch.object(worker, '_dump') as persist:
            worker.run()
        model.assert_not_called()
        persist.assert_not_called()
        self.assertEqual(answers[0]['reused_location'], worker.reuse_location)

    def test_location_for_known_step_only_sends_current_image_and_instruction(self):
        from zhilu.llm import product_config
        action = '核对 B2 的总额'
        current = shot()
        worker = pipeline.GroundingWorker('指出位置', capture_scope='window',
                                          completed_steps=[action], task_note='旧的提问文字',
                                          context_frame=ObservedFrame.from_shot(current, SNAPSHOT))
        worker.location_action = action
        worker.window_snapshot = SNAPSHOT
        client = Mock()
        client.complete.return_value = SimpleNamespace(text=(
            '{"found":true,"current_action":"核对 B2 的总额","bbox":[0.2,0.2,0.3,0.3],"confidence":0.95}'),
            attempts=1, latency_ms=200, model='offline')
        settings = {'model': 'offline', 'base_url': 'https://offline.invalid', 'api_key': 'offline'}
        monitor = pipeline._coords.MonitorInfo('primary', pipeline._coords.Rect(0, 0, 100, 80),
                                               pipeline._coords.Rect(0, 0, 100, 80), 96, True)
        with patch.object(product_config, 'product_settings', return_value=settings), \
             patch.object(pipeline._llm, 'ModelClient', return_value=client), \
             patch('zhilu_sample.control_evidence.read_controls', return_value=[]), \
             patch.object(worker, '_primary', return_value=monitor):
            reply = worker._ask(current)
        client.complete.assert_called_once()
        self.assertIn(action, client.complete.call_args.args[0])
        self.assertNotIn('旧的提问文字', client.complete.call_args.args[0])
        self.assertEqual(client.complete.call_args.kwargs['images'], [current.image])
        self.assertTrue(reply['has_box'])

    def test_single_control_pixel_or_popup_change_is_not_filtered(self):
        before = shot()
        previous = ObservedFrame.from_shot(before, SNAPSHOT)
        changed = before.image.copy()
        changed.putpixel((99, 79), (240, 240, 240))
        self.assertFalse(previous.matches(shot(changed), SNAPSHOT, previous.image()))
        menu = dict(SNAPSHOT, popups=[{'hwnd': 3, 'rect': [0, 0, 20, 15]}])
        self.assertFalse(previous.matches(before, menu, previous.image()))
        self.assertFalse(previous.belongs_to(dict(SNAPSHOT, root_hwnd=8)))

    def test_unchanged_result_keeps_existing_plan(self):
        plan = (['current', 'next'], 0)
        worker = object()
        host = SimpleNamespace(_worker=worker, _request_epoch=3, _task_paused=False,
                               _closing=False, _page_plan=plan, _on_pipeline_ok=Mock(),
                               _sync_task_controls=Mock())
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=True):
            GlassOverlay._deliver_request(host, worker, 3, 'ok',
                                          {'window_snapshot': SNAPSHOT, 'observation_unchanged': True})
        host._on_pipeline_ok.assert_not_called()
        self.assertIs(host._page_plan, plan)

    def test_only_opted_in_task_window_operations_schedule_observation(self):
        host = SimpleNamespace(_follow_mode='off', _capture_scope='window', _task_goal='画图',
                               _follow_window_snapshot=SNAPSHOT, _dpr=1)
        with patch.object(GlassOverlay, '_queue_auto_observe') as enqueue, \
             patch('zhilu_sample.window_target.task_window_at',
                   side_effect=lambda snapshot, x, y: x < 100 and y < 80):
            GlassOverlay._observe_task_operation(host, 8, 8)
            enqueue.assert_not_called()
            host._follow_mode = 'auto'
            GlassOverlay._observe_task_operation(host, 200, 80)
            enqueue.assert_not_called()
            GlassOverlay._observe_task_operation(host, 8, 8)
            enqueue.assert_called_once_with(host, SNAPSHOT)
            enqueue.reset_mock()
            host._task_paused = True
            GlassOverlay._observe_task_operation(host, 8, 8)
            enqueue.assert_not_called()


    def test_fresh_help_returns_instruction_without_new_request(self):
        host = SimpleNamespace(_worker=None, _task_goal='保存为 PNG', _ai_goal='检查操作结果',
                               _observation_revision=8, _follow_version=2,
                               _help_cache=HelpEvidence('保存为 PNG', 8, SNAPSHOT, 'PNG 图片',
                                                        '在已展开的格式列表里选第一项。'),
                               _input_submit=Mock(), _push_ai_reply=Mock(), _sync_task_controls=Mock())
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=True):
            GlassOverlay._help_with_current_step(host)
        host._input_submit.assert_not_called()
        host._push_ai_reply.assert_called_once_with('先找「PNG 图片」。\n\n在已展开的格式列表里选第一项。',
                                                   operation_request='没找到')
        self.assertEqual(host._ai_goal, '检查操作结果')
        self.assertEqual(host._follow_version, 3)
        self.assertIsNone(host._help_cache)

    def test_help_does_not_reuse_instruction_after_unexamined_operation(self):
        host = SimpleNamespace(_worker=None, _task_goal='保存', _observation_revision=9,
                               _help_cache=HelpEvidence('保存', 8, SNAPSHOT, '', '点击保存。'),
                               _input_submit=Mock(), _push_ai_reply=Mock())
        GlassOverlay._help_with_current_step(host)
        host._push_ai_reply.assert_not_called()
        host._input_submit.assert_called_once_with('没找到', feedback='missing')

    def test_unchanged_observation_restores_freshness_for_same_evidence(self):
        frame = ObservedFrame.from_shot(shot(), SNAPSHOT)
        worker = SimpleNamespace(previous_frame=frame, observation_revision=9)
        host = SimpleNamespace(_worker=worker, _request_epoch=3, _task_paused=False, _closing=False,
                               _help_cache=HelpEvidence('保存', 8, SNAPSHOT, '', '点击保存。', frame),
                               _sync_task_controls=Mock())
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=True):
            GlassOverlay._deliver_request(host, worker, 3, 'ok',
                                          {'window_snapshot': SNAPSHOT, 'observation_unchanged': True})
        self.assertEqual(host._help_cache.revision, 9)

    def test_help_waits_for_running_background_request_and_runs_after_it(self):
        worker = SimpleNamespace(follow_request=True)
        host = SimpleNamespace(_worker=worker, _request_epoch=3, _task_paused=False, _closing=False,
                               _follow_mode='auto', _resume_pending=False,
                               _restore_after_shot=Mock(), _sync_task_controls=Mock(),
                               _task_actions_state=lambda: {'missing': True})
        host._on_pipeline_finished = lambda: setattr(host, '_worker', None)
        GlassOverlay._help_with_current_step(host)
        self.assertEqual(host._pending_help, (worker, 3))
        with patch.object(GlassOverlay, '_help_with_current_step') as help_step:
            GlassOverlay._request_finished(host, worker)
        help_step.assert_called_once_with(host)
        self.assertIsNone(host._pending_help)


    def test_recent_context_keeps_related_reference_and_skips_unverified_frames(self):
        first = ObservedFrame.from_shot(shot(), SNAPSHOT)
        unrelated = ObservedFrame.from_shot(shot(Image.new('RGB', (100, 80), '#505050')), SNAPSHOT)
        unverified = ObservedFrame.from_shot(shot(Image.new('RGB', (100, 80), '#909090')), SNAPSHOT)
        different = ObservedFrame.from_shot(shot(), dict(SNAPSHOT, root_hwnd=7))
        frames = [(first, {'state': 'advanced', 'evidence': '格式列表已展开'}),
                  (unrelated, {'state': 'unrelated', 'evidence': '误打开帮助菜单'}),
                  (unverified, {'state': 'unverified'}), (different, {'state': 'same_step'})]
        latest, reference, note = task_context(frames, WindowRef(1, 2, 1))
        self.assertIs(latest, unrelated)
        self.assertIs(reference, first)
        self.assertEqual(note, '格式列表已展开')

    def test_old_coordinate_requests_one_refresh_then_draws_only_that_result(self):
        reply = dict(window_snapshot=SNAPSHOT, rect_logical=[10, 20, 50, 20], has_box=True)
        host = SimpleNamespace(_display_reply=reply, _observation_revision=7,
                               _display_observation_revision=6, _input_submit=Mock(),
                               _on_pipeline_ok=Mock(), _sync_task_controls=Mock(),
                               _task_goal='保存 PNG', _request_epoch=2,
                               _task_paused=False, _closing=False)
        GlassOverlay._show_requested_location(host)
        host._input_submit.assert_called_once_with('指出当前操作的位置', feedback='refresh', locate=True)
        worker = SimpleNamespace(location_requested=True, observation_revision=7)
        host._worker = worker
        with patch('zhilu_sample.window_target.snapshot_valid', return_value=True), \
             patch.object(GlassOverlay, '_render_requested_location') as render:
            GlassOverlay._deliver_request(host, worker, 1, 'ok', reply)
            render.assert_not_called()
            GlassOverlay._deliver_request(host, worker, 2, 'ok', reply)
            render.assert_called_once_with(host, reply)
            render.reset_mock()
            worker.location_requested = False
            GlassOverlay._deliver_request(host, worker, 2, 'ok', reply)
            render.assert_not_called()

    def test_unverified_observation_is_remembered_without_refreshing_baseline(self):
        frame = ObservedFrame.from_shot(shot(), SNAPSHOT)
        worker = SimpleNamespace(observed_frame=frame)
        host = SimpleNamespace(_task_goal='保存')
        GlassOverlay._remember_observation(host, worker)
        self.assertEqual(len(host._task_frames), 1)
        self.assertEqual(host._task_frames[0][1]['state'], 'unverified')
        self.assertEqual(task_context(host._task_frames, WindowRef(1, 2, 1)), (None, None, ''))
        worker.observed_frame = frame
        GlassOverlay._remember_observation(host, worker, {'follow_state': 'same_step'})
        self.assertEqual(len(host._task_frames), 1)
        self.assertIs(task_context(host._task_frames, WindowRef(1, 2, 1))[0], frame)
