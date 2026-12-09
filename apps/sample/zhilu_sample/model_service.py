"""模型服务设置和连接验证。探测只使用程序生成的内容。"""

from dataclasses import replace
import json
from pathlib import Path
import random
from threading import Event, Thread

from PIL import Image, ImageDraw
from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QToolTip, QVBoxLayout,
)

from . import _paths
from zhilu.llm import LLMError, ModelClient
from zhilu.llm.product_config import (ModelProfile, PRESETS, active_profile, profile_change,
                                      remove_profile, save_profile)
from zhilu.llm.transcription import transcribe_wav


def check_service(profile, cancelled, progress):
    client = ModelClient(**profile.client_settings(allow_images=True), timeout_s=18, max_retries=1)
    client._cancel_check = cancelled
    token = str(random.randint(100000, 999999))
    answer = client.complete(f'连接测试。请原样回复这六位数字，不添加其他内容：{token}', max_tokens=64)
    if answer.text.strip() != token:
        raise LLMError('text_check', '模型未正确回复测试文字，请检查模型 ID 或更换模型。')

    progress('文字通过，正在验证图片定位…')
    image = Image.new('RGB', (480, 280), '#edf2f8')
    draw = ImageDraw.Draw(image)
    colors = ['#e33443', '#115bcc', '#20985e']
    random.shuffle(colors)
    left = 0
    for index, color in enumerate(colors):
        x = 36 + 150 * index
        draw.rounded_rectangle((x, 108, x + 108, 162), radius=10, fill=color)
        if color == '#e33443':
            left = x
    vision = False
    try:
        answer = client.complete(
            '在图中找到红色按钮。仅返回该按钮的归一化边界框 JSON 数组 [x0,y0,x1,y1]。'
            '整张图左上角为 (0,0)，右下角为 (1,1)。', images=[image], max_tokens=128)
        raw = answer.text.strip()
        if raw.startswith('```') and raw.endswith('```'):
            raw = raw.split('\n', 1)[-1][:-3]
        coordinates = json.loads(raw)
        if not isinstance(coordinates, list) or any(type(value) not in (float, int) for value in coordinates):
            raise ValueError
        x0, y0, x1, y1 = (value / 1000 if value > 1 else value for value in coordinates)
        if 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1:
            x0, y0, x1, y1 = x0 * 480, y0 * 280, x1 * 480, y1 * 280
            overlap = (max(0, min(x1, left + 108) - max(x0, left))
                       * max(0, min(y1, 162) - max(y0, 108)))
            union = (x1 - x0) * (y1 - y0) + 108 * 54 - overlap
            vision = overlap / union >= 0.45
        vision_note = '' if vision else '模型未正确定位测试图中的按钮。'
    except LLMError as exc:
        vision_note = exc.message
    except (ValueError, TypeError, OverflowError):
        vision_note = '模型返回的定位坐标无法读取。'

    progress('正在验证语音转写…')
    voice = False
    try:
        if not cancelled():
            wav = Path(__file__).with_name('assets') / 'model-service-check.wav'
            spoken = transcribe_wav(wav.read_bytes(), profile=profile, cancelled=cancelled)
            voice = 'hello world' in ' '.join(spoken.casefold().replace(',', ' ').split())
        voice_note = '' if voice else '模型未正确转写测试语音。'
    except LLMError as exc:
        voice_note = exc.message
    except OSError:
        voice_note = '找不到内置语音测试素材。'
    return replace(profile, vision=vision, voice=voice), vision_note, voice_note


STYLE = '''
    QDialog {background:#1e2835; color:#e4edf8; font:14px "Microsoft YaHei UI";}
    QLabel {color:#dbe6f3;}
    QLabel#title {font-size:23px; font-weight:600; color:#f3f7fc;}
    QLabel#detail {color:#b3c4d7;}
    QLabel#status {background:#253749; border-radius:8px; padding:10px; color:#dcebf9;}
    QLineEdit, QComboBox, QPushButton {
        color:#e4edf8; background:#29394b; border:1px solid #526a83; border-radius:7px;
        padding:7px 11px; min-height:20px;
    }
    QComboBox {padding-right:23px;}
    QComboBox QAbstractItemView {background:#29394b; color:#e4edf8; selection-background-color:#40617d;}
    QLineEdit:focus, QComboBox:focus, QPushButton:focus {border-color:#9bd5ff;}
    QPushButton:hover {background:#374f68;}
    QPushButton#primary {background:#a9d8ff; color:#10273b; border-color:#a9d8ff; font-weight:600;}
    QPushButton#primary:hover {background:#c3e5ff;}
    QPushButton:disabled, QPushButton#primary:disabled {background:#29394b; color:#8ca0b6; border-color:#42576c;}
    QPushButton[keyLink="true"] {
        background:transparent; color:#a9d8ff; border-color:transparent;
        padding:3px 6px; min-height:16px;
    }
    QPushButton[keyLink="true"]:hover {background:#374f68; color:#e4f3ff;}
    QPushButton[keyLink="true"]:focus {border-color:#9bd5ff;}
'''


class ModelServiceDialog(QDialog):
    _progress = pyqtSignal(str)
    _checked = pyqtSignal(object, str)

    def __init__(self, owner, stop_context, after_change):
        super().__init__(owner, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self._stop_context = stop_context
        self._after_change = after_change
        self._active = active_profile()
        self._check = None
        self._partial = None
        self.setWindowTitle('指路 · 模型服务')
        self.setStyleSheet(STYLE)
        self.setFixedWidth(498)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        title = QLabel('模型服务')
        title.setObjectName('title')
        layout.addWidget(title)
        self.current = QLabel()
        self.current.setObjectName('detail')
        self.current.setWordWrap(True)
        layout.addWidget(self.current)

        form = QFormLayout()
        form.setSpacing(9)
        layout.addLayout(form)
        self.provider = QComboBox()
        for code, preset in PRESETS.items():
            self.provider.addItem(preset.name, code)
        form.addRow('服务平台', self.provider)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setMaxLength(2000)
        self.key.setInputMethodHints(Qt.InputMethodHint.ImhHiddenText | Qt.InputMethodHint.ImhSensitiveData
                                     | Qt.InputMethodHint.ImhNoPredictiveText)
        form.addRow('API Key', self.key)
        key_actions = QHBoxLayout()
        key_actions.setSpacing(6)
        self.open_key_page = QPushButton('获取 API Key')
        self.copy_key_page = QPushButton('复制链接')
        for button in (self.open_key_page, self.copy_key_page):
            button.setProperty('keyLink', True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAutoDefault(False)
            key_actions.addWidget(button)
        key_actions.addStretch()
        form.addRow('', key_actions)
        self.open_key_page.clicked.connect(self._open_key_page)
        self.copy_key_page.clicked.connect(self._copy_key_page)

        self.model = QLineEdit()
        self.model.setMaxLength(200)
        form.addRow('模型 ID', self.model)
        self.workspace = QLineEdit()
        self.workspace.setMaxLength(63)
        self.workspace.setPlaceholderText('北京地域，可留空使用公共服务地址')
        form.addRow('百炼业务空间', self.workspace)
        self._workspace_label = form.labelForField(self.workspace)
        self.address = QLabel()
        self.address.setWordWrap(True)
        self.address.setObjectName('detail')
        form.addRow('请求发往', self.address)

        detail = QLabel('测试会发送测试文字、合成图片和合成语音，可能产生少量费用。'
                        'API Key 保存在 Windows 凭据管理器。切换配置会结束当前任务并开始新对话。')
        detail.setObjectName('detail')
        detail.setWordWrap(True)
        layout.addWidget(detail)
        self.status = QLabel()
        self.status.setObjectName('status')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        row = QHBoxLayout()
        layout.addLayout(row)
        self.disconnect = QPushButton('移除本机密钥')
        row.addWidget(self.disconnect)
        row.addStretch()
        self.close_button = QPushButton('关闭')
        row.addWidget(self.close_button)
        self.test = QPushButton('测试并启用')
        self.test.setObjectName('primary')
        row.addWidget(self.test)

        if self._active is not None:
            self.provider.setCurrentIndex(self.provider.findData(self._active.provider))
        self.provider.currentIndexChanged.connect(self._select_provider)
        for edit in (self.key, self.model, self.workspace):
            edit.textChanged.connect(self._edited)
        self.test.clicked.connect(self._start)
        self.close_button.clicked.connect(self.reject)
        self.disconnect.clicked.connect(self._disconnect)
        self._progress.connect(self._show_progress)
        self._checked.connect(self._finish)
        self._select_provider()
        self._show_active()
        self.key.setFocus()

    def _show_active(self):
        profile = self._active
        self.current.setText(f'当前使用 {profile.preset.name} · {profile.model}' if profile else '尚未连接模型服务')
        self.disconnect.setEnabled(profile is not None)
        if profile:
            self.status.setText(self._capabilities(profile))
        else:
            self.status.setText('填写平台提供的 API Key，测试成功后即可使用。')

    def _select_provider(self):
        code = self.provider.currentData()
        preset = PRESETS[code]
        same = self._active if self._active and self._active.provider == code else None
        self.open_key_page.setToolTip(f'在浏览器中打开 {preset.name} 的 API Key 管理页')
        self.copy_key_page.setToolTip('复制 API Key 管理页的网址')
        self.workspace.setVisible(code == 'qwen')
        self._workspace_label.setVisible(code == 'qwen')
        self.workspace.setText(same.workspace if same else '')
        self.model.setText(same.model if same else preset.model)
        self.key.setText('')
        self._edited()

    def _open_key_page(self):
        url = PRESETS[self.provider.currentData()].key_page_url
        if not QDesktopServices.openUrl(QUrl(url)):
            button = self.open_key_page
            QToolTip.showText(button.mapToGlobal(button.rect().bottomLeft()),
                              '无法打开浏览器，可以复制链接后手动打开。', button)

    def _copy_key_page(self):
        url = PRESETS[self.provider.currentData()].key_page_url
        QApplication.clipboard().setText(url)
        button = self.copy_key_page
        QToolTip.showText(button.mapToGlobal(button.rect().bottomLeft()), '已复制链接', button)

    def _edited(self):
        self._partial = None
        self.test.setText('测试并启用')
        preset = PRESETS[self.provider.currentData()]
        workspace = self.workspace.text().strip() if self.provider.currentData() == 'qwen' else ''
        stored = (self._active is not None and self._active.provider == self.provider.currentData()
                  and self._active.workspace == workspace)
        self.key.setPlaceholderText('已保存 · 留空沿用' if stored else '粘贴 API Key')
        self.address.setTextFormat(Qt.TextFormat.PlainText)
        self.address.setText(preset.base_url if not workspace
                             else f'https://{workspace}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1')
        self.test.setEnabled(bool(self.model.text().strip() and (stored or self.key.text().strip())))
        self._show_active()

    def _start(self):
        if self._partial is not None:
            self._activate(self._partial)
            return
        code = self.provider.currentData()
        workspace = self.workspace.text().strip() if code == 'qwen' else ''
        key = self.key.text().strip()
        if not key and self._active and self._active.provider == code and self._active.workspace == workspace:
            key = self._active.api_key
        try:
            profile = ModelProfile(code, self.model.text().strip(), key, workspace)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        event = self._check = Event()
        self._busy(True)
        self.status.setText('正在验证文字连接…')
        checked, progress = self._checked.emit, self._progress.emit

        def work():
            try:
                result, problem = check_service(profile, event.is_set, progress), ''
            except LLMError as exc:
                result, problem = None, exc.message
            except Exception:
                result, problem = None, '连接测试未完成，请检查网络与配置后重试。'
            try:
                if not event.is_set():
                    checked(result, problem)
            except RuntimeError:
                pass

        Thread(target=work, name='zhilu-model-service', daemon=True).start()

    def _busy(self, busy):
        for control in (self.provider, self.key, self.model, self.workspace, self.test):
            control.setEnabled(not busy)
        self.disconnect.setEnabled(not busy and self._active is not None)
        self.close_button.setText('取消测试' if busy else '关闭')

    def _show_progress(self, message):
        if self._check and not self._check.is_set():
            self.status.setText(message)

    def _finish(self, result, problem):
        if self._check is None or self._check.is_set():
            return
        self._check = None
        self._busy(False)
        if result is None:
            self.status.setText(problem)
            return
        profile, vision_note, voice_note = result
        if not profile.vision:
            self._partial = profile
            self.test.setText('启用文字问答')
            self.status.setText('文字已通过。图片定位未通过。' + vision_note
                                + ('\n语音未通过。' + voice_note if voice_note else '\n语音已通过。'))
            return
        if self._activate(profile):
            self.status.setText(self._capabilities(profile) + ('\n' + voice_note if voice_note else ''))

    @staticmethod
    def _capabilities(profile):
        return ('文字可用 · ' + ('截图指路可用' if profile.vision else '截图指路未通过')
                + ' · ' + ('语音可用' if profile.voice else '语音未通过'))

    def _activate(self, profile):
        changed = self._active != profile
        try:
            # 存储确认成功后才结束旧任务。释放锁前，旧请求已经收到取消通知。
            with profile_change:
                save_profile(profile)
                if changed:
                    self._stop_context()
        except (OSError, ValueError):
            self.status.setText('无法保存到 Windows 凭据管理器。请重试。')
            return False
        self._active = profile
        self.key.setText('')
        self._edited()
        if changed:
            self._after_change(profile)
        return True

    def _disconnect(self):
        if self._active is None:
            return
        message = (f'移除本机保存的 {self._active.preset.name} API Key？'
                   '这会结束当前任务，并让指路停止使用这把密钥。'
                   '\n\n如需让密钥失效，请到服务平台撤销。')
        confirm = QMessageBox.question(self, '移除本机密钥', message,
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                       QMessageBox.StandardButton.No)
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            with profile_change:
                remove_profile()
                self._stop_context()
        except OSError:
            self.status.setText('无法移除凭据，请重试。')
            return
        self._active = None
        self._after_change(None)
        self._select_provider()

    def done(self, result):
        if self._check:
            self._check.set()
        self.key.setText('')
        super().done(result)
