"""系统托盘入口与菜单操作。"""
from pathlib import Path

from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from .shell import HK_QUIT, HK_SELECT, HK_TOGGLE

def make_icon() -> QIcon:
    return QIcon(str(Path(__file__).resolve().parents[1] / "assets" / "zhilu.ico"))


class Tray(QSystemTrayIcon):
    """薄壳：一个菜单 + 三个动作，动作全部转交 `on_action(hk_id)`。

    `snapshot` 是个无参函数，返回 `(覆盖层可见, 正在框选)` —— 菜单每次弹出前拿它刷勾选态。
    传函数而不是传对象，是为了让这一层不认识 `GlassOverlay`（`win32\\` 不 import 产品）。
    """

    def __init__(self, on_action, snapshot, parent=None):
        super().__init__(make_icon(), parent)
        self._on_action = on_action
        self._snapshot = snapshot
        self.setToolTip("指路 · 左键 显示/隐藏，右键更多")

        menu = QMenu()
        self._acts = {}
        # 三项镜像热键里的三个（显示/隐藏、框选、退出），但**顺序是菜单逻辑序、不是
        # 热键表序**（2026-10-10 换键后热键表按 id 排 = Z/Q/X/C，菜单仍是
        # 显示/隐藏 · 框选 | 退出）。「恢复全屏(C)」**不设**菜单项：它在「框选」的
        # 三态里已有等效路径（收缩态按「框选」= 展开），单列一项只会多一个会漂的真相。
        # 「退出」与前面之间加一条分隔线 —— 它是个不可逆动作，不该挨着"显示/隐藏"被误点。
        for hk_id, text, checkable in ((HK_TOGGLE, "显示/隐藏", True),
                                       (HK_SELECT, "框选", True),
                                       (None, None, False),
                                       (HK_QUIT, "退出", False)):
            if hk_id is None:
                menu.addSeparator()
                continue
            act = QAction(text, menu)
            act.setCheckable(checkable)
            # 默认参绑定：不绑的话闭包抓到的是循环最后那个 hk_id
            act.triggered.connect(lambda _checked=False, i=hk_id: self._on_action(i))
            menu.addAction(act)
            self._acts[hk_id] = act

        self._menu = menu          # ★ 必须留引用：QSystemTrayIcon 不接管菜单的所有权
        self.setContextMenu(menu)
        menu.aboutToShow.connect(self._refresh)
        self.activated.connect(self._on_activated)

    def _refresh(self):
        visible, selecting = self._snapshot()
        self._acts[HK_TOGGLE].setChecked(bool(visible))
        self._acts[HK_SELECT].setChecked(bool(selecting))

    def _on_activated(self, reason):
        # 左键单击 = 显示/隐藏（2026-10-07 定的）；右键由 Qt 自己弹菜单。
        # 双击会连发 Trigger（Qt 的约定），走的是同一条幂等路径，无害。
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._on_action(HK_TOGGLE)

    def start(self) -> bool:
        """显示图标。返回 False = 这台机器/这个会话**没有通知区**。

        ★ 与 `register_hotkeys()` 同一条纪律：失败必须让调用方打印出来。
        静默失败在这里格外坏 —— 用户会以为"热键没了还有托盘"，其实两个都没有。
        """
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        self.show()
        return True

    def menu_state(self):
        """给验证脚本读的只读快照：`[(文本, 勾选态, 可勾选), …]`，分隔符以 `(None,)*3` 占位。"""
        out = []
        for item in self._menu.actions():
            if item.isSeparator():
                out.append((None, None, None))
            else:
                out.append((item.text(), bool(item.isChecked()),
                            bool(item.isCheckable())))
        return out
