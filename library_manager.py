import hashlib
import os
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QThread, pyqtSignal, QObject

try:
    import mutagen
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3, APIC
    from mutagen.mp4 import MP4
    HAS_MUTAGEN = True
except ImportError:
    HAS_MUTAGEN = False

try:
    from tinytag import TinyTag
    HAS_TINYTAG = True
except ImportError:
    HAS_TINYTAG = False

from config_manager import get_platform_base_dir

CACHE_DIR = get_platform_base_dir("config", "covers")
AUDIO_EXTENSIONS = {".mp3", ".flac", ".wav", ".m4a", ".ogg", ".opus", ".aac", ".wma"}
VIDEO_EXTENSIONS = {
    ".mp4", ".webm", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".m4v",
    ".ts", ".mts", ".m2ts", ".ogv", ".3gp", ".mpg", ".mpeg", ".vob"
}
SUPPORTED_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS

UNKNOWN_ARTIST = "Artista desconocido"
UNKNOWN_ALBUM = "Álbum desconocido"
LOADING_METADATA = "Cargando metadatos..."


def ensure_cache_dir() -> None:
    os.makedirs(CACHE_DIR, exist_ok=True)


def get_track_id(file_path: str) -> str:
    return hashlib.md5(file_path.encode("utf-8")).hexdigest()


def extract_cover_art(file_path: str, track_id: str) -> str:
    """Extrae la carátula incrustada y la guarda en la caché local de forma ultra-rápida."""
    ensure_cache_dir()
    cache_path = os.path.join(CACHE_DIR, f"{track_id}.jpg")
    if os.path.exists(cache_path):
        return f"file://{cache_path}"

    ext = os.path.splitext(file_path)[1].lower()
    if ext in VIDEO_EXTENSIONS:
        try:
            from ui.image_cache import extract_video_thumbnail
            thumb = extract_video_thumbnail(file_path)
            if thumb and os.path.exists(thumb):
                return f"file://{thumb}"
        except Exception:
            pass
        return ""

    if not HAS_MUTAGEN:
        return ""

    try:
        image_data = None

        if ext == ".mp3":
            try:
                tags = ID3(file_path)
                image_data = next((tag.data for tag in tags.values() if isinstance(tag, APIC)), None)
            except Exception:
                pass
        elif ext == ".flac":
            try:
                audio = FLAC(file_path)
                if audio.pictures:
                    image_data = audio.pictures[0].data
            except Exception:
                pass
        elif ext == ".m4a":
            try:
                audio = MP4(file_path)
                covers = audio.tags.get("covr") if audio.tags else None
                if covers:
                    image_data = bytes(covers[0])
            except Exception:
                pass
        else:
            try:
                audio = mutagen.File(file_path)
                if audio and getattr(audio, "tags", None):
                    for key in audio.tags:
                        if "APIC" in key:
                            image_data = audio.tags[key].data
                            break
            except Exception:
                pass

        if image_data:
            # Escritura atómica en binario (evita lecturas truncadas entre hilos concurrentes)
            tmp_path = f"{cache_path}.{os.getpid()}.{hash(file_path) & 0xFFFF:04x}.tmp"
            try:
                with open(tmp_path, "wb") as f:
                    f.write(image_data)
                os.replace(tmp_path, cache_path)
                return f"file://{cache_path}"
            except Exception:
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except OSError:
                    pass
    except Exception as e:
        print(f"[LibraryManager] Error extrayendo carátula de {file_path}: {e}")

    return ""


def read_track_metadata(file_path: str) -> Dict[str, Any]:
    """Lee metadatos con fallbacks ultra-rápidos entre TinyTag, Mutagen y caché de carátula."""
    base_name = os.path.splitext(os.path.basename(file_path))[0] if file_path else "Desconocido"
    track_id = get_track_id(file_path) if file_path else ""
    title = base_name
    artist = UNKNOWN_ARTIST
    album = UNKNOWN_ALBUM
    length_sec = 0
    art_url = ""
    bitrate_kbps = 0
    sample_rate = 0
    channels = 0
    ext_lower = os.path.splitext(file_path)[1].lower() if file_path else ""

    if not file_path or not os.path.exists(file_path):
        return {
            "file_path": file_path or "",
            "title": title,
            "artist": artist,
            "album": album,
            "length_sec": length_sec,
            "art_url": art_url,
            "track_id": track_id,
        }

    # 1. Comprobación instantánea de carátula pre-cachead en disco (0ms I/O extra)
    cache_path = os.path.join(CACHE_DIR, f"{track_id}.jpg")
    if os.path.exists(cache_path):
        art_url = f"file://{cache_path}"

    try:
        if HAS_TINYTAG:
            try:
                tag = TinyTag.get(file_path)
                if tag:
                    if tag.title and tag.title.strip():
                        title = tag.title.strip()
                    if tag.artist and tag.artist.strip():
                        artist = tag.artist.strip()
                    if tag.album and tag.album.strip():
                        album = tag.album.strip()
                    if tag.duration:
                        length_sec = int(tag.duration)
                    if getattr(tag, "bitrate", None):
                        bitrate_kbps = int(round(float(tag.bitrate)))
                    if getattr(tag, "samplerate", None):
                        sample_rate = int(tag.samplerate)
                    if getattr(tag, "channels", None):
                        channels = int(tag.channels)
            except Exception:
                pass

        if HAS_MUTAGEN and (length_sec == 0 or bitrate_kbps == 0 or artist in (UNKNOWN_ARTIST, LOADING_METADATA) or title == base_name):
            try:
                audio = mutagen.File(file_path)
                if audio is not None:
                    if length_sec == 0 and getattr(audio.info, "length", 0):
                        length_sec = int(audio.info.length)
                    if bitrate_kbps == 0 and getattr(audio.info, "bitrate", 0):
                        bitrate_kbps = int(round(float(audio.info.bitrate) / 1000.0))
                    if sample_rate == 0 and getattr(audio.info, "sample_rate", 0):
                        sample_rate = int(audio.info.sample_rate)
                    if channels == 0 and getattr(audio.info, "channels", 0):
                        channels = int(audio.info.channels)
                    tags = getattr(audio, "tags", None)
                    if tags is None and hasattr(audio, "get"):
                        tags = audio

                    if tags is not None:
                        if title == base_name or not title:
                            for key in ("title", "TITLE", "Title", "TIT2", "tracktitle"):
                                value = tags.get(key)
                                if value:
                                    title = str(value[0]).strip() if isinstance(value, list) else str(value).strip()
                                    break
                        if artist in (UNKNOWN_ARTIST, LOADING_METADATA):
                            for key in ("artist", "ARTIST", "Artist", "TPE1", "performer", "PERFORMER", "composer", "author"):
                                value = tags.get(key)
                                if value:
                                    artist = str(value[0]).strip() if isinstance(value, list) else str(value).strip()
                                    break
                        if album in (UNKNOWN_ALBUM, ""):
                            for key in ("album", "ALBUM", "Album", "TALB"):
                                value = tags.get(key)
                                if value:
                                    album = str(value[0]).strip() if isinstance(value, list) else str(value).strip()
                                    break
            except Exception:
                pass

        if not artist or artist in (UNKNOWN_ARTIST, LOADING_METADATA):
            if " - " in base_name:
                artist, guessed_title = base_name.split(" - ", 1)
                artist = artist.strip()
                if title == base_name:
                    title = guessed_title.strip()
            else:
                artist = UNKNOWN_ARTIST

        if not art_url:
            try:
                art_url = extract_cover_art(file_path, track_id)
            except Exception:
                art_url = ""

        ext = os.path.splitext(file_path)[1].lower()
        if length_sec == 0 and ext in VIDEO_EXTENSIONS:
            try:
                import subprocess
                res = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", file_path],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=2
                )
                val = float(res.stdout.strip())
                if val > 0:
                    length_sec = int(val)
            except Exception:
                pass
    except Exception as e:
        print(f"[LibraryManager] Error general leyendo metadatos de {file_path}: {e}")

    file_mtime = 0.0
    if file_path and os.path.exists(file_path):
        try:
            st = os.stat(file_path)
            file_mtime = max(st.st_mtime, st.st_ctime)
        except Exception:
            pass

    audio_quality_tier = "standard"
    if ext_lower in (".flac", ".wav", ".alac", ".aiff", ".aif"):
        audio_quality_tier = "lossless"
    elif bitrate_kbps > 0:
        if ext_lower in (".opus", ".ogg", ".m4a", ".aac"):
            audio_quality_tier = "low" if bitrate_kbps < 112 else ("standard" if bitrate_kbps < 192 else "high")
        else:
            audio_quality_tier = "low" if bitrate_kbps < 160 else ("standard" if bitrate_kbps < 256 else "high")

    return {
        "file_path": file_path,
        "title": title,
        "artist": artist,
        "album": album,
        "length_sec": length_sec,
        "art_url": art_url,
        "track_id": track_id,
        "file_mtime": file_mtime,
        "added_at": file_mtime,
        "bitrate_kbps": bitrate_kbps,
        "sample_rate": sample_rate,
        "channels": channels,
        "codec": ext_lower.lstrip("."),
        "audio_quality_tier": audio_quality_tier,
    }


def scan_music_folder_fast(folder_path: str) -> List[Dict[str, Any]]:
    """Escanea rápidamente rutas de archivos de audio sin leer metadatos pesados."""
    tracks = []
    if not folder_path or not os.path.exists(folder_path):
        return tracks

    for root, _, files in os.walk(folder_path):
        for filename in sorted(files):
            ext = os.path.splitext(filename)[1].lower()
            if ext not in SUPPORTED_EXTENSIONS:
                continue

            full_path = os.path.join(root, filename)
            track_id = get_track_id(full_path)
            base_title = os.path.splitext(filename)[0]
            guessed_artist = UNKNOWN_ARTIST
            guessed_title = base_title
            if " - " in base_title:
                guessed_artist, guessed_title = base_title.split(" - ", 1)
                guessed_artist = guessed_artist.strip()
                guessed_title = guessed_title.strip()

            # Asignar carátula ya existente de inmediato para renderizado instantáneo
            cached_cover = os.path.join(CACHE_DIR, f"{track_id}.jpg")
            art_url = f"file://{cached_cover}" if os.path.exists(cached_cover) else ""

            file_mtime = 0.0
            try:
                st = os.stat(full_path)
                file_mtime = max(st.st_mtime, st.st_ctime)
            except Exception:
                pass

            tracks.append({
                "file_path": full_path,
                "title": guessed_title,
                "artist": guessed_artist,
                "album": UNKNOWN_ALBUM,
                "length_sec": 0,
                "art_url": art_url,
                "track_id": track_id,
                "file_mtime": file_mtime,
                "added_at": file_mtime,
            })

    return tracks


class LibraryScannerThread(QThread):
    """Enriquece metadatos e imágenes de la biblioteca en segundo plano de forma paralela y de alto rendimiento."""

    metadata_updated = pyqtSignal(int, dict)
    scan_completed = pyqtSignal(list)

    def __init__(self, folder_path: str, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.folder_path = folder_path

    def run(self) -> None:
        if not self.folder_path or not os.path.exists(self.folder_path):
            self.scan_completed.emit([])
            return

        file_paths = []
        for root, _, files in os.walk(self.folder_path):
            if self.isInterruptionRequested():
                return
            for filename in sorted(files):
                if os.path.splitext(filename)[1].lower() in SUPPORTED_EXTENSIONS:
                    file_paths.append(os.path.join(root, filename))

        total = len(file_paths)
        if total == 0:
            self.scan_completed.emit([])
            return

        enriched_tracks: List[Optional[Dict[str, Any]]] = [None] * total
        max_workers = min(8, max(2, (os.cpu_count() or 4)))

        from concurrent.futures import ThreadPoolExecutor, as_completed

        def _worker(idx: int, path: str):
            if self.isInterruptionRequested():
                return idx, None
            meta = read_track_metadata(path)
            return idx, meta

        executor = ThreadPoolExecutor(max_workers=max_workers)
        interrupted = False
        try:
            futures = [executor.submit(_worker, i, p) for i, p in enumerate(file_paths)]
            for future in as_completed(futures):
                if self.isInterruptionRequested():
                    interrupted = True
                    return
                try:
                    idx, meta = future.result()
                    if meta is not None:
                        enriched_tracks[idx] = meta
                        try:
                            self.metadata_updated.emit(idx, meta)
                        except RuntimeError:
                            interrupted = True
                            return
                except Exception:
                    pass
        finally:
            executor.shutdown(wait=not interrupted, cancel_futures=interrupted)

        final_tracks = [t for t in enriched_tracks if t is not None]
        try:
            self.scan_completed.emit(final_tracks)
        except RuntimeError:
            pass


# ═════════════════════════════════════════════════════════════════════════
# CRITERIOS DE ORDENACIÓN Y GESTIÓN DE BIBLIOTECA
# ═════════════════════════════════════════════════════════════════════════

SORT_OPTIONS = [
    ("recent", "🕒 Recién agregado"),
    ("title_asc", "🔤 Título (A-Z)"),
    ("title_desc", "🔤 Título (Z-A)"),
    ("artist_asc", "👤 Artista (A-Z)"),
    ("artist_desc", "👤 Artista (Z-A)"),
    ("album_asc", "💿 Álbum (A-Z)"),
    ("album_desc", "💿 Álbum (Z-A)"),
    ("duration_desc", "⏳ Duración (Más larga)"),
    ("duration_asc", "⏳ Duración (Más corta)"),
    ("file_order", "📁 Orden original de archivo"),
]


def _get_track_download_timestamp(t: Dict[str, Any]) -> float:
    """
    Obtiene la fecha y hora de descarga/creación del archivo en disco con máxima precisión.
    Evalúa 'added_at', 'file_mtime', y en el sistema de archivos 'st_ctime' y 'st_mtime'.
    En Linux, st_ctime refleja exactamente la fecha/hora en que el archivo fue descargado/escrito en disco.
    """
    if "_resolved_mtime" in t:
        return t["_resolved_mtime"]

    ts = 0.0
    if "added_at" in t and t["added_at"]:
        try:
            val = t["added_at"]
            if isinstance(val, (int, float)):
                ts = float(val)
            elif isinstance(val, str):
                from datetime import datetime
                ts = datetime.fromisoformat(val).timestamp()
        except Exception:
            pass

    if ts <= 0:
        file_path = t.get("file_path") or t.get("path") or ""
        if file_path and os.path.exists(file_path):
            try:
                st = os.stat(file_path)
                ts = max(st.st_mtime, st.st_ctime)
            except Exception:
                pass

    if ts <= 0:
        ts = float(t.get("file_mtime") or 0.0)

    return ts


def sort_tracks(tracks: List[Dict[str, Any]], sort_key: str = "recent", raw_order: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Ordena una lista de pistas de audio según el criterio seleccionado."""
    if not tracks:
        return []

    if sort_key == "file_order":
        if raw_order:
            track_order_map = {id(t): idx for idx, t in enumerate(raw_order)}
            return sorted(tracks, key=lambda t: track_order_map.get(id(t), 999999))
        return sorted(tracks, key=lambda t: str(t.get("file_path") or t.get("path") or t.get("title") or "").lower())
    elif sort_key == "title_asc":
        return sorted(tracks, key=lambda t: str(t.get("title") or "").lower())
    elif sort_key == "title_desc":
        return sorted(tracks, key=lambda t: str(t.get("title") or "").lower(), reverse=True)
    elif sort_key == "artist_asc":
        return sorted(tracks, key=lambda t: str(t.get("artist") or "").lower())
    elif sort_key == "artist_desc":
        return sorted(tracks, key=lambda t: str(t.get("artist") or "").lower(), reverse=True)
    elif sort_key == "album_asc":
        return sorted(tracks, key=lambda t: str(t.get("album") or "").lower())
    elif sort_key == "album_desc":
        return sorted(tracks, key=lambda t: str(t.get("album") or "").lower(), reverse=True)
    elif sort_key == "duration_desc":
        return sorted(tracks, key=lambda t: int(t.get("length_sec") or t.get("duration") or 0), reverse=True)
    elif sort_key == "duration_asc":
        return sorted(tracks, key=lambda t: int(t.get("length_sec") or t.get("duration") or 0))
    elif sort_key == "recent":
        return sorted(tracks, key=_get_track_download_timestamp, reverse=True)

    return list(tracks)

