"""代办控制规则；使用假采集和假输入，不操作真实桌面。"""
from dataclasses import replace
from pathlib import Path
import sys
from unittest.mock import Mock
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zhilu_sample.delegation import Action, Delegation, Observation, IMPORTANT


def click(**changes):
    return replace(Action('click', '点击设置', target='设置', risk='ordinary',
                          box=(.1,.2,.3,.4),subject='测试对象'), **changes)


def view(action=None, **changes):
    return replace(Observation('window-1', 'frame-1', '当前操作说明', action), **changes)


class DelegationTest(unittest.TestCase):
    def setUp(self):
        self.observe, self.execute, self.cancel, self.notify = Mock(), Mock(), Mock(), Mock()
        self.valid = Mock(return_value=True)
        self.flow = Delegation(observe=self.observe, execute=self.execute, cancel=self.cancel,
                               context_valid=self.valid, notify=self.notify)

    def start(self, **kwargs):
        self.flow.start('打开设置', **kwargs)
        return self.flow.ticket

    def test_ordinary_actions_continue_only_after_completion_and_fresh_observation(self):
        ticket = self.start()
        self.flow.accept(ticket, view(click()))
        self.flow.accept(ticket, view(click()))
        self.execute.assert_called_once()
        self.assertEqual(self.observe.call_count, 1)
        self.flow.action_finished(ticket)
        self.assertEqual(self.flow.state, 'observing')
        self.assertEqual(self.observe.call_count, 2)
        self.assertEqual(self.execute.call_count, 1)
        self.flow.accept(ticket, view(click(), screen_token='late'))
        self.assertEqual(self.execute.call_count, 1)

    def test_pause_and_resume_discard_old_action_and_wait_for_new_picture(self):
        ticket = self.start()
        self.flow.accept(ticket, view(click()))
        self.flow.pause()
        self.cancel.assert_called()
        self.flow.action_finished(ticket)
        self.flow.accept(ticket, view(click()))
        self.assertEqual(self.execute.call_count, 1)
        before = self.observe.call_count
        self.flow.resume()
        self.assertEqual(self.observe.call_count, before + 1)
        self.assertEqual(self.execute.call_count, 1)

    def test_each_important_category_requires_confirmation_then_new_picture(self):
        for risk in IMPORTANT:
            with self.subTest(risk=risk):
                ticket = self.start()
                self.execute.reset_mock()
                action = click(risk=risk)
                self.flow.accept(ticket, view(action))
                self.assertEqual(self.flow.state, 'confirming')
                self.execute.assert_not_called()
                before = self.observe.call_count
                self.flow.confirm(ticket)
                self.assertEqual(self.observe.call_count, before + 1)
                self.execute.assert_not_called()
                # 重新定位后可执行同一个语义动作，旧坐标不作为授权。
                relocated = replace(action, box=(.2,.3,.4,.5))
                self.flow.accept(self.flow.ticket, view(relocated, screen_token='new'))
                self.execute.assert_called_once_with(self.flow.ticket, relocated,
                                                     view(relocated, screen_token='new'))

    def test_changed_target_window_or_typed_content_requires_new_confirmation(self):
        for change in ('target', 'window', 'text', 'summary', 'subject'):
            with self.subTest(change=change):
                action = click(risk='send')
                ticket = self.start()
                self.flow.accept(ticket, view(action))
                self.flow.confirm(ticket)
                self.execute.reset_mock()
                changed = view(action, screen_token='new')
                if change == 'target':
                    changed = replace(changed, action=replace(action, target='另一个联系人'))
                elif change == 'window':
                    changed = replace(changed, window_id='window-2')
                elif change == 'text':
                    changed = replace(changed, action=replace(action, text='另一段内容'))
                elif change == 'summary':
                    changed = replace(changed, action=replace(action, summary='改为给另一个人发送'))
                else:
                    changed = replace(changed, action=replace(action, subject='另一个对象'))
                self.flow.accept(self.flow.ticket, changed)
                self.assertEqual(self.flow.state, 'confirming')
                self.execute.assert_not_called()

    def test_old_confirmation_is_ignored_after_pause_or_new_task(self):
        ticket = self.start()
        self.flow.accept(ticket, view(click(risk='overwrite')))
        self.flow.pause()
        before = self.observe.call_count
        self.flow.confirm(ticket)
        self.assertEqual(self.observe.call_count, before)
        self.start()
        self.flow.confirm(ticket)
        self.execute.assert_not_called()

    def test_no_repeated_click_when_same_picture_returns(self):
        ticket = self.start()
        observation = view(click())
        self.flow.accept(ticket, observation)
        self.flow.action_finished(ticket)
        self.flow.accept(self.flow.ticket, observation)
        self.assertEqual(self.flow.state, 'paused')
        self.execute.assert_called_once()

    def test_uncertain_or_changed_context_pauses_instead_of_acting(self):
        ticket = self.start()
        self.flow.accept(ticket, view(click(risk='uncertain')))
        self.assertEqual(self.flow.state, 'paused')
        self.execute.assert_not_called()
        ticket = self.start()
        self.valid.return_value = False
        self.flow.accept(ticket, view(click()))
        self.execute.assert_not_called()
        self.assertEqual(self.flow.state, 'paused')

    def test_execution_error_does_not_retry_or_advance(self):
        ticket = self.start()
        self.flow.accept(ticket, view(click()))
        self.flow.action_finished(ticket, error='输入没有成功')
        self.assertEqual(self.flow.state, 'paused')
        self.assertEqual(self.observe.call_count, 1)
        self.execute.assert_called_once()

    def test_one_step_also_rechecks_then_hands_control_back(self):
        ticket = self.start(one_step=True)
        self.flow.accept(ticket, view(click()))
        self.flow.action_finished(ticket)
        self.assertEqual(self.flow.state, 'observing')
        self.flow.accept(self.flow.ticket, view(click(target='下一入口'), screen_token='new'))
        self.assertEqual(self.flow.state, 'paused')
        self.execute.assert_called_once()

    def test_completion_requires_evidence_and_no_pending_action(self):
        ticket = self.start()
        self.flow.accept(ticket, view(complete=True))
        self.assertEqual(self.flow.state, 'paused')
        ticket = self.start()
        self.flow.accept(ticket, view(complete=True, evidence='设置窗口已打开'))
        self.assertEqual(self.flow.state, 'completed')
        before = self.observe.call_count
        self.flow.resume()
        self.assertEqual(self.observe.call_count, before)
        self.execute.assert_not_called()

    def test_invalid_actions_cannot_reach_executor(self):
        for options in ({'kind':'shell'}, {'risk':'guess'}, {'box':(.1,.2,2,.4)},
                        {'box':(.1,.2,.1,.4)}, {'box':None}, {'summary':''}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                click(**options)
        with self.assertRaises(ValueError):
            Action('press', '按键', risk='ordinary', keys=('CTRL','UNKNOWN'))
        with self.assertRaises(ValueError):
            Action('wait', '等待', risk='ordinary', amount=999)

    def test_pause_during_state_notification_never_starts_queued_execution(self):
        ticket = self.start()
        self.notify.side_effect = lambda state, message: self.flow.pause() if state == 'executing' else None
        self.flow.accept(ticket, view(click()))
        self.assertEqual(self.flow.state, 'paused')
        self.execute.assert_not_called()

    def test_pause_during_context_check_discards_result(self):
        ticket = self.start()
        def check(observation):
            self.flow.pause()
            return True
        self.valid.side_effect = check
        self.flow.accept(ticket, view(click()))
        self.assertEqual(self.flow.state, 'paused')
        self.execute.assert_not_called()

    def test_pause_stops_old_work_before_notify_can_resume(self):
        self.start()
        events = []
        self.cancel.side_effect = lambda: events.append('cancel')
        self.observe.side_effect = lambda ticket, goal: events.append('observe')
        self.notify.side_effect = lambda state, message: self.flow.resume() if state == 'paused' else None
        self.flow.pause()
        self.assertEqual(events, ['cancel', 'observe'])
        self.assertEqual(self.flow.state, 'observing')


if __name__ == '__main__':
    unittest.main()
