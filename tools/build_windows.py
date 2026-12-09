"""从隔离依赖环境生成 Windows x64 免安装包及对应源码。"""

import argparse
from hashlib import file_digest
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory

if __package__:
    from .release_source import SOURCE_NAME, export_source
else:
    from release_source import SOURCE_NAME, export_source


BINARY_NAME = 'Zhilu-Windows-x64.zip'
SOURCE_DOCS = ('LICENSE', 'README.md', 'SECURITY.md', 'THIRD_PARTY_NOTICES.md',
               'docs/RELEASE-v0.1.0.md', 'licenses/PyOpenGL-3.1.10.txt',
               'tools/generate_release_icon.py', 'tools/generate_release_voice.py')


def build_environment(python):
    # 只传 Windows 和 Python 启动所需信息，避免带入本机模型配置及第三方 DLL 路径。
    keys = {'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP',
            'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'PROGRAMDATA', 'PROCESSOR_ARCHITECTURE'}
    env = {key: value for key, value in os.environ.items() if key.upper() in keys}
    env['PYTHONUTF8'] = '1'
    windows = Path(os.environ.get('SystemRoot', 'C:/Windows'))
    env['PATH'] = os.pathsep.join([str(python.parent), sys.base_prefix, str(windows/'System32'), str(windows)])
    return env


def build_bundle(python, root, output, env):
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='work-', dir=output.resolve()) as work, \
            (output/'build.log').open('w', encoding='utf-8') as log:
        command = [str(python), '-m', 'PyInstaller', '--noconfirm',
                   '--distpath', str(output/'dist'), '--workpath', work, str(root/'tools/windows.spec')]
        return subprocess.run(command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)


def release_revision(root, version, publishable):
    if (root / '.git').exists():
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
        dirty = bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=root, text=True).strip())
        if not publishable:
            return revision, dirty
        tags = subprocess.check_output(['git', 'tag', '--points-at', 'HEAD'], cwd=root, text=True).splitlines()
        if not dirty and f'v{version}' in tags:
            return revision, False
    elif not publishable:
        return None, None
    raise SystemExit(f'发行构建需要干净的 Git 工作区，且 HEAD 带有 v{version} 标签。')


def write_notices(bundle, source, site_packages):
    for name in SOURCE_DOCS:
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    licenses = bundle / 'THIRDPARTY-LICENSES'
    licenses.mkdir()
    shutil.copyfile(Path(sys.base_prefix) / 'LICENSE.txt', licenses / 'Python-LICENSE.txt')

    inventory = {}
    for package in sorted(distributions(path=[str(site_packages)]), key=lambda item: item.metadata['Name'].lower()):
        name = package.metadata['Name']
        if name.lower() == 'pip':
            continue
        present = []
        for file in package.files or ():
            # 兼容 wheel 的标准 licenses 目录和早期平铺的许可证文件。
            if not any(part.upper() == 'LICENSES' for part in file.parts) and not file.name.upper().startswith(
                    ('LICENSE', 'COPYING', 'NOTICE', 'COPYRIGHT')):
                continue
            src = Path(package.locate_file(file))
            if src.is_file():
                relative = file.as_posix()
                if relative.startswith('../'):
                    continue
                path = licenses / name / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, path)
                present.append(path.relative_to(bundle).as_posix())
        if not present and name.lower() == 'pyopengl':
            # 这个 wheel 未携带许可文本，使用同版本源码包中的原件。
            name_on_disk = f'PyOpenGL-{package.version}.txt'
            path = licenses / name_on_disk
            shutil.copyfile(source / 'licenses' / name_on_disk, path)
            present.append(path.relative_to(bundle).as_posix())
        inventory[name] = {
            'version': package.version, 'license_files': present,
            'license': package.metadata.get('License-Expression') or package.metadata.get('License'),
        }
    (licenses / 'python-packages.json').write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def checksum(path):
    with path.open('rb') as handle:
        return file_digest(handle, 'sha256').hexdigest()


def check_runtime(executable, report, env):
    try:
        result = subprocess.run([str(executable), '--check-runtime', str(report)],
                                cwd=executable.parent, env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=45)
    except subprocess.TimeoutExpired:
        raise SystemExit('独立包运行时检查超时。') from None
    if result.returncode or not report.is_file() or json.loads(report.read_text(encoding='utf-8'))['status'] != 'ok':
        raise SystemExit(f'独立包运行时检查未通过：{report}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', action='store_true', help='从带版本标签的干净工作区构建正式发布文件')
    parser.add_argument('--output', type=Path, help='发行文件与构建日志的输出目录')
    args = parser.parse_args(argv)
    if (sysconfig.get_platform() != 'win-amd64' or sys.version_info[:2] != (3, 14)
            or sysconfig.get_config_var('Py_GIL_DISABLED')):
        raise SystemExit('请使用 Windows x64 常规版 Python 3.14 构建。')
    if args.release and sys.version_info[:3] != (3, 14, 11):
        raise SystemExit('正式发行使用 Python 3.14.11，与 GitHub Actions 一致。')

    root = Path(__file__).resolve().parents[1]
    version = (root / 'VERSION').read_text(encoding='utf-8').strip()
    revision, dirty = release_revision(root, version, args.release)
    output = (args.output or root / 'apps/sample/out/releases' /
              (f'v{version}' if args.release else f'v{version}-candidate')).resolve()
    output.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix='build-', dir=output) as scratch_dir:
        scratch = Path(scratch_dir)
        source_archive = scratch / SOURCE_NAME
        export_source(root, source_archive, revision=revision if args.release else None)
        # 二进制以这份待交付源码为唯一输入，包括当前候选版本的未提交修改。
        source = scratch / 'source'
        shutil.unpack_archive(str(source_archive), str(source))
        venv = scratch / 'venv'
        python = venv / 'Scripts/python.exe'
        env = build_environment(python)
        env['PYINSTALLER_CONFIG_DIR'] = str(output / 'pyinstaller-cache')
        subprocess.run([sys.executable, '-m', 'venv', str(venv)], env=env, check=True)
        subprocess.run([str(python), '-m', 'pip', '--isolated', 'install', '--disable-pip-version-check',
                        '--index-url', 'https://pypi.org/simple', '--cache-dir', str(output / 'pip-cache'),
                        '--require-hashes', '--only-binary=:all:', '-r', str(source / 'requirements-windows.lock')],
                       cwd=source, env=env, check=True)
        if args.release:
            subprocess.run([str(python), '-m', 'unittest', 'discover',
                            '-s', 'apps/sample/verify', '-p', 'test_*.py'],
                           cwd=source, env={**env, 'QT_QPA_PLATFORM': 'offscreen'}, check=True)
        build = scratch / 'build'
        result = build_bundle(python, source, build, env)
        shutil.copyfile(build / 'build.log', output / 'build.log')
        if result.returncode:
            raise SystemExit(f'构建失败，详情见 {output / "build.log"}')
        bundle = build / 'dist/指路'
        report = scratch / 'frozen-runtime.json'
        check_runtime(bundle / '指路.exe', report, env)
        shutil.copyfile(report, output / report.name)
        write_notices(bundle, source, venv / 'Lib/site-packages')
        (bundle / 'build-info.json').write_text(json.dumps({
            'version': version, 'git_commit': revision, 'working_tree_dirty': dirty,
            'candidate': not args.release, 'python': sys.version.split()[0],
            'source_archive': SOURCE_NAME, 'source_sha256': checksum(source_archive),
        }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

        binary = Path(shutil.make_archive(str(scratch / 'Zhilu-Windows-x64'), 'zip',
                                         root_dir=bundle.parent, base_dir=bundle.name))
        hashes = scratch / 'SHA256SUMS.txt'
        hashes.write_text(''.join(f'{checksum(path)}  {path.name}\n' for path in (binary, source_archive)),
                          encoding='ascii')
        for artifact in (binary, source_archive, hashes):
            artifact.replace(output / artifact.name)
    print(output / BINARY_NAME)


if __name__ == '__main__':
    main()
