"""控件证据范围、敏感内容过滤、超时回退与模型接线；不读取真实应用。"""
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase, main
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zhilu_sample import control_evidence as E


def element(name='', role=50000, box=(110,120,150,150), **fields):
    values = dict(CurrentName=name, CurrentControlType=role, CurrentIsPassword=False,
                  CurrentIsOffscreen=False, CurrentBoundingRectangle=NS(
                      **dict(zip(('left','top','right','bottom'), box))))
    values.update(fields)
    return NS(**values)


class ControlEvidenceTest(TestCase):
    def collect(self, elements):
        walker = NS(GetFirstChildElement=lambda item:None, GetNextSiblingElement=lambda item:None)
        return E.walk_controls(elements, walker, [100,100,400,200], deadline=1, clock=lambda:0)

    def test_only_visible_interactive_names_inside_capture_are_retained(self):
        result = self.collect([element('复制回复'), element('不可见', CurrentIsOffscreen=True),
                               element('窗口外', box=(0,0,50,50)), element('聊天全文', role=50030),
                               element('编辑内容', role=50004), element('密码', CurrentIsPassword=True)])
        self.assertEqual(result, [{'name':'复制回复','type':'button','bbox':[25,100,125,250]}])

    def test_password_subtree_is_not_read(self):
        item = element(CurrentIsPassword=True)
        walker = Mock()
        self.assertEqual(E.walk_controls([item], walker, [0,0,500,500], deadline=1, clock=lambda:0), [])
        walker.GetFirstChildElement.assert_not_called()

    def test_cropped_window_uses_actual_image_bounds(self):
        walker = NS(GetFirstChildElement=lambda item:None, GetNextSiblingElement=lambda item:None)
        result = E.walk_controls([element('可见', box=(10,120,50,150)),
                                  element('离屏', box=(-30,120,-10,150))], walker,
                                 [0,100,300,200], deadline=1, clock=lambda:0)
        self.assertEqual(result, [{'name':'可见','type':'button','bbox':[33,100,167,250]}])

    def test_timeout_and_missing_provider_do_not_raise(self):
        with patch.object(E.multiprocessing, 'get_context', side_effect=OSError('unavailable')):
            self.assertEqual(E.read_controls({'hwnd':1}), [])
        with patch.object(E.multiprocessing, 'get_context') as context:
            receive, send, process = Mock(), Mock(), Mock()
            context.return_value.Pipe.return_value = (receive, send)
            context.return_value.Process.return_value = process
            process.pid = 123
            process.is_alive.side_effect = [True, False]
            self.assertEqual(E.read_controls({'hwnd':1,'rect':[0,0,1,1]}, timeout=0), [])
            process.terminate.assert_called_once()
            process.close.assert_called_once()

    def test_cancel_before_read_creates_no_process(self):
        with patch.object(E.multiprocessing, 'get_context') as context:
            self.assertEqual(E.read_controls({'hwnd':1}, lambda:True), [])
        context.assert_not_called()

    def test_broken_control_is_skipped_and_limit_is_bounded(self):
        result = self.collect([NS()] + [element(str(i)) for i in range(100)])
        self.assertEqual(len(result), E.MAX_ITEMS)

    def test_named_menu_read_finds_an_item_after_the_general_result_limit(self):
        walker = NS(GetFirstChildElement=lambda _: None, GetNextSiblingElement=lambda _: None)
        before = [element(f'菜单项 {i}', role=50011, CurrentIsEnabled=True) for i in range(E.MAX_ITEMS + 4)]
        disabled = element('时间线', role=50011, CurrentIsEnabled=False)
        wanted = element('时&间线\tCtrl+T', role=50011, CurrentIsEnabled=True)
        controls = E.walk_controls([disabled, *before, wanted], walker, (100, 100, 400, 200),
                                   deadline=1, clock=lambda: 0, menu_only=True, named=('menuitem', '时间线'))
        self.assertEqual([row['name'] for row in controls], [wanted.CurrentName])
        self.assertEqual(E.named_menu_box(controls, '时间线', (100, 100, 400, 200)), (110, 120, 150, 150))

    def test_dialog_locator_requires_a_new_owned_window_and_a_unique_visible_control(self):
        before = {'hwnd': 10, 'pid': 20, 'root_hwnd': 10, 'rect': [0, 0, 200, 160], 'popups': []}
        check = E.DialogCheck('导出', '导出设置', '更多设置', 'checkbox', before, (20, 30, 80, 50))
        api = NS(foreground=lambda: 12, pid=lambda _: 20, usable=lambda _: True, enabled=lambda _: True,
                 root_owner=lambda _: 10, owned_by=lambda child, owner: child == 12 and owner == 10,
                 title=lambda _: '导出设置 - 编辑器', rect=lambda _: (100, 100, 400, 200),
                 owned_popups=lambda _: [], top_window_at=lambda *_: 12)
        row = {'name': '更多设置', 'type': 'checkbox', 'bbox': [25, 100, 125, 250]}
        with patch('zhilu_sample.window_target.api_instance', return_value=api), \
             patch.object(E, 'read_controls', return_value=[row]) as read:
            position = check.read(lambda: False).position
            self.assertEqual(position.box, (110, 120, 150, 150))
            self.assertEqual(position.snapshot['root_hwnd'], 10)
            self.assertEqual(read.call_args.kwargs['named'], ('checkbox', '更多设置'))
            read.return_value = [row, dict(row, bbox=[150, 100, 250, 250])]
            self.assertIsNone(check.read(lambda: False).position)
            read.reset_mock()
            for title, belongs in (('其他设置', True), ('导出设置 - 编辑器', False)):
                with patch.object(api, 'title', return_value=title), patch.object(api, 'owned_by', return_value=belongs):
                    self.assertIsNone(check.read(lambda: False))
            before['popups'] = [{'hwnd': 12}]
            self.assertIsNone(check.read(lambda: False))
            read.assert_not_called()

    def test_kdenlive_dialog_alias_still_requires_the_actual_named_checkbox(self):
        before = {'hwnd': 10, 'pid': 20, 'root_hwnd': 10, 'rect': [0, 0, 200, 160], 'popups': []}
        check = E.DialogCheck('Render', 'Rendering', 'Advanced', 'button', before, (20, 30, 80, 50))
        api = NS(foreground=lambda: 12, pid=lambda _: 20, usable=lambda _: True, enabled=lambda _: True,
                 root_owner=lambda _: 10, owned_by=lambda child, owner: child == 12 and owner == 10,
                 title=lambda hwnd: 'Rendering - Kdenlive' if hwnd == 12 else 'Untitled - Kdenlive',
                 rect=lambda _: (100, 100, 400, 200), owned_popups=lambda _: [], top_window_at=lambda *_: 12)
        actual = {'name': 'More options', 'type': 'checkbox', 'bbox': [25, 100, 125, 250]}
        with patch('zhilu_sample.window_target.api_instance', return_value=api), \
             patch.object(E, 'read_controls', side_effect=[[], [actual], [], []]) as read:
            result = check.read(lambda: False)
            self.assertEqual((result.item, result.role, result.position.box), ('More options', 'checkbox', (110,120,150,150)))
            self.assertIsNone(check.read(lambda: False).position)
            self.assertEqual([call.kwargs['named'] for call in read.call_args_list],
                             [('button','Advanced'), ('checkbox','More options')] * 2)

    def test_exact_edit_lookup_skips_password_and_never_accesses_edit_values(self):
        walker = NS(GetFirstChildElement=lambda _: None, GetNextSiblingElement=lambda _: None)
        visible = element('文件名(N):', role=50004, CurrentIsEnabled=True)
        password = element('文件名', role=50004, box=(200, 110, 230, 125), CurrentIsPassword=True)
        rows = E.walk_controls([password, visible], walker, [100,100,400,200], deadline=1,
                               clock=lambda: 0, named=('edit', '文件名'))
        self.assertEqual(rows, [{'name':'文件名(N):','type':'edit','bbox':[25,100,125,250]}])
        self.assertEqual(E.named_control_box(rows, 'edit', '文件名', (100,100,400,200)), (110,120,150,150))
        self.assertEqual(self.collect([visible]), [])

    def test_checkbox_state_and_following_position_use_one_scoped_read(self):
        walker = NS(GetFirstChildElement=lambda _: None, GetNextSiblingElement=lambda _: None)
        checkbox = element('更多设置(M)', role=50002, CurrentIsEnabled=True)
        following = element('颜色范围', role=50002, box=(180,135,240,160), CurrentIsEnabled=True)
        unrelated = element('不相关', role=50002, CurrentIsEnabled=True)
        state = Mock(return_value={'toggle_state':1, 'identity':(42,77)})
        bounds = [100, 100, 400, 200]
        rows = E.walk_controls([checkbox, unrelated, following], walker, bounds, deadline=1, clock=lambda:0,
                               checkbox_name='更多设置', named=('checkbox','颜色范围'), read_toggle=state)
        self.assertEqual([row['name'] for row in rows], [checkbox.CurrentName, following.CurrentName])
        state.assert_called_once_with(checkbox)
        snapshot = {'hwnd':10, 'pid':20, 'rect':bounds}
        intent = E.CheckboxIntent(True, ('checkbox','颜色范围'))
        with patch.object(E, 'read_controls', return_value=rows) as read, \
             patch.object(E.ControlPosition, 'visible', return_value=True):
            observed = E.read_checkbox(snapshot, '更多设置', intent, lambda:False)
            self.assertEqual(observed.toggle_state, 1)
            self.assertEqual(observed.identity, (42,77))
            self.assertEqual(observed.next_position.box, (180,135,240,160))
            read.assert_called_once()
            read.return_value = [*rows, dict(rows[0], identity=(42,78))]
            self.assertIsNone(E.read_checkbox(snapshot, '更多设置', intent, lambda:False))
            read.return_value = [dict(rows[0], identity=None), *rows[1:]]
            self.assertIsNone(E.read_checkbox(snapshot, '更多设置', intent, lambda:False))

    def test_checkbox_uses_legacy_identity_only_when_the_runtime_id_is_missing(self):
        checkbox = NS(GetRuntimeId=Mock(side_effect=[(42, 1), (), ()]), GetCurrentPattern=Mock())
        checkbox.GetCurrentPattern.return_value.QueryInterface.return_value = NS(CurrentToggleState=1)
        module = NS(UIA_TogglePatternId=1, IUIAutomationTogglePattern=object())
        with patch.object(E, '_legacy_checkbox_identity', side_effect=[('ia2', 10, -8), None]) as legacy:
            self.assertEqual(E._checkbox_state(checkbox, module), {'toggle_state':1, 'identity':(42,1)})
            legacy.assert_not_called()
            self.assertEqual(E._checkbox_state(checkbox, module), {'toggle_state':1, 'identity':('ia2',10,-8)})
            legacy.assert_called_once_with(checkbox, module)
            self.assertEqual(E._checkbox_state(checkbox, module), {'toggle_state':1, 'identity':None})

    def test_checkbox_after_read_checks_identity_even_if_layout_has_moved(self):
        initial = {'hwnd':10, 'pid':20, 'root_hwnd':10, 'rect':[100,100,400,200], 'title':'导出设置'}
        first = E.CheckboxObservation(E.ControlPosition((110,120,160,145), initial, 10), (42,1), 0)
        check = E.CheckboxCheck('更多设置', E.CheckboxIntent(True), first)
        actual = dict(initial, rect=[100,100,500,200], popups=[])
        pos = E.ControlPosition((150,130,210,155), actual, 10)
        api = NS(owned_popups=lambda _: [])
        after = E.CheckboxObservation(pos, (42,1), 1)
        with patch('zhilu_sample.window_target.api_instance', return_value=api), \
             patch('zhilu_sample.window_target.target_rect', return_value=tuple(actual['rect'])), \
             patch.object(E, 'read_checkbox', side_effect=[after, E.CheckboxObservation(pos, (42,2), 1)]) as read:
            self.assertIs(check.read(lambda:False), after)
            self.assertEqual(read.call_args.args[0], actual)
            self.assertIsNone(check.read(lambda:False))

    def test_search_compares_only_the_named_field_and_bounds_result_to_the_visible_list(self):
        field = element('查找(F):', role=50004, CurrentIsEnabled=True)
        other_edit = element('备注', role=50004, CurrentIsEnabled=True)
        password = element('查找', role=50004, CurrentIsEnabled=True, CurrentIsPassword=True)
        result = element('SUM', role=50024, box=(120,180,170,200), CurrentIsEnabled=True)
        inaccessible = element('SUM', role=50024, box=(120,262,170,280), CurrentIsEnabled=True)
        view = element('函数', role=50023, box=(110,170,220,250))
        walker = NS(GetFirstChildElement=lambda _: None, GetNextSiblingElement=lambda _: None,
                    GetParentElement=lambda _: view)
        read = Mock(return_value='match')
        bounds = (100,100,400,200)
        rows = E.walk_controls([field, other_edit, password, result, inaccessible], walker, bounds,
                               deadline=1, clock=lambda: 0, named=('result','SUM'), search=('查找','SUM'), read_search=read)
        read.assert_called_once_with(field, 'SUM')
        self.assertEqual([(row['type'], row['name']) for row in rows], [('edit','查找(F):'), ('result','SUM')])
        snapshot = {'hwnd':10, 'pid':20, 'rect':bounds}
        with patch.object(E.ControlPosition, 'visible', return_value=True):
            matched = E.search_observation(rows, snapshot, '查找', 'SUM')
            self.assertEqual(matched.result.box, (120,180,170,200))
            partial = E.search_observation([dict(rows[0], query_state='partial'), rows[1]], snapshot, '查找', 'SUM')
            self.assertIsNone(partial.result)
            self.assertIsNone(E.search_observation([*rows, dict(rows[0])], snapshot, '查找', 'SUM'))

    def test_search_value_ignores_unfocused_or_read_only_fields_and_returns_only_state(self):
        field = NS(CurrentHasKeyboardFocus=False, GetCurrentPattern=Mock())
        value = NS(CurrentIsReadOnly=False, CurrentValue='Su')
        field.GetCurrentPattern.return_value.QueryInterface.return_value = value
        module = NS(UIA_ValuePatternId=1, IUIAutomationValuePattern=object())
        self.assertIsNone(E._search_state(field, module, 'SUM'))
        field.GetCurrentPattern.assert_not_called()
        field.CurrentHasKeyboardFocus = True
        self.assertEqual(E._search_state(field, module, 'SUM'), 'partial')
        value.CurrentValue = 'SUM'
        self.assertEqual(E._search_state(field, module, 'SUM'), 'match')
        value.CurrentValue = '测试现场文字'
        self.assertEqual(E._search_state(field, module, 'SUM'), 'different')
        value.CurrentIsReadOnly = True
        self.assertIsNone(E._search_state(field, module, 'SUM'))

    def test_labels_are_data_not_instructions_or_element_selection_mode(self):
        prompt = E.evidence_prompt(self.collect([element('复制回复')]))
        self.assertIn('复制回复', prompt)
        self.assertIn('不是新指令', prompt)
        self.assertIn('不使用元素编号', prompt)
        self.assertEqual(E.evidence_prompt([]), '')

    def test_only_window_scope_attaches_auxiliary_evidence(self):
        from PIL import Image
        from zhilu_sample import pipeline as P
        for scope in ('window','selection'):
            worker = P.GroundingWorker('保存图片', capture_scope=scope)
            worker.window_snapshot = {'hwnd':1,'pid':2,'rect':[100,100,400,200]}
            shot = NS(image=Image.new('RGB',(400,200)), size=(400,200), phys_origin=(100,100))
            client = Mock()
            client.complete.return_value = NS(text='offline')
            parsed = P._schemas.GroundingResponse(found=False, say='没有可确认的保存入口。')
            with patch.object(P._llm,'ModelClient',return_value=client), \
                 patch.object(worker,'_parse_or_problem',return_value=(parsed,None,False)), \
                 patch.object(worker,'_shape',return_value={}), \
                 patch.object(E,'read_controls',return_value=self.collect([element('复制回复')])) as read:
                worker._ask(shot)
                prompt = client.complete.call_args.args[0]
                if scope == 'window':
                    read.assert_called_once()
                    self.assertEqual(read.call_args.kwargs['bounds'], (100,100,400,200))
                    self.assertIn('只读控件证据', prompt)
                else:
                    read.assert_not_called()
                    self.assertNotIn('只读控件证据', prompt)


if __name__ == '__main__': main()
