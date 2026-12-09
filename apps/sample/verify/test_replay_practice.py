"""从现有笔记回到原软件，验证独立完成、逐级提示与本地保存。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_screen_interactions import Host, evidence
from PyQt6.QtCore import QThread
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox
from zhilu_sample import learning_notes as notes, practice, replay_practice as replay
from zhilu_sample import screen_interactions as screens
from zhilu_sample.win32 import mousehook as mouse


class ReplayPracticeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.owner = Host()
        self.flow = screens.ScreenInteractions(self.owner)
        self.addCleanup(self.owner.close)
        self.addCleanup(self.flow.close)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.vault = Path(folder.name)
        (self.vault / '.obsidian').mkdir()
        session = notes.LearningSession('把 Coast.mpg 拖到 V2', 'Kdenlive')
        session.record('拖动素材到目标轨道', 'Coast.mpg 出现在 V2')
        self.original = notes.draft_for(self.vault, session)
        self.original.path.parent.mkdir(parents=True)
        self.original.path.write_text(self.original.text + '\n我自己的备注。\n', encoding='utf-8')
        self.recipe = notes.read_replay_recipe(self.vault, self.original.path)
        self.goal = '把 Road.mpg 拖到 V1'
        self.before, self.snapshot = evidence()
        self.after, _ = evidence(changed=True)
        self.captures = []
        self.samples = iter((self.before,))
        self.real_choose_replay = notes.choose_replay
        self.real_window_error = replay.replay_window_error
        self.real_project_key = replay.ReplayCheckWorker.project_key

        def capture(worker):
            worker.window_snapshot = self.snapshot
            self.captures.append(worker)
            return next(self.samples)

        def run(worker, apply):
            worker.ok.connect(apply)
            worker.fail.connect(lambda message: self.fail(message))
            worker.run()
            worker.deleteLater()

        for obj, name, opts in (
            (self.flow, 'target', {'return_value': self.owner._target_window}),
            (self.flow, 'start_worker', {'side_effect': run}),
            (notes, 'choose_replay', {'return_value': (self.recipe, self.goal)}),
            (practice.GroundingWorker, '_capture_for_request', {'new': capture}),
            (replay, 'snapshot_valid', {'return_value': True}),
            (replay, 'replay_window_error', {'return_value': ''}),
            (replay.ReplayCheckWorker, 'project_key', {'return_value': 'test-project'}),
            (replay, 'client_animations_enabled', {'return_value': True}),
            (replay, 'key_down', {'return_value': False}),
            (replay, 'read_controls', {'return_value': []}),
            (screens, 'capture_contains', {'return_value': True}),
        ):
            stub = patch.object(obj, name, **opts)
            stub.start()
            self.addCleanup(stub.stop)

    def test_notes_with_previous_evidence_label_can_still_be_used_for_replay(self):
        current = self.original.path.read_text(encoding='utf-8')
        self.assertIn('- 核实依据：', current)
        self.original.path.write_text(current.replace('- 核实依据：', '- 画面对照：'), encoding='utf-8')
        self.assertEqual(notes.read_replay_recipe(self.vault, self.original.path), self.recipe)

    def test_verified_replay_task_is_visible_in_note_and_prefills_the_editable_goal(self):
        suggested = '把 Coast.mpg 拖到 V1 视频轨道'
        self.assertIn(f'> {suggested}', self.original.text)
        self.assertLess(self.original.text.index('下次先试这道题'), self.original.text.index('最短复现步骤'))
        owner = SimpleNamespace(SETTINGS_ORG='test', SETTINGS_APP='replay', content=None)
        with patch('PyQt6.QtCore.QSettings', return_value=SimpleNamespace(value=lambda *args, **kw: str(self.vault))), \
             patch.object(QFileDialog, 'getOpenFileName', return_value=(str(self.original.path), 'Markdown')), \
             patch.object(QInputDialog, 'getText', return_value=(self.goal, True)) as dialog:
            self.assertEqual(self.real_choose_replay(owner), (self.recipe, self.goal))
            self.assertEqual(dialog.call_args.kwargs['text'], suggested)
            dialog.return_value = (suggested, False)
            self.assertIsNone(self.real_choose_replay(owner))

    def test_replay_suggestions_require_evidence_for_the_original_task(self):
        search = notes.LearningSession('查找 SUM', 'LibreOffice Calc')
        search.record('点击查找输入框，输入 SUM', '结果列表显示「SUM」。')
        self.assertIn('> 查找 AVERAGE', search.note())
        self.assertEqual(notes.replay_suggestion('LibreOffice Calc', '查找 SUM', []), '')
        self.assertEqual(notes.replay_suggestion('LibreOffice Calc', '插入 SUM 函数', search.verified), '')
        self.assertEqual(notes.replay_suggestion('Kdenlive', '把 Coast.mpg 拖到 V2',
                                                [('解锁轨道', 'V2 已解锁')]), '')

    def test_empty_replay_vault_explains_how_to_get_a_first_note(self):
        owner = SimpleNamespace(SETTINGS_ORG='test', SETTINGS_APP='replay', content=None)
        fresh = self.vault / '新库'
        (fresh / '.obsidian').mkdir(parents=True)
        with patch('PyQt6.QtCore.QSettings', return_value=SimpleNamespace(value=lambda *args, **kw: '')), \
                patch.object(notes, 'pick_vault', return_value=str(fresh)) as pick, \
                patch.object(QFileDialog, 'getOpenFileName', return_value=('', '')) as open_file, \
                patch.object(QMessageBox, 'information') as info:
            self.assertIsNone(self.real_choose_replay(owner))
            pick.assert_called_once_with(owner)
            open_file.assert_not_called()
            self.assertIn('先完成一次练习', info.call_args.args[-1])
            self.assertFalse((fresh / notes.FOLDER).exists())

    def test_replay_reselects_a_moved_vault_and_respects_cancel(self):
        owner = SimpleNamespace(SETTINGS_ORG='test', SETTINGS_APP='replay', content=None)
        stale = self.vault / '已移动'
        with patch('PyQt6.QtCore.QSettings', return_value=SimpleNamespace(value=lambda *args, **kw: str(stale))), \
                patch.object(notes, 'pick_vault', side_effect=('', str(self.vault))) as pick, \
                patch.object(QMessageBox, 'information') as info, \
                patch.object(QFileDialog, 'getOpenFileName', return_value=(str(self.original.path), 'Markdown')) as open_file, \
                patch.object(QInputDialog, 'getText', return_value=(self.goal, True)):
            self.assertIsNone(self.real_choose_replay(owner))
            open_file.assert_not_called()
            self.assertIn('重新选择', info.call_args.args[-1])
            self.assertEqual(self.real_choose_replay(owner), (self.recipe, self.goal))
            self.assertEqual(pick.call_count, 2)
            self.assertEqual(Path(open_file.call_args.args[2]), self.vault / notes.FOLDER)

    def test_replay_result_opens_original_steps_and_prompts_for_a_new_condition(self):
        session = notes.LearningSession(self.goal, self.recipe.application,
                                         replay=notes.ReplayReport(self.recipe, verified=True))
        result = notes.draft_for(self.vault, session)
        self.assertTrue(notes.write_note(result))
        original_text = self.original.path.read_text(encoding='utf-8')
        self.assertEqual(notes.read_replay_recipe(self.vault, result.path), self.recipe)
        owner = SimpleNamespace(SETTINGS_ORG='test', SETTINGS_APP='replay', content=None)
        new_goal = '把 River.mpg 拖到 V1'
        with patch('PyQt6.QtCore.QSettings', return_value=SimpleNamespace(value=lambda *args, **kw: str(self.vault))), \
             patch.object(QFileDialog, 'getOpenFileName', return_value=(str(result.path), 'Markdown')), \
             patch.object(QInputDialog, 'getText', return_value=(new_goal, True)) as dialog:
            self.assertEqual(self.real_choose_replay(owner), (self.recipe, new_goal))
            self.assertIn('写下这次想换的素材', dialog.call_args.args[2])
            self.assertEqual(dialog.call_args.kwargs['text'], '')
        self.assertEqual(self.original.path.read_text(encoding='utf-8'), original_text)
        self.assertEqual(self.captures, [])

        link = self.original.path.relative_to(self.vault).with_suffix('').as_posix()
        self_link = result.path.relative_to(self.vault).with_suffix('').as_posix()
        for replacement in (self_link, '../无关笔记', '指路学习/已移走的原笔记'):
            with self.subTest(replacement=replacement):
                result.path.write_text(result.text.replace(f'[[{link}]]', f'[[{replacement}]]'), encoding='utf-8')
                with self.assertRaises(ValueError):
                    notes.read_replay_recipe(self.vault, result.path)

    def test_incomplete_note_finds_the_latest_verified_supplement_for_the_same_goal(self):
        import os

        learned = notes.LearningSession('切到预算工作表', 'LibreOffice Calc')
        learned.record('点击预算标签', '当前是「概览」。切到预算后再核对。', blocked=True)
        original = notes.draft_for(self.vault, learned)
        self.assertTrue(notes.write_note(original))
        user_text = original.text + '\n我想明天复练。\n'
        original.path.write_text(user_text, encoding='utf-8')
        with self.assertRaises(ValueError):
            notes.read_replay_recipe(self.vault, original.path)

        learned.record('点击预算标签', '已切到「预算」。')
        first = notes.draft_for(self.vault, learned)
        self.assertTrue(notes.write_note(first))
        os.utime(first.path, (100, 100))
        learned.record('确认表内明细显示', '第一个数据行已显示。')
        newest = notes.draft_for(self.vault, learned)
        self.assertTrue(notes.write_note(newest))
        os.utime(newest.path, (200, 200))
        unrelated = newest.path.with_name(original.path.stem + ' 补记 ffffffff.md')
        unrelated.write_text(newest.text.replace('切到预算工作表', '切到别的工作表'), encoding='utf-8')
        os.utime(unrelated, (300, 300))
        missing_link = newest.path.with_name(original.path.stem + ' 补记 eeeeeeee.md')
        missing_link.write_text(newest.text.split('\n原学习笔记 [[')[0], encoding='utf-8')
        os.utime(missing_link, (400, 400))

        recipe = notes.read_replay_recipe(self.vault, original.path)
        self.assertEqual(recipe.path, newest.path)
        self.assertIn('第一个数据行已显示。', recipe.evidence)
        self.assertEqual(original.path.read_text(encoding='utf-8'), user_text)
        owner = SimpleNamespace(SETTINGS_ORG='test', SETTINGS_APP='replay', content=None)
        with patch('PyQt6.QtCore.QSettings', return_value=SimpleNamespace(value=lambda *args, **kw: str(self.vault))), \
             patch.object(QFileDialog, 'getOpenFileName', return_value=(str(original.path), 'Markdown')), \
             patch.object(QInputDialog, 'getText', return_value=('切到明细工作表', True)) as dialog:
            self.assertEqual(self.real_choose_replay(owner), (recipe, '切到明细工作表'))
            self.assertIn('已找到后来核实的补记', dialog.call_args.args[2])
        self.assertEqual(self.captures, [])

    def test_new_replay_waits_for_the_right_application_without_reselecting_the_note(self):
        from zhilu_sample.window_target import WindowRef
        wrong = WindowRef(11, 21)
        right = self.owner._target_window
        current = [wrong]
        api = SimpleNamespace(executable=lambda pid: 'kdenlive.exe' if pid == right.pid else 'obsidian.exe')
        with patch.object(replay, 'replay_window_error', wraps=self.real_window_error), \
             patch.object(replay, 'api_instance', return_value=api), \
             patch.object(replay, 'target_rect', return_value=(20, 30, 320, 230)), \
             patch.object(self.flow, 'target', side_effect=lambda: current[0]), \
             patch.object(practice, 'ModelClient') as model:
            self.flow.begin('replay')
            selected = self.flow.replay
            self.assertIn('这篇笔记来自「Kdenlive」', self.flow.card.message.text())
            self.assertEqual(self.flow.card.check_replay.text(), '已切回，开始复练')
            self.flow.card.check_replay.click()
            self.assertFalse(self.captures)
            current[0] = right
            self.flow.card.check_replay.click()
            self.assertIs(self.flow.replay, selected)
            self.assertEqual(selected.target, right)
            self.assertEqual(len(self.captures), 1)
            self.assertEqual(self.flow.card.check_replay.text(), '核对结果')
            notes.choose_replay.assert_called_once()
            model.assert_not_called()

    def test_calc_does_not_accept_writer_using_the_same_executable(self):
        target = self.owner._target_window
        api = SimpleNamespace(executable=lambda pid: 'soffice.bin', title=lambda hwnd: '练习 - LibreOffice Writer')
        with patch.object(replay, 'api_instance', return_value=api), \
             patch.object(replay, 'target_rect', return_value=(20, 30, 320, 230)):
            self.assertIn('当前窗口是其他软件', self.real_window_error(target, 'LibreOffice Calc'))
            api.title = lambda hwnd: '练习 - LibreOffice Calc'
            self.assertEqual(self.real_window_error(target, 'LibreOffice Calc'), '')

    def test_named_track_replay_uses_observed_tracks_and_requires_an_empty_start(self):
        worker = replay.ReplayCheckWorker('把 Coast.mpg 从 Kdenlive 项目素材库拖到 V2 视频轨道',
                                          None, self.flow, before=(self.before, self.snapshot), application='Kdenlive')
        worker.window_snapshot = self.snapshot
        self.assertEqual(worker.track_goal, ('Coast.mpg', 'V2'))
        replies = [
            ({'before_target': 'absent', 'after_tracks': ['V1'], 'target_locked': False}, False, '在 V1'),
            ({'before_target': 'absent', 'after_tracks': [], 'target_locked': True}, False, 'V2 轨道已锁定'),
            ({'before_target': 'unclear', 'after_tracks': ['V2'], 'timeline_view': 'same'}, False, '开始时的状态还无法核实'),
            ({'before_target': 'present', 'after_tracks': ['V2']}, False, '开始时'),
            ({'before_target': 'absent', 'after_tracks': ['V2'], 'timeline_view': 'changed'}, False, '时间线显示的时段变了'),
            ({'before_target': 'unclear', 'after_tracks': [], 'timeline_view': 'changed'}, False, '时间线显示的时段变了'),
            ({'before_target': 'absent', 'after_tracks': ['V2'], 'timeline_view': 'unclear'}, False, '请露出轨道上方的时间刻度'),
            ({'before_target': 'absent', 'after_tracks': ['V2']}, False, '请露出轨道上方的时间刻度'),
            ({'before_target': 'absent', 'after_tracks': ['V2'], 'timeline_view': 'same'}, True, '已出现在 V2'),
        ]
        for provider_reply, expected, phrase in replies:
            with self.subTest(provider_reply=provider_reply), patch.object(worker, 'model_response', return_value=provider_reply) as model:
                answer = worker._ask_model(*worker._ask(self.after)['model_check'])
                self.assertEqual(answer['verified'], expected)
                self.assertIn(phrase, answer['observed'])
                self.assertEqual(bool(answer.get('obstacle')), phrase in ('在 V1', 'V2 轨道已锁定'))
                if answer.get('obstacle'):
                    self.assertNotIn('先解锁', answer['observed'])
                    self.assertNotIn('把它移到', answer['observed'])
                worker.previous = answer
                self.assertEqual(worker._ask(self.after)['observed'], answer['observed'])
                model.assert_called_once()
                worker.previous = None

        session = replay.ReplayPractice(self.flow, self.recipe, worker.goal, self.owner._target_window)
        session.before = (self.before, self.snapshot)
        observations = iter(({'verified': False, 'observed': 'V2 轨道已锁定。', 'obstacle': True},
                             {'verified': True, 'observed': '「Coast.mpg」已出现在 V2。'}))
        with patch.object(self.flow, 'start_worker', side_effect=lambda _, apply: apply(
                 dict(next(observations), snapshot=self.snapshot))):
            session.check()
            session.check()
        self.assertTrue(session.report.verified)
        note = session.session.note()
        self.assertIn('已出现在 V2', note)
        self.assertIn('V2 轨道已锁定', note)

    def test_search_replay_requires_new_query_and_a_visible_result(self):
        from dataclasses import replace
        recipe = replace(self.recipe, steps=('点「查找」输入框，输入 SUM。',),
                         evidence=('结果列表显示「SUM」。',))
        self.assertIsNone(replay.replay_search(recipe, '查找 SUM'))
        self.assertIsNone(replay.replay_search(replace(recipe, evidence=('用户说已完成。',)), '查找 AVERAGE'))
        selection = replay.ReplayPractice(self.flow, recipe, '查找 AVERAGE', self.owner._target_window)
        target = SimpleNamespace(visible=lambda: True)
        observations = iter([('match', target), ('different', None), ('partial', target), ('match', target)])

        def respond(_, apply):
            state, result = next(observations)
            apply({'snapshot': self.snapshot, 'observation': SimpleNamespace(state=state, result=result)})

        with patch.object(self.flow, 'start_worker', side_effect=respond), \
             patch.object(self.flow, 'ready', return_value=True), \
             patch.object(self.flow, 'capture') as capture, \
             patch.object(practice, 'ModelClient') as model:
            selection.prepare()
            self.assertIn('清空后', self.flow.card.message.text())
            self.assertFalse(selection.report.verified)
            selection.check()
            selection.check()
            self.assertFalse(selection.report.verified)
            self.assertIn('当前查找词与这次目标不同', self.flow.card.message.text())
            self.assertNotIn('输入 AVERAGE', self.flow.card.message.text())
            self.assertEqual(selection.report.hints, {})
            selection.check()
            self.assertTrue(selection.report.verified)
            self.assertIn('独立完成', self.flow.card.message.text())
            self.assertIn('控件核实', selection.session.note())
            self.assertIn('当前查找词与这次目标不同', selection.session.note())
            capture.assert_not_called()
            model.assert_not_called()

    def test_quoted_chinese_search_replay_uses_verified_result_list(self):
        from dataclasses import replace
        recipe = replace(self.recipe, application='LibreOffice Calc', goal='查找 SUM',
                         steps=('点「查找」输入框，输入 SUM。',), evidence=('结果列表显示「SUM」。',))
        self.assertEqual(replay.replay_search(recipe, '查找「海岸」'), ('查找', '海岸'))
        self.assertEqual(replay.replay_search(recipe, '搜索“山谷  湖泊”。'), ('查找', '山谷  湖泊'))
        self.assertIsNone(replay.replay_search(recipe, '查找「海岸」并导出'))
        self.assertIsNone(replay.replay_search(recipe, '查找「  」'))
        self.assertIsNone(replay.replay_search(recipe, '查找「海\n岸」'))
        self.assertIsNone(replay.replay_search(recipe, '查找「\n海岸」'))
        with patch.object(notes, 'choose_replay', return_value=(recipe, '搜索「sum」')), \
             patch.object(self.flow, 'capture') as capture:
            self.flow.begin('replay')
            self.assertIn('这个查找词已经练过', self.flow.card.message.text())
            capture.assert_not_called()

    def test_workbook_replay_requires_a_new_selection_and_records_only_revealed_hints(self):
        current = notes.LearningSession('切到预算工作表')
        current.record('点击底部的预算标签', '已切到「预算」。')
        draft = notes.draft_for(self.vault, current)
        notes.write_note(draft)
        recipe = notes.read_replay_recipe(self.vault, draft.path)
        self.assertIn('从当前工作簿选一张其他表', draft.text)
        with patch.object(notes, 'choose_replay', return_value=(recipe, '切换到「预算」工作表')):
            self.flow.begin('replay')
            self.assertIn('已经练过', self.flow.card.message.text())
        target = self.owner._target_window
        tab = {'box': (45, 216, 110, 240), 'identity': ((11,), (22,)),
               'active_name': '预算', 'selected': False}
        wrongly_selected = dict(tab, active_name='总览')
        api = SimpleNamespace(title=lambda _: '示例 - LibreOffice Calc', owned_popups=lambda _: [])

        for use_hints in (False, True):
            with self.subTest(use_hints=use_hints):
                self.flow.dismiss()
                states = [dict(tab, selected=True), tab, wrongly_selected]
                if use_hints:
                    states.extend((wrongly_selected, wrongly_selected))
                states.append(dict(tab, selected=True))
                with patch.object(notes, 'choose_replay', return_value=(recipe, '切到明细工作表')), \
                     patch.object(replay, 'api_instance', return_value=api), \
                     patch.object(replay, 'target_rect', return_value=self.snapshot['rect']), \
                     patch.object(replay, 'read_tab_state', side_effect=states) as read, \
                     patch.object(self.flow, 'capture') as capture, \
                     patch.object(self.owner, '_confirm_cloud_use') as consent, \
                     patch.object(practice, 'ModelClient') as model:
                    self.flow.begin('replay')
                    drill = self.flow.replay
                    self.assertEqual(drill.target, target)
                    self.assertIn('先切到另一张表', self.flow.card.message.text())
                    self.assertFalse(drill.report.verified)
                    self.flow.card.check_replay.click()
                    self.assertEqual(self.flow.card.message.text(), '切到明细工作表')
                    self.assertFalse(self.flow.drawing.isVisible())
                    self.flow.card.check_replay.click()
                    self.assertIn('当前是「总览」', self.flow.card.message.text())
                    self.assertFalse(drill.report.verified)
                    if use_hints:
                        self.flow.card.next_step.click()
                        self.assertEqual(self.flow.card.next_step.text(), '查看动作提示')
                        self.flow.card.next_step.click()
                        self.assertIn('点击「明细」工作表标签', self.flow.card.message.text())
                        self.flow.card.next_step.click()
                        self.assertIn('原位演示中', self.flow.card.message.text())
                    self.flow.card.check_replay.click()
                    self.assertTrue(drill.report.verified)
                    self.assertIn('使用提示后完成' if use_hints else '独立完成', self.flow.card.message.text())
                    self.assertEqual(drill.report.hints, {'点击「明细」工作表标签。': 3} if use_hints else {})
                    self.assertIn('控件核实：已切到「明细」。', drill.session.note())
                    self.assertEqual('## 在哪一步求助' in drill.session.note(), use_hints)
                    self.assertEqual(read.call_count, len(states))
                    capture.assert_not_called()
                    consent.assert_not_called()
                    model.assert_not_called()
                notes.write_note(notes.draft_for(self.vault, drill.session))

    def test_unavailable_search_waits_for_local_retry_or_explicit_screen_choice(self):
        from dataclasses import replace

        recipe = replace(self.recipe, application='LibreOffice Calc', goal='查找 SUM',
                         steps=('点「查找」输入框，输入 SUM。',), evidence=('结果列表显示「SUM」。',))
        for use_screen in (False, True):
            with self.subTest(use_screen=use_screen):
                drill = replay.ReplayPractice(self.flow, recipe, '查找 AVERAGE', self.owner._target_window)
                observations = iter((None, SimpleNamespace(state='different')))

                def observe(_, complete):
                    complete({'snapshot': self.snapshot, 'observation': next(observations)})

                with patch.object(self.flow, 'start_worker', side_effect=observe), \
                     patch.object(self.flow, 'ready', return_value=True), \
                     patch.object(self.flow, 'capture', side_effect=lambda _, done: done((self.before, self.snapshot))) as capture, \
                     patch.object(self.owner, '_confirm_cloud_use', return_value=False) as consent, \
                     patch.object(practice, 'ModelClient') as model:
                    drill.prepare()
                    self.assertIsNone(drill.before)
                    self.assertEqual(self.flow.card.next_step.text(), '改用画面核对')
                    self.assertEqual(self.flow.card.check_replay.text(), '重新准备')
                    capture.assert_not_called()
                    consent.assert_not_called()
                    if use_screen:
                        drill.hint()
                        capture.assert_not_called()
                        self.assertIsNotNone(drill.local_search)
                        consent.return_value = True
                        drill.hint()
                        capture.assert_called_once()
                        self.assertIsNone(drill.local_search)
                        self.assertIs(drill.before[0], self.before)
                    else:
                        drill.check()
                        self.assertIsNone(drill.before[0])
                        self.assertIsNotNone(drill.local_search)
                        capture.assert_not_called()
                        consent.assert_not_called()
                    self.assertEqual(self.flow.card.check_replay.text(), '核对结果')
                    self.assertFalse(drill.report.verified)
                    model.assert_not_called()

    def test_independent_replay_starts_without_hints_and_saves_a_linked_result(self):
        self.samples = iter((self.before, self.after))
        with patch.object(practice, 'ModelClient') as client:
            client.return_value.complete.return_value = SimpleNamespace(
                text='{"before_target":"absent","after_tracks":["V1"],"timeline_view":"same","target_locked":false}')
            self.flow.begin('replay')
            self.assertEqual(self.flow.card.message.text(), self.goal)
            self.assertEqual(self.flow.card.next_step.text(), '查看位置提示')
            self.assertFalse(self.flow.drawing.isVisible())
            client.assert_not_called()
            self.flow.card.check_replay.click()
            session = self.flow.replay.session
            self.assertIn('独立完成', self.flow.card.message.text())
            self.assertEqual(len(self.captures), 2)
            self.assertEqual(client.return_value.complete.call_count, 1)
            self.assertFalse(self.flow.timer.isActive())
            self.assertFalse(self.flow.card.check_replay.isVisible())

        with patch.object(notes, 'export_session', side_effect=lambda _, saved: notes.write_note(
                notes.draft_for(self.vault, saved))) as export:
            self.flow.card.finish_step.click()
            export.assert_called_once_with(self.owner, session)
        draft = notes.draft_for(self.vault, session)
        self.assertIn('本轮未使用指路提示', draft.path.read_text(encoding='utf-8'))
        self.assertIn('原学习笔记 [[', draft.path.read_text(encoding='utf-8'))
        self.assertIn('我自己的备注。', self.original.path.read_text(encoding='utf-8'))
        self.assertEqual(self.flow.mode, '')

    def test_replay_project_change_in_same_window_stops_capture_and_ignores_late_result(self):
        captions = ['海岸练习 / 1080p — Kdenlive']
        api = SimpleNamespace(title=lambda _: captions[0])
        self.samples = iter((self.before, self.after))
        with patch.object(replay, 'api_instance', return_value=api), \
             patch.object(replay.ReplayCheckWorker, 'project_key', side_effect=self.real_project_key), \
             patch.object(self.owner, '_confirm_cloud_use', return_value=True) as consent, \
             patch.object(practice, 'ModelClient') as model:
            model.return_value.complete.return_value = SimpleNamespace(text=json.dumps(
                {'before_target': 'absent', 'after_tracks': ['V1'], 'timeline_view': 'same'}))
            self.flow.begin('replay')
            active = self.flow.replay
            self.assertTrue(active.before[1]['replay_project'])
            self.assertEqual(len(self.captures), 1)
            captions[0] = '另一个工程 / 1080p — Kdenlive'
            self.flow.card.check_replay.click()
            self.assertIn('切回开始复练时的工程', self.flow.card.message.text())
            self.flow.card.next_step.click()
            self.assertFalse(active.current_reply({'snapshot': self.snapshot}, active.revision))
            self.assertEqual(len(self.captures), 1)
            consent.assert_not_called()
            model.assert_not_called()

            captions[0] = '海岸练习 */ 1080p — Kdenlive'
            self.flow.card.check_replay.click()
            self.assertTrue(active.report.verified)
            self.assertEqual(len(self.captures), 2)
            model.return_value.complete.assert_called_once()

    def test_track_replay_checks_preview_and_scroll_locally_before_asking_for_drop(self):
        start = {'box': (30, 156, 190, 254), 'track': (40, 180, 56, 194),
                 'ruler': ((60, '00:00:00:00'), (120, '00:00:01:00'))}
        scrolled = dict(start, ruler=((60, '00:00:06:00'), (120, '00:00:07:00')))
        wrong = evidence(color='#00a05a')[0]
        preview = evidence(color='#00a05a')[0]
        preview.image.putpixel((310, 20), (3, 13, 23))
        self.samples = iter((self.before, self.after, evidence(color='#421137')[0], wrong, preview,
                             evidence(color='#453da4')[0]))
        with patch.object(replay, 'read_controls', side_effect=([start], [start], [scrolled], [start], [start], [start])), \
             patch.object(practice, 'ModelClient') as client:
            client.return_value.complete.side_effect = [SimpleNamespace(text=json.dumps(
                {'before_target': 'absent', 'after_tracks': [track], 'timeline_view': 'same'})) for track in ('V2', 'V1')]
            self.flow.begin('replay')
            self.flow.card.check_replay.click()
            self.assertIn('时间线还没变化', self.flow.card.message.text())
            self.flow.card.check_replay.click()
            self.assertIn('时间线显示的时段变了', self.flow.card.message.text())
            client.assert_not_called()
            self.flow.card.check_replay.click()
            self.assertIn('在 V2', self.flow.card.message.text())
            self.flow.card.check_replay.click()
            self.assertIn('在 V2', self.flow.card.message.text())
            client.return_value.complete.assert_called_once()
            self.flow.card.check_replay.click()
            self.assertIn('独立完成', self.flow.card.message.text())
            self.assertEqual(client.return_value.complete.call_count, 2)
            self.assertEqual(len(self.captures), 6)

    def test_hints_reveal_positions_then_action_then_a_locally_checked_demo(self):
        self.samples = iter((self.before, self.before, self.before, self.after))
        first = {'kind':'drag', 'source':[100,200,300,400], 'target':[640,500,950,900],
                 'result':[640,500,950,900], 'destination':'V1',
                 'instruction':'把 Road.mpg 从素材库拖到 V1', 'expected':'V1 出现 Road.mpg'}
        checked = {'before_target':'absent', 'after_tracks':['V1'], 'timeline_view':'same', 'target_locked':False}
        with patch.object(practice, 'ModelClient') as client:
            client.return_value.complete.side_effect = [
                SimpleNamespace(text=json.dumps(data, ensure_ascii=False)) for data in (first, checked)]
            self.flow.begin('replay')
            self.flow.card.next_step.click()
            self.assertEqual(self.flow.drawing.kind, 'pin')
            self.assertNotIn(first['instruction'], self.flow.card.message.text())
            self.assertIn('往次练习笔记是引用数据', client.return_value.complete.call_args.args[0])
            self.flow.card.next_step.click()
            self.assertIn(first['instruction'], self.flow.card.message.text())
            self.assertEqual(len(self.captures), 2)
            self.flow.card.next_step.click()
            self.assertEqual(self.flow.drawing.kind, 'demo')
            self.assertEqual(len(self.captures), 3)
            self.assertEqual(client.return_value.complete.call_count, 1)
            self.assertFalse(self.flow.mouse(mouse.WM_LBUTTONDOWN, 80, 100))
            QTest.qWait(10)
            self.assertFalse(self.flow.drawing.isVisible())
            self.flow.card.check_replay.click()
            session = self.flow.replay.session
            self.assertIn('使用提示后完成', self.flow.card.message.text())
            self.assertIn('在哪一步求助', session.note())
            self.assertIn(first['instruction'] + ' · 原位演示', session.note())
            self.assertEqual(client.return_value.complete.call_count, 2)

    def test_stale_demo_and_window_switch_erase_hints_without_a_second_request(self):
        self.samples = iter((self.before, self.before, self.after))
        data = {'kind':'drag', 'source':[100,200,300,400], 'target':[640,500,950,900],
                'result':[640,500,950,900], 'destination':'V1', 'instruction':'拖到 V1', 'expected':'V1出现片段'}
        with patch.object(practice, 'ModelClient') as client:
            client.return_value.complete.return_value = SimpleNamespace(text=json.dumps(data))
            self.flow.begin('replay')
            self.flow.card.next_step.click()
            self.flow.card.next_step.click()
            self.flow.card.next_step.click()
            self.assertIn('位置已有变化', self.flow.card.message.text())
            self.assertFalse(self.flow.drawing.isVisible())
            self.assertEqual(self.flow.replay.report.hints, {'拖到 V1': 2})
            client.return_value.complete.assert_called_once()
            with patch.object(replay, 'snapshot_valid', return_value=False):
                self.flow.tick()
            self.assertFalse(self.flow.card.isVisible())
            self.assertIsNone(self.flow.replay)
            self.assertFalse(self.flow.timer.isActive())

    def test_double_click_demo_shows_two_presses_then_escape_closes_it(self):
        self.samples = iter((self.before, self.before, self.before, self.before))
        data = {'kind':'double_click', 'source':[100,200,300,400], 'result':[640,500,950,900],
                'instruction':'双击素材', 'expected':'右侧出现预览'}
        with patch.object(practice.PracticeWorker, 'model_response', return_value=data) as model, \
                patch.object(replay.time, 'monotonic', return_value=100.0) as clock:
            self.flow.begin('replay')
            self.flow.card.next_step.click()
            self.flow.card.next_step.click()
            self.assertIn('右侧出现预览', self.flow.card.message.text())
            self.assertTrue(self.flow.card.examples[0][1].isVisible())
            self.flow.card.next_step.click()
            for moment, cue in ((.40, '左键第 1 下'), (.73, '左键第 2 下')):
                clock.return_value = 100 + moment
                self.flow.tick()
                self.assertEqual(self.flow.drawing.practice[-1][0][1], cue)
            self.assertEqual(len(self.captures), 3)
            model.assert_called_once()
            self.assertEqual(self.flow.card.next_step.text(), '停止演示')
            self.flow.card.next_step.click()
            self.assertFalse(self.flow.drawing.isVisible())
            self.assertEqual(self.flow.card.next_step.text(), '再看演示')
            self.assertEqual(len(self.captures), 3)
            with patch.object(replay, 'client_animations_enabled', return_value=False):
                self.flow.card.next_step.click()
            clock.return_value += .73
            self.flow.tick()
            self.assertEqual(self.flow.drawing.practice[-1][0][1], '左键双击')
            self.assertEqual(len(self.captures), 4)
            model.assert_called_once()
            with patch.object(replay, 'key_down', return_value=True):
                self.flow.tick()
            self.assertFalse(self.flow.drawing.isVisible())
            self.assertFalse(self.flow.card.isVisible())
            self.assertIsNone(self.flow.replay)

    def test_replay_only_asks_for_consent_after_local_comparison_needs_model(self):
        self.samples = iter((self.before, self.before, self.after, self.after, self.after))
        with patch.object(self.owner, '_confirm_cloud_use', side_effect=(False, True)) as consent, \
             patch.object(practice, 'ModelClient') as model:
            model.return_value.complete.return_value = SimpleNamespace(text=json.dumps(
                {'before_target': 'absent', 'after_tracks': ['V2'], 'timeline_view': 'same'}))
            self.flow.begin('replay')
            self.flow.card.check_replay.click()
            self.assertIn('仍是复练开始时的画面', self.flow.card.message.text())
            consent.assert_not_called()
            self.flow.card.check_replay.click()
            self.assertIn('未发送画面', self.flow.card.message.text())
            model.assert_not_called()
            self.flow.card.check_replay.click()
            self.assertIn('在 V2', self.flow.card.message.text())
            self.flow.card.check_replay.click()
            self.assertIn('在 V2', self.flow.card.message.text())
            self.assertEqual(consent.call_count, 2)
            self.assertEqual(len(self.captures), 5)
            model.return_value.complete.assert_called_once()

    def test_threaded_cloud_check_uses_the_local_frame_only_if_still_current(self):
        self.samples = iter((self.before, self.after, self.after))

        def wait_until(condition):
            for _ in range(150):
                if condition():
                    return
                QTest.qWait(10)
            self.fail('未收到核对反馈')

        def approve(_):
            self.assertEqual(QThread.currentThread(), self.app.thread())
            if consent.call_count == 1:
                self.flow.replay.mouse(mouse.WM_LBUTTONDOWN)
            return True

        start_worker = screens.ScreenInteractions.start_worker.__get__(self.flow)
        with patch.object(self.flow, 'start_worker', new=start_worker), \
             patch.object(self.owner, '_confirm_cloud_use', side_effect=approve) as consent, \
             patch.object(practice, 'ModelClient') as model:
            model.return_value.complete.return_value = SimpleNamespace(text=json.dumps(
                {'before_target': 'absent', 'after_tracks': ['V1'], 'timeline_view': 'same'}))
            self.flow.begin('replay')
            wait_until(lambda: self.flow.replay.before is not None)
            self.flow.card.check_replay.click()
            wait_until(lambda: '刚才又做了操作' in self.flow.card.message.text())
            model.assert_not_called()
            self.flow.card.check_replay.click()
            wait_until(lambda: self.flow.replay.report.verified)
            self.assertEqual(len(self.captures), 3)
            model.return_value.complete.assert_called_once()

    def test_no_visible_change_skips_model_and_repeat_checks_reuse_the_same_evidence(self):
        worker = replay.ReplayCheckWorker(self.goal, None, self.flow, before=(self.before, self.snapshot))
        worker.window_snapshot = self.snapshot
        with patch.object(practice, 'ModelClient') as client:
            self.assertFalse(worker._ask(self.before)['verified'])
            client.assert_not_called()
            client.return_value.complete.return_value = SimpleNamespace(
                text='{"before_incomplete":false,"after_completed":true,"observed":"目标此前已出现"}')
            result = worker._ask_model(*worker._ask(self.after)['model_check'])
            self.assertFalse(result['verified'])
            worker.previous = result
            self.assertFalse(worker._ask(self.after)['verified'])
            client.return_value.complete.assert_called_once()

    def test_unapproved_markdown_and_same_goal_do_not_start_capture(self):
        outside = self.vault / '随手记.md'
        outside.write_text(self.original.text, encoding='utf-8')
        with self.assertRaises(ValueError):
            notes.read_replay_recipe(self.vault, outside)
        with patch.object(notes, 'choose_replay', return_value=(self.recipe, self.recipe.goal)):
            self.flow.begin('replay')
        self.assertEqual(self.flow.mode, '')
        self.assertFalse(self.captures)
