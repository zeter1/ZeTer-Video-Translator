"""Argos Translate adapter. The engine and language packages are optional."""
from __future__ import annotations

import re
import threading

from videotranslator.translation.local.sentencepiece_compat import enable_sentencepiece_unicode_paths

_configure_lock = threading.RLock()


class OfflineArgosSentencizer:
    """Bounded, model-free SBD for already segmented ASR text.

    Argos 1.11.0 declares ChunkType.NONE but rejects it when constructing
    PackageTranslation. Its default can also load an incompatible legacy
    Stanza checkpoint. Use the supported MINISBD dispatch point with this
    deterministic, local implementation, without modifying Torch security
    policy or downloading another model at inference time.
    """

    MAX_CHARS = 400

    def __init__(self, pkg):
        self.pkg = pkg

    def split_sentences(self, text: str) -> list[str]:
        chunks = []
        for part in re.split(r"(?<=[.!?…])\s+|(?<=[。！？])\s*", str(text or "").strip()):
            part = part.strip()
            while len(part) > self.MAX_CHARS:
                # Prefer a whitespace boundary; exceptionally long unbroken
                # text is split at the cap so no characters are truncated.
                spaces = list(re.finditer(r"\s+", part[:self.MAX_CHARS + 1]))
                cut = spaces[-1].start() if spaces else self.MAX_CHARS
                if cut <= 0:
                    cut = self.MAX_CHARS
                chunks.append(part[:cut].rstrip())
                part = part[cut:].lstrip()
            if part:
                chunks.append(part)
        return chunks


def _require_local_provider(settings):
    # Argos 1.11 supports online provider graphs as well as local OpenNMT.
    # Neither a global setting nor a cached graph can grant network consent.
    provider = getattr(getattr(settings, 'ModelProvider', None), 'OPENNMT', None)
    if provider is None or getattr(settings, 'model_provider', None) is not provider:
        raise RuntimeError('Argos local provider must be OPENNMT')


def _is_local_route(module, route):
    # Cached and pivot routes can wrap nonlocal providers; only known local
    # concrete classes are accepted. Bound depth AND total traversal work.
    pending = [(route, frozenset())]
    for _ in range(128):
        if not pending:
            return True
        node, seen = pending.pop()
        if node is None or id(node) in seen or len(seen) >= 32:
            return False
        seen = seen | {id(node)}
        cls = type(node)
        if cls in (getattr(module, 'PackageTranslation', None),
                   getattr(module, 'IdentityTranslation', None)):
            continue
        if cls is getattr(module, 'CachedTranslation', None):
            pending.append((getattr(node, 'underlying', None), seen))
        elif cls is getattr(module, 'CompositeTranslation', None):
            pending.extend(((getattr(node, 't1', None), seen),
                            (getattr(node, 't2', None), seen)))
        else:
            return False
    return not pending


def get_argos_translation_module():
    """Configure the pinned Argos runtime before its language graph is used."""
    with _configure_lock:
        import argostranslate.settings as settings
        _require_local_provider(settings)
        # Set the in-memory enum as well as selecting a supported mode at
        # application startup. Direct source callers may bypass the launcher.
        settings.chunk_type = settings.ChunkType.MINISBD
        import argostranslate.translate as translate_module
        if translate_module.MiniSBDSentencizer is not OfflineArgosSentencizer:
            translate_module.MiniSBDSentencizer = OfflineArgosSentencizer
            # Rebuild any graph constructed before the compatible SBD was
            # registered, including cached objects built with the old mode.
            translate_module.get_installed_languages.cache_clear()
            translate_module.installed_translates.clear()
        return translate_module


def find_argos_translation(module, source: str, target: str):
    """Return a real direct or pivot route, not merely two installed codes."""
    with _configure_lock:
        _require_local_provider(getattr(module, 'settings', None))
        languages = module.get_installed_languages()
        _require_local_provider(module.settings)
        src = next((lang for lang in languages if lang.code == source), None)
        dst = next((lang for lang in languages if lang.code == target), None)
        if src is None or dst is None:
            return None
        route = src.get_translation(dst)
        return route if _is_local_route(module, route) else None


class ArgosEngine:
    name = "argos"

    def available(self, source_lang: str | None = None, target_lang: str | None = None) -> bool:
        try:
            module = get_argos_translation_module()
            if not source_lang or not target_lang:
                return True
            source = str(source_lang).lower().split("-")[0]
            target = str(target_lang).lower().split("-")[0]
            if source == target:
                return True
            return find_argos_translation(module, source, target) is not None
        except Exception:
            return False

    def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        source = str(source_lang or "").lower().split("-")[0]
        target = str(target_lang or "").lower().split("-")[0]
        value = str(text or "")
        if source == target or not value.strip():
            return value
        enable_sentencepiece_unicode_paths()
        module = get_argos_translation_module()
        route = find_argos_translation(module, source, target)
        if route is None:
            raise RuntimeError(f"Argos: маршрут перевода {source}→{target} не установлен или недоступен")
        return route.translate(value).strip()
