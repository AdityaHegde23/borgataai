"""Parakeet and Kokoro, imported only when a real Audience opens the mic.

Parakeet TDT 0.6B v3 runs on the Neural Engine (silicon-asr) so it does not
share the GPU with Qwen. Kokoro-82M is the mouth. A temp wav exists only for
the file-based runner and is deleted before this function returns; the ledger
never sees a path.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import structlog

from borgata import observe
from borgata.audience.ear.hearing import Mouth, PipelineHearing
from borgata.config import Settings

log = structlog.get_logger(__name__)
_runner: Any = None


class SpeechUnavailable(RuntimeError):
    """The ear's libraries are not installed. `uv sync --extra audience`."""


PARAKEET = "mlx-community/parakeet-tdt-0.6b-v3"


def require_speech() -> None:
    """Import both libraries. Does not download weights."""
    missing = [
        name for name in ("silicon_asr", "kokoro_mlx") if importlib.util.find_spec(name) is None
    ]
    if missing:
        raise SpeechUnavailable(
            "Jimmy's ear needs the audience extra (missing "
            + ", ".join(missing)
            + "). Install with: uv sync --extra audience"
        )


def open_speech(
    settings: Settings, ear: str = "parakeet", mouth: str = "kokoro"
) -> tuple[PipelineHearing, Mouth]:
    """A hearing pipeline and a mouth. Raises SpeechUnavailable if either library is missing."""
    require_speech()
    log.info("ear_speech_open", voice=settings.audience.voice, rate=settings.audience.sample_rate)
    observe.record(
        "ear.speech",
        0,
        **{"borgata.role": "ear", "borgata.ear.voice": settings.audience.voice},
    )
    cfg = settings.audience
    block = max(1, int(cfg.sample_rate * cfg.block_ms / 1000))
    reader = _mic(cfg.sample_rate, block)
    transcribe, backend = transcriber(settings, ear)
    hearing = PipelineHearing(
        reader,
        transcribe,
        name=cfg.name,
        sample_rate=cfg.sample_rate,
        threshold=cfg.rms_threshold,
        silence_blocks=max(1, cfg.silence_ms // cfg.block_ms),
        idle_blocks=max(1, cfg.idle_ms // cfg.block_ms),
        max_blocks=max(1, int(cfg.max_utterance_s * 1000 / cfg.block_ms)),
        min_speech_blocks=max(1, cfg.min_speech_ms // cfg.block_ms),
        backend=backend,
        wake_quiet_blocks=max(1, cfg.wake_quiet_ms // cfg.block_ms),
        wake_max_blocks=max(1, cfg.wake_max_ms // cfg.block_ms),
    )
    return hearing, make_mouth(settings, mouth)


def transcriber(settings: Settings, ear: str) -> tuple[Callable[[bytes, int], str], str]:
    """The chosen ear, or Parakeet when LFM cannot load. The label says which one ran."""
    if ear == "lfm":
        from borgata.audience.ear import lfm

        try:
            lfm.require()
            lfm.warm(settings.audience.lfm_model, settings.audience.lfm_voice)
        except lfm.LfmUnavailable as exc:
            log.warning("ear_lfm_unavailable", error=str(exc))
        else:
            model_id = settings.audience.lfm_model
            return (lambda pcm, rate: lfm.transcribe(pcm, rate, model_id)), "lfm"
    return _transcribe, "parakeet"


def make_mouth(settings: Settings, mouth: str) -> Mouth:
    if mouth == "lfm":
        from borgata.audience.ear import lfm

        try:
            lfm.require()
            lfm.warm(settings.audience.lfm_model, settings.audience.lfm_voice)
        except lfm.LfmUnavailable as exc:
            log.warning("mouth_lfm_unavailable", error=str(exc))
        else:
            return LfmMouth(settings)
    return KokoroMouth(settings.audience.voice)


class KokoroMouth:
    backend = "kokoro"

    def __init__(self, voice: str) -> None:
        self.voice = voice
        self._tts: object | None = None

    def speak(self, text: str) -> None:
        try:
            self._kokoro(text)
        except Exception as exc:
            log.warning("ear_kokoro_unavailable", error=type(exc).__name__)
            voice = choose_voice(_voice_listing())
            log.info("ear_mouth", backend="say", voice=voice)
            subprocess.run(["say", "-v", voice, "-r", "200", text], check=True)

    def _kokoro(self, text: str) -> None:
        _use_espeak_english()
        if self._tts is None:
            from kokoro_mlx import KokoroTTS  # pyright: ignore[reportMissingImports]

            self._tts = KokoroTTS.from_pretrained()
            log.info("ear_mouth", backend="kokoro", voice=self.voice)
        tts = self._tts
        tts.speak(text, voice=self.voice, speed=1.2, stream=True)  # type: ignore[attr-defined]

    def cue(self, kind: str = "listen") -> None:
        """A short tone. `listen` when the mic opens for the question, `done` when it closes."""
        _chime(kind)


class LfmMouth:
    """LFM3's own voice. Kokoro speaks the line if LFM fails."""

    backend = "lfm"

    def __init__(self, settings: Settings) -> None:
        self._model = settings.audience.lfm_model
        self._voice = settings.audience.lfm_voice
        self._backup = KokoroMouth(settings.audience.voice)

    def speak(self, text: str) -> None:
        from borgata.audience.ear import lfm

        try:
            lfm.speak(text, self._model, self._voice)
        except Exception as exc:
            log.warning("mouth_lfm_failed", error=type(exc).__name__)
            self._backup.speak(text)

    def cue(self, kind: str = "listen") -> None:
        _chime(kind)


_espeak_ready = False


def _use_espeak_english() -> None:
    """Phonemes from espeak, then Kokoro's voice.

    misaki's English lexicon loads spaCy, and spaCy's tokenizer cannot load
    on this Python. espeak is the same fallback Kokoro already uses for words
    the lexicon does not know. The voice is still Kokoro-82M.
    """
    global _espeak_ready
    if _espeak_ready:
        return
    from kokoro_mlx.phonemize import (  # pyright: ignore[reportMissingImports]
        Phonemizer,
        normalize_language,
    )
    from misaki.espeak import EspeakFallback  # pyright: ignore[reportMissingImports]

    class _English:
        def __init__(self, british: bool) -> None:
            self._fallback = EspeakFallback(british=british)

        def __call__(self, text: str) -> tuple[str, None]:
            token = type("_Tok", (), {"text": text})()
            phonemes, _rating = self._fallback(token)
            return _tidy_phonemes(str(phonemes or "")), None

    @staticmethod
    def build(language: str) -> object:
        lang = normalize_language(language)
        if lang in ("en-us", "en-gb"):
            return _English(british=lang == "en-gb")
        from misaki import espeak  # pyright: ignore[reportMissingImports]

        return espeak.EspeakG2P(language=lang)

    Phonemizer._build_g2p = build  # type: ignore[method-assign]
    _espeak_ready = True


def _tidy_phonemes(phonemes: str) -> str:
    """espeak sometimes writes the same r twice. Kokoro then says it twice."""
    return phonemes.replace("ɹɹ", "ɹ")


# Neural male voices on this Mac. The default `say` voice is a compact female one.
_MALE = (
    "Reed (English (US))",
    "Rocko (English (US))",
    "Eddy (English (US))",
    "Daniel",
)
_VOICE_LINE = re.compile(r"^(.*?)\s+[a-z]{2}_[A-Z]{2}\s+#", re.MULTILINE)


def choose_voice(listing: str) -> str:
    """The first natural male voice in `say -v '?'` output, else Daniel."""
    found = {match.group(1).strip() for match in _VOICE_LINE.finditer(listing)}
    for name in _MALE:
        if name in found:
            return name
    return "Daniel"


def _voice_listing() -> str:
    out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, check=False)
    return out.stdout


def _chime(kind: str) -> None:
    """Two rising notes to open the mic, one falling note when the question ends."""
    import numpy as np  # pyright: ignore[reportMissingImports]
    import sounddevice as sd  # pyright: ignore[reportMissingImports]

    rate = 22050

    def tone(freq: float, ms: int, amp: float) -> Any:
        count = int(rate * ms / 1000)
        t = np.arange(count) / rate
        env = np.linspace(1.0, 0.0, count)
        return (amp * env * np.sin(2 * np.pi * freq * t)).astype(np.float32)

    gap = np.zeros(int(rate * 0.045), dtype=np.float32)
    if kind == "done":
        audio = tone(740, 70, 0.12)
    else:
        audio = np.concatenate([tone(880, 80, 0.16), gap, tone(1320, 130, 0.16)])
    sd.play(audio, rate)
    sd.wait()


def _mic(sample_rate: int, block: int) -> Callable[[], bytes | None]:
    import sounddevice as sd  # pyright: ignore[reportMissingImports]

    stream = sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", blocksize=block)
    stream.start()

    def read() -> bytes | None:
        data, _overflowed = stream.read(block)
        return data.tobytes() if hasattr(data, "tobytes") else bytes(data)

    return read


def _transcribe(pcm: bytes, sample_rate: int) -> str:
    text = _parakeet(pcm, sample_rate)
    if text.strip():
        return text
    return _whisper_fallback(pcm, sample_rate)


class _MlxEar:
    """Parakeet on MLX, from the PCM we already have. No ffmpeg, no temp wav."""

    def __init__(self) -> None:
        from parakeet_mlx import from_pretrained  # pyright: ignore[reportMissingImports]

        self._model = from_pretrained(PARAKEET)

    def transcribe_pcm(self, pcm: bytes) -> str:
        import mlx.core as mx  # pyright: ignore[reportMissingImports]
        import numpy as np  # pyright: ignore[reportMissingImports]
        from parakeet_mlx.audio import get_logmel  # pyright: ignore[reportMissingImports]

        samples = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
        if samples.size < self._model.preprocessor_config.hop_length:
            return ""
        mel = get_logmel(mx.array(samples), self._model.preprocessor_config)
        return str(self._model.generate(mel)[0].text).strip()


def _load_runner() -> Any:
    """Core ML on the Neural Engine when it loads. MLX from raw audio otherwise."""
    global _runner
    if _runner is not None:
        return _runner
    from silicon_asr.runners import create_runner  # pyright: ignore[reportMissingImports]

    try:
        _runner = create_runner("parakeet-coreml")
        backend = "parakeet-coreml"
    except Exception as exc:
        log.warning("ear_coreml_unavailable", error=type(exc).__name__)
        _runner = _MlxEar()
        backend = "parakeet-mlx"
    log.info("ear_stt", backend=backend)
    observe.record("ear.stt", 0, **{"borgata.role": "ear", "borgata.ear.backend": backend})
    return _runner


def _parakeet(pcm: bytes, sample_rate: int) -> str:
    runner = _load_runner()
    if hasattr(runner, "transcribe_pcm"):
        return str(runner.transcribe_pcm(pcm))
    path = _wav(pcm, sample_rate)
    try:
        result = runner.transcribe_file(str(path))
    finally:
        path.unlink(missing_ok=True)
    parts = [seg.text.strip() for seg in result.segments if seg.text.strip()]
    return " ".join(parts)


def _whisper_fallback(pcm: bytes, sample_rate: int) -> str:
    """Only if Parakeet returned nothing and mlx-whisper happens to be installed.

    It sits on the GPU, so it is not the ear. An empty result is dropped.
    """
    if importlib.util.find_spec("mlx_whisper") is None:
        return ""
    import mlx_whisper  # pyright: ignore[reportMissingImports]

    path = _wav(pcm, sample_rate)
    try:
        result = mlx_whisper.transcribe(
            str(path), path_or_hf_repo="mlx-community/whisper-large-v3-turbo"
        )
    finally:
        path.unlink(missing_ok=True)
    text = result.get("text") if isinstance(result, dict) else ""
    return str(text or "")


def _wav(pcm: bytes, sample_rate: int) -> Path:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        path = Path(handle.name)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return path
