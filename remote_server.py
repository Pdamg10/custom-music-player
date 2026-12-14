from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import mimetypes
import os
import secrets
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal

from database_manager import (
    compute_canonical_track_id,
    get_database_manager,
    normalize_meta_string,
)
from library_manager import UNKNOWN_ALBUM, UNKNOWN_ARTIST

try:
    from aiohttp import WSMsgType, web
    HAS_AIOHTTP = True
except ImportError:
    HAS_AIOHTTP = False

try:
    from zeroconf import IPVersion, ServiceInfo
    from zeroconf.asyncio import AsyncZeroconf
    HAS_ZEROCONF = True
except ImportError:
    HAS_ZEROCONF = False

try:
    import qrcode
    HAS_QRCODE = True
except ImportError:
    HAS_QRCODE = False


DEFAULT_REMOTE_PORT = 8765
UDP_DISCOVERY_PORT = 47821
UDP_DISCOVERY_MAGIC = b"CMP_DISCOVER_V1"
PROTOCOL_VERSION = 1

_AUDIO_MIME_FALLBACK = {
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wma": "audio/x-ms-wma",
}


def compute_canonical_key(artist: str, album: str, title: str) -> str:
    """Computes cross-device canonical track key shared with reproductor.tlfno."""
    norm_artist = normalize_meta_string(artist)
    norm_album = normalize_meta_string(album)
    norm_title = normalize_meta_string(title)

    unknown_album_norm = normalize_meta_string(UNKNOWN_ALBUM)
    unknown_artist_norm = normalize_meta_string(UNKNOWN_ARTIST)

    if norm_artist in (unknown_artist_norm, "unknown artist", "artista desconocido", "cargando metadatos..."):
        norm_artist = ""
    if norm_album in (unknown_album_norm, "unknown album", "álbum desconocido", "album desconocido"):
        norm_album = ""
    return f"{norm_artist}|{norm_album}|{norm_title}"


def _score_lan_ipv4(ip: str, is_default_route: bool = False) -> int:
    """Prioriza IPs LAN reales (Wi-Fi/Ethernet) sobre adaptadores virtuales (WSL, Hyper-V, VirtualBox, VPN)."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return -1000
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast:
        return -1000
    if addr.is_link_local:  # 169.254.0.0/16 (APIPA)
        return -500
    # VirtualBox Host-Only suele usar 192.168.56.x
    if ip.startswith("192.168.56."):
        return -200
    # CGNAT / Tailscale (100.64.0.0/10)
    if addr in ipaddress.IPv4Network("100.64.0.0/10"):
        return -150 + (40 if is_default_route else 0)

    score = 0
    if is_default_route:
        score += 100
    if ip.startswith("192.168."):
        score += 60
    elif ip.startswith("10."):
        score += 40
    elif addr in ipaddress.IPv4Network("172.16.0.0/12"):
        # En Windows 172.16-31 suele ser WSL2 / Hyper-V / Docker salvo que sea la ruta por defecto
        score += 20 if is_default_route else -50
    elif addr.is_private:
        score += 10
    return score


def get_local_lan_ip() -> str:
    """Detects the primary LAN IPv4 address without sending outbound network packets."""
    scored: Dict[str, int] = {}

    # 1. Probar ruta por defecto usando destinos unicast (sin tráfico real en UDP connect)
    for probe_host in ("8.8.8.8", "1.1.1.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((probe_host, 80))
                ip = s.getsockname()[0]
                if ip and not ip.startswith("127."):
                    sc = _score_lan_ipv4(ip, is_default_route=True)
                    if sc > scored.get(ip, -10000):
                        scored[ip] = sc
                    break
            finally:
                s.close()
        except Exception:
            continue

    # 2. Recolectar todas las IPs locales asociadas al hostname y filtrar virtuales
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                sc = _score_lan_ipv4(ip, is_default_route=False)
                if sc > scored.get(ip, -10000):
                    scored[ip] = sc
    except Exception:
        pass

    if not scored:
        return "127.0.0.1"
    best_ip = max(scored.items(), key=lambda item: item[1])[0]
    return best_ip if scored[best_ip] > -500 else "127.0.0.1"


def _extract_embedded_artwork(file_path: str) -> Optional[Tuple[bytes, str]]:
    """Extracts embedded cover art bytes and content-type using mutagen."""
    if not file_path or not os.path.exists(file_path):
        return None
    try:
        import mutagen
        from mutagen.flac import FLAC
        from mutagen.id3 import ID3
        from mutagen.mp4 import MP4

        audio = mutagen.File(file_path)
        if audio is None:
            return None

        # MP3 / ID3
        if isinstance(audio.tags, ID3) or hasattr(audio, "tags") and audio.tags is not None:
            tags = audio.tags
            if hasattr(tags, "getall"):
                apics = tags.getall("APIC")
                if apics:
                    pic = apics[0]
                    return bytes(pic.data), pic.mime or "image/jpeg"

        # FLAC
        if isinstance(audio, FLAC) and audio.pictures:
            pic = audio.pictures[0]
            return bytes(pic.data), pic.mime or "image/jpeg"

        # MP4 / M4A
        if isinstance(audio, MP4) and "covr" in audio:
            covr = audio["covr"][0]
            mime = "image/png" if getattr(covr, "imageformat", None) == 14 else "image/jpeg"
            return bytes(covr), mime

        # OGG / Opus metadata_block_picture
        if hasattr(audio, "tags") and audio.tags and "metadata_block_picture" in audio.tags:
            import base64
            from mutagen.flac import Picture

            raw_b64 = audio.tags["metadata_block_picture"][0]
            pic = Picture(base64.b64decode(raw_b64))
            return bytes(pic.data), pic.mime or "image/jpeg"
    except Exception:
        pass
    return None


def _read_pc_lyrics(track: Dict[str, Any], db: Any, lang: str = "") -> Dict[str, Any]:
    """Loads offline/cached lyrics and optional cached SQLite translation for a track."""
    from lyrics_manager import CACHE_DIR, get_offline_lyrics, parse_lrc_content, sanitize_filename

    file_path = track.get("file_path") or ""
    title = track.get("title") or ""
    artist = track.get("artist") or ""
    track_id = track.get("track_id") or ""

    raw_lrc: Optional[str] = None
    if file_path and os.path.exists(file_path):
        raw_lrc = get_offline_lyrics(file_path)

    if not raw_lrc and title:
        try:
            from lyrics_manager import get_cached_lyrics
            raw_lrc = get_cached_lyrics(title, artist)
        except Exception:
            raw_lrc = None

    parsed_lines, is_synced = parse_lrc_content(raw_lrc or "")
    lines_payload = [
        {"time": round(line.time_ms / 1000.0, 3) if line.time_ms >= 0 else -1, "text": line.text}
        for line in parsed_lines
    ]

    translated_lrc = ""
    translated_lines: List[Dict[str, Any]] = []
    engine_used = ""
    if lang and track_id and db:
        try:
            trans = db.get_lyrics_translation(track_id, lang)
            if trans and trans.get("translated_lrc"):
                translated_lrc = trans["translated_lrc"]
                engine_used = trans.get("engine_used", "")
                t_parsed, _ = parse_lrc_content(translated_lrc)
                translated_lines = [
                    {"time": round(line.time_ms / 1000.0, 3) if line.time_ms >= 0 else -1, "text": line.text}
                    for line in t_parsed
                ]
        except Exception:
            pass

    return {
        "track_id": track_id,
        "has_lyrics": bool(lines_payload),
        "is_synced": is_synced,
        "raw_lrc": raw_lrc or "",
        "lines": lines_payload,
        "target_lang": lang,
        "translated_lrc": translated_lrc,
        "translated_lines": translated_lines,
        "engine_used": engine_used,
    }


class _UDPDiscoveryProtocol(asyncio.DatagramProtocol):
    """Responds to UDP LAN discovery probes from reproductor.tlfno."""

    def __init__(self, payload_provider: Callable[[], bytes]) -> None:
        self._payload_provider = payload_provider
        self.transport: Optional[asyncio.DatagramTransport] = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        if not self.transport:
            return
        if data.strip().startswith(UDP_DISCOVERY_MAGIC):
            try:
                self.transport.sendto(self._payload_provider(), addr)
            except Exception:
                pass

    def error_received(self, exc: Exception) -> None:
        # En Windows evita que WSAECONNRESET (10054) detenga el transporte UDP
        pass


class RemoteConnectServer(QObject):
    """Spotify-Connect style HTTP + WebSocket + mDNS + UDP LAN server for Custom Music Player."""

    status_changed = pyqtSignal(bool, str)
    clients_changed = pyqtSignal(list)
    pin_changed = pyqtSignal(str)
    sync_completed = pyqtSignal()
    active_output_changed = pyqtSignal(str)
    _qt_invoke = pyqtSignal(object)

    def __init__(
        self,
        audio_engine: Any,
        config: Any,
        window: Optional[Any] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.engine = audio_engine
        self.config = config
        self.window = window
        self.db = get_database_manager()

        self.port: int = int(self.config.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT)
        self.pc_name: str = (
            self.config.get("remote_device_name")
            or f"{socket.gethostname()} (PC)"
        )
        self.server_id: str = self.config.get("remote_server_id") or ""
        if not self.server_id:
            self.server_id = secrets.token_hex(8)
            self.config.set("remote_server_id", self.server_id)

        self.pin: str = self._generate_pin()
        self._running: bool = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._runner: Optional[Any] = None
        self._udp_transport: Optional[asyncio.DatagramTransport] = None
        self._zeroconf: Optional[Any] = None
        self._zc_info: Optional[Any] = None

        self._ws_clients: Dict[Any, Dict[str, Any]] = {}
        self._ws_lock = threading.Lock()
        self._pair_failures: Dict[str, Tuple[int, float]] = {}
        self._pending_qt_futures: Set[Any] = set()
        self._art_cache: OrderedDict[str, Tuple[bytes, str]] = OrderedDict()
        self._art_cache_max = 64
        self.active_output_device: str = "pc"  # "pc" or connected client device_id
        self._bypass_interceptor: bool = False
        self._handoff_back_gen: int = 0

        self._last_pos_broadcast: float = 0.0
        self._qt_invoke.connect(self._execute_qt_callable, Qt.ConnectionType.QueuedConnection)
        self._connect_engine_signals()
        if self.engine is not None:
            self.engine.remote_output_interceptor = self._intercept_engine_action

    def _execute_qt_callable(self, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception as e:
            print(f"[RemoteServer] Error ejecutando callback en hilo Qt: {e}")

    def _generate_pin(self) -> str:
        return f"{secrets.randbelow(1000000):06d}"

    def regenerate_pin(self) -> str:
        self.pin = self._generate_pin()
        self._cached_qr_payload = ""
        self._cached_qr_png = None
        self.pin_changed.emit(self.pin)
        return self.pin

    def get_lan_ip(self, force_refresh: bool = False) -> str:
        now = time.monotonic()
        cached_ip = getattr(self, "_cached_lan_ip", "")
        cached_ts = getattr(self, "_cached_lan_ip_ts", 0.0)
        if not force_refresh and cached_ip and (now - cached_ts) < 15.0:
            return cached_ip
        ip = get_local_lan_ip()
        self._cached_lan_ip = ip
        self._cached_lan_ip_ts = now
        return ip

    def get_qr_payload(self) -> str:
        host = self.get_lan_ip()
        params = urllib.parse.urlencode(
            {
                "host": host,
                "port": str(self.port),
                "pin": self.pin,
                "name": self.pc_name,
                "v": str(PROTOCOL_VERSION),
            }
        )
        return f"cmp://pair?{params}"

    def generate_qr_png_bytes(self) -> Optional[bytes]:
        if not HAS_QRCODE:
            return None
        payload = self.get_qr_payload()
        if payload == getattr(self, "_cached_qr_payload", "") and getattr(self, "_cached_qr_png", None):
            return self._cached_qr_png
        try:
            qr = qrcode.QRCode(
                version=None,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=8,
                border=2,
            )
            qr.add_data(payload)
            qr.make(fit=True)
            img = qr.make_image(fill_color="#111118", back_color="#ffffff")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            png_bytes = buf.getvalue()
            self._cached_qr_payload = payload
            self._cached_qr_png = png_bytes
            return png_bytes
        except Exception as e:
            print(f"[RemoteServer] Error generando QR: {e}")
            return None

    @property
    def is_running(self) -> bool:
        return self._running

    def get_paired_devices(self) -> Dict[str, Dict[str, Any]]:
        devices = self.config.get("remote_paired_devices", {})
        return dict(devices) if isinstance(devices, dict) else {}

    def revoke_all_devices(self) -> None:
        self.config.set("remote_paired_devices", {})
        if self._loop and self._running:
            asyncio.run_coroutine_threadsafe(self._close_all_ws(), self._loop)

    def revoke_device(self, token: str) -> None:
        devices = self.get_paired_devices()
        if token in devices:
            devices.pop(token, None)
            self.config.set("remote_paired_devices", devices)
        if self._loop and self._running:
            asyncio.run_coroutine_threadsafe(self._close_ws_by_token(token), self._loop)

    def get_connected_clients(self) -> List[Dict[str, Any]]:
        with self._ws_lock:
            return [dict(meta) for meta in self._ws_clients.values()]

    # ------------------------------------------------------------------
    # Qt Signal Bridge (Main Thread -> Async Broadcast)
    # ------------------------------------------------------------------
    def _connect_engine_signals(self) -> None:
        if not self.engine:
            return
        try:
            self.engine.metadata_changed.connect(self._on_engine_state_changed)
            self.engine.playback_status_changed.connect(self._on_engine_state_changed)
            self.engine.volume_changed.connect(self._on_engine_state_changed)
            self.engine.loop_status_changed.connect(self._on_engine_state_changed)
            self.engine.shuffle_status_changed.connect(self._on_engine_state_changed)
            self.engine.playlist_updated.connect(self._on_engine_playlist_changed)
            self.engine.position_changed.connect(self._on_engine_position_changed)
        except Exception as e:
            print(f"[RemoteServer] Error conectando señales de AudioEngine: {e}")

    def _disconnect_engine_signals(self) -> None:
        if not self.engine:
            return
        for sig, slot in (
            (self.engine.metadata_changed, self._on_engine_state_changed),
            (self.engine.playback_status_changed, self._on_engine_state_changed),
            (self.engine.volume_changed, self._on_engine_state_changed),
            (self.engine.loop_status_changed, self._on_engine_state_changed),
            (self.engine.shuffle_status_changed, self._on_engine_state_changed),
            (self.engine.playlist_updated, self._on_engine_playlist_changed),
            (self.engine.position_changed, self._on_engine_position_changed),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass
        if getattr(self.engine, "remote_output_interceptor", None) == self._intercept_engine_action:
            self.engine.remote_output_interceptor = None

    def _has_ws_clients(self) -> bool:
        with self._ws_lock:
            return bool(self._ws_clients)

    def _on_engine_state_changed(self, *args: Any) -> None:
        if not self._running or not self._loop or not self._has_ws_clients():
            return
        raw_snap = self._read_qt_snapshot_fn(include_queue=False)()
        self._schedule_snapshot_broadcast("playback_update", raw_snap, include_queue=False)

    def _on_engine_playlist_changed(self, *args: Any) -> None:
        if not self._running or not self._loop or not self._has_ws_clients():
            return
        raw_snap = self._read_qt_snapshot_fn(include_queue=True)()
        self._schedule_snapshot_broadcast("state_snapshot", raw_snap, include_queue=True)

    def _on_engine_position_changed(self, pos_sec: int, dur_sec: int) -> None:
        if not self._running or not self._loop or not self._has_ws_clients():
            return
        now = time.monotonic()
        if now - self._last_pos_broadcast < 1.0:
            return
        self._last_pos_broadcast = now
        raw_snap = self._read_qt_snapshot_fn(include_queue=False)()
        self._schedule_snapshot_broadcast("playback_update", raw_snap, include_queue=False)

    def _schedule_snapshot_broadcast(
        self,
        msg_type: str,
        raw_snap: Dict[str, Any],
        include_queue: bool = False,
    ) -> None:
        if not self._loop or not self._running:
            return
        with self._ws_lock:
            if not self._ws_clients:
                return
        try:
            asyncio.run_coroutine_threadsafe(
                self._broadcast_snapshot(msg_type, raw_snap, include_queue=include_queue),
                self._loop,
            )
        except Exception:
            pass

    async def _broadcast_snapshot(
        self,
        msg_type: str,
        raw_snap: Dict[str, Any],
        include_queue: bool = False,
    ) -> None:
        with self._ws_lock:
            clients = list(self._ws_clients.items())
        dead: List[Any] = []
        for ws, meta in clients:
            tok = str(meta.get("token") or "")
            snap = self._finalize_playback_snapshot(raw_snap, include_queue=include_queue, token=tok)
            try:
                await ws.send_json({"type": msg_type, "data": snap})
            except Exception:
                dead.append(ws)
        if dead:
            with self._ws_lock:
                for ws in dead:
                    self._ws_clients.pop(ws, None)
            self._emit_clients_changed()

    def _schedule_broadcast(self, message: Dict[str, Any]) -> None:
        if not self._loop or not self._running:
            return
        with self._ws_lock:
            if not self._ws_clients:
                return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast_json(message), self._loop)
        except Exception:
            pass

    def _run_on_qt_thread(self, fn: Callable[[], Any], wait_timeout: float = 3.0) -> Any:
        """Executes a callable safely on the Qt GUI thread and returns its result."""
        if threading.current_thread() is threading.main_thread():
            return fn()

        done = threading.Event()
        box: Dict[str, Any] = {"result": None, "error": None}

        def _wrapper() -> None:
            try:
                box["result"] = fn()
            except Exception as exc:
                box["error"] = exc
            finally:
                done.set()

        self._qt_invoke.emit(_wrapper)
        done.wait(timeout=wait_timeout)
        if box["error"] is not None:
            raise box["error"]
        return box["result"]

    async def _run_on_qt_thread_async(self, fn: Callable[[], Any], wait_timeout: float = 3.0) -> Any:
        """Non-blocking asyncio bridge to run a callable on the Qt GUI thread without stalling aiohttp or deadlocking shutdown."""
        if threading.current_thread() is threading.main_thread():
            return fn()

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_qt_futures.add(fut)

        def _wrapper() -> None:
            try:
                res = fn()
                if not loop.is_closed() and not fut.done():
                    loop.call_soon_threadsafe(lambda r=res: fut.set_result(r) if not fut.done() else None)
            except Exception as exc:
                if not loop.is_closed() and not fut.done():
                    loop.call_soon_threadsafe(lambda e=exc: fut.set_exception(e) if not fut.done() else None)

        self._qt_invoke.emit(_wrapper)
        try:
            return await asyncio.wait_for(fut, timeout=wait_timeout)
        finally:
            self._pending_qt_futures.discard(fut)

    def _post_on_qt_thread(self, fn: Callable[[], Any]) -> None:
        self._qt_invoke.emit(fn)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> bool:
        if self._running:
            return True
        if not HAS_AIOHTTP:
            print("[RemoteServer] aiohttp no está instalado; servidor remoto deshabilitado.")
            self.status_changed.emit(False, "aiohttp no instalado")
            return False

        self._running = True
        self._thread = threading.Thread(
            target=self._thread_main,
            daemon=True,
            name="RemoteConnectServerThread",
        )
        self._thread.start()
        return True

    def shutdown(self) -> None:
        if not self._running:
            return
        self._running = False
        self._disconnect_engine_signals()
        if self._loop and self._loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self._async_stop(), self._loop)
            try:
                fut.result(timeout=3.0)
            except Exception:
                pass
            try:
                self._loop.call_soon_threadsafe(self._loop.stop)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self.status_changed.emit(False, "Detenido")

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._async_start())
            try:
                self.generate_qr_png_bytes()
            except Exception:
                pass
            loop.run_forever()
        except Exception as e:
            print(f"[RemoteServer] Error en servidor remoto: {e}")
            self._running = False
            self.status_changed.emit(False, str(e))
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _async_start(self) -> None:
        app = web.Application(middlewares=[self._cors_and_auth_middleware])
        app.router.add_get("/api/info", self._handle_info)
        app.router.add_post("/api/pair", self._handle_pair)
        app.router.add_get("/api/state", self._handle_state)
        app.router.add_get("/api/library", self._handle_library)
        app.router.add_get("/api/playlists", self._handle_playlists)
        app.router.add_get("/api/playlists/{playlist_id}", self._handle_playlist_detail)
        app.router.add_post("/api/playlists", self._handle_create_playlist)
        app.router.add_get("/api/stream/{track_id}", self._handle_stream)
        app.router.add_get("/api/art/{track_id}", self._handle_art)
        app.router.add_get("/api/lyrics/{track_id}", self._handle_lyrics)
        app.router.add_post("/api/sync", self._handle_sync)
        app.router.add_post("/api/handoff/to-pc", self._handle_handoff_to_pc_http)
        app.router.add_post("/api/handoff/to-phone", self._handle_handoff_to_phone_http)
        app.router.add_get("/ws", self._handle_ws)
        app.router.add_route("OPTIONS", "/{tail:.*}", self._handle_options)

        runner = web.AppRunner(app, access_log=None)
        await runner.setup()

        # Bind requested port or fallback to next available port
        bound_port = self.port
        site = None
        for offset in range(10):
            candidate = self.port + offset
            try:
                site = web.TCPSite(runner, host="0.0.0.0", port=candidate)
                await site.start()
                bound_port = candidate
                break
            except OSError:
                continue

        if site is None:
            raise OSError(f"No se pudo abrir ningún puerto desde {self.port}")

        self.port = bound_port
        self._runner = runner

        # Start UDP Broadcast Discovery responder
        await self._start_udp_discovery()

        # Start mDNS/Zeroconf advertisement (async para no bloquear el event loop)
        await self._start_zeroconf()

        lan_ip = self.get_lan_ip()
        print(f"[RemoteServer] Activo en http://{lan_ip}:{self.port} (UDP:{UDP_DISCOVERY_PORT}, mDNS={'ON' if self._zeroconf else 'OFF'})")
        self.status_changed.emit(True, f"http://{lan_ip}:{self.port}")

    async def _async_stop(self) -> None:
        for fut in list(self._pending_qt_futures):
            if not fut.done():
                fut.cancel()
        self._pending_qt_futures.clear()
        await self._close_all_ws()
        await self._stop_zeroconf()
        if self._udp_transport:
            try:
                self._udp_transport.close()
            except Exception:
                pass
            self._udp_transport = None
        if self._runner:
            try:
                await self._runner.cleanup()
            except Exception:
                pass
            self._runner = None

    async def _start_udp_discovery(self) -> None:
        assert self._loop is not None
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except Exception:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            if sys.platform == "win32" and hasattr(socket, "SIO_UDP_CONNRESET"):
                try:
                    sock.ioctl(socket.SIO_UDP_CONNRESET, False)
                except Exception:
                    pass
            sock.bind(("0.0.0.0", UDP_DISCOVERY_PORT))

            def _announce_bytes() -> bytes:
                return json.dumps(
                    {
                        "type": "cmp_pc_announce",
                        "version": PROTOCOL_VERSION,
                        "server_id": self.server_id,
                        "name": self.pc_name,
                        "host": self.get_lan_ip(),
                        "port": self.port,
                    }
                ).encode("utf-8")

            transport, _ = await self._loop.create_datagram_endpoint(
                lambda: _UDPDiscoveryProtocol(_announce_bytes),
                sock=sock,
            )
            sock = None
            self._udp_transport = transport  # type: ignore[assignment]
        except Exception as e:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            print(f"[RemoteServer] Aviso: UDP discovery no disponible en :{UDP_DISCOVERY_PORT}: {e}")

    async def _start_zeroconf(self) -> None:
        if not HAS_ZEROCONF:
            return
        azc = None
        try:
            lan_ip = self.get_lan_ip()
            safe_name = "".join(c if c.isalnum() or c in "-_ " else "" for c in self.pc_name).strip() or "CustomMusicPlayer"
            service_type = "_custommusic._tcp.local."
            service_name = f"{safe_name}.{service_type}"
            info = ServiceInfo(
                service_type,
                service_name,
                addresses=[socket.inet_aton(lan_ip)],
                port=self.port,
                properties={
                    b"v": str(PROTOCOL_VERSION).encode("utf-8"),
                    b"name": self.pc_name.encode("utf-8"),
                    b"id": self.server_id.encode("utf-8"),
                    b"host": lan_ip.encode("utf-8"),
                },
            )
            azc = AsyncZeroconf(ip_version=IPVersion.V4Only)
            await azc.async_register_service(info)
            self._zeroconf = azc
            self._zc_info = info
        except Exception as e:
            if azc is not None:
                try:
                    await azc.async_close()
                except Exception:
                    pass
            print(f"[RemoteServer] Aviso: Zeroconf mDNS no pudo registrarse: {e}")

    async def _stop_zeroconf(self) -> None:
        if self._zeroconf:
            try:
                if self._zc_info:
                    await self._zeroconf.async_unregister_service(self._zc_info)
                await self._zeroconf.async_close()
            except Exception:
                pass
            self._zeroconf = None
            self._zc_info = None

    # ------------------------------------------------------------------
    # Middleware & Auth
    # ------------------------------------------------------------------
    def _extract_token(self, request: Any) -> str:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return (request.query.get("token") or "").strip()

    def _is_valid_token(self, token: str) -> bool:
        if not token:
            return False
        devices = self.get_paired_devices()
        return token in devices

    @web.middleware
    async def _cors_and_auth_middleware(self, request: Any, handler: Any) -> Any:
        if request.method == "OPTIONS":
            resp = web.Response(status=204)
        else:
            public_paths = {"/api/info", "/api/pair"}
            if request.path not in public_paths:
                token = self._extract_token(request)
                if not self._is_valid_token(token):
                    resp = web.json_response({"error": "unauthorized"}, status=401)
                    self._apply_cors(resp)
                    return resp
            resp = await handler(request)
        if not isinstance(resp, web.WebSocketResponse):
            self._apply_cors(resp)
        return resp

    @staticmethod
    def _apply_cors(resp: Any) -> None:
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, Range"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
        resp.headers["Access-Control-Expose-Headers"] = "Content-Length, Content-Range, Accept-Ranges"

    async def _handle_options(self, request: Any) -> Any:
        return web.Response(status=204)

    # ------------------------------------------------------------------
    # Serialization & Track Lookup Helpers
    # ------------------------------------------------------------------
    def _ensure_track_id(self, track: Dict[str, Any]) -> str:
        tid = track.get("track_id") or ""
        if tid:
            return str(tid)
        return compute_canonical_track_id(
            track.get("artist", ""),
            track.get("album", ""),
            track.get("title", ""),
            track.get("file_path", ""),
        )

    def _get_favorites_set(self) -> Set[Tuple[str, str]]:
        """Construye un set O(1) de favoritos (title_lower, artist_lower) para serialización masiva."""
        try:
            favs = self.config.get("favorites", []) or []
            return {
                (str(f.get("title") or "").strip().lower(), str(f.get("artist") or "").strip().lower())
                for f in favs
                if isinstance(f, dict)
            }
        except Exception:
            return set()

    def _serialize_track(
        self,
        track: Dict[str, Any],
        index: int = -1,
        token: str = "",
        favorites_set: Optional[Set[Tuple[str, str]]] = None,
    ) -> Dict[str, Any]:
        tid = self._ensure_track_id(track)
        title = track.get("title") or "Sin título"
        artist = track.get("artist") or "Artista desconocido"
        album = track.get("album") or ""
        ckey = compute_canonical_key(artist, album, title)
        dur_sec = int(track.get("length_sec") or track.get("duration_sec") or 0)
        is_fav = False
        try:
            if favorites_set is not None:
                is_fav = (title.strip().lower(), artist.strip().lower()) in favorites_set
            else:
                is_fav = bool(self.config.is_favorite(title, artist))
        except Exception:
            pass

        q_tok = f"?token={urllib.parse.quote(token, safe='')}" if token else ""
        q_tid = urllib.parse.quote(tid, safe="")
        return {
            "track_id": tid,
            "canonical_key": ckey,
            "title": title,
            "artist": artist,
            "album": album,
            "duration_sec": dur_sec,
            "index": index,
            "is_favorite": is_fav,
            "play_count": int(track.get("play_count") or 0),
            "is_online_stream": bool(track.get("is_online_stream") or str(track.get("file_path", "")).startswith("http")),
            "source_url": track.get("source_url") or (track.get("file_path") if str(track.get("file_path", "")).startswith("http") else ""),
            "stream_path": f"/api/stream/{q_tid}{q_tok}",
            "art_path": f"/api/art/{q_tid}{q_tok}",
            "lyrics_path": f"/api/lyrics/{q_tid}{q_tok}",
            "bitrate_kbps": int(track.get("bitrate_kbps") or 0),
            "sample_rate": int(track.get("sample_rate") or 0),
            "audio_quality_tier": str(track.get("audio_quality_tier") or ""),
        }

    def _get_all_known_tracks_map(self) -> Dict[str, Dict[str, Any]]:
        """Builds a map track_id -> track dict from active playlist + SQLite DB (sin os.stat masivo)."""
        tracks_map: Dict[str, Dict[str, Any]] = {}
        try:
            for db_t in self.db.get_all_tracks(sort_by="none"):
                tid = db_t.get("track_id")
                if tid:
                    tracks_map[tid] = dict(db_t)
        except Exception:
            pass

        playlist = list(getattr(self.engine, "playlist", []) or [])
        for t in playlist:
            tid = self._ensure_track_id(t)
            if tid:
                merged = dict(tracks_map.get(tid, {}))
                merged.update(t)
                merged["track_id"] = tid
                tracks_map[tid] = merged
        return tracks_map

    def _find_track_by_id(self, track_id: str) -> Optional[Dict[str, Any]]:
        playlist = list(getattr(self.engine, "playlist", []) or [])
        for t in playlist:
            if self._ensure_track_id(t) == track_id:
                out = dict(t)
                out["track_id"] = track_id
                return out
        # Búsqueda O(1) directa en SQLite por PK antes de escanear toda la biblioteca
        db_row = self.db.get_track_by_id(track_id)
        if db_row:
            return db_row
        return self._get_all_known_tracks_map().get(track_id)

    def _find_playlist_index_by_track_id(self, track_id: str) -> int:
        playlist = list(getattr(self.engine, "playlist", []) or [])
        for idx, t in enumerate(playlist):
            if self._ensure_track_id(t) == track_id:
                return idx
        return -1

    def _find_playlist_index_by_canonical(
        self, canonical_key: str, title: str = "", artist: str = ""
    ) -> int:
        playlist = list(getattr(self.engine, "playlist", []) or [])
        target_ckey = canonical_key.strip().lower()
        target_title = normalize_meta_string(title)
        target_artist = normalize_meta_string(artist)

        # 1. Exact canonical key match
        if target_ckey:
            for idx, t in enumerate(playlist):
                if compute_canonical_key(t.get("artist", ""), t.get("album", ""), t.get("title", "")) == target_ckey:
                    return idx

        # 2. Fallback: artist + title match (ignoring album variations)
        if target_title:
            for idx, t in enumerate(playlist):
                t_title = normalize_meta_string(t.get("title", ""))
                t_artist = normalize_meta_string(t.get("artist", ""))
                if t_title == target_title and (not target_artist or t_artist == target_artist):
                    return idx

        # 3. Title-only fallback
        if target_title:
            for idx, t in enumerate(playlist):
                if normalize_meta_string(t.get("title", "")) == target_title:
                    return idx
        return -1

    def _finalize_playback_snapshot(
        self,
        snap: Optional[Dict[str, Any]],
        include_queue: bool = True,
        token: str = "",
    ) -> Dict[str, Any]:
        if not isinstance(snap, dict):
            return {
                "status": "Stopped",
                "is_playing": False,
                "position_ms": 0,
                "duration_ms": 0,
                "volume": 1.0,
                "shuffle": False,
                "repeat_mode": "none",
                "current_index": -1,
                "queue_length": 0,
                "pc_name": self.pc_name,
                "server_id": self.server_id,
                "active_output": self.active_output_device,
                "timestamp_ms": int(time.time() * 1000),
                "track": None,
                "queue": [],
            }
        out = dict(snap)
        fav_set = self._get_favorites_set()
        curr_raw = out.pop("current_track", None)
        playlist_raw = out.pop("playlist", None)

        out["pc_name"] = self.pc_name
        out["server_id"] = self.server_id
        out["active_output"] = self.active_output_device
        out["timestamp_ms"] = int(time.time() * 1000)
        out["track"] = (
            self._serialize_track(curr_raw, index=out["current_index"], token=token, favorites_set=fav_set)
            if curr_raw
            else None
        )

        if include_queue and playlist_raw is not None:
            total = len(playlist_raw)
            curr_idx = max(0, out["current_index"])
            if total <= 300:
                start_i, end_i = 0, total
            else:
                start_i = max(0, curr_idx - 50)
                end_i = min(total, start_i + 300)
            out["queue"] = [
                self._serialize_track(playlist_raw[i], index=i, token=token, favorites_set=fav_set)
                for i in range(start_i, end_i)
            ]
        return out

    def _read_qt_snapshot_fn(self, include_queue: bool) -> Callable[[], Dict[str, Any]]:
        def _read_qt() -> Dict[str, Any]:
            status_str = self.engine.get_playback_status()
            pos_ms = max(0, int(self.engine.player.position()))
            dur_ms = max(0, int(self.engine.player.duration()))
            vol = float(self.engine.audio_output.volume())
            curr = self.engine.current_track
            curr_idx = int(getattr(self.engine, "current_index", -1))
            playlist = list(getattr(self.engine, "playlist", []) or [])
            if dur_ms <= 0 and curr:
                dur_ms = int(curr.get("length_sec", 0)) * 1000
            return {
                "status": status_str,
                "is_playing": status_str == "Playing",
                "position_ms": pos_ms,
                "duration_ms": dur_ms,
                "volume": round(vol, 3),
                "shuffle": bool(getattr(self.engine, "is_shuffle", False)),
                "repeat_mode": {
                    "None": "none",
                    "Playlist": "all",
                    "Track": "one",
                }.get(getattr(self.engine, "loop_status", "None"), "none"),
                "current_index": curr_idx,
                "current_track": curr,
                "playlist": playlist if include_queue else None,
                "queue_length": len(playlist),
            }
        return _read_qt

    def _build_playback_snapshot(self, include_queue: bool = True, token: str = "") -> Dict[str, Any]:
        snap = self._run_on_qt_thread(self._read_qt_snapshot_fn(include_queue))
        return self._finalize_playback_snapshot(snap, include_queue=include_queue, token=token)

    async def _build_playback_snapshot_async(self, include_queue: bool = True, token: str = "") -> Dict[str, Any]:
        try:
            snap = await self._run_on_qt_thread_async(self._read_qt_snapshot_fn(include_queue))
        except Exception:
            snap = None
        return self._finalize_playback_snapshot(snap, include_queue=include_queue, token=token)

    def _resolve_request_host(self, request: Any) -> str:
        """Usa la IP real que el cliente ya alcanzó cuando es IPv4 LAN válida; evita redirigir a adaptadores virtuales."""
        raw_host = str(getattr(request, "host", "") or "").strip()
        if raw_host:
            host_only = raw_host.split(":")[0].strip("[]")
            try:
                addr = ipaddress.IPv4Address(host_only)
                if not addr.is_loopback and not addr.is_unspecified:
                    return host_only
            except ValueError:
                pass
        return self.get_lan_ip()

    # ------------------------------------------------------------------
    # REST Handlers
    # ------------------------------------------------------------------
    async def _handle_info(self, request: Any) -> Any:
        return web.json_response(
            {
                "name": self.pc_name,
                "server_id": self.server_id,
                "host": self._resolve_request_host(request),
                "port": self.port,
                "version": PROTOCOL_VERSION,
                "paired_count": len(self.get_paired_devices()),
            }
        )

    async def _handle_pair(self, request: Any) -> Any:
        remote_ip = request.remote or "unknown"
        now = time.monotonic()
        fails, blocked_until = self._pair_failures.get(remote_ip, (0, 0.0))
        if now < blocked_until:
            retry_after = max(1, int(blocked_until - now))
            return web.json_response({"error": "too_many_attempts", "retry_after": retry_after}, status=429)

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json"}, status=400)

        pin = str(body.get("pin") or "").strip()
        device_name = str(body.get("device_name") or "Teléfono Android").strip()[:64]
        device_id = str(body.get("device_id") or secrets.token_hex(8)).strip()[:64]

        if not pin or not secrets.compare_digest(pin, self.pin):
            fails += 1
            if fails >= 5:
                self._pair_failures[remote_ip] = (0, now + 60.0)
            else:
                self._pair_failures[remote_ip] = (fails, 0.0)
            return web.json_response({"error": "invalid_pin"}, status=403)

        self._pair_failures.pop(remote_ip, None)
        token = secrets.token_hex(32)
        devices = self.get_paired_devices()
        # Replace old token for the same device_id to avoid accumulating stale entries
        devices = {
            t: info for t, info in devices.items()
            if info.get("device_id") != device_id
        }
        devices[token] = {
            "device_id": device_id,
            "device_name": device_name,
            "paired_at": int(time.time()),
            "last_seen": int(time.time()),
        }
        await self._run_on_qt_thread_async(lambda: self.config.set("remote_paired_devices", devices))

        return web.json_response(
            {
                "ok": True,
                "token": token,
                "pc_name": self.pc_name,
                "server_id": self.server_id,
                "host": self._resolve_request_host(request),
                "port": self.port,
                "version": PROTOCOL_VERSION,
            }
        )

    async def _handle_state(self, request: Any) -> Any:
        token = self._extract_token(request)
        snap = await self._build_playback_snapshot_async(include_queue=True, token=token)
        return web.json_response(snap)

    async def _handle_library(self, request: Any) -> Any:
        token = self._extract_token(request)
        query = (request.query.get("q") or "").strip().lower()
        try:
            limit = min(5000, max(1, int(request.query.get("limit", "2000") or "2000")))
            offset = max(0, int(request.query.get("offset", "0") or "0"))
        except ValueError:
            return web.json_response({"error": "invalid_pagination"}, status=400)

        playlist = list(await self._run_on_qt_thread_async(lambda: list(getattr(self.engine, "playlist", []) or [])) or [])
        fav_set = self._get_favorites_set()
        seen_ids: Set[str] = set()
        items: List[Dict[str, Any]] = []

        for idx, track in enumerate(playlist):
            tid = self._ensure_track_id(track)
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            ser = self._serialize_track(track, index=idx, token=token, favorites_set=fav_set)
            if query:
                hay = f"{ser['title']} {ser['artist']} {ser['album']}".lower()
                if query not in hay:
                    continue
            items.append(ser)

        # Include extra DB tracks off the aiohttp event loop
        try:
            db_tracks = await asyncio.to_thread(self.db.get_all_tracks, "none")
            for db_t in db_tracks:
                tid = db_t.get("track_id") or ""
                if not tid or tid in seen_ids:
                    continue
                fp = db_t.get("file_path") or ""
                if fp and not fp.startswith("http") and not os.path.exists(fp):
                    continue
                seen_ids.add(tid)
                ser = self._serialize_track(db_t, index=-1, token=token, favorites_set=fav_set)
                if query:
                    hay = f"{ser['title']} {ser['artist']} {ser['album']}".lower()
                    if query not in hay:
                        continue
                items.append(ser)
        except Exception:
            pass

        sliced = items[offset : offset + limit]
        return web.json_response(
            {
                "total": len(items),
                "offset": offset,
                "limit": limit,
                "tracks": sliced,
            }
        )

    async def _handle_playlists(self, request: Any) -> Any:
        token = self._extract_token(request)
        fav_set = self._get_favorites_set()

        def _load_playlists() -> List[Dict[str, Any]]:
            summaries = self.db.get_playlists_summary()
            out: List[Dict[str, Any]] = []
            for pl in summaries:
                pid = pl["id"]
                tracks = self.db.get_playlist_tracks(pid)
                out.append(
                    {
                        "id": pid,
                        "name": pl["name"],
                        "track_count": len(tracks),
                        "updated_at": pl.get("updated_at", 0),
                        "tracks": [
                            self._serialize_track(t, index=i, token=token, favorites_set=fav_set)
                            for i, t in enumerate(tracks)
                        ],
                    }
                )
            return out

        result = await asyncio.to_thread(_load_playlists)
        return web.json_response({"playlists": result})

    async def _handle_playlist_detail(self, request: Any) -> Any:
        token = self._extract_token(request)
        try:
            pid = int(request.match_info["playlist_id"])
        except ValueError:
            return web.json_response({"error": "invalid_playlist_id"}, status=400)

        fav_set = self._get_favorites_set()
        pl, tracks = await asyncio.to_thread(
            lambda: (self.db.get_playlist(pid), self.db.get_playlist_tracks(pid))
        )
        if not pl:
            return web.json_response({"error": "not_found"}, status=404)
        return web.json_response(
            {
                "id": pl["id"],
                "name": pl["name"],
                "updated_at": pl.get("updated_at", 0),
                "tracks": [
                    self._serialize_track(t, index=i, token=token, favorites_set=fav_set)
                    for i, t in enumerate(tracks)
                ],
            }
        )

    async def _handle_create_playlist(self, request: Any) -> Any:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json"}, status=400)
        name = str(body.get("name") or "").strip()
        if not name:
            return web.json_response({"error": "name_required"}, status=400)
        pid = await asyncio.to_thread(self.db.create_playlist, name)
        if pid is None:
            return web.json_response({"error": "could_not_create"}, status=409)
        return web.json_response({"ok": True, "id": pid, "name": name})

    async def _handle_stream(self, request: Any) -> Any:
        track_id = urllib.parse.unquote(request.match_info["track_id"])
        track = self._find_track_by_id(track_id)
        if not track:
            return web.json_response({"error": "track_not_found"}, status=404)

        file_path = track.get("file_path") or ""
        if file_path.startswith("http://") or file_path.startswith("https://"):
            raise web.HTTPFound(location=file_path)

        if not file_path or not os.path.exists(file_path):
            return web.json_response({"error": "file_missing"}, status=404)

        ext = os.path.splitext(file_path)[1].lower()
        mime, _ = mimetypes.guess_type(file_path)
        content_type = mime or _AUDIO_MIME_FALLBACK.get(ext, "application/octet-stream")
        resp = web.FileResponse(path=file_path, headers={"Accept-Ranges": "bytes"})
        resp.content_type = content_type
        return resp

    async def _handle_art(self, request: Any) -> Any:
        track_id = urllib.parse.unquote(request.match_info["track_id"])
        cached = self._art_cache.get(track_id)
        if cached is not None:
            self._art_cache.move_to_end(track_id)
            return web.Response(body=cached[0], content_type=cached[1], headers={"Cache-Control": "public, max-age=86400"})

        track = self._find_track_by_id(track_id)
        if not track:
            return web.Response(status=404)

        # 1. Custom or cached local image file
        for key in ("custom_art_url", "art_url"):
            val = str(track.get(key) or "").strip()
            if not val:
                continue
            if val.startswith("file://"):
                val = urllib.request.url2pathname(urllib.parse.urlparse(val).path)
            if val.startswith("http://") or val.startswith("https://"):
                raise web.HTTPFound(location=val)
            if os.path.exists(val) and os.path.isfile(val):
                ext = os.path.splitext(val)[1].lower()
                if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                    return web.FileResponse(path=val, headers={"Cache-Control": "public, max-age=86400"})

        # 2. Extract embedded artwork off the event loop
        file_path = track.get("file_path") or ""
        if file_path and os.path.exists(file_path):
            extracted = await asyncio.to_thread(_extract_embedded_artwork, file_path)
            if extracted:
                data, mime = extracted
                self._art_cache[track_id] = (data, mime)
                if len(self._art_cache) > self._art_cache_max:
                    self._art_cache.popitem(last=False)
                return web.Response(body=data, content_type=mime, headers={"Cache-Control": "public, max-age=86400"})

        return web.Response(status=404)

    async def _handle_lyrics(self, request: Any) -> Any:
        track_id = urllib.parse.unquote(request.match_info["track_id"])
        lang = (request.query.get("lang") or "").strip().lower()
        track = self._find_track_by_id(track_id)
        if not track:
            return web.json_response({"error": "track_not_found"}, status=404)
        result = await asyncio.to_thread(_read_pc_lyrics, track, self.db, lang)
        return web.json_response(result)

    async def _handle_sync(self, request: Any) -> Any:
        """Bidirectional merge of favorites, playlists, and play stats by canonical key."""
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json"}, status=400)

        incoming_favs = body.get("favorites") or []
        removed_fav_keys = {str(k).strip().lower() for k in (body.get("removed_favorite_keys") or []) if k}
        incoming_playlists = body.get("playlists") or []
        incoming_stats = body.get("play_stats") or {}

        # Build canonical -> track_id lookup on PC
        known_map = self._get_all_known_tracks_map()
        ckey_to_pc_track: Dict[str, Dict[str, Any]] = {}
        for t in known_map.values():
            ck = compute_canonical_key(t.get("artist", ""), t.get("album", ""), t.get("title", ""))
            if ck and ck not in ckey_to_pc_track:
                ckey_to_pc_track[ck] = t

        # 1. Merge Favorites
        def _merge_favorites() -> List[Dict[str, Any]]:
            pc_favs = list(self.config.get("favorites", []) or [])
            by_key: Dict[str, Dict[str, Any]] = {}
            for fav in pc_favs:
                ck = compute_canonical_key(fav.get("artist", ""), fav.get("album", ""), fav.get("title", ""))
                if ck and ck not in removed_fav_keys:
                    by_key[ck] = {
                        "canonical_key": ck,
                        "title": fav.get("title", ""),
                        "artist": fav.get("artist", ""),
                        "album": fav.get("album", ""),
                        "art_url": fav.get("art_url", ""),
                    }
            for fav in incoming_favs:
                if not isinstance(fav, dict):
                    continue
                title = str(fav.get("title") or "").strip()
                artist = str(fav.get("artist") or "").strip()
                album = str(fav.get("album") or "").strip()
                if not title:
                    continue
                ck = str(fav.get("canonical_key") or compute_canonical_key(artist, album, title)).strip().lower()
                if ck and ck not in by_key and ck not in removed_fav_keys:
                    pc_match = ckey_to_pc_track.get(ck)
                    by_key[ck] = {
                        "canonical_key": ck,
                        "title": (pc_match.get("title") if pc_match else title) or title,
                        "artist": (pc_match.get("artist") if pc_match else artist) or artist,
                        "album": (pc_match.get("album") if pc_match else album) or album,
                        "art_url": (pc_match.get("art_url") if pc_match else "") or "",
                    }
            merged_list = list(by_key.values())
            self.config.set(
                "favorites",
                [
                    {
                        "title": f["title"],
                        "artist": f["artist"],
                        "album": f["album"],
                        "art_url": f.get("art_url", ""),
                    }
                    for f in merged_list
                ],
            )
            return merged_list

        merged_favorites = await self._run_on_qt_thread_async(_merge_favorites)

        # 2. Merge Playlists (SQLite) off the aiohttp event loop
        def _merge_playlists_db() -> List[Dict[str, Any]]:
            existing_pls = {pl["name"].strip().lower(): pl for pl in self.db.get_playlists_summary()}
            for in_pl in incoming_playlists:
                if not isinstance(in_pl, dict):
                    continue
                name = str(in_pl.get("name") or "").strip()
                if not name:
                    continue
                pl_rec = existing_pls.get(name.lower())
                if pl_rec is None:
                    new_id = self.db.create_playlist(name)
                    if new_id is not None:
                        pl_rec = {"id": new_id, "name": name}
                        existing_pls[name.lower()] = pl_rec
                if pl_rec is not None:
                    pid = pl_rec["id"]
                    for in_t in (in_pl.get("tracks") or []):
                        if not isinstance(in_t, dict):
                            continue
                        ck = str(
                            in_t.get("canonical_key")
                            or compute_canonical_key(in_t.get("artist", ""), in_t.get("album", ""), in_t.get("title", ""))
                        ).strip().lower()
                        pc_t = ckey_to_pc_track.get(ck)
                        if pc_t and pc_t.get("track_id"):
                            # Pasar el dict completo track_meta (add_track_to_playlist espera Dict, no str)
                            self.db.add_track_to_playlist(pid, pc_t)

            exported: List[Dict[str, Any]] = []
            for pl in self.db.get_playlists_summary():
                tracks = self.db.get_playlist_tracks(pl["id"])
                exported.append(
                    {
                        "id": pl["id"],
                        "name": pl["name"],
                        "updated_at": pl.get("updated_at", 0),
                        "tracks": [
                            {
                                "track_id": t["track_id"],
                                "canonical_key": compute_canonical_key(t.get("artist", ""), t.get("album", ""), t.get("title", "")),
                                "title": t.get("title", ""),
                                "artist": t.get("artist", ""),
                                "album": t.get("album", ""),
                                "duration_sec": int(t.get("length_sec") or 0),
                            }
                            for t in tracks
                        ],
                    }
                )
            return exported

        merged_playlists = await asyncio.to_thread(_merge_playlists_db)

        # 3. Merge Play Stats (non-destructive max merge + persistir en SQLite)
        merged_stats: Dict[str, Dict[str, int]] = {}
        for ck, t in ckey_to_pc_track.items():
            cnt = int(t.get("play_count") or 0)
            lp = int(t.get("last_played_at") or 0)
            if cnt > 0 or lp > 0:
                merged_stats[ck] = {"count": cnt, "last_played": lp}

        db_stat_updates: List[Tuple[str, int, int]] = []
        if isinstance(incoming_stats, dict):
            for raw_ck, stat in incoming_stats.items():
                if not isinstance(stat, dict):
                    continue
                ck = str(raw_ck).strip().lower()
                in_cnt = int(stat.get("count") or 0)
                in_lp = int(stat.get("last_played") or stat.get("lastPlayed") or 0)
                prev = merged_stats.get(ck, {"count": 0, "last_played": 0})
                new_cnt = max(prev["count"], in_cnt)
                new_lp = max(prev["last_played"], in_lp)
                merged_stats[ck] = {"count": new_cnt, "last_played": new_lp}
                pc_t = ckey_to_pc_track.get(ck)
                if pc_t and pc_t.get("track_id") and (new_cnt > prev["count"] or new_lp > prev["last_played"]):
                    db_stat_updates.append((pc_t["track_id"], new_cnt, new_lp))

        if db_stat_updates:
            self.db.enqueue_write(self.db.merge_play_stats_batch, db_stat_updates)

        # Refresh expanded UI if open
        def _refresh_ui() -> None:
            if self.window and hasattr(self.window, "expanded_page") and self.window.expanded_page:
                mhv = getattr(self.window.expanded_page, "music_home_view", None)
                if mhv and hasattr(mhv, "refresh_all"):
                    try:
                        mhv.refresh_all()
                    except Exception:
                        pass

        self._post_on_qt_thread(_refresh_ui)
        self.sync_completed.emit()
        synced_at = int(time.time())
        sync_snapshot = {
            "ok": True,
            "synced_at": synced_at,
            "favorites": merged_favorites,
            "playlists": merged_playlists,
            "play_stats": merged_stats,
        }
        await self._broadcast_json({"type": "sync_notify", "data": sync_snapshot, "synced_at": synced_at})

        return web.json_response(sync_snapshot)

    async def _handle_handoff_to_pc_http(self, request: Any) -> Any:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json"}, status=400)
        ok, detail = await self._execute_handoff_to_pc_async(body)
        return web.json_response({"ok": ok, "detail": detail}, status=200 if ok else 404)

    async def _handle_handoff_to_phone_http(self, request: Any) -> Any:
        token = self._extract_token(request)
        payload = await self.trigger_handoff_to_phone_async(token=token, emit_ws=True)
        return web.json_response({"ok": True, "handoff": payload})

    def _pause_local_engine(self) -> None:
        """Pausa la reproducción local en la PC sin disparar el interceptor remoto."""
        def _do_pause() -> None:
            self._bypass_interceptor = True
            try:
                self.engine.pause()
            finally:
                self._bypass_interceptor = False

        self._post_on_qt_thread(_do_pause)

    def _resume_local_engine(self) -> None:
        """Reanuda la reproducción local en la PC sin disparar el interceptor remoto."""
        def _do_resume() -> None:
            if self.active_output_device != "pc":
                return
            self._bypass_interceptor = True
            try:
                if self.engine.get_playback_status() != "Playing" and getattr(self.engine, "current_track", None):
                    self.engine.play_pause()
            finally:
                self._bypass_interceptor = False

        self._post_on_qt_thread(_do_resume)

    def set_active_output_device(self, target_device_id: str, send_handoff: bool = False) -> None:
        """Switches active playback output between 'pc' and a connected mobile device_id."""
        prev_target = self.active_output_device
        target = (target_device_id or "pc").strip()
        if target != "pc":
            clients = self.get_connected_clients()
            if not any(c.get("device_id") == target for c in clients):
                target = "pc"

        if target != "pc":
            if send_handoff:
                # Lee el estado real antes de pausar, pausa la PC con bypass y envía handoff al teléfono
                self.trigger_handoff_to_phone(target_device_id=target, emit_ws=True, force_play=True)
            else:
                self.active_output_device = target
                self.active_output_changed.emit(target)
                self._pause_local_engine()
        else:
            self.active_output_device = "pc"
            self.active_output_changed.emit("pc")
            self._schedule_broadcast(
                {
                    "type": "output_device_changed",
                    "data": {"active_output": "pc", "request_handoff": bool(prev_target != "pc" and send_handoff)},
                }
            )
            if prev_target != "pc" and send_handoff:
                self._handoff_back_gen += 1
                gen = self._handoff_back_gen
                self._schedule_send_to_device(prev_target, {"type": "request_handoff_to_pc"})

                def _schedule_fallback() -> None:
                    def _fallback_resume() -> None:
                        if self._handoff_back_gen == gen and self.active_output_device == "pc":
                            self._resume_local_engine()
                    QTimer.singleShot(900, _fallback_resume)

                self._post_on_qt_thread(_schedule_fallback)

    def _intercept_engine_action(self, action: str, payload: Dict[str, Any]) -> bool:
        """Intercepts PC UI playback actions when active output is set to a connected phone/tablet."""
        if self._bypass_interceptor or self.active_output_device == "pc":
            return False
        target_id = self.active_output_device
        # Find target client token for signed stream/art URLs
        target_token = ""
        with self._ws_lock:
            for meta in self._ws_clients.values():
                if meta.get("device_id") == target_id:
                    target_token = meta.get("token", "")
                    break
        if not target_token:
            # Target disconnected -> fall back to PC speakers
            self.active_output_device = "pc"
            self.active_output_changed.emit("pc")
            return False

        if action == "play_index":
            idx = int(payload.get("index", -1))
            playlist = list(getattr(self.engine, "playlist", []) or [])
            if 0 <= idx < len(playlist):
                track = self._serialize_track(playlist[idx], index=idx, token=target_token)
                total = len(playlist)
                start_i = max(0, idx - 20)
                end_i = min(total, start_i + 100)
                q_slice = [self._serialize_track(playlist[i], index=i, token=target_token) for i in range(start_i, end_i)]
                self._schedule_send_to_device(
                    target_id,
                    {
                        "type": "remote_play_track",
                        "data": {
                            "track": track,
                            "queue": q_slice,
                            "current_index": idx,
                            "position_ms": 0,
                            "was_playing": True,
                            "pc_name": self.pc_name,
                        },
                    },
                )
                return True
            return False

        # Forward transport controls directly to the phone/tablet
        self._schedule_send_to_device(
            target_id,
            {"type": "remote_cmd", "action": action, "payload": payload},
        )
        return True

    def _schedule_send_to_device(self, device_id: str, message: Dict[str, Any]) -> None:
        if not self._loop or not self._running:
            return
        asyncio.run_coroutine_threadsafe(self._send_to_device(device_id, message), self._loop)

    async def _send_to_device(self, device_id: str, message: Dict[str, Any]) -> None:
        with self._ws_lock:
            targets = [ws for ws, meta in self._ws_clients.items() if meta.get("device_id") == device_id]
        for ws in targets:
            try:
                await ws.send_json(message)
            except Exception:
                pass

    def _resolve_handoff_target(self, token: str = "", target_device_id: str = "") -> Tuple[str, str]:
        if token and not target_device_id:
            with self._ws_lock:
                for meta in self._ws_clients.values():
                    if meta.get("token") == token:
                        target_device_id = meta.get("device_id", "")
                        break
            if not target_device_id:
                target_device_id = (self.get_paired_devices().get(token) or {}).get("device_id", "")
        if not token and target_device_id:
            with self._ws_lock:
                for meta in self._ws_clients.values():
                    if meta.get("device_id") == target_device_id:
                        token = meta.get("token", "")
                        break
        if not token and not target_device_id:
            with self._ws_lock:
                for meta in self._ws_clients.values():
                    token = meta.get("token", "")
                    target_device_id = meta.get("device_id", "")
                    break
        return token, target_device_id

    def _finish_handoff_to_phone(
        self,
        snap: Dict[str, Any],
        target_device_id: str,
        emit_ws: bool = True,
        force_play: bool = False,
    ) -> Dict[str, Any]:
        was_playing = bool(snap.get("is_playing")) or (bool(force_play) and snap.get("track") is not None)
        if target_device_id:
            self.active_output_device = target_device_id
            self.active_output_changed.emit(target_device_id)
        self._pause_local_engine()
        handoff = {
            "track": snap.get("track"),
            "queue": snap.get("queue", []),
            "current_index": snap.get("current_index", 0),
            "position_ms": snap.get("position_ms", 0),
            "was_playing": was_playing,
            "pc_name": self.pc_name,
        }
        # Nunca hacer broadcast del token secreto de un cliente a todos los clientes WS
        if emit_ws and target_device_id:
            self._schedule_send_to_device(target_device_id, {"type": "handoff_to_phone", "data": handoff})
        return handoff

    def trigger_handoff_to_phone(
        self,
        token: str = "",
        target_device_id: str = "",
        emit_ws: bool = True,
        force_play: bool = False,
    ) -> Dict[str, Any]:
        """Pauses PC playback and sends exact-position handoff payload to the connected phone/tablet."""
        token, target_device_id = self._resolve_handoff_target(token, target_device_id)
        snap = self._build_playback_snapshot(include_queue=True, token=token)
        return self._finish_handoff_to_phone(snap, target_device_id, emit_ws=emit_ws, force_play=force_play)

    async def trigger_handoff_to_phone_async(
        self,
        token: str = "",
        target_device_id: str = "",
        emit_ws: bool = True,
        force_play: bool = False,
    ) -> Dict[str, Any]:
        token, target_device_id = self._resolve_handoff_target(token, target_device_id)
        snap = await self._build_playback_snapshot_async(include_queue=True, token=token)
        return self._finish_handoff_to_phone(snap, target_device_id, emit_ws=emit_ws, force_play=force_play)

    def _make_handoff_to_pc_fn(self, payload: Dict[str, Any]) -> Callable[[], Tuple[bool, str]]:
        track_id = str(payload.get("track_id") or "").strip()
        canonical_key = str(payload.get("canonical_key") or "").strip()
        title = str(payload.get("title") or "").strip()
        artist = str(payload.get("artist") or "").strip()
        album = str(payload.get("album") or "").strip()
        source_url = str(payload.get("source_url") or "").strip()
        position_ms = max(0, int(payload.get("position_ms") or 0))
        auto_play = bool(payload.get("auto_play", True))

        def _apply() -> Tuple[bool, str]:
            self._handoff_back_gen += 1
            self.active_output_device = "pc"
            self.active_output_changed.emit("pc")
            self._bypass_interceptor = True
            try:
                idx = -1
                if track_id:
                    idx = self._find_playlist_index_by_track_id(track_id)
                if idx < 0:
                    idx = self._find_playlist_index_by_canonical(canonical_key, title=title, artist=artist)

                if idx >= 0:
                    self.engine.play_index(idx)
                    if not auto_play:
                        self.engine.pause()
                    if position_ms > 0:
                        QTimer.singleShot(250, lambda: self.engine.player.setPosition(position_ms))
                    return True, f"matched_local_index:{idx}"

                # Fallback: buscar en la biblioteca SQLite si la pista no está en la cola activa
                db_track = self._find_track_by_id(track_id) if track_id else None
                if db_track and db_track.get("file_path") and os.path.exists(str(db_track.get("file_path"))):
                    self.engine.add_track(db_track, play_now=auto_play)
                    if position_ms > 0:
                        QTimer.singleShot(350, lambda: self.engine.player.setPosition(position_ms))
                    return True, "matched_db_track"

                if source_url.startswith("http://") or source_url.startswith("https://"):
                    meta = {
                        "title": title or "Stream desde Teléfono",
                        "artist": artist or "Artista desconocido",
                        "album": album,
                        "file_path": source_url,
                        "source_url": source_url,
                        "is_online_stream": True,
                    }
                    self.engine.add_track(meta, play_now=auto_play)
                    if position_ms > 0:
                        QTimer.singleShot(500, lambda: self.engine.player.setPosition(position_ms))
                    return True, "loaded_remote_stream"

                return False, "track_not_found_on_pc"
            finally:
                self._bypass_interceptor = False

        return _apply

    async def _execute_handoff_to_pc_async(self, payload: Dict[str, Any]) -> Tuple[bool, str]:
        try:
            res = await self._run_on_qt_thread_async(self._make_handoff_to_pc_fn(payload))
        except asyncio.TimeoutError:
            return False, "qt_timeout"
        return res if isinstance(res, tuple) else (False, "qt_timeout")

    # ------------------------------------------------------------------
    # WebSocket Handler & Command Execution
    # ------------------------------------------------------------------
    async def _handle_ws(self, request: Any) -> Any:
        token = self._extract_token(request)
        devices = self.get_paired_devices()
        dev_info = devices.get(token, {"device_name": "Teléfono", "device_id": "unknown"})

        # Generous heartbeat/timeout so locked mobile screens under brief Wi-Fi power-save stay connected
        ws = web.WebSocketResponse(heartbeat=45.0, receive_timeout=105.0)
        await ws.prepare(request)

        device_id = dev_info.get("device_id", "unknown")
        client_meta = {
            "device_id": device_id,
            "device_name": dev_info.get("device_name", "Teléfono"),
            "remote_ip": request.remote or "",
            "token": token,
            "connected_at": int(time.time()),
        }

        stale_sockets = []
        with self._ws_lock:
            if device_id and device_id != "unknown":
                for existing_ws, existing_meta in list(self._ws_clients.items()):
                    if existing_meta.get("device_id") == device_id and existing_ws is not ws:
                        stale_sockets.append(existing_ws)
            self._ws_clients[ws] = client_meta
        for old_ws in stale_sockets:
            try:
                await old_ws.close()
            except Exception:
                pass
        self._emit_clients_changed()

        try:
            # Send full initial state snapshot
            snap = await self._build_playback_snapshot_async(include_queue=True, token=token)
            await ws.send_json({"type": "state_snapshot", "data": snap})

            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except Exception:
                        continue
                    await self._handle_ws_message(ws, token, data)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            with self._ws_lock:
                removed = self._ws_clients.pop(ws, None)
                has_other_live = bool(
                    removed
                    and removed.get("device_id")
                    and any(
                        m.get("device_id") == removed.get("device_id")
                        for m in self._ws_clients.values()
                    )
                )
            if removed and not has_other_live and removed.get("device_id") == self.active_output_device:
                self.active_output_device = "pc"
                self.active_output_changed.emit("pc")
            self._emit_clients_changed()

        return ws

    async def _handle_ws_message(self, ws: Any, token: str, data: Dict[str, Any]) -> None:
        msg_type = data.get("type")
        if msg_type == "ping":
            await ws.send_json({"type": "pong", "ts": int(time.time() * 1000)})
            return

        if msg_type == "get_state":
            snap = await self._build_playback_snapshot_async(include_queue=True, token=token)
            await ws.send_json({"type": "state_snapshot", "data": snap})
            return

        if msg_type == "handoff_to_pc":
            ok, detail = await self._execute_handoff_to_pc_async(data.get("data") or data)
            await ws.send_json({"type": "handoff_ack", "ok": ok, "detail": detail})
            return

        if msg_type == "request_handoff_to_phone":
            dev_id = ""
            with self._ws_lock:
                dev_id = (self._ws_clients.get(ws) or {}).get("device_id", "")
            handoff = await self.trigger_handoff_to_phone_async(token=token, target_device_id=dev_id, emit_ws=False)
            await ws.send_json({"type": "handoff_to_phone", "data": handoff})
            return

        if msg_type == "set_output_device":
            target = str((data.get("data") or data).get("target") or "pc")
            if target == "pc":
                self.set_active_output_device("pc", send_handoff=False)
            else:
                with self._ws_lock:
                    dev_id = (self._ws_clients.get(ws) or {}).get("device_id", "")
                if dev_id:
                    self.set_active_output_device(dev_id, send_handoff=False)
            return

        if msg_type == "cmd":
            action = str(data.get("action") or "")
            payload = data.get("payload") or {}
            # Incoming playback command from phone targeting PC switches active output to PC
            if action in ("play_pause", "play", "play_index", "play_track_id", "play_playlist"):
                self.active_output_device = "pc"
                self.active_output_changed.emit("pc")
            self._dispatch_engine_command(action, payload)
            # Send immediate fresh snapshot back
            await asyncio.sleep(0.05)
            snap = await self._build_playback_snapshot_async(include_queue=False, token=token)
            await ws.send_json({"type": "playback_update", "data": snap})

    def _dispatch_engine_command(self, action: str, payload: Dict[str, Any]) -> None:
        def _exec() -> None:
            self._bypass_interceptor = True
            try:
                if action == "play_pause":
                    self.engine.play_pause()
                elif action == "play":
                    from PyQt6.QtMultimedia import QMediaPlayer
                    if self.engine.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                        self.engine.play_pause()
                elif action == "pause":
                    self.engine.pause()
                elif action == "stop":
                    self.engine.stop()
                elif action == "next":
                    self.engine.next()
                elif action == "previous":
                    self.engine.previous()
                elif action == "play_index":
                    idx = int(payload.get("index", -1))
                    if idx >= 0:
                        self.engine.play_index(idx)
                elif action == "play_track_id":
                    tid = str(payload.get("track_id") or "")
                    idx = self._find_playlist_index_by_track_id(tid)
                    if idx >= 0:
                        self.engine.play_index(idx)
                    else:
                        track = self._find_track_by_id(tid)
                        if track:
                            self.engine.add_track(track, play_now=True)
                elif action == "play_playlist":
                    pid = int(payload.get("playlist_id", -1))
                    start_idx = int(payload.get("start_index", 0))
                    if pid >= 0:
                        tracks = self.db.get_playlist_tracks(pid)
                        if tracks:
                            self.engine.set_playlist(tracks, start_index=start_idx, auto_play=True)
                elif action == "seek":
                    if "position_ms" in payload:
                        pos_ms = max(0, int(payload["position_ms"]))
                        self.engine._last_pos_sec = -1
                        self.engine.player.setPosition(pos_ms)
                    elif "position_sec" in payload:
                        self.engine.set_position(int(payload["position_sec"]))
                elif action == "set_volume":
                    vol = float(payload.get("volume", 1.0))
                    self.engine.set_volume(vol)
                elif action == "toggle_shuffle":
                    self.engine.toggle_shuffle()
                elif action == "set_shuffle":
                    self.engine.set_shuffle(bool(payload.get("enabled", False)))
                elif action == "cycle_repeat":
                    self.engine.cycle_loop_status()
                elif action == "set_repeat":
                    mode_map = {"none": "None", "all": "Playlist", "one": "Track"}
                    target = mode_map.get(str(payload.get("mode", "none")).lower(), "None")
                    self.engine.set_loop_status(target)
                elif action == "toggle_favorite":
                    curr = self.engine.current_track
                    if curr:
                        self.config.toggle_favorite(curr)
            finally:
                self._bypass_interceptor = False

        self._post_on_qt_thread(_exec)

    async def _broadcast_json(self, message: Dict[str, Any]) -> None:
        with self._ws_lock:
            clients = list(self._ws_clients.items())
        dead: List[Any] = []
        for ws, meta in clients:
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        if dead:
            with self._ws_lock:
                for ws in dead:
                    self._ws_clients.pop(ws, None)
            self._emit_clients_changed()

    async def _close_all_ws(self) -> None:
        with self._ws_lock:
            clients = list(self._ws_clients.keys())
            self._ws_clients.clear()
        for ws in clients:
            try:
                await ws.close()
            except Exception:
                pass
        self._emit_clients_changed()

    async def _close_ws_by_token(self, token: str) -> None:
        targets: List[Any] = []
        with self._ws_lock:
            for ws, meta in list(self._ws_clients.items()):
                if meta.get("token") == token:
                    targets.append(ws)
                    self._ws_clients.pop(ws, None)
        for ws in targets:
            try:
                await ws.close()
            except Exception:
                pass
        if targets:
            self._emit_clients_changed()

    def _emit_clients_changed(self) -> None:
        clients = [
            {k: v for k, v in c.items() if k != "token"}
            for c in self.get_connected_clients()
        ]
        self.clients_changed.emit(clients)
