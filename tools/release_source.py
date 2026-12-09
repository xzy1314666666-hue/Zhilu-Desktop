"""按允许名单导出公开源码，不复制开发机配置与 Git 历史。"""

from pathlib import Path
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


PUBLIC_ROOT_FILES = (
    '.gitignore', '.github/workflows/windows-release.yml', 'VERSION', 'README.md', 'LICENSE',
    'SECURITY.md', 'THIRD_PARTY_NOTICES.md', 'requirements-windows.in',
    'requirements-windows.lock', 'docs/RELEASE-v0.1.0.md', 'licenses/PyOpenGL-3.1.10.txt', 'apps/sample/run.py',
    'tools/build_windows.py', 'tools/release_source.py', 'tools/generate_release_icon.py',
    'tools/generate_release_voice.py', 'tools/windows.spec',
    'apps/sample/zhilu_sample/assets/zhilu.ico',
    'apps/sample/zhilu_sample/assets/model-service-check.wav',
)
PUBLIC_PYTHON_DIRS = ('apps/sample/zhilu_sample', 'apps/sample/verify', 'apps/sidecar/src/zhilu')
SOURCE_NAME = 'Zhilu-Windows-x64-source.zip'


def _python_path(name):
    parts = name.split('/')
    return (name.endswith('.py') and not any(part.startswith(('.', 'out')) or part == '__pycache__'
                                            for part in parts)
            and any(name.startswith(directory + '/') for directory in PUBLIC_PYTHON_DIRS))


def _git_files(root, *arguments):
    listing = subprocess.check_output(['git', *arguments, '-z'], cwd=root)
    return listing.decode('utf-8').rstrip('\0').split('\0')


def public_files(root):
    if (root / '.git').exists():
        names = _git_files(root, 'ls-files', '--cached', '--others', '--exclude-standard')
        approved = set(PUBLIC_ROOT_FILES) | {name for name in names if _python_path(name)}
    else:
        names = ((path.relative_to(root)).as_posix() for directory in PUBLIC_PYTHON_DIRS
                 for path in (root / directory).rglob('*.py'))
        approved = set(PUBLIC_ROOT_FILES) | {name for name in names if _python_path(name)}
    for name in sorted(approved):
        path = root / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f'公开源码缺少文件或包含链接：{path.relative_to(root)}')
        yield path


def export_source(root, archive, *, revision=None):
    root = root.resolve()
    if revision:
        records = _git_files(root, 'ls-tree', '-r', revision)
        approved = []
        for record in records:
            header, name = record.split('\t', 1)
            if name not in PUBLIC_ROOT_FILES and not _python_path(name):
                continue
            if header.split()[0] not in ('100644', '100755'):
                raise ValueError(f'不能公开链接或子模块：{name}')
            approved.append(name)
        if not set(PUBLIC_ROOT_FILES).issubset(approved):
            raise ValueError('标签提交不包含全部发行源文件。')
        # 发布包从标签的 Git 对象生成，工作区的未跟踪或忽略文件不参与构建。
        subprocess.run(['git', 'archive', '--format=zip', '-o', str(archive), revision, '--', *approved],
                       cwd=root, check=True)
        with ZipFile(archive) as bundle:
            if {entry.filename for entry in bundle.infolist() if not entry.is_dir()} != set(approved):
                raise ValueError('Git 归档与发行源文件清单不一致。')
        return
    with ZipFile(archive, 'w') as bundle:
        for path in public_files(root):
            filename = path.relative_to(root).as_posix()
            # 固定时间戳，源码内容相同就得到相同的归档。
            entry = ZipInfo(filename, (2026, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            bundle.writestr(entry, path.read_bytes())
