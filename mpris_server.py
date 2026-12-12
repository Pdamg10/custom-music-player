import asyncio
import os
import re
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional

from PyQt6.QtCore import QMetaObject, Qt, Q_ARG

try:
    from dbus_next import Variant
    from dbus_next.aio import MessageBus
    from dbus_next.constants import BusType, NameFlag, RequestNameReply
    from dbus_next.service import PropertyAccess, ServiceInterface, dbus_property, method, signal

    HAS_DBUS_NEXT = True
except ImportError:
    HAS_DBUS_NEXT = False


def _normalize_art_url(raw_url: str) -> str:
    """Convierte rutas locales o URLs de carátula en una URI válida según la especificación MPRIS2."""
    url = str(raw_url or "").strip()
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    if url.startswith("file://"):
        parsed = urllib.parse.urlparse(url)
        decoded_path = urllib.parse.unquote(parsed.path)
        if decoded_path:
            try:
                return Path(decoded_path).as_uri()
            except ValueError:
                return url
        return url
    try:
        return Path(url).resolve().as_uri()
    except Exception:
        return url


if HAS_DBUS_NEXT:

    class MPRIS2RootInterface(ServiceInterface):
        """Interfaz org.mpris.MediaPlayer2."""

        def __init__(self, window: Optional[Any] = None):
            super().__init__("org.mpris.MediaPlayer2")
            self.window = window

        @method()
        def Raise(self):
            if not self.window:
                return
            if hasattr(self.window, "bring_to_front"):
                QMetaObject.invokeMethod(self.window, "bring_to_front", Qt.ConnectionType.QueuedConnection)
            else:
                QMetaObject.invokeMethod(self.window, "show", Qt.ConnectionType.QueuedConnection)

        @method()
        def Quit(self):
            from PyQt6.QtWidgets import QApplication

            app = QApplication.instance()
            if app:
                QMetaObject.invokeMethod(app, "quit", Qt.ConnectionType.QueuedConnection)

        @dbus_property(access=PropertyAccess.READ)
        def CanSetFullscreen(self) -> "b":
            return False

        @dbus_property(access=PropertyAccess.READWRITE)
        def Fullscreen(self) -> "b":
            return False

        @Fullscreen.setter
        def Fullscreen(self, val: "b"):
            pass

        @dbus_property(access=PropertyAccess.READ)
        def CanQuit(self) -> "b":
            return True

        @dbus_property(access=PropertyAccess.READ)
        def CanRaise(self) -> "b":
            return True

        @dbus_property(access=PropertyAccess.READ)
        def HasTrackList(self) -> "b":
            return False

        @dbus_property(access=PropertyAccess.READ)
        def Identity(self) -> "s":
            return "Custom Music Player"

        @dbus_property(access=PropertyAccess.READ)
        def DesktopEntry(self) -> "s":
            return "custom-music-player"

        @dbus_property(access=PropertyAccess.READ)
        def SupportedUriSchemes(self) -> "as":
            return ["file", "http", "https"]

        @dbus_property(access=PropertyAccess.READ)
        def SupportedMimeTypes(self) -> "as":
            return [
                "audio/mpeg",
                "audio/x-flac",
                "audio/wav",
                "audio/mp4",
                "audio/ogg",
                "audio/opus",
                "audio/aac",
            ]

    class MPRIS2PlayerInterface(ServiceInterface):
        """Interfaz org.mpris.MediaPlayer2.Player (thread-safe entre Qt y el loop D-Bus)."""

        def __init__(
            self,
            audio_engine: Any,
            initial_state: Dict[str, Any],
            loop: Optional[asyncio.AbstractEventLoop] = None,
        ):
            super().__init__("org.mpris.MediaPlayer2.Player")
            self.engine = audio_engine
            self.loop = loop
            self._lock = threading.RLock()

            self._playback_status: str = str(initial_state.get("playback_status", "Stopped"))
            self._metadata: Dict[str, Any] = dict(initial_state.get("metadata") or {})
            self._volume: float = float(initial_state.get("volume", 1.0))
            self._loop_status: str = str(initial_state.get("loop_status", "None"))
            self._shuffle: bool = bool(initial_state.get("shuffle", False))
            self._position_us: int = int(initial_state.get("position_us", 0))
            self._signals_connected: bool = False

            self._connect_engine_signals()

        def _connect_engine_signals(self) -> None:
            if self._signals_connected or self.engine is None:
                return
            self.engine.playback_status_changed.connect(self._on_status_changed)
            self.engine.metadata_changed.connect(self._on_metadata_changed)
            self.engine.volume_changed.connect(self._on_volume_changed)
            self.engine.loop_status_changed.connect(self._on_loop_changed)
            self.engine.shuffle_status_changed.connect(self._on_shuffle_changed)
            if hasattr(self.engine, "position_ms_changed"):
                self.engine.position_ms_changed.connect(self._on_position_ms_changed)
            self._signals_connected = True

        def disconnect_signals(self) -> None:
            if not self._signals_connected or self.engine is None:
                return
            for sig_name, slot in (
                ("playback_status_changed", self._on_status_changed),
                ("metadata_changed", self._on_metadata_changed),
                ("volume_changed", self._on_volume_changed),
                ("loop_status_changed", self._on_loop_changed),
                ("shuffle_status_changed", self._on_shuffle_changed),
                ("position_ms_changed", self._on_position_ms_changed),
            ):
                sig = getattr(self.engine, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect(slot)
                    except Exception:
                        pass
            self._signals_connected = False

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

        def emit_initial_state(self) -> None:
            """Publica el estado actual al registrarse en D-Bus para sincronización inmediata con el escritorio."""
            self._safe_emit(
                {
                    "PlaybackStatus": self.PlaybackStatus,
                    "Metadata": self.Metadata,
                    "Volume": self.Volume,
                    "LoopStatus": self.LoopStatus,
                    "Shuffle": self.Shuffle,
                }
            )

        @signal()
        def Seeked(self, position_us: "x") -> "x":
            return position_us

        @method()
        def Next(self):
            self._invoke_media_action("next")

        @method()
        def Previous(self):
            self._invoke_media_action("previous")

        @method()
        def Pause(self):
            self._invoke_media_action("pause")

        @method()
        def PlayPause(self):
            self._invoke_media_action("play_pause")

        @method()
        def Stop(self):
            self._invoke_media_action("stop")

        @method()
        def Play(self):
            self._invoke_media_action("play")

        @method()
        def Seek(self, offset_us: "x"):
            with self._lock:
                target_us = max(0, self._position_us + int(offset_us))
                self._position_us = target_us
            pos_sec = target_us // 1_000_000
            QMetaObject.invokeMethod(
                self.engine,
                "set_position",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(int, pos_sec),
            )
            self.Seeked(int(target_us))

        @method()
        def SetPosition(self, track_id: "o", position_us: "x"):
            target_us = max(0, int(position_us))
            with self._lock:
                self._position_us = target_us
            pos_sec = target_us // 1_000_000
            QMetaObject.invokeMethod(
                self.engine,
                "set_position",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(int, pos_sec),
            )
            self.Seeked(int(target_us))

        @method()
        def OpenUri(self, uri: "s"):
            pass

        @dbus_property(access=PropertyAccess.READ)
        def PlaybackStatus(self) -> "s":
            with self._lock:
                return self._playback_status

        @dbus_property(access=PropertyAccess.READWRITE)
        def LoopStatus(self) -> "s":
            with self._lock:
                return self._loop_status

        @LoopStatus.setter
        def LoopStatus(self, val: "s"):
            target = str(val or "None")
            if hasattr(self.engine, "set_loop_status"):
                QMetaObject.invokeMethod(
                    self.engine,
                    "set_loop_status",
                    Qt.ConnectionType.QueuedConnection,
                    Q_ARG(str, target),
                )
            elif target != self.LoopStatus:
                QMetaObject.invokeMethod(
                    self.engine, "cycle_loop_status", Qt.ConnectionType.QueuedConnection
                )

        @dbus_property(access=PropertyAccess.READWRITE)
        def Rate(self) -> "d":
            return 1.0

        @Rate.setter
        def Rate(self, val: "d"):
            pass

        @dbus_property(access=PropertyAccess.READWRITE)
        def Shuffle(self) -> "b":
            with self._lock:
                return self._shuffle

        @Shuffle.setter
        def Shuffle(self, val: "b"):
            target = bool(val)
            if hasattr(self.engine, "set_shuffle"):
                QMetaObject.invokeMethod(
                    self.engine,
                    "set_shuffle",
                    Qt.ConnectionType.QueuedConnection,
                    Q_ARG(bool, target),
                )
            elif target != self.Shuffle:
                QMetaObject.invokeMethod(
                    self.engine, "toggle_shuffle", Qt.ConnectionType.QueuedConnection
                )

        @dbus_property(access=PropertyAccess.READ)
        def Metadata(self) -> "a{sv}":
            with self._lock:
                m = dict(self._metadata)
            length_sec = int(m.get("length_sec", 0) or 0)
            raw_track_id = m.get("track_id") or m.get("file_path") or "0"
            safe_track_id = re.sub(r"[^a-zA-Z0-9_]", "_", str(raw_track_id)) or "0"
            art_url = _normalize_art_url(m.get("art_url", ""))

            res = {
                "mpris:trackid": Variant("o", f"/org/mpris/MediaPlayer2/TrackList/{safe_track_id}"),
                "mpris:length": Variant("x", int(max(0, length_sec) * 1_000_000)),
                "xesam:title": Variant("s", str(m.get("title") or "Sin reproducción")),
                "xesam:artist": Variant("as", [str(m.get("artist") or "Artista desconocido")]),
                "xesam:album": Variant("s", str(m.get("album") or "Álbum desconocido")),
            }
            if art_url:
                res["mpris:artUrl"] = Variant("s", art_url)
            return res

        @dbus_property(access=PropertyAccess.READWRITE)
        def Volume(self) -> "d":
            with self._lock:
                return float(self._volume)

        @Volume.setter
        def Volume(self, val: "d"):
            clamped = max(0.0, min(1.0, float(val)))
            QMetaObject.invokeMethod(
                self.engine,
                "set_volume",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(float, clamped),
            )

        @dbus_property(access=PropertyAccess.READ)
        def Position(self) -> "x":
            with self._lock:
                return int(self._position_us)

        @dbus_property(access=PropertyAccess.READ)
        def MinimumRate(self) -> "d":
            return 1.0

        @dbus_property(access=PropertyAccess.READ)
        def MaximumRate(self) -> "d":
            return 1.0

        @dbus_property(access=PropertyAccess.READ)
        def CanGoNext(self) -> "b":
            return True

        @dbus_property(access=PropertyAccess.READ)
        def CanGoPrevious(self) -> "b":
            return True

        @dbus_property(access=PropertyAccess.READ)
        def CanPlay(self) -> "b":
            return True

        @dbus_property(access=PropertyAccess.READ)
        def CanPause(self) -> "b":
            return True

        @dbus_property(access=PropertyAccess.READ)
        def CanSeek(self) -> "b":
            return True

        @dbus_property(access=PropertyAccess.READ)
        def CanControl(self) -> "b":
            return True

        def _safe_emit(self, changed_props: Dict[str, Any]):
            with self._lock:
                loop = self.loop
            if loop and loop.is_running():
                try:
                    loop.call_soon_threadsafe(self.emit_properties_changed, changed_props)
                except Exception:
                    pass

        def _on_status_changed(self, status: str):
            val = str(status or "Stopped")
            with self._lock:
                self._playback_status = val
            self._safe_emit({"PlaybackStatus": val})

        def _on_metadata_changed(self, meta: dict):
            with self._lock:
                self._metadata = dict(meta or {})
                self._position_us = 0
            self._safe_emit({"Metadata": self.Metadata})

        def _on_volume_changed(self, vol: float):
            clamped = max(0.0, min(1.0, float(vol)))
            with self._lock:
                self._volume = clamped
            self._safe_emit({"Volume": clamped})

        def _on_loop_changed(self, loop: str):
            val = str(loop or "None")
            with self._lock:
                self._loop_status = val
            self._safe_emit({"LoopStatus": val})

        def _on_shuffle_changed(self, shuf: bool):
            val = bool(shuf)
            with self._lock:
                self._shuffle = val
            self._safe_emit({"Shuffle": val})

        def _on_position_ms_changed(self, pos_ms: int):
            with self._lock:
                self._position_us = max(0, int(pos_ms)) * 1000


class MPRISServer:
    """Servidor DBus MPRIS2 para integración automática con teclas multimedia y dispositivos en Linux."""

    def __init__(self, audio_engine: Any, window: Optional[Any] = None) -> None:
        self.engine = audio_engine
        self.window = window
        self.service_registered = False
        self.bus_name: Optional[str] = None
        self._bus = None
        self._player_iface = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._shutdown_called = False

        if sys.platform != "win32":
            if HAS_DBUS_NEXT:
                initial_state = self._capture_initial_state()
                self._start_dbus_server(initial_state)
            else:
                print(
                    "[MPRISServer] Advertencia: 'dbus-next' no está instalado. "
                    "Los controles multimedia automáticos del escritorio Linux (MPRIS2) están deshabilitados."
                )

    def _capture_initial_state(self) -> Dict[str, Any]:
        """Captura el estado actual de AudioEngine de forma segura en el hilo principal de Qt."""
        playback_status = "Stopped"
        if hasattr(self.engine, "get_playback_status"):
            try:
                playback_status = self.engine.get_playback_status()
            except Exception:
                pass
        volume = 1.0
        try:
            if hasattr(self.engine, "audio_output") and self.engine.audio_output is not None:
                volume = float(self.engine.audio_output.volume())
        except Exception:
            pass
        position_us = 0
        try:
            if hasattr(self.engine, "player") and self.engine.player is not None:
                position_us = max(0, int(self.engine.player.position())) * 1000
        except Exception:
            pass
        return {
            "playback_status": playback_status,
            "metadata": dict(getattr(self.engine, "current_metadata", None) or {}),
            "volume": volume,
            "loop_status": str(getattr(self.engine, "loop_status", "None") or "None"),
            "shuffle": bool(getattr(self.engine, "is_shuffle", False)),
            "position_us": position_us,
        }

    def _start_dbus_server(self, initial_state: Dict[str, Any]) -> None:
        # Crear e inscribir señales Qt desde el hilo principal antes de iniciar el hilo D-Bus
        self._player_iface = MPRIS2PlayerInterface(self.engine, initial_state=initial_state, loop=None)

        def _run_server():
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            self._player_iface.loop = loop

            async def _init_bus():
                try:
                    bus = await MessageBus(bus_type=BusType.SESSION).connect()
                    self._bus = bus
                    root_iface = MPRIS2RootInterface(self.window)
                    bus.export("/org/mpris/MediaPlayer2", root_iface)
                    bus.export("/org/mpris/MediaPlayer2", self._player_iface)

                    primary_name = "org.mpris.MediaPlayer2.CustomMusicPlayer"
                    reply = await bus.request_name(primary_name, NameFlag.DO_NOT_QUEUE)
                    if reply in (RequestNameReply.PRIMARY_OWNER, RequestNameReply.ALREADY_OWNER):
                        self.bus_name = primary_name
                    else:
                        fallback_name = f"{primary_name}.instance{os.getpid()}"
                        await bus.request_name(fallback_name)
                        self.bus_name = fallback_name

                    self.service_registered = True
                    self._player_iface.emit_initial_state()
                    print(f"[MPRISServer] Servidor DBus MPRIS2 registrado exitosamente como '{self.bus_name}'")
                except Exception as e:
                    print(f"[MPRISServer] Error registrando servidor DBus: {e}")

            try:
                loop.run_until_complete(_init_bus())
                if self.service_registered and not self._shutdown_called:
                    loop.run_forever()
            finally:
                try:
                    if self._bus is not None:
                        self._bus.disconnect()
                        self._bus = None
                except Exception:
                    pass
                try:
                    loop.close()
                except Exception:
                    pass

        self._thread = threading.Thread(target=_run_server, name="MPRISServerThread", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        """Cierre limpio e idempotente del servidor D-Bus MPRIS2."""
        if self._shutdown_called:
            return
        self._shutdown_called = True
        self.service_registered = False

        if self._player_iface is not None:
            self._player_iface.disconnect_signals()
            self._player_iface.loop = None

        if self._loop is not None and self._loop.is_running():
            try:
                self._loop.call_soon_threadsafe(self._loop.stop)
            except Exception:
                pass

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
