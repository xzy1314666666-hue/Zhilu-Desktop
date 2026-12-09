"""交付包的依赖检查入口；不创建窗口、不截图、不录音、不调用模型。"""
import importlib
import json
from pathlib import Path


def check_runtime(report_path):
    from . import _paths
    modules = ('PyQt6.QtWidgets','PyQt6.QtOpenGLWidgets','PyQt6.QtMultimedia','PyQt6.QtNetwork','PyQt6.QtPdf',
               'PyQt6.QtTextToSpeech','zhilu_sample.glass.renderer','numpy','mss','PIL.Image','httpx',
               'msgspec','windows_capture','comtypes','comtypes.gen.UIAutomationClient',
               'zhilu.capture','zhilu.llm.transcription','zhilu_sample.screen_interactions',
               'zhilu_sample.model_service')
    failures = []
    for name in modules:
        try:
            importlib.import_module(name)
        except Exception as exc:
            failures.append({'module': name, 'error_type': type(exc).__name__})
    if not Path(__file__).with_name('assets').joinpath('model-service-check.wav').is_file():
        failures.append({'module': 'zhilu_sample.model_service',
                         'asset': 'model-service-check.wav', 'error_type': 'FileNotFoundError'})
    from PyQt6.QtCore import QCoreApplication, QLibraryInfo
    app = QCoreApplication.instance() or QCoreApplication([])
    plugins = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))
    platform_ready = (plugins / 'platforms/qwindows.dll').is_file()
    engines = []
    if not any(item['module']=='PyQt6.QtTextToSpeech' for item in failures):
        from PyQt6.QtTextToSpeech import QTextToSpeech
        engines = [name for name in QTextToSpeech.availableEngines() if name != 'mock']
    report = {'status': 'ok' if not failures and platform_ready else 'failed',
              'failures': failures, 'windows_platform_plugin': platform_ready,
              'speech_engines': engines}
    Path(report_path).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0 if report['status']=='ok' else 1
