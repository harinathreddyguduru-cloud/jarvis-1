"""Subtle synthesized audio chimes for JARVIS wake-word, sleep, and error feedback."""

from __future__ import annotations

import logging
import os
import threading

import numpy as np
import sounddevice as sd

logger = logging.getLogger("jarvis.chimes")


def _synth_tone_pair(
    freqs: tuple[float, ...],
    durations: tuple[float, ...],
    sample_rate: int = 16000,
    gain: float = 0.22,
) -> np.ndarray:
    parts: list[np.ndarray] = []
    for freq, dur in zip(freqs, durations):
        n = max(1, int(sample_rate * dur))
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
        wave = 0.72 * np.sin(2.0 * np.pi * freq * t) + 0.28 * np.sin(2.0 * np.pi * (freq * 1.5) * t)
        fade_in = min(n // 4, int(sample_rate * 0.012))
        fade_out = min(n // 2, int(sample_rate * 0.045))
        env = np.ones(n, dtype=np.float32)
        if fade_in > 0:
            env[:fade_in] = np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
        if fade_out > 0:
            env[-fade_out:] = np.linspace(1.0, 0.0, fade_out, dtype=np.float32)
        parts.append((wave * env * gain).astype(np.float32))
    return np.concatenate(parts)


def play_chime(kind: str = "wake", volume: float = 0.35, blocking: bool = False) -> None:
    """Play a soft, non-intrusive activation/sleep/error chime locally on Windows speakers."""
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or os.environ.get("JARVIS_MUTE_CHIMES") == "1":
        return

    gain = max(0.05, min(0.5, float(volume) * 0.35))
    if kind == "wake":
        pcm = _synth_tone_pair((587.33, 880.0), (0.075, 0.115), gain=gain)
    elif kind == "sleep":
        pcm = _synth_tone_pair((659.25, 440.0), (0.08, 0.13), gain=gain * 0.85)
    elif kind == "interrupt":
        pcm = _synth_tone_pair((740.0,), (0.065,), gain=gain * 0.75)
    else:
        pcm = _synth_tone_pair((340.0, 280.0), (0.07, 0.10), gain=gain * 0.8)

    def _run() -> None:
        try:
            sd.play(pcm, samplerate=16000)
            sd.wait()
        except Exception as exc:
            logger.debug("Audio chime skipped: %s", exc)

    if blocking:
        _run()
    else:
        threading.Thread(target=_run, daemon=True, name=f"Chime-{kind}").start()
