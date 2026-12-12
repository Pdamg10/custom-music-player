"""Servidor de integración con System Media Transport Controls (SMTC) de Windows 10/11 para PyQt6."""

import asyncio
import os
import queue
import sys
import urllib.parse
from typing import Any, Dict, Optional

from PyQt6.QtCore import QMetaObject, QObject, QThread, QTimer, Qt, Q_ARG, pyqtSignal, pyqtSlot

HAS_WINSDK = False
try:
    if sys.platform == "win32":
        import winsdk.windows.media as wmedia
        import winsdk.windows.storage as wstorage
        import winsdk.windows.storage.streams as wstreams
        HAS_WINSDK = True
except ImportError:
    HAS_WINSDK = False


def get_smtc_for_hwnd(hwnd: int) -> Optional[Any]:
    """Obtiene la instancia de SystemMediaTransportControls para un HWND Win32 vía ISystemMediaTransportControlsInterop."""
    if sys.platform != "win32" or not HAS_WINSDK:
        return None

    try:
        import ctypes
        from ctypes import (
            HRESULT,
            POINTER,
            Structure,
            WINFUNCTYPE,
            byref,
            c_uint8,
            c_uint16,
            c_uint32,
            c_void_p,
            cast,
            wintypes,
        )

        # Constantes HRESULT COM/WinRT estándar
        S_OK = 0x00000000
        S_FALSE = 0x00000001
        RPC_E_CHANGED_MODE = 0x80010106

        class GUID(Structure):
            _fields_ = [
                ("Data1", c_uint32),
                ("Data2", c_uint16),
                ("Data3", c_uint16),
                ("Data4", c_uint8 * 8),
            ]

            def __repr__(self) -> str:
                return f"{{{self.Data1:08X}-{self.Data2:04X}-{self.Data3:04X}-{bytes(self.Data4).hex()}}}"

        # IID_ISystemMediaTransportControlsInterop: {74871768-00BC-4024-8EEF-9C4DC2A0AE63}
        IID_ISystemMediaTransportControlsInterop = GUID(
            0x74871768,
            0x00BC,
            0x4024,
            (c_uint8 * 8)(0x8E, 0xEF, 0x9C, 0x4D, 0xC2, 0xA0, 0xAE, 0x63),
        )

        # IID_ISystemMediaTransportControls: {99FA124B-DD32-4766-95BA-2352949F4040}
        IID_ISystemMediaTransportControls = GUID(
            0x99FA124B,
            0xDD32,
            0x4766,
            (c_uint8 * 8)(0x95, 0xBA, 0x23, 0x52, 0x94, 0x9F, 0x40, 0x40),
        )

        try:
            combase = ctypes.windll.combase
        except Exception:
            combase = ctypes.windll.ole32

        # Manejo no-destructivo del apartamento COM en el hilo principal de Qt
        RO_INIT_MULTITHREADED = 1
        if hasattr(combase, "RoInitialize"):
            hr_init = combase.RoInitialize(RO_INIT_MULTITHREADED)
            hr_init_u = hr_init & 0xFFFFFFFF
            if hr_init_u not in (S_OK, S_FALSE, RPC_E_CHANGED_MODE):
                print(f"[WindowsMediaServer] Advertencia: RoInitialize devolvió hr=0x{hr_init_u:08X}")
            # Si hr_init_u == RPC_E_CHANGED_MODE, Qt ya inicializó el hilo como STA,
            # lo cual es el comportamiento normal y válido para llamadas WinRT/COM.
        else:
            ctypes.windll.ole32.CoInitialize(None)

        class HSTRING_HEADER(Structure):
            _fields_ = [("Reserved", c_void_p * 4)]

        hstring = c_void_p()
        hstring_header = HSTRING_HEADER()
        class_name = "Windows.Media.SystemMediaTransportControls"

        if hasattr(combase, "WindowsCreateStringReference"):
            hr = combase.WindowsCreateStringReference(
                ctypes.c_wchar_p(class_name),
                ctypes.c_uint32(len(class_name)),
                byref(hstring_header),
                byref(hstring),
            )
        else:
            hr = combase.WindowsCreateString(
                ctypes.c_wchar_p(class_name),
                ctypes.c_uint32(len(class_name)),
                byref(hstring),
            )

        if hr != 0 or not hstring:
            print(f"[WindowsMediaServer] Error creando HSTRING para SMTC (hr=0x{hr & 0xFFFFFFFF:08X})")
            return None

        factory_ptr = c_void_p()
        hr = combase.RoGetActivationFactory(
            hstring,
            byref(IID_ISystemMediaTransportControlsInterop),
            byref(factory_ptr),
        )

        if hasattr(combase, "WindowsDeleteString") and not hasattr(combase, "WindowsCreateStringReference"):
            combase.WindowsDeleteString(hstring)

        if hr != 0 or not factory_ptr.value:
            print(f"[WindowsMediaServer] Error en RoGetActivationFactory para SMTC Interop (hr=0x{hr & 0xFFFFFFFF:08X})")
            return None

        # VTable de ISystemMediaTransportControlsInterop (hereda de IInspectable -> IUnknown):
        # 0: QueryInterface, 1: AddRef, 2: Release
        # 3: GetIids, 4: GetRuntimeClassName, 5: GetTrustLevel
        # 6: GetForWindow(HWND, REFIID, void**)
        vtable = cast(factory_ptr, POINTER(POINTER(c_void_p))).contents

        RELEASE_PROTO = WINFUNCTYPE(c_uint32, c_void_p)
        release_factory = RELEASE_PROTO(vtable[2])

        GET_FOR_WINDOW_PROTO = WINFUNCTYPE(
            HRESULT,
            c_void_p,
            wintypes.HWND,
            POINTER(GUID),
            POINTER(c_void_p),
        )
        get_for_window = GET_FOR_WINDOW_PROTO(vtable[6])

        smtc_raw_ptr = c_void_p()
        hr_get = get_for_window(
            factory_ptr,
            wintypes.HWND(hwnd),
            byref(IID_ISystemMediaTransportControls),
            byref(smtc_raw_ptr),
        )

        # Liberar el puntero del Activation Factory COM (vtable[2] Release)
        release_factory(factory_ptr)

        if hr_get != 0 or not smtc_raw_ptr.value:
            print(f"[WindowsMediaServer] Error en ISystemMediaTransportControlsInterop::GetForWindow (hr=0x{hr_get & 0xFFFFFFFF:08X})")
            return None

        # =========================================================================
        # GESTIÓN DE REFERENCIA Y ENVOLTURA ROBUSTA DEL PUNTERO COM (winsdk / PyWinRT)
        # =========================================================================
        # Nota de ciclo de vida COM:
        # GetForWindow entrega un puntero COM con refcount=1. Al envolverse en el objeto
        # Python de winsdk/PyWinRT, la capa C++ adopta la interfaz (llamando a Release
        # en su destructor cuando el objeto Python es recolectado por el GC).
        # Por lo tanto, no se debe llamar a Release() manual adicional sobre smtc_raw_ptr
        # para evitar una doble liberación (Double Free / Corrupción de Heap).
        # =========================================================================
        import winsdk.windows.media as wmedia
        smtc = None

        # 1. Probar _from_abi si existe (método canónico PyWinRT para punteros ABI crudos)
        if hasattr(wmedia.SystemMediaTransportControls, "_from_abi"):
            try:
                smtc = wmedia.SystemMediaTransportControls._from_abi(smtc_raw_ptr.value)
            except Exception as e:
                print(f"[WindowsMediaServer] _from_abi(int) no disponible o falló: {e}")

        # 2. Probar _from con el valor numérico del puntero (int)
        if smtc is None and hasattr(wmedia.SystemMediaTransportControls, "_from"):
            try:
                smtc = wmedia.SystemMediaTransportControls._from(smtc_raw_ptr.value)
            except Exception as e:
                print(f"[WindowsMediaServer] _from(int) falló: {e}")

        # 3. Probar _from con el puntero c_void_p directo
        if smtc is None and hasattr(wmedia.SystemMediaTransportControls, "_from"):
            try:
                smtc = wmedia.SystemMediaTransportControls._from(smtc_raw_ptr)
            except Exception as e:
                print(f"[WindowsMediaServer] _from(c_void_p) falló: {e}")

        # 4. Probar envoltura mediante módulo _winrt si está cargado en el entorno
        if smtc is None:
            try:
                import _winrt
                if hasattr(_winrt, "wrap_instance"):
                    smtc = _winrt.wrap_instance(smtc_raw_ptr.value)
            except Exception as e:
                print(f"[WindowsMediaServer] _winrt.wrap_instance falló: {e}")

        if smtc is None:
            print("[WindowsMediaServer] Error crítico: No se pudo envolver el puntero COM nativo en SystemMediaTransportControls de winsdk.")
            return None

        return smtc

    except Exception as e:
        print(f"[WindowsMediaServer] Excepción al obtener SMTC vía Interop: {e}")
        return None


class SMTCArtworkWorker(QThread):
    """Hilo de trabajo secundario para la carga asíncrona de carátulas sin congelar la UI de PyQt6."""

    artwork_ready = pyqtSignal(str, object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._queue: queue.Queue = queue.Queue()
        self._running: bool = True

    def request_artwork(self, track_id: str, file_path: str) -> None:
        self._queue.put((track_id, file_path))

    def stop(self) -> None:
        self._running = False
        self._queue.put((None, None))
        self.wait(1000)

    def run(self) -> None:
        if sys.platform != "win32":
            return

        try:
            import ctypes
            ctypes.windll.ole32.CoInitialize(None)
        except Exception:
            pass

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        while self._running:
            try:
                track_id, file_path = self._queue.get(timeout=0.3)
            except queue.Empty:
                continue

            if not self._running or track_id is None:
                break

            # Descartar solicitudes intermedias si el usuario cambia rápidamente de canción
            while not self._queue.empty():
                try:
                    next_item = self._queue.get_nowait()
                    if next_item[0] is not None:
                        track_id, file_path = next_item
                    else:
                        self._running = False
                        break
                except queue.Empty:
                    break

            if not self._running or not file_path or not os.path.exists(file_path):
                continue

            try:
                import winsdk.windows.storage as wstorage
                import winsdk.windows.storage.streams as wstreams

                async def _load():
                    norm_path = os.path.abspath(file_path)
                    storage_file = await wstorage.StorageFile.get_file_from_path_async(norm_path)
                    return wstreams.RandomAccessStreamReference.create_from_file(storage_file)

                stream_ref = loop.run_until_complete(_load())
                if stream_ref and self._running:
                    self.artwork_ready.emit(track_id, stream_ref)
            except Exception as e:
                print(f"[WindowsMediaServer] Advertencia cargando carátula en background: {e}")

        try:
            loop.close()
            ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass


class WindowsMediaServer(QObject):
    """Servidor de integración con System Media Transport Controls (SMTC) de Windows."""

    metadata_changed = pyqtSignal(dict)
    playback_status_changed = pyqtSignal(str)
    position_changed = pyqtSignal(int, int)
    volume_changed = pyqtSignal(float)
    loop_status_changed = pyqtSignal(str)
    shuffle_status_changed = pyqtSignal(bool)

    def __init__(self, audio_engine: Any, window: Optional[QObject] = None, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.engine = audio_engine
        self.window = window
        self.smtc = None
        self.display_updater = None
        self._current_track_id: Optional[str] = None
        self._is_initialized = False
        self._pending_metadata: Optional[Dict[str, Any]] = None
        self._pending_status: Optional[str] = None

        self._art_worker = SMTCArtworkWorker(self)
        self._art_worker.artwork_ready.connect(self._on_artwork_loaded)
        if sys.platform == "win32" and HAS_WINSDK:
            self._art_worker.start()

        self.engine.playback_status_changed.connect(self._on_status_changed)
        self.engine.metadata_changed.connect(self._on_metadata_changed)
        self.engine.volume_changed.connect(self._on_volume_changed)
        if hasattr(self.engine, "position_changed"):
            self.engine.position_changed.connect(self._on_position_changed)
        if hasattr(self.engine, "loop_status_changed"):
            self.engine.loop_status_changed.connect(self._on_loop_changed)
        if hasattr(self.engine, "shuffle_status_changed"):
            self.engine.shuffle_status_changed.connect(self._on_shuffle_changed)

        if sys.platform == "win32":
            QTimer.singleShot(50, self._deferred_init)

    def _get_hwnd(self) -> Optional[int]:
        if self.window is None:
            return None
        try:
            wid = self.window.winId()
            return int(wid)
        except Exception as e:
            print(f"[WindowsMediaServer] Error obteniendo HWND de la ventana: {e}")
            return None

    def _deferred_init(self) -> None:
        if self._is_initialized or self.smtc is not None:
            return
        self._init_smtc()
        if not self.smtc:
            return

        # Sincronizar estado inicial automáticamente incluso si AudioEngine cargó antes de SMTC
        initial_meta = self._pending_metadata or getattr(self.engine, "current_metadata", None)
        self._pending_metadata = None
        if initial_meta:
            self._on_metadata_changed(initial_meta)

        initial_status = self._pending_status
        if not initial_status and hasattr(self.engine, "get_playback_status"):
            initial_status = self.engine.get_playback_status()
        self._pending_status = None
        if initial_status:
            self._on_status_changed(initial_status)

        self._on_loop_changed(str(getattr(self.engine, "loop_status", "None") or "None"))
        self._on_shuffle_changed(bool(getattr(self.engine, "is_shuffle", False)))

    def _init_smtc(self) -> None:
        if sys.platform != "win32":
            return
        if not HAS_WINSDK:
            print("[WindowsMediaServer] winsdk no disponible en el entorno. SMTC deshabilitado.")
            return

        hwnd = self._get_hwnd()
        if not hwnd:
            print("[WindowsMediaServer] HWND no disponible para inicializar SMTC.")
            return

        print(f"[WindowsMediaServer] Inicializando SMTC para HWND: 0x{hwnd:X}")
        try:
            self.smtc = get_smtc_for_hwnd(hwnd)
            if self.smtc:
                self.smtc.is_play_enabled = True
                self.smtc.is_pause_enabled = True
                self.smtc.is_next_enabled = True
                self.smtc.is_previous_enabled = True
                self.smtc.is_stop_enabled = True
                if hasattr(self.smtc, "is_fast_forward_enabled"):
                    self.smtc.is_fast_forward_enabled = True
                if hasattr(self.smtc, "is_rewind_enabled"):
                    self.smtc.is_rewind_enabled = True
                self.smtc.is_enabled = True
                self.smtc.add_button_pressed(self._on_button_pressed)
                if hasattr(self.smtc, "add_playback_position_change_requested"):
                    try:
                        self.smtc.add_playback_position_change_requested(self._on_position_change_requested)
                    except Exception:
                        pass
                if hasattr(self.smtc, "add_shuffle_enabled_change_requested"):
                    try:
                        self.smtc.add_shuffle_enabled_change_requested(self._on_shuffle_change_requested)
                    except Exception:
                        pass
                if hasattr(self.smtc, "add_auto_repeat_mode_change_requested"):
                    try:
                        self.smtc.add_auto_repeat_mode_change_requested(self._on_auto_repeat_change_requested)
                    except Exception:
                        pass
                self.display_updater = self.smtc.display_updater
                self._is_initialized = True
                print("[WindowsMediaServer] SMTC inicializado exitosamente mediante ISystemMediaTransportControlsInterop.")
            else:
                print("[WindowsMediaServer] Advertencia: No se pudo obtener SMTC vía ISystemMediaTransportControlsInterop.")
        except Exception as e:
            print(f"[WindowsMediaServer] Advertencia: Error inicializando SMTC en Windows: {e}")

    def _invoke_media_action(self, action: str) -> None:
        if hasattr(self.engine, "dispatch_media_action"):
            QMetaObject.invokeMethod(
                self.engine,
                "dispatch_media_action",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(str, action),
                Q_ARG(str, "os"),
            )
        else:
            QMetaObject.invokeMethod(self.engine, action, Qt.ConnectionType.QueuedConnection)

    def _on_button_pressed(self, sender: Any, args: Any) -> None:
        try:
            import winsdk.windows.media as wmedia
            btn = args.button
            btn_enum = wmedia.SystemMediaTransportControlsButton

            if btn == btn_enum.PLAY:
                self._invoke_media_action("play")
            elif btn == btn_enum.PAUSE:
                self._invoke_media_action("pause")
            elif btn == btn_enum.PLAY_PAUSE:
                self._invoke_media_action("play_pause")
            elif btn == btn_enum.NEXT:
                self._invoke_media_action("next")
            elif btn == btn_enum.PREVIOUS:
                self._invoke_media_action("previous")
            elif btn == btn_enum.STOP:
                self._invoke_media_action("stop")
            elif hasattr(btn_enum, "FAST_FORWARD") and btn == btn_enum.FAST_FORWARD:
                self._invoke_media_action("fast_forward")
            elif hasattr(btn_enum, "REWIND") and btn == btn_enum.REWIND:
                self._invoke_media_action("rewind")
        except Exception as e:
            print(f"[WindowsMediaServer] Error procesando botón en SMTC: {e}")

    def _on_position_change_requested(self, sender: Any, args: Any) -> None:
        try:
            pos_ticks = getattr(args.requested_playback_position, "duration", 0)
            pos_sec = max(0, int(pos_ticks // 10_000_000))
            QMetaObject.invokeMethod(
                self.engine,
                "set_position",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(int, pos_sec),
            )
        except Exception as e:
            print(f"[WindowsMediaServer] Error procesando seek en SMTC: {e}")

    def _on_shuffle_change_requested(self, sender: Any, args: Any) -> None:
        try:
            requested = bool(args.requested_shuffle_enabled)
            QMetaObject.invokeMethod(
                self.engine,
                "set_shuffle",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(bool, requested),
            )
        except Exception as e:
            print(f"[WindowsMediaServer] Error procesando shuffle en SMTC: {e}")

    def _on_auto_repeat_change_requested(self, sender: Any, args: Any) -> None:
        try:
            import winsdk.windows.media as wmedia
            mode_enum = wmedia.MediaPlaybackAutoRepeatMode
            req = args.requested_auto_repeat_mode
            mode_map = {
                mode_enum.NONE: "None",
                mode_enum.LIST: "Playlist",
                mode_enum.TRACK: "Track",
            }
            target = mode_map.get(req, "None")
            if hasattr(self.engine, "set_loop_status"):
                QMetaObject.invokeMethod(
                    self.engine,
                    "set_loop_status",
                    Qt.ConnectionType.QueuedConnection,
                    Q_ARG(str, target),
                )
        except Exception as e:
            print(f"[WindowsMediaServer] Error procesando repeat en SMTC: {e}")

    def _on_loop_changed(self, loop_status: str) -> None:
        self.loop_status_changed.emit(loop_status)
        if not self.smtc or not hasattr(self.smtc, "auto_repeat_mode"):
            return
        try:
            import winsdk.windows.media as wmedia
            mode_enum = wmedia.MediaPlaybackAutoRepeatMode
            mapped = {
                "None": mode_enum.NONE,
                "Playlist": mode_enum.LIST,
                "Track": mode_enum.TRACK,
            }.get(loop_status, mode_enum.NONE)
            self.smtc.auto_repeat_mode = mapped
        except Exception:
            pass

    def _on_shuffle_changed(self, is_shuffle: bool) -> None:
        self.shuffle_status_changed.emit(is_shuffle)
        if not self.smtc or not hasattr(self.smtc, "shuffle_enabled"):
            return
        try:
            self.smtc.shuffle_enabled = bool(is_shuffle)
        except Exception:
            pass

    def _on_status_changed(self, status: str) -> None:
        if not self.smtc:
            self._pending_status = status
            return

        try:
            import winsdk.windows.media as wmedia
            status_map = {
                "Playing": wmedia.MediaPlaybackStatus.PLAYING,
                "Paused": wmedia.MediaPlaybackStatus.PAUSED,
                "Stopped": wmedia.MediaPlaybackStatus.STOPPED,
            }
            mapped = status_map.get(status, wmedia.MediaPlaybackStatus.STOPPED)
            self.smtc.playback_status = mapped
            self.playback_status_changed.emit(status)
        except Exception as e:
            print(f"[WindowsMediaServer] Error actualizando playback_status en SMTC: {e}")

    @pyqtSlot(str, object)
    def _on_artwork_loaded(self, track_id: str, stream_ref: Any) -> None:
        if not self.smtc or not self.display_updater:
            return
        if track_id != self._current_track_id:
            return

        try:
            self.display_updater.thumbnail = stream_ref
            self.display_updater.update()
        except Exception as e:
            print(f"[WindowsMediaServer] Advertencia: Error asignando thumbnail en SMTC: {e}")

    def _on_metadata_changed(self, meta: dict) -> None:
        if not self.smtc or not self.display_updater:
            self._pending_metadata = meta
            return

        try:
            import winsdk.windows.media as wmedia

            title = meta.get("title") or "Sin título"
            artist = meta.get("artist") or "Artista desconocido"
            album = meta.get("album") or "Álbum desconocido"
            track_id = str(meta.get("track_id") or meta.get("file_path") or f"{title}_{artist}")

            self._current_track_id = track_id

            self.display_updater.type = wmedia.MediaPlaybackType.MUSIC
            props = self.display_updater.music_properties
            props.title = str(title)
            props.artist = str(artist)
            props.album_title = str(album)

            # Limpiar thumbnail previo mientras se carga el nuevo
            self.display_updater.thumbnail = None
            self.display_updater.update()

            art_url = meta.get("art_url", "")
            local_path = ""
            if art_url:
                if art_url.startswith("file://"):
                    parsed = urllib.parse.urlparse(art_url).path
                    if sys.platform == "win32" and parsed.startswith("/"):
                        parsed = parsed.lstrip("/")
                    local_path = urllib.parse.unquote(parsed)
                else:
                    local_path = art_url

            if local_path and os.path.exists(local_path):
                if self._art_worker and self._art_worker.isRunning():
                    self._art_worker.request_artwork(track_id, local_path)

            self.metadata_changed.emit(meta)
        except Exception as e:
            print(f"[WindowsMediaServer] Error actualizando metadatos en SMTC: {e}")

    def _on_position_changed(self, pos_sec: int, dur_sec: int) -> None:
        if not self.smtc:
            return
        try:
            import winsdk.windows.media as wmedia
            import winsdk.windows.foundation as wfoundation

            if hasattr(wmedia, "SystemMediaTransportControlsTimelineProperties"):
                timeline = wmedia.SystemMediaTransportControlsTimelineProperties()
                timeline.start_time = wfoundation.TimeSpan(0)
                timeline.end_time = wfoundation.TimeSpan(int(max(0, dur_sec) * 10_000_000))
                timeline.position = wfoundation.TimeSpan(int(max(0, pos_sec) * 10_000_000))
                timeline.min_seek_time = wfoundation.TimeSpan(0)
                timeline.max_seek_time = wfoundation.TimeSpan(int(max(0, dur_sec) * 10_000_000))
                self.smtc.update_timeline_properties(timeline)
            self.position_changed.emit(pos_sec, dur_sec)
        except Exception:
            pass

    def _on_volume_changed(self, volume: float) -> None:
        """SMTC de Windows no expone control de volumen bidireccional directo."""
        self.volume_changed.emit(volume)

    def shutdown(self) -> None:
        """Cierre ordenado de recursos de SMTC (idempotente)."""
        if self._art_worker:
            try:
                self._art_worker.stop()
            except Exception:
                pass
            self._art_worker = None

        if self.smtc:
            try:
                import winsdk.windows.media as wmedia
                self.smtc.playback_status = wmedia.MediaPlaybackStatus.CLOSED
                self.smtc.is_enabled = False
            except Exception:
                pass
            self.smtc = None
            self.display_updater = None
        print("[WindowsMediaServer] SMTC detenido correctamente.")
