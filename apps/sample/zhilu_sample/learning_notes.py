"""从明确开启的练习整理笔记，只写到用户授权的 Vault 子目录。"""
from dataclasses import dataclass, field
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlencode
from uuid import uuid4


SETTINGS_KEY = 'learning/obsidian_vault'
FOLDER = '指路学习'
HINT_LEVELS = ('位置提示', '动作提示', '原位演示')
SPREADSHEETS = ('calc', 'libreoffice calc', 'excel', 'microsoft excel')


def clean_text(value):
    # 写成普通 Markdown 文本，避免屏幕内容被保存为外链、附件或嵌入。
    text = re.sub(r'\b(?:https?|file|obsidian)://\S+', '［地址］', ' '.join(value.split()), flags=re.I)
    text = re.sub(r'\b[A-Za-z]:[\\/]\S+', '［路径］', text)
    text = re.sub(r'[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}', '［邮箱］', text)
    return re.sub(r'([\\`*_{}\[\]<>|!~])', r'\\\1', text)[:220]


def file_part(value, max_size):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f#\[\]^!]', ' ', clean_text(value))
    value = ' '.join(value.split())[:max_size].strip(' .')
    if not value or value.split('.')[0].upper() in {
        'CON', 'PRN', 'AUX', 'NUL', *(f'{prefix}{n}' for prefix in ('COM', 'LPT') for n in range(10))
    }:
        return '学习练习'
    return value


@dataclass
class LearningSession:
    goal: str
    application: str = '软件练习'
    identifier: str = field(default_factory=lambda: uuid4().hex)
    verified: list = field(default_factory=list)
    obstacles: list = field(default_factory=list)
    confirmed_inputs: int = 0
    replay: 'ReplayReport | None' = None
    confirmed_steps: list = field(default_factory=list)

    @classmethod
    def from_task(cls, goal, verified, confirmed, obstacles=()):
        session = cls(goal)
        for action, observed in verified.items():
            session.record(action, observed)
        for action, recovery in obstacles:
            session.record(action, recovery, blocked=True)
        session.confirmed_steps = [clean_text(action) for action in confirmed if action not in verified][:20]
        return session

    @property
    def has_notes(self):
        return bool(self.verified or self.obstacles or self.confirmed_inputs or self.confirmed_steps
                    or (self.replay and (self.replay.observation or self.replay.hints)))

    def confirm_input(self):
        self.confirmed_inputs += 1

    def record(self, action, observed, *, blocked=False):
        items = self.obstacles if blocked else self.verified
        entry = (clean_text(action), clean_text(observed))
        if entry[1] and entry not in items and len(items) < 20:
            items.append(entry)

    def context(self):
        verified = '\n'.join(f'已经核实：{action} → {fact}' for action, fact in self.verified[-8:])
        obstacles = '\n'.join(f'此前遇到：{fact}' for _, fact in self.obstacles[-4:])
        confirmed = (
            f'用户自行确认完成了 {self.confirmed_inputs} 次输入，具体内容没有核实。'
            if self.confirmed_inputs else ''
        )
        return '\n'.join(part for part in (verified, obstacles, confirmed) if part)

    def note(self):
        if self.replay:
            return self.replay_note()
        lines = [f'# {clean_text(self.application)} · {clean_text(self.goal)}', '', '## 什么时候用',
                 '', clean_text(self.goal), '']
        if self.verified:
            suggestion = replay_suggestion(self.application, self.goal, self.verified)
            if suggestion:
                lines += ['> [!question] 下次先试这道题', f'> {clean_text(suggestion)}',
                          '> 先自己做。卡住时再打开位置或动作提示。', '']
            elif verified_sheet(self.application, self.goal, tuple(fact for _, fact in self.verified)):
                lines += ['> [!question] 下次先试这道题', '> 从当前工作簿选一张其他表，试着切过去。', '']
            lines += ['## 最短复现步骤', '']
            lines += [f'{i}. {action}。' for i, (action, _) in enumerate(self.verified, 1)]
            lines += ['', '## 怎么知道做对了', '']
            lines += [f'- 核实依据：{fact}' for _, fact in self.verified]
            lines += ['', '## 下次独立复做', '',
                      '切回原软件，从指路的更多菜单选「从笔记复练」，再选这篇笔记。'
                      '换一份素材或一个目标位置，先独立完成，再核对结果。']
        else:
            lines += ['## 待核实', '', '这次练习没有核实到成功结果。']
        if self.confirmed_inputs or self.confirmed_steps:
            lines += ['', '## 自己确认的步骤', '']
            lines += [f'- {action}' for action in self.confirmed_steps]
            if self.confirmed_inputs:
                lines.append(f'- 确认完成 {self.confirmed_inputs} 次输入。具体内容由自己检查。')
        if self.obstacles:
            lines += ['', '## 看到的障碍', ''] + [f'- {action} · {fact}' if action else f'- {fact}'
                                                   for action, fact in self.obstacles]
        return '\n'.join(lines) + '\n'

    def replay_note(self):
        report = self.replay
        outcome = ('查证完成，使用了指路提示' if report.hints else '独立完成，本轮未使用指路提示'
                   ) if report.verified else '结果尚未核实'
        lines = [f'# {clean_text(self.application)} · 复练', '',
                 '## 这次换了什么', '', clean_text(self.goal), '',
                 '## 结果', '', outcome]
        if report.observation:
            label = '控件核实' if report.local_evidence else '画面对照'
            lines += ['', f'- {label}：' + clean_text(report.observation)]
        if report.hints:
            lines += ['', '## 在哪一步求助', '']
            lines += [f'- {clean_text(action)} · {HINT_LEVELS[level-1]}' for action, level in report.hints.items()]
        if self.obstacles:
            lines += ['', '## 看到的障碍', ''] + [f'- {fact}' for _, fact in self.obstacles]
        return '\n'.join(lines) + '\n'


@dataclass(frozen=True)
class ReplayRecipe:
    vault: Path
    path: Path
    application: str
    goal: str
    steps: tuple
    evidence: tuple


def named_video_drop(goal, application):
    match = re.fullmatch(
        r'把\s+([^\\/:<>|?*\r\n]{1,64}\.[A-Za-z0-9]{2,5})\s*'
        r'(?:从\s*(?:Kdenlive\s*)?项目素材库)?\s*(?:拖到|放到|拖入)\s*(V[1-9]\d?)\s*(?:视频)?(?:轨道)?[。.]?',
        goal.strip())
    return match.groups() if application.casefold() == 'kdenlive' and match else None


def recorded_search(steps, evidence):
    from .guidance import search_query
    for action, fact in zip(steps, evidence):
        match = re.fullmatch(r'结果列表显示「([^」]+)」。?', fact)
        if match:
            for field in ('查找', '搜索', '筛选'):
                if search_query({'label': field, 'current_action': action},
                                {'current_action': f'结果列表显示「{match[1]}」'}) == match[1]:
                    yield field, match[1]


def search_replay_term(goal):
    # 引号里的整段是查找词，避免把「并导出」之类的后续要求误当成词的一部分。
    match = re.fullmatch(r'(?:查找|搜索)(?:\s*「([^「」]{1,64})」|\s*“([^“”]{1,64})”'
                         r'|\s+([A-Za-z][A-Za-z0-9_.]{0,47}?))[。.]?', goal.strip())
    if not match:
        return ''
    term = next(part for part in match.groups() if part is not None)
    return term.strip() if term.isprintable() else ''


def sheet_name(goal):
    match = re.fullmatch(r'切(?:换)?[到至]\s*「?([^「」\\\r\n]{1,31}?)」?\s*工作表[。.]?', goal.strip())
    return match[1].strip() if match else ''


def verified_sheet(application, goal, evidence):
    name = sheet_name(goal)
    if (name and application.casefold() in (*SPREADSHEETS, '软件练习')
            and f'已切到「{name}」。' in evidence):
        return name
    return ''


def replay_suggestion(application, goal, verified):
    """只从程序能辨认的、已核实的原题提出一个可编辑的复练条件。"""
    if drop := named_video_drop(goal, application):
        clip, track = drop
        other = {'V1': 'V2', 'V2': 'V1'}.get(track)
        track_label = rf'(?<![A-Za-z0-9]){track}(?![A-Za-z0-9])'
        if other and clean_text(clip) == clip and any(clip.casefold() in fact.casefold() and re.search(track_label, fact)
                         and any(word in fact for word in ('出现', '已在', '位于', '落到', '放到', '拖到'))
                         and not any(word in fact for word in ('未', '没有', '不在')) for _, fact in verified):
            return f'把 {clip} 拖到 {other} 视频轨道'
    if verified and application.casefold() in SPREADSHEETS:
        query = search_replay_term(goal).casefold()
        steps, evidence = zip(*verified)
        if query in ('sum', 'average') and any(term.casefold() == query for _, term in recorded_search(steps, evidence)):
            return '查找 ' + ('AVERAGE' if query == 'sum' else 'SUM')
    return ''


@dataclass
class ReplayReport:
    recipe: ReplayRecipe
    hints: dict = field(default_factory=dict)
    observation: str = ''
    verified: bool = False
    local_evidence: bool = False

    def reveal(self, action, level):
        if action not in self.hints and len(self.hints) >= 20:
            return
        self.hints[action] = max(level, self.hints.get(action, 0))


@dataclass(frozen=True)
class NoteDraft:
    vault: Path
    path: Path
    text: str
    review: bool
    existing: bool = False


def vault_path(folder):
    path = Path(folder).resolve(strict=True)
    if not path.is_dir() or not (path / '.obsidian').is_dir():
        raise ValueError('请选择 Obsidian 中已经打开过的保管库文件夹。')
    return path


def within(vault, path):
    full = path.resolve(strict=False)
    if not full.is_relative_to(vault) or full != path:
        raise ValueError('学习笔记目录指向其他位置，请重新选择。')
    return full


def read_replay_recipe(folder, path):
    return _read_recipe(vault_path(folder), Path(path), follow_source=True)


def _read_recipe(vault, path, *, follow_source=False, source_link=''):
    path = within(vault, path)
    if not path.is_relative_to(vault / FOLDER) or path.suffix.casefold() != '.md':
        raise ValueError('请选择保管库「指路学习」下的练习笔记。')
    with path.open('rb') as file:
        data = file.read(180_001)
    if len(data) > 180_000:
        raise ValueError('练习笔记太长，无法载入。')
    text = data.decode('utf-8-sig')
    if not re.match(r'<!-- zhilu-note:[0-9a-f]{16} -->\r?\n', text):
        raise ValueError('请选择由指路保存的练习笔记。')
    if source_link and source_link not in text.splitlines():
        raise ValueError('这篇补记没有链接到所选练习。')
    sections = {}
    heading = ''
    application = ''
    replay_note = False
    for line in text.splitlines():
        if line.startswith('# ') and not application:
            application = line[2:].split(' · ', 1)[0].strip()[:50]
            replay_note = line.endswith(' · 复练')
        elif line.startswith('## '):
            heading = line[3:].strip()
            sections.setdefault(heading, [])
        elif heading and line.strip() and len(sections[heading]) < 20:
            sections[heading].append(line.strip()[:220])
    goals = sections.get('什么时候用', ())
    steps = tuple(re.sub(r'^\d+\.\s+', '', row) for row in sections.get('最短复现步骤', ())
                  if re.match(r'^\d+\.\s+', row))
    evidence = tuple(row.split('：', 1)[1] for row in sections.get('怎么知道做对了', ())
                     if row.startswith(('- 核实依据：', '- 画面对照：')))
    if not (application and goals and steps and evidence):
        if follow_source and application and goals and '待核实' in sections:
            supplement = _verified_supplement(vault, path, application, goals[0])
            if supplement:
                return supplement
        if follow_source and replay_note:
            link = re.search(r'^原学习笔记 \[\[([^\[\]#|\r\n]+)\]\]\r?$', text, re.MULTILINE)
            if link:
                original = vault / (link[1] + '.md')
                try:
                    return _read_recipe(vault, original)
                except FileNotFoundError as exc:
                    raise ValueError('找不到原学习笔记。请选择一篇仍有已核实步骤的笔记。') from exc
        raise ValueError('这篇笔记还没有已核实的步骤。请选择原学习笔记。')
    return ReplayRecipe(vault, path, application, goals[0], steps, evidence)


def _verified_supplement(vault, path, application, goal):
    """原笔记只有待核实记录时，找同一练习里最新的已核实补记。"""
    source = path.relative_to(vault).with_suffix('').as_posix()
    source_link = f'原学习笔记 [[{source}]]'
    name = re.compile(re.escape(path.stem) + r' 补记 [0-9a-f]{8}\.md')
    candidates = []
    for candidate in path.parent.iterdir():
        if name.fullmatch(candidate.name):
            try:
                local = within(vault, candidate)
                candidates.append((local.stat().st_mtime_ns, local.name, local))
            except (OSError, ValueError):
                continue
    for _, _, candidate in sorted(candidates, reverse=True):
        try:
            recipe = _read_recipe(vault, candidate, source_link=source_link)
        except (OSError, ValueError):
            continue
        if recipe.application == application and recipe.goal == goal:
            return recipe
    return None


def choose_replay(owner):
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

    current = QSettings(owner.SETTINGS_ORG, owner.SETTINGS_APP).value(SETTINGS_KEY, '', type=str)
    if current:
        try:
            current = str(vault_path(current))
        except (OSError, ValueError):
            QMessageBox.information(owner.content, '从笔记复练', '之前选的 Obsidian 库现在打不开。请重新选择库文件夹。')
            current = ''
    current = current or pick_vault(owner)
    if not current:
        return None
    vault = Path(current)
    try:
        library = within(vault, vault / FOLDER)
        has_notes = any(path.is_file() for path in library.rglob('*.md'))
    except (OSError, ValueError):
        QMessageBox.information(owner.content, '从笔记复练', '读不到库里的「指路学习」目录。检查目录后再试。')
        return None
    if not has_notes:
        QMessageBox.information(owner.content, '从笔记复练',
                                '这个库里还没有指路的学习笔记。先完成一次练习，保存笔记后再来复练。')
        return None
    selected, _ = QFileDialog.getOpenFileName(owner.content, '选择学习笔记或复练记录',
                                              str(library), 'Markdown (*.md)')
    if not selected:
        return None
    try:
        recipe = read_replay_recipe(current, selected)
    except (OSError, ValueError) as exc:
        message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else '无法读取这篇学习笔记。'
        QMessageBox.information(owner.content, '从笔记复练', message)
        return None
    selected_path = Path(selected)
    from_supplement = recipe.path != selected_path and recipe.path.name.startswith(selected_path.stem + ' 补记 ')
    from_result = recipe.path != selected_path and not from_supplement
    suggestion = '' if from_result else replay_suggestion(
        recipe.application, recipe.goal, tuple(zip(recipe.steps, recipe.evidence)))
    prompt = ('可以用下面的复练题，也可以换成你当前能做的目标。' if suggestion
              else '换一个具体条件，写下要完成的结果。')
    if verified_sheet(recipe.application, recipe.goal, recipe.evidence):
        prompt = '选一张当前工作簿里已有的其他表，写成「切到表名工作表」。'
    elif not suggestion and any(recorded_search(recipe.steps, recipe.evidence)):
        prompt = '换一个查找词，例如 查找「海岸」。'
    elif from_result:
        prompt = '已找到原学习笔记。写下这次想换的素材或目标位置。'
    if from_supplement:
        prompt = '已找到后来核实的补记。' + prompt
    goal, accepted = QInputDialog.getText(owner.content, '换个条件复练',
        f'原练习：{recipe.goal}\n{prompt}', text=suggestion)
    if not accepted or not goal.strip():
        return None
    # 引号内可能有连续空格，交给本地查找时要保留用户输入的原样。
    normalized = goal.strip() if search_replay_term(goal) else ' '.join(goal.split())
    return recipe, normalized[:180]


def draft_for(folder, session):
    vault = vault_path(folder)
    app = file_part(session.application, 34)
    title = file_part(session.goal, 52)
    identity = sha256((session.application.casefold() + '\n' + ' '.join(session.goal.split()).casefold()).encode()).hexdigest()[:8]
    directory = within(vault, vault / FOLDER / app)
    base = within(vault, directory / f'{title} {identity}.md')
    body = session.note()
    if session.replay and session.replay.recipe.vault == vault:
        original = session.replay.recipe.path
        if original.is_relative_to(vault / FOLDER):
            link = original.relative_to(vault).with_suffix('').as_posix()
            if not any(char in link for char in '[]|#\n\r'):
                body += f'\n原学习笔记 [[{link}]]\n'
    signature = sha256(body.encode()).hexdigest()[:16]
    marker = f'<!-- zhilu-note:{signature} -->'
    text = f'{marker}\n<!-- zhilu-session:{session.identifier} -->\n\n{body}'
    if not base.exists():
        return NoteDraft(vault, base, text, False)
    if base.is_file() and base.stat().st_size < 2_000_000 and marker in base.read_text(encoding='utf-8', errors='replace'):
        return NoteDraft(vault, base, text, False, True)
    # 补记与原笔记建立双链。保留 Obsidian 里可能尚未保存的正文。
    supplement = within(vault, directory / f'{title} {identity} 补记 {signature[:8]}.md')
    link = base.relative_to(vault).with_suffix('').as_posix()
    text += f'\n原学习笔记 [[{link}]]\n'
    return NoteDraft(vault, supplement, text, True, supplement.exists())


def write_note(draft):
    if draft.existing:
        return False
    within(draft.vault, draft.path.parent).mkdir(parents=True, exist_ok=True)
    within(draft.vault, draft.path)
    with NamedTemporaryFile(dir=draft.path.parent, suffix='.tmp', delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(draft.text.encode('utf-8'))
            file.flush()
            os.fsync(file.fileno())
            file.close()
            # Windows 的 rename 遇到已存在文件会保持原文件。
            if os.name == 'nt':
                os.rename(temporary, draft.path)
            else:
                os.link(temporary, draft.path)
        finally:
            file.close()
            temporary.unlink(missing_ok=True)
    return True


def note_uri(draft):
    return 'obsidian://open?' + urlencode({'path': str(draft.path)}, quote_via=quote)


def pick_vault(owner):
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QFileDialog, QMessageBox
    settings = QSettings(owner.SETTINGS_ORG, owner.SETTINGS_APP)
    selected = QFileDialog.getExistingDirectory(owner.content, '选择 Obsidian Vault',
                                                 settings.value(SETTINGS_KEY, '', type=str))
    if not selected:
        return ''
    try:
        folder = str(vault_path(selected))
    except (OSError, ValueError):
        QMessageBox.warning(owner.content, '学习笔记', '请选择 Obsidian 中已经打开过的保管库文件夹。')
        return ''
    decision = QMessageBox.question(owner.content, '允许写入学习笔记',
        '练习结束后自动将新笔记写入此 Vault 的「指路学习」目录。同一技能的新发现会先预览。')
    if decision != QMessageBox.StandardButton.Yes:
        return ''
    settings.setValue(SETTINGS_KEY, folder)
    settings.sync()
    return folder


def export_session(owner, session):
    from PyQt6.QtCore import QFile, QSettings, Qt, QUrl
    from PyQt6.QtGui import QDesktopServices
    from PyQt6.QtWidgets import QMessageBox
    parent = owner.content
    current = QSettings(owner.SETTINGS_ORG, owner.SETTINGS_APP).value(SETTINGS_KEY, '', type=str)
    current = current or pick_vault(owner)
    if not current:
        return False
    try:
        draft = draft_for(current, session)
        if draft.review and not draft.existing:
            preview = QMessageBox(parent)
            preview.setWindowTitle('预览补记')
            preview.setTextFormat(Qt.TextFormat.PlainText)
            preview.setText('这是同一技能的新发现。确认后将写成一篇链接到原笔记的补记。')
            preview.setDetailedText(draft.text)
            save = preview.addButton('保存补记', QMessageBox.ButtonRole.AcceptRole)
            preview.addButton(QMessageBox.StandardButton.Cancel)
            preview.exec()
            if preview.clickedButton() is not save:
                return False
        created = write_note(draft)
    except (OSError, ValueError):
        QMessageBox.warning(parent, '学习笔记', '这次没有写入笔记。请检查 Vault 路径或写入权限后重试。')
        return False
    dialog = QMessageBox(parent)
    dialog.setWindowTitle('学习笔记')
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    dialog.setText(f'笔记位于「{FOLDER}」\n{draft.path.stem}')
    launch = dialog.addButton('在 Obsidian 中打开', QMessageBox.ButtonRole.AcceptRole)
    reveal = dialog.addButton('打开所在文件夹', QMessageBox.ButtonRole.ActionRole)
    undo = dialog.addButton('撤销本次写入', QMessageBox.ButtonRole.ActionRole) if created else None
    dialog.addButton(QMessageBox.StandardButton.Close)
    dialog.exec()
    if dialog.clickedButton() is launch:
        if not QDesktopServices.openUrl(QUrl(note_uri(draft))):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(draft.path.parent)))
    elif dialog.clickedButton() is reveal:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(draft.path.parent)))
    if undo is not None and dialog.clickedButton() is undo:
        try:
            if within(draft.vault, draft.path).read_bytes() == draft.text.encode('utf-8'):
                moved, _ = QFile.moveToTrash(str(draft.path))
                if moved:
                    return False
        except (OSError, ValueError):
            pass
        QMessageBox.information(parent, '学习笔记', '笔记内容已变化或暂时无法撤销，请在 Obsidian 查看。')
    return True
