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


def _qwen_manifest(engine, repo, revision, rows):
    prefix = f"https://huggingface.co/{repo}/resolve/{revision}/"
    return LocalModelManifest(engine, revision, "Apache-2.0",
        "https://www.apache.org/licenses/LICENSE-2.0",
        "Official pinned files verified in GitHub Actions run 52210714524; runtime readiness separate",
        tuple(ModelFile(name, prefix + name, size, sha) for name, size, sha in rows))


QWEN_MANIFESTS = (
    _qwen_manifest('qwen_custom', 'Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice',
        '85e237c12c027371202489a0ec509ded67b5e4b5', (
        ('config.json', 4908, '81aca2b6fac304944d8acf345272d8a9a727d5fc2e2e66b222ab4729340c7455'),
        ('generation_config.json', 245, 'f1b90b4513f3b34c62851049e2492d7b4c5940daf1276f89c82b8ef04127f3aa'),
        ('merges.txt', 1671839, '599bab54075088774b1733fde865d5bd747cbcc7a547c5bc12610e874e26f5e3'),
        ('model.safetensors', 1811626576, 'bc3c7e785eb961179c25450d1acff03f839e0002f2f3a5aeb67b5735c0fa2adb'),
        ('preprocessor_config.json', 127, 'efdde1022ea9d76928bf7a9cd53139138f5ba2e466e837f08f6105ab1af1c119'),
        ('speech_tokenizer/config.json', 2336, 'ee65bb901c876664ab8707c487157aa1a6ee57c65969b28fb5ec9dc211e68167'),
        ('speech_tokenizer/configuration.json', 76, '6bc26d64eb5024b4d1dab5a52371958b429256d6c9d59787f1f5294a54e0cebd'),
        ('speech_tokenizer/model.safetensors', 682293092, '836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258'),
        ('speech_tokenizer/preprocessor_config.json', 234, 'fcb3805e597e786d4067706e602f6688524640f8d3396790e2e09b5942fcbdfb'),
        ('tokenizer_config.json', 7344, 'dc3c31c3bdaedd5016382bb3cbe07323026775ad51f5a4fb564505992ae4a670'),
        ('vocab.json', 2776833, 'ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910'),
    )),
    _qwen_manifest('qwen_base', 'Qwen/Qwen3-TTS-12Hz-0.6B-Base',
        '5d83992436eae1d760afd27aff78a71d676296fc', (
        ('config.json', 4494, '2e714c787c8edb98b05432685cddb634add2de4d4e645f653d68251ef72ba011'),
        ('generation_config.json', 245, 'f1b90b4513f3b34c62851049e2492d7b4c5940daf1276f89c82b8ef04127f3aa'),
        ('merges.txt', 1671839, '599bab54075088774b1733fde865d5bd747cbcc7a547c5bc12610e874e26f5e3'),
        ('model.safetensors', 1829344272, '180b3b10eb1c9f1b4db7806d5475bae3071c0243c299d49926bab1da3b6946f6'),
        ('preprocessor_config.json', 127, 'efdde1022ea9d76928bf7a9cd53139138f5ba2e466e837f08f6105ab1af1c119'),
        ('speech_tokenizer/config.json', 2336, 'ee65bb901c876664ab8707c487157aa1a6ee57c65969b28fb5ec9dc211e68167'),
        ('speech_tokenizer/configuration.json', 76, '6bc26d64eb5024b4d1dab5a52371958b429256d6c9d59787f1f5294a54e0cebd'),
        ('speech_tokenizer/model.safetensors', 682293092, '836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258'),
        ('speech_tokenizer/preprocessor_config.json', 234, 'fcb3805e597e786d4067706e602f6688524640f8d3396790e2e09b5942fcbdfb'),
        ('tokenizer_config.json', 7344, 'dc3c31c3bdaedd5016382bb3cbe07323026775ad51f5a4fb564505992ae4a670'),
        ('vocab.json', 2776833, 'ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910'),
    )),
)


def get_local_manifest(engine: str, version: str) -> LocalModelManifest:
    for manifest in (SILERO, *QWEN_MANIFESTS):
        if (engine, version) == (manifest.engine, manifest.version):
            return manifest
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
