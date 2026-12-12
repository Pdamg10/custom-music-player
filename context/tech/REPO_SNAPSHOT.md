# Repo Snapshot

Retrofit baseline for `custom-music-player` (AIEF Level `L3`). Edit freely as the architecture evolves.

## Tech Stack (Detected)
- Language: Python 3.10+
- Framework: PyQt6 (`PyQt6.QtWidgets`, `PyQt6.QtMultimedia`)
- Persistence: SQLite (WAL mode, schema v5) + JSON config (`config_manager.py`)
- Packaging / Build Tool: `pip` (`requirements.txt`) + PyInstaller (`CustomMusicPlayer.spec`, `build.sh`, `build_windows.bat`)
- Media & Translation Libraries: `yt-dlp`, `mutagen`, `tinytag`, `Pillow`, `requests`, `argostranslate`, `dbus-next` (Linux), `winsdk` (Windows), external `ffmpeg`

## Repo Layout (Top Level)
- `.ai-adapters/` — AI assistant adapter notes (Cursor, Copilot, Claude Code)
- `.gitignore`
- `AGENTS.md` — AIEF root entry point
- `assets/` — App icons (`icon.ico`, `icon.png`)
- `audio_engine.py` — Native playback engine (`libmpv` primary with automatic `PyQt6` `QMediaPlayer` fallback) for local files and HTTP/HTTPS streams
- `audio_enhancer.py` — Automatic track quality analyzer, live `QMediaDevices` output classifier (speaker/Bluetooth/wired), adaptive `lavfi` DSP builder, and `ctypes` `libmpv` backend
- `build.sh` / `build_windows.bat` / `CustomMusicPlayer.spec` — PyInstaller build scripts
- `config_manager.py` — Cross-platform JSON configuration (XDG / `%APPDATA%`)
- `context/` — AIEF project knowledge base (`business/`, `tech/`, `experience/`)
- `database_manager.py` — SQLite WAL persistence with async FIFO writer, canonical tracks, playlists, stats, and lyrics cache
- `docs/standards/` — AIEF agent/command/skill specs and cross-cutting patterns
- `letras_provider.py` — Letras lyrics provider integration
- `library_manager.py` — Async music library scanning and metadata extraction
- `lyrics_manager.py` — Synchronized `.lrc` lyrics management and caching
- `lyrics_translator.py` — Online (Google GTX) and offline (`argostranslate`) 1:1 LRC translation
- `main.py` — Application entry point (Qt app, system tray, MPRIS2/SMTC initialization)
- `mpris_server.py` — Linux D-Bus MPRIS2 media controller
- `online_stream_manager.py` — YouTube & Spotify stream resolution and MP3 download (`yt-dlp` + `ffmpeg`)
- `performance_profile.py` — Automatic cross-platform hardware detection (`low` / `balanced` / `high` tiers) scaling FPS, cache limits, media resolution, and effects
- `remote_server.py` — Spotify-Connect LAN server (`aiohttp` REST/WS + HTTP Range streaming + mDNS/UDP discovery + QR/PIN pairing + sync)
- `README.md` — Project documentation
- `requirements.txt` — Python dependencies
- `templates/` — AIEF minimal starter templates
- `ui/` — PyQt6 UI views, dialogs, visualizers, themes, and custom widgets
- `win_media_client.py` — Windows SMTC media controller
- `windows/` — Isolated, self-contained Windows edition (`main.py`, `ui/`, `assets/`, `requirements.txt`, `requirements-optional.txt`, `CustomMusicPlayer.spec`, `build_windows.bat`, `README.md`) so Windows UI/dependency fixes can evolve without touching the Linux root runtime
- `workflow/` — AIEF workflow phases (`proposal`, `design`, `implement`, `review`)

## Modules / Services
- **Core Audio & Library**: `main.py`, `audio_engine.py`, `library_manager.py`, `online_stream_manager.py`
- **Persistence & Config**: `database_manager.py`, `config_manager.py`
- **Lyrics & Translation**: `lyrics_manager.py`, `letras_provider.py`, `lyrics_translator.py`
- **OS Media Integration**: `mpris_server.py` (Linux), `win_media_client.py` (Windows)
- **PyQt6 UI (`ui/`)**:
  - Main views: `player_widget.py`, `expanded_view.py`, `music_home_view.py`, `lyrics_view_widget.py`, `kinetic_lyrics_widget.py`
  - Dialogs & menus: `add_link_dialog.py`, `personalization_dialog.py`, `context_menus.py`, `unified_mode_menu.py`
  - Custom widgets & helpers: `floating_nav.py`, `small_playlist.py`, `seek_slider.py`, `y2k_volume_slider.py`, `marquee_label.py`, `styles.py`, `color_extractor.py`, `font_manager.py`, `icon_manager.py`, `image_cache.py`

## Infra & CI (Detected)
- CI: None configured
- Docker: None

## Commands
- install: `pip install -r requirements.txt`
- run: `python3 main.py`
- build (Linux): `./build.sh`
- build (Windows): `build_windows.bat`
- test: None configured (`python3 -m py_compile main.py` for syntax check)
