# -*- coding: utf-8 -*-
# 附件列表模型 + 缩略图加载 —— A5-14「拖拽附件」里**与"通道"无关**的那一半。
#
# ── 这个文件负责什么 ──────────────────────────────────────────────────────
# 用户从资源管理器拖文件进面板 ⇒ 面板在输入框上方显示一条横向的附件预览条
# （一排 chip 卡片：32×32 缩略图 + 文件名 + 右上角删除叉）。
# 本文件只管两件事，**完全不管"文件是怎么进来的"**（那是拖放通道的活，本轮还在量）：
#   ① 记住"这一批附件是哪些文件"（顺序、去重、上限、增删）—— `Attachments`
#   ② 把图片读成 32×32 的方形缩略图（cover 裁切、带 DPR、带缓存）—— `thumb_pixmap`
#
# ── D7（产品口径，别改）────────────────────────────────────────────────────
# **只记原始文件路径，不复制文件副本。** 落点就在 `Attachments.add` 里，
# 那一处头顶有专门的「后续对接 AI 上传的修改点位」注释，将来要真上传就改那儿。
#
# ── 为什么单拆一个文件、不塞进 panel_content ──────────────────────────────
# `panel_content.py` / `glass_engine.py` 现在处于**冻结**状态（本轮不许改），
# 而且它俩互相 import。附件模型跟"面板排版""玻璃渲染"一点关系都没有：
# 塞进去只会让那两个文件继续膨胀，还会造出一个**循环 import**（面板要画附件条 ⇒
# 面板控件 import 本模块 ⇒ 本模块若又 import panel_content 就成环）。
# 所以拆成独立叶子模块：谁要画附件条，谁 import 它，它谁也不 import（除了 PyQt6/QtGui）。
#
# ── 不许 import 什么 ──────────────────────────────────────────────────────
# 不 import `panel_content` / `glass_engine`（循环 + 冻结）；不 import 任何
# `PyQt6.QtWidgets` 的窗口类（本模块只算数据、只读像素，不建界面）。
# 于是它可以被任何一层（控件、排版、探针）安全 import。
#
# ── 对外接口是**定死的**（下游已按这套签名在准备，改签名 = 改下游）──────────
#   MAX_ATTACH / IMAGE_EXTS
#   is_image(path) / thumb_pixmap(path, size=32) / clear_thumb_cache()
#   Attachments: add / add_many / remove / clear / paths / has / __len__ / __contains__
#   ★ `add_many` 是 2026-10-04 后加的（丙）：收一批、回一句合计理由。签名的**新增**
#     不是**改动** —— `add` 那套原样没动，下游按老签名写的代码一行都不用改。
from __future__ import annotations

import math
import os
from collections import OrderedDict

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QGuiApplication, QImageReader, QPixmap

# D4（用户 2026-10-03 拍定）：一屏附件最多 6 个。
# ★ 这个数写在这儿、被 `Attachments.add` 和探针同时引用 —— 别在两处各写一个 6。
MAX_ATTACH = 6

# 认作"图片"的扩展名（一律小写后比）。D3：图片出缩略图，其余出文件图标 + 文件名。
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff", ".ico"}

# ★ 为什么做成"码 → 句子"的表，而不是散在 `add` 里各 return 一句：
#   一次拖进来一整批时要把**同一类**的理由数个数、合成一句话（见 `add_many`），
#   那就要能**认得出"这条拒的是哪一类"**。靠把句子再比一遍是错的 —— 文案改一个字
#   归类就静默失效（还不报错）。码是稳的，句子可以改。
# ★ `_SINGLE` 的六句是**对外措辞**：规格 W3-8 和探针都指着这几个字，别顺手改。
_SINGLE = {
    "type":  "这个不是文件路径（不是字符串），收不下",
    "empty": "路径是空的，没东西可加",
    "dir":   "文件夹不行，只收文件",
    "miss":  "找不到这个文件（可能已经被删掉或改名了）",
    "dup":   "这个文件已经在附件里了",
    "full":  f"最多只能放 {MAX_ATTACH} 个附件，先删一个再加",
}
# 合计口径（只有一次递进来**不止一个**、且被拒的原因不止一条时才用）：
# 每一类去掉主语、只留谓语，前面统一补「有 N 个 / 另外 N 个」。
_SUMMARY = {
    "full":  f"因为最多只能放 {MAX_ATTACH} 个，没加进来",
    "dir":   "是文件夹，只收文件",
    "miss":  "找不到（可能已经被删掉或改名了）",
    "type":  "路径不对，收不下",
    "empty": "路径是空的",
    "dup":   "已经在附件里了",
}
# 合计时谁排前面。★ **要用户动手的在前，"什么都不用做"的重复垫底** ——
#   拖 9 个进来结果只回一句"这个文件已经在附件里了"，用户会以为失败原因只有重复，
#   永远不知道还有"满了"这一条（这正是要改的那个毛病，别把顺序改回去）。
_SUMMARY_ORDER = ("full", "dir", "miss", "type", "empty", "dup")

# 缩略图缓存。键带 mtime（见 thumb_pixmap 里的说明），值存 QPixmap。
# 上限存在的理由很实际：用户可能连着拖几十个不同的图，无限缓存就是把几十张
# 设备像素的位图钉在内存里不放。64 条够覆盖"当前这一屏 + 刚删掉那几个"。
_THUMB_CACHE: "OrderedDict[tuple, QPixmap]" = OrderedDict()
_THUMB_CACHE_MAX = 64


def is_image(path: str) -> bool:
    """按**扩展名**判是不是图片 —— 纯看名字，不碰磁盘。

    ★ 为什么不在这儿 stat：这个函数会在**每一帧**对每个 chip 调一次（决定画缩略图
      还是画文件图标），而"文件在不在、读不读得出来"是 `thumb_pixmap` 的活。
      判名字只是分派，判磁盘才是 IO。分开之后，画帧那条路上不会藏着意外 IO。
    """
    if not isinstance(path, str):
        return False
    # 带点前缀的文件名（如 ".png"）splitext 会把整串当名字，扩展名为空 —— 这没问题，
    # 那种文件本来就不该按图片处理。
    return os.path.splitext(path)[1].lower() in IMAGE_EXTS


def _dpr() -> float:
    """当前主屏的 devicePixelRatio；取不到就回落到 1.0。

    ★ 为什么用 `QGuiApplication` 而不是 `QApplication`：本模块**不 import 任何
      窗口类**（见文件头），而且可能在还没有 QApplication 的场合被 import。
      `QGuiApplication.primaryScreen()` 在没有实例时返回 None —— 那也不崩，
      兜底成 1.0（缩略图会略糊，但不会让画帧那条路炸掉）。
    """
    try:
        scr = QGuiApplication.primaryScreen()
        if scr is not None:
            d = float(scr.devicePixelRatio())
            if d > 0:
                return d
    except Exception:
        pass
    return 1.0


def clear_thumb_cache() -> None:
    """清空缩略图缓存。给探针用的，也让调用方在需要时可以强制重读。"""
    _THUMB_CACHE.clear()


def thumb_pixmap(path: str, size: int = 32):
    """把图片读成 size×size（**逻辑**尺寸）的方形缩略图；不是图片 / 读不出来一律 None。

    ★ 这个函数会被**画帧**调用，所以它**绝不许抛异常**：文件不存在、被别的程序
      占着、名字是图片但内容是坏的 —— 全部返回 None，让调用方画个占位图标就行。
      一个坏文件不该让整个面板黑掉。

    ★ 返回的是**缓存里的副本**（`QPixmap(pm)`）。理由：缓存是**共享的**，谁要是
      把它 fill 一下，全屏所有 chip 的缩略图会跟着一起变。返回副本 = 调用方随便改，
      改不坏缓存。语义就这一条：**调用方拿到的是自己的一份，缓存不受影响。**
    """
    # size 是**逻辑**尺寸；真要解出来的像素数 = size × dpr（下面算）。
    if not isinstance(size, (int, float)) or size <= 0:
        return None
    size = int(round(size))
    if not is_image(path):
        return None                     # 不是图片：调用方该画文件图标，不该走这儿

    # 缓存键必须带 **mtime**：同一个路径的文件被改过之后，缩略图得跟着变。
    # 只按路径缓存的话，用户"把那张图换了"我们还在画旧的那张 —— 而且是静默画错。
    try:
        st = os.stat(path)
    except OSError:
        return None                     # 不存在 / 没权限 —— 不抛
    dpr = _dpr()
    key = (os.path.normcase(os.path.abspath(path)), size, round(dpr, 6), st.st_mtime_ns)
    hit = _THUMB_CACHE.get(key)
    if hit is not None:
        _THUMB_CACHE.move_to_end(key)   # LRU：常用的往后挪，别被先淘汰
        return QPixmap(hit)

    target_px = max(1, int(round(size * dpr)))
    pm = _read_thumb(path, target_px, dpr)
    if pm is None:
        return None
    _THUMB_CACHE[key] = QPixmap(pm)
    _THUMB_CACHE.move_to_end(key)
    while len(_THUMB_CACHE) > _THUMB_CACHE_MAX:
        _THUMB_CACHE.popitem(last=False)   # 超上限丢**最旧**的那条
    return QPixmap(pm)


def _read_thumb(path: str, target_px: int, dpr: float):
    """真去读、去缩、去裁。任何一步失败一律 None（**不抛**）。"""
    try:
        # ★ 用 QImageReader，不用 QImage(path)：
        #   · 能 setScaledSize（读的时候就缩，见下）
        #   · 能 setAutoTransform（读 EXIF 方向）
        #   · 文件被别的程序占着时它会退让，不像 QImage(path) 直接失败
        reader = QImageReader(path)
        if not reader.canRead():
            return None
        # 手机拍的照片带 EXIF 旋转信息；不转的话缩略图是**躺着**的。
        reader.setAutoTransform(True)

        # cover 的第一步：先算出"把源按比例缩到至少两边都 ≥ target"的尺寸。
        # 比例取 max（短边先到 target），这样缩完整张图**盖满** target 方框，
        # 多出来的一条留给下面裁掉 —— 这正是 cover，而不是 fit（留黑边）或拉伸（变形）。
        # ★ 关键：缩放在**读的时候**就发生（setScaledSize），不是先把 4000×3000
        #   整张塞进内存再缩 —— 用户可能拖一张 50MB 的图，那样会卡住整个 UI 线程。
        src = reader.size()
        sw, sh = src.width(), src.height()
        if sw > 0 and sh > 0:
            f = max(target_px / sw, target_px / sh)
            reader.setScaledSize(QSize(max(target_px, math.ceil(sw * f)),
                                       max(target_px, math.ceil(sh * f))))

        img = reader.read()
        if img.isNull():
            return None

        # 兜底：有的插件会忽略 setScaledSize（PNG 就不支持原生缩着读）。
        # 真忽略了也没关系 —— 保证两边 ≥ target，再居中裁方，结果一样对，只是多花点内存。
        if img.width() < target_px or img.height() < target_px:
            img = img.scaled(target_px, target_px,
                             Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                             Qt.TransformationMode.SmoothTransformation)
        if img.width() > target_px or img.height() > target_px:
            # **居中**裁方：从多出来的边里各切一半，内容不会被推到一角。
            img = img.copy((img.width() - target_px) // 2,
                           (img.height() - target_px) // 2,
                           target_px, target_px)

        pm = QPixmap.fromImage(img)
        if pm.isNull():
            return None
        # 逻辑尺寸 = target_px / dpr = size。面板按逻辑尺寸排布，屏上的实际像素交给 dpr。
        pm.setDevicePixelRatio(dpr)
        return pm
    except Exception:
        return None


class Attachments:
    """一屏附件的有序表：去重（按规范化路径）、上限、增删。

    ★ 存的是**原始路径字符串**，一个字节都不复制（D7）。
      内部另存一份**规范键**只用于比较（见 `_key`），不对外暴露。
    """

    def __init__(self):
        # [(用户给的原始路径, 规范化比较键)]
        self._items: list[tuple[str, str]] = []

    @staticmethod
    def _key(path: str) -> str:
        """比较用的规范键：**绝对路径 + normcase**。

        ★ 为什么必须规范化：Windows 大小写不敏感（`C:\\A.png` 和 `c:\\a.png` 是
          同一个文件），`\\` 和 `/` 也混用得厉害（拖放给的路径、用户敲的路径、
          程序拼出来的路径，三者格式经常不一样）。不比规范化键的话，同一个文件
          能被加进去两次 —— 用户会看到两张**一模一样**的卡片，还不知道为什么。
          `normcase` 在 Windows 上正好干两件事：转小写 + 把 `/` 换成 `\\`。
        """
        return os.path.normcase(os.path.abspath(path))

    # ⚠️ 【后续对接 AI 上传的修改点位】—— 这一版**只记原始文件路径，不复制副本**。
    #    将来要真上传，在这里做（或在这里挂一个"待上传队列"）：
    #      · 拿到路径后读文件、算 hash、上传、把服务端返回的 id 存下来（替换/并存于 self._paths）
    #      · 上传失败/超时的重试与状态（每个附件要能表达 待上传/上传中/已上传/失败）
    #      · 别把"路径"当"文件"用：用户在拖进来之后是可以把原文件删掉/改名的
    #    现在**不做**这些 —— 本轮的出口只到"记住路径 + 画出来"。
    def _try_add(self, path) -> tuple[bool, str]:
        """加一个附件，但**回的是类别码不是句子**。→ (加上了吗, 码；加上了码是空串)。

        ★ 判定的**唯一正本**就在这里，`add` 和 `add_many` 都从这一处走 ——
          两处各写一遍"先判目录还是先判重复"这种次序，迟早会分叉，而分叉的表现是
          "单独加和一次拖一批，同一个文件得到两种结果"，很难查。
        """
        # ① 不是字符串（拖放给的一般是 str；但接口是公开的，得兜住脏输入）
        if not isinstance(path, str):
            return False, "type"
        # ② 空串 / 纯空白
        if not path.strip():
            return False, "empty"
        # ③ 目录：`os.path.isfile` 对目录本来就回 False，但先单独判一下，
        #    是为了给一句**不一样**的话 —— "拖了个文件夹"是用户最常见的操作失误。
        if os.path.isdir(path):
            return False, "dir"
        # ④ 不存在（含：路径指向的不是普通文件）
        if not os.path.isfile(path):
            return False, "miss"
        # ⑤ 重复：按规范化后的绝对路径比
        key = self._key(path)
        for _, k in self._items:
            if k == key:
                return False, "dup"
        # ⑥ 满了（D4 硬上限）
        if len(self._items) >= MAX_ATTACH:
            return False, "full"

        # ★ D7 的落点：这里存的就是**用户给的那个原始字符串**，不读文件、不复制、不哈希。
        self._items.append((path, key))
        return True, ""

    def add(self, path: str) -> tuple[bool, str]:
        """加一个附件。→ (加上了吗, 给人看的一句中文原因)。

        ★ 拒绝理由**逐条不同**：调用方要靠这句话决定气泡里显示什么 ——
          四种情况都回同一句"加不上"，用户根本不知道是自己拖错了、
          是拖了个文件夹、还是槽满了。所以下面每一种都单独给一句话。
        """
        got, code = self._try_add(path)
        return (True, "已加入附件") if got else (False, _SINGLE[code])

    def add_many(self, paths) -> tuple[int, str]:
        """一次拖进来**一整批**。→ (收下几个, 一句**合计**的中文理由；一个都没被拒就是空串)。"""
        # 兜脏输入：调用方可能只递了一个字符串（那是路径，不是"一批路径"）。
        # ★ 别写成 `if not paths` —— 空列表也是要收的，得走下面的空批分支回空串。
        if isinstance(paths, str) or not hasattr(paths, "__iter__"):
            paths = [paths]
        plist = list(paths)

        added, tally = 0, {}
        for p in plist:
            got, code = self._try_add(p)
            if got:
                added += 1
            else:
                tally[code] = tally.get(code, 0) + 1
        if not tally:
            return added, ""                     # 全收下了 ⇒ 没有理由要说
        if len(plist) == 1:
            return added, _SINGLE[next(iter(tally))]   # ★ 单文件：逐字不变

        parts = []
        for i, code in enumerate(c for c in _SUMMARY_ORDER if c in tally):
            lead = "有" if i == 0 else "另外"
            parts.append(f"{lead} {tally[code]} 个{_SUMMARY[code]}")
        return added, "；".join(parts)

    def remove(self, path: str) -> bool:
        """按规范化路径删。删掉了回 True；本来就不在回 False。"""
        if not isinstance(path, str):
            return False
        key = self._key(path)
        for i, (_, k) in enumerate(self._items):
            if k == key:
                del self._items[i]
                return True
        return False

    def clear(self) -> None:
        self._items.clear()

    def paths(self) -> list[str]:
        """按加入顺序返回一份**副本** —— 调用方改了返回值，不许影响内部表。"""
        return [orig for orig, _ in self._items]

    def has(self, path: str) -> bool:
        if not isinstance(path, str):
            return False
        key = self._key(path)
        return any(k == key for _, k in self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __contains__(self, path) -> bool:
        return self.has(path)
