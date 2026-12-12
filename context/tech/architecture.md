# Architecture

## Modules
- **Application Bootstrap (`main.py`)**: Initializes `QApplication`, system tray, audio engine, database, config, and OS media integrations.
- **Playback & Online Streams (`audio_engine.py`, `audio_enhancer.py`, `online_stream_manager.py`)**: Native C `libmpv` backend via `ctypes` (zero extra pip deps, automatic fallback to `PyQt6.QtMultimedia` `QMediaPlayer`) with automatic invisible psychoacoustic DSP (`lavfi`) adapting in real time (0 ms hot-swap) to track audio quality (`low`/`standard`/`high`/`lossless` + ReplayGain) × output device (`speaker`/`bluetooth`/`wired` via `QMediaDevices`); `yt-dlp` + `ffmpeg` pipeline for YouTube/Spotify streaming and 320 kbps MP3 offline downloads with embedded ID3 metadata and cover art.
- **Library & Persistence (`library_manager.py`, `database_manager.py`, `config_manager.py`, `performance_profile.py`)**:
  - Async directory scanning and metadata extraction (`tinytag`/`mutagen`).
  - Singleton `DatabaseManager` using thread-local SQLite connections (`WAL`, `foreign_keys = ON`, 64 MB cache, 256 MB mmap) and a dedicated daemon `DatabaseWriteWorker` consuming a FIFO `queue.Queue`.
  - Cross-platform JSON `ConfigManager` (`~/.config/custom-music-player` on Linux, `%APPDATA%\custom-music-player` on Windows) with coalesced async atomic writes (`flush()` on shutdown) and automatic flat-to-per-mode migration.
  - Automatic hardware-adaptive `PerformanceProfile` (`performance_profile.py`) classifying CPU cores & RAM into `low` / `balanced` / `high` tiers at startup to scale visualizer/marquee/video FPS, artwork/video dimensions, LRU cache sizes, and effect budgets with zero manual toggles.
- **Lyrics & Translation (`lyrics_manager.py`, `letras_provider.py`, `lyrics_translator.py`)**: Fetches/caches `.lrc` lyrics, cleans YouTube-style title noise, and translates via Google Web GTX (online) or Argos Translate (offline, with background `.argosmodel` installation).
- **OS Media Controls (`mpris_server.py`, `win_media_client.py`, `audio_engine.py`)**: Platform-gated automatic OS & hardware media key integrations (`dbus-next` thread-safe MPRIS2 on Linux with initial state sync & clean shutdown, `winsdk` SMTC on Windows with timeline/repeat/shuffle/FF/RW), cross-source OS↔Qt media action deduplication in `AudioEngine.dispatch_media_action()`, and single-path standard Qt media-key fallback in `ui/player_widget.py` without hardcoded `F5..F12` or device volume-key interception.
- **Spotify-Connect LAN Hub (`remote_server.py`, `ui/remote_connect_dialog.py`)**: Async `aiohttp` HTTP/WebSocket server on a daemon thread bridging `AudioEngine` via `QTimer.singleShot(0, ...)` with mDNS (`zeroconf`) + UDP `:47821` auto-discovery, QR/PIN pairing, Bearer token auth, HTTP `Range` (`206`) audio streaming, bidirectional PC ↔ `reproductor.tlfno` handoff, and canonical favorites/playlists/stats sync.
- **UI Layer (`ui/`)**: Adaptive PyQt6 views (`player_widget.py` for Normal/Compact, `expanded_view.py` + `music_home_view.py` + `lyrics_view_widget.py` for Expanded), 60 FPS visualizers (`radial_waves`, `vinyl`, `card_glow`), dynamic color extraction (`color_extractor.py`), custom fonts (`font_manager.py`), and image caching (`image_cache.py`).

## Boundaries
- **GUI Thread vs Background I/O**: All DB writes must go through `DatabaseManager.enqueue_write(...)` (and `shutdown()` on exit); downloads, library scans, and translation requests must stay off the Qt main thread.
- **Platform Isolation**: Linux runtime stays in the repository root (preserving `~/.config/autostart/custom-music-player.desktop` and `./build.sh`), while the Windows edition lives in the self-contained `windows/` directory so Windows-specific UI/DWM and dependency changes (`windows/requirements.txt`, `windows/main.py`, `windows/ui/`) never risk regressing Linux. Never import Linux-only (`dbus-next`) or Windows-only (`winsdk`) modules unconditionally.
- **Presentation vs Data**: `ui/` renders state and emits user actions; persistence, audio decoding, and stream resolution belong in top-level service modules.

## Risks
- **Large UI Modules**: `ui/expanded_view.py` (~200 KB), `ui/player_widget.py` (~200 KB), and `ui/personalization_dialog.py` (~105 KB) carry high coupling—changes should be narrowly scoped and checked across all 3 view modes.
- **No Automated Test Suite**: Regressions in Qt signals, SQLite migrations, or packaging (`CustomMusicPlayer.spec`) rely on syntax checks and manual smoke testing.
- **External Runtime Dependencies**: Streaming/downloading depends on external `ffmpeg` and upstream `yt-dlp` / YouTube / Spotify extractor compatibility.
- **PyInstaller Bundling**: New modules, data assets, or dynamic imports must be reflected in `CustomMusicPlayer.spec` so Linux (`build.sh`) and Windows (`build_windows.bat`) builds stay functional.

