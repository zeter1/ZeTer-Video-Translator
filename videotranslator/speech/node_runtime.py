"""Find an installed Node.js or maintain a private, versioned Windows x64 runtime."""
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request

from videotranslator.core.cancel import CancelledError
from videotranslator.core.process_flags import no_console_creationflags


@dataclass(frozen=True)
class Release:
    version: tuple
    size: int
    sha: str

    @property
    def label(self):
        return ".".join(map(str, self.version))

    @property
    def url(self):
        return f"https://nodejs.org/dist/v{self.label}/win-x64/node.exe"


PIN = Release((24, 24, 0), 91081032, "48d1892809ac34d21aed7b21b3fbf6d6a4273b34a6637215e02f2d8fcefcb38e")


def folder():
    from .local_asr import tiny_dir
    return tiny_dir().parent/"nodejs"


def system_paths():
    # Ignore the current directory, network shares and private runtimes of other apps.
    paths = [Path(os.environ.get("ProgramFiles", "C:/Program Files"))/"nodejs"]
    if os.environ.get("LOCALAPPDATA"):
        paths.append(Path(os.environ["LOCALAPPDATA"])/"Programs"/"nodejs")
    paths.extend(Path(p.strip('"')) for p in os.get_exec_path() if p)
    for p in dict.fromkeys(paths):
        if (p.is_absolute() and not p.drive.startswith("\\") and p != Path.cwd()
                and "windowsapps" not in str(p).lower() and ".cache" not in p.parts):
            yield p/"node.exe"


def version(path):
    # Read PE metadata without executing candidates, even when discovered via PATH.
    if os.name != "nt":
        return ()
    dll = ctypes.windll.version
    n = dll.GetFileVersionInfoSizeW(str(path), None)
    if not 0 < n <= 1024*1024:
        return ()
    buf = ctypes.create_string_buffer(n)
    ptr = ctypes.POINTER(ctypes.c_uint32)()
    size = ctypes.c_uint()
    if (dll.GetFileVersionInfoW(str(path), 0, n, buf)
            and dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(size))
            and size.value >= 16 and ptr[0] == 0xFEEF04BD):
        return ptr[2] >> 16, ptr[2] & 65535, ptr[3] >> 16
    return ()


def find():
    choices = []
    for path in [*system_paths(), *folder().glob("node-v24.*.exe")]:
        if not path.is_file() or path.is_symlink():
            continue
        v = version(path)
        if v >= (22, 0, 0):
            choices.append((v, path))
    return max(choices, key=lambda x:x[0], default=None)


def check_signature(path):
    # Constant PowerShell script. Never interpolate a path or remote text into code.
    shell = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {k:v for k,v in os.environ.items() if k.upper() in ("SYSTEMROOT","WINDIR","TEMP","TMP")}
    env["ZETER_NODE_CANDIDATE"] = str(path)
    script = ("$ErrorActionPreference='Stop';"
              "$s=Get-AuthenticodeSignature -LiteralPath $env:ZETER_NODE_CANDIDATE;"
              "if($s.Status -ne 'Valid' -or $s.SignerCertificate.GetNameInfo('SimpleName',$false) "
              "-ne 'OpenJS Foundation'){exit 1}")
    try:
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
            env=env, cwd=shell.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=20, creationflags=no_console_creationflags())
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Windows не успела проверить подпись Node.js.") from exc
    if result.returncode:
        raise ValueError("Windows не подтвердила подпись OpenJS Foundation. Проверьте Node.js.")


def executable():
    current = find()
    if not current:
        raise ValueError("Установите Node.js на вкладке «Модели».")
    _, path = current
    check_signature(path)
    return path


def parse(text):
    versions = re.findall(r"^[0-9a-f]{64}  node-v(24\.\d{1,4}\.\d{1,4})-win-x64\.zip$", text, re.M)
    hashes = re.findall(r"^([0-9a-f]{64})  win-x64/node\.exe$", text, re.M)
    if len(versions) != 1 or len(hashes) != 1:
        raise ValueError("Не удалось определить версию Node.js для Windows x64.")
    v = tuple(map(int, versions[0].split(".")))
    if v < PIN.version or (v == PIN.version and hashes[0] != PIN.sha):
        raise ValueError("Неожиданная версия или контрольная сумма Node.js.")
    return v, hashes[0]


def latest():
    url = "https://nodejs.org/dist/latest-v24.x/SHASUMS256.txt"
    with urllib.request.urlopen(url, timeout=10) as response:
        raw = response.read(65537)
        if len(raw) > 65536 or response.geturl() != url:
            raise ValueError("Неожиданный ответ nodejs.org.")
    v, sha = parse(raw.decode("ascii").replace("\r\n","\n"))
    if v == PIN.version:
        return PIN
    url = Release(v, 0, sha).url
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=10) as response:
        n = int(response.headers.get("Content-Length", "0"))
        if response.geturl() != url or not 1_000_000 < n <= 160_000_000:
            raise ValueError("Не удалось проверить размер Node.js.")
    return Release(v, n, sha)


def install(release, stop, progress):
    from .local_asr import download
    current = find()
    if current and current[0] >= release.version:
        executable()
        return
    root = folder()
    root.mkdir(exist_ok=True, parents=True)
    if root.is_symlink() or root.is_junction():
        raise ValueError("Для Node.js нужна обычная папка.")
    dest = root/f"node-v{release.label}.exe"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        candidate = Path(tmp)/"node.exe"
        download(candidate, release.url, release.size, release.sha, stop, progress)
        check_signature(candidate)
        if version(candidate) != release.version:
            raise ValueError("Версия Node.js не совпадает с заявленной.")
        if stop.is_set():
            raise CancelledError()
        # A new filename for each version, no overwriting any previous runtime.
        if os.name == "nt":
            os.rename(candidate, dest)
        else:
            os.link(candidate, dest)
