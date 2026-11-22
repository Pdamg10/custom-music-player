# Domain Model

## Core Entities
- **Track (`tracks`)**: Canonical music item identified by `track_id`, linked to `file_path` (unique), `title`, `artist`, `album`, `length_sec`, `art_url`, `custom_art_url` (per-track custom image/GIF/video art), `play_count`, and `last_played_at`.
- **PlayHistory (`play_history`)**: Time-series playback log (`id`, `track_id`, `played_at`) driving "recently played" and listening statistics.
- **Playlist (`playlists`)**: Named user playlist (`id`, unique `name`, `cover_path`, `created_at`, `updated_at`).
- **PlaylistTrack (`playlist_tracks`)**: Ordered membership joining `playlist_id` and `track_id` with explicit `position` and `added_at`.
- **LyricsTranslation (`lyrics_translations`)**: Cached translated `.lrc` payload per `(track_id, target_lang)` recording `source_lang`, `engine_used` (online GTX or offline Argos), and timestamps.
- **ViewModePersonalization (`config.json -> personalization.{normal|compact|expanded}`)**: Independent visual profile per view mode (background type/image/slideshow, theme & accent gradients, cover shape, font family/path, lyrics & visualizer settings).

## Key Relationships
- `tracks (1) -> (*) play_history` (`ON UPDATE CASCADE ON DELETE CASCADE`)
- `tracks (1) -> (*) lyrics_translations` (`ON UPDATE CASCADE ON DELETE CASCADE`, unique per `(track_id, target_lang)`)
- `playlists (M) <-> (N) tracks` via `playlist_tracks` (ordered by `position`, cascading deletes/updates)

## Business Rules
- **Canonical Track Identity**: When artist and title are valid (not placeholders like `UNKNOWN_ARTIST` or `LOADING_METADATA`), `track_id` is `SHA-256(normalize_nfc(artist)|normalize_nfc(album)|normalize_nfc(title))`; otherwise fallback is `MD5(abspath(file_path))`.
- **1:1 LRC Cardinality**: Synchronized lyrics translations must preserve exact line/timestamp correspondence with original LRC entries.
- **Independent View Modes**: Changing visual settings (theme, font, wallpaper, cover shape) in `normal`, `compact`, or `expanded` mode must never mutate the other two modes.
- **Schema Versioning**: SQLite migrations in `database_manager.py` are strictly monotonic via `PRAGMA user_version` (currently v5) and non-destructive.

