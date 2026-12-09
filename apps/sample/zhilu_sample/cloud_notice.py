"""首次云端使用说明；屏幕和语音分开记录，不在待机时采集或联网。"""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMessageBox
from .appearance import DIALOG_STYLE


def show_notice(owner, kind, destination=None):
    dialog = QMessageBox(owner)
    dialog.setWindowTitle('指路 · 首次使用说明')
    dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    if kind == 'voice':
        dialog.setText('使用语音提问')
        dialog.setInformativeText('点击开始后，指路会获取本次录音并发送到云端转成文字。'
                                  '录音默认不保存到本机。转写结果可检查、修改，问题不会自动发送。'
                                  '\n\n你可以取消录音；已经发出的请求无法撤回，取消后不再使用返回结果。')
    elif kind == 'materials':
        dialog.setText('使用所选资料提问')
        dialog.setInformativeText('发送后，所选文件的内容、框选图片和问题将交给云端模型回答。')
    elif kind == 'text_materials':
        dialog.setText('使用所选文字资料提问')
        dialog.setInformativeText('发送后，所选文件中提取的文字和本轮问题将交给云端模型回答。')
    elif kind == 'text':
        dialog.setText('只问文字')
        dialog.setInformativeText('本轮提问和最近的文字对话会发送给云端模型回答。'
                                  '这个模式不获取或上传屏幕，不调用麦克风；'
                                  '如果你主动使用语音输入，录音和转写仍按语音使用说明处理。'
                                  '需要分析画面时，可在面板中切回当前窗口、主屏或选区。')
    else:
        dialog.setText('使用屏幕提问')
        dialog.setInformativeText('发送问题后，指路会按你选择的窗口、主屏或选区获取画面，'
                                  '将画面和问题发送到云端模型分析。截图默认不保存到本机。'
                                  '开启自动跟进后，指路会在任务窗口内按需查看操作结果，不持续录屏。'
                                  '\n\n待机、暂停和结束任务后不继续获取画面。'
                                  '可取消后调整范围，再发送问题。')
    if destination:
        dialog.setInformativeText(dialog.informativeText() + f'\n\n接收方：{destination}')
    dialog.setStyleSheet(DIALOG_STYLE)
    proceed = dialog.addButton('继续', QMessageBox.ButtonRole.AcceptRole)
    dialog.addButton('取消', QMessageBox.ButtonRole.RejectRole)
    dialog.setDefaultButton(proceed)
    owner._cloud_notice = dialog
    try:
        dialog.exec()
        return dialog.clickedButton() is proceed
    finally:
        owner._cloud_notice = None
        dialog.deleteLater()


def ensure_cloud_use(owner, kind, settings, prompt=None, *, destination=None):
    if kind not in ('screen', 'voice', 'text', 'materials', 'text_materials'):
        raise ValueError('未知云端使用类型')
    key = {'screen': 'cloud_notice_v2_screen', 'voice': 'cloud_notice_v1_voice',
           'text': 'cloud_notice_v1_text', 'materials': 'cloud_notice_v1_materials',
           'text_materials': 'cloud_notice_v1_text_materials'}[kind]
    if destination:
        key = f'model_service_consent/{destination}/{kind}'
    if settings.value(key, False, type=bool):
        return True
    agreed = prompt(owner, kind) if prompt else show_notice(owner, kind, destination)
    if not agreed:
        return False
    settings.setValue(key, True)
    return True
