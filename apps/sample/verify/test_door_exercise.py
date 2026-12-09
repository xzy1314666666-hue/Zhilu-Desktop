"""检验相同初始外观、真实旋转轨迹及两种有效修法。"""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from zhilu_sample.door_exercise import RESULT_PREFIX, door_outline, find_blender, top_outline, worker_arguments
from zhilu_sample.door_lab import DoorLab


class DoorPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_closed_frames_match_and_open_frames_diverge(self):
        lab = DoorLab()
        self.addCleanup(lab.close)
        lab.show()
        self.app.processEvents()
        self.assertEqual(lab.a.grab().toImage(), lab.b.grab().toImage())
        lab.slider.setValue(90)
        self.assertNotEqual(lab.a.grab().toImage(), lab.b.grab().toImage())
        self.assertIn('0.707', lab.readout.text())
        lab.a_axis.setCurrentIndex(lab.a_axis.findData('left'))
        self.assertEqual(lab.a.grab().toImage(), lab.b.grab().toImage())
        self.assertIn('都沿固定门轴打开', lab.readout.text())
        lab.side.setCurrentIndex(1)
        self.assertEqual(lab.slider.value(), 0)
        self.assertEqual(lab.b.moving, 'right')

    def test_worker_process_returns_arguments_and_reenables_controls(self):
        lab = DoorLab()
        self.addCleanup(lab.close)
        lab.blender = sys.executable
        received = []
        path = '路径有空格 的练习.blend'
        # 仿真 Blender 只覆盖进程及输入输出，不当作 Blender 几何验证。
        program = ('import json,os,sys\n'
                   f'print({RESULT_PREFIX!r} + json.dumps({{"args": sys.argv[1:],'
                   ' "has_key": "ZHILU_API_KEY" in os.environ}))')
        with patch('zhilu_sample.door_lab.worker_arguments', return_value=['-c', program, '', path]), \
                patch.dict(os.environ, {'ZHILU_API_KEY': 'fixture-key'}):
            lab.run_worker('正在读取…', lambda result, *_: received.append(result), 'inspect', path)
        self.assertFalse(lab.import_button.isEnabled())
        for _ in range(100):
            if received:
                break
            QTest.qWait(20)
        self.assertEqual(received, [{'args': ['', path], 'has_key': False}])
        self.assertTrue(lab.import_button.isEnabled())

    def test_imported_outline_uses_the_mesh_projection(self):
        outline = top_outline([(-0.5, 0, 0), (0.5, 0, 1), (0, 0.1, 0), (0, 0.05, 1)])
        self.assertEqual(len(outline), 3)
        self.assertEqual(list(door_outline(1, 0.1, 'left', 0, outline)), outline)
        self.assertNotEqual(door_outline(1, 0.1, 'center', 90, outline),
                            door_outline(1, 0.1, 'left', 90, outline))


@unittest.skipUnless(find_blender(), '找不到 Blender 程序')
class BlenderDoorTests(unittest.TestCase):
    def run_blender(self, arguments):
        result = subprocess.run([find_blender(), *arguments], capture_output=True, timeout=35,
                                encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def worker(self, operation, *values):
        output = self.run_blender(worker_arguments(operation, *values))
        for line in output.splitlines():
            if line.startswith(RESULT_PREFIX):
                return json.loads(line[len(RESULT_PREFIX):])
        self.fail(output)

    def test_wrong_center_correct_origin_parent_and_changed_shape(self):
        with TemporaryDirectory(prefix='zhilu-door-test-') as folder:
            root = Path(folder)
            source = root / '原始练习.blend'
            imported = root / '自有门板练习.blend'
            self.assertIn('size', self.worker('create', '', '', 'left', source))
            before = source.read_bytes()
            self.assertIn('error', self.worker('create', '', '', 'left', source))
            meshes = self.worker('inspect', source)['meshes']
            self.assertEqual(len(meshes), 1)
            self.assertIn('size', self.worker('create', source, meshes[0]['name'], 'right', imported))
            self.assertEqual(source.read_bytes(), before)
            bad = self.worker('check', imported)
            self.assertFalse(bad['passed'])
            self.assertAlmostEqual(bad['angles'][-1]['error'], 2 ** -0.5, places=5)

            script = root / 'solutions.py'
            script.write_text('''
from pathlib import Path
import bmesh
import bpy

workspace = Path(bpy.data.filepath).parent
door = next(o for o in bpy.context.scene.objects if o.get('zhilu_practice_door'))
bpy.ops.object.origin_set(type='ORIGIN_CURSOR')
bpy.ops.wm.save_as_mainfile(filepath=str(workspace / 'origin.blend'), copy=True)
door.scale.x *= 0.8
bpy.ops.wm.save_as_mainfile(filepath=str(workspace / 'scaled.blend'), copy=True)
door.scale.x /= 0.8
frame = next(o for o in bpy.context.scene.objects if o.get('zhilu_practice_frame'))
frame.location.x += 0.25
bpy.ops.wm.save_as_mainfile(filepath=str(workspace / 'frame.blend'), copy=True)
frame.location.x -= 0.25
mesh = bmesh.new()
mesh.from_mesh(door.data)
bmesh.ops.delete(mesh, geom=list(mesh.faces), context='FACES_ONLY')
mesh.to_mesh(door.data)
mesh.free()
bpy.ops.wm.save_as_mainfile(filepath=str(workspace / 'faceless.blend'), copy=True)

bpy.ops.wm.open_mainfile(filepath=str(workspace / '原始练习.blend'), use_scripts=False)
door = next(o for o in bpy.context.scene.objects if o.get('zhilu_practice_door'))
anchor = bpy.data.objects.new('Anchor', None)
bpy.context.collection.objects.link(anchor)
anchor.location = bpy.context.scene.cursor.location
bpy.context.view_layer.update()
closed = door.matrix_world.copy()
door.parent = anchor
door.matrix_world = closed
bpy.ops.wm.save_as_mainfile(filepath=str(workspace / 'parent.blend'))
''', encoding='utf-8')
            self.run_blender(['--background', '--factory-startup', '--disable-autoexec', str(imported),
                              '--python-exit-code', '1', '--python', str(script)])
            for filename in ('origin.blend', 'parent.blend'):
                result = self.worker('check', root / filename)
                self.assertTrue(result['passed'], result)
                self.assertEqual([item['angle'] for item in result['angles']], [15, 45, 90])
            scaled = self.worker('check', root / 'scaled.blend')
            self.assertFalse(scaled['passed'])
            self.assertGreater(scaled['closed_error'], 0.05)
            self.assertIn('固定门轴已改变', self.worker('check', root / 'frame.blend')['error'])
            self.assertIn('门板的面已变更', self.worker('check', root / 'faceless.blend')['error'])
