"""Windows 发行包；收集运行依赖和内置合成语音，不包含用户数据。"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent
project_paths = [str(root / 'apps/sample'), str(root / 'apps/sidecar/src')]
import sys
sys.path[:0] = project_paths
hidden = collect_submodules('zhilu_sample') + collect_submodules('zhilu')
hidden += ['OpenGL.platform.win32','PyQt6.QtMultimedia','PyQt6.QtTextToSpeech']
# 预生成 UI Automation 类型，打包后不依赖运行时向安装目录写入代码。
from comtypes.client import GetModule
uia = GetModule('UIAutomationCore.dll')
hidden += collect_submodules('comtypes') + [uia.__name__, uia.__wrapper_module__.__name__]
blender_scripts = [
    (str(root / 'apps/sample/zhilu_sample' / name), 'zhilu_sample')
    for name in ('door_exercise.py', 'door_blender_worker.py')
]
app_icon = str(root / 'apps/sample/zhilu_sample/assets/zhilu.ico')
model_service_audio = str(root / 'apps/sample/zhilu_sample/assets/model-service-check.wav')
analysis = Analysis([str(root / 'apps/sample/run.py')], pathex=project_paths,
                    binaries=[], datas=blender_scripts + [(app_icon, 'zhilu_sample/assets'),
                                                          (model_service_audio, 'zhilu_sample/assets')],
                    hiddenimports=hidden,
                    excludes=['PySide6','PySide2','PyQt5','IPython','matplotlib','pandas','scipy','tkinter'],
                    noarchive=False)
# 指路的玻璃层使用 OpenGL 核心 API；不需要 PyOpenGL 自带的 GLUT/GLE 或 VC++ 2010。
optional_gl = {'freeglut32.vc10.dll', 'freeglut64.vc10.dll', 'gle32.vc10.dll',
               'gle64.vc10.dll', 'msvcr100.dll'}
analysis.binaries = [entry for entry in analysis.binaries if Path(entry[0]).name.lower() not in optional_gl]
analysis.datas = [entry for entry in analysis.datas if Path(entry[0]).name.lower() not in optional_gl]
archive = PYZ(analysis.pure)
executable = EXE(archive, analysis.scripts, [], exclude_binaries=True,
                 name='指路', debug=False, bootloader_ignore_signals=False,
                 strip=False, upx=False, console=False, icon=app_icon)
distribution = COLLECT(executable, analysis.binaries, analysis.datas,
                       strip=False, upx=False, name='指路')
