"""Hosted-Windows synthetic CPython fixture; never a production runtime installer."""
from contextlib import contextmanager
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path


def copy_fixture_runtime(base, runtime):
    """Keep the host interpreter's complete top-level native DLL layout."""
    base, runtime = Path(base), Path(runtime)
    files = sorted(p for p in base.iterdir() if p.is_file() and
                   (p.name.lower() == 'python.exe' or p.suffix.lower() == '.dll'))
    if not any(p.name.lower() == 'python.exe' for p in files):
        raise FileNotFoundError('Host CPython executable missing')
    for path in files:
        shutil.copyfile(path, runtime / path.name)
    shutil.copytree(base / 'DLLs', runtime / 'DLLs')
    shutil.copytree(base / 'Lib', runtime / 'Lib',
                    ignore=shutil.ignore_patterns('site-packages', '__pycache__', 'test', 'tests'))



def _require_hosted_windows():
    if os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise RuntimeError('Synthetic fixture grants require disposable hosted Windows')


def fixture_read_execute_args(root, sid_text, system32):
    """Only a unique app SID; never Everyone, all packages, or recursive ACL edits."""
    if not re.fullmatch(r'S-1-15-2-(?:[0-9]+-){6}[0-9]+', sid_text):
        raise ValueError('Unique AppContainer SID required')
    return [str(Path(system32) / 'icacls.exe'), str(root), '/grant:r', f'*{sid_text}:(OI)(CI)RX']


def _grant_fixture_read_execute(root, sid):
    import ctypes as C
    from ctypes import wintypes as W
    adv = C.WinDLL('advapi32', use_last_error=True)
    kernel = C.WinDLL('kernel32', use_last_error=True)
    convert = adv.ConvertSidToStringSidW
    convert.argtypes = [C.c_void_p, C.POINTER(C.c_void_p)]
    convert.restype = W.BOOL
    free = kernel.LocalFree
    free.argtypes = [C.c_void_p]
    free.restype = C.c_void_p
    value = C.c_void_p()
    if not convert(sid, C.byref(value)):
        raise C.WinError(C.get_last_error())
    try:
        text = C.wstring_at(value)
        args = fixture_read_execute_args(root, text, Path(os.environ['SystemRoot']) / 'System32')
        subprocess.run(args, check=True, timeout=30, capture_output=True)
    finally:
        free(value)


@contextmanager
def staged_fixture_runtime(base, sid):
    """A normal app-owned path; grant RX before creating inheriting fixture files."""
    _require_hosted_windows()
    with tempfile.TemporaryDirectory(prefix='zvt-qwen-runtime-', dir=os.environ['LOCALAPPDATA']) as tmp:
        root = Path(tmp)
        _grant_fixture_read_execute(root, sid)
        runtime = root / 'python'
        runtime.mkdir()
        copy_fixture_runtime(base, runtime)
        yield runtime


def pe_import_names(path):
    """Read ordinary PE imports without loading executable code (not delay imports)."""
    data = Path(path).read_bytes()
    u16 = lambda at: struct.unpack_from('<H', data, at)[0]
    u32 = lambda at: struct.unpack_from('<I', data, at)[0]
    pe = u32(0x3c)
    if data[:2] != b'MZ' or data[pe:pe+4] != b'PE\0\0':
        raise ValueError('not a PE file')
    optional = pe + 24
    magic = u16(optional)
    if magic not in (0x10b, 0x20b):
        raise ValueError('unsupported PE optional header')
    directory = optional + (96 if magic == 0x10b else 112)
    if u32(directory - 4) < 2:
        return []
    table, length = struct.unpack_from('<II', data, directory + 8)
    if not table or not length:
        return []
    sections = optional + u16(pe + 20)
    ranges = [struct.unpack_from('<IIII', data, sections + i * 40 + 8)
              for i in range(u16(pe + 6))]

    def offset(rva):
        for _, va, raw_size, raw_at in ranges:
            if va <= rva < va + raw_size:
                at = raw_at + rva - va
                if at < len(data):
                    return at
        raise ValueError('invalid PE import RVA')

    names = []
    for delta in range(0, length - 19, 20):
        descriptor = struct.unpack_from('<IIIII', data, offset(table + delta))
        if not any(descriptor):
            return sorted(set(names))
        at = offset(descriptor[3])
        end = data.index(b'\0', at, min(at + 512, len(data)))
        names.append(data[at:end].decode('ascii').lower())
    raise ValueError('unterminated PE import directory')


def fixture_import_report(base, runtime, system32):
    """Report static missing-name candidates, not an actual loader trace."""
    base, runtime, system32 = map(Path, (base, runtime, system32))
    binaries = sorted(p for d in (runtime, runtime / 'DLLs') for p in d.iterdir()
                      if p.is_file() and p.suffix.lower() in ('.exe', '.dll', '.pyd'))
    available = {p.name.lower() for d in (runtime, runtime / 'DLLs', system32)
                 for p in d.iterdir() if p.is_file()}
    unresolved, parse_errors, direct = {}, {}, {}
    for path in binaries:
        name = path.relative_to(runtime).as_posix()
        try:
            imports = pe_import_names(path)
        except (OSError, ValueError, struct.error) as exc:
            parse_errors[name] = type(exc).__name__
            continue
        if path.parent == runtime:
            direct[name] = imports
        missing = [n for n in imports if n not in available and
                   not n.startswith(('api-ms-', 'ext-ms-'))]
        if missing:
            unresolved[name] = missing
    return {'host_root_dlls': sorted(p.name for p in base.glob('*.dll')),
            'staged_root_dlls': sorted(p.name for p in runtime.glob('*.dll')),
            'root_direct_imports': direct, 'static_unresolved_candidates': unresolved,
            'parse_errors': parse_errors}
