from __future__ import annotations

import asyncio
import io
import json
import mimetypes
import os
import secrets
import socket
import threading
import time
import urllib.parse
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
    from zeroconf import IPVersion, ServiceInfo, Zeroconf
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


def get_local_lan_ip() -> str:
    """Detects the primary LAN IPv4 address without making outbound network traffic."""
    candidates: List[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            s.close()
    except Exception:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                candidates.append(ip)
    except Exception:
        pass

    return candidates[0] if candidates else "127.0.0.1"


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
        key_base = sanitize_filename(f"{artist}_{title}")
        for ext in (".lrc", ".txt"):
            candidate = os.path.join(CACHE_DIR, f"{key_base}{ext}")
            if os.path.exists(candidate):
                try:
                    with open(candidate, "r", encoding="utf-8", errors="ignore") as f:
                        raw_lrc = f.read()
                    if raw_lrc:
                        break
                except Exception:
                    pass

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
        self._art_cache: OrderedDict[str, Tuple[bytes, str]] = OrderedDict()
        self._art_cache_max = 64
        self.active_output_device: str = "pc"  # "pc" or connected client device_id
        self._bypass_interceptor: bool = False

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

    def _has_ws_clients(self) -> bool:
        with self._ws_lock:
            return bool(self._ws_clients)

    def _on_engine_state_changed(self, *args: Any) -> None:
        if not self._running or not self._loop or not self._has_ws_clients():
            return
        payload = {
            "type": "playback_update",
            "data": self._build_playback_snapshot(include_queue=False),
        }
        self._schedule_broadcast(payload)

    def _on_engine_playlist_changed(self, *args: Any) -> None:
        if not self._running or not self._loop or not self._has_ws_clients():
            return
        payload = {
            "type": "state_snapshot",
            "data": self._build_playback_snapshot(include_queue=True),
        }
        self._schedule_broadcast(payload)

    def _on_engine_position_changed(self, pos_sec: int, dur_sec: int) -> None:
        if not self._running or not self._loop or not self._has_ws_clients():
            return
        now = time.monotonic()
        if now - self._last_pos_broadcast < 1.0:
            return
        self._last_pos_broadcast = now
        payload = {
            "type": "playback_update",
            "data": self._build_playback_snapshot(include_queue=False),
        }
        self._schedule_broadcast(payload)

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

        # Start mDNS/Zeroconf advertisement
        self._start_zeroconf()

        lan_ip = self.get_lan_ip()
        print(f"[RemoteServer] Activo en http://{lan_ip}:{self.port} (UDP:{UDP_DISCOVERY_PORT}, mDNS={'ON' if self._zeroconf else 'OFF'})")
        self.status_changed.emit(True, f"http://{lan_ip}:{self.port}")

    async def _async_stop(self) -> None:
        await self._close_all_ws()
        self._stop_zeroconf()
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
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except Exception:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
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
            self._udp_transport = transport  # type: ignore[assignment]
        except Exception as e:
            print(f"[RemoteServer] Aviso: UDP discovery no disponible en :{UDP_DISCOVERY_PORT}: {e}")

    def _start_zeroconf(self) -> None:
        if not HAS_ZEROCONF:
            return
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
            zc = Zeroconf(ip_version=IPVersion.V4Only)
            zc.register_service(info)
            self._zeroconf = zc
            self._zc_info = info
        except Exception as e:
            print(f"[RemoteServer] Aviso: Zeroconf mDNS no pudo registrarse: {e}")

    def _stop_zeroconf(self) -> None:
        if self._zeroconf:
            try:
                if self._zc_info:
                    self._zeroconf.unregister_service(self._zc_info)
                self._zeroconf.close()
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

    def _serialize_track(self, track: Dict[str, Any], index: int = -1, token: str = "") -> Dict[str, Any]:
        tid = self._ensure_track_id(track)
        title = track.get("title") or "Sin título"
        artist = track.get("artist") or "Artista desconocido"
        album = track.get("album") or ""
        ckey = compute_canonical_key(artist, album, title)
        dur_sec = int(track.get("length_sec") or track.get("duration_sec") or 0)
        is_fav = False
        try:
            is_fav = bool(self.config.is_favorite(title, artist))
        except Exception:
            pass

        q_tok = f"?token={urllib.parse.quote(token)}" if token else ""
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
            "stream_path": f"/api/stream/{urllib.parse.quote(tid)}{q_tok}",
            "art_path": f"/api/art/{urllib.parse.quote(tid)}{q_tok}",
            "lyrics_path": f"/api/lyrics/{urllib.parse.quote(tid)}{q_tok}",
            "bitrate_kbps": int(track.get("bitrate_kbps") or 0),
            "sample_rate": int(track.get("sample_rate") or 0),
            "audio_quality_tier": str(track.get("audio_quality_tier") or ""),
        }

    def _get_all_known_tracks_map(self) -> Dict[str, Dict[str, Any]]:
        """Builds a map track_id -> track dict from active playlist + SQLite DB."""
        tracks_map: Dict[str, Dict[str, Any]] = {}
        try:
            for db_t in self.db.get_all_tracks(sort_by="recent"):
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

    def _build_playback_snapshot(self, include_queue: bool = True, token: str = "") -> Dict[str, Any]:
        from PyQt6.QtMultimedia import QMediaPlayer

        def _read_qt() -> Dict[str, Any]:
            state = self.engine.player.playbackState()
            status_str = {
                QMediaPlayer.PlaybackState.PlayingState: "Playing",
                QMediaPlayer.PlaybackState.PausedState: "Paused",
            }.get(state, "Stopped")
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

        snap = self._run_on_qt_thread(_read_qt)
        curr_raw = snap.pop("current_track")
        playlist_raw = snap.pop("playlist")

        snap["pc_name"] = self.pc_name
        snap["server_id"] = self.server_id
        snap["timestamp_ms"] = int(time.time() * 1000)
        snap["track"] = self._serialize_track(curr_raw, index=snap["current_index"], token=token) if curr_raw else None

        if include_queue and playlist_raw is not None:
            # Cap inline WS queue snapshot to 300 items around current index to keep WS frames snappy
            total = len(playlist_raw)
            curr_idx = max(0, snap["current_index"])
            if total <= 300:
                start_i, end_i = 0, total
            else:
                start_i = max(0, curr_idx - 50)
                end_i = min(total, start_i + 300)
            snap["queue"] = [
                self._serialize_track(playlist_raw[i], index=i, token=token)
                for i in range(start_i, end_i)
            ]
        return snap

    # ------------------------------------------------------------------
    # REST Handlers
    # ------------------------------------------------------------------
    async def _handle_info(self, request: Any) -> Any:
        return web.json_response(
            {
                "name": self.pc_name,
                "server_id": self.server_id,
                "host": self.get_lan_ip(),
                "port": self.port,
                "version": PROTOCOL_VERSION,
                "paired_count": len(self.get_paired_devices()),
            }
        )

    async def _handle_pair(self, request: Any) -> Any:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json"}, status=400)

        pin = str(body.get("pin") or "").strip()
        device_name = str(body.get("device_name") or "Teléfono Android").strip()[:64]
        device_id = str(body.get("device_id") or secrets.token_hex(8)).strip()[:64]

        if not pin or not secrets.compare_digest(pin, self.pin):
            return web.json_response({"error": "invalid_pin"}, status=403)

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
        self._run_on_qt_thread(lambda: self.config.set("remote_paired_devices", devices))

        return web.json_response(
            {
                "ok": True,
                "token": token,
                "pc_name": self.pc_name,
                "server_id": self.server_id,
                "host": self.get_lan_ip(),
                "port": self.port,
                "version": PROTOCOL_VERSION,
            }
        )

    async def _handle_state(self, request: Any) -> Any:
        token = self._extract_token(request)
        snap = self._build_playback_snapshot(include_queue=True, token=token)
        return web.json_response(snap)

    async def _handle_library(self, request: Any) -> Any:
        token = self._extract_token(request)
        query = (request.query.get("q") or "").strip().lower()
        limit = min(5000, max(1, int(request.query.get("limit", "2000") or "2000")))
        offset = max(0, int(request.query.get("offset", "0") or "0"))

        playlist = list(self._run_on_qt_thread(lambda: list(getattr(self.engine, "playlist", []) or [])))
        seen_ids: Set[str] = set()
        items: List[Dict[str, Any]] = []

        for idx, track in enumerate(playlist):
            tid = self._ensure_track_id(track)
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            ser = self._serialize_track(track, index=idx, token=token)
            if query:
                hay = f"{ser['title']} {ser['artist']} {ser['album']}".lower()
                if query not in hay:
                    continue
            items.append(ser)

        # Include extra DB tracks that might not be in the active folder playlist
        try:
            for db_t in self.db.get_all_tracks(sort_by="recent"):
                tid = db_t.get("track_id") or ""
                if not tid or tid in seen_ids:
                    continue
                fp = db_t.get("file_path") or ""
                if fp and not fp.startswith("http") and not os.path.exists(fp):
                    continue
                seen_ids.add(tid)
                ser = self._serialize_track(db_t, index=-1, token=token)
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
        summaries = self.db.get_playlists_summary()
        result: List[Dict[str, Any]] = []
        for pl in summaries:
            pid = pl["id"]
            tracks = self.db.get_playlist_tracks(pid)
            result.append(
                {
                    "id": pid,
                    "name": pl["name"],
                    "track_count": len(tracks),
                    "updated_at": pl.get("updated_at", 0),
                    "tracks": [self._serialize_track(t, index=i, token=token) for i, t in enumerate(tracks)],
                }
            )
        return web.json_response({"playlists": result})

    async def _handle_playlist_detail(self, request: Any) -> Any:
        token = self._extract_token(request)
        try:
            pid = int(request.match_info["playlist_id"])
        except ValueError:
            return web.json_response({"error": "invalid_playlist_id"}, status=400)

        pl = self.db.get_playlist(pid)
        if not pl:
            return web.json_response({"error": "not_found"}, status=404)
        tracks = self.db.get_playlist_tracks(pid)
        return web.json_response(
            {
                "id": pl["id"],
                "name": pl["name"],
                "updated_at": pl.get("updated_at", 0),
                "tracks": [self._serialize_track(t, index=i, token=token) for i, t in enumerate(tracks)],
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
        pid = self.db.create_playlist(name)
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
                val = urllib.parse.unquote(val[7:])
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

        merged_favorites = self._run_on_qt_thread(_merge_favorites)

        # 2. Merge Playlists (SQLite)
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
                        self.db.add_track_to_playlist(pid, pc_t["track_id"])

        # Export merged playlists
        merged_playlists: List[Dict[str, Any]] = []
        for pl in self.db.get_playlists_summary():
            tracks = self.db.get_playlist_tracks(pl["id"])
            merged_playlists.append(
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

        # 3. Merge Play Stats (non-destructive max merge)
        merged_stats: Dict[str, Dict[str, int]] = {}
        for ck, t in ckey_to_pc_track.items():
            cnt = int(t.get("play_count") or 0)
            lp = int(t.get("last_played_at") or 0)
            if cnt > 0 or lp > 0:
                merged_stats[ck] = {"count": cnt, "last_played": lp}

        if isinstance(incoming_stats, dict):
            for raw_ck, stat in incoming_stats.items():
                if not isinstance(stat, dict):
                    continue
                ck = str(raw_ck).strip().lower()
                in_cnt = int(stat.get("count") or 0)
                in_lp = int(stat.get("last_played") or stat.get("lastPlayed") or 0)
                prev = merged_stats.get(ck, {"count": 0, "last_played": 0})
                merged_stats[ck] = {
                    "count": max(prev["count"], in_cnt),
                    "last_played": max(prev["last_played"], in_lp),
                }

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
        ok, detail = self._execute_handoff_to_pc(body)
        return web.json_response({"ok": ok, "detail": detail}, status=200 if ok else 404)

    async def _handle_handoff_to_phone_http(self, request: Any) -> Any:
        token = self._extract_token(request)
        payload = self.trigger_handoff_to_phone(token=token)
        return web.json_response({"ok": True, "handoff": payload})

    def set_active_output_device(self, target_device_id: str, send_handoff: bool = False) -> None:
        """Switches active playback output between 'pc' and a connected mobile device_id."""
        target = (target_device_id or "pc").strip()
        if target != "pc":
            clients = self.get_connected_clients()
            if not any(c.get("device_id") == target for c in clients):
                target = "pc"
        self.active_output_device = target
        self.active_output_changed.emit(target)
        if target != "pc":
            self._post_on_qt_thread(lambda: self.engine.pause())
            if send_handoff:
                self.trigger_handoff_to_phone(target_device_id=target)
        else:
            self._schedule_broadcast({"type": "output_device_changed", "data": {"active_output": "pc"}})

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

    def trigger_handoff_to_phone(self, token: str = "", target_device_id: str = "") -> Dict[str, Any]:
        """Pauses PC playback and sends exact-position handoff payload to the connected phone/tablet."""
        if not token and target_device_id:
            with self._ws_lock:
                for meta in self._ws_clients.values():
                    if meta.get("device_id") == target_device_id:
                        token = meta.get("token", "")
                        break
        if not token:
            with self._ws_lock:
                for meta in self._ws_clients.values():
                    token = meta.get("token", "")
                    if not target_device_id:
                        target_device_id = meta.get("device_id", "")
                    break

        snap = self._build_playback_snapshot(include_queue=True, token=token)
        was_playing = bool(snap.get("is_playing"))
        self._post_on_qt_thread(lambda: self.engine.pause())
        if target_device_id:
            self.active_output_device = target_device_id
            self.active_output_changed.emit(target_device_id)
        handoff = {
            "track": snap.get("track"),
            "queue": snap.get("queue", []),
            "current_index": snap.get("current_index", 0),
            "position_ms": snap.get("position_ms", 0),
            "was_playing": was_playing,
            "pc_name": self.pc_name,
        }
        if target_device_id:
            self._schedule_send_to_device(target_device_id, {"type": "handoff_to_phone", "data": handoff})
        else:
            self._schedule_broadcast({"type": "handoff_to_phone", "data": handoff})
        return handoff

    def _execute_handoff_to_pc(self, payload: Dict[str, Any]) -> Tuple[bool, str]:
        """Receives playback handoff from phone, switches output back to PC, and seeks to position_ms."""
        track_id = str(payload.get("track_id") or "").strip()
        canonical_key = str(payload.get("canonical_key") or "").strip()
        title = str(payload.get("title") or "").strip()
        artist = str(payload.get("artist") or "").strip()
        album = str(payload.get("album") or "").strip()
        source_url = str(payload.get("source_url") or "").strip()
        position_ms = max(0, int(payload.get("position_ms") or 0))
        auto_play = bool(payload.get("auto_play", True))

        def _apply() -> Tuple[bool, str]:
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

                # If phone/tablet passed a direct HTTP stream URL (e.g. its LocalMediaServer or online stream), play it directly on PC!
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

        return self._run_on_qt_thread(_apply)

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
            snap = self._build_playback_snapshot(include_queue=True, token=token)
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
            snap = self._build_playback_snapshot(include_queue=True, token=token)
            await ws.send_json({"type": "state_snapshot", "data": snap})
            return

        if msg_type == "handoff_to_pc":
            ok, detail = self._execute_handoff_to_pc(data.get("data") or data)
            await ws.send_json({"type": "handoff_ack", "ok": ok, "detail": detail})
            return

        if msg_type == "request_handoff_to_phone":
            dev_id = ""
            with self._ws_lock:
                dev_id = (self._ws_clients.get(ws) or {}).get("device_id", "")
            handoff = self.trigger_handoff_to_phone(token=token, target_device_id=dev_id)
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
            snap = self._build_playback_snapshot(include_queue=False, token=token)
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
                    self.engine.loop_status = target
                    self.config.set("loop_mode", target)
                    self.engine.loop_status_changed.emit(target)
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
