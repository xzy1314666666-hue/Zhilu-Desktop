"""自动跟进的快速回答与保守回退；假模型，不联网。"""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase,main
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PIL import Image
from zhilu_sample import pipeline as P
from zhilu.llm.client import LLMError


def response(found=True,confidence=.95,say='点击可见选项'):
    text=json.dumps(dict(found=found,confidence=confidence,say=say,expects_click=found,
                         bbox=[.2,.2,.4,.4] if found else None,steps=[]))
    return SimpleNamespace(text=text,latency_ms=100,attempts=1,model='test')


class FastFollowTest(TestCase):
    def run_case(self,first,second=None,automatic=True):
        stack=ExitStack();self.addCleanup(stack.close)
        fast,normal=Mock(),Mock()
        fast.complete.side_effect=[first]
        normal.complete.return_value=second or response(say='原模型回答')
        base=dict(protocol='ark-chat',model='pro',base_url='https://example.invalid',api_key='test')
        stack.enter_context(patch('zhilu.llm.product_config.product_settings',return_value=base))
        follow=stack.enter_context(patch('zhilu.llm.product_config.follow_settings',return_value=dict(base,model='lite')))
        factory=stack.enter_context(patch.object(P._llm,'ModelClient',side_effect=[fast,normal]))
        worker=P.GroundingWorker('检查操作结果',automatic_follow=automatic)
        worker._shape=lambda shot,parsed,result,sent:dict(say=parsed.say,latency_ms=result.latency_ms,attempts=result.attempts)
        shot=P._capture.CaptureResult(Image.new('RGB',(400,200)),'primary',(0,0),1,0)
        return worker,shot,factory,fast,normal,follow

    def test_clear_high_confidence_target_uses_one_fast_call(self):
        worker,shot,factory,fast,normal,_=self.run_case(response())
        result=worker._ask(shot)
        self.assertEqual(result['say'],'点击可见选项')
        self.assertEqual(factory.call_args.kwargs['model'],'lite')
        self.assertEqual(factory.call_count,1)
        normal.complete.assert_not_called()

    def test_located_drag_or_confirm_instruction_does_not_trigger_second_call(self):
        for gesture in ('drag', 'confirm'):
            with self.subTest(gesture=gesture):
                first = response()
                data = json.loads(first.text)
                data.update(expects_click=False, current_action='填写内容', action_gesture=gesture)
                first.text = json.dumps(data)
                worker, shot, factory, _, normal, _ = self.run_case(first)
                worker._ask(shot)
                self.assertEqual(factory.call_count, 1)
                normal.complete.assert_not_called()

    def test_missing_target_and_low_confidence_use_original_model_instead(self):
        for first in (response(False,say='不可靠的跳转建议'),response(confidence=.6)):
            worker,shot,factory,_,normal,_=self.run_case(first)
            result=worker._ask(shot)
            self.assertEqual(result['say'],'原模型回答')
            self.assertEqual(factory.call_args.kwargs['model'],'pro')
            self.assertEqual(result['attempts'],2)
            self.assertEqual(result['latency_ms'],200)

    def test_visual_progress_with_text_only_next_step_uses_one_call(self):
        first = response(False, say='点击提交前检查姓名和备注。')
        data = json.loads(first.text)
        data.update(follow_state='advanced', follow_evidence='姓名和备注栏均已填写。',
                    current_action='核对姓名和备注')
        first.text = json.dumps(data)
        worker, shot, factory, _, normal, _ = self.run_case(first)
        self.assertEqual(worker._ask(shot)['say'], '点击提交前检查姓名和备注。')
        self.assertEqual(factory.call_count, 1)
        normal.complete.assert_not_called()

    def test_fast_model_unavailable_falls_back_once(self):
        worker,shot,factory,_,normal,_=self.run_case(LLMError('ark_model_not_open','unavailable'))
        self.assertEqual(worker._ask(shot)['say'],'原模型回答')
        self.assertEqual(factory.call_count,2)
        normal.complete.assert_called_once()

    def test_empty_or_truncated_fast_response_falls_back_but_refusal_does_not(self):
        for code in ('llm_empty_text','llm_truncated'):
            worker,shot,factory,_,_,_=self.run_case(LLMError(code,'empty'))
            self.assertEqual(worker._ask(shot)['say'],'原模型回答')
            self.assertEqual(factory.call_count,2)
        worker,shot,factory,_,normal,_=self.run_case(LLMError('llm_refusal','refused'))
        with self.assertRaises(LLMError):worker._ask(shot)
        normal.complete.assert_not_called()

    def test_cancel_does_not_start_fallback(self):
        worker,shot,factory,_,normal,_=self.run_case(LLMError('llm_cancelled','cancelled'))
        with self.assertRaises(LLMError):worker._ask(shot)
        self.assertEqual(factory.call_count,1)
        normal.complete.assert_not_called()

    def test_manual_question_keeps_existing_model(self):
        worker,shot,factory,_,_,follow=self.run_case(response(),automatic=False)
        worker._ask(shot)
        self.assertEqual(factory.call_args.kwargs['model'],'pro')
        follow.assert_not_called()


if __name__=='__main__':main()
