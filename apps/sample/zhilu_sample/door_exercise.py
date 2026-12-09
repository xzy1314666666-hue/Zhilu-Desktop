"""柜门对照实验使用的几何和 Blender 进程协议。"""
import math
import os
from pathlib import Path
import shutil
import sys


SIDES = {'left': '左侧门轴', 'center': '门板中心', 'right': '右侧门轴'}
RESULT_PREFIX = 'ZHILU_DOOR:'
PROBE_ANGLES = (15, 45, 90)
SAMPLE = {'width': 1.0, 'depth': 0.06, 'height': 1.55}


def pivot(side, width):
    return {'left': -width / 2, 'center': 0.0, 'right': width / 2}[side]


def top_outline(vertices):
    """提取 XY 投影的凸轮廓，供试转预览使用。"""
    points = sorted({(pt[0], pt[1]) for pt in vertices})

    def half(items):
        boundary = []
        for point in items:
            while len(boundary) >= 2:
                a, b = boundary[-2:]
                turn = (b[0] - a[0]) * (point[1] - a[1]) - (b[1] - a[1]) * (point[0] - a[0])
                if turn > 0:
                    break
                boundary.pop()
            boundary.append(point)
        return boundary[:-1]

    return half(points) + half(reversed(points))


def door_outline(width, depth, side, degrees, outline=None):
    """旋转局部 XY 轮廓。关闭时三种旋转中心得到同一个轮廓。"""
    axis = pivot(side, width)
    angle = math.radians(degrees)
    cos_angle, sin_angle = math.cos(angle), math.sin(angle)
    corners = outline or ((-width / 2, -depth / 2), (width / 2, -depth / 2),
                          (width / 2, depth / 2), (-width / 2, depth / 2))
    return tuple((axis + cos_angle * (x - axis) - sin_angle * y,
                  sin_angle * (x - axis) + cos_angle * y) for x, y in corners)


def hinge_drift(width, side, target, degrees):
    return 2 * abs(pivot(side, width) - pivot(target, width)) * abs(math.sin(math.radians(degrees) / 2))


def find_blender():
    for candidate in (os.environ.get('ZHILU_BLENDER_EXE'), shutil.which('blender')):
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())
    package_locations = [
        (Path(__file__).resolve().parents[1] / 'out' / 'blender-door-runtime', 'blender-*/blender.exe'),
        (Path(sys.executable).parent, 'blender/blender.exe'),
    ]
    for variable in ('ProgramFiles', 'ProgramFiles(x86)'):
        if location := os.environ.get(variable):
            package_locations.append((Path(location) / 'Blender Foundation', 'Blender */blender.exe'))
    for folder, pattern in package_locations:
        for candidate in sorted(folder.glob(pattern), reverse=True):
            if candidate.is_file():
                return str(candidate)
    return None


def worker_arguments(operation, *values):
    worker = Path(__file__).with_name('door_blender_worker.py')
    return ['--background', '--factory-startup', '--disable-autoexec',
            '--python-exit-code', '1', '--python', str(worker), '--', operation, *map(str, values)]
