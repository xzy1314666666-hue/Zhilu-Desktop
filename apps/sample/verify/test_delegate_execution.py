"""动作规划、Windows 输入编码及隐藏实际面板组合；不注入真实桌面输入。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import ctypes
from contextlib import ExitStack
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
import msgspec
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PIL import Image
from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QHideEvent
from zhilu_sample.delegation import Action
from zhilu_sample.delegate_model import parse_plan, same_picture
from zhilu_sample.native_input import ActionInput, Input, NativeAPI, key_event
from zhilu_sample.delegate_runtime import DelegateRuntime
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.win32 import mousehook
from zhilu_sample.win32 import DELEGATE_INPUT_MAGIC
from zhilu_sample.window_target import WindowRef
from test_product_flow import OfflineWorker


class FakeAPI:
    def __init__(self):
        self.sent = []
        self.current = 10
        self.focused = 42
        self.rect_value = (100,50,400,200)
        self.hit=True
    def usable(self, hwnd): return hwnd == 10
    def pid(self, hwnd): return 20
    def foreground(self): return self.current
    def rect(self, hwnd): return self.rect_value
    def focus(self, hwnd): return self.focused
    def modifiers(self): return False
    def virtual_rect(self): return (0,0,1000,800)
    def hit_target(self, hwnd, x, y, **kwargs): return self.hit
    def send(self, events): self.sent.append(events)


class PlanWorker(OfflineWorker):
    def __init__(self, *args, **kwargs):
        super().__init__(*args,**kwargs)
        self.reference = Image.new('RGB',(400,200),'white')


class DelegateExecutionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])

    def native(self):
        api, queue = FakeAPI(), []
        driver = ActionInput(api=api,schedule=lambda delay,fn:queue.append(fn))
        snapshot = {'hwnd':10,'pid':20,'rect':[100,50,400,200],'focus':42}
        return api,queue,driver,snapshot

    def flush(self, queue):
        count=0
        while queue:
            count+=1
            self.assertLess(count,100)
            queue.pop(0)()

    def test_mouse_coordinates_and_keyboard_unicode_have_native_layout(self):
        self.assertEqual(ctypes.sizeof(Input),40)
        api,queue,driver,snapshot = self.native()
        done=Mock()
        driver.execute(Action('click','点击入口',target='入口',risk='ordinary',box=(.1,.2,.3,.4)),
                       snapshot,(100,50,400,200),done)
        self.flush(queue)
        move=api.sent[0][0].data.mouse
        self.assertEqual((move.dx,move.dy),(round(180*65535/999),round(110*65535/799)))
        done.assert_called_once_with('')
        api.sent.clear(); done.reset_mock()
        text='中文😀abcdefghijk'
        driver.execute(Action('type','输入测试文字',risk='ordinary',text=text),snapshot,(100,50,400,200),done)
        self.flush(queue)
        units=[event.data.key.scan for batch in api.sent for event in batch if not event.data.key.flags & 2]
        raw=b''.join(int(unit).to_bytes(2,'little') for unit in units)
        self.assertEqual(raw.decode('utf-16-le'),text)
        self.assertTrue(all(event.data.key.flags & 4 for batch in api.sent for event in batch))

    def test_cancel_or_focus_change_stops_remaining_typing_batches(self):
        for cancel in (True,False):
            api,queue,driver,snapshot = self.native()
            done=Mock()
            driver.execute(Action('type','输入文字',risk='ordinary',text='abcdefgh'*6),snapshot,(100,50,400,200),done)
            self.assertEqual(len(api.sent),1)
            if cancel: driver.cancel()
            else: api.focused=99
            self.flush(queue)
            self.assertEqual(len(api.sent),1)
            self.assertEqual(done.call_count,int(not cancel))

    def test_occluded_mouse_target_never_receives_an_input_batch(self):
        for kind in ('click','double_click','scroll'):
            with self.subTest(kind=kind):
                api,queue,driver,snapshot=self.native()
                api.hit=False
                done=Mock()
                driver.execute(Action(kind,'操作入口',target='入口',risk='ordinary',
                                      box=(.1,.2,.3,.4),amount=-120 if kind=='scroll' else 0),
                               snapshot,(100,50,400,200),done)
                self.flush(queue)
                self.assertEqual(api.sent,[])
                done.assert_called_once()
                self.assertIn('遮挡',done.call_args.args[0])

    def test_double_click_checks_occlusion_again_between_complete_clicks(self):
        api,queue,driver,snapshot=self.native()
        done=Mock()
        driver.execute(Action('double_click','双击入口',target='入口',risk='ordinary',box=(.1,.2,.3,.4)),
                       snapshot,(100,50,400,200),done)
        api.hit=False
        self.flush(queue)
        self.assertEqual(len(api.sent),1)
        self.assertEqual([item.data.mouse.flags for item in api.sent[0]][-2:],[2,4])
        self.assertEqual(len(api.sent[0]),3)
        self.assertIn('遮挡',done.call_args.args[0])

    def test_pause_between_double_clicks_stops_the_second_click(self):
        api,queue,driver,snapshot=self.native()
        done=Mock()
        driver.execute(Action('double_click','双击入口',target='入口',risk='ordinary',box=(.1,.2,.3,.4)),
                       snapshot,(100,50,400,200),done)
        driver.cancel()
        self.flush(queue)
        self.assertEqual(len(api.sent),1)
        self.assertEqual(len(api.sent[0]),3)
        done.assert_not_called()

    def test_native_hit_test_uses_physical_point_and_exact_root_window(self):
        api=object.__new__(NativeAPI)
        api.user=SimpleNamespace(WindowFromPhysicalPoint=Mock(return_value=30),
                                 GetAncestor=Mock(return_value=10))
        self.assertTrue(api.hit_target(10,180,110))
        point=api.user.WindowFromPhysicalPoint.call_args.args[0]
        self.assertEqual((point.x,point.y),(180,110))
        api.user.GetAncestor.assert_called_once_with(30,2)
        api.user.GetAncestor.return_value=20
        self.assertFalse(api.hit_target(10,180,110))
        api.user.WindowFromPhysicalPoint.return_value=0
        self.assertFalse(api.hit_target(10,180,110))

    def test_window_change_and_global_shortcuts_never_send_input(self):
        api,queue,driver,snapshot=self.native()
        api.current=99
        done=Mock()
        driver.execute(Action('press','全选',risk='ordinary',keys=('CTRL','A')),snapshot,(100,50,400,200),done)
        self.assertEqual(api.sent,[])
        api.current=10
        driver.execute(Action('press','切换',risk='ordinary',keys=('WIN',)),snapshot,(100,50,400,200),done)
        self.assertEqual(api.sent,[])
        self.assertEqual(done.call_count,2)

    def test_wait_does_not_activate_or_send_input_when_a_modifier_is_held(self):
        api,queue,driver,snapshot=self.native()
        api.modifiers=lambda:True
        done=Mock()
        driver.execute(Action('wait','等待页面',risk='ordinary',amount=1),snapshot,(100,50,400,200),done)
        self.flush(queue)
        self.assertEqual(api.sent,[])
        done.assert_called_once_with('')

    def test_partial_native_failure_releases_inserted_modifier_without_retry(self):
        api=object.__new__(NativeAPI)
        calls=[]
        def send(count, events, size):
            calls.append([(events[i].data.key.vk,events[i].data.key.flags) for i in range(count)])
            return 1
        api.user=SimpleNamespace(SendInput=send)
        with self.assertRaises(OSError):
            api.send([key_event(0x11),key_event(65),key_event(65,up=True),key_event(0x11,up=True)])
        self.assertEqual(calls[1],[(0x11,2)])
        self.assertEqual(len(calls),2)

    def test_plan_requires_known_action_valid_position_and_confidence(self):
        raw='{"say":"点击设置","action":{"kind":"click","summary":"点击设置","target":"设置","risk":"ordinary","box":[0.1,0.2,0.3,0.4],"confidence":0.9}}'
        reply,action=parse_plan(raw)
        self.assertEqual(action.target,'设置')
        for changed in (raw.replace('0.9','0.2'),raw.replace('"click"','"shell"'),raw.replace('0.4','1.4')):
            with self.assertRaises((ValueError,msgspec.DecodeError)):
                parse_plan(changed)
        with self.assertRaises(ValueError):
            parse_plan('{"say":"完成","complete":true}')

    def test_real_worker_keeps_reference_only_in_memory_and_payload_is_json_serializable(self):
        import json
        from zhilu_sample import pipeline as P
        from zhilu_sample.delegate_model import DelegateWorker
        worker=DelegateWorker('打开设置',capture_scope='window',target_window=WindowRef(10,20))
        worker.window_snapshot={'hwnd':10,'pid':20,'rect':[100,50,400,200]}
        shot=P._capture.CaptureResult(Image.new('RGB',(400,200),'white'),'primary',(100,50),1,0)
        client=Mock()
        client.complete.return_value=SimpleNamespace(text='{"say":"点击设置","action":null}')
        with patch('zhilu_sample.delegate_model._llm.ModelClient',return_value=client), \
             patch('zhilu_sample.native_input.NativeAPI',return_value=FakeAPI()):
            payload=worker._ask(shot)
        self.assertIsNot(worker.reference,shot.image)
        self.assertEqual(payload['window_snapshot']['focus'],42)
        self.assertEqual(payload['region'],[100,50,400,200])
        self.assertNotIn('reference',json.loads(json.dumps(payload)))

    def test_execution_picture_check_rejects_changes_except_small_caret_for_ordinary_action(self):
        old=Image.new('RGB',(200,100),'white')
        caret=old.copy()
        for y in range(20,40): caret.putpixel((100,y),(0,0,0))
        self.assertTrue(same_picture(old,caret))
        self.assertFalse(same_picture(old,caret,important=True))
        changed=old.copy()
        for x in range(50,80): changed.putpixel((x,30),(0,0,0))
        self.assertFalse(same_picture(old,changed))
        self.assertFalse(same_picture(old,Image.new('RGB',(201,100),'white')))

    def setup_runtime(self, stack):
        settings=Mock(); settings.value.side_effect=lambda key,default=None:default
        # 所有组合测试隔离记录写入，避免假失败混入用户真实验收记录。
        stack.enter_context(patch('zhilu_sample.delegate_runtime.write_record'))
        stack.enter_context(patch.object(mousehook,'install',side_effect=AssertionError('禁止钩子')))
        stack.enter_context(patch.object(mousehook,'uninstall',side_effect=AssertionError('禁止钩子')))
        stack.enter_context(patch.object(mousehook,'set_cross_cursor'))
        stack.enter_context(patch('zhilu_sample.overlay.QSettings',return_value=settings))
        stack.enter_context(patch.object(GlassOverlay,'_confirm_cloud_use',return_value=True))
        stack.enter_context(patch('zhilu_sample.delegate_runtime.foreground_target',return_value=WindowRef(10,20)))
        stack.enter_context(patch('zhilu_sample.delegate_runtime.snapshot_valid',return_value=True))
        stack.enter_context(patch('zhilu_sample.delegate_runtime.follow_context_valid',return_value=True))
        owner=GlassOverlay(windowed=True)
        stack.callback(owner.close)
        stack.enter_context(patch.object(GlassOverlay,'isVisible',return_value=True))
        for method in ('_blank_for_shot','_snap_anim','_clear_arrow','guide_end','_remember_target_window'):
            stack.enter_context(patch.object(owner,method))
        owner._task_goal='打开设置'
        owner._target_window=WindowRef(10,20)
        owner._frost=0
        driver=Mock()
        runtime=owner._delegate=DelegateRuntime(owner,driver=driver,planner=PlanWorker,checker=PlanWorker)
        stack.enter_context(patch.object(runtime,'_confirm'))
        return owner,runtime,driver

    def payload(self, risk='ordinary'):
        return {'say':'准备点击设置','complete':False,'evidence':'','screen_token':'frame-1',
                'window_snapshot':{'hwnd':10,'pid':20,'rect':[100,50,400,200],'focus':42},
                'region':[100,50,400,200],
                'action':{'kind':'click','summary':'点击设置','target':'设置','risk':risk,'box':[.1,.2,.3,.4],
                          'subject':'测试对象' if risk!='ordinary' else ''}}

    def test_actual_overlay_observes_rechecks_executes_and_pause_rejects_late_completion(self):
        with ExitStack() as stack:
            owner,runtime,driver=self.setup_runtime(stack)
            runtime.start()
            first=owner._worker
            first.ok.emit(self.payload())
            driver.execute.assert_not_called()
            first.finished.emit(); self.app.processEvents()
            check=owner._worker
            check.ok.emit({'unchanged':True,'window_snapshot':self.payload()['window_snapshot']})
            driver.execute.assert_called_once()
            self.assertEqual(owner._task_control_state()['status'],'AI在代办')
            self.assertTrue(owner._task_controls.takeover.isVisible())
            done=driver.execute.call_args.args[-1]
            owner.toggle_pause()
            self.assertEqual(runtime.flow.state,'paused')
            done('')
            self.assertEqual(runtime.flow.state,'paused')
            check.finished.emit(); self.app.processEvents()
            self.assertIsNone(owner._worker)
            owner._end_task()

    def test_changed_picture_or_unconfirmed_important_action_never_reaches_input(self):
        for risk in ('ordinary','send'):
            with ExitStack() as stack:
                owner,runtime,driver=self.setup_runtime(stack)
                runtime.start()
                first=owner._worker
                first.ok.emit(self.payload(risk))
                first.finished.emit(); self.app.processEvents()
                if risk=='send':
                    self.assertEqual(runtime.flow.state,'confirming')
                    self.assertIsNone(owner._worker)
                else:
                    check=owner._worker
                    check.ok.emit({'unchanged':False,'window_snapshot':self.payload()['window_snapshot']})
                    check.finished.emit(); self.app.processEvents()
                    self.assertEqual(runtime.flow.state,'paused')
                driver.execute.assert_not_called()
                owner._end_task()

    def test_same_process_other_document_cannot_rebind_active_delegate(self):
        with ExitStack() as stack:
            owner,runtime,driver=self.setup_runtime(stack)
            runtime.start()
            first=owner._worker
            first.finished.emit(); self.app.processEvents()
            with patch('zhilu_sample.delegate_runtime.foreground_target', return_value=WindowRef(11,20,11)):
                runtime._observe(runtime.flow.ticket, owner._task_goal)
            self.assertEqual(runtime.flow.state, 'paused')
            self.assertEqual(owner._target_window.hwnd, 10)
            self.assertIsNone(owner._worker)
            driver.execute.assert_not_called()

    def test_blinking_caret_does_not_allow_repeating_the_same_click(self):
        with ExitStack() as stack:
            owner,runtime,driver=self.setup_runtime(stack)
            runtime.start()
            first=owner._worker
            payload=self.payload()
            first.ok.emit(payload)
            first.finished.emit(); self.app.processEvents()
            check=owner._worker
            check.ok.emit({'unchanged':True,'window_snapshot':payload['window_snapshot']})
            driver.execute.call_args.args[-1]('')
            check.finished.emit(); self.app.processEvents()
            second=owner._worker
            self.assertIsNot(second, check)
            for y in range(70,110):
                second.reference.putpixel((200,y),(0,0,0))
                second.reference.putpixel((201,y),(0,0,0))
            second.ok.emit(dict(payload, screen_token='frame-with-caret'))
            self.assertEqual(runtime.flow.state, 'paused')
            self.assertIn('已停止重复操作', runtime.message)
            driver.execute.assert_called_once()
            second.finished.emit()

    def test_blocked_execution_records_its_stage_without_screenshot_or_action_text(self):
        for changed_picture in (True, False):
            with ExitStack() as stack:
                owner,runtime,driver=self.setup_runtime(stack)
                record=stack.enter_context(patch('zhilu_sample.delegate_runtime.write_record',create=True))
                runtime.start(); first=owner._worker
                first.ok.emit(self.payload())
                first.finished.emit(); self.app.processEvents()
                check=owner._worker
                check.ok.emit({'unchanged':not changed_picture,
                               'window_snapshot':self.payload()['window_snapshot']})
                if changed_picture:
                    driver.execute.assert_not_called()
                    expected='delegate_check_changed'
                else:
                    done=driver.execute.call_args.args[-1]
                    done('输入位置已变化，请重新查看。')
                    expected='delegate_input_blocked'
                    # 迟到的旧回调既不能再操作，也不能污染失败记录。
                    done('输入位置已变化，请重新查看。')
                record.assert_called_once()
                saved=record.call_args.args[2]
                self.assertEqual(saved['error'],expected)
                self.assertNotIn('action',saved)
                self.assertNotIn('goal',saved)
                self.assertNotIn('image',saved)
                self.assertEqual(runtime.flow.state,'paused')
                check.finished.emit(); self.app.processEvents()
                owner._end_task()

    def test_delegate_mouse_events_bypass_overlay_controls_but_real_events_do_not(self):
        callback=Mock(return_value=True)
        event=mousehook.MSLLHOOKSTRUCT()
        event.pt.x,event.pt.y=500,20
        event.flags=mousehook.LLMHF_INJECTED
        event.dwExtraInfo=DELEGATE_INPUT_MAGIC
        with patch.object(mousehook,'_cb',callback), patch.object(mousehook.user32,'CallNextHookEx',return_value=77):
            result=mousehook._hook_proc(0,mousehook.WM_LBUTTONDOWN,ctypes.addressof(event))
            self.assertEqual(result,77)
            callback.assert_not_called()
            self.assertEqual(mousehook._last_pt,(500,20))
            event.dwExtraInfo=0
            event.flags=0
            self.assertEqual(mousehook._hook_proc(0,mousehook.WM_LBUTTONDOWN,ctypes.addressof(event)),1)
            callback.assert_called_once()
        api,queue,driver,snapshot=self.native()
        driver.execute(Action('click','点击',target='入口',risk='ordinary',box=(.1,.2,.3,.4)),
                       snapshot,(100,50,400,200),Mock())
        self.assertTrue(all(item.data.mouse.extra==DELEGATE_INPUT_MAGIC for item in api.sent[0]))

    def test_text_scope_never_resumes_delegate_capture_even_through_core_api(self):
        with ExitStack() as stack:
            owner,runtime,driver=self.setup_runtime(stack)
            runtime.start(); first=owner._worker
            runtime.pause()
            first.finished.emit(); self.app.processEvents()
            owner._set_capture_scope('text')
            owner.toggle_pause()
            self.assertEqual(runtime.flow.state,'paused')
            self.assertIsNone(owner._worker)
            runtime.flow.resume()
            self.assertEqual(runtime.flow.state,'paused')
            self.assertIsNone(owner._worker)
            driver.execute.assert_not_called()
            owner._end_task()

    def test_select_pauses_typing_or_waits_for_cancelled_model_to_finish(self):
        for executing in (False,True):
            with ExitStack() as stack:
                owner,runtime,driver=self.setup_runtime(stack)
                runtime.start(); first=owner._worker
                if executing:
                    first.ok.emit(self.payload())
                    first.finished.emit(); self.app.processEvents()
                    check=owner._worker
                    check.ok.emit({'unchanged':True,'window_snapshot':self.payload()['window_snapshot']})
                    check.finished.emit(); self.app.processEvents()
                owner.toggle_select()
                self.assertEqual(runtime.flow.state,'paused')
                driver.cancel.assert_called()
                if not executing:
                    self.assertFalse(owner._selecting)
                    first.finished.emit(); self.app.processEvents()
                self.assertTrue(owner._selecting)
                self.assertIsNone(owner._worker)
                owner._end_task()

    def test_resume_during_question_waits_then_starts_a_new_observation(self):
        with ExitStack() as stack:
            owner,runtime,driver=self.setup_runtime(stack)
            stack.enter_context(patch('zhilu_sample.overlay._load_pipeline',
                                      return_value=SimpleNamespace(GroundingWorker=PlanWorker)))
            runtime.start(); first=owner._worker
            runtime.pause()
            first.finished.emit(); self.app.processEvents()
            owner._input_submit('这个选项是什么意思')
            question=owner._worker
            owner.toggle_pause()
            self.assertTrue(runtime._resume_requested)
            self.assertEqual(runtime.flow.state,'paused')
            question.ok.emit({'found':False,'say':'这是设置入口。','task_relation':'aside'})
            question.finished.emit(); self.app.processEvents()
            self.assertEqual(runtime.flow.state,'observing')
            self.assertIsNotNone(owner._worker)
            self.assertIsNot(owner._worker,question)
            final=owner._worker
            owner._end_task(); final.finished.emit(); self.app.processEvents()

    def test_confirmation_is_plain_text_and_cancel_never_starts_an_input(self):
        with ExitStack() as stack:
            owner,runtime,driver=self.setup_runtime(stack)
            runtime.start(); first=owner._worker
            first.ok.emit(self.payload('send'))
            first.finished.emit(); self.app.processEvents()
            dialog=Mock()
            approve,cancel=object(),object()
            dialog.addButton.side_effect=[approve,cancel]
            dialog.clickedButton.return_value=cancel
            with patch('zhilu_sample.delegate_runtime.QMessageBox',return_value=dialog) as factory:
                factory.ButtonRole=QMessageBox.ButtonRole
                DelegateRuntime._confirm(runtime,runtime.flow.ticket)
            dialog.setTextFormat.assert_called_once_with(Qt.TextFormat.PlainText)
            dialog.setDefaultButton.assert_called_once_with(cancel)
            self.assertIn('测试对象',dialog.setInformativeText.call_args.args[0])
            self.assertEqual(runtime.flow.state,'paused')
            driver.execute.assert_not_called()
            owner._end_task()

    def paused_question(self, stack, owner, runtime):
        stack.enter_context(patch('zhilu_sample.overlay._load_pipeline',
                                  return_value=SimpleNamespace(GroundingWorker=PlanWorker)))
        runtime.start(); first=owner._worker
        runtime.pause()
        first.finished.emit(); self.app.processEvents()
        owner._input_submit('这个选项是什么意思')
        return owner._worker

    def test_hiding_during_paused_delegate_question_cancels_and_discards_late_answer(self):
        with ExitStack() as stack:
            owner,runtime,driver=self.setup_runtime(stack)
            question=self.paused_question(stack,owner,runtime)
            before=list(owner._ai_thread)
            with patch.object(owner,'isVisible',return_value=False):
                owner.hideEvent(QHideEvent())
                self.assertTrue(owner._task_paused)
                question.cancel.assert_called_once()
                question.ok.emit({'found':False,'say':'隐藏后不应写回的迟到回答','task_relation':'aside'})
                question.finished.emit(); self.app.processEvents()
            self.assertEqual(owner._ai_thread,before)
            self.assertIsNone(owner._worker)
            driver.execute.assert_not_called()
            owner._end_task()

    def test_second_pause_cancels_queued_resume_while_question_finishes(self):
        with ExitStack() as stack:
            owner,runtime,driver=self.setup_runtime(stack)
            question=self.paused_question(stack,owner,runtime)
            owner.toggle_pause()
            self.assertTrue(runtime._resume_requested)
            self.assertEqual(owner._task_control_state()['pause_label'],'取消继续')
            owner.toggle_pause()
            self.assertFalse(runtime._resume_requested)
            question.ok.emit({'found':False,'say':'迟到回答','task_relation':'aside'})
            question.finished.emit(); self.app.processEvents()
            self.assertEqual(runtime.flow.state,'paused')
            self.assertIsNone(owner._worker)
            self.assertIsNone(runtime._queued)
            driver.execute.assert_not_called()
            owner._end_task()

    def test_voice_pause_cancels_voice_and_never_resumes_delegate(self):
        for state in ('recording','transcribing'):
            with ExitStack() as stack:
                owner,runtime,driver=self.setup_runtime(stack)
                runtime.start(); first=owner._worker
                runtime.pause()
                first.finished.emit(); self.app.processEvents()
                voice=SimpleNamespace(state=state)
                voice.cancel=Mock(side_effect=lambda:setattr(voice,'state','idle'))
                owner._voice=voice
                self.assertEqual(owner._task_control_state()['pause_label'],'停止语音')
                runtime.resume()
                self.assertIsNone(owner._worker)
                runtime.flow.resume()
                self.assertEqual(runtime.flow.state,'paused')
                self.assertIsNone(owner._worker)
                owner.toggle_pause()
                voice.cancel.assert_called_once()
                self.assertEqual(runtime.flow.state,'paused')
                self.assertIsNone(owner._worker)
                driver.execute.assert_not_called()
                owner._end_task()


if __name__=='__main__': unittest.main()
