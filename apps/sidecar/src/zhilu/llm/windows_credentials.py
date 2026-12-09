"""将指路的当前模型配置保存在 Windows 当前用户的凭据管理器。"""

import ctypes as C
import sys
from ctypes import wintypes as W

TARGET = 'Zhilu/ModelService/v1'
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168
MAX_BLOB_SIZE = 2560


class Credential(C.Structure):
    _fields_ = [
        ('Flags', W.DWORD), ('Type', W.DWORD), ('TargetName', W.LPWSTR),
        ('Comment', W.LPWSTR), ('LastWritten', W.FILETIME),
        ('CredentialBlobSize', W.DWORD), ('CredentialBlob', C.POINTER(C.c_ubyte)),
        ('Persist', W.DWORD), ('AttributeCount', W.DWORD), ('Attributes', C.c_void_p),
        ('TargetAlias', W.LPWSTR), ('UserName', W.LPWSTR),
    ]


def _api(name, result, *arguments):
    call = getattr(C.WinDLL('Advapi32', use_last_error=True), name)
    call.restype = result
    call.argtypes = arguments
    return call


def read():
    if sys.platform != 'win32':
        return None
    pointer = C.POINTER(Credential)()
    call = _api('CredReadW', W.BOOL, W.LPCWSTR, W.DWORD, W.DWORD, C.POINTER(type(pointer)))
    if not call(TARGET, CRED_TYPE_GENERIC, 0, C.byref(pointer)):
        error = C.get_last_error()
        if error == ERROR_NOT_FOUND:
            return None
        raise C.WinError(error)
    try:
        return C.string_at(pointer.contents.CredentialBlob, pointer.contents.CredentialBlobSize)
    finally:
        _api('CredFree', None, C.c_void_p)(pointer)


def write(data):
    if sys.platform != 'win32':
        raise OSError('需要 Windows 凭据管理器')
    if len(data) > MAX_BLOB_SIZE:
        raise ValueError('模型配置超过凭据管理器容量')
    buffer = (C.c_ubyte * len(data)).from_buffer_copy(data)
    entry = Credential(Type=CRED_TYPE_GENERIC, TargetName=TARGET, CredentialBlobSize=len(data),
                       CredentialBlob=buffer, Persist=CRED_PERSIST_LOCAL_MACHINE, UserName='Zhilu')
    if not _api('CredWriteW', W.BOOL, C.POINTER(Credential), W.DWORD)(C.byref(entry), 0):
        raise C.WinError(C.get_last_error())


def delete():
    if not _api('CredDeleteW', W.BOOL, W.LPCWSTR, W.DWORD, W.DWORD)(TARGET, CRED_TYPE_GENERIC, 0):
        error = C.get_last_error()
        if error != ERROR_NOT_FOUND:
            raise C.WinError(error)
