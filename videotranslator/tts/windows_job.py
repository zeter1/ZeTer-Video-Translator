"""Atomic Win32 Job Object launch for the private Qwen worker.

Default launch is process-tree only. Optional AppContainer support requires native
validation; no filesystem sandbox is claimed. The kernel assigns the job
at CreateProcessW, before child code can execute. No uncontained fallback.
"""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import os
import subprocess
import threading
import time


class _BasicLimit(C.Structure):
    _fields_ = [('PerProcessUserTimeLimit', C.c_int64), ('PerJobUserTimeLimit', C.c_int64),
                ('LimitFlags', W.DWORD), ('MinimumWorkingSetSize', C.c_size_t),
                ('MaximumWorkingSetSize', C.c_size_t), ('ActiveProcessLimit', W.DWORD),
                ('Affinity', C.c_size_t), ('PriorityClass', W.DWORD), ('SchedulingClass', W.DWORD)]


class _IoCounters(C.Structure):
    _fields_ = [(name, C.c_uint64) for name in ('ReadOperationCount', 'WriteOperationCount',
        'OtherOperationCount', 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]


class _ExtendedLimit(C.Structure):
    _fields_ = [('BasicLimitInformation', _BasicLimit), ('IoInfo', _IoCounters),
                ('ProcessMemoryLimit', C.c_size_t), ('JobMemoryLimit', C.c_size_t),
                ('PeakProcessMemoryUsed', C.c_size_t), ('PeakJobMemoryUsed', C.c_size_t)]


class _Accounting(C.Structure):
    _fields_ = [(name, C.c_int64) for name in ('TotalUserTime', 'TotalKernelTime',
        'ThisPeriodTotalUserTime', 'ThisPeriodTotalKernelTime')] + [(name, W.DWORD) for name in
        ('TotalPageFaultCount', 'TotalProcesses', 'ActiveProcesses', 'TotalTerminatedProcesses')]


class _Startup(C.Structure):
    _fields_ = [('cb', W.DWORD), ('lpReserved', W.LPWSTR), ('lpDesktop', W.LPWSTR),
                ('lpTitle', W.LPWSTR)] + [(name, W.DWORD) for name in
        ('dwX', 'dwY', 'dwXSize', 'dwYSize', 'dwXCountChars', 'dwYCountChars',
         'dwFillAttribute', 'dwFlags')] + [('wShowWindow', W.WORD), ('cbReserved2', W.WORD),
        ('lpReserved2', C.c_void_p), ('hStdInput', W.HANDLE), ('hStdOutput', W.HANDLE),
        ('hStdError', W.HANDLE)]


class _StartupEx(C.Structure):
    _fields_ = [('StartupInfo', _Startup), ('lpAttributeList', C.c_void_p)]


class _ProcessInfo(C.Structure):
    _fields_ = [('hProcess', W.HANDLE), ('hThread', W.HANDLE), ('dwProcessId', W.DWORD),
                ('dwThreadId', W.DWORD)]


def _api():
    if os.name != 'nt':
        raise OSError('Windows Job Objects unavailable')
    k = C.WinDLL('kernel32', use_last_error=True)
    H, D, B, P, S = W.HANDLE, W.DWORD, W.BOOL, C.c_void_p, C.c_size_t
    signatures = {
        'CreateJobObjectW': (H, [P, W.LPCWSTR]),
        'SetInformationJobObject': (B, [H, C.c_int, P, D]),
        'QueryInformationJobObject': (B, [H, C.c_int, P, D, P]),
        'TerminateJobObject': (B, [H, W.UINT]),
        'CloseHandle': (B, [H]),
        'GetCurrentProcess': (H, []),
        'DuplicateHandle': (B, [H, H, H, C.POINTER(H), D, B, D]),
        'InitializeProcThreadAttributeList': (B, [P, D, D, C.POINTER(S)]),
        'UpdateProcThreadAttribute': (B, [P, D, S, P, S, P, P]),
        'DeleteProcThreadAttributeList': (None, [P]),
        'CreateProcessW': (B, [W.LPCWSTR, W.LPWSTR, P, P, B, D, P, W.LPCWSTR,
                               C.POINTER(_StartupEx), C.POINTER(_ProcessInfo)]),
        'WaitForSingleObject': (D, [H, D]),
        'GetExitCodeProcess': (B, [H, C.POINTER(D)]),
        'ResumeThread': (D, [H]),
    }
    for name, (restype, argtypes) in signatures.items():
        fn = getattr(k, name)
        fn.restype, fn.argtypes = restype, argtypes
    return k


def _check(ok):
    if not ok:
        raise C.WinError(C.get_last_error())


class _JobProcess:
    def __init__(self, api, job, process, pid):
        self._api, self._job, self._process = api, job, process
        self.pid, self.returncode, self.tree_stopped = pid, None, False
        self._lock = threading.RLock()

    def poll(self):
        with self._lock:
            return self._poll()

    def _poll(self):
        if self.returncode is not None:
            return self.returncode
        state = self._api.WaitForSingleObject(self._process, 0)
        if state == 258:  # WAIT_TIMEOUT
            return None
        if state != 0:
            raise C.WinError(C.get_last_error())
        code = W.DWORD()
        _check(self._api.GetExitCodeProcess(self._process, C.byref(code)))
        self.returncode = code.value
        return self.returncode

    def _active(self):
        info = _Accounting()
        _check(self._api.QueryInformationJobObject(self._job, 1, C.byref(info), C.sizeof(info), None))
        return info.ActiveProcesses

    def finish(self):
        """Stop all job members and verify zero active processes before returning."""
        with self._lock:
            self._finish()

    def _finish(self):
        if self._job is None:
            if not self.tree_stopped:
                raise OSError('Job closure was not verified')
            return
        k = self._api
        try:
            if self._active():
                _check(k.TerminateJobObject(self._job, 1))
            deadline = time.monotonic() + 10
            while self._active():
                if time.monotonic() >= deadline:
                    raise OSError('Windows job did not stop')
                time.sleep(0.02)
            if k.WaitForSingleObject(self._process, 1000) != 0 or self._poll() is None:
                raise OSError('Windows job root did not stop')
            self.tree_stopped = True
        finally:
            # Kill-on-close is also the fail-safe if querying/termination fails.
            k.CloseHandle(self._job)
            k.CloseHandle(self._process)
            self._job = self._process = None


def start_job_process(command, *, cwd, stdin, env, appcontainer_sid=None):
    """Start with explicit stdio handles and an atomic no-breakaway job list."""
    if not command or not os.path.isabs(command[0]):
        raise ValueError('absolute trusted runtime command required')
    if appcontainer_sid is not None:
        from videotranslator.tts.windows_appcontainer import (
            SecurityCapabilities, require_no_loopback_exemption, verify_process_token)
        if not appcontainer_sid:
            raise ValueError('AppContainer SID required')
        require_no_loopback_exemption(appcontainer_sid)
        capabilities = SecurityCapabilities(appcontainer_sid, None, 0, 0)
    k = _api()
    import msvcrt
    job = k.CreateJobObjectW(None, None)  # unnamed, non-inheritable
    _check(job)
    duplicates = []
    attributes = None
    info = _ProcessInfo()
    success = False
    try:
        limit = _ExtendedLimit()
        limit.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE only
        _check(k.SetInformationJobObject(job, 9, C.byref(limit), C.sizeof(limit)))
        own = k.GetCurrentProcess()
        with open(os.devnull, 'wb') as null:
            for fd in (stdin.fileno(), null.fileno()):
                handle = W.HANDLE()
                _check(k.DuplicateHandle(own, msvcrt.get_osfhandle(fd), own, C.byref(handle), 0, True, 2))
                duplicates.append(handle.value)
            size = C.c_size_t()
            count = 3 if appcontainer_sid is not None else 2
            k.InitializeProcThreadAttributeList(None, count, 0, C.byref(size))
            if not size.value:
                raise C.WinError(C.get_last_error())
            buffer = C.create_string_buffer(size.value)
            _check(k.InitializeProcThreadAttributeList(buffer, count, 0, C.byref(size)))
            attributes = buffer
            handles = (W.HANDLE * 2)(*duplicates)
            jobs = (W.HANDLE * 1)(job)
            _check(k.UpdateProcThreadAttribute(attributes, 0, 0x20002, handles, C.sizeof(handles), None, None))
            _check(k.UpdateProcThreadAttribute(attributes, 0, 0x2000D, jobs, C.sizeof(jobs), None, None))
            if appcontainer_sid is not None:
                _check(k.UpdateProcThreadAttribute(attributes, 0, 0x20009, C.byref(capabilities),
                                                   C.sizeof(capabilities), None, None))
            startup = _StartupEx()
            startup.StartupInfo.cb = C.sizeof(startup)
            startup.StartupInfo.dwFlags = 0x100  # STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = duplicates[0]
            startup.StartupInfo.hStdOutput = startup.StartupInfo.hStdError = duplicates[1]
            startup.lpAttributeList = C.cast(attributes, C.c_void_p)
            cmdline = C.create_unicode_buffer(subprocess.list2cmdline(command))
            environment = C.create_unicode_buffer('\0'.join(f'{key}={value}' for key, value in
                sorted(env.items(), key=lambda pair: pair[0].upper())) + '\0\0')
            # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
            flags = 0x08080400 | (4 if appcontainer_sid is not None else 0)
            _check(k.CreateProcessW(command[0], cmdline, None, None, True, flags,
                                    environment, str(cwd), C.byref(startup), C.byref(info)))
            if appcontainer_sid is not None:
                verify_process_token(info.hProcess, appcontainer_sid)
                if k.ResumeThread(info.hThread) != 1:
                    raise OSError('AppContainer worker did not resume from one suspension')
            result = _JobProcess(k, job, info.hProcess, info.dwProcessId)
            success = True
            return result
    finally:
        if attributes is not None:
            k.DeleteProcThreadAttributeList(attributes)
        for handle in duplicates:
            k.CloseHandle(handle)
        if info.hThread:
            k.CloseHandle(info.hThread)
        if not success:
            k.CloseHandle(job)
            if info.hProcess:
                k.CloseHandle(info.hProcess)
