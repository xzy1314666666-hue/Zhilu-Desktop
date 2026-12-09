"""指路桌面应用入口，统一创建应用、窗口、托盘与快捷键。

运行 apps/sample/run.py；--windowed 用于窗口调试。采集与模型包由需要它的模块加载。
"""
import sys

if __name__ == '__main__':
    # 打包后的只读辅助进程必须在创建 Qt 窗口或注册钩子前分流。
    import multiprocessing
    multiprocessing.freeze_support()

from PyQt6.QtGui import QSurfaceFormat
from PyQt6.QtWidgets import QApplication, QMessageBox

from zhilu_sample.glass.shaders import INNER_MM, RADIUS_MAX_MM, RADIUS_REL
from zhilu_sample.instance import AppInstance, InstanceError
from zhilu_sample.win32.shell import (
    HK_EXPAND,
    HK_PAUSE,
    HK_NEXT,
    HK_RECALL,
    HK_RELATION,
    HK_QUIT,
    HK_SELECT,
    HK_TOGGLE,
    HotkeyFilter,
    make_gl_format,
    reassert_topmost,
    register_hotkeys,
    unregister_hotkeys,
)
from zhilu_sample.win32.tray import Tray, make_icon


def __getattr__(name):
    # 调试脚本仍可从入口加载覆盖层，重复启动不会为此初始化渲染器。
    if name == 'GlassOverlay':
        from zhilu_sample.overlay import GlassOverlay
        return GlassOverlay
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def show_existing(overlay):
    """重复启动只唤回入口；不切换暂停、不开始录音或重新观察。"""
    if not getattr(overlay, '_closing', False):
        overlay.setVisible(True)
        reassert_topmost(overlay._hwnd)


def make_do_action(app, overlay):
    """四个动作的**唯一实现** —— 热键与托盘都调它。

    ★ 为什么提成工厂放模块级：两套实现 = 两套会漂移的真相（`HK_*` 在 Pro 与 Demo
      两边语义相反那类教训的复刻）。放在模块级还多一件事 —— P4a 的验证脚本
      （`verify/z_tray.py`）能 `from run import make_do_action` 拿到**同一份**实现来跑；
      探针里再抄一份就是第三套真相。
    """
    def do_action(hk_id):
        if hk_id == HK_QUIT:
            app.quit()
        elif hk_id == HK_TOGGLE:
            visible = not overlay.isVisible()
            overlay.setVisible(visible)
            if visible:
                reassert_topmost(overlay._hwnd)
        elif hk_id == HK_SELECT:
            overlay.toggle_select()
        elif hk_id == HK_NEXT:
            overlay._task_feedback('next')
        elif hk_id == HK_RECALL:
            overlay._screen_action('recall')
        elif hk_id == HK_RELATION:
            overlay._screen_action('line')
        elif hk_id == HK_PAUSE:
            overlay.toggle_pause()
        # ★ 2026-10-10：`Ctrl+Shift+C 恢复全屏`（HK_EXPAND）这一支**回来了**。
        #   09-25 删它的理由（它是「框选」的第三态、多抢一组全局热键）随合仓
        #   `overlay.expand()`、**不管当前什么态**（全屏静止态下 expand 自己
        elif hk_id == HK_EXPAND:
            overlay.expand()

    return do_action


def main() -> int:
    if '--check-runtime' in sys.argv:
        index = sys.argv.index('--check-runtime')
        if index + 1 >= len(sys.argv) or sys.argv[index + 1].startswith('--'):
            return 2
        from zhilu_sample.runtime_check import check_runtime
        return check_runtime(sys.argv[index + 1])
    if '--door-exercise' in sys.argv:
        from zhilu_sample.door_lab import DoorLab
        app = QApplication(sys.argv)
        lab = DoorLab()
        lab.show()
        return app.exec()
    windowed = '--windowed' in sys.argv

    # 必须在 QApplication 之前设默认格式
    QSurfaceFormat.setDefaultFormat(make_gl_format())

    app = QApplication(sys.argv)
    app.setOrganizationName('Zhilu')
    app.setApplicationName('Zhilu')
    app.setWindowIcon(make_icon())
    instance = AppInstance(app)
    try:
        if not instance.claim():
            return 0
    except InstanceError as exc:
        QMessageBox.warning(None, '指路', str(exc))
        return 1
    # 只有首次启动需要加载 OpenGL。重复启动在本机发出唤回消息后即可退出。
    from zhilu_sample.overlay import GlassOverlay

    # ★ P4a 必须的一条：托盘常驻的进程不能"最后一个窗口关了就走"。
    #   不设它有个**真会发生**的场景：用户用热键把覆盖层收起来（那是 hide，不是 close）
    #   之后去点托盘菜单 —— 菜单是窗口，菜单一关，Qt 数到"最后一个窗口已关闭"就把
    #   整个进程带走了（托盘图标变成僵尸，且用户根本没点过退出）。
    app.setQuitOnLastWindowClosed(False)

    # ★ intro=True（2026-10-11，P4b 缺口 C）：产品入口打开启动动画 ——
    #   玻璃从球的形状长开到全屏，不再是"啪"一声整屏出现。
    #   探针/验证脚本不传（默认关），既有读数一个数不动；理由见 overlay 的 __init__。
    overlay = GlassOverlay(windowed=windowed, intro=True)
    instance.requested.connect(lambda: show_existing(overlay))
    do_action = make_do_action(app, overlay)

    hotkey_filter = HotkeyFilter(do_action)
    app.installNativeEventFilter(hotkey_filter)

    overlay.start()   # 先建好原生窗口，热键回调里要用 _hwnd
    registered = register_hotkeys()
    overlay._next_hotkey_available = bool(registered and HK_NEXT in registered)
    overlay._recall_hotkey_available = bool(registered and HK_RECALL in registered)

    # 托盘放在热键注册**之后**：注册失败那几行警告就紧跟在"托盘已就绪"下面，
    # 读起来才是"这个功能的热键没了 ⇒ 去托盘找"。
    tray = Tray(do_action, lambda: (overlay.isVisible(), overlay._selecting))
    if tray.start():
        print("  托盘      已就绪（左键 显示/隐藏；右键 显示/隐藏 · 框选 · 退出）")
    else:
        print("  ⚠️  系统托盘不可用 —— 兜底入口不存在：热键若也注册失败，"
              "「显示/隐藏」「框选」就真的没有入口了")
    app.aboutToQuit.connect(tray.hide)   # 不摘掉会留一个僵尸图标（要鼠标划过才消失）

    # 自检：hasAlpha 必须是 True，否则说明是配置问题（属性设晚了 / 默认格式没带 alpha）
    handle = overlay.windowHandle()
    if handle:
        f = handle.format()
        print(f"  窗口格式  hasAlpha={f.hasAlpha()}  alphaBufferSize={f.alphaBufferSize()}")
    print(f"  玻璃层    {'窗口模式 1280x720' if windowed else '全屏'}，默认鼠标穿透")
    print( "  玩法      鼠标移到屏幕边缘 → 光带显形；移到顶部正中 → 关闭按钮")
    print(f"  收缩      环厚 {INNER_MM:.2f} 毫米，阳角圆角 = 选区短边的 {RADIUS_REL:.0%}"
          f"（上限 {RADIUS_MAX_MM:.0f} 毫米）")
    print( "  热键      Ctrl+Shift+Z  显示/隐藏    Ctrl+Shift+Q  退出")
    print( "            Ctrl+Shift+X  框选（再按一次取消；已收缩时按它展开回全屏）")
    print( "            Ctrl+Shift+C  恢复全屏")
    print( "            Ctrl+Shift+P  暂停/继续当前请求（也可点范围条上的按钮）")
    print( "  兜底      前三项热键在托盘菜单里各有一份；「恢复全屏」用托盘的「框选」项"
           "同样能达成（热键被别的程序占了也能用）")

    app.aboutToQuit.connect(unregister_hotkeys)
    app.aboutToQuit.connect(overlay.stop_mouse_hook)   # 全局鼠标钩子，退出时摘掉
    # 后台管线线程。★ 不接这根线的后果不是"少收一个线程"：`QThread` 对象析构时
    # 若还在跑，Qt 直接 abort 整个进程 —— 用户好好地点了"退出"，退出码却是崩溃。
    app.aboutToQuit.connect(overlay.stop_pipeline)
    # 先收住钩子和在途处理，最后释放锁，避免退出期间新实例抢热键。
    app.aboutToQuit.connect(instance.close)
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
