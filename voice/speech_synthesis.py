"""Free Telugu + Indian English Text-to-Speech engine with Piper, Windows SAPI, and Edge-TTS."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import sounddevice as sd

from config.settings import SettingsManager
from voice.language_handler import split_by_script

logger = logging.getLogger("jarvis.tts")

PIPER_VOICES_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
PIPER_TELUGU_CATALOG = {
    "te_IN-maya-medium": "te/te_IN/maya/medium/te_IN-maya-medium.onnx",
    "te_IN-padmavathi-medium": "te/te_IN/padmavathi/medium/te_IN-padmavathi-medium.onnx",
    "te_IN-venkatesh-medium": "te/te_IN/venkatesh/medium/te_IN-venkatesh-medium.onnx",
}


class SpeechSynthesizer:
    """Multi-backend TTS supporting offline Piper Telugu, offline Windows Indian English, and optional free Edge-TTS."""

    def __init__(self, settings: SettingsManager) -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self._speaking = False
        self._cancel_flag = threading.Event()
        self._piper_cache: dict[str, Any] = {}
        self._voices_dir = self.settings.get_data_dir() / "voices"
        self._voices_dir.mkdir(parents=True, exist_ok=True)

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def stop_speaking(self) -> None:
        self._cancel_flag.set()
        try:
            sd.stop()
        except Exception:
            pass

    @staticmethod
    def list_windows_voices() -> list[str]:
        ps_winrt = (
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
            "[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime] | Out-Null; "
            "[Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | ForEach-Object { $_.DisplayName }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_winrt],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                voices = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
                if voices:
                    return voices
        except Exception:
            pass

        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() | "
            "ForEach-Object { $_.VoiceInfo.Name }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        except Exception:
            pass
        return []

    def get_piper_exe(self) -> Path:
        return self._voices_dir / "piper" / "piper.exe"

    def ensure_piper_binary(self) -> Path | None:
        exe = self.get_piper_exe()
        if exe.exists():
            return exe
        try:
            import io
            import zipfile

            url = "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip"
            resp = httpx.get(url, follow_redirects=True, timeout=60.0)
            resp.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                zf.extractall(self._voices_dir)
            return exe if exe.exists() else None
        except Exception as exc:
            logger.warning("Failed to download standalone Piper binary: %s", exc)
            return None

    def get_piper_voice_path(self, voice_name: str) -> Path:
        return self._voices_dir / f"{voice_name}.onnx"

    def ensure_piper_voice(self, voice_name: str) -> Path | None:
        self.ensure_piper_binary()
        onnx_path = self.get_piper_voice_path(voice_name)
        json_path = Path(str(onnx_path) + ".json")
        if onnx_path.exists() and json_path.exists() and onnx_path.stat().st_size > 1_000_000:
            return onnx_path

        rel = PIPER_TELUGU_CATALOG.get(voice_name)
        if not rel:
            return None
        try:
            from huggingface_hub import hf_hub_download
            import shutil

            for suffix in ("", ".json"):
                cached = Path(
                    hf_hub_download(
                        repo_id="rhasspy/piper-voices",
                        filename=f"{rel}{suffix}",
                    )
                )
                dest = Path(str(onnx_path) + suffix)
                tmp = Path(str(dest) + ".part")
                shutil.copyfile(cached, tmp)
                tmp.replace(dest)
            return onnx_path
        except Exception as exc:
            logger.warning("Failed to download Piper voice %s: %s", voice_name, exc)
            return None

    def _speak_windows_sapi(self, text: str, voice_name: str, rate: float, volume: float) -> bool:
        if not text.strip():
            return True
        safe_text = text.replace("'", "''")
        safe_voice = voice_name.replace("'", "''").split(" - ")[0].strip()

        # First try WinRT OneCore voices (supports Indian English Microsoft Ravi / Heera offline!)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            wav_path = Path(tmp.name)

        ps_winrt = (
            "$ErrorActionPreference = 'Stop'; "
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
            "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
            "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
            "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
            "Function Await($op, $type) { $m = $asTask.MakeGenericMethod($type); $t = $m.Invoke($null, @($op)); $t.Wait(); return $t.Result }; "
            "[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime] | Out-Null; "
            "$synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer; "
            f"$v = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | Where-Object {{ $_.DisplayName -like '*{safe_voice}*' }} | Select-Object -First 1; "
            "if ($v) { $synth.Voice = $v }; "
            f"$synth.Options.SpeakingRate = {max(0.5, min(2.0, rate)):.2f}; "
            f"$synth.Options.AudioVolume = {max(0.0, min(1.0, volume)):.2f}; "
            f"$stream = Await ($synth.SynthesizeTextToStreamAsync('{safe_text}')) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream]); "
            "$reader = New-Object System.IO.BinaryReader($stream.AsStreamForRead()); "
            "$bytes = $reader.ReadBytes([int]$stream.Size); "
            f"[System.IO.File]::WriteAllBytes('{str(wav_path)}', $bytes)"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_winrt],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and wav_path.exists() and wav_path.stat().st_size > 44:
                with wave.open(str(wav_path), "rb") as wf:
                    sr = wf.getframerate()
                    pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
                wav_path.unlink(missing_ok=True)
                if not self._cancel_flag.is_set() and pcm.size > 0:
                    sd.play(pcm, samplerate=sr)
                    sd.wait()
                    return True
            else:
                logger.warning("WinRT TTS rc=%s err=%s", proc.returncode, proc.stderr[:200])
        except Exception as exc:
            logger.debug("WinRT TTS fallback to System.Speech: %s", exc)
        finally:
            wav_path.unlink(missing_ok=True)

        # Fallback to classic Desktop SAPI System.Speech
        sapi_rate = max(-10, min(10, int(round((rate - 1.0) * 6))))
        sapi_vol = max(0, min(100, int(round(volume * 100))))
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"try {{ $s.SelectVoice('{safe_voice}') }} catch {{}}; "
            f"$s.Rate = {sapi_rate}; $s.Volume = {sapi_vol}; "
            f"$s.Speak('{safe_text}')"
        )
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            while proc.poll() is None:
                if self._cancel_flag.is_set():
                    proc.terminate()
                    return False
                threading.Event().wait(0.05)
            return proc.returncode == 0
        except Exception as exc:
            logger.warning("Windows SAPI TTS error: %s", exc)
            return False

    def _speak_piper_offline(self, text: str, voice_name: str, rate: float, volume: float) -> bool:
        onnx_path = self.get_piper_voice_path(voice_name)
        piper_exe = self.get_piper_exe()
        if not onnx_path.exists() or not piper_exe.exists():
            return False
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            wav_path = Path(tmp.name)
        try:
            length_scale = max(0.5, min(2.0, 1.0 / max(rate, 0.4)))
            proc = subprocess.run(
                [
                    str(piper_exe),
                    "--model",
                    str(onnx_path),
                    "--length_scale",
                    f"{length_scale:.2f}",
                    "--output_file",
                    str(wav_path),
                ],
                input=text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size <= 44:
                logger.warning("Piper CLI failed rc=%s err=%s", proc.returncode, proc.stderr[:200])
                return False
            with wave.open(str(wav_path), "rb") as wf:
                sr = wf.getframerate()
                pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            if pcm.size == 0 or self._cancel_flag.is_set():
                return False
            sd.play(pcm * volume, samplerate=sr)
            sd.wait()
            return True
        except Exception as exc:
            logger.warning("Piper offline TTS error: %s", exc)
            return False
        finally:
            wav_path.unlink(missing_ok=True)

    def _speak_edge_tts(self, text: str, voice: str, rate: float, volume: float) -> bool:
        try:
            import edge_tts

            rate_pct = int(round((rate - 1.0) * 100))
            rate_str = f"{rate_pct:+d}%"
            vol_pct = int(round((volume - 1.0) * 100))
            vol_str = f"{vol_pct:+d}%"

            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
                tmp_path = Path(tmp.name)

            async def _gen():
                comm = edge_tts.Communicate(text, voice=voice, rate=rate_str, volume=vol_str)
                await asyncio.wait_for(comm.save(str(tmp_path)), timeout=15.0)

            asyncio.run(_gen())
            if self._cancel_flag.is_set():
                tmp_path.unlink(missing_ok=True)
                return False

            # Decode mp3 via PyAV (already installed with faster-whisper!) and play via sounddevice
            import av

            container = av.open(str(tmp_path))
            pcm_chunks: list[np.ndarray] = []
            sr = 24000
            for frame in container.decode(audio=0):
                sr = frame.sample_rate
                arr = frame.to_ndarray()
                if arr.ndim > 1:
                    arr = arr[0]
                if arr.dtype == np.int16:
                    arr = arr.astype(np.float32) / 32768.0
                else:
                    arr = arr.astype(np.float32)
                pcm_chunks.append(arr)
            container.close()
            tmp_path.unlink(missing_ok=True)

            if pcm_chunks and not self._cancel_flag.is_set():
                sd.play(np.concatenate(pcm_chunks), samplerate=sr)
                sd.wait()
                return True
        except Exception as exc:
            logger.debug("Edge-TTS unavailable or failed (%s); falling back offline.", exc)
        return False

    def speak(self, text: str, blocking: bool = True) -> None:
        if not self.settings.get("voice.tts_enabled", True) or not text.strip():
            return
        if not blocking:
            threading.Thread(target=self.speak, args=(text, True), daemon=True).start()
            return

        with self._lock:
            self._cancel_flag.clear()
            self._speaking = True
            try:
                engine = self.settings.get("voice.tts_engine", "auto")
                rate = float(self.settings.get("voice.speech_rate", 1.0))
                volume = float(self.settings.get("voice.volume", 0.9))
                en_voice = self.settings.get("voice.english_voice", "Microsoft Ravi - English (India)")
                te_voice = self.settings.get("voice.telugu_voice", "te_IN-maya-medium")
                edge_te = self.settings.get("voice.edge_telugu_voice", "te-IN-MohanNeural")
                edge_en = self.settings.get("voice.edge_english_voice", "en-IN-PrabhatNeural")

                segments = split_by_script(text)
                has_telugu = any(lang == "te" for lang, _ in segments)

                # If edge_tts is requested or auto with Telugu mix & online, Edge Neural Telugu handles mixed Te+En seamlessly
                if engine in ("edge_tts", "auto") and has_telugu:
                    if self._speak_edge_tts(text, edge_te, rate, volume):
                        return
                    if engine == "edge_tts":
                        # Explicit edge_tts failed, fall through to offline
                        pass

                if engine == "edge_tts" and not has_telugu:
                    if self._speak_edge_tts(text, edge_en, rate, volume):
                        return

                # Offline path: script-aware routing between Piper Telugu & Windows Indian English
                for lang, chunk in segments:
                    if self._cancel_flag.is_set():
                        break
                    if lang == "te":
                        ok = self._speak_piper_offline(chunk, te_voice, rate, volume)
                        if not ok:
                            logger.info("Piper Telugu voice '%s' not downloaded locally; skipping Telugu-script chunk offline.", te_voice)
                    else:
                        self._speak_windows_sapi(chunk, en_voice, rate, volume)
            finally:
                self._speaking = False

    def synthesize_to_wav(self, text: str, out_path: Path, voice_name: str = "te_IN-maya-medium") -> bool:
        """Synthesize offline Piper audio directly to a WAV file for testing."""
        onnx_path = self.get_piper_voice_path(voice_name)
        piper_exe = self.ensure_piper_binary()
        if not onnx_path.exists() or not piper_exe:
            return False
        proc = subprocess.run(
            [str(piper_exe), "--model", str(onnx_path), "--output_file", str(out_path)],
            input=text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 44
