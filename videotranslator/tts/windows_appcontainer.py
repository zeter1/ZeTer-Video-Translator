"""Capability-free AppContainer primitives for a Windows Job Object launch.

Opt-in only until the actual Qwen runtime/model access is proven. No firewall
or existing profile modifications. The caller must stop its job before exiting
its newly owned profile, and must arrange access to its own staged files.
"""
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
from uuid import uuid4


class SecurityCapabilities(C.Structure):
    _fields_ = [('AppContainerSid', C.c_void_p), ('Capabilities', C.c_void_p),
                ('CapabilityCount', W.DWORD), ('Reserved', W.DWORD)]


class _SidAndAttributes(C.Structure):
    _fields_ = [('Sid', C.c_void_p), ('Attributes', W.DWORD)]


def _bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, list(args)
    return fn


def _dll(name):
    if os.name != 'nt':
        raise OSError('Windows AppContainer unavailable')
    return C.WinDLL(name, use_last_error=True)


def _check(ok):
    if not ok:
        raise C.WinError(C.get_last_error())


def _hresult(code):
    if code != 0:
        raise OSError(f'AppContainer HRESULT 0x{code & 0xffffffff:08x}')


def require_no_loopback_exemption(sid):
    """Read system policy only, rejecting a matching exemption or query failure."""
    adv = _dll('advapi32')
    kernel = _dll('kernel32')
    equal = _bind(adv, 'EqualSid', W.BOOL, C.c_void_p, C.c_void_p)
    heap = _bind(kernel, 'GetProcessHeap', W.HANDLE)()
    free = _bind(kernel, 'HeapFree', W.BOOL, W.HANDLE, W.DWORD, C.c_void_p)
    config = _bind(_dll('FirewallAPI'), 'NetworkIsolationGetAppContainerConfig', W.DWORD,
                   C.POINTER(W.DWORD), C.POINTER(C.POINTER(_SidAndAttributes)))
    count, entries = W.DWORD(), C.POINTER(_SidAndAttributes)()
    status = config(C.byref(count), C.byref(entries))
    if status:
        raise OSError(f'AppContainer loopback policy query failed: {status}')
    try:
        if count.value and not entries:
            raise OSError('Invalid AppContainer loopback policy')
        if any(equal(sid, entries[i].Sid) for i in range(count.value)):
            raise OSError('AppContainer loopback exemption present')
    finally:
        if entries:
            for i in range(count.value):
                free(heap, 0, entries[i].Sid)
            free(heap, 0, C.cast(entries, C.c_void_p))


def verify_process_token(process, sid):
    """Require the exact AppContainer SID and zero capabilities before execution."""
    adv, kernel = _dll('advapi32'), _dll('kernel32')
    open_token = _bind(adv, 'OpenProcessToken', W.BOOL, W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
    get = _bind(adv, 'GetTokenInformation', W.BOOL, W.HANDLE, C.c_int, C.c_void_p,
                W.DWORD, C.POINTER(W.DWORD))
    equal = _bind(adv, 'EqualSid', W.BOOL, C.c_void_p, C.c_void_p)
    close = _bind(kernel, 'CloseHandle', W.BOOL, W.HANDLE)
    token = W.HANDLE()
    _check(open_token(process, 0x0008, C.byref(token)))  # TOKEN_QUERY
    try:
        def info(kind):
            size = W.DWORD()
            get(token, kind, None, 0, C.byref(size))
            if not size.value:
                raise OSError('Missing AppContainer token information')
            buffer = C.create_string_buffer(size.value)
            _check(get(token, kind, buffer, size.value, C.byref(size)))
            return buffer
        if W.DWORD.from_buffer_copy(info(29)).value != 1:  # TokenIsAppContainer
            raise OSError('Worker is not an AppContainer')
        actual = info(31)  # TokenAppContainerSid
        actual_sid = C.c_void_p.from_buffer_copy(actual).value
        if not actual_sid or not equal(actual_sid, sid):
            raise OSError('Unexpected AppContainer SID')
        if W.DWORD.from_buffer_copy(info(30)).value != 0:  # TokenCapabilities
            raise OSError('Unexpected AppContainer capabilities')
    finally:
        close(token)


@contextmanager
def private_profile():
    """Create and delete only a fresh, random, capability-free profile."""
    userenv, adv, kernel = _dll('userenv'), _dll('advapi32'), _dll('kernel32')
    create = _bind(userenv, 'CreateAppContainerProfile', C.c_long, W.LPCWSTR,
                   W.LPCWSTR, W.LPCWSTR, C.c_void_p, W.DWORD, C.POINTER(C.c_void_p))
    delete = _bind(userenv, 'DeleteAppContainerProfile', C.c_long, W.LPCWSTR)
    folder = _bind(userenv, 'GetAppContainerFolderPath', C.c_long, W.LPCWSTR, C.POINTER(C.c_void_p))
    convert = _bind(adv, 'ConvertSidToStringSidW', W.BOOL, C.c_void_p, C.POINTER(C.c_void_p))
    free_sid = _bind(adv, 'FreeSid', C.c_void_p, C.c_void_p)
    local_free = _bind(kernel, 'LocalFree', C.c_void_p, C.c_void_p)
    task_free = _bind(_dll('ole32'), 'CoTaskMemFree', None, C.c_void_p)
    name = 'ZeTer.Qwen.' + uuid4().hex
    sid, sid_string, path_string = C.c_void_p(), C.c_void_p(), C.c_void_p()
    # Never adopt an existing profile or delete one that was not created here.
    _hresult(create(name, name, 'Private offline worker', None, 0, C.byref(sid)))
    try:
        if not sid.value:
            raise OSError('Missing AppContainer SID')
        require_no_loopback_exemption(sid)
        _check(convert(sid, C.byref(sid_string)))
        _hresult(folder(C.wstring_at(sid_string), C.byref(path_string)))
        if not path_string.value:
            raise OSError('Missing AppContainer folder')
        yield sid, Path(C.wstring_at(path_string))
    finally:
        if path_string.value:
            task_free(path_string)
        if sid_string.value:
            local_free(sid_string)
        if sid.value:
            free_sid(sid)
        _hresult(delete(name))
