import os
import random
import threading
import time
from typing import Optional, Dict, Any, List

from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal, pyqtSlot, QUrl
from PyQt6.QtMultimedia import QMediaDevices, QMediaPlayer, QAudioOutput

from audio_enhancer import (
    AudioOutputMonitor,
    AudioQualityInfo,
    MpvAudioBackend,
    analyze_track_audio_quality,
    build_mpv_af_chain,
)
from library_manager import scan_music_folder_fast, LibraryScannerThread, sort_tracks
from config_manager import ConfigManager
from database_manager import get_database_manager


class AudioEngine(QObject):
    """Motor de reproducción de audio nativo local basado en PyQt6."""

    metadata_changed = pyqtSignal(dict)
    playback_status_changed = pyqtSignal(str)
    position_changed = pyqtSignal(int, int)
    position_ms_changed = pyqtSignal(int)
    volume_changed = pyqtSignal(float)
    loop_status_changed = pyqtSignal(str)
    shuffle_status_changed = pyqtSignal(bool)
    player_available = pyqtSignal(bool, str)
    playlist_updated = pyqtSignal(list)
    playback_recorded = pyqtSignal(dict)
    _qt_invoke = pyqtSignal(object)

    def __init__(self, config: ConfigManager, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.config = config
        self.db = get_database_manager()

        self._using_mpv: bool = False
        self._dsp_track_gen: int = 0
        self._track_load_gen: int = 0
        self._stream_retry_count: int = 0
        self._local_eof_retry_count: int = 0
        self._qt_invoke.connect(self._execute_qt_invoke, Qt.ConnectionType.QueuedConnection)
        self._current_quality: AudioQualityInfo = AudioQualityInfo(
            tier="standard", bitrate_kbps=0, sample_rate=44100, channels=2, codec="audio"
        )
        self.output_monitor = AudioOutputMonitor(self)

        try:
            mpv_backend = MpvAudioBackend(self)
            self.player = mpv_backend
            self.audio_output = mpv_backend.audio_output_shim
            self._using_mpv = True
        except Exception as e:
            print(f"[AudioEngine] libmpv no disponible ({e}); usando QMediaPlayer como respaldo.")
            self.player = QMediaPlayer(self)
            self.audio_output = QAudioOutput(self)
            self.player.setAudioOutput(self.audio_output)
            self._using_mpv = False

        self.output_monitor.output_device_changed.connect(self._on_output_device_changed)

        self.playlist: List[Dict[str, Any]] = []
        self._path_to_index: Dict[str, int] = {}
        self.shuffled_indices: List[int] = []
        self.current_index: int = self.config.get("current_index", 0)
        self.loop_status: str = self.config.get("loop_mode", "None")
        raw_shuf = self.config.get("shuffle", False)
        if isinstance(raw_shuf, str):
            self.is_shuffle: bool = raw_shuf.strip().lower() in ("true", "1", "yes")
        else:
            self.is_shuffle: bool = bool(raw_shuf)
        self.current_metadata: Dict[str, Any] = {}
        self.scanner_thread: Optional[LibraryScannerThread] = None
        self._last_pos_sec: int = -1
        self._playback_logged: bool = False
        self._last_logged_key_ts: tuple[str, float] = ("", 0.0)
        self.remote_output_interceptor: Optional[Any] = None
        self._last_media_cmd: tuple[str, str, float] = ("", "", 0.0)
        self._save_index_timer = QTimer(self)
        self._save_index_timer.setSingleShot(True)
        self._save_index_timer.setInterval(500)
        self._save_index_timer.timeout.connect(self._flush_current_index)

        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.errorOccurred.connect(self._on_player_error)

        self.set_volume(self.config.get("volume", 1.0))

        music_folder = self.config.get("music_folder", "")
        if music_folder and os.path.exists(music_folder):
            self.load_music_folder(music_folder, auto_play=False)

    @pyqtSlot(object)
    def _execute_qt_invoke(self, fn: Any) -> None:
        if callable(fn):
            try:
                fn()
            except Exception as e:
                print(f"[AudioEngine] Error en callback Qt: {e}")

    @staticmethod
    def _state_to_str(state: QMediaPlayer.PlaybackState) -> str:
        return {
            QMediaPlayer.PlaybackState.PlayingState: "Playing",
            QMediaPlayer.PlaybackState.PausedState: "Paused",
        }.get(state, "Stopped")

    def _rebuild_path_index(self) -> None:
        mapping: Dict[str, int] = {}
        for i, track in enumerate(self.playlist):
            p = track.get("file_path") or track.get("path")
            if p:
                mapping[p] = i
        self._path_to_index = mapping

    @property
    def current_track(self) -> Optional[Dict[str, Any]]:
        """Devuelve el diccionario de metadatos de la pista actualmente cargada o en reproducción."""
        if self.playlist and 0 <= self.current_index < len(self.playlist):
            track = dict(self.playlist[self.current_index])
            if self.current_metadata:
                track.update(self.current_metadata)
            return track
        if self.current_metadata:
            return dict(self.current_metadata)
        return None

    @pyqtSlot()
    def refresh(self) -> None:
        """Sincroniza metadatos y estado actual de reproducción con la UI."""
        if self.playlist and 0 <= self.current_index < len(self.playlist):
            self.metadata_changed.emit(self.current_metadata)
            self.playback_status_changed.emit(self._state_to_str(self.player.playbackState()))
            self.volume_changed.emit(self.audio_output.volume())
            self.loop_status_changed.emit(self.loop_status)
            self.shuffle_status_changed.emit(self.is_shuffle)
            self.playlist_updated.emit(self.playlist)
        else:
            self.scan_services()

    @pyqtSlot()
    def scan_services(self) -> None:
        """Alias de compatibilidad con MPRIS que refresca la biblioteca actual."""
        music_folder = self.config.get("music_folder", "")
        if music_folder and os.path.exists(music_folder):
            self.load_music_folder(music_folder, auto_play=False)
        else:
            self.player_available.emit(True, "Reproductor Nativo (Sin carpeta configurada)")

    @pyqtSlot(str)
    def load_music_folder(self, folder_path: str, auto_play: bool = False) -> None:
        """Escanea una carpeta local y enriquece los metadatos en segundo plano."""
        if not folder_path or not os.path.exists(folder_path):
            return

        self.config.set("music_folder", folder_path)
        raw_tracks = scan_music_folder_fast(folder_path)
        sort_key = self.config.get("library_sort_order", "recent")
        self.playlist = sort_tracks(raw_tracks, sort_key)
        self._rebuild_path_index()
        self._rebuild_shuffle_indices()
        self.playlist_updated.emit(self.playlist)
        self.player_available.emit(True, f"Nativo ({len(self.playlist)} canciones)")
        self.shuffle_status_changed.emit(self.is_shuffle)
        self.loop_status_changed.emit(self.loop_status)

        if self.playlist:
            if self.current_index >= len(self.playlist):
                self.current_index = 0
            self._load_track(self.current_index, auto_play=auto_play)
        else:
            self.current_metadata = {}
            self.metadata_changed.emit({})
            self.playback_status_changed.emit("Stopped")

        if self.scanner_thread and self.scanner_thread.isRunning():
            self.scanner_thread.requestInterruption()
            self.scanner_thread.quit()
            self.scanner_thread.wait(1500)

        self.scanner_thread = LibraryScannerThread(folder_path, self)
        self.scanner_thread.metadata_updated.connect(self._on_metadata_item_updated)
        self.scanner_thread.scan_completed.connect(self._on_scan_completed)
        self.scanner_thread.start()

    @pyqtSlot()
    def stop_scanner(self) -> None:
        """Detiene de forma limpia el hilo secundario de escaneo."""
        if self.scanner_thread and self.scanner_thread.isRunning():
            self.scanner_thread.requestInterruption()
            self.scanner_thread.quit()
            self.scanner_thread.wait(1500)

    def _flush_current_index(self) -> None:
        """Persiste en disco el índice actual tras agrupar cambios rápidos de pista."""
        self.config.set("current_index", self.current_index)

    def _apply_adaptive_dsp(self, quality: AudioQualityInfo) -> None:
        """Aplica la cadena DSP automática en caliente (0 ms, sin corte) según calidad × salida."""
        self._current_quality = quality
        if not self._using_mpv or not hasattr(self.player, "set_audio_filters"):
            return
        try:
            af_chain = build_mpv_af_chain(quality, self.output_monitor.device_type)
            self.player.set_audio_filters(af_chain)
        except Exception as e:
            print(f"[AudioEngine] Error aplicando DSP adaptativo: {e}")

    @pyqtSlot(str, str)
    def _on_output_device_changed(self, device_type: str, device_name: str) -> None:
        """Re-adapta el DSP en vivo y mantiene el audio fluido al cambiar parlantes, Bluetooth o cable."""
        if self._using_mpv:
            try:
                if hasattr(self.player, "_set_prop_str"):
                    self.player._set_prop_str("audio-device", "auto")
            except Exception:
                pass
            self._apply_adaptive_dsp(self._current_quality)
        else:
            try:
                was_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                pos_ms = int(self.player.position()) if was_playing else 0
                default_dev = QMediaDevices.defaultAudioOutput()
                if default_dev and not default_dev.isNull() and hasattr(self.audio_output, "setDevice"):
                    self.audio_output.setDevice(default_dev)
                if was_playing and self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    if pos_ms > 0:
                        self.player.setPosition(pos_ms)
                    self.player.play()
            except Exception:
                pass

    def _schedule_track_dsp(self, file_path: str, track_meta: Dict[str, Any]) -> None:
        """Analiza calidad de la pista sin bloquear la UI y adapta el DSP en vivo."""
        self._dsp_track_gen += 1
        gen = self._dsp_track_gen

        # Si los metadatos ya traen calidad o es lossless evidente por extensión, aplicar al instante (0 ms)
        pre_tier = str(track_meta.get("audio_quality_tier") or "").strip().lower()
        ext = os.path.splitext(str(file_path or "").split("?")[0])[1].lower()
        if pre_tier in ("low", "standard", "high", "lossless"):
            quick_q = analyze_track_audio_quality(file_path, track_meta)
            self._apply_adaptive_dsp(quick_q)
            return

        # Aplicar perfil seguro inicial de inmediato y refinar en hilo daemon (~1-2ms después)
        initial_tier = "lossless" if ext in (".flac", ".wav", ".alac", ".aiff", ".aif") else "standard"
        self._apply_adaptive_dsp(
            AudioQualityInfo(
                tier=initial_tier,
                bitrate_kbps=int(track_meta.get("bitrate_kbps") or 0),
                sample_rate=int(track_meta.get("sample_rate") or 44100),
                channels=int(track_meta.get("channels") or 2),
                codec=ext.lstrip(".") or "audio",
            )
        )

        if not file_path or file_path.startswith("http://") or file_path.startswith("https://"):
            return

        meta_copy = dict(track_meta)

        def _worker() -> None:
            try:
                q_info = analyze_track_audio_quality(file_path, meta_copy)
                def _apply() -> None:
                    if gen == self._dsp_track_gen:
                        if 0 <= self.current_index < len(self.playlist):
                            curr = self.playlist[self.current_index]
                            if (curr.get("file_path") or "") == file_path:
                                curr["bitrate_kbps"] = q_info.bitrate_kbps
                                curr["sample_rate"] = q_info.sample_rate
                                curr["channels"] = q_info.channels
                                curr["audio_quality_tier"] = q_info.tier
                                if q_info.replaygain_db is not None:
                                    curr["replaygain_db"] = q_info.replaygain_db
                        self._apply_adaptive_dsp(q_info)
                self._qt_invoke.emit(_apply)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    @pyqtSlot()
    def shutdown(self) -> None:
        """Cierre ordenado de los recursos del motor de audio y persistencia."""
        if self._save_index_timer.isActive():
            self._save_index_timer.stop()
            self._flush_current_index()
        self.stop_scanner()
        if hasattr(self.player, "shutdown"):
            try:
                self.player.shutdown()
            except Exception as e:
                print(f"[AudioEngine] Error cerrando backend de audio: {e}")
        try:
            self.db.shutdown(timeout=3.0)
        except Exception as e:
            print(f"[AudioEngine] Error cerrando base de datos: {e}")

    @pyqtSlot(int, dict)
    def _on_metadata_item_updated(self, idx: int, meta: dict) -> None:
        if not meta:
            return
        target_path = meta.get("file_path") or meta.get("path")
        if target_path:
            pos = self._path_to_index.get(target_path)
            if pos is not None and 0 <= pos < len(self.playlist):
                track = self.playlist[pos]
                if (track.get("file_path") or track.get("path")) == target_path:
                    track.update(meta)
                    if pos == self.current_index:
                        self.current_metadata = track
                        self.metadata_changed.emit(track)
                    return
            for i, track in enumerate(self.playlist):
                if (track.get("file_path") or track.get("path")) == target_path:
                    self._path_to_index[target_path] = i
                    track.update(meta)
                    if i == self.current_index:
                        self.current_metadata = track
                        self.metadata_changed.emit(track)
                    break
        elif 0 <= idx < len(self.playlist):
            self.playlist[idx].update(meta)
            if idx == self.current_index:
                self.current_metadata = self.playlist[idx]
                self.metadata_changed.emit(self.playlist[idx])

    @pyqtSlot(list)
    def _on_scan_completed(self, enriched_tracks: list) -> None:
        """Actualiza la lista de reproducción con los metadatos completos leídos en segundo plano."""
        if enriched_tracks:
            # Sincronización asíncrona por lotes en SQLite sin congelar el hilo principal
            if hasattr(self, "db") and self.db:
                self.db.batch_upsert_tracks_async(enriched_tracks)

            curr_track = self.playlist[self.current_index] if (self.playlist and 0 <= self.current_index < len(self.playlist)) else None
            sort_key = self.config.get("library_sort_order", "recent")
            self.playlist = sort_tracks(enriched_tracks, sort_key)
            self._rebuild_path_index()
            if curr_track:
                target_path = curr_track.get("file_path") or curr_track.get("path")
                target_id = curr_track.get("track_id")
                for i, t in enumerate(self.playlist):
                    if (target_path and (t.get("file_path") or t.get("path")) == target_path) or \
                       (target_id and t.get("track_id") == target_id):
                        self.current_index = i
                        self.config.set("current_index", i)
                        break
            self._rebuild_shuffle_indices()
            self.playlist_updated.emit(self.playlist)

    def _rebuild_shuffle_indices(self) -> None:
        count = len(self.playlist)
        if count <= 0:
            self.shuffled_indices = []
            return
        if self.is_shuffle and count > 1:
            indices = list(range(count))
            if 0 <= self.current_index < count:
                remaining = [i for i in indices if i != self.current_index]
                random.shuffle(remaining)
                self.shuffled_indices = [self.current_index] + remaining
            else:
                random.shuffle(indices)
                self.shuffled_indices = indices
        else:
            self.shuffled_indices = list(range(count))

    def _ensure_shuffle_indices(self) -> None:
        count = len(self.playlist)
        if len(self.shuffled_indices) != count or (count > 0 and set(self.shuffled_indices) != set(range(count))):
            self._rebuild_shuffle_indices()

    def get_active_queue_indices(self) -> List[int]:
        """Retorna el orden real de la lista en curso.
        - Aleatorio ON: canción actual primero (índice 0 visual) + todas las que siguen en orden aleatorio.
        - Aleatorio OFF: lista normal completa (0..N-1).
        """
        count = len(self.playlist)
        if count <= 0:
            return []
        if self.is_shuffle and count > 1:
            self._ensure_shuffle_indices()
            try:
                curr_pos = self.shuffled_indices.index(self.current_index)
            except ValueError:
                curr_pos = 0
            return list(self.shuffled_indices[curr_pos:])
        return list(range(count))

    def _enrich_track_async(self, index: int, file_path: str) -> None:
        """Lee metadatos/carátula faltantes en segundo plano sin bloquear el cambio inmediato de canción."""
        def _worker() -> None:
            try:
                from library_manager import read_track_metadata
                enriched = read_track_metadata(file_path)
                if not enriched:
                    return
                def _apply() -> None:
                    if 0 <= index < len(self.playlist) and (self.playlist[index].get("file_path") or "") == file_path:
                        self.playlist[index].update(enriched)
                        if self.current_index == index:
                            self.current_metadata = self.playlist[index]
                            self.metadata_changed.emit(self.current_metadata)
                self._qt_invoke.emit(_apply)
            except Exception as e:
                print(f"[AudioEngine] Error leyendo metadatos asíncronos de {file_path}: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    def _load_track(self, index: int, auto_play: bool = True) -> None:
        if not self.playlist or index < 0 or index >= len(self.playlist):
            return

        self.current_index = index
        self._last_pos_sec = -1
        self._playback_logged = False
        self._track_load_gen += 1
        self._stream_retry_count = 0
        self._local_eof_retry_count = 0
        track = self.playlist[index]
        file_path = track.get("file_path") or track.get("path") or ""

        is_url = file_path.startswith("http://") or file_path.startswith("https://")
        if is_url:
            self.current_metadata = track
            self._schedule_track_dsp(file_path, track)
            self.player.setSource(QUrl(file_path))
            if auto_play:
                self.player.play()
                self._mark_playback_started()
            self._save_index_timer.start()
            self.metadata_changed.emit(track)
        elif os.path.exists(file_path):
            self.current_metadata = track
            self._schedule_track_dsp(file_path, track)
            self.player.setSource(QUrl.fromLocalFile(file_path))
            if auto_play:
                self.player.play()
                self._mark_playback_started()
            self._save_index_timer.start()
            self.metadata_changed.emit(track)
            if not track.get("art_url") or track.get("artist") in ("Cargando metadatos...", "Artista desconocido"):
                self._enrich_track_async(index, file_path)
        else:
            print(f"[AudioEngine] Archivo o recurso no encontrado: {file_path}")

    def add_track(self, track_meta: Dict[str, Any], play_now: bool = True) -> int:
        """Añade una pista a la lista de reproducción y opcionalmente la reproduce de inmediato."""
        if not isinstance(self.playlist, list):
            self.playlist = []
        if isinstance(track_meta, dict):
            if "added_at" not in track_meta:
                track_meta["added_at"] = time.time()
            fp = track_meta.get("file_path") or track_meta.get("path") or ""
            if fp and os.path.exists(fp) and "file_mtime" not in track_meta:
                try:
                    st = os.stat(fp)
                    track_meta["file_mtime"] = max(st.st_mtime, st.st_ctime)
                except Exception:
                    pass
        self.playlist.append(track_meta)
        new_index = len(self.playlist) - 1
        fp_key = track_meta.get("file_path") or track_meta.get("path") if isinstance(track_meta, dict) else ""
        if fp_key:
            self._path_to_index[fp_key] = new_index
        self._rebuild_shuffle_indices()

        # Registrar en base de datos de forma asíncrona para nunca bloquear el hilo GUI
        if hasattr(self, "db") and self.db and track_meta:
            try:
                self.db.enqueue_write(self.db.upsert_or_migrate_track, dict(track_meta))
            except Exception as e:
                print(f"[AudioEngine] Error encolando pista en DB: {e}")

        self.playlist_updated.emit(self.playlist)
        if play_now:
            self.play_index(new_index)
        return new_index

    def get_playback_status(self) -> str:
        """Devuelve el estado de reproducción actual en formato MPRIS ('Playing', 'Paused', 'Stopped')."""
        return self._state_to_str(self.player.playbackState())

    @pyqtSlot(str, str)
    def dispatch_media_action(self, action: str, source: str = "os") -> None:
        """Despacha comandos de teclas multimedia deduplicando entregas dobles entre SO (MPRIS2/SMTC) y Qt."""
        act = (action or "").strip().lower()
        src = (source or "os").strip().lower()
        group_map = {
            "play": "transport_play",
            "pause": "transport_play",
            "play_pause": "transport_play",
            "next": "next",
            "previous": "previous",
            "stop": "stop",
            "fast_forward": "fast_forward",
            "rewind": "rewind",
            "cycle_loop": "cycle_loop",
            "toggle_shuffle": "toggle_shuffle",
        }
        group = group_map.get(act)
        if not group:
            return

        now = time.monotonic()
        last_src, last_group, last_ts = self._last_media_cmd
        # Solo suprime el duplicado si proviene de una fuente DISTINTA (ej. MPRIS2 + Qt KeyPress)
        # para el mismo evento físico dentro de una ventana corta (<250ms).
        if last_src and last_src != src and last_group == group and (now - last_ts) < 0.25:
            return

        self._last_media_cmd = (src, group, now)

        if act == "play":
            self.play()
        elif act == "pause":
            self.pause()
        elif act == "play_pause":
            self.play_pause()
        elif act == "stop":
            self.stop()
        elif act == "next":
            self.next()
        elif act == "previous":
            self.previous()
        elif act == "fast_forward":
            self.seek_relative(5)
        elif act == "rewind":
            self.seek_relative(-5)
        elif act == "cycle_loop":
            self.cycle_loop_status()
        elif act == "toggle_shuffle":
            self.toggle_shuffle()

    @pyqtSlot()
    def play_pause(self) -> None:
        if callable(self.remote_output_interceptor) and self.remote_output_interceptor("play_pause", {}):
            return
        if not self.playlist:
            music_folder = self.config.get("music_folder", "")
            if music_folder:
                self.load_music_folder(music_folder, auto_play=True)
            return

        state = self.player.playbackState()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        elif self.player.mediaStatus() == QMediaPlayer.MediaStatus.NoMedia:
            self._load_track(self.current_index, auto_play=True)
        else:
            self.player.play()

    @pyqtSlot()
    def play(self) -> None:
        if callable(self.remote_output_interceptor) and self.remote_output_interceptor("play", {}):
            return
        if not self.playlist:
            music_folder = self.config.get("music_folder", "")
            if music_folder:
                self.load_music_folder(music_folder, auto_play=True)
            return

        state = self.player.playbackState()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            return
        if self.player.mediaStatus() == QMediaPlayer.MediaStatus.NoMedia:
            self._load_track(self.current_index, auto_play=True)
        else:
            self.player.play()

    @pyqtSlot()
    def pause(self) -> None:
        if callable(self.remote_output_interceptor) and self.remote_output_interceptor("pause", {}):
            return
        self.player.pause()

    @pyqtSlot()
    def stop(self) -> None:
        if callable(self.remote_output_interceptor) and self.remote_output_interceptor("stop", {}):
            return
        self.player.stop()

    @pyqtSlot()
    def next(self) -> None:
        if callable(self.remote_output_interceptor) and self.remote_output_interceptor("next", {}):
            return
        if not self.playlist:
            return

        count = len(self.playlist)
        if self.is_shuffle and count > 1:
            self._ensure_shuffle_indices()
            try:
                curr_shuf_pos = self.shuffled_indices.index(self.current_index)
                next_index = self.shuffled_indices[(curr_shuf_pos + 1) % count]
            except ValueError:
                remaining = [i for i in range(count) if i != self.current_index]
                next_index = random.choice(remaining) if remaining else 0
        else:
            next_index = (self.current_index + 1) % count
        self._load_track(next_index, auto_play=True)

    @pyqtSlot()
    def previous(self) -> None:
        if callable(self.remote_output_interceptor) and self.remote_output_interceptor("previous", {}):
            return
        if not self.playlist:
            return

        if self.player.position() > 3000:
            self.player.setPosition(0)
            return

        count = len(self.playlist)
        if self.is_shuffle and count > 1:
            self._ensure_shuffle_indices()
            try:
                curr_shuf_pos = self.shuffled_indices.index(self.current_index)
                prev_index = self.shuffled_indices[(curr_shuf_pos - 1 + count) % count]
            except ValueError:
                remaining = [i for i in range(count) if i != self.current_index]
                prev_index = random.choice(remaining) if remaining else 0
        else:
            prev_index = (self.current_index - 1 + count) % count
        self._load_track(prev_index, auto_play=True)

    @pyqtSlot(int)
    def play_index(self, index: int, keep_shuffle_order: bool = False) -> None:
        if 0 <= index < len(self.playlist):
            self.current_index = index
            if self.is_shuffle and len(self.playlist) > 1:
                if keep_shuffle_order:
                    self._ensure_shuffle_indices()
                else:
                    remaining = [i for i in range(len(self.playlist)) if i != index]
                    random.shuffle(remaining)
                    self.shuffled_indices = [index] + remaining
            if callable(self.remote_output_interceptor) and self.remote_output_interceptor("play_index", {"index": index}):
                self.config.set("current_index", index)
                self.current_metadata = dict(self.playlist[index])
                self.metadata_changed.emit(self.current_metadata)
                return
            self._load_track(index, auto_play=True)

    @pyqtSlot(str)
    def apply_sort(self, sort_key: str) -> None:
        """Aplica un criterio de ordenación a la lista de reproducción activa sin cortar la música."""
        if not self.playlist or not sort_key:
            return
        curr_track = self.playlist[self.current_index] if (0 <= self.current_index < len(self.playlist)) else None
        self.playlist = sort_tracks(self.playlist, sort_key)
        if curr_track:
            target_path = curr_track.get("file_path") or curr_track.get("path")
            target_id = curr_track.get("track_id")
            for idx, t in enumerate(self.playlist):
                if (target_path and (t.get("file_path") or t.get("path")) == target_path) or \
                   (target_id and t.get("track_id") == target_id):
                    self.current_index = idx
                    self.config.set("current_index", idx)
                    break
        self.config.set("library_sort_order", sort_key)
        self._rebuild_shuffle_indices()
        self.playlist_updated.emit(self.playlist)

    @pyqtSlot(list, int, bool)
    def set_playlist(self, tracks: List[Dict[str, Any]], start_index: int = 0, auto_play: bool = True) -> None:
        """Establece una lista de reproducción explícita (ej. lista personalizada, filtrada u ordenada)."""
        if not tracks:
            return
        self.playlist = list(tracks)
        self.current_index = max(0, min(start_index, len(self.playlist) - 1))
        self.config.set("current_index", self.current_index)
        self._rebuild_shuffle_indices()
        self.playlist_updated.emit(self.playlist)
        if auto_play:
            self._load_track(self.current_index, auto_play=True)

    def insert_next(self, track_meta: Dict[str, Any]) -> None:
        """Inserta una pista en la cola de reproducción justo después de la actual."""
        if not isinstance(self.playlist, list):
            self.playlist = []
        insert_pos = (
            self.current_index + 1
            if (0 <= self.current_index < len(self.playlist))
            else len(self.playlist)
        )
        was_shuffle = self.is_shuffle and len(self.shuffled_indices) == len(self.playlist)
        self.playlist.insert(insert_pos, track_meta)
        if was_shuffle:
            # Desplazar índices >= insert_pos y colocar la pista justo después de la actual en la cola aleatoria
            shifted = [i + 1 if i >= insert_pos else i for i in self.shuffled_indices]
            try:
                cur_shuf_pos = shifted.index(self.current_index)
                shifted.insert(cur_shuf_pos + 1, insert_pos)
            except ValueError:
                shifted.insert(0, insert_pos)
            self.shuffled_indices = shifted
        else:
            self._rebuild_shuffle_indices()
        self.playlist_updated.emit(self.playlist)

    def remove_track_at(self, index: int) -> None:
        """Remueve una canción de la cola activa en memoria."""
        if not isinstance(self.playlist, list) or index < 0 or index >= len(self.playlist):
            return
        was_shuffle = self.is_shuffle and len(self.shuffled_indices) == len(self.playlist)
        self.playlist.pop(index)
        if was_shuffle:
            self.shuffled_indices = [
                (i - 1 if i > index else i)
                for i in self.shuffled_indices
                if i != index
            ]
        if index < self.current_index:
            self.current_index -= 1
        elif index == self.current_index:
            if self.playlist:
                self.current_index = min(self.current_index, len(self.playlist) - 1)
                self._load_track(self.current_index, auto_play=True)
            else:
                self.current_index = -1
                self.stop()
        if not was_shuffle:
            self._rebuild_shuffle_indices()
        self.playlist_updated.emit(self.playlist)

    @pyqtSlot(int)
    def set_position(self, target_sec: int) -> None:
        if callable(self.remote_output_interceptor) and self.remote_output_interceptor("seek", {"position_ms": max(0, target_sec * 1000)}):
            return
        self._last_pos_sec = -1
        self.player.setPosition(max(0, target_sec * 1000))

    @pyqtSlot(int)
    def seek_relative(self, offset_sec: int) -> None:
        """Avanza o retrocede de forma relativa en la pista actual (segundos)."""
        if callable(self.remote_output_interceptor) and self.remote_output_interceptor("seek_relative", {"offset_sec": offset_sec}):
            return
        current_ms = self.player.position()
        target_ms = max(0, min(self.player.duration(), current_ms + offset_sec * 1000))
        self._last_pos_sec = -1
        self.player.setPosition(target_ms)

    @pyqtSlot(float)
    def set_volume(self, volume: float) -> None:
        vol = max(0.0, min(1.0, volume))
        self.audio_output.setVolume(vol)
        self.config.set("volume", vol)
        self.volume_changed.emit(vol)

    @pyqtSlot(str)
    def set_loop_status(self, status: str) -> None:
        normalized = {
            "none": "None",
            "playlist": "Playlist",
            "track": "Track",
        }.get((status or "").strip().lower())
        if normalized and normalized != self.loop_status:
            self.loop_status = normalized
            self.config.set("loop_mode", self.loop_status)
            self.loop_status_changed.emit(self.loop_status)

    @pyqtSlot()
    def cycle_loop_status(self) -> None:
        self.loop_status = {
            "None": "Playlist",
            "Playlist": "Track",
            "Track": "None",
        }.get(self.loop_status, "None")
        self.config.set("loop_mode", self.loop_status)
        self.loop_status_changed.emit(self.loop_status)

    @pyqtSlot(bool)
    def set_shuffle(self, enable: bool) -> None:
        if self.is_shuffle != enable:
            self.is_shuffle = enable
            self._rebuild_shuffle_indices()
            self.config.set("shuffle", self.is_shuffle)
            self.shuffle_status_changed.emit(self.is_shuffle)

    @pyqtSlot()
    def toggle_shuffle(self) -> None:
        self.is_shuffle = not self.is_shuffle
        self._rebuild_shuffle_indices()
        self.config.set("shuffle", self.is_shuffle)
        self.shuffle_status_changed.emit(self.is_shuffle)

    def _mark_playback_started(self, force_relog: bool = False) -> None:
        """Registra el conteo inmediatamente al empezar a reproducirse la pista (manual, auto-avance, aleatorio o repetida)."""
        if not self.current_metadata:
            return
        if self._playback_logged and not force_relog:
            return
        fpath = self.current_metadata.get("file_path") or self.current_metadata.get("path") or ""
        if not fpath:
            return

        now = time.monotonic()
        last_key, last_ts = self._last_logged_key_ts
        if not force_relog and last_key == fpath and (now - last_ts) < 2.0:
            self._playback_logged = True
            return

        self._playback_logged = True
        self._last_logged_key_ts = (fpath, now)

        # Actualizar contador en memoria inmediatamente para mantener sincronizado el estado/remote
        new_count = int(self.current_metadata.get("play_count") or 0) + 1
        self.current_metadata["play_count"] = new_count
        if 0 <= self.current_index < len(self.playlist):
            item = self.playlist[self.current_index]
            if item is not self.current_metadata and (item.get("file_path") or item.get("path") or "") == fpath:
                item["play_count"] = int(item.get("play_count") or 0) + 1

        meta_snapshot = dict(self.current_metadata)
        self._record_playback_async(meta_snapshot)
        self.playback_recorded.emit(meta_snapshot)

    @pyqtSlot('qint64')
    def _on_position_changed(self, pos_ms: int) -> None:
        self.position_ms_changed.emit(max(0, int(pos_ms)))
        pos_sec = max(0, pos_ms // 1000)
        if pos_sec == self._last_pos_sec:
            return
        self._last_pos_sec = pos_sec
        length_sec = self.current_metadata.get("length_sec", max(0, self.player.duration() // 1000))
        self.position_changed.emit(pos_sec, length_sec)

        # Respaldo inmediato si la reproducción ya comenzó y aún no se había marcado
        if (
            not self._playback_logged
            and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            and self.current_metadata
        ):
            self._mark_playback_started()

    def _record_playback_async(self, track_meta: dict) -> None:
        """Despacha el guardado en la cola persistente del DatabaseManager."""
        if not track_meta:
            return
        self.db.record_playback_async(track_meta)

    @pyqtSlot('qint64')
    def _on_duration_changed(self, dur_ms: int) -> None:
        dur_sec = max(0, dur_ms // 1000)
        if self.current_metadata:
            self.current_metadata["length_sec"] = dur_sec
        self.position_changed.emit(max(0, self.player.position() // 1000), dur_sec)

    @pyqtSlot(QMediaPlayer.PlaybackState)
    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        status_str = self._state_to_str(state)
        if state == QMediaPlayer.PlaybackState.PlayingState and not self._playback_logged and self.current_metadata:
            self._mark_playback_started()
        self.playback_status_changed.emit(status_str)

    @pyqtSlot(QMediaPlayer.Error, str)
    def _on_player_error(self, error: QMediaPlayer.Error, error_string: str) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        print(f"[AudioEngine] QMediaPlayer Error ({error}): {error_string}")
        if self.current_metadata and (self.current_metadata.get("is_online_stream") or str(self.current_metadata.get("file_path", "")).startswith("http")):
            curr_pos = max(0, self.player.position())
            expected_gen = self._track_load_gen
            if self._stream_retry_count < 3:
                self._stream_retry_count += 1
                QTimer.singleShot(
                    1200,
                    lambda g=expected_gen, p=curr_pos: self._resume_stream_at(p, g) if g == self._track_load_gen else None,
                )

    def _resume_stream_at(self, pos_ms: int, expected_gen: Optional[int] = None) -> None:
        """Reanuda la reproducción de un stream online tras desconexión de red o término abrupto de conexión."""
        if not self.current_metadata:
            return
        gen = self._track_load_gen if expected_gen is None else expected_gen
        source_url = self.current_metadata.get("source_url") or self.current_metadata.get("file_path")
        if not source_url:
            return

        def _worker() -> None:
            try:
                from online_stream_manager import extract_online_stream_info
                fresh_meta = extract_online_stream_info(source_url)
                fresh_stream_url = fresh_meta.get("file_path")
                if fresh_stream_url:
                    def _apply() -> None:
                        if gen != self._track_load_gen or not self.current_metadata:
                            return
                        self.current_metadata["file_path"] = fresh_stream_url
                        self.player.setSource(QUrl(fresh_stream_url))
                        self.player.setPosition(pos_ms)
                        self.player.play()
                    self._qt_invoke.emit(_apply)
            except Exception as e:
                print(f"[AudioEngine] Error reanudando stream: {e}")
                def _schedule_fallback() -> None:
                    if gen != self._track_load_gen:
                        return
                    QTimer.singleShot(
                        500,
                        lambda: (self.player.setPosition(pos_ms), self.player.play()) if gen == self._track_load_gen else None,
                    )
                self._qt_invoke.emit(_schedule_fallback)

        threading.Thread(target=_worker, daemon=True).start()

    @pyqtSlot(QMediaPlayer.MediaStatus)
    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            curr_pos_ms = self.player.position()
            track_dur_ms = self.player.duration()
            if track_dur_ms <= 0 and self.current_metadata:
                track_dur_ms = int(self.current_metadata.get("length_sec", 0)) * 1000

            is_online = bool(
                self.current_metadata and (
                    self.current_metadata.get("is_online_stream") or
                    str(self.current_metadata.get("file_path", "")).startswith("http")
                )
            )

            # Comprobar si realmente terminó la pista o si fue un corte prematuro
            # (si duraba más de 15 segundos y terminó con más de 4 segundos de antelación)
            if track_dur_ms > 15000 and curr_pos_ms < (track_dur_ms - 4000):
                if is_online:
                    if self._stream_retry_count < 4:
                        self._stream_retry_count += 1
                        print(f"[AudioEngine] Stream interrumpido en {curr_pos_ms // 1000}s de {track_dur_ms // 1000}s. Reanudando...")
                        self._resume_stream_at(curr_pos_ms, self._track_load_gen)
                        return
                    else:
                        print("[AudioEngine] Se superaron los reintentos de stream.")
                        self._stream_retry_count = 0
                else:
                    if curr_pos_ms < (track_dur_ms * 0.90) and self._local_eof_retry_count < 2:
                        self._local_eof_retry_count += 1
                        print(f"[AudioEngine] Archivo cortado prematuramente en {curr_pos_ms // 1000}s de {track_dur_ms // 1000}s. Reintentando ({self._local_eof_retry_count}/2)...")
                        self.player.setPosition(curr_pos_ms)
                        self.player.play()
                        return

            self._stream_retry_count = 0
            self._local_eof_retry_count = 0

            if self.loop_status == "Track":
                self._playback_logged = False
                self._last_pos_sec = -1
                self.player.setPosition(0)
                self.player.play()
                self._mark_playback_started(force_relog=True)
            elif self.loop_status == "Playlist":
                self.next()
            elif self.is_shuffle:
                count = len(self.playlist)
                self._ensure_shuffle_indices()
                try:
                    curr_shuf_pos = self.shuffled_indices.index(self.current_index)
                    if curr_shuf_pos + 1 < count:
                        self.next()
                    else:
                        self.stop()
                except ValueError:
                    self.next()
            elif (self.current_index + 1 < len(self.playlist)):
                self.next()
            else:
                self.stop()
