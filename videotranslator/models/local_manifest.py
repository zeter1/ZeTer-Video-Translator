"""Reviewed local TTS package identities; not an installable UI catalog."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ModelFile:
    name: str
    url: str
    size_bytes: int
    sha256: str

    def __post_init__(self):
        # Manifest names are portable, relative POSIX paths, not native paths.
        # Reject Windows device aliases even on POSIX test hosts.
        for part in self.name.split('/'):
            if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', part)
                    or part.endswith('.')
                    or re.fullmatch(r'CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]',
                                    part.split('.')[0], re.IGNORECASE)):
                raise ValueError('Unsafe model filename')
        parts = urlsplit(self.url)
        if parts.scheme != 'https' or not parts.hostname or parts.username is not None or parts.password is not None or parts.port not in (None, 443) or parts.fragment:
            raise ValueError('Invalid model source URL')
        if type(self.size_bytes) is not int or self.size_bytes <= 0 or not re.fullmatch(r'[a-f0-9]{64}', self.sha256):
            raise ValueError('Invalid model file identity')


@dataclass(frozen=True)
class LocalModelManifest:
    engine: str
    version: str
    license_id: str
    license_url: str
    provenance: str
    files: tuple[ModelFile, ...]


SILERO = LocalModelManifest(
    engine='silero', version='v5_6_ru', license_id='CC-BY-NC-SA-4.0',
    license_url='https://github.com/snakers4/silero-models/blob/master/LICENSE',
    provenance='GitHub Actions run 52127808360, job 161187346645; official HTTPS, ZIP magic, observed digest (not vendor-signed)',
    files=(ModelFile('v5_6_ru.pt', 'https://models.silero.ai/models/tts/ru/v5_6_ru.pt',
                     147664410, '04cc9b1d08ce38bcaa9d02c488d80d3e6806d17f7eaa7c95982f36a3cbf50b2e'),),
)


def get_local_manifest(engine: str, version: str) -> LocalModelManifest:
    if (engine, version) == (SILERO.engine, SILERO.version):
        return SILERO
    raise KeyError((engine, version))


def verify_model_file(path: Path, record: ModelFile, cancelled=lambda: False) -> bool:
    """Check staged bytes; caller must also verify the exact private copy before executing."""
    path = Path(path)
    try:
        if cancelled() or path.is_symlink() or not path.is_file() or path.stat().st_size != record.size_bytes:
            return False
        size = 0
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if cancelled() or size > record.size_bytes:
                    return False
                digest.update(chunk)
        return not cancelled() and size == record.size_bytes and digest.hexdigest() == record.sha256
    except OSError:
        return False
