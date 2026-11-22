# Custom Music Player AI Guide

This is the project-level entry for AI-assisted engineering (AIEF Level `L3`).

Language:
- Use Spanish for communication by default
- Keep code, commands, and identifiers in English (preserve existing Spanish UI strings/comments where established)

Project:
- One-liner: Cross-platform desktop music player built with Python and PyQt6 featuring adaptive view modes (Normal, Compact, Expanded), audio visualizers, synchronized lyrics with online/offline translation, YouTube/Spotify streaming & download, and native OS media controls (MPRIS2 / SMTC).
- Core value: High-performance, ultra-customizable desktop audio playback with responsive UI (60 FPS lyrics/visualizers), non-blocking SQLite WAL persistence, and seamless local + online audio support.

Quick Commands:
- install: `pip install -r requirements.txt`
- run: `python3 main.py`
- build (Linux): `./build.sh` (PyInstaller via `CustomMusicPlayer.spec` -> `dist/CustomMusicPlayer`)
- build (Windows): `build_windows.bat` (PyInstaller -> `dist\CustomMusicPlayer.exe`)
- test: No automated test suite yet (use `python3 -m py_compile main.py` / manual UI smoke testing)

Key Constraints:
- Keep database writes asynchronous via the FIFO worker in `database_manager.py` (SQLite WAL mode); never block the Qt GUI thread.
- Keep platform-specific media controls isolated (`mpris_server.py` for Linux via `dbus-next`, `win_media_client.py` for Windows via `winsdk`).
- Preserve independent per-mode visual settings (theme, accent, font, wallpaper, cover shape) across Normal, Compact, and Expanded modes in `config_manager.py`.

Auto-Behavior (AIEF L3):
- Phase Routing: Follow [docs/standards/patterns/phase-router.md](docs/standards/patterns/phase-router.md) and [workflow/INDEX.md](workflow/INDEX.md) (`proposal -> design -> implement -> review`).
- Context Loading: Follow [docs/standards/patterns/context-loading.md](docs/standards/patterns/context-loading.md):
  - Domain / persistence / config logic -> [context/business/domain-model.md](context/business/domain-model.md)
  - Architecture / audio / UI / OS integration -> [context/tech/architecture.md](context/tech/architecture.md) and [context/tech/REPO_SNAPSHOT.md](context/tech/REPO_SNAPSHOT.md)
  - Any implementation or bugfix -> check [context/experience/INDEX.md](context/experience/INDEX.md) for prior lessons
- Experience Capture: Follow [docs/standards/patterns/experience-mgmt.md](docs/standards/patterns/experience-mgmt.md) when recording non-trivial pitfalls or reusable patterns.

Context Entry:
- [context/INDEX.md](context/INDEX.md)
- [workflow/INDEX.md](workflow/INDEX.md)
- [.ai-adapters/README.md](.ai-adapters/README.md)


