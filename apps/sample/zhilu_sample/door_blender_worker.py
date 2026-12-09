"""由 Blender 自带的 Python 执行。只写用户选择的新练习文件。"""
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy
from mathutils import Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from door_exercise import PROBE_ANGLES, RESULT_PREFIX, SAMPLE, pivot, top_outline


DOOR_MARK = 'zhilu_practice_door'
FRAME_MARK = 'zhilu_practice_frame'
REFERENCE = '指路柜门参考'
MAX_VERTICES = 50000


def open_project(filename):
    if 'FINISHED' not in bpy.ops.wm.open_mainfile(filepath=filename, load_ui=False, use_scripts=False):
        raise ValueError('Blender 未能打开这个文件。')


def mesh_geometry(obj):
    if (obj.type != 'MESH' or obj.modifiers or obj.data.shape_keys or obj.constraints
            or not 4 <= len(obj.data.vertices) <= MAX_VERTICES or not obj.data.polygons
            or min(obj.scale) <= 0):
        return None
    vertices = [Vector((v.co.x * obj.scale.x, v.co.y * obj.scale.y, v.co.z * obj.scale.z))
                for v in obj.data.vertices]
    low = Vector(tuple(min(v[i] for v in vertices) for i in range(3)))
    high = Vector(tuple(max(v[i] for v in vertices) for i in range(3)))
    width, depth, height = high - low
    if (not all(math.isfinite(v) for v in (*low, *high)) or min(width, height) < 0.001
            or depth > min(width, height) * 0.35):
        return None
    center = (low + high) / 2
    return ([tuple(v - center) for v in vertices], [tuple(face.vertices) for face in obj.data.polygons],
            {'width': width, 'depth': depth, 'height': height})


def inspect(filename):
    open_project(filename)
    meshes = []
    for obj in bpy.context.scene.objects:
        geometry = mesh_geometry(obj)
        if geometry:
            meshes.append({'name': obj.name, 'outline': top_outline(geometry[0]), **geometry[2]})
    return {'meshes': sorted(meshes, key=lambda item: item['name'].casefold())}


def sample_mesh():
    x, y, z = (SAMPLE[key] / 2 for key in ('width', 'depth', 'height'))
    vertices = [(-x, -y, -z), (x, -y, -z), (x, y, -z), (-x, y, -z),
                (-x, -y, z), (x, -y, z), (x, y, z), (-x, y, z)]
    faces = [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return vertices, faces, SAMPLE


def frame_geometry(size, side):
    half_width, half_height = size['width'] / 2, size['height'] / 2
    x = pivot(side, size['width'])
    vertices = [(-half_width, 0, -half_height), (half_width, 0, -half_height),
                (half_width, 0, half_height), (-half_width, 0, half_height),
                (x, 0, -half_height * 1.15), (x, 0, half_height * 1.15)]
    return vertices, [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5)]


def frame_object(size, side):
    vertices, edges = frame_geometry(size, side)
    mesh = bpy.data.meshes.new('柜框与固定门轴')
    mesh.from_pydata(vertices, edges, [])
    frame = bpy.data.objects.new('柜框与固定门轴', mesh)
    bpy.context.collection.objects.link(frame)
    frame[FRAME_MARK] = True
    frame.show_in_front = True
    frame.hide_select = True


def create(source, name, side, destination):
    target = Path(destination)
    if side not in ('left', 'right') or target.suffix.lower() != '.blend' or os.path.lexists(target):
        raise ValueError('请选择一个尚不存在的 .blend 文件作为练习副本。')
    if source:
        open_project(source)
        obj = bpy.context.scene.objects.get(name)
        geometry = mesh_geometry(obj) if obj is not None else None
        if geometry is None:
            raise ValueError('这个对象已经不可用，或不符合简单门板的条件。请重新选文件和对象。')
    else:
        geometry = sample_mesh()
    vertices, faces, size = geometry
    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = bpy.data.meshes.new('练习门板')
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    door = bpy.data.objects.new('练习门板', mesh)
    bpy.context.collection.objects.link(door)
    door[DOOR_MARK] = True
    frame_object(size, side)
    bpy.context.view_layer.objects.active = door
    door.select_set(True)
    bpy.context.scene.cursor.location = (pivot(side, size['width']), 0, 0)
    data = bpy.data.texts.new(REFERENCE)
    data.use_fake_user = True
    data.write(json.dumps({'side': side, 'size': size, 'vertices': vertices, 'faces': faces}, allow_nan=False))

    # 先完整写出，再以拒绝覆盖的方式交付到用户选择的位置。
    with TemporaryDirectory(prefix='zhilu-door-', dir=target.parent) as folder:
        draft = Path(folder) / 'practice.blend'
        if 'FINISHED' not in bpy.ops.wm.save_as_mainfile(filepath=str(draft)):
            raise ValueError('Blender 未能保存练习副本。')
        if os.name == 'nt':
            draft.rename(target)
        else:
            os.link(draft, target)
    return {'size': size, 'outline': top_outline(vertices)}


def world_vertices(obj):
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    return [evaluated.matrix_world @ vertex.co for vertex in evaluated.data.vertices]


def largest_distance(actual, expected):
    if len(actual) != len(expected):
        raise ValueError('门板的顶点数量变了。请保留练习里的门板几何。')
    distances = [(a - b).length for a, b in zip(actual, expected)]
    if not all(math.isfinite(distance) for distance in distances):
        raise ValueError('门板坐标无法检查。')
    return max(distances)


def rotate_about(point, angle):
    return (Matrix.Translation(point) @ Matrix.Rotation(math.radians(angle), 4, 'Z')
            @ Matrix.Translation(-point))


def check(filename):
    open_project(filename)
    reference = bpy.data.texts.get(REFERENCE)
    doors = [obj for obj in bpy.context.scene.objects if obj.get(DOOR_MARK) and obj.type == 'MESH']
    frames = [obj for obj in bpy.context.scene.objects if obj.get(FRAME_MARK) and obj.type == 'MESH']
    if reference is None or len(doors) != 1:
        raise ValueError('请选择指路生成的练习副本，并保留其中的一扇练习门板。')
    if len(frames) != 1:
        raise ValueError('请保留练习里的柜框和固定门轴。')
    data = json.loads(reference.as_string())
    door = doors[0]
    controller = door.parent or door
    if door.parent and (controller.type != 'EMPTY' or controller.parent):
        raise ValueError('此练习支持门板自身旋转，或由一个父级空物体控制旋转。')
    expected = [Vector(v) for v in data['vertices']]
    width = data['size']['width']
    tolerance = max(0.00001, width * 0.001)
    expected_frame, edges = frame_geometry(data['size'], data['side'])
    expected_frame = [Vector(v) for v in expected_frame]
    frame = frames[0]
    if ({frozenset(edge.vertices) for edge in frame.data.edges} != {frozenset(edge) for edge in edges}
            or len(frame.data.vertices) != len(expected_frame)
            or largest_distance(world_vertices(frame), expected_frame) > tolerance):
        raise ValueError('柜框或固定门轴已改变。请恢复柜框，只调整门板的旋转方式。')
    evaluated_door = door.evaluated_get(bpy.context.evaluated_depsgraph_get())
    if [list(face.vertices) for face in evaluated_door.data.polygons] != data['faces']:
        raise ValueError('门板的面已变更。请保留门板几何，只调整它的旋转方式。')
    closed_error = largest_distance(world_vertices(door), expected)
    if closed_error > tolerance:
        return {'passed': False, 'closed_error': closed_error, 'angles': []}
    hinge = Vector((pivot(data['side'], width), 0.0, 0.0))
    start_transform = controller.matrix_world.copy()
    origin = start_transform.translation.copy()
    results = []
    for angle in PROBE_ANGLES:
        rotation = -angle if data['side'] == 'right' else angle
        controller.matrix_world = rotate_about(origin, rotation) @ start_transform
        bpy.context.view_layer.update()
        if largest_distance(world_vertices(frame), expected_frame) > tolerance:
            raise ValueError('开门时柜框或固定门轴也动了。请让柜框保持原位。')
        target_motion = rotate_about(hinge, rotation)
        error = largest_distance(world_vertices(door), [target_motion @ v for v in expected])
        results.append({'angle': angle, 'error': error})
    return {'passed': all(item['error'] <= tolerance for item in results),
            'closed_error': closed_error, 'angles': results, 'tolerance': tolerance}


if __name__ == '__main__':
    args = sys.argv[sys.argv.index('--') + 1:]
    try:
        result = {'inspect': inspect, 'create': create, 'check': check}[args[0]](*args[1:])
        print(RESULT_PREFIX + json.dumps(result, ensure_ascii=True, allow_nan=False), flush=True)
    except (ValueError, RuntimeError, OSError) as exc:
        print(RESULT_PREFIX + json.dumps({'error': str(exc)}, ensure_ascii=True), flush=True)
