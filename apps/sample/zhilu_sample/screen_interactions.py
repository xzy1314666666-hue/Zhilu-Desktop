"""按需截取一帧或一对画面，承载桌面上的回看、连线、演示和引用。"""
import time
from dataclasses import dataclass

from PyQt6.QtCore import QObject, QPoint, QRect, QTimer, Qt
from PyQt6.QtGui import QGuiApplication

from .screen_interaction_view import ReferenceCard, ScreenCard, ScreenDrawing
from .win32 import mousehook
from .win32.shell import key_down
from .window_target import WindowRef, api_instance, foreground_target, popup_snapshot, snapshot_valid, target_rect, task_window_at


PRESSES = (mousehook.WM_LBUTTONDOWN, mousehook.WM_RBUTTONDOWN, mousehook.WM_MBUTTONDOWN,
           mousehook.WM_XBUTTONDOWN)
RELEASES = (mousehook.WM_LBUTTONUP, mousehook.WM_RBUTTONUP, mousehook.WM_MBUTTONUP,
            mousehook.WM_XBUTTONUP)
MATCHED_RELEASE = dict(zip(PRESSES, RELEASES))


@dataclass(frozen=True)
class RelationProbe:
    snapshot: dict
    start: tuple[int, int]
    end: tuple[int, int]
    revision: int


@dataclass(frozen=True)
class SelectionRead:
    kind: str
    target: WindowRef
    start: tuple[int, int] | None
    end: tuple[int, int]
    revision: int
    snapshot: dict | None


def selected_crop(shot, start, end=None, *, mark=False):
    """把虚拟桌面物理坐标裁成同一张采集图内的局部画面。"""
    w, h = shot.size
    x, y = round(start[0] - shot.phys_origin[0]), round(start[1] - shot.phys_origin[1])
    u, v = (round(end[0] - shot.phys_origin[0]), round(end[1] - shot.phys_origin[1])) if end else (x, y)
    if not (0 <= x < w and 0 <= y < h and 0 <= u < w and 0 <= v < h):
        raise ValueError('所选位置超出了实际取得的窗口画面。')
    if end and abs(x - u) >= 8 and abs(y - v) >= 8:
        box = (min(x, u), min(y, v), max(x, u) + 1, max(y, v) + 1)
    else:
        dx, dy = round(135 * shot.scale), round(58 * shot.scale)
        box = (max(0, x - dx), max(0, y - dy), min(w, x + dx), min(h, y + dy))
    image = shot.image.crop(box)
    if mark:
        from PIL import ImageDraw
        a, b = x - box[0], y - box[1]
        ImageDraw.Draw(image).ellipse((a - 8, b - 8, a + 8, b + 8), outline='#16bfd8', width=2)
    image.thumbnail((1100, 800))
    return image


def practice_examples(shot, plan):
    """复用这一步的操作前截图，只从需要看的位置取小图。"""
    if shot is None or plan.kind in ('type', 'shortcut'):
        return ()
    from PIL.ImageQt import ImageQt
    if plan.kind in ('drag', 'slider'):
        regions = (('拖动起点 · 操作前', plan.source), ('目标位置 · 操作前', plan.target))
    else:
        regions = (('原软件局部 · 操作前', plan.source),)
    examples = []
    for title, (left, top, right, bottom) in regions:
        x, y = (left+right)//2, (top+bottom)//2
        # 长轨道和大列表的边缘包含轨名、栏名等辨认依据。
        if right - left > 270 * shot.scale:
            x = left + round(18 * shot.scale)
        if bottom - top > 116 * shot.scale:
            y = top + round(24 * shot.scale)
        try:
            image = selected_crop(shot, (x, y), mark=True)
        except ValueError:
            continue
        examples.append((title, ImageQt(image)))
    return tuple(examples)


def changed_patch(before, after):
    if before.phys_origin != after.phys_origin or before.size != after.size or before.scale != after.scale:
        return None
    box = changed_pixels(before.image, after.image).getbbox()
    if not box:
        return None
    left, top, right, bottom = box
    padded = (max(0, left - 6), max(0, top - 6), min(before.size[0], right + 6), min(before.size[1], bottom + 6))
    return padded, before.image.crop(padded)


def changed_pixels(before, after):
    from PIL import ImageChops
    r, g, b = ImageChops.difference(before, after).split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b).point([0] * 23 + [255] * 233)


def relation_change(before, after, probe):
    """仅比较 B 周围实际取得的像素，略过小噪声和单条细光标。"""
    x, y = (coordinate - origin for coordinate, origin in zip(probe.end, before.phys_origin))
    width, height = before.size
    separation = max(abs(a - b) for a, b in zip(probe.start, probe.end))
    limit = (separation - 1) // 2
    dx, dy = min(limit, round(40 * before.scale)), min(limit, round(26 * before.scale))
    left, top = max(0, x - dx), max(0, y - dy)
    area = (left, top, min(width, x + dx + 1), min(height, y + dy + 1))
    mask = changed_pixels(before.image.crop(area), after.image.crop(area))
    box = mask.getbbox()
    if box is None or mask.histogram()[255] < 8:
        return None
    l, t, r, b = box
    if r - l <= round(2 * before.scale) and b - t <= round(40 * before.scale):
        return None
    patch = (max(area[0], left + l - 4), max(area[1], top + t - 4),
             min(area[2], left + r + 4), min(area[3], top + b + 4))
    return patch, before.image.crop(patch)


def same_demo_points(shot, snapshot, frame, points):
    if snapshot != frame.snapshot or shot.phys_origin != frame.origin:
        return False
    image = frame.image()
    if shot.size != image.size:
        return False
    for gx, gy in points:
        x, y = gx - frame.origin[0], gy - frame.origin[1]
        if not (0 <= x < shot.size[0] and 0 <= y < shot.size[1]):
            return False
        w, h = shot.size
        nearby = (max(0, x - 32), max(0, y - 24), min(w, x + 33), min(h, y + 25))
        mask = changed_pixels(image.crop(nearby), shot.image.crop(nearby))
        if mask.histogram()[255] > max(6, mask.width * mask.height * .01):
            return False
    return True


def in_target(target, point):
    return bool(target and task_window_at({'hwnd': target.hwnd, 'pid': target.pid,
                                           'root_hwnd': target.root_hwnd}, *point))


def capture_contains(snapshot, point):
    """落点属于截图窗口，或经该窗口控件树和原生窗口共同确认的菜单。"""
    try:
        api = api_instance()
        hwnd = api.top_window_at(*point)
        return bool(hwnd and (hwnd == snapshot['hwnd'] or any(
            hwnd == item['hwnd'] for item in snapshot.get('popups', ())) or any(
            hwnd == item['hwnd'] and api.menu_layer(hwnd, snapshot['hwnd']) == item
            for item in snapshot.get('menu_layers', ()))))
    except (OSError, ValueError):
        return False


class ScreenInteractions(QObject):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.card = ScreenCard()
        self.reference_card = ReferenceCard()
        self.drawing = ScreenDrawing()
        self.reference = None
        self.worker = None
        self.generation = self.revision = 0
        self.mode = ''
        self.grab = None
        self.cursor = None
        self.deadline = 0
        self.before = self.rewind = None
        self.watched_press = None
        self.rewind_at = None
        self.rewind_revision = None
        self.rewind_key = False
        self.demo = None
        self.points_snapshot = None
        self.relation_probe = None
        self.relation_retry = None
        self.selection_read = None
        self.practice = None
        self.replay = None
        self.timer = QTimer(self)
        self.timer.setInterval(35)
        self.timer.timeout.connect(self.tick)
        self.card.dismissed.connect(self.dismiss)
        self.card.peek_pressed.connect(self.show_rewind)
        self.card.peek_released.connect(self.drawing.erase)
        self.card.verify_clicked.connect(self.begin_relation_check)
        self.card.practice_next.connect(self.advance_practice)
        self.card.practice_finished.connect(self.finish_practice)
        self.card.replay_checked.connect(self.check_replay)
        self.card.action_help_clicked.connect(self.toggle_practice_examples)
        self.reference_card.dismissed.connect(self.clear_reference)

    @property
    def engaging(self):
        return bool(self.mode or self.worker or self.grab or self.selection_read)

    def screen(self):
        monitor = QGuiApplication.primaryScreen()
        return monitor.geometry() if monitor is not None else QRect()

    def status(self, text, *, peek=False, verify=False, target=None, avoid=(), stationary=False,
               practice_action='', finish_practice=False, replay_check='', replay_save=False,
               action_help='', reason='', examples=()):
        if self.owner.isVisible() and not getattr(self.owner, '_closing', False):
            obstacles = tuple(widget.geometry() for widget in
                              (self.reference_card, getattr(self.owner, 'content', None))
                              if widget is not None and widget.isVisible())
            self.card.present(text, self.screen(), peek=peek, verify=verify, target=target, avoid=obstacles + avoid,
                              stationary=stationary, practice_action=practice_action, finish_practice=finish_practice,
                              replay_check=replay_check, replay_save=replay_save, action_help=action_help,
                              reason=reason, examples=examples)

    def contains(self, point):
        return any(w.isVisible() and w.geometry().contains(point) for w in (self.card, self.reference_card))

    def logical(self, point):
        scale = self.owner._dpr or 1
        return QPoint(round(point[0] / scale), round(point[1] / scale))

    def physical(self, point):
        scale = self.owner._dpr or 1
        return round(point.x() * scale), round(point.y() * scale)

    def draw(self, kind, points, *, patch=None):
        self.drawing.draw(self.screen(), kind, points, patch=patch)

    def clear_reference(self):
        if self.selection_read is not None and self.selection_read.kind == 'reference':
            self.dismiss()
        self.reference = None
        self.reference_card.preview.clear()
        self.reference_card.source.clear()
        self.reference_card.hide()

    def dismiss(self):
        self.cancel()
        self.card.hide()
        self.rewind = None

    def cancel(self, *, clear=False):
        self.generation += 1
        self.mode = ''
        self.before = None
        self.watched_press = None
        self.demo = None
        self.points_snapshot = None
        self.relation_probe = None
        self.relation_retry = None
        self.selection_read = None
        self.replay = None
        self.rewind_key = False
        if self.practice is not None:
            self.practice.cancel()
        self.drawing.erase()
        self.timer.stop()
        if self.grab is not None:
            QTimer.singleShot(400, self.recover_cancelled_grab)
        if self.worker is not None:
            self.worker.cancel()
        if clear:
            self.rewind = None
            self.clear_reference()
            self.card.hide()

    def recover_cancelled_grab(self):
        if self.grab is not None and self.grab[0] != self.generation:
            if key_down(0x01):
                QTimer.singleShot(400, self.recover_cancelled_grab)
            else:
                self.grab = None

    def close(self):
        self.cancel(clear=True)
        worker = self.worker
        if worker is not None and not worker.wait(900):
            from .pipeline import retire_worker
            retire_worker(worker)
            self.worker = None
        self.card.close()
        self.reference_card.close()
        self.drawing.close()

    def ready(self):
        if not self.owner.isVisible() or getattr(self.owner, '_closing', False):
            return False
        runtime = getattr(self.owner, '_delegate', None)
        voice = getattr(self.owner, '_voice', None)
        if (self.worker is not None or self.owner._worker is not None or getattr(self.owner, '_selecting', False)
                or getattr(self.owner, '_task_paused', False) or (runtime and runtime.active)
                or getattr(voice, 'state', 'idle') != 'idle'):
            self.status('请先结束当前的录音、框选或处理，再用屏幕交互。')
            return False
        return True

    def target(self):
        try:
            return foreground_target() or getattr(self.owner, '_target_window', None)
        except (OSError, ValueError):
            return None

    def start_worker(self, worker, handle, *, on_error=None):
        version = self.generation
        self.worker = worker

        def finished():
            if self.worker is worker:
                self.worker = None
            worker.deleteLater()

        # 退出线程后才消费结果，允许安全地启动下一段采集或模型请求。
        result = []
        worker.ok.connect(lambda value: result.append((True, value)))
        worker.fail.connect(lambda value: result.append((False, value)))

        def deliver():
            current = self.worker is worker and version == self.generation
            finished()
            if current and result and self.owner.isVisible():
                ok, value = result[0]
                if ok:
                    handle(value)
                elif on_error is not None:
                    on_error(value)
                else:
                    if self.mode == 'replay' and self.replay is not None:
                        self.replay.present(value)
                        return
                    if self.mode == 'practice' and self.practice is not None and getattr(worker, 'restore_only', False):
                        self.practice.interrupted(value)
                        return
                    self.mode = ''
                    self.before = None
                    self.drawing.erase()
                    self.relation_probe = None
                    if self.practice is not None and self.practice.phase:
                        self.mode = 'practice'
                        self.practice.set_status(value, '重新判断')
                    else:
                        self.status(value)

        worker.finished.connect(deliver)
        worker.start()

    def capture(self, target, handle, *, on_error=None):
        if target is None:
            self.mode = ''
            self.status('先切到要看的软件窗口，再试一次。')
            return
        from .pipeline import WindowEvidenceWorker
        worker = WindowEvidenceWorker('', capture_scope='window', target_window=target, parent=self)
        worker.capture_allow_own_focus = True
        options = {'on_error': on_error} if on_error is not None else {}
        self.start_worker(worker, lambda data: handle((data['shot'], data['snapshot'])), **options)

    def advance_practice(self):
        if self.selection_read is not None:
            self.retry_selection()
            return
        if self.relation_retry is not None:
            if not self.ready():
                return
            version, revision, final_sample = self.relation_retry
            self.relation_retry = None
            if time.monotonic() >= self.deadline:
                self.stop_relation_check('这次对照已超时，请重新拖线。')
                return
            self.relation_status('已记下刚才的点击，正在对照 B 附近。')
            self.capture_after(version, revision, final_sample=final_sample)
            return
        if self.mode == 'replay':
            self.replay.hint()
            return
        if self.practice is not None:
            if self.practice.phase == 'restore':
                self.practice.restore()
                return
            if self.practice.phase == 'typing':
                self.practice.confirm_input()
                return
            if self.practice.phase == 'ready' and self.practice.plan.kind == 'shortcut':
                self.practice.check_shortcut()
                return
            if self.practice.continue_guided():
                return
        self.begin('practice', continue_practice=True)

    def check_replay(self):
        if self.mode == 'replay':
            self.replay.check()

    def toggle_practice_examples(self):
        if self.mode == 'practice' and self.practice is not None:
            self.practice.toggle_examples()

    def begin(self, kind, *, continue_practice=False):
        if not self.ready():
            return
        prepared = self.practice.prepared_step if continue_practice and self.practice else None
        self.cancel()
        self.owner._remember_target_window()
        self.owner.collapse_panel()
        self.owner._clear_inline_answer()
        if kind == 'rewind':
            self.rewind = None
            self.mode = 'before'
            self.status('正在记下这一刻。看到提示后，再在目标窗口里操作一下。')
            self.capture(self.target(), self.arm_rewind)
        elif kind in ('line', 'pin'):
            self.mode = kind
            self.deadline = time.monotonic() + 25
            self.status('在同一窗口里，按住左键从要问的对象拖到想对照的位置，再松手。Esc 取消。' if kind == 'line'
                        else '点一下或拉框选中要带走的内容。Esc 取消。')
            self.timer.start()
        elif kind == 'demo':
            self.start_demo()
        elif kind == 'practice':
            if self.practice is None:
                from .practice import Practice
                self.practice = Practice(self)
            self.practice.start(prepared, use_guided_tab=not continue_practice)
        elif kind == 'replay':
            self.begin_replay()

    def begin_replay(self):
        from .learning_notes import choose_replay, recorded_search, search_replay_term, sheet_name, verified_sheet
        from .replay_practice import ReplayPractice
        generation = self.generation
        selected = choose_replay(self.owner)
        if not selected or self.generation != generation or not self.ready():
            return
        recipe, goal = selected
        original_sheet = verified_sheet(recipe.application, recipe.goal, recipe.evidence)
        if original_sheet and sheet_name(goal).casefold() == original_sheet.casefold():
            self.status('这张工作表已经练过。换一张表，再从这篇笔记开始复练。')
            return
        term = search_replay_term(goal).casefold()
        if (term and search_replay_term(recipe.goal).casefold() == term
                and any(previous.casefold() == term for _, previous in recorded_search(recipe.steps, recipe.evidence))):
            self.status('这个查找词已经练过。换一个查找词再复练。')
            return
        if ' '.join(recipe.goal.casefold().split()) == goal.casefold():
            self.status('这次的目标与原练习相同。换一个素材或目标位置再复练。')
            return
        self.mode = 'replay'
        self.replay = ReplayPractice(self, recipe, goal, None)
        self.replay.prepare()

    def finish_practice(self, *, current_task=False):
        if self.mode == 'replay' and not current_task:
            replay = self.replay
            if replay.session.has_notes and self.worker is None:
                from .learning_notes import export_session
                if export_session(self.owner, replay.session) and self.replay is replay:
                    self.dismiss()
            return
        practice = self.practice
        if practice is None or practice.session is None or not practice.session.has_notes:
            return
        from .learning_notes import export_session
        session = practice.session
        if current_task and session.goal != getattr(self.owner, '_task_goal', ''):
            return
        self.cancel()
        self.card.hide()
        if export_session(self.owner, session):
            practice.session = practice.context = None
        elif self.owner.isVisible():
            self.status('学习笔记还可再次保存。', finish_practice=True)

    def arm_rewind(self, evidence):
        self.before = evidence
        self.mode = 'watch'
        self.deadline = time.monotonic() + 30
        self.status('画面已记下。在这个窗口点一下、拖一下或滚一下。')
        self.timer.start()

    def recall_key(self):
        if self.rewind is None and not self.reuse_task_frames():
            if self.mode not in ('before', 'watch', 'after'):
                self.begin('rewind')
            return
        self.rewind_key = self.show_rewind()
        if self.rewind_key:
            self.timer.start()

    def reuse_task_frames(self):
        # 已开启任务跟进时，快捷键直接利用已取的画面，无需增加新采集。
        frames = getattr(self.owner, '_task_frames', ())
        if self.engaging or getattr(self.owner, '_task_paused', False) or len(frames) < 2:
            return False
        before, _ = frames[-2]
        after, info = frames[-1]
        if (info.get('revision') is None or info['revision'] != getattr(self.owner, '_observation_revision', None)
                or time.time() * 1000 - after.captured_at > 45_000
                or any(before.snapshot.get(key) != after.snapshot.get(key) for key in ('hwnd', 'pid', 'rect'))
                or not snapshot_valid(after.snapshot)):
            return False
        scale = self.owner._dpr or 1
        from . import _paths
        from zhilu.capture.screen import CaptureResult
        previous = CaptureResult(before.image(), '', before.origin, scale, before.captured_at)
        current = CaptureResult(after.image(), '', after.origin, scale, after.captured_at)
        return self.store_rewind(previous, current, after.snapshot, None)

    def show_rewind(self):
        if self.rewind is None:
            return False
        patch, image, snapshot, point = self.rewind
        if self.rewind_revision != self.revision or not snapshot_valid(snapshot):
            self.rewind = None
            self.status('当前画面已换。请从更多菜单重新记下要回看的那一次操作。')
            return False
        left, top, right, bottom = patch
        rect = QRect(self.logical((left, top)), self.logical((right, bottom))).normalized()
        self.draw('rewind', (self.logical(point),) if point is not None else None, patch=(rect, image))
        self.timer.start()
        return True

    def tick(self):
        if self.mode == 'replay':
            self.replay.tick()
            return
        if self.mode == 'practice':
            self.practice.tick()
            return
        if self.selection_read is not None:
            if key_down(0x1B):
                self.dismiss()
                return
            if not self.selection_still_valid(self.selection_read):
                message = self.selection_changed_message(self.selection_read)
                self.dismiss()
                self.status(message)
            return
        checking = self.relation_probe is not None and self.mode in ('verify', 'watch', 'after')
        checking_deadline = self.mode in ('line', 'pin', 'watch') or checking
        if checking and time.monotonic() > self.deadline:
            self.stop_relation_check('这次对照已超时，请重新拖线。')
            return
        if ((checking_deadline and time.monotonic() > self.deadline)
                or ((checking_deadline or self.points_snapshot) and key_down(0x1B))):
            self.dismiss()
            return
        if checking and not snapshot_valid(self.relation_probe.snapshot):
            self.stop_relation_check('窗口或弹窗已变，无法对照 B 的原位置。')
            return
        if checking and ((self.mode == 'verify' and self.relation_probe.revision != self.revision)
                         or (self.relation_retry and self.relation_retry[1] != self.revision)):
            self.stop_relation_check('这期间有其他操作，请重新拖线。')
            return
        if self.mode == 'watch' and not snapshot_valid(self.before[1], check_popups=False):
            self.cancel()
            self.status('窗口已切换。这次回看已停止。')
            return
        if self.grab and self.grab[0] == self.generation:
            self.card.hide()
            kind = 'line' if self.grab[2] is None else self.mode
            self.draw(kind, (self.logical(self.grab[1]), self.logical(self.cursor)))
        if self.rewind_key and not all(key_down(key) for key in (0x11, 0x12, 0x10, 0x52)):
            self.rewind_key = False
            if self.drawing.kind == 'rewind':
                self.drawing.erase()
        if self.drawing.kind == 'rewind' and (self.rewind is None or not snapshot_valid(self.rewind[2])):
            self.drawing.erase()
        if self.demo:
            end, snapshot = self.demo
            now = time.monotonic()
            if now >= end or not snapshot_valid(snapshot):
                self.demo = None
                self.drawing.erase()
            else:
                self.drawing.progress = min(1.0, ((now - end + 3.4) % 1.7) / 1.25)
                self.drawing.update()
        if self.points_snapshot and not snapshot_valid(self.points_snapshot):
            # 即使回答抵达前已切回原窗口，本次位置标记也已失效。
            self.revision += 1
            self.remove_action_marks()
            self.card.hide()
        if not (self.mode in ('line', 'pin', 'watch') or self.grab or self.rewind_key or self.demo
                or self.points_snapshot or checking or self.drawing.kind == 'rewind'):
            self.timer.stop()

    def mouse(self, msg, x, y, data=0):
        """仅在明确选取期间吞左键按下和对应抬起。"""
        point = x, y
        if self.mode == 'replay':
            if not self.contains(self.logical(point)):
                self.replay.mouse(msg)
            return False
        if self.mode == 'practice' and self.grab is None:
            if self.contains(self.logical(point)):
                self.practice.release_over_card(msg)
                return False
            self.practice.mouse(msg, point, data)
            return None
        if self.grab is not None:
            if msg == mousehook.WM_MOUSEMOVE:
                self.cursor = point
                return False
            if msg == mousehook.WM_LBUTTONUP:
                version, start, target = self.grab
                self.grab = None
                if target is None:
                    QTimer.singleShot(0, lambda: self.finish_reference_drag(version, point))
                else:
                    QTimer.singleShot(0, lambda: self.finish_selection(version, target, start, point))
                return True
            if msg == mousehook.WM_LBUTTONDOWN:
                return True
        logical = self.logical(point)
        if self.reference_card.drag_hit(logical) and msg == mousehook.WM_LBUTTONDOWN:
            if self.reference is not None and not self.engaging and self.owner._worker is None:
                self.cursor = point
                # 空目标表示从指路的小片起拖，松手后才确定另一个软件窗口。
                self.grab = self.generation, point, None
                self.timer.start()
                return True
            return False
        if self.contains(logical):
            return False
        if self.mode in ('line', 'pin') and msg == mousehook.WM_LBUTTONDOWN:
            target = self.target()
            if in_target(target, point):
                self.cursor = point
                self.grab = self.generation, point, target
                return True
        if msg in PRESSES or msg in (mousehook.WM_MOUSEWHEEL, mousehook.WM_MOUSEHWHEEL):
            self.revision += 1
            if self.demo or self.points_snapshot or self.drawing.kind == 'rewind':
                QTimer.singleShot(0, self.remove_action_marks)
        if self.mode == 'watch':
            if self.relation_probe:
                self.watch_relation_click(msg, point)
                return None
            inside = task_window_at(self.before[1], *point) if msg in (*PRESSES, *RELEASES, mousehook.WM_MOUSEWHEEL) else False
            if msg in PRESSES:
                self.watched_press = (MATCHED_RELEASE[msg], point) if inside else None
            matched = self.watched_press
            if msg in RELEASES:
                self.watched_press = None
            if inside and (msg == mousehook.WM_MOUSEWHEEL or (matched and msg == matched[0])):
                self.mode = 'after'
                self.rewind_at = matched[1] if matched and msg == matched[0] else point
                version = self.generation
                revision = self.revision
                QTimer.singleShot(240, lambda: self.capture_after(version, revision))
        return None

    def remove_action_marks(self):
        if self.relation_probe is not None and not self.mode:
            self.relation_probe = None
            self.card.verify.setEnabled(False)
        if self.demo or self.points_snapshot or self.drawing.kind == 'rewind':
            self.points_snapshot = self.demo = None
            self.drawing.erase()

    def capture_after(self, version, revision, *, final_sample=False):
        if version != self.generation or not self.before:
            return
        if revision != self.revision:
            if self.relation_probe:
                self.stop_relation_check('这期间还有其他操作，无法单独对照这一次。')
                return
            self.mode = ''
            self.before = None
            self.status('刚才连续操作了几次。要单独看一次变化，请重新准备回看。')
            return
        target, old = self.target(), self.before[1]
        if target is None or target.hwnd != old['hwnd'] or target.pid != old['pid']:
            if self.relation_probe:
                self.stop_relation_check('操作后窗口变了，请重新拖线。')
                return
            self.mode = ''
            self.before = None
            self.status('操作后切到了另一个窗口，请重新记一次。')
            return
        def read(data):
            self.finish_rewind(data, revision, final_sample=final_sample)

        if self.relation_probe:
            self.capture(target, read, on_error=lambda _: self.relation_capture_failed(
                (version, revision, final_sample)))
        else:
            self.capture(target, read)

    def finish_rewind(self, evidence, revision, *, final_sample=False):
        if self.relation_probe:
            self.finish_relation_check(evidence, revision, final_sample=final_sample)
            return
        previous, was = self.before
        current, now = evidence
        self.before = None
        self.mode = ''
        if self.revision != revision or any(was.get(key) != now.get(key) for key in ('hwnd', 'pid', 'root_hwnd', 'rect')):
            self.status('这期间窗口或操作有变化，请重新记一次。')
            return
        if not self.store_rewind(previous, current, now, self.rewind_at):
            self.status('这一次没有可对照的画面变化。')

    def store_rewind(self, previous, current, snapshot, click):
        patch = changed_patch(previous, current)
        if patch is None:
            return False
        self.remember_patch(patch, current.phys_origin, snapshot, click)
        shortcut = '或 Ctrl+Alt+Shift+R' if getattr(self.owner, '_recall_hotkey_available', False) else ''
        label = '已保留这一处变化' if click is not None else '可对照本次任务刚才的画面'
        self.status(f'{label}。按住按钮{shortcut}查看，松手返回。', peek=True)
        return True

    def remember_patch(self, patch, origin, snapshot, click):
        from PIL.ImageQt import ImageQt
        (l, t, r, b), image = patch
        x, y = origin
        self.rewind = ((l + x, t + y, r + x, b + y), ImageQt(image).copy(), snapshot, click)
        self.rewind_revision = self.revision

    def finish_selection(self, version, target, start, end):
        if version != self.generation or self.mode not in ('line', 'pin'):
            return
        kind, self.mode = self.mode, ''
        self.drawing.erase()
        if target != self.target() or not in_target(target, end):
            self.status('起点和终点需要在同一个窗口。跨窗口问，可以先钉住一处。')
            return
        if kind == 'line' and max(abs(start[0] - end[0]), abs(start[1] - end[1])) < 12:
            self.status('请从一个对象拖到另一个对象，划出一段明显的线。')
            return
        self.capture_selection(kind, target, start, end)

    def capture_selection(self, kind, target, start, end):
        api = api_instance()
        try:
            snapshot = {'hwnd': target.hwnd, 'pid': target.pid, 'root_hwnd': target.root_hwnd,
                        'rect': list(target_rect(target, api=api, allow_own_focus=True)),
                        'title': api.title(target.hwnd), 'popups': popup_snapshot(target, api=api)}
        except (ValueError, OSError):
            snapshot = None
        if kind == 'reference' and snapshot is None:
            self.status('引用仍在屏幕边。请把它拖到当前软件窗口里的对象上。')
            return
        self.read_selection(SelectionRead(kind, target, start, end, self.revision, snapshot))

    def selection_still_valid(self, selection):
        points = (selection.end,) if selection.start is None else (selection.start, selection.end)
        return (selection.snapshot is not None and selection.revision == self.revision
                and (selection.kind != 'reference' or self.reference is not None)
                and snapshot_valid(selection.snapshot)
                and all(capture_contains(selection.snapshot, point) for point in points))

    def selection_changed_message(self, selection):
        if selection.kind == 'reference':
            return '目标窗口已变化。引用仍在屏幕边，请重新拖到要问的位置。'
        return '画面已变化。回到要问的界面，再选一次。'

    def retry_selection(self):
        selection = self.selection_read
        if self.worker is not None or not self.ready():
            return
        self.selection_read = None
        if self.selection_still_valid(selection):
            self.read_selection(selection)
        else:
            self.status(self.selection_changed_message(selection))

    def read_selection(self, selection):
        kind, start, end = selection.kind, selection.start, selection.end
        placement = {'target': self.logical(end)}
        if start is not None:
            first = self.logical(start)
            placement['avoid'] = (QRect(first - QPoint(9, 9), first + QPoint(9, 9)),)
        if selection.snapshot is not None:
            self.selection_read = selection
            self.timer.start()
        reading = {'line': '正在读取你指的两处…', 'pin': '正在留住选中的内容…', 'reference': '正在读取引用指向的位置…'}
        self.status(reading[kind], **placement)

        def captured(result):
            self.selection_read = None
            if selection.snapshot is not None and not self.selection_still_valid(selection):
                self.status(self.selection_changed_message(selection))
                return
            if kind == 'reference':
                self.cross_window_ready(result, end, selection.revision)
            else:
                self.selection_ready(kind, result, start, end, selection.revision)

        def failed(message):
            if not self.selection_still_valid(selection):
                self.selection_read = None
                self.status(message)
                return
            message = ('前一处引用已保留。目标画面没读到，界面仍是原样时，可重试取图。'
                       if kind == 'reference' else '刚才的画面没读到。界面仍是原样时，可重试取图。')
            self.status(message, practice_action='重试取图', **placement)

        self.capture(selection.target, captured, on_error=failed)

    def selection_ready(self, kind, result, start, end, revision):
        shot, snapshot = result
        if (revision != self.revision or not snapshot_valid(snapshot)
                or not all(capture_contains(snapshot, p) for p in (start, end))):
            self.status('请在当前同一个窗口内选取两个位置，或者用屏幕边的引用跨窗口问。')
            return
        try:
            if kind == 'pin':
                from PIL.ImageQt import ImageQt
                figure = selected_crop(shot, start, end)
                self.reference = figure
                title = api_instance().title(snapshot['hwnd']) or '原窗口'
                self.reference_card.present(ImageQt(figure).copy(), title, self.screen())
                self.status('已把选中的内容钉在屏幕边。切换窗口后，拖着它指向要问的对象。')
            else:
                images = (selected_crop(shot, start, mark=True), selected_crop(shot, end, mark=True))
                probe = RelationProbe(snapshot, start, end, revision)
                self.ask_relation(images, snapshot, (self.logical(start), self.logical(end)), probe=probe)
        except ValueError as exc:
            self.status(str(exc))

    def drop_reference(self, global_point):
        self.drawing.erase()
        if self.reference is None or self.contains(global_point) or not self.ready():
            return
        point = self.physical(global_point)
        target = self.target()
        if not in_target(target, point):
            self.status('请把引用拖到当前软件窗口里的对象上。')
            return
        self.capture_selection('reference', target, None, point)

    def finish_reference_drag(self, version, point):
        if version == self.generation:
            self.drop_reference(self.logical(point))

    def cross_window_ready(self, result, point, revision):
        shot, snapshot = result
        if self.reference is None:
            return
        if revision != self.revision or not snapshot_valid(snapshot) or not capture_contains(snapshot, point):
            self.status('请把引用拖到当前软件窗口里的对象上。')
            return
        try:
            image = selected_crop(shot, point, mark=True)
        except ValueError as exc:
            self.status(str(exc))
            return
        self.ask_relation((self.reference, image), snapshot,
                          (self.reference_card.geometry().center(), self.logical(point)), across=True)

    def ask_relation(self, images, snapshot, points, *, across=False, probe=None):
        version, revision = self.generation, self.revision
        self.remove_action_marks()
        permitted = self.owner._confirm_cloud_use('materials')
        if version != self.generation:
            return
        if not permitted:
            self.status('这次提问已取消。')
            return
        if not self.ready():
            return
        if revision != self.revision or not snapshot_valid(snapshot):
            self.status('画面已换，请重新指一次。')
            return
        avoid = (QRect(points[0] - QPoint(20, 20), points[0] + QPoint(20, 20)),)
        self.status('正在比较这两处…', target=points[1], avoid=avoid)
        self.points_snapshot = snapshot
        self.draw('points', points)
        self.timer.start()
        goal = '我从 A 连到 B。请说它们有什么关系，A 是否影响 B，或哪些信息还缺证据。'
        from .pipeline import GroundingWorker
        worker = GroundingWorker(goal, capture_scope='materials', parent=self)
        worker.relation_question = True
        worker.material_paths, worker.material_region = (), None
        worker.material_images = (('A：切窗前留下的引用' if across else 'A：起点，圆环是用户所指', images[0]),
                                  ('B：终点，圆环是用户所指', images[1]))
        self.start_worker(worker, lambda data: self.relation_done(data, snapshot, points, revision, probe, avoid))

    def relation_done(self, data, snapshot, points, revision, probe, avoid):
        if not snapshot_valid(snapshot):
            self.remove_action_marks()
            self.card.hide()
            return
        current = revision == self.revision
        can_verify = bool(current and probe and data.get('can_verify') is True)
        self.relation_probe = probe if can_verify else None
        self.card.verify.setEnabled(can_verify)
        label = '截图推测' if current else '先前截图的推测'
        self.status(label + '\n' + data['say'], verify=can_verify,
                    target=points[1] if current else None, avoid=avoid if current else (), stationary=True)
        if not current:
            self.remove_action_marks()

    def begin_relation_check(self):
        probe = self.relation_probe
        if probe is None or not self.ready():
            return
        if (probe.revision != self.revision or not snapshot_valid(probe.snapshot)
                or not all(capture_contains(probe.snapshot, point) for point in (probe.start, probe.end))):
            self.stop_relation_check('画面已换，请重新拖线。')
            return
        self.mode = 'verify'
        self.deadline = time.monotonic() + 30
        self.relation_status('正在记下 B 的画面。等提示后，再点 A。')
        self.timer.start()
        self.capture(WindowRef(probe.snapshot['hwnd'], probe.snapshot['pid'], probe.snapshot.get('root_hwnd', 0)),
                     self.arm_relation_check, on_error=lambda _: self.relation_capture_failed())

    def relation_status(self, text, **actions):
        probe = self.relation_probe
        a, b = self.logical(probe.start), self.logical(probe.end)
        self.status(text, target=b, avoid=(QRect(a - QPoint(12, 12), a + QPoint(12, 12)),), **actions)

    def relation_capture_failed(self, retry=None):
        probe = self.relation_probe
        revision = retry[1] if retry else probe.revision
        if (revision != self.revision or not snapshot_valid(probe.snapshot)
                or not all(capture_contains(probe.snapshot, point) for point in (probe.start, probe.end))):
            self.stop_relation_check('画面已变化。回到原来的界面，再拖一次线。')
        elif time.monotonic() >= self.deadline:
            self.stop_relation_check('这次对照已超时，请重新拖线。')
        elif retry:
            self.relation_retry = retry
            self.relation_status('操作前的画面已保留。点「重试对照」再读 B。', practice_action='重试对照')
        else:
            self.relation_status('还没读到操作前的画面。点「亲手验证」重试取图。', verify=True)

    def arm_relation_check(self, evidence):
        probe = self.relation_probe
        shot, snapshot = evidence
        if (probe.revision != self.revision or snapshot != probe.snapshot or not snapshot_valid(snapshot)
                or not capture_contains(snapshot, probe.start) or not capture_contains(snapshot, probe.end)):
            self.stop_relation_check('取样时画面已变，请重新拖线。')
            return
        self.before = evidence
        self.watched_press = None
        self.mode = 'watch'
        self.deadline = time.monotonic() + 30
        a, b = self.logical(probe.start), self.logical(probe.end)
        self.status('点 A 一次。我会比对 B 附近的画面。Esc 取消。', target=a,
                    avoid=(QRect(b - QPoint(44, 30), b + QPoint(44, 30)),))

    def watch_relation_click(self, msg, point):
        probe = self.relation_probe
        if msg not in (*PRESSES, *RELEASES, mousehook.WM_MOUSEWHEEL, mousehook.WM_MOUSEHWHEEL):
            return
        # 只观察用户自己完成的一次左键点击，其余操作使本次对照失效。
        a, b = self.logical(probe.start), self.logical(probe.end)
        radius = max(2, min(20, (a - b).manhattanLength() // 3))
        near_a = (self.logical(point) - a).manhattanLength() <= radius
        if msg == mousehook.WM_LBUTTONDOWN and near_a and capture_contains(probe.snapshot, point):
            self.watched_press = point
            return
        pressed = self.watched_press
        self.mode = 'after'
        version, revision = self.generation, self.revision
        if (msg == mousehook.WM_LBUTTONUP and pressed is not None and near_a
                and (self.logical(point) - self.logical(pressed)).manhattanLength() <= 8
                and capture_contains(probe.snapshot, point)):
            self.deadline = time.monotonic() + 12
            QTimer.singleShot(0, lambda: self.relation_status('已记下刚才的点击，正在对照 B 附近。')
                              if version == self.generation else None)
            QTimer.singleShot(240, lambda: self.capture_after(version, revision))
        else:
            QTimer.singleShot(0, lambda: self.stop_relation_check('请只在 A 点一次，再试这组对照。')
                              if version == self.generation else None)

    def stop_relation_check(self, text):
        self.cancel()
        self.status(text)

    def finish_relation_check(self, evidence, revision, *, final_sample):
        probe = self.relation_probe
        previous, was = self.before
        current, now = evidence
        if (revision != self.revision or now != was or not snapshot_valid(now)
                or current.phys_origin != previous.phys_origin or current.size != previous.size
                or current.scale != previous.scale or not capture_contains(now, probe.end)):
            self.stop_relation_check('操作后画面或落点已变，无法对照 B 的原位置。')
            return
        patch = relation_change(previous, current, probe)
        if patch is None and not final_sample:
            # 慢一点的预览在第一次取样时可能还未更新。只补一次，同样检查窗口与操作。
            version = self.generation
            QTimer.singleShot(480, lambda: self.capture_after(version, revision, final_sample=True))
            return
        self.cancel()
        target = self.logical(probe.end)
        if patch is None:
            self.status('本次对照\n这次取样里，B 附近未观察到变化。', target=target)
            return
        self.remember_patch(patch, current.phys_origin, now, probe.end)
        self.status('本次对照\n点击 A 后，B 附近观察到变化。按住查看变化前的画面。', peek=True, target=target)

    def start_demo(self):
        action = (getattr(self.owner, '_task_reply', None) or {}).get('current_action')
        goal = getattr(self.owner, '_task_goal', '').strip()
        if not goal:
            self.status('先在指路说一句你想拖动什么、放到哪里，再选“原位比划”。')
            return
        target = self.target()
        version = self.generation
        permitted = target is not None and self.owner._confirm_cloud_use('screen')
        if version != self.generation:
            return
        if not permitted or not self.ready():
            self.status('请在目标窗口中发起原位比划。')
            return
        self.status('正在找这一步的拖拽起点和落点。可以继续操作。')
        revision = self.revision
        from .pipeline import GroundingWorker
        worker = GroundingWorker(action or goal, capture_scope='window', panel_reply=True, target_window=target,
                                 task_note=f'原任务：{goal}', parent=self)
        worker.demonstration = worker.capture_allow_own_focus = True

        def check_path(data):
            points = data.get('demo_path_phys')
            snapshot = data.get('window_snapshot')
            frame = worker.observed_frame
            if not points or not snapshot or frame is None:
                self.status(data.get('say') or '当前看不清拖动起点和落点。')
            elif revision != self.revision or not snapshot_valid(snapshot):
                self.status('窗口已变化，回到需要演示的画面再试。')
            else:
                self.capture(target, lambda result: self.play_demo(result, frame, points, data['say'], revision))

        self.start_worker(worker, check_path)

    def play_demo(self, evidence, frame, points, text, revision):
        shot, snapshot = evidence
        a, b = tuple(map(round, points[:2])), tuple(map(round, points[2:]))
        if (revision != self.revision or not snapshot_valid(snapshot)
                or not same_demo_points(shot, snapshot, frame, (a, b))
                or max(abs(a[0] - b[0]), abs(a[1] - b[1])) < 8
                or not all(capture_contains(snapshot, p) for p in (a, b))):
            self.status('当前画面不能确认这条拖拽路线。' + text)
            return
        self.demo = time.monotonic() + 3.4, snapshot
        self.status('拖拽演示 · ' + text, target=self.logical(b))
        self.drawing.progress = 0
        self.draw('demo', (self.logical(a), self.logical(b)))
        self.timer.start()
