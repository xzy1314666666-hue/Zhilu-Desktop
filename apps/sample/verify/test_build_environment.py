"""构建环境不得携带模型配置或外部工具的动态库搜索路径。"""
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from zipfile import ZipFile
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
from tools.build_windows import build_bundle, build_environment
from tools import release_source


class BuildEnvironmentTest(unittest.TestCase):
    def test_build_strips_model_values_and_foreign_dll_paths(self):
        original={'ZHILU_API_KEY':'fake-product-key','ARK_API_KEY':'fake-ark-key',
                  'ANTHROPIC_AUTH_TOKEN':'fake-token','PATH':'C:/foreign/poppler/bin',
                  'SystemRoot':'C:/Windows'}
        with patch.dict(os.environ,original,clear=True):
            env=build_environment(Path('E:/build/.venv/Scripts/python.exe'))
            self.assertNotIn('ZHILU_API_KEY',env)
            self.assertNotIn('ARK_API_KEY',env)
            self.assertNotIn('ANTHROPIC_AUTH_TOKEN',env)
            self.assertNotIn('foreign',env['PATH'])
            self.assertIn('System32',env['PATH'])
            self.assertEqual(os.environ['ZHILU_API_KEY'],'fake-product-key')

    def test_each_bundle_build_uses_a_new_work_directory(self):
        with TemporaryDirectory() as directory, patch('tools.build_windows.subprocess.run') as run:
            root = Path(directory)
            output = root / 'out'
            used = []

            def build(command, **kwargs):
                work = Path(command[command.index('--workpath') + 1])
                self.assertEqual(work.parent, output.resolve())
                self.assertTrue(work.is_dir())
                used.append(work)

            run.side_effect = build
            build_bundle(sys.executable, root, output, {})
            build_bundle(sys.executable, root, output, {})
            self.assertNotEqual(used[0], used[1])
            self.assertTrue(all(not path.exists() for path in used))

    def test_source_archive_excludes_ignored_development_modules(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for name in ('VERSION', 'src/product.py', 'src/local_secret.py', 'src/out/diagnostic.py'):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture', encoding='utf-8')
            (root / '.git').mkdir()
            archive = root / 'source.zip'
            with patch.object(release_source, 'PUBLIC_ROOT_FILES', ('VERSION',)), \
                    patch.object(release_source, 'PUBLIC_PYTHON_DIRS', ('src',)), \
                    patch.object(release_source, '_git_files',
                                 return_value=['VERSION', 'src/product.py', 'src/out/diagnostic.py']):
                release_source.export_source(root, archive)
            with ZipFile(archive) as exported:
                self.assertEqual(exported.namelist(), ['VERSION', 'src/product.py'])


if __name__=='__main__':unittest.main()
