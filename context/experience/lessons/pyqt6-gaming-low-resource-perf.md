# PyQt6 Background Gaming Lag & Low-Resource Optimization

## Context
Users experienced UI freezes and slow track switching while gaming (e.g., 4-core CPU under heavy game load) and needed smooth performance down to low-resource hardware.

## Root Causes
1. **Unpaused background visual loops**: Visualizers (`30–35ms`), `MarqueeLabel` (`40ms`), `QMovie` GIFs, and software-decoded `QMediaPlayer` video covers/wallpapers ran continuously across all 3 view modes even when hidden, minimized, or occluded behind a fullscreen game (`WindowDeactivate`).
2. **Track-change QSS re-polish cascade**: `gradient_auto` triggered `_apply_button_style()` -> `get_main_style()` (rewriting 2 PNG files to disk) + `self.container.setStyleSheet(...)` across the entire widget tree on every skip, plus full-resolution `QPixmap(art_path)` decoding in `expanded_view.py`.
3. **Software blur explosion in lyrics**: Every `LyricLineWidget` created its own `QGraphicsDropShadowEffect`, and `update_position_ms` ran even while lyrics were hidden.
4. **Main-thread blocking subprocess/IO**: `extract_video_thumbnail` (`ffmpeg`) and `get_video_playback_source` (`ffprobe`) blocked the GUI thread; `ConfigManager.save()` wrote JSON synchronously; `RemoteConnectServer` built full snapshots even with 0 WebSocket clients.

## Pattern / Solution
- **Automatic Hardware Tiering (`performance_profile.py`)**: Detect CPU cores + RAM once at startup (`low` / `balanced` / `high`) to adapt FPS, artwork/video dimensions, LRU cache sizes, `ffmpeg` proxy thread limits, and drop-shadow/shockwave budgets automatically.
- **Unified Activity & Mode Isolation (`_sync_ui_activity_state`)**: Suspend all animations/timers/GIFs/videos when hidden, minimized, or unfocused (unless `stays_on_top`, in which case throttle FPS), and always suspend the 2 inactive view modes. Defer visual metadata/art/palette updates while suspended and flush on `showEvent` / `WindowActivate`.
- **Zero Main-Thread Blocking**: Move `ffprobe`/`ffmpeg` to low-priority daemon threads (`nice(10)` / `BELOW_NORMAL_PRIORITY_CLASS`), coalesce `ConfigManager` writes asynchronously with atomic `os.replace` + `flush()` on quit, cache knob PNGs by accent hex, avoid root `setStyleSheet()` on track change, and attach `QGraphicsDropShadowEffect` only to the single active lyric line (disabled in `low` tier).
- **Fast Mode Switching & Instant Modal Dialogs**:
  - Isolate `get_main_style()` per page (`normal_page`, `compact_page`, `expanded_page`) instead of re-polishing `self.container` across all 3 modes; guard `ExpandedPage.set_accent_color()`, `update_config_settings()`, and `update_font_family()` with state signatures so mode switches never rebuild cards/queue/sidebar or re-walk `findChildren(QWidget)` when nothing changed.
  - Cache per-hex slider knob PNG paths, defer `import yt_dlp` inside `online_stream_manager._get_yt_dlp()` (saves ~3.5s on `AddLinkDialog` first open), cache `discover_available_fonts()` + defer first scan in `PersonalizationDialog`, pre-warm/cache LAN IP + QR PNG in `RemoteConnectServer`, wrap `CurrentQueueDialog._populate_list()` with `setUpdatesEnabled(False)` + `setUniformItemSizes(True)`, and avoid suspending the main window in `_sync_ui_activity_state()` when focus moves to an in-app modal dialog or popup menu (`QApplication.activeWindow()` / `activePopupWidget()`).
