"""柜门对照原型。预览和检查均在本机执行。"""
import json
from pathlib import Path

from PyQt6.QtCore import QPointF, QProcess, QProcessEnvironment, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
                             QPushButton, QSlider, QVBoxLayout, QWidget)

from .door_exercise import RESULT_PREFIX, SAMPLE, SIDES, door_outline, find_blender, hinge_drift, pivot, worker_arguments


class DoorView(QWidget):
    def __init__(self, moving, parent=None):
        super().__init__(parent)
        self.moving = moving
        self.goal = 'left'
        self.degrees = 0
        self.geometry_spec = SAMPLE
        self.setMinimumHeight(210)
        self.setAccessibleName('门板俯视对照')

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor('#151c26'))
        width = self.geometry_spec['width']
        depth = self.geometry_spec['depth']
        scale = min(self.width() / 2.65, self.height() / 1.8) / width
        cx, cy = self.width() / 2, self.height() * 0.64

        def point(x, y):
            return QPointF(cx + x * scale, cy - y * scale)

        painter.setPen(QPen(QColor('#253443'), 1))
        for offset in (-1, -0.5, 0, 0.5, 1):
            painter.drawLine(point(offset * width, -0.23 * width), point(offset * width, 1.11 * width))
        for offset in (0, 0.25, 0.5, 0.75, 1):
            painter.drawLine(point(-1.1 * width, offset * width), point(1.1 * width, offset * width))
        frame = QPen(QColor('#8b9bad'), 2, Qt.PenStyle.DashLine)
        painter.setPen(frame)
        painter.drawLine(point(-width / 2, 0), point(width / 2, 0))
        door_color = QColor('#a4bdce' if not self.degrees else
                            '#efb48c' if self.moving != self.goal else '#92d4bd')
        fill = QColor(door_color)
        fill.setAlpha(138)
        painter.setPen(QPen(door_color, 2))
        painter.setBrush(fill)
        angle = -self.degrees if self.goal == 'right' else self.degrees
        outline = door_outline(width, depth, self.moving, angle, self.geometry_spec.get('outline'))
        polygon = [point(x, y) for x, y in outline]
        painter.drawPolygon(QPolygonF(polygon))
        if depth < width * 0.002:
            painter.drawLine(polygon[0], polygon[1])
        painter.setPen(QPen(QColor('#151c26'), 2))
        painter.setBrush(QColor('#e3ebf4'))
        painter.drawEllipse(point(pivot(self.goal, width), 0), 6, 6)


class DoorLab(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle('指路 · 柜门实验')
        self.setMinimumSize(670, 610)
        self.resize(830, 640)
        self.setStyleSheet('''
            QDialog { background: #202936; color: #e4edf7; font-family: "Microsoft YaHei UI"; }
            QLabel { color: #dce7f3; font-size: 14px; }
            QLabel#title { color: #f1f7ff; font-size: 26px; font-weight: bold; }
            QLabel#secondary { color: #aabccd; }
            QLabel#readout { color: #d8e9f6; font-weight: bold; }
            QComboBox, QPushButton { font-size: 14px; color: #e1edf8; background: #2a3a4b;
                border: 1px solid #51677b; border-radius: 6px; padding: 7px 10px; }
            QPushButton:hover { background: #3b5368; }
            QPushButton:focus, QComboBox:focus { border-color: #9bd1da; }
            QPushButton:disabled, QComboBox:disabled { color: #8191a3; border-color: #354454; }
            QPushButton#primary { background: #386269; border-color: #709ca3; }
            QPushButton#primary:hover { background: #42777f; }
            QPushButton#primary:disabled { background: #2c3d46; border-color: #354454; }
            QSlider::groove:horizontal { background: #101720; height: 6px; border-radius: 3px; }
            QSlider::handle:horizontal { background: #a4d6db; width: 17px; margin: -6px 0; border-radius: 8px; }
        ''')
        self.blender = find_blender()
        self.source = None
        self.practice = None
        self.process = None
        self.goal = 'left'
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(48)
        self.hint = QLabel('拖动滑条试开两扇门。白点标出了柜框上应该固定的门轴。')
        self.hint.setObjectName('secondary')
        self.hint.setWordWrap(True)
        self.readout = QLabel()
        self.readout.setObjectName('readout')
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName('开门角度')
        self.slider.setRange(0, 90)
        self.slider.valueChanged.connect(self.update_preview)
        self.a = DoorView('center', self)
        self.b = DoorView('left', self)
        self.a_axis = QComboBox()
        self.a_axis.setAccessibleName('A 的旋转中心')
        for key in ('center', 'left', 'right'):
            self.a_axis.addItem(SIDES[key], key)
        self.a_axis.currentIndexChanged.connect(lambda: self.update_preview(self.slider.value()))
        self.meshes = QComboBox()
        self.meshes.setAccessibleName('门板对象')
        self.meshes.currentIndexChanged.connect(self.mesh_changed)
        self.side = QComboBox()
        self.side.setAccessibleName('柜框固定门轴')
        for key in ('left', 'right'):
            self.side.addItem(SIDES[key], key)
        self.side.currentIndexChanged.connect(self.set_goal)

        self.import_button = QPushButton('选择我的 .blend')
        self.import_button.clicked.connect(self.import_project)
        self.sample_button = QPushButton('用示例')
        self.sample_button.clicked.connect(self.use_sample)
        self.make_button = QPushButton('生成练习副本')
        self.make_button.setObjectName('primary')
        self.make_button.clicked.connect(self.create_practice)
        self.open_button = QPushButton('在 Blender 打开副本')
        self.open_button.clicked.connect(self.open_practice)
        self.check_button = QPushButton('检查已保存的副本')
        self.check_button.clicked.connect(self.check_practice)
        self.hint_button = QPushButton('给我一个提示')
        self.hint_button.clicked.connect(self.show_fix_hint)
        self.blender_button = QPushButton('选择 Blender 程序')
        self.blender_button.clicked.connect(self.choose_blender)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 19, 24, 17)
        layout.setSpacing(12)
        title = QLabel('同一扇门，打开以后呢？')
        title.setObjectName('title')
        layout.addWidget(title)
        layout.addWidget(self.hint)
        comparisons = QHBoxLayout()
        for text, view in (('A　门板绕哪里转？', self.a), ('B　门板绕哪里转？', self.b)):
            column = QVBoxLayout()
            column.addWidget(QLabel(text))
            column.addWidget(view, 1)
            comparisons.addLayout(column, 1)
        layout.addLayout(comparisons, 1)
        layout.addWidget(self.slider)
        preview_controls = QHBoxLayout()
        preview_controls.addWidget(self.readout, 1)
        preview_controls.addWidget(QLabel('试改 A 的旋转中心'))
        preview_controls.addWidget(self.a_axis)
        layout.addLayout(preview_controls)
        sources = QHBoxLayout()
        for control in (self.import_button, self.meshes, self.side, self.sample_button):
            sources.addWidget(control, 1 if control is self.meshes else 0)
        layout.addLayout(sources)
        actions = QHBoxLayout()
        for button in (self.make_button, self.open_button, self.check_button, self.hint_button):
            actions.addWidget(button)
        actions.addStretch()
        actions.addWidget(self.blender_button)
        layout.addLayout(actions)
        layout.addWidget(self.status)
        self.use_sample()

    def set_goal(self):
        self.goal = self.side.currentData()
        self.a_axis.setCurrentIndex(0)
        self.slider.setValue(0)
        self.update_preview(0)

    def update_preview(self, degrees):
        axis = self.a_axis.currentData()
        for view, moving in ((self.a, axis), (self.b, self.goal)):
            view.goal, view.moving, view.degrees = self.goal, moving, degrees
            view.update()
        if not degrees:
            self.readout.setText('0°　｜　两扇门都贴合柜框')
        elif axis == self.goal:
            self.readout.setText(f'{degrees}°　｜　两扇门都沿固定门轴打开')
        else:
            distance = hinge_drift(self.a.geometry_spec['width'], axis, self.goal, degrees)
            self.readout.setText(f'{degrees}°　｜　A 门轴处偏离 {distance:.3f} 单位　·　B 保持贴合')

    def mesh_changed(self):
        geometry = self.meshes.currentData()
        if geometry:
            self.a.geometry_spec = self.b.geometry_spec = geometry
            self.slider.setValue(0)
            self.update_preview(0)
        self.update_controls()

    def update_controls(self):
        available = self.process is None
        for control in (self.import_button, self.make_button, self.open_button, self.check_button,
                        self.hint_button, self.sample_button, self.blender_button, self.meshes, self.side):
            control.setEnabled(available)
        self.meshes.setEnabled(available and self.source is not None)
        self.make_button.setEnabled(available and self.meshes.currentData() is not None)
        self.open_button.setEnabled(available and self.practice is not None)
        self.hint_button.setEnabled(available and self.practice is not None)

    def use_sample(self):
        self.source = None
        self.meshes.clear()
        self.meshes.addItem('示例门板', SAMPLE)
        self.status.setText('预览使用门板的俯视截面。生成副本后，可在 Blender 里亲手修正。'
                            if self.blender else '现在可以拖动滑条预览。导入工程、生成副本和检查结果需要 Blender。')

    def choose_blender(self):
        current = str(Path(self.blender).parent) if self.blender else ''
        selected, _ = QFileDialog.getOpenFileName(self, '选择 Blender 程序', current, 'Blender (blender.exe)')
        if selected:
            self.blender = selected
            self.status.setText('已选择 Blender。')

    def need_blender(self):
        if self.blender and not Path(self.blender).is_file():
            self.blender = None
        self.blender = self.blender or find_blender()
        if not self.blender:
            self.choose_blender()
        return bool(self.blender)

    def import_project(self):
        if not self.need_blender():
            return
        selected, _ = QFileDialog.getOpenFileName(self, '选择已保存的 Blender 工程', '', 'Blender (*.blend)')
        if selected:
            self.run_worker('正在读取可用门板…', self.project_loaded, 'inspect', selected)

    def project_loaded(self, result, selected):
        if not result['meshes']:
            self.status.setText('这个文件没有适合的门板。请用局部 Y 方向较薄的网格，并先应用修改器。')
            return
        self.source = selected
        self.meshes.clear()
        for geo in result['meshes']:
            self.meshes.addItem(geo['name'], geo)
        self.status.setText('选择门板和固定门轴。预览展示俯视的凸轮廓，副本使用该网格和实验用柜框。')

    def create_practice(self):
        if not self.need_blender():
            return
        selected, _ = QFileDialog.getSaveFileName(self, '保存新的练习副本', '柜门练习.blend', 'Blender (*.blend)',
                                                  options=QFileDialog.Option.DontConfirmOverwrite)
        if not selected:
            return
        path = Path(selected)
        if path.suffix.lower() != '.blend':
            path = path.with_name(path.name + '.blend')
        if path.exists():
            self.status.setText('请选择一个新文件名，练习不会覆盖现有文件。')
            return
        self.run_worker('正在生成练习副本…', self.practice_created, 'create',
                        self.source or '', self.meshes.currentText(), self.goal, str(path))

    def practice_created(self, result, *args):
        self.practice = args[-1]
        self.meshes.setItemData(self.meshes.currentIndex(), {**result['size'], 'outline': result['outline']})
        self.mesh_changed()
        self.status.setText(f'已生成 {Path(self.practice).name}。打开后修正开门方式，回到关门状态并保存，再回来检查。')

    def open_practice(self):
        if not self.need_blender():
            return
        process = self.blender_process()
        process.setArguments(['--disable-autoexec', self.practice])
        started, _ = process.startDetached()
        process.deleteLater()
        if not started:
            self.status.setText('Blender 未能打开练习副本。')

    def check_practice(self):
        if not self.need_blender():
            return
        filename, _ = QFileDialog.getOpenFileName(self, '选择已保存的练习副本', self.practice or '',
                                                  'Blender (*.blend)')
        if filename:
            self.run_worker('正在试开 15°、45° 和 90°…', self.practice_checked, 'check', filename)

    def show_fix_hint(self):
        self.status.setText('练习里的 3D 游标已经在门轴上。在对象模式选中门板，按 F3 搜索「原点到 3D 游标」'
                            '（Origin to 3D Cursor）。保留关门姿态，保存后再检查。')

    def practice_checked(self, result, filename):
        self.practice = filename
        if result['passed']:
            self.status.setText('通过。关门位置和门形保留，三个角度都绕柜框的固定门轴打开。')
        elif not result['angles']:
            self.status.setText('关门位置或门形变了。先让门板回到和柜框对齐的初始状态，再保存检查。')
        else:
            last = result['angles'][-1]
            self.status.setText(f'打开 {last["angle"]}° 时，门板与正确轨迹的最大偏差为 {last["error"]:.3f} 单位。'
                                '检查实际旋转中心是否落在白点对应的固定门轴上。')

    def blender_process(self):
        process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        for key in environment.keys():
            if key.upper().startswith(('ZHILU_', 'ARK_', 'ANTHROPIC_', 'OPENAI_', 'DEEPSEEK_', 'PYTHON')):
                environment.remove(key)
        process.setProcessEnvironment(environment)
        process.setProgram(self.blender)
        return process

    def run_worker(self, message, callback, operation, *args):
        process = self.blender_process()
        self.process = process
        self.status.setText(message)
        self.update_controls()
        timer = QTimer(process)
        timer.setSingleShot(True)

        def finish(problem=None):
            if self.process is not process:
                return
            self.process = None
            timer.stop()
            self.update_controls()
            if problem:
                self.status.setText(problem)
            process.deleteLater()

        def read_result(code, _status):
            if self.process is not process:
                return
            lines = bytes(process.readAllStandardOutput()).decode('utf-8', errors='replace').splitlines()
            line = next((item[len(RESULT_PREFIX):] for item in reversed(lines)
                         if item.startswith(RESULT_PREFIX)), None)
            if code or line is None:
                finish('Blender 未返回检查结果。请确认程序可运行，且文件版本与它兼容。')
                return
            try:
                result = json.loads(line)
            except ValueError:
                finish('Blender 返回了无法读取的检查结果。')
                return
            finish(result.get('error'))
            if 'error' not in result:
                callback(result, *args)
                self.update_controls()

        def expire():
            finish('Blender 处理超时。可以用较小的工程重试。')
            process.kill()

        timer.timeout.connect(expire)
        process.finished.connect(read_result)
        process.errorOccurred.connect(lambda err: finish('无法启动 Blender，请重新选择程序。')
                                      if err == QProcess.ProcessError.FailedToStart else None)
        process.setArguments(worker_arguments(operation, *args))
        process.start()
        timer.start(30000)

    def closeEvent(self, event):
        process = self.process
        if process is not None:
            process.kill()
            process.waitForFinished(1000)
        super().closeEvent(event)
