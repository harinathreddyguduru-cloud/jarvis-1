# J.A.R.V.I.S. — Free, Local-First Windows AI Assistant

JARVIS is a modular, 100% free Windows desktop AI assistant built with **PySide6**, **Ollama**, **Faster-Whisper**, **Piper / Windows SAPI / Edge-TTS**, **Playwright (Brave & Edge)**, and **SQLite**, designed for natural **Andhra Pradesh Telugu + English** interaction.

## Hardware Target & Optimizations

- **OS:** Windows 10/11 (64-bit)
- **GPU:** NVIDIA RTX 3050 (6 GB VRAM) — automatic model unloading when switching between main and coding models (`keep_alive: 3m`)
- **RAM:** 16 GB — lightweight telemetry polling, lazy STT loading, energy-gated wake word
- **Browsers:** Brave Browser (preferred) & Microsoft Edge

## Project Structure

```text
jarvis/
├── main.py                  # Desktop app entry point
├── launch_jarvis.bat        # Windows launcher
├── requirements.txt         # 100% free Python dependencies
├── config/                  # Settings & defaults
├── core/                    # Assistant, planner, router, task manager, permissions, verification
├── ai/                      # Ollama client, model manager, Telugu-English prompts, coding agent
├── voice/                   # Microphone, Faster-Whisper STT, multi-engine TTS, wake word, language splitter
├── automation/              # App control, Win32 windows, keyboard/mouse, screenshots, Brave/Edge Playwright
├── tools/                   # File search, duplicate/cleanup analyzer, Recycle Bin delete, reminders, system info
├── memory/                  # SQLite database, memory CRUD, conversation persistence
├── ui/                      # PySide6 dark-cyan dashboard, chat, task tracker, and settings/memory panels
└── tests/                   # Pytest unit & integration tests
```

## Installation

1. **Create & activate virtual environment** (already set up in `.venv`):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. **Pull Recommended Free Ollama Models** (fits comfortably in 6 GB VRAM):
   ```powershell
   ollama pull qwen3:4b          # ~2.33 GB — main Telugu+English reasoning & JSON planning
   ollama pull qwen2.5-coder:3b  # ~1.80 GB — autonomous coding & debugging agent
   ollama pull qwen2.5:3b        # ~1.80 GB — optional lightweight fallback
   ```
3. **Optional Offline Telugu Voice (Piper)**:
   - Open JARVIS -> **Settings & Memory** -> click **Download Piper Telugu Voice** (`te_IN-maya-medium`, ~60 MB), or use **Auto** mode (uses free `edge-tts` `te-IN-MohanNeural` online and Piper + Windows Indian English SAPI offline).

## Running JARVIS

- Double-click `launch_jarvis.bat`, or run:
  ```powershell
  .\.venv\Scripts\python.exe main.py
  ```

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```

## Safety & Permission Model

- **LOW Risk** (auto-approved): System info, web search, opening apps/folders, file search, cleanup scan, creating files inside `projects/`.
- **MEDIUM Risk** (confirmation dialog): Installing pip packages, moving/renaming/organizing files, closing running apps, deleting reminders.
- **HIGH Risk** (always requires explicit confirmation): Moving files to Recycle Bin, overwriting existing projects, submitting forms. Protected OS paths (`C:\Windows`, `C:\Program Files`) are hard-blocked.

## Known Limitations & Honest Notes

1. **Offline Telugu-English Mixed TTS:** Windows ships Indian English voices (`Ravi`, `Heera`) and Hindi (`Hemant`, `Kalpana`) out of the box, but **no built-in Windows Telugu voice**. Offline Telugu uses Piper (`te_IN-maya-medium`, ~60 MB) paired via script-splitting with Windows Indian English SAPI. For the most natural single-voice Andhra Telugu + English code-switching, enable **Edge Neural TTS** (`te-IN-MohanNeural`, free, requires internet) in Settings.
2. **Faster-Whisper First Run:** The `small` multilingual Whisper model (~480 MB) downloads once on first voice transcription.
3. **Browser Form Submission / Logins / CAPTCHAs:** JARVIS does not bypass logins, 2FA, or CAPTCHAs, and requires explicit confirmation before destructive or form-submission actions.
4. **Ollama GPU Discovery:** On systems where `ollama` reports `llama-server --list-devices failed: 0xc0000005` in `%LOCALAPPDATA%\Ollama\server.log`, Ollama automatically runs on CPU (`~10 t/s` on i5-13450HX). Updating the NVIDIA driver / Ollama installation restores RTX 3050 CUDA offloading without any code changes in JARVIS.

## Backup Instructions

Back up your personal memories, reminders, settings, and generated projects by copying:
- `data/jarvis.db` (memories, reminders, conversations, task history)
- `data/user_config.json` (your saved preferences)
- `projects/` (projects created by the coding agent)

## Troubleshooting

- **"Ollama Offline":** Start Ollama from the Windows Start Menu or run `ollama serve`.
- **Microphone not capturing:** Ensure Windows Privacy Settings allow desktop apps to access the microphone, and check `Mic: ON` is not muted.
- **Playwright browser error:** Ensure Brave or Edge paths in `config/defaults.json` match your installation.
