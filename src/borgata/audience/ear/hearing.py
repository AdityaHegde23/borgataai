"""Voice activity and one utterance, with no speech library imported here.

The microphone is a callable that returns the next PCM16 block. Tests pass a
list. The real mic is opened in ``speech.py``.
"""

from __future__ import annotations

import struct
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


class Hearing(Protocol):
    def listen(self, *, addressed: bool) -> str | None:
        """One utterance, or None if nobody spoke (or it wasn't for Jimmy)."""


class Mouth(Protocol):
    def speak(self, text: str) -> None:
        """Say one line. The caller does not keep the audio."""


def rms(pcm: bytes) -> float:
    """Root-mean-square of little-endian PCM16. Silence is near 0."""
    count = len(pcm) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm[: count * 2])
    return (sum(sample * sample for sample in samples) / count) ** 0.5


def capture_utterance(
    read: Callable[[], bytes | None],
    *,
    threshold: float,
    silence_blocks: int,
    idle_blocks: int,
    max_blocks: int,
    min_speech_blocks: int = 1,
    preroll_blocks: int = 8,
    on_start: Callable[[], None] | None = None,
    peek: Callable[[bytes], bool] | None = None,
    peek_quiet_blocks: int = 0,
    peek_max_blocks: int = 0,
) -> bytes | None:
    """Read blocks until speech ends, or until the idle wait runs out.

    A short spike is not a question. The quiet that ends speech is measured
    against the room, so a noisy floor does not hold the mic open. Returns the
    speech (including the trailing quiet blocks), or None. `read` returns None
    to stop early.

    `on_start` fires when the voice rises. `peek` is asked once, after a short
    burst and `peek_quiet_blocks` of quiet; True ends the utterance there, so
    a bare "Jimmy" is answered without the full silence wait.
    """
    heard: list[bytes] = []
    preroll: deque[bytes] = deque(maxlen=max(0, preroll_blocks))
    quiet = 0
    idle = 0
    speech = 0
    noise = threshold
    peeked = peek is None or peek_quiet_blocks <= 0
    for _ in range(max_blocks):
        block = read()
        if not block:
            break
        level = rms(block)
        # Speech has to rise out of the room. A steady hum never holds the mic open.
        # The blocks just before the rise stay, so the start of the name is not cut off.
        if not heard and level >= max(threshold, noise * 1.6):
            heard.extend(preroll)
            preroll.clear()
            heard.append(block)
            speech += 1
            quiet = 0
            if on_start is not None:
                on_start()
        elif heard and level >= max(threshold * 0.85, noise * 1.2):
            heard.append(block)
            speech += 1
            quiet = 0
        elif heard:
            heard.append(block)
            quiet += 1
            if quiet >= silence_blocks:
                break
            if not peeked and quiet == peek_quiet_blocks:
                if speech > peek_max_blocks:
                    peeked = True
                elif speech >= min_speech_blocks:
                    peeked = True
                    assert peek is not None
                    if peek(b"".join(heard)):
                        break
        else:
            preroll.append(block)
            noise = noise * 0.9 + level * 0.1
            idle += 1
            if idle >= idle_blocks:
                break
    if speech < min_speech_blocks:
        return None
    if not any(rms(block) >= threshold for block in heard):
        return None
    return b"".join(heard)


@dataclass(frozen=True)
class Heard:
    """Timings of the last utterance. No words and no audio."""

    speech_ms: float
    stt_ms: float
    backend: str
    addressed: bool
    dropped: bool


class PipelineHearing:
    """VAD, then a transcriber, then the Jimmy gate when `addressed` is set."""

    def __init__(
        self,
        read: Callable[[], bytes | None],
        transcribe: Callable[[bytes, int], str],
        *,
        name: str,
        sample_rate: int,
        threshold: float,
        silence_blocks: int,
        idle_blocks: int,
        max_blocks: int,
        min_speech_blocks: int = 1,
        backend: str = "parakeet",
        wake_quiet_blocks: int = 0,
        wake_max_blocks: int = 0,
    ) -> None:
        self._read = read
        self._transcribe = transcribe
        self.backend = backend
        self.last: Heard | None = None
        self._name = name
        self._rate = sample_rate
        self._threshold = threshold
        self._silence_blocks = silence_blocks
        self._idle_blocks = idle_blocks
        self._max_blocks = max_blocks
        self._min_speech_blocks = min_speech_blocks
        self._wake_quiet_blocks = wake_quiet_blocks
        self._wake_max_blocks = wake_max_blocks
        self.on_speech: Callable[[], None] | None = None

    def use(self, transcribe: Callable[[bytes, int], str], backend: str) -> None:
        """Swap the transcriber. The mic stays open."""
        self._transcribe = transcribe
        self.backend = backend

    def listen(self, *, addressed: bool) -> str | None:
        from borgata.audience.ear.jimmy import wake_only

        self.last = None
        peeked: dict[int, tuple[str, float]] = {}

        def peek(sofar: bytes) -> bool:
            started = time.perf_counter()
            text = self._transcribe(sofar, self._rate).strip()
            peeked[len(sofar)] = (text, (time.perf_counter() - started) * 1000)
            return wake_only(text, self._name)

        pcm = capture_utterance(
            self._read,
            threshold=self._threshold,
            silence_blocks=self._silence_blocks,
            idle_blocks=self._idle_blocks,
            max_blocks=self._max_blocks,
            min_speech_blocks=self._min_speech_blocks,
            on_start=self.on_speech,
            peek=peek if addressed else None,
            peek_quiet_blocks=self._wake_quiet_blocks,
            peek_max_blocks=self._wake_max_blocks,
        )
        if not pcm:
            return None
        if len(pcm) in peeked:
            text, stt_ms = peeked[len(pcm)]
        else:
            started = time.perf_counter()
            text = self._transcribe(pcm, self._rate).strip()
            stt_ms = (time.perf_counter() - started) * 1000
        speech_ms = len(pcm) / 2 / self._rate * 1000
        result: str | None = text or None
        if text and addressed:
            from borgata.audience.ear.jimmy import addresses_jimmy

            result = addresses_jimmy(text, self._name)
        self.last = Heard(speech_ms, stt_ms, self.backend, addressed, dropped=result is None)
        return result
