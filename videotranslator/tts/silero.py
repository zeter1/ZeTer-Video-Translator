"""CPU synthesis with the pinned, shared Russian Silero package."""
import hashlib
import io
from pathlib import Path
import re
import textwrap
import threading
import wave

from videotranslator.models.catalog import SILERO_ID, SILERO_SPEAKERS, get_model
from .pronunciation import _unit

_lock = threading.Lock()
_RATE = 48000
_SMALL = "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split()
_TENS = "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split()
_HUNDREDS = "сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот".split()
_SCALES = (None, ("тысяча", "тысячи", "тысяч"), ("миллион", "миллиона", "миллионов"),
           ("миллиард", "миллиарда", "миллиардов"))
_LETTERS = "эй би си ди и эф джи эйч ай джей кей эл эм эн оу пи кью ар эс ти ю ви дабл-ю икс уай зэт".split()


def _number(match):
    digits = match[0]
    if digits.startswith("0") or len(digits) > 12:
        return " ".join(_SMALL[int(c)] for c in digits)
    n = int(digits)
    words = []
    for group in range(3, -1, -1):
        value = n // (1000 ** group) % 1000
        if not value:
            continue
        if value >= 100:
            words.append(_HUNDREDS[value // 100 - 1])
        rest = value % 100
        if rest >= 20:
            words.append(_TENS[rest // 10 - 2])
            rest %= 10
        if rest:
            words.append(("одна", "две")[rest - 1] if group == 1 and rest <= 2 else _SMALL[rest])
        if group:
            words.append(_unit(value, _SCALES[group]))
    return " ".join(words)


def _chunks(text):
    # The model strips digits and Latin text. Keep them audible even without a dictionary.
    text = re.sub(r"\d+", lambda m: " " + _number(m) + " ", text.replace("*", " "))
    text = re.sub("[a-zA-Z]+", lambda m: " " + " ".join(_LETTERS[ord(c)-97] for c in m[0].lower()) + " ", text)
    text = re.sub(r"\s+([,.!?])", r"\1", " ".join(text.split()))
    return [s for s in textwrap.wrap(text, width=320, break_on_hyphens=False)
            if re.search("[а-яёА-ЯЁ]", s)]


def _load(path, torch):
    # PackageImporter executes code. Never reopen the path after validating the bytes.
    item = get_model(SILERO_ID)
    with Path(path).open("rb") as stream:
        data = stream.read(item["bytes"] + 1)
    if len(data) != item["bytes"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise ValueError("Повреждён пакет Silero. Переустановите его в разделе «Модели».")
    return torch.package.PackageImporter(io.BytesIO(data)).load_pickle(
        "tts_models", "model", map_location="cpu")


class SileroVoice:
    def __init__(self):
        self._model = None

    def synthesize(self, text, model, output, voice_id):
        speaker = voice_id.removeprefix("silero-").removesuffix("-ru")
        if speaker not in SILERO_SPEAKERS or voice_id != f"silero-{speaker}-ru":
            raise ValueError("Неизвестный голос Silero")
        chunks = _chunks(text)
        if not chunks:
            raise ValueError("Нет текста для озвучки")
        import torch
        with _lock, torch.no_grad():
            # The upstream package changes both settings during initialization.
            threads = torch.get_num_threads()
            profiling = torch._C._jit_set_profiling_mode(False)
            try:
                torch.set_num_threads(1)
                if self._model is None:
                    self._model = _load(model, torch)
                with wave.open(str(output), "wb") as wav:
                    wav.setparams((1, 2, _RATE, 0, "NONE", ""))
                    for chunk in chunks:
                        audio = self._model.apply_tts(text=chunk, speaker=speaker, sample_rate=_RATE)
                        if not audio.numel() or not torch.isfinite(audio).all() or audio.abs().max() < 1e-5:
                            raise RuntimeError("Silero вернул пустой или повреждённый звук")
                        pcm = (audio.clamp(-1, 1) * 32767).round().to(torch.int16)
                        wav.writeframes(pcm.numpy().tobytes())
            finally:
                torch._C._jit_set_profiling_mode(profiling)
                torch.set_num_threads(threads)
        return str(output)
