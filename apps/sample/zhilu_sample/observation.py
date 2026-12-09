"""任务窗口的画面比较与内存记录。截图不会通过任务记录写入磁盘。"""
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageChops


@dataclass(frozen=True)
class ObservedFrame:
    snapshot: dict
    captured_at: int
    origin: tuple
    png: bytes

    @classmethod
    def from_shot(cls, shot, snapshot):
        encoded = BytesIO()
        shot.image.convert('RGB').save(encoded, format='PNG', compress_level=1)
        return cls(dict(snapshot), shot.captured_at, shot.phys_origin, encoded.getvalue())

    def image(self):
        with Image.open(BytesIO(self.png)) as source:
            return source.convert('RGB')

    def belongs_to(self, snapshot):
        if not snapshot or self.snapshot.get('pid') != snapshot.get('pid'):
            return False
        owner = self.snapshot.get('root_hwnd') or self.snapshot.get('hwnd')
        return bool(owner and owner == (snapshot.get('root_hwnd') or snapshot.get('hwnd')))

    def matches(self, shot, snapshot, previous_image):
        if snapshot != self.snapshot or shot.phys_origin != self.origin:
            return False
        if shot.size != previous_image.size:
            return False
        # 全分辨率比较保留小控件变化，仅略过低幅度色差。
        difference = ImageChops.difference(previous_image, shot.image.convert('RGB'))
        return all(high <= 8 for _, high in difference.getextrema())


@dataclass(frozen=True)
class HelpEvidence:
    goal: str
    revision: int
    snapshot: dict
    label: str
    instruction: str
    frame: ObservedFrame | None = None


def task_context(frames, target):
    """返回同一窗口归属内最近一张观察、相关参考帧及简短进度线索。"""
    if target is None:
        return None, None, ''
    identity = {'hwnd': target.hwnd, 'pid': target.pid,
                'root_hwnd': getattr(target, 'root_hwnd', 0)}
    latest = reference = None
    notes = []
    for frame, event in reversed(frames):
        if not frame.belongs_to(identity) or event.get('state') == 'unverified':
            continue
        if latest is None:
            latest = frame
        if event.get('state') == 'unrelated':
            continue
        if reference is None:
            reference = frame
        if event.get('evidence'):
            notes.append(str(event['evidence'])[:250])
        if len(notes) == 3:
            break
    return latest, reference, '\n'.join(reversed(notes))
