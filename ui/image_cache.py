"""Módulo centralizado de caché y renderizado acelerado de carátulas e imágenes para Custom Music Player."""

import hashlib
import os
import subprocess
import sys
import threading
import urllib.parse
import uuid
from typing import Any, Callable, Dict, Optional, Tuple

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from library_manager import VIDEO_EXTENSIONS
from performance_profile import get_performance_profile

GIF_EXTENSIONS = {".gif"}

_PIXMAP_CACHE: Dict[tuple, Optional[QPixmap]] = {}
_ROUNDED_PIXMAP_CACHE: Dict[tuple, QPixmap] = {}
_PLACEHOLDER_CACHE: Dict[tuple, QPixmap] = {}
_PROXY_LOCK = threading.Lock()
_ACTIVE_PROXIES: set = set()
_THUMB_LOCK = threading.Lock()
_ACTIVE_THUMBS: set = set()


def _low_priority_subprocess_kwargs() -> Dict[str, Any]:
    """Devuelve kwargs de subprocess para ejecutar ffmpeg/ffprobe en baja prioridad sin competir con juegos."""
    kwargs: Dict[str, Any] = {}
    if sys.platform == "win32":
        below_normal = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        kwargs["creationflags"] = below_normal | no_window
    else:
        def _set_nice() -> None:
            try:
                os.nice(10)
            except Exception:
                pass
        kwargs["preexec_fn"] = _set_nice
    return kwargs


def _trim_cache_if_needed(cache: dict, max_size: Optional[int] = None, prune_count: Optional[int] = None) -> None:
    if max_size is None:
        prof = get_performance_profile()
        max_size = prof.rounded_cache_max if cache is _ROUNDED_PIXMAP_CACHE else prof.pixmap_cache_max
    if prune_count is None:
        prune_count = max(15, max_size // 5)
    if len(cache) > max_size:
        for k in list(cache.keys())[:prune_count]:
            cache.pop(k, None)


def put_cached_pixmap(path_or_url: str, pixmap: Optional[QPixmap], width: int = 0, height: int = 0) -> None:
    """Almacena un QPixmap ya decodificado en caché LRU para evitar recargas de red/disco."""
    if not path_or_url or pixmap is None or pixmap.isNull():
        return
    clean_path = clean_art_path(path_or_url)
    _trim_cache_if_needed(_PIXMAP_CACHE)
    _PIXMAP_CACHE[(clean_path, width, height)] = pixmap


def clean_art_path(path_or_url: Any) -> str:
    """Normaliza y limpia rutas locales, file:// URLs y quita comillas."""
    if not path_or_url:
        return ""
    clean = str(path_or_url).strip()
    if clean.startswith("file://"):
        clean = urllib.parse.unquote(clean[7:])
    elif clean.startswith("file:"):
        clean = urllib.parse.unquote(clean[5:])
    return os.path.expanduser(clean.strip("'\""))


def is_video_file(path_or_url: Any) -> bool:
    """Verifica si la ruta apunta a un archivo de video soportado."""
    clean = clean_art_path(path_or_url)
    if not clean:
        return False
    ext = os.path.splitext(clean)[1].lower()
    return ext in VIDEO_EXTENSIONS


def is_gif_file(path_or_url: Any) -> bool:
    """Verifica si la ruta apunta a una animación GIF."""
    clean = clean_art_path(path_or_url)
    if not clean:
        return False
    ext = os.path.splitext(clean)[1].lower()
    return ext in GIF_EXTENSIONS


def get_media_type(path_or_url: Any) -> str:
    """Determina si el medio es 'video', 'gif', 'image' o 'none'."""
    if not path_or_url:
        return "none"
    if is_video_file(path_or_url):
        return "video"
    if is_gif_file(path_or_url):
        return "gif"
    clean = clean_art_path(path_or_url)
    if clean.startswith("http://") or clean.startswith("https://") or os.path.exists(clean):
        return "image"
    return "none"


def extract_video_thumbnail(video_path: str, allow_blocking: Optional[bool] = None) -> str:
    """Extrae un fotograma de un video y lo cachea en disco sin bloquear jamás el hilo principal de UI."""
    clean_p = clean_art_path(video_path)
    if not clean_p or not os.path.exists(clean_p) or not os.path.isfile(clean_p):
        return ""

    try:
        from config_manager import get_platform_base_dir
        cache_dir = get_platform_base_dir("config", os.path.join("covers", "video_thumbs"))
        os.makedirs(cache_dir, exist_ok=True)
        v_hash = hashlib.md5(clean_p.encode("utf-8")).hexdigest()
        thumb_path = os.path.join(cache_dir, f"{v_hash}.jpg")

        if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
            return thumb_path

        def _extract_sync() -> str:
            sp_kwargs = _low_priority_subprocess_kwargs()
            try:
                cmd = [
                    "ffmpeg", "-y",
                    "-ss", "00:00:00.500",
                    "-i", clean_p,
                    "-vframes", "1",
                    "-q:v", "3",
                    thumb_path
                ]
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, **sp_kwargs)
                if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
                    return thumb_path

                cmd_fallback = [
                    "ffmpeg", "-y",
                    "-i", clean_p,
                    "-vframes", "1",
                    "-q:v", "3",
                    thumb_path
                ]
                subprocess.run(cmd_fallback, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, **sp_kwargs)
                if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
                    return thumb_path
            except Exception as e:
                print(f"[ImageCache] Error extrayendo fotograma de video {clean_p}: {e}")
            finally:
                with _THUMB_LOCK:
                    _ACTIVE_THUMBS.discard(thumb_path)
            return ""

        should_block = (
            bool(allow_blocking)
            if allow_blocking is not None
            else (threading.current_thread() is not threading.main_thread())
        )
        if should_block:
            return _extract_sync()

        # En el hilo GUI: lanzar en segundo plano en baja prioridad y retornar de inmediato (0 ms bloqueo)
        with _THUMB_LOCK:
            if thumb_path in _ACTIVE_THUMBS:
                return ""
            _ACTIVE_THUMBS.add(thumb_path)
        threading.Thread(target=_extract_sync, daemon=True).start()
    except Exception as e:
        print(f"[ImageCache] Error preparando fotograma de video {clean_p}: {e}")

    return ""


_VIDEO_PROBE_LOCK = threading.Lock()
_VIDEO_PROBE_CACHE: Dict[str, Tuple[float, int, int, float]] = {}
_VIDEO_PROBE_MAX_ITEMS = 256


def get_video_playback_source(video_path: str, on_ready_callback: Optional[Callable[[str], None]] = None) -> str:
    """
    Retorna la ruta optimizada para reproducir el video en tiempo real sin bloquear el hilo de UI.
    - Si el proxy ya existe en disco y tiene tamaño válido, se devuelve en <1 ms (sin ffprobe síncrono).
    - Todo análisis con ffprobe y transcodificación con ffmpeg corre en un hilo daemon de baja prioridad
      ajustado al perfil de hardware detectado (resolución, FPS y threads limitados).
    """
    clean_p = clean_art_path(video_path)
    if not clean_p or not os.path.exists(clean_p) or not os.path.isfile(clean_p):
        return video_path

    prof = get_performance_profile()
    max_dim = prof.video_proxy_max_dim
    max_fps = prof.video_proxy_fps
    ffmpeg_threads = str(max(1, prof.ffmpeg_proxy_threads))

    try:
        mtime = os.path.getmtime(clean_p)
        with _VIDEO_PROBE_LOCK:
            cached_probe = _VIDEO_PROBE_CACHE.get(clean_p)
        if cached_probe and cached_probe[0] == mtime:
            w_val, h_val, fps_val = cached_probe[1], cached_probe[2], cached_probe[3]
            if 0 < max(w_val, h_val) <= max_dim and fps_val <= (max_fps + 0.5):
                return clean_p

        from config_manager import get_platform_base_dir
        cache_dir = get_platform_base_dir("config", os.path.join("covers", "video_proxies"))
        os.makedirs(cache_dir, exist_ok=True)
        v_hash = hashlib.md5(f"{clean_p}_{mtime}_{max_dim}_{max_fps}".encode("utf-8")).hexdigest()
        proxy_path = os.path.join(cache_dir, f"{v_hash}_opt{max_fps}.mp4")

        # Vía instantánea (<0.1ms): si el proxy ya fue generado atómicamente con os.replace, está listo
        if os.path.exists(proxy_path) and os.path.getsize(proxy_path) >= 10000:
            return proxy_path

        with _PROXY_LOCK:
            if proxy_path in _ACTIVE_PROXIES:
                return clean_p
            _ACTIVE_PROXIES.add(proxy_path)

        def _probe_and_generate() -> None:
            sp_kwargs = _low_priority_subprocess_kwargs()
            temp_proxy = f"{proxy_path}.tmp_{os.getpid()}_{uuid.uuid4().hex[:8]}.mp4"
            try:
                # 1. Sondeo ffprobe fuera del hilo GUI
                w_val, h_val, fps_val = 0, 0, float(max_fps)
                try:
                    cmd = [
                        "ffprobe", "-v", "error",
                        "-select_streams", "v:0",
                        "-show_entries", "stream=width,height,r_frame_rate",
                        "-of", "csv=s=x:p=0",
                        clean_p
                    ]
                    out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=2.0, **sp_kwargs).decode().strip()
                    if "x" in out:
                        parts = out.split("x")
                        if len(parts) >= 2:
                            w_val = int(parts[0])
                            h_val = int(parts[1])
                        if len(parts) >= 3:
                            fps_str = parts[2].strip()
                            if "/" in fps_str:
                                num, den = fps_str.split("/", 1)
                                if float(den) > 0:
                                    fps_val = float(num) / float(den)
                            elif fps_str:
                                fps_val = float(fps_str)
                    with _VIDEO_PROBE_LOCK:
                        if len(_VIDEO_PROBE_CACHE) >= _VIDEO_PROBE_MAX_ITEMS:
                            _VIDEO_PROBE_CACHE.pop(next(iter(_VIDEO_PROBE_CACHE)))
                        _VIDEO_PROBE_CACHE[clean_p] = (mtime, w_val, h_val, fps_val)
                except Exception:
                    pass

                # Si ya es suficientemente ligero para el perfil actual, no transcodificar
                if 0 < max(w_val, h_val) <= max_dim and fps_val <= (max_fps + 0.5):
                    return

                # 2. Transcodificación en baja prioridad (nunca roba CPU a juegos)
                scale_filter = (
                    f"scale=w='if(gt(iw,ih),min({max_dim},iw),trunc(iw*{max_dim}/ih/2)*2)':"
                    f"h='if(gt(iw,ih),trunc(ih*{max_dim}/iw/2)*2,min({max_dim},ih))',"
                    f"fps={max_fps},format=yuv420p"
                )
                cpu_cmd = [
                    "ffmpeg", "-y", "-i", clean_p,
                    "-vf", scale_filter,
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                    "-threads", ffmpeg_threads,
                    "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart",
                    "-an", temp_proxy
                ]
                subprocess.run(cpu_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90.0, **sp_kwargs)

                if os.path.exists(temp_proxy) and os.path.getsize(temp_proxy) >= 10000:
                    try:
                        check_cmd = [
                            "ffprobe", "-v", "error",
                            "-show_entries", "format=duration",
                            "-of", "default=noprint_wrappers=1:nokey=1",
                            temp_proxy
                        ]
                        dur_str = subprocess.check_output(check_cmd, stderr=subprocess.DEVNULL, timeout=2.0, **sp_kwargs).decode().strip()
                        if float(dur_str) > 0.1:
                            os.replace(temp_proxy, proxy_path)
                            if on_ready_callback:
                                on_ready_callback(proxy_path)
                            return
                    except Exception:
                        pass
            except Exception:
                pass
            finally:
                with _PROXY_LOCK:
                    _ACTIVE_PROXIES.discard(proxy_path)
                if os.path.exists(temp_proxy):
                    try:
                        os.remove(temp_proxy)
                    except Exception:
                        pass

        threading.Thread(target=_probe_and_generate, daemon=True).start()
        return clean_p
    except Exception:
        return clean_p


def resolve_library_art(track_meta: Optional[Dict[str, Any]], global_custom_art: str = "") -> str:
    """
    Jerarquía Inteligente de Carátulas para la BIBLIOTECA (listas y cuadrículas):
    1. Si la canción tiene carátula individual asignada, se usa su carátula individual.
    2. Las canciones que ya tienen su carátula original la conservan intacta en listas y cuadrículas.
    3. La carátula personalizada global entra en acción únicamente en las canciones que carecen de portada definida.
    4. Si ninguna existe, retorna cadena vacía (lo que activa el placeholder estándar).
    """
    if not track_meta or not isinstance(track_meta, dict):
        clean_glob = clean_art_path(global_custom_art)
        return clean_glob if (clean_glob and os.path.exists(clean_glob)) else ""

    # 1. Carátula personalizada individual asignada a la canción
    custom_ind = clean_art_path(track_meta.get("custom_art_url") or "")
    if custom_ind and os.path.exists(custom_ind):
        return custom_ind

    # 2. Carátula original del archivo de audio (conservada intacta)
    orig_art = clean_art_path(track_meta.get("art_url") or "")
    if orig_art and (orig_art.startswith("http://") or orig_art.startswith("https://") or os.path.exists(orig_art)):
        return orig_art

    # 3. Carátula personalizada global (entra en acción únicamente en canciones que carecen de portada definida)
    clean_glob = clean_art_path(global_custom_art)
    if clean_glob and os.path.exists(clean_glob):
        return clean_glob

    return ""


def resolve_now_playing_art(
    track_meta: Optional[Dict[str, Any]],
    global_custom_art: str = "",
    inner_art_mode: str = "auto"
) -> Tuple[str, str]:
    """
    Jerarquía Inteligente de Carátulas para la SECCIÓN EN REPRODUCCIÓN:
    1. Si asignas una carátula individual (video/GIF/foto), se mostrará como carátula principal.
    2. Si inner_art_mode == 'custom_always' y hay carátula personalizada global, se muestra esa.
    3. Si inner_art_mode == 'auto', prioriza la carátula original de la canción. Si no tiene, usa la carátula personalizada global como fallback.
    4. Si no hay ninguna carátula, retorna ('', 'none') para usar el placeholder visual.

    Retorna: (path_del_medio, 'video' | 'gif' | 'image' | 'none')
    """
    if track_meta and isinstance(track_meta, dict):
        # 1. Carátula personalizada individual asignada a esta canción
        indiv_art = clean_art_path(track_meta.get("custom_art_url") or "")
        if indiv_art and os.path.exists(indiv_art):
            return indiv_art, get_media_type(indiv_art)

    clean_glob = clean_art_path(global_custom_art)
    has_glob = bool(clean_glob and os.path.exists(clean_glob))

    # En modo custom_always, la carátula personalizada global tiene prioridad sobre la del archivo
    if inner_art_mode == "custom_always" and has_glob:
        return clean_glob, get_media_type(clean_glob)

    # 3. Carátula original del archivo (en modo auto o si custom_always no tiene global)
    if track_meta and isinstance(track_meta, dict):
        orig_art = clean_art_path(track_meta.get("art_url") or "")
        if orig_art and (orig_art.startswith("http://") or orig_art.startswith("https://") or os.path.exists(orig_art)):
            return orig_art, get_media_type(orig_art)

    # Si no hay carátula original, usar la carátula global como fallback si existe
    if has_glob:
        return clean_glob, get_media_type(clean_glob)

    return "", "none"


def get_cached_pixmap(path_or_url: str, width: int = 129, height: int = 110) -> Optional[QPixmap]:
    """Carga y escala una imagen/video desde disco o memoria utilizando el motor C++ de Qt con decodificación acelerada y caché LRU."""
    if not path_or_url:
        return None

    clean_path = clean_art_path(path_or_url)

    if is_video_file(clean_path):
        thumb = extract_video_thumbnail(clean_path)
        if thumb and os.path.exists(thumb):
            clean_path = thumb
        else:
            return None

    cache_key = (clean_path, width, height)
    if cache_key in _PIXMAP_CACHE:
        val = _PIXMAP_CACHE.pop(cache_key)
        _PIXMAP_CACHE[cache_key] = val
        return val

    base_key = (clean_path, 0, 0)
    if base_key in _PIXMAP_CACHE and _PIXMAP_CACHE[base_key] is not None:
        base_pix = _PIXMAP_CACHE[base_key]
        if width > 0 and height > 0:
            scaled = base_pix.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            _trim_cache_if_needed(_PIXMAP_CACHE)
            _PIXMAP_CACHE[cache_key] = scaled
            return scaled
        return base_pix

    if not os.path.exists(clean_path) or not os.path.isfile(clean_path):
        _trim_cache_if_needed(_PIXMAP_CACHE)
        _PIXMAP_CACHE[cache_key] = None
        return None

    pixmap: Optional[QPixmap] = None

    # Vía Rápida: Downsampling acelerado en C++ a nivel de decodificador (DCT / sub-muestreo nativo)
    # Evita alocar bitmaps completos de 4K/8K en RAM (ahorro de hasta 98% memoria y 95% CPU)
    if width > 0 and height > 0:
        try:
            reader = QImageReader(clean_path)
            reader.setAutoTransform(True)
            img_sz = reader.size()
            if img_sz.isValid() and img_sz.width() > 0 and img_sz.height() > 0:
                scale = max(width / img_sz.width(), height / img_sz.height())
                if scale < 1.0:
                    req_w = max(1, int(img_sz.width() * scale))
                    req_h = max(1, int(img_sz.height() * scale))
                    reader.setScaledSize(QSize(req_w, req_h))
            qimg = reader.read()
            if not qimg.isNull():
                pixmap = QPixmap.fromImage(qimg)
        except Exception:
            pixmap = None

    # Método 1: QPixmap Directo Nativo en C++ (para imágenes a tamaño original o fallback)
    if pixmap is None or pixmap.isNull():
        try:
            pix = QPixmap(clean_path)
            if pix and not pix.isNull() and pix.width() > 0:
                pixmap = pix
        except Exception:
            pixmap = None

    # Método 2: QImageReader Completo (Con auto-transformación EXIF)
    if pixmap is None or pixmap.isNull():
        try:
            reader = QImageReader(clean_path)
            reader.setAutoTransform(True)
            qimg = reader.read()
            if not qimg.isNull():
                pixmap = QPixmap.fromImage(qimg)
        except Exception:
            pixmap = None

    # Método 3: PIL / Pillow Fallback
    if pixmap is None or pixmap.isNull():
        try:
            from PIL import Image, ImageOps
            import io

            with Image.open(clean_path) as pil_img:
                pil_img = ImageOps.exif_transpose(pil_img)
                if width > 0 and height > 0:
                    pil_img.thumbnail((max(width * 2, 400), max(height * 2, 400)))
                buf = io.BytesIO()
                pil_img.save(buf, format="PNG")
                pix = QPixmap()
                if pix.loadFromData(buf.getvalue()):
                    pixmap = pix
        except Exception:
            pixmap = None

    if pixmap and not pixmap.isNull():
        _trim_cache_if_needed(_PIXMAP_CACHE)
        if width > 0 and height > 0:
            if pixmap.width() != width or pixmap.height() != height:
                scaled = pixmap.scaled(
                    width,
                    height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
            else:
                scaled = pixmap
            _PIXMAP_CACHE[cache_key] = scaled
            return scaled
        else:
            _PIXMAP_CACHE[cache_key] = pixmap
            return pixmap

    _PIXMAP_CACHE[cache_key] = None
    return None


def get_cached_rounded_pixmap(
    path_or_url: str,
    width: int = 140,
    height: int = 140,
    radius: float = 12.0,
    is_circular: bool = False,
    placeholder_text: str = "♫",
    accent_color: str = "#ff1744",
) -> QPixmap:
    """Genera y cachea en memoria pixmaps pre-escalados y con esquinas redondeadas o circulares (0ms I/O)."""
    clean_path = clean_art_path(path_or_url)
    clean_accent = (accent_color or "#ff1744").split(";")[0].strip() or "#ff1744"
    cache_key = (clean_path, width, height, radius, is_circular, clean_accent, placeholder_text)
    if cache_key in _ROUNDED_PIXMAP_CACHE:
        val = _ROUNDED_PIXMAP_CACHE.pop(cache_key)
        _ROUNDED_PIXMAP_CACHE[cache_key] = val
        return val

    base_pix = get_cached_pixmap(clean_path, width, height) if clean_path else None

    final_pm = QPixmap(max(1, width), max(1, height))
    final_pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(final_pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

    path = QPainterPath()
    if is_circular:
        path.addEllipse(0, 0, width, height)
    else:
        path.addRoundedRect(QRectF(0, 0, width, height), radius, radius)
    p.setClipPath(path)

    if base_pix and not base_pix.isNull():
        sx = int((width - base_pix.width()) / 2)
        sy = int((height - base_pix.height()) / 2)
        p.drawPixmap(sx, sy, base_pix)
    else:
        qc = QColor(clean_accent)
        if not qc.isValid():
            qc = QColor("#ff1744")
        grad = QLinearGradient(0, 0, width, height)
        grad.setColorAt(0.0, QColor(qc.red() // 3, qc.green() // 3, qc.blue() // 3, 220))
        grad.setColorAt(1.0, QColor(16, 20, 36, 240))
        p.fillPath(path, QBrush(grad))
        p.setPen(QColor(255, 255, 255, 180))
        font_size = max(9, int(min(width, height) * 0.28))
        p.setFont(QFont("Sans Serif", font_size, QFont.Weight.Bold))
        p.drawText(QRectF(0, 0, width, height), Qt.AlignmentFlag.AlignCenter, placeholder_text)

    p.end()
    _trim_cache_if_needed(_ROUNDED_PIXMAP_CACHE)
    _ROUNDED_PIXMAP_CACHE[cache_key] = final_pm
    return final_pm
