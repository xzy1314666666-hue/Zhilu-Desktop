"""模型输出的契约 —— 单一事实源。"""

from __future__ import annotations

import re
from typing import Literal

import msgspec

# ─────────────────────────────────────────────────────────────────────────────
# 模型输出结构
# ─────────────────────────────────────────────────────────────────────────────


class GroundingResponse(msgspec.Struct, forbid_unknown_fields=True):
    """模型回答「目标在屏幕的哪里」。

    刻意做成扁平结构：嵌套会让模型更容易漏字段或多套一层。
    刻意不用 Optional 之外的花哨类型：模型对联合类型的支持普遍不稳。
    """

    # 目标在当前画面上是否可见。看不到时必须为 false —— 这是给模型的「合法拒答出口」。
    # Visor 的经验：逼模型猜坐标会产生错误高亮，比明确说"看不到"糟糕得多。
    found: bool

    #   此前没有这个字段 ⇒ 模型想说人话也无处可放，屏幕上只有本地模板句
    #   （旧版 overlay._answer_text 注释写着「想让屏幕上出现一句人话，只能在这儿造」）。
    #   PRD §3.2 本来就要求讲解（模式一「讲解文本框」/ 模式二「对问题进行讲解」）。
    say: str = ""
    task_relation: Literal['continue', 'aside', 'new', 'unknown'] = 'unknown'
    expects_click: bool = False
    task_complete: bool = False
    completion_evidence: str = ''

    #   （PRD §4.3 任务拆解），每步一句话、按先后顺序。say 管"当前这一步"，steps 管
    #   "整件事一共怎么走"——两者是分工，不是重复。
    #   ★ 类型写 `| None`（同下面的 bbox）：模型偶尔回 null，null 走容错不进重试；
    #     单步操作也给数组，纯问答用空数组。
    steps: list[str] | None = None
    branches: list[dict] | None = None
    step_state: Literal['unknown', 'current', 'blocked', 'complete'] = 'unknown'
    step_target: list[int] | None = None
    repair_steps: list[str] | None = None
    step_edit: Literal['keep', 'replace', 'skip'] | None = None
    replacement_step: str | None = None
    target_kind: Literal['none', 'control', 'save_commit'] | None = None
    save_checks: dict[str, bool | None] | None = None

    # 该控件的简短名称，例如「发送」「高级显示器设置」。用于给用户看的讲解文本。
    label: str = ""
    follow_state: Literal["unknown", "same_step", "advanced", "blocked", "unrelated"] = "unknown"
    follow_evidence: str = ""
    current_action: str = ""
    action_kind: Literal["operation", "entry"] = "operation"
    recovery_reason: str = ""
    input_text: str = ""
    completion_condition: str = ""
    current_step_index: int | None = None
    action_gesture: Literal['click', 'drag', 'confirm'] = 'confirm'
    select_tab: str = ''
    open_menu: dict[str, str] | None = None
    open_dialog: dict[str, str] | None = None
    set_checkbox: dict[str, str] | None = None
    demo_path: list[float] | None = None
    visible_actions: list[dict] | None = None

    # 当提示词提供了 UIA 元素编号列表时，用这个字段回答"是第几号元素"。
    # 这是精度最高的路径：坐标由代码从控件树取，不经过模型的坐标估计。
    element_id: int | None = None

    # 目标的中心点，【归一化】到 0..1（相对送进去的那张图，不是相对整个屏幕）。
    x: float | None = None
    y: float | None = None

    # 目标的包围框，【归一化】的 [x0, y0, x1, y1]，0..1，且必须 x0<x1、y0<y1。
    # 用数组而不是对象，是为了与上一条契约测试对齐——格式必须只说一种。
    bbox: list[float] | None = None

    # 模型对自己答案的把握程度，0..1。低于 0.5 的结果应当触发确认环节。
    confidence: float = 0.0

    # found=false 时说明为什么。例如「当前画面没有这个按钮」。
    reason: str = ""


# ─────────────────────────────────────────────────────────────────────────────
# 字段说明 —— 提示词从这里渲染
# ─────────────────────────────────────────────────────────────────────────────

# 任务拆解（PRD §4.3）的两个上限。★ 三个引用点（FIELD_SPECS 的渲染、prompts 的任务段、
# clamp_steps 的默认值）全部从这一个源出 —— 这就是本模块存在的理由（防两处漂移）。
STEPS_MAX_N     = 12   # 允许菜单、目录、文件名和保存分别成为可定位步骤
STEPS_MAX_CHARS = 120  # 可保留文件夹、文件名、保存格式等具体操作参数

FIELD_SPECS: dict[str, str] = {
    'task_complete': 'boolean。仅当当前截图能证明用户整个操作目标已经达到时填true；还要点击、输入、等待、询问或无法核实时填false。临时插问和纯内容解释不算完成原操作任务。完成时found=false、bbox=null、steps=[]、expects_click=false。',
    'completion_evidence': 'string。task_complete=true时用简短可读文字写当前截图上证明整个目标已达到的具体结果；用户自述、点击记录、历史建议和模型信心都不是证据。其余情况留空。',
    'expects_click': 'boolean。本轮是否明确要求用户点击当前框出的目标来完成操作。只有实际点击指引才填true；纯解释、临时插问、看不到目标、只需键盘输入、任务已完成时填false。',
    'task_relation': 'string。与提示中的保留任务关系：continue=继续该目标，aside=临时询问选项、内容或原理，new=明确开始另一目标；没有保留任务时填new。用户说“换个任务”或“新任务”，或者要求另一个独立目标，必须填new，不能因使用同一软件就填continue。“这个选项是什么意思”通常为aside，“下一步呢”通常为continue。不确定填unknown。',
    "found": 'boolean，必填。本轮需要标记的操作或解释目标是否在画面上真实可见。看不到就填false，绝不猜测。整个任务已完成、不再需要标记时填false；完成依据可见不等于仍有需要操作的目标。',
    "say": 'string，必填。用一至三句简洁回答当前的问题，突出动作、位置或内容要点，'
           '保留完成任务必需的信息与必要提醒。',
    "steps": f'string 数组。把用户这件事**从头到尾**拆成有序步骤，每步一句话'
             f'（≤ {STEPS_MAX_CHARS} 字），最多 {STEPS_MAX_N} 条；单步操作填一项，纯问答填 []。'
             f'★ 完整流程必须写在这里——不要只写在 say 里，'
             f'后续标记仅在visible_actions规则允许的同页稳定目标上提供。',
    "label": 'string。目标控件的简短名称，2-8 个字，例如「发送」「屏幕」。',
    'branches': 'array或null。仅在条件会改变下一动作时列出简短分支，最多4条，每条为{"after_step":步骤序号,"condition":"可核实的条件","instruction":"该条件下的做法"}。线性操作填空数组。不要把不可见选项写成当前确实存在。',
    'step_state': '仅步骤模式使用，值为 unknown、current、blocked 或 complete。',
    'step_target': '仅步骤模式使用，填写 [主编号, 子编号]，主步骤的子编号为 0。未核实时填 null。',
    'repair_steps': '仅步骤模式使用，填写出错步骤下按顺序执行的补救动作数组。',
    'step_edit': '仅当前任务局部调整使用。keep 保留；replace 替换指定步骤；skip 跳过指定步骤。',
    'replacement_step': '替换被指定步骤时填新的具体操作。',
    'target_kind': '定位结果类型。save_commit 表示真正提交保存的按钮，control 表示其他可操作控件。',
    'save_checks': '保存时按用户要求分别核对 directory、filename、format，只有可见证据充分才填 true。',
    'input_text': 'string。当前操作需要输入的完整具体内容；已知时必须准确保留用户指定的文字、文件名、路径或搜索词，不需要输入时为空。不得编造未知个人资料。',
    'completion_condition': 'string。当前操作段何时完成，用用户可理解的结果描述，例如填好各项后检查一遍；组合操作等待用户确认。',
    'action_kind': 'operation为修改内容或设置等持久结果；entry为打开菜单、进入页面、展开列表等临时入口。',
    'recovery_reason': 'string。重复已操作过的临时入口时，写当前截图可见的恢复理由，例如文件菜单当前已收起，需要重新打开以继续保存。没有截图依据时留空，不得用此字段绕过未完成的持久操作。',
    'follow_state': '自动任务观察时填 same_step（仍在这一步）、advanced（有证据已推进）、blocked（有障碍）、unrelated（只是无关操作）或unknown（证据不足）。普通问答填unknown。',
    'follow_evidence': '自动任务观察时简述具体视觉依据；不能只说画面变了。',
    'current_action': 'string。当前这一个动作，使用稳定、具体的动词和对象，例如“选择矩形工具”“选择蓝色”“在画布绘制矩形”；可组合成同一操作目的的连续动作，例如建立文本框并输入指定文字；标题简短，say完整说明，纯解释或整个任务完成时为空。',
    'current_step_index': 'integer 或 null。当前动作在完整 steps 中的序号，从 1 开始。需要继续尚未完成的流程时填真实序号，纯解释或无步骤时填 null。',
    'action_gesture': '当前动作的推进信号：click为一次单击，drag为在区域内拖动，confirm为文字输入、多次操作或需要用户确认。',
    'select_tab': '只在当前动作仅为单击切到一个已看见的页签时，原样填写页签名称，并将其写入 current_action。其余留空。',
    'open_menu': '只在当前一步为点击打开一个可见菜单、下一步为选择确定的菜单项时，填 opener（入口原名）和 next_item（紧接着找的项目原名）。否则省略。',
    'open_dialog': '单击可见按钮以打开标题已知的对话框，并知道下一项控件时填写。字段 opener、title、next_item 均用界面原名，role 为 button、checkbox、combobox、edit、radio、tabitem 或 splitbutton。',
    'set_checkbox': '当前一步或 open_dialog 紧接的一步只需勾选或取消勾选时填写。name 为复选框原名，state 为 checked 或 unchecked。若下一步控件的原名和类型确定，可另填 next_item 和 next_role。',
    'demo_path': '只在明确请求原位拖拽演示且起点终点都能核实时填写 [起点x, 起点y, 终点x, 终点y]，每个数是相对当前截图的 0..1 小数。普通问答、不可见或不确定时为 null。',
    'visible_actions': 'array。用于本地推进，最多4项有序后续操作。每项包含step_index（在steps中的序号）、action（短标题）、instruction（完整做法，必须能独立照做）、input_text（需要输入的完整具体内容，否则空）、completion_condition（何时完成）、bbox（0..1的四坐标，文字指导无需新定位时可null）、gesture（click/drag/confirm）、action_kind（普通操作为operation，打开菜单、切页或弹窗为entry）。序号必须连续，不得跳过中间操作。多个已知连续动作可合为一段并用confirm；输入文字、多控件表单、绘制后编辑等不能在首个点击或拖动后自动推进。未知新页面选项不能预编，打开新页面是本组最后一步。',
    "element_id": 'integer 或 null。仅当提示词提供了【元素编号列表】时使用，填目标元素的编号。',
    "x": 'number 或 null。目标中心的横向归一化坐标，0 表示最左、1 表示最右。直接写小数，不要算式或像素值。',
    "y": 'number 或 null。目标中心的纵向归一化坐标，0 表示最上、1 表示最下。直接写小数，不要算式或像素值。',
    "bbox": 'number 数组或 null，形如 [x0, y0, x1, y1]，四个数都在 0..1 之间，且 x0 < x1、y0 < y1。'
            '同样直接写小数，**小数点不能丢**（0.703 不要写成 703）。',
    "confidence": 'number，0..1。你对这次定位的把握。低于 0.5 就如实填。',
    "reason": 'string。found 为 false 时说明原因；found 为 true 时留空字符串。',
}


def assert_field_specs_match_struct() -> None:
    """契约自检：FIELD_SPECS 的键必须与 GroundingResponse 的字段完全一致。

    这条断言存在的唯一目的，就是让"提示词说的字段"和"解析器要的字段"
    不可能各自漂移。任何一方增删字段而忘了同步，都会在这里立刻炸掉。
    """
    struct_fields = set(GroundingResponse.__struct_fields__)
    spec_fields = set(FIELD_SPECS)
    if struct_fields != spec_fields:
        only_struct = struct_fields - spec_fields
        only_spec = spec_fields - struct_fields
        raise AssertionError(
            "模型输出契约漂移！FIELD_SPECS 与 GroundingResponse 的字段不一致。\n"
            f"  只在结构体里: {sorted(only_struct) or '无'}\n"
            f"  只在说明里  : {sorted(only_spec) or '无'}\n"
            "修改任一方时必须同步另一方。这正是 Visor 失败的根本原因。"
        )


def assert_examples_match_struct() -> None:
    """契约自检之二：**两个手写示例**必须能被解析器解出来。"""
    for name, text in (("render_example", render_example()),
                       ("render_refusal_example", render_refusal_example())):
        try:
            parse_response(text)
        except Exception as exc:                      # noqa: BLE001
            raise AssertionError(
                f"契约示例漂移！{name}() 渲染出来的例子，解析器解不出来："
                f"{type(exc).__name__}: {exc}\n原文：\n{text}"
            ) from exc


def render_contract_block(*, answer_style: str = 'brief') -> str:
    """渲染成提示词里那段 JSON 结构说明。由 FIELD_SPECS 生成，不手写。"""
    lines = ["{", ]
    fields = tuple(name for name in GroundingResponse.__struct_fields__
                   if name not in ('step_state', 'step_target', 'repair_steps', 'step_edit',
                                   'replacement_step', 'target_kind', 'save_checks'))
    for i, name in enumerate(fields):
        comma = "" if i == len(fields) - 1 else ","
        spec = FIELD_SPECS[name]
        if name == 'say' and answer_style == 'detailed':
            spec = ('string，必填。详细回答用户当前的问题，按需分段说明操作方法、作用、'
                    '原因和必要提醒；不设固定句数，不重复凑字，不展示内部推理过程。')
        lines.append(f'  "{name}": <{spec}>{comma}')
    lines.append("}")
    return "\n".join(lines)


def render_example() -> str:
    """一个填好的例子。给模型看具体形状，比抽象描述有效得多。"""
    return """{
  "found": true,
  "say": "在下方输入框填写“周会安排”，检查好后继续。",
  "steps": ["在下面的输入框里写好要发的内容", "点一下输入框右边那个圆形按钮，消息就发出去了"],
  "label": "输入框",
  "current_action": "填写消息",
  "input_text": "周会安排",
  "completion_condition": "内容填写并检查好后继续。",
  "current_step_index": 1,
  "action_gesture": "confirm",
  "visible_actions": [{"step_index": 2, "action": "发送消息", "instruction": "检查内容后点击发送按钮。", "input_text": "", "completion_condition": "消息出现在对话中。", "gesture": "click", "bbox": [0.858, 0.922, 0.888, 0.960]}],
  "element_id": null,
  "x": 0.58,
  "y": 0.941,
  "bbox": [0.320, 0.922, 0.840, 0.960],
  "confidence": 0.9,
  "reason": ""
}"""


def render_refusal_example() -> str:
    """拒答的例子。必须有——否则模型宁可选一个错误的框也不肯说"看不到"。"""
    return """{
  "found": false,
  "say": "当前画面里没有「导出为 PDF」这个按钮，可能需要先打开文件菜单。",
  "steps": [],
  "label": "",
  "element_id": null,
  "x": null,
  "y": null,
  "bbox": null,
  "confidence": 0.0,
  "reason": "当前画面里没有『导出为 PDF』这个按钮，可能需要先打开文件菜单。"
}"""


# ─────────────────────────────────────────────────────────────────────────────
# 解析后的两道闸（2026-10-11 live 后加：算式救援 + 值域自检）
# ─────────────────────────────────────────────────────────────────────────────

# 值位置出现的「a/b」算式。模型偶尔把归一化坐标写成「像素 ÷ 图尺寸」
# （实测抓到的原文：`"y": 692/1080`）。JSON 语法不允许算式，严格解析必崩。
_ARITH = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)(?![\d.])")


def _fold_arithmetic(text: str) -> tuple[str, int]:
    """把「数字/数字」折叠成除法结果：返回 (新文本, 替换处数)。

    ★ 只在**严格解析已经失败之后**才走这条路（见 parse_response）——合格回答
    里的文本（比如 reason 里出现「24/7」）永远不会被改写，零误报的前提就在这。
    """
    n = 0

    def sub(m: re.Match) -> str:
        nonlocal n
        a, b = float(m.group(1)), float(m.group(2))
        if b == 0:
            return m.group(0)            # 分母 0 不折，留给解析去报错
        n += 1
        return repr(a / b)

    return _ARITH.sub(sub, text), n


def check_ranges(resp: GroundingResponse) -> list[str]:
    """值域闸：x / y / bbox 必须都在 0..1。返回问题清单（空 = 干净）。"""
    if not resp.found:
        return []
    bad: list[str] = []
    for name in ("x", "y"):
        v = getattr(resp, name)
        if v is not None and not (0.0 <= v <= 1.0):
            bad.append(f"{name}={v}")
    if resp.bbox is not None:
        if len(resp.bbox) != 4:
            bad.append(f"bbox 长度={len(resp.bbox)}")
        else:
            x0, y0, x1, y1 = resp.bbox
            for nm, v in (("x0", x0), ("y0", y0), ("x1", x1), ("y1", y1)):
                if not (0.0 <= v <= 1.0):
                    bad.append(f"bbox.{nm}={v}")
            if not (x0 < x1 and y0 < y1):
                bad.append(f"bbox 顺序不对: {resp.bbox}")
    return bad


def normalize_completion(resp: GroundingResponse) -> None:
    """完成不再定位；仍要求操作或没有依据时，不接受完成状态。"""
    valid = bool(resp.task_complete and resp.completion_evidence.strip() and resp.say.strip()
                 and not resp.expects_click and not resp.steps and not resp.current_action.strip()
                 and not resp.input_text.strip() and not resp.visible_actions and not resp.current_step_index
                 and resp.action_gesture == 'confirm')
    resp.task_complete = valid
    if valid:
        resp.found = False
        resp.element_id = resp.x = resp.y = resp.bbox = None
        resp.label = ''


def repair_slipped_bbox(resp: GroundingResponse) -> tuple[GroundingResponse, bool]:
    """小数滑位还原：把误写成 `703` / `997.0` 的归一化值按 ÷1000 还原。"""
    if not resp.found or not resp.bbox or len(resp.bbox) != 4:
        return resp, False
    if not any(v > 1.0 for v in resp.bbox):
        return resp, False
    fixed = [v / 1000.0 if v > 1.0 else v for v in resp.bbox]
    x0, y0, x1, y1 = fixed
    ok = (all(0.0 <= v <= 1.0 for v in fixed) and x0 < x1 and y0 < y1)
    # 中心点若也在，不得因为"只还原了 bbox"而把非法中心点放行。
    if ok:
        ok = all(v is None or 0.0 <= v <= 1.0 for v in (resp.x, resp.y))
    if not ok:
        return resp, False
    resp.bbox = fixed          # msgspec.Struct 默认可变；就地改写我们自己解析出来的对象
    return resp, True


# 模型爱在步骤前面自己写编号（"1. " / "1、" / "- " …）。面板与气泡**自己画编号**，
# 不剥的话屏上就是「1. 1. 打开设置」。
_ENUM_PREFIX = re.compile(r"^\s*(?:\d{1,2}\s*[.、,，)）:：]|[-—•*·]\s*)\s*")


def clamp_steps(steps, *, max_n: int = STEPS_MAX_N,
                max_chars: int = STEPS_MAX_CHARS) -> tuple[list[str], int, int]:
    """模型的 `steps` → `(留下的列表, 丢掉的条数, 截短的条数)`。**永不抛异常**。

    ★ 为什么护栏放在这儿而不是 `check_ranges`：steps 再离谱也变不成"画错位置的框"
      （同 confidence/label 那条边界），不值得为它触发一次花钱的重试 —— 所以它
      **不进值域闸**，只在落产物前收拾干净，并把收拾的读数记进产物（>`0` 说明模型跑飞了）。
    规则：非 list/None ⇒ 全丢；非字符串条目、空白条目、剥掉编号前缀后为空 ⇒ 丢；
    每条折成一行（内部换行/连续空白压成单个空格 —— 它要进对话气泡与提示词，
    带换行会把"用户问／你答"的结构撑断）；超长 ⇒ 截到 `max_chars` 并以 `…` 收尾
    （长度**恰好** `max_chars`，探针按 `==` 钉）；条数超了**从头留** `max_n` 条
    （计划的开头最有用）。
    """
    if not isinstance(steps, list):
        return [], 0, 0
    kept: list[str] = []
    dropped = clipped = 0
    for it in steps:
        if not isinstance(it, str):
            dropped += 1
            continue
        s = " ".join(it.split())                    # 折成一行 + 去首尾空白
        s = _ENUM_PREFIX.sub("", s).strip()
        if not s:
            dropped += 1
            continue
        if len(s) > max_chars:
            s = s[:max_chars - 1] + "…"
            clipped += 1
        kept.append(s)
    if len(kept) > max_n:
        dropped += len(kept) - max_n
        kept = kept[:max_n]
    return kept, dropped, clipped


def _response_json(raw: str) -> str:
    text = raw.strip()

    # 模型经常不守"只输出 JSON"的规矩，会包上 ```json 围栏或加一句客套话。
    # 宽容抽取，但校验严格——这两件事不矛盾。
    if text.startswith("```"):
        first_newline = text.find("\n")
        text = text[first_newline + 1:] if first_newline != -1 else text
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        text = text.strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start:end + 1]

    if not text:
        raise ValueError("模型返回了空内容")
    return text


class RelationResponse(msgspec.Struct):
    say: str
    can_verify: bool = False


def parse_relation_response(raw: str) -> RelationResponse:
    return msgspec.json.decode(_response_json(raw), type=RelationResponse)


def parse_response(raw: str) -> GroundingResponse:
    """解析模型输出。失败抛 msgspec.ValidationError 或 ValueError。"""
    text = _response_json(raw)

    try:
        return msgspec.json.decode(text.encode("utf-8"), type=GroundingResponse)
    except msgspec.ValidationError as exc:
        if 'unknown field `conf`' not in str(exc):
            raise
        payload = msgspec.json.decode(text)
        # 实测模型有时将置信度缩写为 conf，其他字段仍按原契约校验。
        alias = payload.pop('conf')
        if 'confidence' not in payload:
            if type(alias) not in (int, float) or not 0 <= alias <= 1:
                raise
            payload['confidence'] = alias
        return msgspec.convert(payload, type=GroundingResponse)
    except msgspec.DecodeError:
        # ★ 算式救援：只有在语法**已经坏了**的情况下才折叠重试；没折到任何
        #   算式就原样抛回（免得把报错点搬到一个更难查的位置）。
        folded, n = _fold_arithmetic(text)
        if n == 0:
            raise
        return msgspec.json.decode(folded.encode("utf-8"), type=GroundingResponse)
