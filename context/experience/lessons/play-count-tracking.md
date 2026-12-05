# Play Count Tracking Across Queue, Shuffle & Repeat (PC + Mobile)

## Problem
- **PC (`custom-music-player`):**
  1. Single-track repeat (`loop_status == "Track"`) did not reset `_playback_logged`, so repeats were never counted.
  2. Counting waited for 10s of playback instead of counting on playback start.
  3. `MusicHomeView` dropped live stat updates when hidden (no `_stats_dirty` flag) and did not expose `db.get_top_tracks()` in `"Más escuchados"`.
  4. Tracks storing `"path"` instead of `"file_path"` could miss loading/recording, and in-memory `play_count` could double-increment when `current_metadata` aliased `playlist[current_index]`.
- **Mobile (`reproductor.tlfno`):**
  1. `react-native-track-player` (`MusicService.kt`) intentionally skips emitting `PlaybackActiveTrackChanged` on `AudioItemTransitionReason.REPEAT`, so `RepeatMode.Track` loops never counted.
  2. Headless `service.js` did not persist play counts during background/lock-screen queue transitions (normal, shuffle, notification/Bluetooth controls).
  3. `HomeScreen` `"Top"` tab fell through into `switch (sortOption)` (default `"title_asc"`), scrambling the ranking alphabetically.

## Pattern / Fix
- **PC:** Centralize start-of-playback counting in `AudioEngine._mark_playback_started(force_relog=False)` with a 2s anti-bounce window; invoke on `_load_track(..., auto_play=True)`, `PlayingState` transition, and `EndOfMedia` repeat (`force_relog=True`); add `"Canciones"` tab (`db.get_top_tracks`) and `_stats_dirty` + `showEvent()` refresh in `MusicHomeView`.
- **Mobile:** Centralize serialized, deduplicated persistence in `src/services/PlayStatsService.ts` shared by `service.js` and `PlayerContext.tsx`; enable `progressUpdateEventInterval: 1` and detect `RepeatMode.Track` wrap-arounds via `RepeatLoopDetector` (with manual seek suppression via `notifyPlayStatsManualSeek`); keep `"Top"` tab strictly ordered by `(count DESC, lastPlayed DESC)` in `HomeScreen.tsx`.
