"""LFM3 as Jimmy's ear, mouth, or front of house. Imported only when Don picks it.

One model in the ear's process, loaded on first use: Transformers with the
checkpoint's own code on Apple's GPU (MPS), full bfloat16 weights (no quantized
build) and the model's whole 32K context. Prompts follow the model card
(huggingface.co/LiquidAI/LFM3-Audio-2B); LFM3-Omni-2B takes the same ones.
A temp wav exists only while the processor reads it, like the Parakeet file runner.
"""

from __future__ import annotations

import importlib.util
import json
import re
import tempfile
import wave
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)

REQUIRED = ("torch", "transformers", "soundfile", "sounddevice", "truststore")
SPEECH_RATE = 24_000
PACE = 1.4  # play him faster than the model speaks, without raising the pitch
_AUDIO = {
    "audio_temperature": 1.0,
    "audio_top_k": 128,
    "audio_repetition_penalty": 1.1,
    "audio_repetition_window": 4096,
}
_CALL = re.compile(r"<tool_call>\s*<function=([^>\n]+)>(.*?)</function>\s*</tool_call>", re.DOTALL)
_PARAM = re.compile(r"<parameter=([^>\n]+)>\n?(.*?)\n?</parameter>", re.DOTALL)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_loaded: dict[str, tuple[Any, Any, Any, str]] = {}
_warmed: set[str] = set()

ASK_JIMMY = {
    "type": "function",
    "function": {
        "name": "ask_jimmy",
        "description": (
            "Hand the question to Jimmy's full brain. Use it for anything about work, "
            "the family, memory, the web, dates, or anything you are not sure of."
        ),
        "parameters": {
            "type": "object",
            "properties": {"question": {"type": "string", "description": "Don's question."}},
            "required": ["question"],
        },
    },
}


class LfmUnavailable(RuntimeError):
    """LFM's libraries are not installed. `uv sync --extra audience --extra memory --extra lfm`."""


def require() -> None:
    missing = [name for name in REQUIRED if importlib.util.find_spec(name) is None]
    if missing:
        raise LfmUnavailable(
            "LFM needs the lfm extra (missing " + ", ".join(missing) + "). "
            "Install with: uv sync --extra audience --extra memory --extra lfm"
        )


def warm(model_id: str, voice: str) -> None:
    """Load the model and run it once, so Don's first question isn't the slow one.

    Raises LfmUnavailable when it can't load, and the caller falls back.
    """
    if model_id in _warmed:
        return
    try:
        _text_reply(model_id, [{"role": "user", "content": "Hi."}], max_new_tokens=4)
        _speech(model_id, "Ready.", voice)
    except LfmUnavailable:
        raise
    except Exception as exc:
        raise LfmUnavailable(f"LFM failed to load: {type(exc).__name__}: {exc}") from exc
    _warmed.add(model_id)
    log.info("lfm_warm", model=model_id)


def transcribe(pcm: bytes, sample_rate: int, model_id: str) -> str:
    """Perform ASR on one utterance."""
    path = _wav(pcm, sample_rate)
    try:
        text = _text_reply(
            model_id,
            [
                {"role": "system", "content": "Perform ASR in English."},
                {"role": "user", "content": [{"type": "audio", "audio": str(path)}]},
            ],
            max_new_tokens=1024,
        )
    finally:
        path.unlink(missing_ok=True)
    return text.strip()


def speak(text: str, model_id: str, voice: str) -> None:
    """Say `text` a piece at a time. The next piece is made while this one plays."""
    from concurrent.futures import ThreadPoolExecutor

    import sounddevice as sd  # pyright: ignore[reportMissingImports]

    pieces = chunks(text)
    if not pieces:
        return
    with ThreadPoolExecutor(max_workers=1) as maker:
        coming = maker.submit(_speech, model_id, pieces[0], voice)
        for piece in pieces[1:]:
            audio = coming.result()
            coming = maker.submit(_speech, model_id, piece, voice)
            sd.play(quicker(audio), SPEECH_RATE)
            sd.wait()
        sd.play(quicker(coming.result()), SPEECH_RATE)
        sd.wait()


def quicker(audio: Any, pace: float = PACE) -> Any:
    """Shorten speech by `pace` (1.4 is 40% faster). The pitch stays put.

    Overlap-add: take frames further apart than they are laid back down.
    Leading and trailing quiet is cut first, which is where the drag starts.
    """
    import numpy as np

    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    loud = np.flatnonzero(np.abs(samples) > 0.02)
    if len(loud):
        pad = int(SPEECH_RATE * 0.03)
        samples = samples[max(0, int(loud[0]) - pad) : min(len(samples), int(loud[-1]) + pad)]
    if pace <= 1.01 or len(samples) < 2048:
        return samples
    win, hop = 1024, 256
    step = int(hop * pace)
    window = np.hanning(win).astype(np.float32)
    frames: list[Any] = []
    pos = 0
    limit = len(samples) - win
    while pos <= limit:
        frames.append(samples[pos : pos + win] * window)
        pos += step
    if not frames:
        return samples
    length = (len(frames) - 1) * hop + win
    mixed = np.zeros(length, dtype=np.float32)
    weight = np.zeros(length, dtype=np.float32)
    for index, frame in enumerate(frames):
        start = index * hop
        mixed[start : start + win] += frame
        weight[start : start + win] += window
    return mixed / np.maximum(weight, 1e-6)


def chunks(text: str, *, first: int = 80, most: int = 180) -> list[str]:
    """Sentences, with long ones cut at a comma. The first piece is short so he starts soon."""
    out: list[str] = []
    for sentence in (s.strip() for s in _SENTENCE.split(text)):
        if not sentence:
            continue
        limit = first if not out else most
        while len(sentence) > limit and (cut := sentence.rfind(", ", 0, limit)) > 20:
            out.append(sentence[: cut + 1])
            sentence = sentence[cut + 2 :].strip()
            limit = most
        out.append(sentence)
    return out


def front(text: str, model_id: str, persona: str, *, max_new_tokens: int = 200) -> tuple[str, str]:
    """("answer", words) or ("escalate", question). Text only; the chosen mouth speaks."""
    reply = _text_reply(
        model_id,
        [
            {"role": "system", "content": persona.strip() + "\n\nList of tools:"},
            {"role": "user", "content": text},
        ],
        max_new_tokens=max_new_tokens,
        tools=[ASK_JIMMY],
    )
    calls = parse_calls(reply)
    if calls:
        name, args = calls[0]
        question = str(args.get("question") or text)
        return ("escalate", question) if name == "ask_jimmy" else ("escalate", text)
    return "answer", reply.strip()


def parse_calls(text: str) -> list[tuple[str, dict[str, Any]]]:
    """LFM3 writes calls in the qwen3_coder format."""
    calls: list[tuple[str, dict[str, Any]]] = []
    for name, body in _CALL.findall(text):
        args: dict[str, Any] = {}
        for key, value in _PARAM.findall(body):
            try:
                args[key.strip()] = json.loads(value)
            except json.JSONDecodeError:
                args[key.strip()] = value
        calls.append((name.strip(), args))
    return calls


def split_model(model_id: str) -> tuple[str, str | None]:
    """`repo@revision` -> (repo, revision); a bare repo follows its main branch."""
    repo, _, revision = model_id.partition("@")
    return repo, revision or None


def _model(model_id: str) -> tuple[Any, Any, Any, str]:
    if model_id in _loaded:
        return _loaded[model_id]
    require()
    import truststore  # pyright: ignore[reportMissingImports]

    truststore.inject_into_ssl()  # the Hub download must trust the macOS store (TLS proxy)
    import torch  # pyright: ignore[reportMissingImports]
    from transformers import (  # pyright: ignore[reportMissingImports]
        AutoModelForMultimodalLM,  # pyright: ignore[reportAttributeAccessIssue]
        AutoProcessor,
    )

    device = "mps" if torch.backends.mps.is_available() else "cpu"
    dtype = torch.bfloat16 if device == "mps" else torch.float32
    repo, revision = split_model(model_id)
    pinned = {"revision": revision, "trust_remote_code": True}
    model = AutoModelForMultimodalLM.from_pretrained(
        repo, dtype=dtype, device_map=device, **pinned
    ).eval()
    processor = AutoProcessor.from_pretrained(repo, **pinned)
    codec = processor.audio_tokenizer.to(device=device).eval()
    log.info("lfm_loaded", model=model_id, device=device)
    _loaded[model_id] = (model, processor, codec, device)
    return _loaded[model_id]


def _text_reply(
    model_id: str,
    conversation: list[dict[str, Any]],
    *,
    max_new_tokens: int,
    tools: list[dict[str, Any]] | None = None,
) -> str:
    import torch  # pyright: ignore[reportMissingImports]

    model, processor, _codec, device = _model(model_id)
    extra = {"tools": tools} if tools else {}
    inputs = processor.apply_chat_template(
        conversation,
        add_generation_prompt=True,
        tokenize=True,
        return_dict=True,
        return_tensors="pt",
        **extra,
    ).to(device)
    with torch.no_grad():
        outputs = model.generate(
            **inputs,
            max_new_tokens=max_new_tokens,
            suppress_mixed=True,
            suppress_audio_out=True,
            return_dict_in_generate=True,
        )
    start = inputs["input_ids"].shape[1]
    return str(processor.decode(outputs.sequences[0, start:], skip_special_tokens=True))


def _speech(model_id: str, text: str, voice: str) -> Any:
    import torch  # pyright: ignore[reportMissingImports]

    model, processor, codec, device = _model(model_id)
    inputs = processor.apply_chat_template(
        [
            {"role": "system", "content": f"Perform TTS in {voice}."},
            {"role": "user", "content": text},
            {"role": "assistant", "content": "<|audio_start|>"},
        ],
        continue_final_message=True,
        tokenize=True,
        return_dict=True,
        return_tensors="pt",
    ).to(device)
    with torch.no_grad():
        outputs = model.generate(
            **inputs,
            max_new_tokens=max(512, len(text) * 16),
            return_dict_in_generate=True,
            **_AUDIO,
        )
        waveform = codec.decode(outputs.audio_codes[:1, :, : outputs.audio_lengths[0]])
    return waveform.audio_values[0].float().cpu().numpy().squeeze()


def _wav(pcm: bytes, sample_rate: int) -> Path:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        path = Path(handle.name)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return path
