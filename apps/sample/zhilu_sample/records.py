"""本机记录的写入、凭据遮盖和清除，不访问其他输出或模型配置。"""
import json
import os
import re
import threading
from pathlib import Path

LOCK = threading.RLock()
LEGACY_DIRECTORY = Path(__file__).resolve().parents[1] / 'out' / 'ai'
DIRECTORY = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / 'Zhilu' / 'records'
_RECORD = re.compile(r'ai_\d{8}_\d{6}_\d{3}(?:_\d+)?(?:_fail)?\.json\Z')
_SECRET = re.compile(r'ark-[0-9a-f]{8}-[0-9a-f-]{24,}|(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]{24,}',re.I)


def redact(value):
    if isinstance(value, str):
        return _SECRET.sub('[已隐藏凭据]', value)
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {key: '[已隐藏凭据]' if str(key).lower() in ('api_key', 'auth_token', 'authorization')
                else redact(item) for key, item in value.items()}
    return value


def write_record(directory, make_stem, payload, cancelled, *, failure=False):
    with LOCK:
        # 清除和写入共用锁；等候中的旧请求必须在取得锁后再次检查取消。
        if cancelled():
            return
        directory.mkdir(parents=True, exist_ok=True)
        suffix = '_fail.json' if failure else '.json'
        (directory / (make_stem() + suffix)).write_text(
            json.dumps(redact(payload), ensure_ascii=False, indent=2), encoding='utf-8')


def clear_records(settings, input_key, directory, *, legacy=None):
    errors = 0
    with LOCK:
        try:
            settings.remove(input_key)
            settings.sync()
            if settings.status().value != 0:
                errors += 1
        except Exception:
            errors += 1
        folders = (directory, legacy) if legacy is not None and legacy != directory else (directory,)
        for folder in folders:
            try:
                # 不跟随链接或 Windows 目录联接去清除其他位置。
                if folder.is_symlink() or (folder.exists() and
                        getattr(folder.lstat(), 'st_file_attributes', 0) & 0x400):
                    errors += 1
                elif folder.is_dir():
                    for path in folder.iterdir():
                        if _RECORD.fullmatch(path.name) and path.is_file() and not path.is_symlink():
                            try:
                                path.unlink()
                            except OSError:
                                errors += 1
            except OSError:
                errors += 1
    return errors
