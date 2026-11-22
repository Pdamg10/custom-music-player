import os
import random
import sys
import time
import urllib.parse
from typing import Optional, Any, List
from PyQt6.QtCore import Qt, QSize, QPoint, QRect, pyqtSlot, QUrl, QTimer, QRectF, QFileSystemWatcher, pyqtSignal, QEvent, QStandardPaths
from PyQt6.QtGui import QFont, QPixmap, QAction, QShortcut, QKeySequence, QIcon, QPainter, QColor, QPainterPath, QPen, QBrush, QLinearGradient
from PyQt6.QtWidgets import (
    QWidget, QLabel, QPushButton, QHBoxLayout, QVBoxLayout,
    QApplication, QSlider, QStackedWidget, QMenu,
    QSystemTrayIcon, QFileDialog, QColorDialog,
    QLineEdit, QTextEdit, QPlainTextEdit
)
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply
from PyQt6.QtMultimedia import QMediaPlayer, QVideoSink

from ui.styles import (
    MAIN_STYLE, get_main_style, _build_qlineargradient, build_mode_pill_style,
    NORMAL_WIDTH, NORMAL_HEIGHT, COMPACT_WIDTH, COMPACT_HEIGHT, COMPACT_ART_SIZE,
    EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT
)
from ui.marquee_label import MarqueeLabel
from ui.color_extractor import extract_vibrant_accent_color, extract_dominant_gradient_colors, get_contrasting_text_color
from ui.expanded_view import ExpandedPageView, create_heart_path, format_time_str, format_rem_time_str
from ui.image_cache import (
    get_cached_pixmap,
    resolve_now_playing_art, clean_art_path,
    is_video_file
)
from ui.y2k_volume_slider import Y2KVolumeSlider
from ui.seek_slider import SeekSlider
from ui.icon_manager import get_tinted_icon, set_button_icon, get_volume_icon_name
from audio_engine import AudioEngine
from config_manager import ConfigManager

class WaveformVisualizerWidget(QWidget):
    """Widget de barras verticales de ecualizador de alta densidad que se mueven al ritmo de la música."""
    def __init__(self, bar_count: int = 38, accent_color: str = "#ff1744", height: int = 24, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.bar_count = bar_count
        self.accent_color = accent_color
        self.is_playing: bool = False
        self.bar_heights: List[float] = [0.06] * bar_count
        self.target_heights: List[float] = [random.uniform(0.15, 0.95) for _ in range(bar_count)]
        self._phase: float = random.uniform(0.0, 10.0)

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent;")
        self.setFixedHeight(height)

        self.timer = QTimer(self)
        self.timer.setInterval(35)
        self.timer.timeout.connect(self._animate_bars)

    def set_playing(self, playing: bool) -> None:
        self.is_playing = bool(playing)
        if self.is_playing:
            if not self.timer.isActive():
                self.timer.start()
        else:
            if not self.timer.isActive():
                self.timer.start()  # Allow smooth decay animation to resting baseline

    def set_accent_color(self, hex_color: str) -> None:
        if hex_color:
            self.accent_color = hex_color
            self.update()

    def _animate_bars(self) -> None:
        import math
        if not self.is_playing:
            all_at_rest = True
            for i in range(self.bar_count):
                self.bar_heights[i] += (0.05 - self.bar_heights[i]) * 0.12
                if self.bar_heights[i] > 0.06:
                    all_at_rest = False
            self.update()
            if all_at_rest and self.timer.isActive():
                self.timer.stop()
            return

        self._phase += 0.22
        for i in range(self.bar_count):
            norm_x = i / max(1, self.bar_count - 1)
            # Simulación acústica espectral con múltiples armónicos y picos dinámicos
            wave1 = math.sin(self._phase * 1.6 + norm_x * 5.2) * 0.40 + 0.50
            wave2 = math.cos(self._phase * 2.9 - norm_x * 8.5) * 0.28 + 0.35
            spectral_env = math.sin(norm_x * math.pi) * 0.45 + 0.55
            noise = random.uniform(-0.12, 0.28)
            target = max(0.08, min(0.98, (wave1 * 0.55 + wave2 * 0.45 + noise) * spectral_env * 1.20))

            if abs(self.bar_heights[i] - target) < 0.08:
                self.target_heights[i] = target
            factor = 0.35 if target > self.bar_heights[i] else 0.18
            self.bar_heights[i] += (self.target_heights[i] - self.bar_heights[i]) * factor

        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        if w <= 0 or h <= 0:
            p.end()
            return

        qc = QColor(self.accent_color.split(';')[0].strip() if getattr(self, 'accent_color', None) else "#ff1744")
        if not qc.isValid():
            qc = QColor("#ff1744")
        r, g, b = qc.red(), qc.green(), qc.blue()

        gap = max(1.5, min(3.0, w / (self.bar_count * 3.5)))
        total_gaps = (self.bar_count - 1) * gap
        bar_w = max(2.0, (w - total_gaps) / self.bar_count)
        base_y = h - 2.0

        p.setPen(Qt.PenStyle.NoPen)
        for i in range(self.bar_count):
            bx = i * (bar_w + gap)
            bh = max(3.0, self.bar_heights[i] * (h - 4.0))
            by = base_y - bh

            grad = QLinearGradient(bx, by, bx, base_y)
            grad.setColorAt(0.0, QColor(r, g, b, 240))
            grad.setColorAt(1.0, QColor(r, g, b, 120))
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(QRectF(bx, by, bar_w, bh), 1.2, 1.2)

        p.end()


class HeadphoneEKGWidget(QWidget):
    """Widget de fondo con carátula (redonda o cuadrada) y barras de ecualizador al ritmo de la música con degradado del tema."""
    def __init__(
        self,
        parent: Optional[QWidget] = None,
        accent_color: str = "#ff1744",
        gradient_colors: Optional[List[str]] = None,
        custom_bg_path: Optional[str] = None,
        art_mode: str = "auto",
        cover_shape: str = "rounded",
    ) -> None:
        super().__init__(parent)
        self.is_playing: bool = False
        self.bar_count = 38
        self.bar_heights: List[float] = [0.06] * self.bar_count
        self.target_heights: List[float] = [random.uniform(0.15, 0.95) for _ in range(self.bar_count)]
        self._phase: float = 0.0
        self.headphone_pixmap: Optional[QPixmap] = None
        self.album_art_pixmap: Optional[QPixmap] = None
        self.accent_color: str = accent_color
        self.gradient_colors: List[str] = list(gradient_colors) if gradient_colors else [accent_color, accent_color]
        self.art_mode: str = art_mode  # 'auto' o 'custom_always'
        self.cover_shape: str = cover_shape  # 'rounded' o 'circle'

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent;")

        self.custom_bg_path = custom_bg_path or ""
        self._cached_scaled_bg: Optional[QPixmap] = None
        self._gif_movie: Optional[Any] = None
        self._video_player: Optional[Any] = None
        self._video_sink: Optional[Any] = None
        self._last_video_frame_time: float = 0.0
        self._load_headphone_pixmap(self.custom_bg_path)
        if self.art_mode == "custom_always" and self.custom_bg_path and os.path.exists(self.custom_bg_path):
            clean_init = clean_art_path(self.custom_bg_path)
            if is_video_file(clean_init) or is_gif_file(clean_init):
                self.set_custom_bg_image(clean_init)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._animate_bars)
        self.timer.setInterval(35)

    def set_cover_shape(self, shape: str) -> None:
        self.cover_shape = shape if shape in ("circle", "rounded", "heart") else "rounded"
        self.update()

    def set_gradient_colors(self, colors: List[str]) -> None:
        if colors:
            self.gradient_colors = list(colors)
            self.update()

    def set_accent_color(self, hex_color: str, gradient_colors: Optional[List[str]] = None) -> None:
        if hex_color:
            self.accent_color = hex_color
        if gradient_colors is not None:
            self.gradient_colors = list(gradient_colors)
        self.update()

    def _update_scaled_pixmaps(self) -> None:
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return

        if self.headphone_pixmap and not self.headphone_pixmap.isNull():
            self._cached_scaled_bg = self.headphone_pixmap.scaled(
                w, h,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            )
        else:
            self._cached_scaled_bg = None

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._update_scaled_pixmaps()

    def _load_headphone_pixmap(self, image_path: str) -> None:
        if image_path and os.path.exists(image_path):
            self.headphone_pixmap = get_cached_pixmap(image_path, 0, 0)
        else:
            self.headphone_pixmap = None
        self._update_scaled_pixmaps()

    def set_custom_bg_image(self, image_path: str) -> bool:
        if not image_path or not os.path.exists(image_path):
            return False
        clean_p = clean_art_path(image_path)
        self.custom_bg_path = clean_p
        pix = get_cached_pixmap(clean_p, 0, 0)
        if (not pix or pix.isNull()) and is_video_file(clean_p) and os.path.exists(clean_p):
            from ui.image_cache import extract_video_thumbnail
            thumb = extract_video_thumbnail(clean_p)
            if thumb and os.path.exists(thumb):
                pix = get_cached_pixmap(thumb, 0, 0)
        if not pix or pix.isNull():
            if is_video_file(clean_p) or is_gif_file(clean_p):
                pix = QPixmap(250, 250)
                pix.fill(QColor(20, 20, 30))
            else:
                return False
        self.headphone_pixmap = pix
        self.set_album_art(pix, art_path=clean_p)
        return True

    def set_art_mode(self, mode: str) -> None:
        self.art_mode = mode
        if mode == "auto":
            self.headphone_pixmap = None
            self._cached_scaled_bg = None
        self._update_scaled_pixmaps()
        self.update()

    def stop_video(self) -> None:
        if hasattr(self, '_gif_movie') and self._gif_movie:
            try:
                self._gif_movie.stop()
                self._gif_movie.deleteLater()
            except Exception:
                pass
            self._gif_movie = None
        if hasattr(self, '_video_player') and self._video_player:
            try:
                self._video_player.stop()
                self._video_player.deleteLater()
            except Exception:
                pass
            self._video_player = None
            self._video_sink = None

    def set_album_art(self, pixmap: Optional[QPixmap], art_path: str = "") -> None:
        self.stop_video()

        clean_p = clean_art_path(art_path)
        if clean_p and clean_p.lower().endswith(".gif") and os.path.exists(clean_p):
            try:
                from PyQt6.QtGui import QMovie
                self._gif_movie = QMovie(clean_p)
                w = max(10, self.width() if self.width() > 10 else 250)
                h = max(10, self.height() if self.height() > 10 else 250)
                self._gif_movie.setScaledSize(QSize(w, h))
                self._gif_movie.setSpeed(100)
                self._gif_movie.frameChanged.connect(self._on_gif_frame)
                always_play = (self.art_mode == "custom_always")
                self._gif_movie.start()
                if not (getattr(self, 'is_playing', False) or always_play):
                    self._gif_movie.setPaused(True)
                pixmap = self._gif_movie.currentPixmap()
            except Exception as e:
                print(f"[HeadphoneEKGWidget] Error cargando GIF: {e}")
        elif clean_p and is_video_file(clean_p) and os.path.exists(clean_p):
            try:
                from ui.image_cache import get_video_playback_source

                def _on_ekg_proxy_ready(proxy_p: str):
                    from PyQt6.QtCore import QTimer
                    def _switch():
                        if hasattr(self, '_video_player') and self._video_player:
                            curr_pos = self._video_player.position()
                            self._video_player.setSource(QUrl.fromLocalFile(proxy_p))
                            self._video_player.setPosition(curr_pos)
                            always_p = (self.art_mode == "custom_always")
                            if getattr(self, 'is_playing', False) or always_p:
                                self._video_player.play()
                    QTimer.singleShot(0, _switch)

                play_src = get_video_playback_source(clean_p, on_ready_callback=_on_ekg_proxy_ready)
                self._video_player = QMediaPlayer(self)
                self._video_sink = QVideoSink(self)
                self._video_sink.videoFrameChanged.connect(self._on_video_frame)
                self._video_player.setVideoOutput(self._video_sink)
                self._video_player.setLoops(QMediaPlayer.Loops.Infinite)
                self._video_player.setSource(QUrl.fromLocalFile(play_src))
                self._last_video_frame_time = 0.0
                always_play = (self.art_mode == "custom_always")
                if getattr(self, 'is_playing', False) or always_play:
                    self._video_player.play()
            except Exception as e:
                print(f"[HeadphoneEKGWidget] Error cargando video: {e}")

        self.album_art_pixmap = pixmap if (pixmap and not pixmap.isNull()) else None
        self._update_scaled_pixmaps()
        self.update()

    def _on_gif_frame(self, frame_num: int) -> None:
        if hasattr(self, '_gif_movie') and self._gif_movie:
            self.album_art_pixmap = self._gif_movie.currentPixmap()
            self.update()

    def _on_video_frame(self, frame: Any) -> None:
        if not self.isVisible():
            return
        if not hasattr(self, '_video_player') or self._video_player is None:
            return
        if frame is None or not hasattr(frame, 'isValid') or not frame.isValid():
            return
        import time
        now = time.time()
        min_interval = 0.040  # 25 FPS cap
        if now - getattr(self, '_last_video_frame_time', 0.0) < min_interval:
            return
        if getattr(self, '_processing_video_frame', False):
            return
        self._last_video_frame_time = now
        self._processing_video_frame = True
        try:
            img = frame.toImage()
            if img is not None and not img.isNull():
                target_w = max(200, min(self.width(), 500))
                target_h = max(200, min(self.height(), 500))
                if img.width() > target_w or img.height() > target_h:
                    img = img.scaled(target_w, target_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
                self.album_art_pixmap = QPixmap.fromImage(img)
                self.update()
        except Exception:
            pass
        finally:
            self._processing_video_frame = False

    def set_playing(self, playing: bool) -> None:
        self.is_playing = bool(playing)
        always_play = (self.art_mode == "custom_always")
        if hasattr(self, '_gif_movie') and self._gif_movie:
            self._gif_movie.setPaused(False if always_play else not self.is_playing)
        if hasattr(self, '_video_player') and self._video_player:
            if self.is_playing or always_play:
                if self._video_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self._video_player.play()
            else:
                self._video_player.pause()
        if self.is_playing:
            if not self.timer.isActive():
                self.timer.start()
        else:
            if not self.timer.isActive():
                self.timer.start()  # Allow smooth decay to baseline

    def _animate_bars(self) -> None:
        import math
        if not self.is_playing:
            all_at_rest = True
            for i in range(self.bar_count):
                self.bar_heights[i] += (0.04 - self.bar_heights[i]) * 0.12
                if self.bar_heights[i] > 0.05:
                    all_at_rest = False
            self.update()
            if all_at_rest and self.timer.isActive():
                self.timer.stop()
            return

        self._phase += 0.22
        for i in range(self.bar_count):
            norm_x = i / max(1, self.bar_count - 1)
            wave1 = math.sin(self._phase * 1.6 + norm_x * 5.2) * 0.40 + 0.50
            wave2 = math.cos(self._phase * 2.9 - norm_x * 8.5) * 0.28 + 0.35
            spectral_env = math.sin(norm_x * math.pi) * 0.45 + 0.55
            noise = random.uniform(-0.12, 0.28)
            target = max(0.08, min(0.98, (wave1 * 0.55 + wave2 * 0.45 + noise) * spectral_env * 1.20))

            if abs(self.bar_heights[i] - target) < 0.08:
                self.target_heights[i] = target
            factor = 0.35 if target > self.bar_heights[i] else 0.18
            self.bar_heights[i] += (self.target_heights[i] - self.bar_heights[i]) * factor

        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = float(self.width()), float(self.height())
        rect = self.rect()

        # 1. Recorte geométrico según forma elegida (Redonda vs Cuadrada vs Corazón)
        path = QPainterPath()
        if self.cover_shape == "circle":
            diam = min(w, h)
            path.addEllipse(QRectF((w - diam) / 2.0, (h - diam) / 2.0, diam, diam))
        elif self.cover_shape == "heart":
            diam = min(w, h)
            path = create_heart_path(QRectF((w - diam) / 2.0, (h - diam) / 2.0, diam, diam))
        else:
            path.addRoundedRect(QRectF(0, 0, w, h), 14.0, 14.0)

        p.save()
        p.setClipPath(path)
        p.fillRect(rect, QColor("#050508"))

        # 2. Renderizado de Imagen / Carátula / Video / GIF
        if self.album_art_pixmap and not self.album_art_pixmap.isNull():
            art_w = float(self.album_art_pixmap.width())
            art_h = float(self.album_art_pixmap.height())
            if art_w > 0 and art_h > 0:
                target_aspect = w / h
                src_aspect = art_w / art_h
                if src_aspect > target_aspect:
                    crop_h = art_h
                    crop_w = art_h * target_aspect
                    src_x = (art_w - crop_w) / 2.0
                    src_y = 0.0
                else:
                    crop_w = art_w
                    crop_h = art_w / target_aspect
                    src_x = 0.0
                    src_y = (art_h - crop_h) / 2.0
                p.setOpacity(1.0)
                p.drawPixmap(QRectF(0.0, 0.0, w, h), self.album_art_pixmap, QRectF(src_x, src_y, crop_w, crop_h))
        elif self.headphone_pixmap and not self.headphone_pixmap.isNull():
            if not self._cached_scaled_bg:
                self._update_scaled_pixmaps()
            pix = self._cached_scaled_bg or self.headphone_pixmap
            if pix and not pix.isNull():
                p.setOpacity(0.85 if self.art_mode == "custom_always" else 0.45)
                x_bg = (w - pix.width()) / 2.0
                y_bg = (h - pix.height()) / 2.0
                p.drawPixmap(int(x_bg), int(y_bg), pix)

        # 3. Barras de ecualizador vertical sobre la línea base con degradado del tema seleccionado
        qc = QColor(self.accent_color.split(';')[0].strip() if getattr(self, 'accent_color', None) else "#ff1744")
        if not qc.isValid():
            qc = QColor("#ff1744")
        r, g, b = qc.red(), qc.green(), qc.blue()

        p.setOpacity(1.0)
        gap = max(1.5, min(3.0, w / (self.bar_count * 3.5)))
        total_gaps = (self.bar_count - 1) * gap
        bar_w = max(2.0, (w - total_gaps) / self.bar_count)
        base_y = h - 3.0
        max_bar_h = h * 0.50

        theme_grad = QLinearGradient(0.0, 0.0, w, 0.0)
        if hasattr(self, 'gradient_colors') and self.gradient_colors and len(self.gradient_colors) >= 2:
            num_cols = len(self.gradient_colors)
            for idx, c_hex in enumerate(self.gradient_colors):
                pos = idx / max(1, num_cols - 1)
                col = QColor(str(c_hex).split(';')[0].strip() if isinstance(c_hex, str) else "#ff1744")
                if col.isValid():
                    theme_grad.setColorAt(pos, col)
        else:
            theme_grad.setColorAt(0.0, QColor(r, g, b, 245))
            theme_grad.setColorAt(1.0, QColor(r, g, b, 140))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(theme_grad))
        for i in range(self.bar_count):
            bx = i * (bar_w + gap)
            bh = max(3.0, self.bar_heights[i] * max_bar_h)
            by = base_y - bh
            p.drawRoundedRect(QRectF(bx, by, bar_w, bh), 1.0, 1.0)

        p.restore()

        # 4. Borde del contorno con el color de acento
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(r, g, b, 220), 2.0))
        if self.cover_shape == "circle":
            diam = min(w, h) - 2.0
            p.drawEllipse(QRectF((w - diam) / 2.0, (h - diam) / 2.0, diam, diam))
        elif self.cover_shape == "heart":
            diam = min(w, h) - 2.0
            p.drawPath(create_heart_path(QRectF((w - diam) / 2.0 + 1.0, (h - diam) / 2.0 + 1.0, diam, diam)))
        else:
            p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), 13.0, 13.0)

        p.end()


class CompactCoverWidget(QWidget):
    """Widget de carátula cuadrada, redonda o corazón con placeholder elegante para Modo Compacto."""
    def __init__(self, size: int = 220, radius: int = 20, accent_color: str = "#ff1744", cover_shape: str = "rounded", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.size_val = size
        self.radius_val = radius
        self.accent_color: str = accent_color
        self.cover_shape: str = cover_shape  # 'rounded', 'circle' o 'heart'
        self.always_play: bool = False
        self.pixmap: Optional[QPixmap] = None
        self._gif_movie: Optional[Any] = None
        self._video_player: Optional[Any] = None
        self._video_audio: Optional[Any] = None
        self._video_sink: Optional[Any] = None
        self._last_video_frame_time: float = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent;")
        self.setFixedSize(size, size)

    def set_cover_shape(self, shape: str) -> None:
        self.cover_shape = shape if shape in ("circle", "rounded", "heart") else "rounded"
        self.update()

    def set_accent_color(self, hex_color: str) -> None:
        self.accent_color = hex_color
        self.update()

    def stop_video(self) -> None:
        if hasattr(self, '_gif_movie') and self._gif_movie:
            try:
                self._gif_movie.stop()
                self._gif_movie.deleteLater()
            except Exception:
                pass
            self._gif_movie = None
        if hasattr(self, '_video_player') and self._video_player:
            try:
                self._video_player.stop()
                self._video_player.deleteLater()
            except Exception:
                pass
            self._video_player = None
            self._video_audio = None
            self._video_sink = None

    def set_pixmap(self, pixmap: Optional[QPixmap], art_path: str = "") -> None:
        self.stop_video()
        pix = pixmap
        clean_p = clean_art_path(art_path)
        if clean_p and clean_p.lower().endswith(".gif") and os.path.exists(clean_p):
            try:
                from PyQt6.QtGui import QMovie
                self._gif_movie = QMovie(clean_p)
                self._gif_movie.setScaledSize(QSize(self.size_val, self.size_val))
                self._gif_movie.setSpeed(100)
                always_play = getattr(self, 'always_play', False)
                self._gif_movie.start()
                if not (getattr(self, 'is_playing', False) or always_play):
                    self._gif_movie.setPaused(True)
                pix = self._gif_movie.currentPixmap()
                self._gif_movie.frameChanged.connect(self._on_compact_gif_frame)
            except Exception as e:
                print(f"[CompactCoverWidget] Error cargando GIF: {e}")
        elif clean_p and is_video_file(clean_p) and os.path.exists(clean_p):
            try:
                from ui.image_cache import get_video_playback_source

                def _on_compact_proxy_ready(proxy_p: str):
                    from PyQt6.QtCore import QTimer
                    def _switch():
                        if hasattr(self, '_video_player') and self._video_player:
                            curr_pos = self._video_player.position()
                            self._video_player.setSource(QUrl.fromLocalFile(proxy_p))
                            self._video_player.setPosition(curr_pos)
                            always_p = getattr(self, 'always_play', False)
                            if self.is_playing or always_p:
                                self._video_player.play()
                    QTimer.singleShot(0, _switch)

                play_src = get_video_playback_source(clean_p, on_ready_callback=_on_compact_proxy_ready)
                self._video_player = QMediaPlayer(self)
                self._video_sink = QVideoSink(self)
                self._video_sink.videoFrameChanged.connect(self._on_compact_video_frame)
                self._video_player.setVideoOutput(self._video_sink)
                self._video_player.setLoops(QMediaPlayer.Loops.Infinite)
                self._video_player.setSource(QUrl.fromLocalFile(play_src))
                self._last_video_frame_time = 0.0
                always_play = getattr(self, 'always_play', False)
                if self.is_playing or always_play:
                    self._video_player.play()
            except Exception as e:
                print(f"[CompactCoverWidget] Error cargando video: {e}")

        self.pixmap = pix if (pix and not pix.isNull()) else None
        self.update()

    def _on_compact_gif_frame(self, frame_num: int) -> None:
        if hasattr(self, '_gif_movie') and self._gif_movie:
            self.pixmap = self._gif_movie.currentPixmap()
            self.update()

    def _on_compact_video_frame(self, frame: Any) -> None:
        if not self.isVisible():
            return
        if not hasattr(self, '_video_player') or self._video_player is None:
            return
        if frame is None or not hasattr(frame, 'isValid') or not frame.isValid():
            return
        import time
        now = time.time()
        min_interval = 0.040  # 25 FPS cap
        if now - getattr(self, '_last_video_frame_time', 0.0) < min_interval:
            return
        if getattr(self, '_processing_video_frame', False):
            return
        self._last_video_frame_time = now
        self._processing_video_frame = True
        try:
            img = frame.toImage()
            if img is not None and not img.isNull():
                target_w = max(200, min(self.width(), 440))
                target_h = max(200, min(self.height(), 440))
                if img.width() > target_w or img.height() > target_h:
                    img = img.scaled(target_w, target_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
                self.pixmap = QPixmap.fromImage(img)
                self.update()
        except Exception:
            pass
        finally:
            self._processing_video_frame = False

    def set_playing(self, playing: bool) -> None:
        self.is_playing = bool(playing)
        always_play = getattr(self, 'always_play', False)
        if hasattr(self, '_gif_movie') and self._gif_movie:
            self._gif_movie.setPaused(False if always_play else not self.is_playing)
        if hasattr(self, '_video_player') and self._video_player:
            if self.is_playing or always_play:
                if self._video_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self._video_player.play()
            else:
                self._video_player.pause()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = float(self.width()), float(self.height())
        rect = QRectF(0, 0, w, h)

        path = QPainterPath()
        if self.cover_shape == "circle":
            diam = min(w, h)
            path.addEllipse(QRectF((w - diam) / 2.0, (h - diam) / 2.0, diam, diam))
        elif self.cover_shape == "heart":
            diam = min(w, h)
            path = create_heart_path(QRectF((w - diam) / 2.0, (h - diam) / 2.0, diam, diam))
        else:
            path.addRoundedRect(rect, float(self.radius_val), float(self.radius_val))

        p.save()
        p.setClipPath(path)
        if self.pixmap and not self.pixmap.isNull():
            art_w = float(self.pixmap.width())
            art_h = float(self.pixmap.height())
            if art_w > 0 and art_h > 0:
                target_aspect = w / h
                src_aspect = art_w / art_h
                if src_aspect > target_aspect:
                    crop_h = art_h
                    crop_w = art_h * target_aspect
                    src_x = (art_w - crop_w) / 2.0
                    src_y = 0.0
                else:
                    crop_w = art_w
                    crop_h = art_w / target_aspect
                    src_x = 0.0
                    src_y = (art_h - crop_h) / 2.0
                p.drawPixmap(rect, self.pixmap, QRectF(src_x, src_y, crop_w, crop_h))
        else:
            grad = QLinearGradient(0, 0, w, h)
            grad.setColorAt(0.0, QColor(25, 28, 44, 230))
            grad.setColorAt(1.0, QColor(10, 12, 20, 245))
            p.fillRect(self.rect(), grad)
            p.setPen(QColor(255, 255, 255, 120))
            p.setFont(QFont("Sans Serif", 36))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "♫")
        p.restore()

        qc = QColor(self.accent_color.split(';')[0].strip() if getattr(self, 'accent_color', None) else "#ff1744")
        if not qc.isValid():
            qc = QColor("#ff1744")
        r, g, b = qc.red(), qc.green(), qc.blue()
        p.setPen(QPen(QColor(r, g, b, 220), 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self.cover_shape == "circle":
            diam = min(w, h) - 2.0
            p.drawEllipse(QRectF((w - diam) / 2.0, (h - diam) / 2.0, diam, diam))
        elif self.cover_shape == "heart":
            diam = min(w, h) - 2.0
            p.drawPath(create_heart_path(QRectF((w - diam) / 2.0 + 1.0, (h - diam) / 2.0 + 1.0, diam, diam)))
        else:
            p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), float(self.radius_val), float(self.radius_val))
        p.end()

class BackgroundContainer(QWidget):
    """Widget contenedor principal con bordes redondeados, galería de fondos e intercala imágenes con transición suave (cross-fade)."""
    image_changed = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None, bg_path: Optional[str] = None, interval_sec: int = 15, folder_path: Optional[str] = None, enabled: bool = True, aspect_mode: str = "fit", accent_color: str = "#ff1744", theme_mode: str = "gradient_auto", gradient_colors: Optional[List[str]] = None, background_type: str = "gradient") -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent;")
        self.current_pixmap: Optional[QPixmap] = None
        self.next_pixmap: Optional[QPixmap] = None
        self.is_transitioning: bool = False
        self.fade_progress: float = 0.0
        
        self.images_list: List[str] = []
        self.current_img_index: int = 0
        self.interval_sec: int = max(3, interval_sec)
        self.slideshow_enabled: bool = enabled
        self.aspect_mode: str = aspect_mode
        self.accent_color: str = accent_color
        self.theme_mode: str = theme_mode
        self.gradient_colors: List[str] = gradient_colors or ["#2b0b10", "#180718", "#08060c"]
        self.background_type: str = background_type
        self.is_expanded: bool = False

        pics_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        if not (pics_dir and os.path.exists(pics_dir)):
            pics_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.HomeLocation) or os.path.expanduser("~")
        self.folder_path = folder_path if (folder_path and os.path.exists(folder_path)) else (pics_dir if (pics_dir and os.path.exists(pics_dir)) else "")
        self.bg_path = bg_path
        self._scan_images(self.folder_path, fallback_path=self.bg_path)

        if self.bg_path and os.path.exists(self.bg_path):
            pix = get_cached_pixmap(self.bg_path, 0, 0)
            if pix and not pix.isNull():
                self.current_pixmap = pix
                if self.bg_path in self.images_list:
                    self.current_img_index = self.images_list.index(self.bg_path)
        elif self.images_list:
            first_path = self.images_list[0]
            pix = get_cached_pixmap(first_path, 0, 0)
            if pix and not pix.isNull():
                self.current_pixmap = pix
                self.current_img_index = 0

        # Monitor dinámico de sistema de archivos en tiempo real (FileSystemWatcher)
        self.fs_watcher = QFileSystemWatcher(self)
        if os.path.exists(self.folder_path):
            self.fs_watcher.addPath(self.folder_path)
            self.fs_watcher.directoryChanged.connect(self._on_directory_changed)

        # Timer para animación de transición (Cross-fade)
        self.fade_timer = QTimer(self)
        self.fade_timer.setInterval(20)  # ~50 FPS
        self.fade_timer.timeout.connect(self._update_transition)

        # Timer para el carrusel automático de fondos
        self.slideshow_timer = QTimer(self)
        self.slideshow_timer.timeout.connect(self.next_background)
        if self.slideshow_enabled and len(self.images_list) > 1:
            self.slideshow_timer.start(self.interval_sec * 1000)

        self._cached_scaled_current: Optional[QPixmap] = None
        self._cached_current_key: tuple = ()
        self._cached_scaled_next: Optional[QPixmap] = None
        self._cached_next_key: tuple = ()

        # Video Background Subsystem (QMediaPlayer + QVideoSink)
        self.video_player: Optional[Any] = None
        self.video_sink: Optional[Any] = None
        self.video_pixmap: Optional[QPixmap] = None
        self._bg_gif: Optional[Any] = None
        self._last_bg_video_time: float = 0.0
        self.is_video_active: bool = False
        self.is_wallpaper_video: bool = False
        self._init_video_subsystem()

    def _init_video_subsystem(self) -> None:
        try:
            self.video_player = QMediaPlayer(self)
            # NO QAudioOutput para evitar bloqueo de reloj por audio mudo
            self.video_sink = QVideoSink(self)
            self.video_sink.videoFrameChanged.connect(self._on_bg_video_frame)
            self.video_player.setVideoOutput(self.video_sink)
            self.video_player.setLoops(QMediaPlayer.Loops.Infinite)
        except Exception as e:
            print(f"[BackgroundContainer] Error iniciando video: {e}")

    def _on_bg_video_frame(self, frame: Any) -> None:
        if not self.isVisible():
            return
        if not getattr(self, 'is_video_active', False) or getattr(self, 'background_type', '') == "gradient":
            return
        if frame is None or not hasattr(frame, 'isValid') or not frame.isValid():
            return
        import time
        now = time.time()
        min_interval = 0.040  # 25 FPS cap
        if now - getattr(self, '_last_bg_video_time', 0.0) < min_interval:
            return
        if getattr(self, '_processing_bg_video_frame', False):
            return
        self._last_bg_video_time = now
        self._processing_bg_video_frame = True
        try:
            img = frame.toImage()
            if img is not None and not img.isNull():
                target_w = max(320, min(self.width(), 960))
                target_h = max(240, min(self.height(), 960))
                if img.width() > target_w or img.height() > target_h:
                    img = img.scaled(target_w, target_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
                self.video_pixmap = QPixmap.fromImage(img)
                self.update()
        except Exception:
            pass
        finally:
            self._processing_bg_video_frame = False

    def set_video_background(self, video_path: str) -> None:
        clean_p = clean_art_path(video_path)
        if not clean_p or not os.path.exists(clean_p):
            self.stop_video()
            return
        if not self.video_player or not getattr(self, 'video_sink', None):
            return
        if hasattr(self, 'fade_timer') and self.fade_timer.isActive():
            self.fade_timer.stop()
        if hasattr(self, 'slideshow_timer') and self.slideshow_timer.isActive():
            self.slideshow_timer.stop()
        self._stop_bg_gif()
        self.slideshow_enabled = False
        self.is_transitioning = False
        self.next_pixmap = None
        self.bg_path = clean_p
        self.background_type = "video"
        self.is_video_active = True
        self.is_wallpaper_video = True

        def _on_bg_proxy_ready(proxy_p: str):
            from PyQt6.QtCore import QTimer
            def _switch():
                if getattr(self, 'is_video_active', False) and getattr(self, 'bg_path', '') == clean_p:
                    if self.video_player:
                        curr_pos = self.video_player.position()
                        self.video_player.setSource(QUrl.fromLocalFile(proxy_p))
                        self.video_player.setPosition(curr_pos)
                        self.video_player.play()
            QTimer.singleShot(0, _switch)

        from ui.image_cache import get_video_playback_source
        play_src = get_video_playback_source(clean_p, on_ready_callback=_on_bg_proxy_ready)
        curr_src = self.video_player.source().toLocalFile() if self.video_player.source() else ""
        if curr_src != play_src:
            self.video_player.setSource(QUrl.fromLocalFile(play_src))
        self.video_player.play()
        self.update()

    def _stop_bg_gif(self) -> None:
        if hasattr(self, '_bg_gif') and self._bg_gif:
            self._bg_gif.stop()
            self._bg_gif.deleteLater()
            self._bg_gif = None

    def _on_bg_gif_frame(self, frame_num: int) -> None:
        if hasattr(self, '_bg_gif') and self._bg_gif:
            self.current_pixmap = self._bg_gif.currentPixmap()
            self._cached_scaled_current = self.current_pixmap
            self.update()

    def stop_video(self) -> None:
        self.is_video_active = False
        self.is_wallpaper_video = False
        if self.video_player:
            self.video_player.stop()
            self.video_player.setSource(QUrl())
        self._stop_bg_gif()
        self.video_pixmap = None
        self.update()

    def set_video_playing(self, is_playing: bool) -> None:
        if not self.is_video_active or not self.video_player:
            return
        # Si es un wallpaper de fondo configurado, mantenerlo activo
        if self.is_wallpaper_video:
            if self.video_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self.video_player.play()
            return
        if is_playing:
            self.video_player.play()
        else:
            self.video_player.pause()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)

    def set_gradient_colors(self, colors: List[str], theme_mode: str = "gradient_auto") -> None:
        self.is_wallpaper_video = False
        if self.is_video_active or (self.video_player and self.video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState):
            self.stop_video()
        self._stop_bg_gif()
        if hasattr(self, 'fade_timer') and self.fade_timer.isActive():
            self.fade_timer.stop()
        if hasattr(self, 'slideshow_timer') and self.slideshow_timer.isActive():
            self.slideshow_timer.stop()
        self.slideshow_enabled = False
        self.is_transitioning = False
        self.next_pixmap = None
        self.gradient_colors = colors
        self.theme_mode = theme_mode
        self.background_type = "gradient"
        self.update()

    def _on_directory_changed(self, path: str) -> None:
        """Se ejecuta automáticamente cuando se añade, elimina o renombra una imagen en la carpeta."""
        self._scan_images(self.folder_path, fallback_path=self.bg_path)
        if self.slideshow_enabled and len(self.images_list) > 1 and not self.slideshow_timer.isActive():
            self.slideshow_timer.start(self.interval_sec * 1000)

    def _scan_images(self, folder_path: str, fallback_path: Optional[str] = None) -> None:
        found = []
        valid_exts = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".mp4", ".mkv", ".webm", ".avi", ".mov"}
        if os.path.exists(folder_path) and os.path.isdir(folder_path):
            for filename in sorted(os.listdir(folder_path)):
                if filename.startswith('.'):
                    continue
                ext = os.path.splitext(filename)[1].lower()
                if ext in valid_exts:
                    full_p = os.path.join(folder_path, filename)
                    if os.path.isfile(full_p) and os.path.getsize(full_p) > 0:
                        found.append(full_p)
        
        if fallback_path and os.path.exists(fallback_path) and fallback_path not in found:
            found.insert(0, fallback_path)

        self.images_list = found

    def next_background(self) -> None:
        if self.is_transitioning:
            return
        self.is_wallpaper_video = False
        if self.is_video_active or (self.video_player and self.video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState):
            self.stop_video()
        self._stop_bg_gif()
        self.background_type = "image"
        
        # Re-escaneo en vivo por si se añadieron o borraron archivos
        self._scan_images(self.folder_path, fallback_path=self.bg_path)

        if not self.images_list or len(self.images_list) <= 1:
            return
        
        self.current_img_index = (self.current_img_index + 1) % len(self.images_list)
        next_path = self.images_list[self.current_img_index]
        pix = get_cached_pixmap(next_path, 0, 0)
        if not pix or pix.isNull():
            return
        
        self.bg_path = next_path
        self.next_pixmap = pix
        self.fade_progress = 0.0
        self.is_transitioning = True
        self.fade_timer.start()
        self.image_changed.emit(next_path)

    def set_aspect_mode(self, mode: str) -> None:
        self.aspect_mode = mode
        self.update()

    def set_custom_image(self, image_path: str) -> bool:
        if not image_path or not os.path.exists(image_path):
            return False
        if is_video_file(image_path):
            self.is_wallpaper_video = True
            self.set_video_background(image_path)
            self.image_changed.emit(image_path)
            return True
        self.is_wallpaper_video = False
        if self.is_video_active or (self.video_player and self.video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState):
            self.stop_video()
        self._stop_bg_gif()

        clean_p = clean_art_path(image_path)
        if clean_p and clean_p.lower().endswith(".gif"):
            try:
                from PyQt6.QtGui import QMovie
                self._bg_gif = QMovie(clean_p)
                w = max(10, self.width() if self.width() > 10 else 350)
                h = max(10, self.height() if self.height() > 10 else 430)
                self._bg_gif.setScaledSize(QSize(w, h))
                self._bg_gif.setSpeed(100)
                self._bg_gif.frameChanged.connect(self._on_bg_gif_frame)
                self._bg_gif.start()
                self.bg_path = clean_p
                self.background_type = "image"
                self.current_pixmap = self._bg_gif.currentPixmap()
                self.update()
                self.image_changed.emit(clean_p)
                return True
            except Exception as e:
                print(f"[BackgroundContainer] Error cargando GIF de fondo: {e}")

        pix = get_cached_pixmap(image_path, 0, 0)
        if not pix or pix.isNull():
            return False
        if hasattr(self, 'fade_timer') and self.fade_timer.isActive():
            self.fade_timer.stop()
        self.is_transitioning = False
        self.next_pixmap = None
        self._cached_scaled_current = None
        self._cached_current_key = ()
        self.bg_path = image_path
        self.background_type = "image"
        if image_path not in self.images_list:
            self.images_list.insert(0, image_path)
            self.current_img_index = 0
        else:
            self.current_img_index = self.images_list.index(image_path)
        self.current_pixmap = pix
        self.update()
        self.image_changed.emit(image_path)
        return True

    def set_background_image(self, image_path: str) -> bool:
        return self.set_custom_image(image_path)

    def set_folder_path(self, folder_path: str, active_image_path: Optional[str] = None) -> bool:
        if not os.path.exists(folder_path) or not os.path.isdir(folder_path):
            return False
        self.is_wallpaper_video = False
        if self.is_video_active or (self.video_player and self.video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState):
            self.stop_video()
        self._stop_bg_gif()
        self.background_type = "image"
        if hasattr(self, 'fs_watcher') and self.fs_watcher.directories():
            self.fs_watcher.removePaths(self.fs_watcher.directories())
        self.folder_path = folder_path
        self.fs_watcher.addPath(self.folder_path)
        self._scan_images(self.folder_path)

        target_img = active_image_path if (active_image_path and os.path.exists(active_image_path)) else (self.images_list[0] if self.images_list else None)
        if target_img:
            pix = get_cached_pixmap(target_img, 0, 0)
            if pix and not pix.isNull():
                self.bg_path = target_img
                self.current_pixmap = pix
                if target_img in self.images_list:
                    self.current_img_index = self.images_list.index(target_img)
        self.update()
        return True

    def set_background_folder(self, folder_path: str, active_image_path: Optional[str] = None) -> bool:
        return self.set_folder_path(folder_path, active_image_path=active_image_path)

    def set_slideshow_enabled(self, enabled: bool) -> bool:
        """Activa o desactiva el slideshow y gestiona el ciclo de vida del timer sin duplicarlo."""
        self.slideshow_enabled = bool(enabled)
        if not self.slideshow_enabled:
            if hasattr(self, 'slideshow_timer') and self.slideshow_timer.isActive():
                self.slideshow_timer.stop()
            return False
        
        # Si se activó y hay al menos 2 imágenes, encender el temporizador
        if len(self.images_list) > 1:
            if hasattr(self, 'slideshow_timer') and not self.slideshow_timer.isActive():
                self.slideshow_timer.start(self.interval_sec * 1000)
            return True
        return False

    def toggle_slideshow(self, enable: Optional[bool] = None) -> bool:
        if enable is None:
            self.slideshow_enabled = not self.slideshow_enabled
        else:
            self.slideshow_enabled = bool(enable)

        if self.slideshow_enabled and len(self.images_list) > 1:
            if not self.slideshow_timer.isActive():
                self.slideshow_timer.start(self.interval_sec * 1000)
        else:
            if self.slideshow_timer.isActive():
                self.slideshow_timer.stop()

        return self.slideshow_enabled

    def _update_transition(self) -> None:
        self.fade_progress += 0.04  # Transición en ~500ms
        if self.fade_progress >= 1.0:
            self.fade_progress = 1.0
            self.current_pixmap = self.next_pixmap
            self._cached_scaled_current = self._cached_scaled_next
            self._cached_current_key = self._cached_next_key
            self.next_pixmap = None
            self._cached_scaled_next = None
            self._cached_next_key = ()
            self.is_transitioning = False
            self.fade_timer.stop()
        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        rect = self.rect()
        w, h = float(rect.width()), float(rect.height())

        if not getattr(self, 'is_expanded', False):
            # Clip al área del contenedor redondeado (radius=22px) solo en modos Normal y Compacto
            path = QPainterPath()
            path.addRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 22.0, 22.0)
            p.save()
            p.setClipPath(path)
        else:
            p.save()

        # 0. Si hay un video activo como fondo, pintar frame con QPainter y overlay traslúcido
        if self.background_type != "gradient" and getattr(self, 'is_video_active', False) and getattr(self, 'video_pixmap', None) and not self.video_pixmap.isNull():
            v_pix = self.video_pixmap
            vw = float(v_pix.width())
            vh = float(v_pix.height())
            if vw > 0 and vh > 0:
                target_aspect = w / h
                src_aspect = vw / vh
                if src_aspect > target_aspect:
                    crop_h = vh
                    crop_w = vh * target_aspect
                    src_x = (vw - crop_w) / 2.0
                    src_y = 0.0
                else:
                    crop_w = vw
                    crop_h = vw / target_aspect
                    src_x = 0.0
                    src_y = (vh - crop_h) / 2.0
                p.drawPixmap(QRectF(0.0, 0.0, w, h), v_pix, QRectF(src_x, src_y, crop_w, crop_h))
            p.fillRect(rect, QColor(0, 0, 0, 115))
            p.restore()
            if not getattr(self, 'is_expanded', False):
                p.setPen(QPen(QColor(self.accent_color), 2.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), 21.0, 21.0)
            p.end()
            return

        # 1. Relleno de fondo: Si es modo degradado, pintar degradado al 100% y NO mostrar imagen de fondo
        if self.background_type == "gradient":
            if self.theme_mode in ("gradient_auto", "gradient_manual") and self.gradient_colors and len(self.gradient_colors) >= 2:
                grad = QLinearGradient(0, 0, w, h)
                count = len(self.gradient_colors)
                for idx, hex_c in enumerate(self.gradient_colors):
                    pos = idx / max(1, count - 1)
                    grad.setColorAt(pos, QColor(hex_c))
                p.fillRect(rect, grad)
            else:
                p.fillRect(rect, QColor(self.accent_color))
            p.restore()
            if not getattr(self, 'is_expanded', False):
                p.setPen(QPen(QColor(self.accent_color), 2.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), 21.0, 21.0)
            p.end()
            return

        # Si es modo imagen (wallpaper), dibujar base oscura e imagen con transparencia de alto detalle
        p.fillRect(rect, QColor("#0c0c10"))

        base_opacity = 0.85

        if self.aspect_mode == "fill":
            qt_aspect_mode = Qt.AspectRatioMode.KeepAspectRatioByExpanding
        elif self.aspect_mode == "stretch":
            qt_aspect_mode = Qt.AspectRatioMode.IgnoreAspectRatio
        else:
            qt_aspect_mode = Qt.AspectRatioMode.KeepAspectRatio

        # 2. Renderizado de la imagen actual
        if self.current_pixmap and not self.current_pixmap.isNull():
            opacity = base_opacity * (1.0 - self.fade_progress) if self.is_transitioning else base_opacity
            p.setOpacity(opacity)
            curr_key = (id(self.current_pixmap), int(w), int(h), qt_aspect_mode)
            if self._cached_scaled_current is None or self._cached_current_key != curr_key:
                self._cached_scaled_current = self.current_pixmap.scaled(
                    int(w), int(h),
                    qt_aspect_mode,
                    Qt.TransformationMode.SmoothTransformation
                )
                self._cached_current_key = curr_key
            scaled = self._cached_scaled_current
            x = (w - scaled.width()) / 2.0
            y = (h - scaled.height()) / 2.0
            p.drawPixmap(int(x), int(y), scaled)

        # 3. Renderizado de la siguiente imagen durante la transición (Cross-fade)
        if self.is_transitioning and self.next_pixmap and not self.next_pixmap.isNull():
            p.setOpacity(base_opacity * self.fade_progress)
            next_key = (id(self.next_pixmap), int(w), int(h), qt_aspect_mode)
            if self._cached_scaled_next is None or self._cached_next_key != next_key:
                self._cached_scaled_next = self.next_pixmap.scaled(
                    int(w), int(h),
                    qt_aspect_mode,
                    Qt.TransformationMode.SmoothTransformation
                )
                self._cached_next_key = next_key
            scaled_next = self._cached_scaled_next
            x_next = (w - scaled_next.width()) / 2.0
            y_next = (h - scaled_next.height()) / 2.0
            p.drawPixmap(int(x_next), int(y_next), scaled_next)

        # 3.5 Vignette ligero traslúcido para destacar contenido y permitir ver la imagen al 100%
        p.setOpacity(1.0)
        overlay_grad = QLinearGradient(0, 0, 0, h)
        overlay_grad.setColorAt(0.0, QColor(5, 6, 12, 35))
        overlay_grad.setColorAt(1.0, QColor(5, 6, 12, 85))
        p.fillRect(rect, overlay_grad)

        p.restore()

        # 4. Borde de acento alrededor del contenedor principal (solo en modos Normal y Compacto)
        if not getattr(self, 'is_expanded', False):
            p.setPen(QPen(QColor(self.accent_color), 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), 21.0, 21.0)
        p.end()

class FloatingMusicPlayer(QWidget):
    RESIZE_MARGIN = 8

    def __init__(self, audio_engine: Optional[AudioEngine] = None, config: Optional[ConfigManager] = None, parent: Optional[QWidget] = None, mpris_client: Optional[Any] = None) -> None:
        super().__init__(parent)
        self.audio_engine: AudioEngine = audio_engine if audio_engine is not None else mpris_client
        self.mpris = self.audio_engine
        self.config = config if config is not None else ConfigManager()

        self.current_art_url: Optional[str] = None
        self.current_pixmap: Optional[QPixmap] = None
        self.drag_position: QPoint = QPoint()
        self._is_manual_resizing: bool = False
        self._is_manual_moving: bool = False
        self._is_programmatic_move: bool = False
        self._resize_start_geometry: Optional[QRect] = None
        self._resize_start_mouse_pos: Optional[QPoint] = None
        self._active_edges: Qt.Edge = Qt.Edge(0)
        self.is_user_seeking: bool = False
        self.duration_sec: int = 0
        self.tray_icon: Optional[QSystemTrayIcon] = None

        self.view_mode: str = self.config.get("view_mode", "normal")
        self.is_compact: bool = (self.view_mode == "compact")

        p_cfg = self.config.get_personalization(self.view_mode)
        self.stays_on_top: bool = p_cfg.get("stays_on_top", False)
        self.accent_color: str = p_cfg.get("accent_color", "#ff1744")
        self.background_type: str = p_cfg.get("background_type", "gradient")
        self.theme_mode: str = p_cfg.get("theme_mode", "gradient_auto")
        self.button_color_source: str = p_cfg.get("button_color_source", "wallpaper" if self.background_type == "image" else "gradient")
        self.btn_gradient_effect: bool = p_cfg.get("btn_gradient_effect", True)
        self.manual_gradient_colors: List[str] = list(p_cfg.get("manual_gradient_colors", ["#ff1744", "#7b1fa2", "#0c0c10"]))
        self.auto_gradient_colors: List[str] = list(p_cfg.get("auto_gradient_colors", ["#2b0b10", "#180718", "#08060c"]))
        self.wallpaper_gradient_colors: List[str] = list(p_cfg.get("wallpaper_gradient_colors", ["#ff1744", "#7b1fa2"]))
        self.custom_btn_gradient_colors: List[str] = list(p_cfg.get("custom_btn_gradient_colors", ["#ff1744", "#00e5ff", "#e040fb"]))
        self.inner_art_mode: str = p_cfg.get("inner_art_mode", "auto")
        self.custom_inner_image: str = p_cfg.get("custom_inner_image", "")
        self.cover_shape: str = p_cfg.get("cover_shape", "rounded")
        self.brand_name: str = p_cfg.get("brand_name", "RED WORLD")
        self._handling_mode_change: bool = False
        self._current_applied_font: Optional[str] = None

        self.net_manager = QNetworkAccessManager(self)
        self.net_manager.finished.connect(self._on_art_download_finished)

        self.init_ui()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        QApplication.instance().installEventFilter(self)
        self.connect_signals()
        self.setup_shortcuts()
        self.setup_tray_icon()
        self.apply_mode()
        self.apply_mode_personalization(self.view_mode)

        # Cargar configuración guardada en la vista expandida en el arranque inicial
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_config_settings(self.config.get_personalization("expanded"))

        # Sincronización inicial del estado MPRIS con la UI tras conectar las señales
        from ui.styles import MAIN_STYLE, get_main_style, _build_qlineargradient
        self.mpris.refresh()

    def _clear_programmatic_move(self) -> None:
        self._is_programmatic_move = False

    def _get_button_gradient_colors(self, mode: Optional[str] = None) -> List[str]:
        target_mode = self.view_mode if mode is None else ("normal" if mode in ("normal", "small", None) else mode)
        p_cfg = self.config.get_personalization(target_mode)
        bg_type = p_cfg.get("background_type", "gradient")
        source = p_cfg.get("button_color_source", "wallpaper" if bg_type == "image" else "gradient")
        theme = p_cfg.get("theme_mode", "gradient_auto")
        manual_c = p_cfg.get("manual_gradient_colors", None)
        auto_c = p_cfg.get("auto_gradient_colors", None)
        wp_c = p_cfg.get("wallpaper_gradient_colors", None)
        custom_c = p_cfg.get("custom_btn_gradient_colors", None)
        fallback_accent = (p_cfg.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()

        # Si el fondo es degradado o color sólido pero la fuente quedó en 'wallpaper', corregir a 'gradient'
        if bg_type == "gradient" and source == "wallpaper":
            source = "gradient"

        raw_colors = None
        if source == "gradient":
            if theme == "gradient_manual":
                raw_colors = manual_c
            elif theme == "gradient_auto":
                raw_colors = auto_c
            elif theme == "solid":
                raw_colors = [fallback_accent, fallback_accent]
            else:
                raw_colors = [fallback_accent, fallback_accent]
        elif source == "wallpaper":
            raw_colors = wp_c or auto_c or [fallback_accent, fallback_accent]
        elif source == "custom":
            raw_colors = custom_c
        else:
            raw_colors = [fallback_accent, fallback_accent]

        if not raw_colors or not isinstance(raw_colors, list) or len(raw_colors) < 1:
            return [fallback_accent, fallback_accent]

        clean_list = [c for c in raw_colors if c and isinstance(c, str)]
        if len(clean_list) == 0:
            return [fallback_accent, fallback_accent]
        elif len(clean_list) == 1:
            return [clean_list[0], clean_list[0]]

        return clean_list

    def _get_current_gradient_colors(self) -> List[str]:
        return self._get_button_gradient_colors(self.view_mode)

    def _apply_normal_mode_style(self) -> None:
        p_cfg = self.config.get_personalization("normal")
        clean_accent = (p_cfg.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        btn_grad_on = bool(p_cfg.get("btn_gradient_effect", True))
        colors = self._get_button_gradient_colors("normal")

        grad_str = _build_qlineargradient(colors) if (btn_grad_on and colors and len(colors) >= 2) else ""
        text_contrast = get_contrasting_text_color(colors[0] if (btn_grad_on and colors) else clean_accent)

        play_bg = grad_str if (btn_grad_on and grad_str) else clean_accent
        play_style = (
            f"QPushButton#PlayButton {{ background: {play_bg}; color: {text_contrast}; border-radius: 22px; font-size: 18px; border: 1.5px solid rgba(255, 255, 255, 0.60); }} "
            f"QPushButton#PlayButton:hover {{ background: {play_bg}; border: 2px solid #ffffff; color: #ffffff; }} "
            f"QPushButton#PlayButton:pressed {{ background: {play_bg}; border: 1.5px solid rgba(255, 255, 255, 0.85); opacity: 0.88; }}"
        )
        glass_ctrl_style = (
            "QPushButton { background: rgba(25, 28, 44, 0.70); border: 1.5px solid rgba(255, 255, 255, 0.22); border-radius: 16px; font-size: 15px; font-weight: bold; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.22); border: 1.5px solid rgba(255, 255, 255, 0.60); } "
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.32); }"
        )

        if hasattr(self, 'btn_play') and self.btn_play:
            self.btn_play.setStyleSheet(play_style)
            play_icon = "pause" if getattr(self, 'is_playing', False) else "play"
            set_button_icon(self.btn_play, play_icon, text_contrast, 20)
        if hasattr(self, 'btn_theme') and self.btn_theme:
            self.btn_theme.setStyleSheet(glass_ctrl_style)
        if hasattr(self, 'btn_prev') and self.btn_prev:
            self.btn_prev.setFixedSize(32, 32)
            self.btn_prev.setStyleSheet(glass_ctrl_style)
            set_button_icon(self.btn_prev, "prev", "#ffffff", 16)
        if hasattr(self, 'btn_stop') and self.btn_stop:
            self.btn_stop.setStyleSheet(glass_ctrl_style)
        if hasattr(self, 'btn_next') and self.btn_next:
            self.btn_next.setFixedSize(32, 32)
            self.btn_next.setStyleSheet(glass_ctrl_style)
            set_button_icon(self.btn_next, "next", "#ffffff", 16)

        # Sincronizar estados activos/inactivos de shuffle, loop y favorito
        is_shuffle = bool(getattr(self.mpris, 'shuffle', False) or getattr(self.mpris, 'is_shuffle', False))
        self.update_shuffle_ui(is_shuffle)
        loop_st = str(getattr(self.mpris, 'loop_status', 'None'))
        self.update_loop_ui(loop_st)
        is_fav = bool(getattr(self, '_current_is_fav', False))
        self._update_like_ui(is_fav)

        if hasattr(self, 'slider_volume') and self.slider_volume:
            self.slider_volume.set_accent_color(clean_accent, colors if btn_grad_on else [clean_accent, clean_accent])

        if hasattr(self, 'btn_mute') and self.btn_mute:
            curr_vol = self.slider_volume.value() if hasattr(self, 'slider_volume') else 100
            icon_name = get_volume_icon_name(curr_vol / 100.0, is_muted=(curr_vol == 0))
            set_button_icon(self.btn_mute, icon_name, "rgba(255, 255, 255, 0.85)", 16)

        if hasattr(self, 'ekg_bg') and self.ekg_bg:
            self.ekg_bg.set_accent_color(clean_accent, gradient_colors=colors)
            self.ekg_bg.set_gradient_colors(colors)
            self.ekg_bg.set_cover_shape(p_cfg.get("cover_shape", "rounded"))

        if hasattr(self, 'btn_close') and self.btn_close:
            self.btn_close.setStyleSheet(
                f"QPushButton {{ font-size: 14px; font-weight: bold; border-radius: 13px; border: 1px solid rgba(255, 255, 255, 0.25); background: rgba(25, 28, 44, 0.85); color: #ffffff; padding: 0px; }} "
                f"QPushButton:hover {{ color: #ffffff; background-color: {clean_accent}; border: 1.5px solid #ffffff; }}"
            )

        if hasattr(self, 'btn_norm_queue') and self.btn_norm_queue:
            self.btn_norm_queue.setStyleSheet(
                "QPushButton { background: rgba(25, 28, 44, 0.85); border: 1px solid rgba(255, 255, 255, 0.25); border-radius: 13px; padding: 0px; } "
                "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border: 1px solid rgba(255, 255, 255, 0.60); }"
            )
            set_button_icon(self.btn_norm_queue, "playlist", "#ffffff", 14)

        if hasattr(self, 'btn_norm_unified_menu') and self.btn_norm_unified_menu:
            self.btn_norm_unified_menu.setStyleSheet(
                "QPushButton { background: rgba(25, 28, 44, 0.85); border: 1px solid rgba(255, 255, 255, 0.25); border-radius: 13px; padding: 0px; } "
                "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border: 1px solid rgba(255, 255, 255, 0.60); }"
            )
            set_button_icon(self.btn_norm_unified_menu, "menu", "#ffffff", 14)

        if hasattr(self, 'badge_label') and self.badge_label:
            clean_fam = p_cfg.get("font_family", "Sans Serif") or "Sans Serif"
            self.badge_label.setStyleSheet(
                f"color: #ffffff; background-color: rgba(0, 0, 0, 0.45); padding: 3px 10px; border-radius: 10px; border: 1px solid {clean_accent}; font-weight: bold; font-size: 11px; font-family: '{clean_fam}', 'Sans Serif', sans-serif;"
            )

    def _apply_compact_mode_style(self) -> None:
        p_cfg = self.config.get_personalization("compact")
        clean_accent = (p_cfg.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        btn_grad_on = bool(p_cfg.get("btn_gradient_effect", True))
        colors = self._get_button_gradient_colors("compact")

        grad_str = _build_qlineargradient(colors) if (btn_grad_on and colors and len(colors) >= 2) else ""
        text_contrast = get_contrasting_text_color(colors[0] if (btn_grad_on and colors) else clean_accent)

        play_bg = grad_str if (btn_grad_on and grad_str) else clean_accent
        play_style = (
            f"QPushButton#PlayButton {{ background: {play_bg}; color: {text_contrast}; border-radius: 22px; font-size: 18px; border: 1.5px solid rgba(255, 255, 255, 0.60); }} "
            f"QPushButton#PlayButton:hover {{ background: {play_bg}; border: 2px solid #ffffff; color: #ffffff; }} "
            f"QPushButton#PlayButton:pressed {{ background: {play_bg}; border: 1.5px solid rgba(255, 255, 255, 0.85); opacity: 0.88; }}"
        )
        glass_ctrl_style = (
            "QPushButton { background: rgba(25, 28, 44, 0.70); border: 1.5px solid rgba(255, 255, 255, 0.22); border-radius: 17px; font-size: 15px; font-weight: bold; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.22); border: 1.5px solid rgba(255, 255, 255, 0.60); } "
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.32); }"
        )

        if hasattr(self, 'btn_compact_play') and self.btn_compact_play:
            self.btn_compact_play.setStyleSheet(play_style)
            play_icon = "pause" if getattr(self, 'is_playing', False) else "play"
            set_button_icon(self.btn_compact_play, play_icon, text_contrast, 20)
        if hasattr(self, 'btn_compact_prev') and self.btn_compact_prev:
            self.btn_compact_prev.setFixedSize(34, 34)
            self.btn_compact_prev.setStyleSheet(glass_ctrl_style)
            set_button_icon(self.btn_compact_prev, "prev", "#ffffff", 16)
        if hasattr(self, 'btn_compact_next') and self.btn_compact_next:
            self.btn_compact_next.setFixedSize(34, 34)
            self.btn_compact_next.setStyleSheet(glass_ctrl_style)
            set_button_icon(self.btn_compact_next, "next", "#ffffff", 16)

        is_shuffle = bool(getattr(self.mpris, 'shuffle', False) or getattr(self.mpris, 'is_shuffle', False))
        self.update_shuffle_ui(is_shuffle)
        loop_st = str(getattr(self.mpris, 'loop_status', 'None'))
        self.update_loop_ui(loop_st)
        is_fav = bool(getattr(self, '_current_is_fav', False))
        self._update_like_ui(is_fav)

        if hasattr(self, 'btn_comp_queue') and self.btn_comp_queue:
            self.btn_comp_queue.setStyleSheet(
                "QPushButton { background: rgba(25, 28, 44, 0.60); border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 14px; } "
                "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border-color: rgba(255, 255, 255, 0.50); }"
            )
            set_button_icon(self.btn_comp_queue, "playlist", "#ffffff", 16)

        if hasattr(self, 'btn_comp_volume') and self.btn_comp_volume:
            curr_vol = self.compact_slider_volume.value() if hasattr(self, 'compact_slider_volume') else 100
            icon_name = get_volume_icon_name(curr_vol / 100.0, is_muted=(curr_vol == 0))
            set_button_icon(self.btn_comp_volume, icon_name, "rgba(255, 255, 255, 0.85)", 16)

        if hasattr(self, 'compact_slider_volume') and self.compact_slider_volume:
            self.compact_slider_volume.set_accent_color(
                clean_accent,
                colors if btn_grad_on else [clean_accent, clean_accent]
            )

        if hasattr(self, 'compact_waveform') and self.compact_waveform:
            self.compact_waveform.set_accent_color(clean_accent)

        if hasattr(self, 'compact_art_widget') and self.compact_art_widget:
            self.compact_art_widget.set_accent_color(clean_accent)
            self.compact_art_widget.set_cover_shape(p_cfg.get("cover_shape", "rounded"))

        if hasattr(self, 'btn_comp_collapse') and self.btn_comp_collapse:
            self.btn_comp_collapse.setStyleSheet(
                "QPushButton { font-size: 14px; font-weight: bold; border-radius: 13px; border: 1px solid rgba(255, 255, 255, 0.25); background: rgba(25, 28, 44, 0.85); color: #ffffff; padding: 0px; } "
                "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border: 1.5px solid #ffffff; }"
            )

        if hasattr(self, 'btn_comp_close') and self.btn_comp_close:
            self.btn_comp_close.setStyleSheet(
                f"QPushButton {{ font-size: 14px; font-weight: bold; border-radius: 13px; padding: 0px; border: 1px solid rgba(255, 255, 255, 0.25); background: rgba(25, 28, 44, 0.85); color: #ffffff; }} "
                f"QPushButton:hover {{ color: #ffffff; background-color: {clean_accent}; border: 1.5px solid #ffffff; }}"
            )

        clean_fam = p_cfg.get("font_family", "Sans Serif") or "Sans Serif"
        if hasattr(self, 'compact_title') and self.compact_title:
            self.compact_title.setStyleSheet(f"color: #ffffff; font-weight: bold; font-size: 13px; border: none; background: transparent; font-family: '{clean_fam}', 'Sans Serif', sans-serif;")
        if hasattr(self, 'compact_artist') and self.compact_artist:
            self.compact_artist.setStyleSheet(f"color: #a0aec0; font-size: 11px; border: none; background: transparent; font-family: '{clean_fam}', 'Sans Serif', sans-serif;")

    def _apply_expanded_mode_style(self) -> None:
        p_cfg = self.config.get_personalization("expanded")
        clean_accent = (p_cfg.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        btn_grad_on = bool(p_cfg.get("btn_gradient_effect", True))
        colors = self._get_button_gradient_colors("expanded")

        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.set_accent_color(clean_accent, btn_gradient_effect=btn_grad_on, gradient_colors=colors)

    def _apply_button_style(self) -> None:
        self._apply_normal_mode_style()
        self._apply_compact_mode_style()
        self._apply_expanded_mode_style()

        active_p = self.config.get_personalization(self.view_mode)
        active_accent = (active_p.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        active_colors = self._get_button_gradient_colors(self.view_mode)
        active_grad_on = bool(active_p.get("btn_gradient_effect", True))

        style_qss = get_main_style(
            active_accent,
            btn_gradient_effect=active_grad_on,
            gradient_colors=active_colors,
            font_family=getattr(self, 'font_family', 'Sans Serif')
        )
        if hasattr(self, 'container') and self.container:
            self.container.setStyleSheet(style_qss)

        self._update_mode_buttons_styles()

        if hasattr(self, 'mpris') and self.mpris:
            loop_st = getattr(self.mpris, 'loop_status', 'None')
            self.update_loop_ui(loop_st)

            shuffle_st = getattr(self.mpris, 'shuffle', False) or getattr(self.mpris, 'is_shuffle', False)
            self.update_shuffle_ui(shuffle_st)

            meta = getattr(self.mpris, 'current_metadata', {}) or {}
            title = meta.get("title", "")
            artist = meta.get("artist", "")
            is_fav = self.config.is_favorite(title, artist) if hasattr(self, 'config') else False
            self._update_like_ui(is_fav)

    def init_ui(self):
        self.set_window_flags()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        p_cfg = self.config.get_personalization(self.view_mode)
        bg_img_path = p_cfg.get("background_image", "")
        interval_sec = p_cfg.get("bg_slideshow_interval_sec", 15)
        folder_path = p_cfg.get("bg_folder", "")
        enabled = p_cfg.get("bg_slideshow_enabled", True)
        aspect_mode = p_cfg.get("bg_aspect_mode", "stretch")

        self.container = BackgroundContainer(
            self,
            bg_path=bg_img_path,
            interval_sec=interval_sec,
            folder_path=folder_path,
            enabled=enabled,
            aspect_mode=aspect_mode,
            accent_color=self.accent_color,
            theme_mode=self.theme_mode,
            gradient_colors=self._get_current_gradient_colors(),
            background_type=self.background_type
        )
        self.container.setObjectName("CentralContainer")
        self.container.setMouseTracking(True)

        self.container_layout = QVBoxLayout(self.container)
        self.container_layout.setContentsMargins(14, 12, 14, 10)
        self.container_layout.setSpacing(8)

        # ----------------------------------------------------
        # 1. BARRA SUPERIOR (Modo Normal / Pequeño)
        # ----------------------------------------------------
        top_bar_layout = QHBoxLayout()
        top_bar_layout.setContentsMargins(4, 0, 4, 0)
        top_bar_layout.setSpacing(5)

        brand_str = str(self.brand_name).upper()
        self.badge_label = QLabel(f"🎧 {brand_str}", self.container)
        self.badge_label.setObjectName("BadgeLabel")
        self.badge_label.setFont(QFont("Sans Serif", 9, QFont.Weight.Bold))
        self.badge_label.setStyleSheet("color: #ffffff; background-color: rgba(0, 0, 0, 0.45); padding: 3px 10px; border-radius: 10px; border: 1px solid #ff1744;")
        top_bar_layout.addWidget(self.badge_label)
        top_bar_layout.addStretch()

        # Botón de Lista de Canciones en Modo Pequeño (Acceso rápido directo)
        self.btn_norm_queue = QPushButton("", self.container)
        self.btn_norm_queue.setObjectName("btn_norm_queue")
        self.btn_norm_queue.setFixedSize(26, 26)
        self.btn_norm_queue.setToolTip("Ver lista de canciones")
        self.btn_norm_queue.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_norm_queue.setStyleSheet(
            "QPushButton { background: rgba(25, 28, 44, 0.85); border: 1px solid rgba(255, 255, 255, 0.25); border-radius: 13px; padding: 0px; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border: 1px solid rgba(255, 255, 255, 0.60); }"
        )
        self.btn_norm_queue.clicked.connect(self._on_compact_queue_clicked)
        set_button_icon(self.btn_norm_queue, "playlist", "#ffffff", 14)
        top_bar_layout.addWidget(self.btn_norm_queue)

        # Botones de Selección de Modo en Modo Pequeño (Navegación de la App)
        self.btn_norm_mode_small = QPushButton("▣", self.container)
        self.btn_norm_mode_small.setFixedSize(26, 26)
        self.btn_norm_mode_small.setToolTip("Modo Pequeño")
        self.btn_norm_mode_small.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_norm_mode_small.clicked.connect(lambda: self.set_view_mode("normal"))
        top_bar_layout.addWidget(self.btn_norm_mode_small)

        self.btn_norm_mode_compact = QPushButton("▤", self.container)
        self.btn_norm_mode_compact.setFixedSize(26, 26)
        self.btn_norm_mode_compact.setToolTip("Modo Compacto")
        self.btn_norm_mode_compact.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_norm_mode_compact.clicked.connect(lambda: self.set_view_mode("compact"))
        top_bar_layout.addWidget(self.btn_norm_mode_compact)

        self.btn_norm_mode_expanded = QPushButton("▦", self.container)
        self.btn_norm_mode_expanded.setFixedSize(26, 26)
        self.btn_norm_mode_expanded.setToolTip("Modo Expandido")
        self.btn_norm_mode_expanded.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_norm_mode_expanded.clicked.connect(lambda: self.set_view_mode("expanded"))
        top_bar_layout.addWidget(self.btn_norm_mode_expanded)

        self.btn_norm_settings = QPushButton("⚙", self.container)
        self.btn_norm_settings.setFixedSize(26, 26)
        self.btn_norm_settings.setToolTip("Personalización y Temas")
        self.btn_norm_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_norm_settings.clicked.connect(self.open_personalization_dialog)
        top_bar_layout.addWidget(self.btn_norm_settings)

        self.btn_close = QPushButton("×", self.container)
        self.btn_close.setFixedSize(26, 26)
        self.btn_close.setToolTip("Cerrar")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setStyleSheet(
            "QPushButton { font-size: 14px; font-weight: bold; border-radius: 13px; padding: 0px; border: 1px solid rgba(255, 255, 255, 0.25); background: rgba(25, 28, 44, 0.85); color: #ffffff; } "
            "QPushButton:hover { color: #ffffff; background-color: #ff1744; border: 1.5px solid #ffffff; }"
        )
        self.btn_close.clicked.connect(QApplication.instance().quit)
        top_bar_layout.addWidget(self.btn_close)

        self.container_layout.addLayout(top_bar_layout)

        # ----------------------------------------------------
        # 2. VISTA STACKED (Index 0: Normal, Index 1: Compacto, Index 2: Expandido en Grande)
        # ----------------------------------------------------
        self.stacked = QStackedWidget(self.container)

        # --- VISTA NORMAL (INDEX 0) ---
        self.normal_page = QWidget()
        normal_layout = QVBoxLayout(self.normal_page)
        normal_layout.setContentsMargins(0, 0, 0, 0)
        normal_layout.setSpacing(8)

        # Pantalla de Arte / Fondo con Audífonos y EKG de シ︎🎧.jpeg
        self.art_screen = QLabel(self.normal_page)
        self.art_screen.setObjectName("ArtScreen")
        self.art_screen.setStyleSheet("background: transparent; border: none;")
        self.art_screen.setMinimumHeight(130)
        self.art_screen.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.art_screen.setScaledContents(True)

        art_screen_layout = QVBoxLayout(self.art_screen)
        art_screen_layout.setContentsMargins(0, 0, 0, 0)

        norm_p = self.config.get_personalization("normal")
        norm_accent = norm_p.get("accent_color", "#ff1744")
        norm_colors = self._get_button_gradient_colors("normal")

        self.ekg_bg = HeadphoneEKGWidget(
            self.art_screen,
            accent_color=norm_accent,
            gradient_colors=norm_colors,
            custom_bg_path=norm_p.get("custom_inner_image", ""),
            art_mode=norm_p.get("inner_art_mode", "auto"),
            cover_shape=norm_p.get("cover_shape", "rounded"),
        )
        art_screen_layout.addWidget(self.ekg_bg)

        normal_layout.addWidget(self.art_screen, stretch=1)

        # Título y Artista al estilo mundo rosa.jpeg (Alineados a la izquierda + Corazón Favorito)
        info_row = QHBoxLayout()
        info_row.setContentsMargins(4, 0, 4, 0)
        info_row.setSpacing(6)

        info_layout = QVBoxLayout()
        info_layout.setSpacing(1)

        self.title_label = MarqueeLabel("Sin título", font=QFont("Sans Serif", 11, QFont.Weight.Bold), color_str="#ffffff", parent=self.normal_page)
        self.title_label.setFixedHeight(22)
        info_layout.addWidget(self.title_label)

        self.artist_label = MarqueeLabel("Artista", font=QFont("Sans Serif", 9), color_str="#d0d4eb", parent=self.normal_page)
        self.artist_label.setFixedHeight(18)
        info_layout.addWidget(self.artist_label)

        info_row.addLayout(info_layout, stretch=1)

        self.btn_like = QPushButton("", self.normal_page)
        self.btn_like.setFixedSize(28, 28)
        self.btn_like.setToolTip("Marcar / Desmarcar Favorito (Ctrl+F)")
        self.btn_like.setStyleSheet(
            "QPushButton { background: rgba(25, 28, 44, 0.60); border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 14px; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border-color: rgba(255, 255, 255, 0.50); }"
        )
        self.btn_like.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_like.clicked.connect(self.toggle_favorite)
        set_button_icon(self.btn_like, "favorite", "#ffffff", 16)
        info_row.addWidget(self.btn_like, alignment=Qt.AlignmentFlag.AlignVCenter)

        normal_layout.addLayout(info_row)

        # Seekbar & Tiempo Dual
        progress_layout = QVBoxLayout()
        progress_layout.setSpacing(2)

        self.progress_bar = SeekSlider(Qt.Orientation.Horizontal, self.normal_page)
        self.progress_bar.setObjectName("ProgressBar")
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.sliderPressed.connect(self._on_slider_pressed)
        self.progress_bar.sliderMoved.connect(self._on_slider_moved)
        self.progress_bar.sliderReleased.connect(self._on_slider_released)
        progress_layout.addWidget(self.progress_bar)

        time_box_layout = QHBoxLayout()
        time_box_layout.setContentsMargins(2, 0, 2, 0)

        self.time_left_label = QLabel("0:00", self.normal_page)
        self.time_left_label.setFont(QFont("Sans Serif", 8, QFont.Weight.Bold))
        self.time_left_label.setStyleSheet("color: #ffffff;")

        self.time_right_label = QLabel("-0:00", self.normal_page)
        self.time_right_label.setFont(QFont("Sans Serif", 8, QFont.Weight.Bold))
        self.time_right_label.setStyleSheet("color: #d0d4eb;")

        time_box_layout.addWidget(self.time_left_label)
        time_box_layout.addStretch()
        time_box_layout.addWidget(self.time_right_label)
        progress_layout.addLayout(time_box_layout)

        normal_layout.addLayout(progress_layout)

        # Fila de 5 Controles Perfectamente Simétricos ( ⇄/🔀   ⏮   [▶/⏸]   ⏭   ↻ )
        controls_layout = QHBoxLayout()
        controls_layout.setContentsMargins(4, 2, 4, 2)
        controls_layout.setSpacing(12)

        controls_layout.addStretch()

        # 1. Extremo Izquierdo: Aleatorio (⇄ / 🔀)
        self.btn_shuffle = QPushButton("", self.normal_page)
        self.btn_shuffle.setFixedSize(32, 32)
        self.btn_shuffle.setToolTip("Alternar reproducción aleatoria")
        self.btn_shuffle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_shuffle.clicked.connect(self.mpris.toggle_shuffle)
        set_button_icon(self.btn_shuffle, "shuffle", "#ffffff", 16)
        controls_layout.addWidget(self.btn_shuffle)

        # 2. Izquierda: Pista Anterior (⏮)
        self.btn_prev = QPushButton("", self.normal_page)
        self.btn_prev.setFixedSize(32, 32)
        self.btn_prev.setToolTip("Pista anterior")
        self.btn_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prev.clicked.connect(self.mpris.previous)
        set_button_icon(self.btn_prev, "prev", "#ffffff", 16)
        controls_layout.addWidget(self.btn_prev)

        # 3. CENTRO EXACTO: Botón Play/Pausa principal en círculo rojo relleno
        self.btn_play = QPushButton("", self.normal_page)
        self.btn_play.setObjectName("PlayButton")
        self.btn_play.setFixedSize(44, 44)
        self.btn_play.setToolTip("Reproducir / Pausar (Espacio)")
        self.btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play.clicked.connect(self.mpris.play_pause)
        set_button_icon(self.btn_play, "play", "#ffffff", 20)
        controls_layout.addWidget(self.btn_play)

        # 4. Derecha: Pista Siguiente (⏭)
        self.btn_next = QPushButton("", self.normal_page)
        self.btn_next.setFixedSize(32, 32)
        self.btn_next.setToolTip("Pista siguiente")
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.clicked.connect(self.mpris.next)
        set_button_icon(self.btn_next, "next", "#ffffff", 16)
        controls_layout.addWidget(self.btn_next)

        # 5. Extremo Derecho: Repetición (↻)
        self.btn_loop = QPushButton("", self.normal_page)
        self.btn_loop.setFixedSize(32, 32)
        self.btn_loop.setToolTip("Alternar modo de repetición (None / Track / Playlist)")
        self.btn_loop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_loop.clicked.connect(self.mpris.cycle_loop_status)
        set_button_icon(self.btn_loop, "repeat", "#ffffff", 16)
        controls_layout.addWidget(self.btn_loop)

        # Botón para detener reproducción (Opcional - invisible en UI simplificada o para compatibilidad)
        self.btn_stop = QPushButton("■", self.normal_page)
        self.btn_stop.setFixedSize(28, 28)
        self.btn_stop.setToolTip("Detener")
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.clicked.connect(self.mpris.stop)
        self.btn_stop.hide()

        # Botón para cambiar de tema manualmente
        self.btn_theme = QPushButton("🎨", self.normal_page)
        self.btn_theme.setFixedSize(28, 28)
        self.btn_theme.setToolTip("Personalización y Temas")
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.clicked.connect(self.open_personalization_dialog)
        self.btn_theme.hide()

        controls_layout.addStretch()

        normal_layout.addLayout(controls_layout)

        # Control de Volumen Inferior (Botón Silenciar + Slider)
        volume_layout = QHBoxLayout()
        volume_layout.setContentsMargins(4, 2, 4, 2)
        volume_layout.setSpacing(6)

        self.btn_mute = QPushButton("", self.normal_page)
        self.btn_mute.setFixedSize(22, 22)
        self.btn_mute.setToolTip("Silenciar / Desilenciar")
        self.btn_mute.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mute.setStyleSheet("QPushButton { border: none; background: transparent; }")
        self.btn_mute.clicked.connect(self._toggle_mute)
        set_button_icon(self.btn_mute, "volume_high", "rgba(255, 255, 255, 0.85)", 16)
        volume_layout.addWidget(self.btn_mute)

        self.slider_volume = Y2KVolumeSlider(self.normal_page)
        self.slider_volume.setObjectName("VolumeSlider")
        self.slider_volume.setRange(0, 100)
        self.slider_volume.setValue(100)
        self.slider_volume.set_accent_color(norm_accent, norm_colors if norm_p.get("btn_gradient_effect", True) else [norm_accent, norm_accent])
        self.slider_volume.valueChanged.connect(self._on_volume_slider_changed)

        volume_layout.addWidget(self.slider_volume)

        normal_layout.addLayout(volume_layout)
        self.stacked.addWidget(self.normal_page)

        # --- VISTA COMPACTA (INDEX 1: MINI-PLAYER HORIZONTAL ESPACIOSO) ---
        self.compact_page = QWidget()
        compact_main_layout = QHBoxLayout(self.compact_page)
        compact_main_layout.setContentsMargins(18, 20, 18, 20)
        compact_main_layout.setSpacing(18)

        comp_p = self.config.get_personalization("compact")
        comp_accent = comp_p.get("accent_color", "#ff1744")
        comp_colors = self._get_button_gradient_colors("compact")

        # 1. Izquierda: Carátula cuadrada grande centrada verticalmente
        compact_art_col = QVBoxLayout()
        compact_art_col.setContentsMargins(0, 0, 0, 0)
        compact_art_col.setSpacing(0)
        compact_art_col.addStretch(1)
        self.compact_art_widget = CompactCoverWidget(size=COMPACT_ART_SIZE, radius=20, accent_color=comp_accent, cover_shape=comp_p.get("cover_shape", "rounded"), parent=self.compact_page)
        compact_art_col.addWidget(self.compact_art_widget, alignment=Qt.AlignmentFlag.AlignCenter)
        compact_art_col.addStretch(1)
        compact_main_layout.addLayout(compact_art_col)

        # 2. Derecha: Columna de información y controles
        compact_right_layout = QVBoxLayout()
        compact_right_layout.setContentsMargins(0, 0, 0, 0)
        compact_right_layout.setSpacing(6)

        # A. Fila Superior: [⌄] ... [🔊] [slider volumen] [⋮] [×]
        compact_top_row = QHBoxLayout()
        compact_top_row.setContentsMargins(0, 0, 0, 0)
        compact_top_row.setSpacing(6)

        self.btn_comp_collapse = QPushButton("⌄", self.compact_page)
        self.btn_comp_collapse.setFixedSize(26, 26)
        self.btn_comp_collapse.setToolTip("Volver al Modo Pequeño (Ctrl+C / F11)")
        self.btn_comp_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_comp_collapse.setStyleSheet("QPushButton { font-size: 16px; font-weight: bold; border: none; background: transparent; color: rgba(255, 255, 255, 0.70); } QPushButton:hover { color: #ffffff; }")
        self.btn_comp_collapse.clicked.connect(lambda: self.set_view_mode("normal"))
        compact_top_row.addWidget(self.btn_comp_collapse)

        compact_top_row.addStretch()

        self.btn_comp_volume = QPushButton("", self.compact_page)
        self.btn_comp_volume.setFixedSize(22, 22)
        self.btn_comp_volume.setToolTip("Silenciar / Desilenciar")
        self.btn_comp_volume.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_comp_volume.setStyleSheet("QPushButton { border: none; background: transparent; }")
        self.btn_comp_volume.clicked.connect(self._toggle_mute)
        set_button_icon(self.btn_comp_volume, "volume_high", "rgba(255, 255, 255, 0.70)", 16)
        compact_top_row.addWidget(self.btn_comp_volume)

        self.compact_slider_volume = Y2KVolumeSlider(self.compact_page)
        self.compact_slider_volume.setObjectName("CompactVolumeSlider")
        self.compact_slider_volume.setFixedWidth(75)
        self.compact_slider_volume.setFixedHeight(18)
        self.compact_slider_volume.setRange(0, 100)
        self.compact_slider_volume.setValue(100)
        self.compact_slider_volume.set_accent_color(comp_accent, comp_colors if comp_p.get("btn_gradient_effect", True) else [comp_accent, comp_accent])
        self.compact_slider_volume.setToolTip("Volumen")
        self.compact_slider_volume.setCursor(Qt.CursorShape.PointingHandCursor)
        self.compact_slider_volume.valueChanged.connect(self._on_volume_slider_changed)
        compact_top_row.addWidget(self.compact_slider_volume)

        self.btn_comp_menu = QPushButton("", self.compact_page)
        self.btn_comp_menu.setObjectName("btn_comp_unified_menu")
        self.btn_comp_menu.setFixedSize(26, 26)
        self.btn_comp_menu.setToolTip("Menú y opciones")
        self.btn_comp_menu.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_comp_menu.setStyleSheet("QPushButton { border: none; background: transparent; }")
        self.btn_comp_menu.clicked.connect(self.open_personalization_dialog)
        set_button_icon(self.btn_comp_menu, "menu", "rgba(255, 255, 255, 0.70)", 16)
        compact_top_row.addWidget(self.btn_comp_menu)

        self.btn_comp_close = QPushButton("×", self.compact_page)
        self.btn_comp_close.setFixedSize(26, 26)
        self.btn_comp_close.setToolTip("Cerrar")
        self.btn_comp_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_comp_close.setStyleSheet(
            f"QPushButton {{ font-size: 14px; font-weight: bold; border-radius: 13px; padding: 0px; border: 1px solid rgba(255, 255, 255, 0.15); background: rgba(25, 28, 44, 0.75); color: {comp_accent}; }} "
            f"QPushButton:hover {{ color: #ffffff; background-color: {comp_accent}; border: 1px solid {comp_accent}; }}"
        )
        self.btn_comp_close.clicked.connect(QApplication.instance().quit)
        compact_top_row.addWidget(self.btn_comp_close)

        compact_right_layout.addLayout(compact_top_row)

        # B. Título y Artista
        compact_info_col = QVBoxLayout()
        compact_info_col.setSpacing(1)
        self.compact_title = MarqueeLabel("Sin reproducción", font=QFont("Sans Serif", 14, QFont.Weight.Bold), color_str="#ffffff", parent=self.compact_page)
        self.compact_title.setFixedHeight(24)
        compact_info_col.addWidget(self.compact_title)

        self.compact_artist = MarqueeLabel("Artista", font=QFont("Sans Serif", 9), color_str="#94a3b8", parent=self.compact_page)
        self.compact_artist.setFixedHeight(17)
        compact_info_col.addWidget(self.compact_artist)
        compact_right_layout.addLayout(compact_info_col)

        # C. Fila de Íconos Media y Barras de Ecualizador: [☰♪] [ WaveformVisualizer ] [♥]
        compact_mid_row = QHBoxLayout()
        compact_mid_row.setContentsMargins(2, 0, 2, 0)
        compact_mid_row.setSpacing(8)
        self.btn_comp_queue = QPushButton("", self.compact_page)
        self.btn_comp_queue.setFixedSize(28, 28)
        self.btn_comp_queue.setToolTip("Ver lista de canciones")
        self.btn_comp_queue.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_comp_queue.setStyleSheet(
            "QPushButton { background: rgba(25, 28, 44, 0.60); border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 14px; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border-color: rgba(255, 255, 255, 0.50); }"
        )
        self.btn_comp_queue.clicked.connect(self._on_compact_queue_clicked)
        set_button_icon(self.btn_comp_queue, "playlist", "#ffffff", 16)
        compact_mid_row.addWidget(self.btn_comp_queue)

        self.compact_waveform = WaveformVisualizerWidget(bar_count=36, accent_color=comp_accent, height=22, parent=self.compact_page)
        compact_mid_row.addWidget(self.compact_waveform, stretch=1)

        self.btn_compact_like = QPushButton("", self.compact_page)
        self.btn_compact_like.setFixedSize(28, 28)
        self.btn_compact_like.setToolTip("Marcar / Desmarcar Favorito (Ctrl+F)")
        self.btn_compact_like.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compact_like.setStyleSheet(
            "QPushButton { background: rgba(25, 28, 44, 0.60); border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 14px; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border-color: rgba(255, 255, 255, 0.50); }"
        )
        self.btn_compact_like.clicked.connect(self.toggle_favorite)
        set_button_icon(self.btn_compact_like, "favorite", "#ffffff", 16)
        compact_mid_row.addWidget(self.btn_compact_like)

        compact_right_layout.addLayout(compact_mid_row)

        # D. Barra de Progreso y Tiempos
        compact_prog_col = QVBoxLayout()
        compact_prog_col.setSpacing(2)

        self.compact_progress_bar = SeekSlider(Qt.Orientation.Horizontal, self.compact_page)
        self.compact_progress_bar.setObjectName("ProgressBar")
        self.compact_progress_bar.setRange(0, 1000)
        self.compact_progress_bar.setFixedHeight(14)
        self.compact_progress_bar.sliderPressed.connect(self._on_slider_pressed)
        self.compact_progress_bar.sliderMoved.connect(self._on_compact_slider_moved)
        self.compact_progress_bar.sliderReleased.connect(self._on_compact_slider_released)
        compact_prog_col.addWidget(self.compact_progress_bar)

        compact_time_row = QHBoxLayout()
        compact_time_row.setContentsMargins(2, 0, 2, 0)
        self.compact_time_left = QLabel("0:00", self.compact_page)
        self.compact_time_left.setFont(QFont("Sans Serif", 8))
        self.compact_time_left.setStyleSheet("color: #94a3b8;")
        compact_time_row.addWidget(self.compact_time_left)
        compact_time_row.addStretch()
        self.compact_time_right = QLabel("0:00", self.compact_page)
        self.compact_time_right.setFont(QFont("Sans Serif", 8))
        self.compact_time_right.setStyleSheet("color: #94a3b8;")
        compact_time_row.addWidget(self.compact_time_right)
        compact_prog_col.addLayout(compact_time_row)

        compact_right_layout.addLayout(compact_prog_col)

        # E. Fila de Controles Inferior: [⇄] [⏮] [▶/⏸] [⏭] [A→]
        compact_bottom_row = QHBoxLayout()
        compact_bottom_row.setContentsMargins(4, 2, 4, 2)
        self.btn_compact_shuffle = QPushButton("", self.compact_page)
        self.btn_compact_shuffle.setFixedSize(34, 34)
        self.btn_compact_shuffle.setToolTip("Alternar reproducción aleatoria")
        self.btn_compact_shuffle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compact_shuffle.clicked.connect(self.mpris.toggle_shuffle)
        set_button_icon(self.btn_compact_shuffle, "shuffle", "#ffffff", 16)
        compact_bottom_row.addWidget(self.btn_compact_shuffle)

        compact_bottom_row.addStretch()

        self.btn_compact_prev = QPushButton("", self.compact_page)
        self.btn_compact_prev.setFixedSize(34, 34)
        self.btn_compact_prev.setToolTip("Pista anterior")
        self.btn_compact_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compact_prev.clicked.connect(self.mpris.previous)
        set_button_icon(self.btn_compact_prev, "prev", "#ffffff", 16)
        compact_bottom_row.addWidget(self.btn_compact_prev)

        compact_bottom_row.addStretch()

        self.btn_compact_play = QPushButton("", self.compact_page)
        self.btn_compact_play.setObjectName("PlayButton")
        self.btn_compact_play.setFixedSize(44, 44)
        self.btn_compact_play.setToolTip("Reproducir / Pausar (Espacio)")
        self.btn_compact_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compact_play.clicked.connect(self.mpris.play_pause)
        set_button_icon(self.btn_compact_play, "play", "#ffffff", 20)
        self._update_compact_play_style()
        compact_bottom_row.addWidget(self.btn_compact_play)

        compact_bottom_row.addStretch()

        self.btn_compact_next = QPushButton("", self.compact_page)
        self.btn_compact_next.setFixedSize(34, 34)
        self.btn_compact_next.setToolTip("Pista siguiente")
        self.btn_compact_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compact_next.clicked.connect(self.mpris.next)
        set_button_icon(self.btn_compact_next, "next", "#ffffff", 16)
        compact_bottom_row.addWidget(self.btn_compact_next)

        compact_bottom_row.addStretch()

        self.btn_compact_loop = QPushButton("", self.compact_page)
        self.btn_compact_loop.setFixedSize(34, 34)
        self.btn_compact_loop.setToolTip("Alternar modo de repetición")
        self.btn_compact_loop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compact_loop.clicked.connect(self.mpris.cycle_loop_status)
        set_button_icon(self.btn_compact_loop, "repeat", "#ffffff", 16)
        compact_bottom_row.addWidget(self.btn_compact_loop)

        compact_right_layout.addLayout(compact_bottom_row)
        compact_main_layout.addLayout(compact_right_layout, stretch=1)
        self.stacked.addWidget(self.compact_page)

        # --- VISTA EXPANDIDA EN GRANDE (INDEX 2) ---
        exp_p = self.config.get_personalization("expanded")
        exp_accent = exp_p.get("accent_color", "#ff1744")
        exp_colors = self._get_button_gradient_colors("expanded")

        self.expanded_page = ExpandedPageView(
            parent=self.container,
            audio_engine=self.mpris,
            config=self.config,
        )
        self.expanded_page.set_accent_color(exp_accent, btn_gradient_effect=exp_p.get("btn_gradient_effect", True), gradient_colors=exp_colors)
        self.expanded_page.update_config_settings(exp_p)
        self.expanded_page.play_track_requested.connect(self._on_expanded_play_track)
        self.expanded_page.open_personalization_requested.connect(self.open_personalization_dialog)
        self.expanded_page.view_mode_requested.connect(self.set_view_mode)
        self.expanded_page.toggle_compact_mode_requested.connect(self.toggle_compact_mode)
        self.expanded_page.toggle_normal_mode_requested.connect(self.toggle_normal_mode)
        self.expanded_page.choose_music_folder_requested.connect(self._choose_music_folder)

        self.expanded_page.play_pause_requested.connect(self.mpris.play_pause)
        self.expanded_page.stop_requested.connect(self.mpris.stop)
        self.expanded_page.next_requested.connect(self.mpris.next)
        self.expanded_page.prev_requested.connect(self.mpris.previous)
        self.expanded_page.seek_requested.connect(self._on_expanded_seek)
        self.expanded_page.volume_changed.connect(self.mpris.set_volume)
        self.expanded_page.toggle_fav_requested.connect(self.toggle_favorite)
        self.expanded_page.loop_requested.connect(self.mpris.cycle_loop_status)
        self.expanded_page.shuffle_requested.connect(self.mpris.toggle_shuffle)
        self.expanded_page.change_background_requested.connect(self.container.next_background)
        self.expanded_page.toggle_art_mode_requested.connect(self._toggle_art_mode)
        self.expanded_page.open_add_link_requested.connect(self.open_add_link_dialog)
        self.expanded_page.open_remote_connect_requested.connect(self.open_remote_connect_dialog)
        if hasattr(self.mpris, "playback_recorded") and hasattr(self.expanded_page, "music_home_view"):
            self.mpris.playback_recorded.connect(self.expanded_page.music_home_view.on_playback_recorded)
        self.stacked.addWidget(self.expanded_page)

        self.container_layout.addWidget(self.stacked)
        outer_layout.addWidget(self.container)

    def apply_mode(self):
        if getattr(self, '_in_apply_mode', False):
            return
        self._in_apply_mode = True
        try:
            self.set_window_flags()

            is_exp = (self.view_mode == "expanded")
            if hasattr(self, 'container') and self.container:
                self.container.is_expanded = is_exp
                self.container.update()

            is_normal = (self.view_mode == "normal")
            has_unified = getattr(self, 'btn_norm_unified_menu', None) is not None
            top_widgets = [
                getattr(self, 'badge_label', None),
                getattr(self, 'btn_norm_queue', None),
                getattr(self, 'btn_close', None),
                getattr(self, 'btn_norm_unified_menu', None),
                getattr(self, 'btn_norm_mode_small', None),
                getattr(self, 'btn_norm_mode_compact', None),
                getattr(self, 'btn_norm_mode_expanded', None),
                getattr(self, 'btn_norm_settings', None),
            ]
            for w in top_widgets:
                if w:
                    if not is_normal:
                        w.setVisible(False)
                    else:
                        if has_unified:
                            w.setVisible(w in (getattr(self, 'badge_label', None), getattr(self, 'btn_norm_queue', None), getattr(self, 'btn_close', None), getattr(self, 'btn_norm_unified_menu', None)))
                        else:
                            w.setVisible(True)

            if is_exp:
                if hasattr(self, 'container_layout') and self.container_layout:
                    self.container_layout.setContentsMargins(0, 0, 0, 0)
                    self.container_layout.setSpacing(0)
                self.stacked.setCurrentIndex(2)
                # Pausar reproductores de video inactivos para liberar memoria RAM y CPU
                if hasattr(self, 'ekg_bg') and self.ekg_bg and hasattr(self.ekg_bg, '_video_player') and self.ekg_bg._video_player:
                    self.ekg_bg._video_player.pause()
                if hasattr(self, 'compact_art_widget') and self.compact_art_widget and hasattr(self.compact_art_widget, '_video_player') and self.compact_art_widget._video_player:
                    self.compact_art_widget._video_player.pause()
                if hasattr(self, 'expanded_page') and self.expanded_page and hasattr(self.expanded_page, 'artwork_ekg_widget') and self.expanded_page.artwork_ekg_widget:
                    if hasattr(self.expanded_page.artwork_ekg_widget, '_video_player') and self.expanded_page.artwork_ekg_widget._video_player:
                        if self.expanded_page.artwork_ekg_widget.is_playing or getattr(self.expanded_page.artwork_ekg_widget, 'always_play', False):
                            self.expanded_page.artwork_ekg_widget._video_player.play()
                self.setMinimumSize(EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)
                self.setMaximumSize(16777215, 16777215)
                self.resize(EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)
                QApplication.processEvents()
                if not self.isMaximized():
                    self.showMaximized()
            else:
                self.setMinimumSize(0, 0)
                self.setMaximumSize(16777215, 16777215)
                if self.isMaximized() or self.isFullScreen():
                    self.showNormal()

                if self.view_mode == "compact":
                    if hasattr(self, 'container_layout') and self.container_layout:
                        self.container_layout.setContentsMargins(0, 0, 0, 0)
                        self.container_layout.setSpacing(0)
                    self.stacked.setCurrentIndex(1)
                    if hasattr(self, 'ekg_bg') and self.ekg_bg and hasattr(self.ekg_bg, '_video_player') and self.ekg_bg._video_player:
                        self.ekg_bg._video_player.pause()
                    if hasattr(self, 'expanded_page') and self.expanded_page and hasattr(self.expanded_page, 'artwork_ekg_widget') and self.expanded_page.artwork_ekg_widget:
                        if hasattr(self.expanded_page.artwork_ekg_widget, '_video_player') and self.expanded_page.artwork_ekg_widget._video_player:
                            self.expanded_page.artwork_ekg_widget._video_player.pause()
                    if hasattr(self, 'compact_art_widget') and self.compact_art_widget and hasattr(self.compact_art_widget, '_video_player') and self.compact_art_widget._video_player:
                        if getattr(self.compact_art_widget, 'is_playing', False) or getattr(self.compact_art_widget, 'always_play', False):
                            self.compact_art_widget._video_player.play()
                else: # "normal" -> Modo Pequeño
                    if hasattr(self, 'container_layout') and self.container_layout:
                        self.container_layout.setContentsMargins(14, 12, 14, 10)
                        self.container_layout.setSpacing(8)
                    self.stacked.setCurrentIndex(0)
                    if hasattr(self, 'compact_art_widget') and self.compact_art_widget and hasattr(self.compact_art_widget, '_video_player') and self.compact_art_widget._video_player:
                        self.compact_art_widget._video_player.pause()
                    if hasattr(self, 'expanded_page') and self.expanded_page and hasattr(self.expanded_page, 'artwork_ekg_widget') and self.expanded_page.artwork_ekg_widget:
                        if hasattr(self.expanded_page.artwork_ekg_widget, '_video_player') and self.expanded_page.artwork_ekg_widget._video_player:
                            self.expanded_page.artwork_ekg_widget._video_player.pause()
                    if hasattr(self, 'ekg_bg') and self.ekg_bg and hasattr(self.ekg_bg, '_video_player') and self.ekg_bg._video_player:
                        if getattr(self.ekg_bg, 'is_playing', False) or (getattr(self.ekg_bg, 'art_mode', '') == 'custom_always'):
                            self.ekg_bg._video_player.play()

                self._apply_floating_geometry()

            self._update_mode_buttons_styles()
        finally:
            self._in_apply_mode = False

    def _apply_floating_geometry(self) -> None:
        if self.view_mode == "expanded":
            return

        is_compact = (self.view_mode == "compact")
        target_w = COMPACT_WIDTH if is_compact else NORMAL_WIDTH
        target_h = COMPACT_HEIGHT if is_compact else NORMAL_HEIGHT

        self.setFixedSize(target_w, target_h)
        self.resize(target_w, target_h)

        screen = self.screen() or QApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            mode_prefix = "compact" if is_compact else "normal"

            user_moved = bool(self.config.get(f"{mode_prefix}_user_moved", False))
            pos_x = self.config.get(f"{mode_prefix}_pos_x")
            pos_y = self.config.get(f"{mode_prefix}_pos_y")

            # Posición predeterminada fija: esquina inferior izquierda con 40px de margen
            default_x = avail.x() + 40
            default_y = avail.y() + avail.height() - target_h - 40

            if not user_moved or pos_x is None or pos_y is None or (pos_x == 0 and pos_y == 0):
                target_x = default_x
                target_y = default_y
            else:
                target_x = pos_x
                target_y = pos_y

            min_visible = 50
            if target_x > avail.x() + avail.width() - min_visible:
                target_x = max(avail.x(), avail.x() + avail.width() - target_w)
            elif target_x < avail.x() - target_w + min_visible:
                target_x = avail.x()

            if target_y > avail.y() + avail.height() - min_visible:
                target_y = max(avail.y(), avail.y() + avail.height() - target_h)
            elif target_y < avail.y():
                target_y = avail.y()

            self._is_programmatic_move = True
            try:
                self.move(target_x, target_y)
                self.config.set(f"{mode_prefix}_pos_x", target_x)
                self.config.set(f"{mode_prefix}_pos_y", target_y)
                self.config.set("pos_x", target_x)
                self.config.set("pos_y", target_y)
            finally:
                QTimer.singleShot(150, self._clear_programmatic_move)

    def _update_mode_buttons_styles(self) -> None:
        norm_p = self.config.get_personalization("normal")
        norm_accent = (norm_p.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        norm_grad = bool(norm_p.get("btn_gradient_effect", True))
        norm_colors = self._get_button_gradient_colors("normal")

        # 1. Modo Normal Top Bar (26px height, rounded 13px)
        norm_btns = [
            ("normal", getattr(self, 'btn_norm_mode_small', None)),
            ("compact", getattr(self, 'btn_norm_mode_compact', None)),
            ("expanded", getattr(self, 'btn_norm_mode_expanded', None)),
        ]
        for m_name, btn in norm_btns:
            if btn:
                is_active = (self.view_mode == m_name)
                btn.setStyleSheet(build_mode_pill_style(
                    is_active=is_active,
                    accent_hex=norm_accent,
                    btn_gradient_effect=norm_grad,
                    gradient_colors=norm_colors,
                    border_radius=13,
                    font_size=11,
                    padding="0 4px"
                ))

        if hasattr(self, 'btn_norm_settings') and self.btn_norm_settings:
            self.btn_norm_settings.setStyleSheet(build_mode_pill_style(
                is_active=False,
                accent_hex=norm_accent,
                btn_gradient_effect=norm_grad,
                gradient_colors=norm_colors,
                border_radius=13,
                font_size=11,
                padding="0 4px"
            ))

        if hasattr(self, 'btn_close') and self.btn_close:
            self.btn_close.setStyleSheet(
                f"QPushButton {{ font-size: 13px; font-weight: bold; border-radius: 13px; border: 1px solid rgba(255, 255, 255, 0.15); background: rgba(25, 28, 44, 0.75); color: {norm_accent}; }} "
                f"QPushButton:hover {{ color: #ffffff; background-color: {norm_accent}; border: 1px solid {norm_accent}; }}"
            )

        comp_p = self.config.get_personalization("compact")
        comp_accent = (comp_p.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        comp_grad = bool(comp_p.get("btn_gradient_effect", True))
        comp_colors = self._get_button_gradient_colors("compact")

        # 2. Modo Compacto Barra (26px height, rounded 13px)
        comp_btns = [
            ("normal", getattr(self, 'btn_comp_mode_small', None)),
            ("compact", getattr(self, 'btn_comp_mode_compact', None)),
            ("expanded", getattr(self, 'btn_comp_mode_expanded', None)),
        ]
        for m_name, btn in comp_btns:
            if btn:
                is_active = (self.view_mode == m_name)
                btn.setStyleSheet(build_mode_pill_style(
                    is_active=is_active,
                    accent_hex=comp_accent,
                    btn_gradient_effect=comp_grad,
                    gradient_colors=comp_colors,
                    border_radius=13,
                    font_size=10,
                    padding="2px 8px"
                ))

        if hasattr(self, 'btn_comp_settings') and self.btn_comp_settings:
            self.btn_comp_settings.setStyleSheet(build_mode_pill_style(
                is_active=False,
                accent_hex=comp_accent,
                btn_gradient_effect=comp_grad,
                gradient_colors=comp_colors,
                border_radius=13,
                font_size=11,
                padding="0 4px"
            ))

        if hasattr(self, 'btn_comp_close') and self.btn_comp_close:
            self.btn_comp_close.setStyleSheet(
                f"QPushButton {{ font-size: 13px; font-weight: bold; border-radius: 13px; border: 1px solid rgba(255, 255, 255, 0.15); background: rgba(25, 28, 44, 0.75); color: {comp_accent}; }} "
                f"QPushButton:hover {{ color: #ffffff; background-color: {comp_accent}; border: 1px solid {comp_accent}; }}"
            )

        # 3. Modo Expandido Top Bar
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_active_view_mode(self.view_mode)

    def set_view_mode(self, mode: str) -> None:
        if mode not in ("normal", "compact", "expanded"):
            mode = "normal"

        if getattr(self, '_handling_mode_change', False):
            self._pending_view_mode = mode
            return

        target_index = 2 if mode == "expanded" else (1 if mode == "compact" else 0)
        current_index = self.stacked.currentIndex() if hasattr(self, 'stacked') else -1
        is_synced = (self.view_mode == mode and current_index == target_index)
        if mode == "expanded" and not self.isMaximized() and not self.isFullScreen():
            is_synced = False

        if is_synced and not getattr(self, '_pending_view_mode', None):
            return

        self._pending_view_mode = None
        self._handling_mode_change = True
        self._is_programmatic_move = True
        try:
            with self.config.batch():
                # Si venimos de un modo flotante y fue movido por el usuario, guardar en su propio prefijo
                if self.view_mode in ("normal", "compact") and not self.isMaximized() and not self.isFullScreen():
                    curr_x, curr_y = self.x(), self.y()
                    if curr_x > 0 or curr_y > 0:
                        prev_prefix = "compact" if self.view_mode == "compact" else "normal"
                        if self.config.get(f"{prev_prefix}_user_moved", False):
                            self.config.set(f"{prev_prefix}_pos_x", curr_x)
                            self.config.set(f"{prev_prefix}_pos_y", curr_y)

                self.view_mode = mode
                self.config.set("view_mode", mode)
                self.apply_mode_personalization(mode)
                self.apply_mode()
        finally:
            self._handling_mode_change = False
            QTimer.singleShot(200, self._clear_programmatic_move)
            pending = getattr(self, '_pending_view_mode', None)
            if pending and pending != self.view_mode:
                self._pending_view_mode = None
                QTimer.singleShot(25, lambda m=pending: self.set_view_mode(m))
            else:
                self._pending_view_mode = None

    def cycle_view_mode(self):
        modes = ["normal", "compact", "expanded"]
        curr_idx = modes.index(self.view_mode) if self.view_mode in modes else 0
        next_mode = modes[(curr_idx + 1) % len(modes)]
        self.set_view_mode(next_mode)

    def toggle_compact_mode(self):
        self.set_view_mode("normal" if self.view_mode == "compact" else "compact")

    def toggle_expanded_mode(self):
        self.set_view_mode("normal" if self.view_mode == "expanded" else "expanded")

    def toggle_normal_mode(self):
        self.set_view_mode("normal")

    def _on_expanded_play_track(self, index: int) -> None:
        if hasattr(self.mpris, "play_index"):
            self.mpris.play_index(index)

    def open_remote_connect_dialog(self) -> None:
        """Abre el diálogo estilo Spotify Connect para vincular el teléfono por QR, PIN o Wi-Fi."""
        from ui.remote_connect_dialog import RemoteConnectDialog
        srv = getattr(self, "remote_server", None)
        if srv is None:
            try:
                from remote_server import RemoteConnectServer
                srv = RemoteConnectServer(audio_engine=self.mpris, config=self.config, window=self)
                self.remote_server = srv
                srv.start()
            except Exception as e:
                print(f"[FloatingMusicPlayer] No se pudo iniciar RemoteConnectServer: {e}")
                return
        dlg = RemoteConnectDialog(
            remote_server=srv,
            accent_color=self.accent_color,
            font_family=getattr(self, "font_family", "Sans Serif"),
            parent=self,
        )
        dlg.exec()

    def open_add_link_dialog(self) -> None:
        """Abre el diálogo para agregar/reproducir música desde YouTube o Spotify (Online / Offline)."""
        from ui.add_link_dialog import AddLinkDialog
        download_dir = self.config.get("music_folder", "")
        if not download_dir or not os.path.exists(download_dir):
            if hasattr(self.mpris, "playlist") and self.mpris.playlist:
                first_local = next((t.get("file_path", "") for t in self.mpris.playlist if not t.get("is_online_stream") and os.path.exists(t.get("file_path", ""))), "")
                if first_local:
                    download_dir = os.path.dirname(first_local)
        if not download_dir or not os.path.exists(download_dir):
            download_dir = os.path.expanduser("~/Música") if os.path.exists(os.path.expanduser("~/Música")) else os.path.expanduser("~/Music")

        dlg = AddLinkDialog(
            download_dir=download_dir,
            accent_color=self.accent_color,
            font_family=getattr(self, 'font_family', 'Sans Serif'),
            parent=self
        )
        dlg.track_resolved.connect(self._on_link_track_resolved)
        dlg.exec()

    def _on_link_track_resolved(self, track_meta: dict, play_now: bool = True) -> None:
        """Maneja la pista agregada desde un enlace de YouTube o Spotify."""
        if not track_meta or not self.mpris:
            return
        if hasattr(self.mpris, 'add_track'):
            self.mpris.add_track(track_meta, play_now=play_now)
        elif hasattr(self.mpris, 'playlist'):
            self.mpris.playlist.append(track_meta)
            if hasattr(self.mpris, 'playlist_updated'):
                self.mpris.playlist_updated.emit(self.mpris.playlist)
            if play_now and hasattr(self.mpris, 'play_index'):
                self.mpris.play_index(len(self.mpris.playlist) - 1)

        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_playlist_ui(self.mpris.playlist, self.mpris.current_index)
            if hasattr(self.expanded_page, 'music_home_view') and self.expanded_page.music_home_view:
                self.expanded_page.music_home_view.refresh_all()

    def open_personalization_dialog(self, mode: str | None = None) -> None:
        target_mode = mode if mode in ("normal", "small", "compact", "expanded") else self.view_mode
        target_mode = "normal" if target_mode == "small" else target_mode
        from ui.personalization_dialog import PersonalizationDialog
        mode_cfg = self.config.get_personalization(target_mode)
        dlg = PersonalizationDialog(current_config=mode_cfg, mode=target_mode, parent=self)
        dlg.settings_saved.connect(self._on_personalization_saved)
        dlg.exec()

    def _on_personalization_saved(self, new_cfg: dict, mode: str = "normal") -> None:
        target_mode = "normal" if mode in ("normal", "small", None) else mode
        self.config.set_personalization_dict(target_mode, new_cfg)

        self.apply_mode_personalization(self.view_mode, save_theme_to_img=True)
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_config_settings(self.config.get_personalization("expanded"))
        self.config.save(force=True)

    def apply_mode_personalization(self, mode: str, save_theme_to_img: bool = False) -> None:
        """Aplica de forma instantánea y síncrona la personalización visual exclusiva del modo especificado."""
        target_mode = "normal" if mode in ("normal", "small", None) else mode
        p_cfg = self.config.get_personalization(target_mode)

        self.accent_color = p_cfg.get("accent_color", "#ff1744")
        self.background_type = p_cfg.get("background_type", "gradient")
        self.theme_mode = p_cfg.get("theme_mode", "gradient_auto")
        self.button_color_source = p_cfg.get("button_color_source", "wallpaper" if self.background_type == "image" else "gradient")
        self.btn_gradient_effect = p_cfg.get("btn_gradient_effect", True)
        self.manual_gradient_colors = list(p_cfg.get("manual_gradient_colors", ["#ff1744", "#7b1fa2", "#0c0c10"]))
        self.auto_gradient_colors = list(p_cfg.get("auto_gradient_colors", ["#2b0b10", "#180718", "#08060c"]))
        self.wallpaper_gradient_colors = list(p_cfg.get("wallpaper_gradient_colors", ["#ff1744", "#7b1fa2"]))
        self.custom_btn_gradient_colors = list(p_cfg.get("custom_btn_gradient_colors", ["#ff1744", "#00e5ff", "#e040fb"]))
        self.auto_extract_wallpaper_color = p_cfg.get("auto_extract_wallpaper_color", True)
        self.inner_art_mode = p_cfg.get("inner_art_mode", "auto")
        self.custom_inner_image = p_cfg.get("custom_inner_image", "")
        self.cover_shape = p_cfg.get("cover_shape", "rounded")
        self.brand_name = p_cfg.get("brand_name", "RED WORLD")
        self.stays_on_top = p_cfg.get("stays_on_top", False)
        self.font_family = p_cfg.get("font_family", "Sans Serif")
        self.custom_font_path = p_cfg.get("custom_font_path", "")

        if self.custom_font_path:
            from ui.font_manager import load_custom_font
            fam = load_custom_font(self.custom_font_path)
            if fam:
                self.font_family = fam

        if getattr(self, '_current_applied_font', None) != self.font_family:
            from ui.font_manager import apply_font_family_to_tree
            apply_font_family_to_tree(self, self.font_family)
            if hasattr(self, 'container') and self.container:
                apply_font_family_to_tree(self.container, self.font_family)
            if hasattr(self, 'expanded_page') and self.expanded_page:
                self.expanded_page.update_font_family(self.font_family)
                apply_font_family_to_tree(self.expanded_page, self.font_family)
            self._current_applied_font = self.font_family

        if hasattr(self, 'container') and self.container:
            self.container.background_type = self.background_type
            self.container.theme_mode = self.theme_mode
            self.container.aspect_mode = p_cfg.get("bg_aspect_mode", "stretch")
            self.container.accent_color = self.accent_color
            self.container.interval_sec = p_cfg.get("bg_slideshow_interval_sec", 15)

            raw_img = p_cfg.get("background_image", "")
            img_path = clean_art_path(raw_img)
            raw_folder = p_cfg.get("bg_folder", "")
            folder_path = clean_art_path(raw_folder)

            self.container.blockSignals(True)
            if self.background_type == "image":
                self.container.background_type = "image"
                slideshow_on = p_cfg.get("bg_slideshow_enabled", True)
                if is_video_file(img_path):
                    self.container.is_wallpaper_video = True
                    self.container.set_video_background(img_path)
                    self.container.set_slideshow_enabled(False)
                elif folder_path and os.path.exists(folder_path) and slideshow_on:
                    self.container.set_folder_path(folder_path, active_image_path=img_path)
                    self.container.set_slideshow_enabled(True)
                elif img_path and os.path.exists(img_path):
                    self.container.set_custom_image(img_path)
                    self.container.set_slideshow_enabled(False)
                elif folder_path and os.path.exists(folder_path):
                    self.container.set_folder_path(folder_path, active_image_path=img_path)
                    self.container.set_slideshow_enabled(False)
                else:
                    self.container.stop_video()
            else:
                self.container.is_wallpaper_video = False
                self.container.stop_video()
                self.container.set_slideshow_enabled(False)
                self.container.background_type = "gradient"
                colors = self._get_button_gradient_colors(target_mode)
                self.container.set_gradient_colors(colors, theme_mode=self.theme_mode)
            self.container.blockSignals(False)

        # Configurar widgets de carátula de forma estrictamente independiente
        # 1. Modo Pequeño (Normal) -> self.ekg_bg
        p_norm = self.config.get_personalization("normal")
        norm_inner = clean_art_path(p_norm.get("custom_inner_image", ""))
        norm_art_mode = p_norm.get("inner_art_mode", "auto")
        if hasattr(self, 'ekg_bg') and self.ekg_bg:
            self.ekg_bg.set_art_mode(norm_art_mode)
            self.ekg_bg.set_cover_shape(p_norm.get("cover_shape", "rounded"))
            if norm_art_mode == "custom_always" and norm_inner and os.path.exists(norm_inner):
                self.ekg_bg.set_custom_bg_image(norm_inner)
            elif norm_art_mode == "auto":
                self.ekg_bg.custom_bg_path = ""
                self.ekg_bg.headphone_pixmap = None
            if target_mode != "normal" and hasattr(self.ekg_bg, 'stop_video') and is_video_file(norm_inner):
                self.ekg_bg.stop_video()

        # 2. Modo Compacto -> self.compact_art_widget
        p_comp = self.config.get_personalization("compact")
        comp_inner = clean_art_path(p_comp.get("custom_inner_image", ""))
        comp_art_mode = p_comp.get("inner_art_mode", "auto")
        if hasattr(self, 'compact_art_widget') and self.compact_art_widget:
            self.compact_art_widget.always_play = (comp_art_mode == "custom_always")
            if comp_art_mode == "custom_always" and comp_inner and os.path.exists(comp_inner):
                pix = get_cached_pixmap(comp_inner, 220, 220)
                self.compact_art_widget.set_pixmap(pix, art_path=comp_inner)
            if target_mode != "compact" and hasattr(self.compact_art_widget, 'stop_video'):
                self.compact_art_widget.stop_video()

        # 3. Modo Expandido -> self.expanded_page
        p_exp = self.config.get_personalization("expanded")
        exp_inner = clean_art_path(p_exp.get("custom_inner_image", ""))
        exp_art_mode = p_exp.get("inner_art_mode", "auto")
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_config_settings(p_exp)
            if hasattr(self.expanded_page, 'artwork_ekg_widget') and self.expanded_page.artwork_ekg_widget:
                self.expanded_page.artwork_ekg_widget.always_play = (exp_art_mode == "custom_always")
                if exp_art_mode == "custom_always" and exp_inner and os.path.exists(exp_inner):
                    pix = get_cached_pixmap(exp_inner, 1200, 760)
                    self.expanded_page.artwork_ekg_widget.set_album_art(pix, art_path=exp_inner)
                if target_mode != "expanded" and hasattr(self.expanded_page.artwork_ekg_widget, 'stop_video'):
                    self.expanded_page.artwork_ekg_widget.stop_video()

        if hasattr(self, 'badge_label') and self.badge_label:
            self.badge_label.setText(f"🎧 {self.brand_name.upper()}")

        self._apply_button_style()

        if save_theme_to_img:
            curr_bg = getattr(self.container, 'bg_path', '') or p_cfg.get("background_image", "")
            if curr_bg and p_cfg.get("background_type", "gradient") == "image":
                self.config.set_theme_color_for_image(curr_bg, self.accent_color, mode=target_mode)

        self._last_applied_art_key = None
        self.load_album_art(getattr(self, 'current_art_url', '') or '')
        if hasattr(self, 'container') and self.container:
            self.container.update()
        self.update()

    def open_gradient_theme_dialog(self) -> None:
        self.open_personalization_dialog()

    def _on_theme_dialog_changed(self, mode: str, manual_colors: list, solid_accent: str) -> None:
        self.theme_mode = mode
        self.manual_gradient_colors = manual_colors
        self.accent_color = solid_accent

        self.config.set_personalization(self.view_mode, "theme_mode", mode)
        self.config.set_personalization(self.view_mode, "manual_gradient_colors", manual_colors)
        self.config.set_personalization(self.view_mode, "accent_color", solid_accent)

        self._update_gradient_theme()

    def _update_gradient_theme(self) -> None:
        colors = self._get_current_gradient_colors()
        self.container.set_gradient_colors(colors, theme_mode=self.theme_mode)
        self._set_theme_color(self.accent_color, save_to_img=False)

    def _toggle_art_mode(self) -> None:
        p_cfg = self.config.get_personalization(self.view_mode)
        current = p_cfg.get("inner_art_mode", "auto")
        new_mode = "custom_always" if current == "auto" else "auto"
        self.config.set_personalization(self.view_mode, "inner_art_mode", new_mode)
        self.inner_art_mode = new_mode
        if hasattr(self, 'ekg_bg') and self.ekg_bg:
            self.ekg_bg.set_art_mode(new_mode)
        if hasattr(self, 'compact_art_widget') and self.compact_art_widget:
            self.compact_art_widget.always_play = (new_mode == "custom_always")
        if hasattr(self, 'expanded_page') and self.expanded_page and hasattr(self.expanded_page, 'artwork_ekg_widget') and self.expanded_page.artwork_ekg_widget:
            self.expanded_page.artwork_ekg_widget.always_play = (new_mode == "custom_always")
        self.load_album_art(getattr(self, 'current_art_url', None))

    def set_window_flags(self):
        flags = Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.CustomizeWindowHint
        if self.stays_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        if self.windowFlags() != flags:
            was_visible = self.isVisible()
            self.setWindowFlags(flags)
            brand = str(self.brand_name)
            self.setWindowTitle(brand if brand and brand != "RED WORLD" else "Custom Music Player")
            if was_visible:
                self.show()

    def changeEvent(self, event):
        if event and event.type() == event.Type.WindowStateChange:
            if not getattr(self, '_handling_mode_change', False) and self.view_mode != "expanded":
                if self.isMaximized() or self.isFullScreen():
                    QTimer.singleShot(0, self._restore_floating_mode)
                else:
                    self._apply_floating_geometry()
            if self.isMinimized():
                # Pausar todos los reproductores de video mientras la ventana esté minimizada para ahorrar CPU y RAM
                if hasattr(self, 'ekg_bg') and self.ekg_bg and hasattr(self.ekg_bg, '_video_player') and self.ekg_bg._video_player:
                    self.ekg_bg._video_player.pause()
                if hasattr(self, 'compact_art_widget') and self.compact_art_widget and hasattr(self.compact_art_widget, '_video_player') and self.compact_art_widget._video_player:
                    self.compact_art_widget._video_player.pause()
                if hasattr(self, 'expanded_page') and self.expanded_page and hasattr(self.expanded_page, 'artwork_ekg_widget') and self.expanded_page.artwork_ekg_widget:
                    if hasattr(self.expanded_page.artwork_ekg_widget, '_video_player') and self.expanded_page.artwork_ekg_widget._video_player:
                        self.expanded_page.artwork_ekg_widget._video_player.pause()
                if hasattr(self, 'container') and self.container and hasattr(self.container, 'video_player') and self.container.video_player:
                    self.container.video_player.pause()
            else:
                # Reanudar video de fondo si aplica
                if hasattr(self, 'container') and self.container and hasattr(self.container, 'video_player') and self.container.video_player:
                    if getattr(self.container, 'is_video_active', False):
                        self.container.video_player.play()
                # Reanudar sólo el reproductor de video del modo activo
                if self.view_mode == "normal":
                    if hasattr(self, 'ekg_bg') and self.ekg_bg and hasattr(self.ekg_bg, '_video_player') and self.ekg_bg._video_player:
                        if getattr(self.ekg_bg, 'is_playing', False) or (getattr(self.ekg_bg, 'art_mode', '') == 'custom_always'):
                            self.ekg_bg._video_player.play()
                elif self.view_mode == "compact":
                    if hasattr(self, 'compact_art_widget') and self.compact_art_widget and hasattr(self.compact_art_widget, '_video_player') and self.compact_art_widget._video_player:
                        if getattr(self.compact_art_widget, 'is_playing', False) or getattr(self.compact_art_widget, 'always_play', False):
                            self.compact_art_widget._video_player.play()
                elif self.view_mode == "expanded":
                    if hasattr(self, 'expanded_page') and self.expanded_page and hasattr(self.expanded_page, 'artwork_ekg_widget') and self.expanded_page.artwork_ekg_widget:
                        if hasattr(self.expanded_page.artwork_ekg_widget, '_video_player') and self.expanded_page.artwork_ekg_widget._video_player:
                            if self.expanded_page.artwork_ekg_widget.is_playing or getattr(self.expanded_page.artwork_ekg_widget, 'always_play', False):
                                self.expanded_page.artwork_ekg_widget._video_player.play()
        super().changeEvent(event)

    def _restore_floating_mode(self) -> None:
        if getattr(self, '_handling_mode_change', False) or self.view_mode == "expanded":
            return
        if self.isMaximized() or self.isFullScreen():
            self.showNormal()
        self._apply_floating_geometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w, h = self.width(), self.height()
        if not self.isMaximized() and not self.isFullScreen():
            if self.view_mode == "compact":
                if (w, h) != (COMPACT_WIDTH, COMPACT_HEIGHT):
                    self._apply_floating_geometry()
                self.config.set("compact_width", w)
                self.config.set("compact_height", h)
            elif self.view_mode == "expanded":
                self.config.set("expanded_width", w)
                self.config.set("expanded_height", h)
            else: # Modo Pequeño (normal)
                if (w, h) != (NORMAL_WIDTH, NORMAL_HEIGHT):
                    self._apply_floating_geometry()
                self.config.set("normal_width", w)
                self.config.set("normal_height", h)
                self.config.set("width", w)
                self.config.set("height", h)

    def connect_signals(self) -> None:
        self.mpris.metadata_changed.connect(self.update_metadata)
        self.mpris.playback_status_changed.connect(self.update_status)
        self.mpris.position_changed.connect(self.update_position)
        if hasattr(self.mpris, "position_ms_changed") and hasattr(self, 'expanded_page') and self.expanded_page:
            self.mpris.position_ms_changed.connect(self.expanded_page.update_position_ms)
        self.mpris.loop_status_changed.connect(self.update_loop_ui)
        self.mpris.shuffle_status_changed.connect(self.update_shuffle_ui)
        self.mpris.player_available.connect(self.on_player_available)
        self.mpris.volume_changed.connect(self.update_volume_ui)
        self.container.image_changed.connect(self._on_bg_image_changed)

        if hasattr(self.mpris, "playlist_updated"):
            self.mpris.playlist_updated.connect(self.on_playlist_updated)

    @pyqtSlot(list)
    def on_playlist_updated(self, playlist: list) -> None:
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_playlist_ui(playlist, getattr(self.mpris, 'current_index', 0))

    def setup_shortcuts(self) -> None:
        """Configura atajos de teclado completos soportando tanto teclas Fn/Multimedia como F5-F8."""
        def _reg(key_seq, callback):
            sc = QShortcut(key_seq, self)
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
            sc.activated.connect(callback)
            return sc

        # 1. Visibilidad y Modos de Ventana
        _reg(QKeySequence("Ctrl+H"), self.toggle_visibility)
        _reg(QKeySequence("F12"), self.toggle_visibility)
        _reg(QKeySequence("Esc"), self.hide)
        _reg(QKeySequence("Ctrl+C"), self.cycle_view_mode)
        _reg(QKeySequence("F11"), self.cycle_view_mode)

        # 2. Controles de Reproducción (Play / Pause / Stop)
        for key in (
            QKeySequence("F7"),
            QKeySequence("Media Play"),
            QKeySequence("Media Pause"),
            QKeySequence("Media Toggle Play Pause"),
            QKeySequence(Qt.Key.Key_MediaPlay),
            QKeySequence(Qt.Key.Key_MediaPause),
            QKeySequence(Qt.Key.Key_MediaTogglePlayPause),
        ):
            _reg(key, self.mpris.play_pause)

        for key in (
            QKeySequence("F8"),
            QKeySequence("Media Next"),
            QKeySequence(Qt.Key.Key_MediaNext),
        ):
            _reg(key, self.mpris.next)

        for key in (
            QKeySequence("F6"),
            QKeySequence("Media Previous"),
            QKeySequence(Qt.Key.Key_MediaPrevious),
        ):
            _reg(key, self.mpris.previous)

        for key in (
            QKeySequence("F5"),
            QKeySequence("Media Stop"),
            QKeySequence(Qt.Key.Key_MediaStop),
        ):
            _reg(key, self.mpris.stop)

        for key in (
            QKeySequence("Volume Up"),
            QKeySequence(Qt.Key.Key_VolumeUp),
        ):
            _reg(key, lambda: self._adjust_volume(0.05))

        for key in (
            QKeySequence("F10"),
            QKeySequence("Volume Down"),
            QKeySequence(Qt.Key.Key_VolumeDown),
        ):
            _reg(key, lambda: self._adjust_volume(-0.05))

        for key in (
            QKeySequence("F9"),
            QKeySequence("Volume Mute"),
            QKeySequence(Qt.Key.Key_VolumeMute),
        ):
            _reg(key, self._toggle_mute)

        # 3. Control local con la barra espaciadora
        _reg(QKeySequence("Space"), self.mpris.play_pause)

        # 4. Atajos con modificador Ctrl
        _reg(QKeySequence("Ctrl+Right"), lambda: self._seek_relative(5))
        _reg(QKeySequence("Ctrl+Left"), lambda: self._seek_relative(-5))
        _reg(QKeySequence("Ctrl+F"), self.toggle_favorite)
        _reg(QKeySequence("Ctrl+B"), self.container.next_background)
        _reg(QKeySequence("Ctrl+T"), self.toggle_always_on_top)
        _reg(QKeySequence("Ctrl+O"), self._choose_music_folder)

    def _seek_relative(self, offset_sec: int) -> None:
        """Avanza o retrocede de forma relativa en la pista actual."""
        if hasattr(self.mpris, 'seek_relative'):
            self.mpris.seek_relative(offset_sec)
        elif hasattr(self.mpris, 'player'):
            current_ms = self.mpris.player.position()
            target_ms = max(0, min(self.mpris.player.duration(), current_ms + offset_sec * 1000))
            self.mpris.player.setPosition(target_ms)

    def _restart_track(self) -> None:
        """Reinicia la reproducción de la canción actual desde el inicio."""
        if hasattr(self.mpris, 'set_position'):
            self.mpris.set_position(0)
        elif hasattr(self.mpris, 'player'):
            self.mpris.player.setPosition(0)

    def keyPressEvent(self, event: Any) -> None:
        """Captura pulsaciones de tecla directas sobre el widget principal."""
        if not self._handle_key_action(event):
            super().keyPressEvent(event)

    def eventFilter(self, watched: Any, event: Any) -> bool:
        """Filtro de eventos a nivel de aplicación para capturar teclas multimedia y atajos."""
        if event and event.type() == QEvent.Type.KeyPress:
            if self._handle_key_action(event):
                return True
        return super().eventFilter(watched, event)

    def _handle_key_action(self, event: Any) -> bool:
        """Procesa teclas multimedia de hardware (Fn+F5..F8 / F5-F8) y combinaciones Ctrl seguras."""
        if not event:
            return False

        key = event.key()
        modifiers = event.modifiers()
        focused = QApplication.focusWidget()
        is_text = isinstance(focused, (QLineEdit, QTextEdit, QPlainTextEdit))

        # 1. Teclas Multimedia de Hardware & F5-F8 (Fn+F5..F8)
        if key in (
            Qt.Key.Key_MediaPlay, Qt.Key.Key_MediaPause, Qt.Key.Key_MediaTogglePlayPause,
            getattr(Qt.Key, 'Key_AudioPlay', -1), getattr(Qt.Key, 'Key_AudioPause', -1),
            Qt.Key.Key_F7
        ):
            self.mpris.play_pause()
            return True
        elif key in (
            Qt.Key.Key_MediaNext, getattr(Qt.Key, 'Key_AudioNext', -1), getattr(Qt.Key, 'Key_AudioForward', -1),
            Qt.Key.Key_F8
        ):
            self.mpris.next()
            return True
        elif key in (
            Qt.Key.Key_MediaPrevious, getattr(Qt.Key, 'Key_AudioPrev', -1),
            getattr(Qt.Key, 'Key_AudioRewind', -1), getattr(Qt.Key, 'Key_MediaLast', -1),
            Qt.Key.Key_F6
        ):
            self.mpris.previous()
            return True
        elif key in (
            Qt.Key.Key_MediaStop, getattr(Qt.Key, 'Key_AudioStop', -1),
            Qt.Key.Key_F5
        ):
            self.mpris.stop()
            return True
        elif key in (
            Qt.Key.Key_VolumeUp, getattr(Qt.Key, 'Key_AudioRaiseVolume', -1), getattr(Qt.Key, 'Key_MicVolumeUp', -1)
        ):
            self._adjust_volume(0.05)
            return True
        elif key in (
            Qt.Key.Key_VolumeDown, getattr(Qt.Key, 'Key_AudioLowerVolume', -1), getattr(Qt.Key, 'Key_MicVolumeDown', -1),
            Qt.Key.Key_F10
        ):
            self._adjust_volume(-0.05)
            return True
        elif key in (
            Qt.Key.Key_VolumeMute, getattr(Qt.Key, 'Key_AudioMute', -1),
            Qt.Key.Key_F9
        ):
            self._toggle_mute()
            return True
        elif key == getattr(Qt.Key, 'Key_AudioRepeat', -1):
            if hasattr(self.mpris, 'cycle_loop_status'):
                self.mpris.cycle_loop_status()
            return True
        elif key == getattr(Qt.Key, 'Key_AudioRandomPlay', -1):
            if hasattr(self.mpris, 'toggle_shuffle'):
                self.mpris.toggle_shuffle()
            return True
        elif key == getattr(Qt.Key, 'Key_LaunchMedia', -1):
            self.show()
            self.raise_()
            self.activateWindow()
            return True
        elif key == Qt.Key.Key_F11:
            self.cycle_view_mode()
            return True
        elif key == Qt.Key.Key_F12:
            self.toggle_visibility()
            return True

        # 2. Atajos con modificador Ctrl (No interfieren con juegos ni con escritura normal)
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            if key == Qt.Key.Key_F:
                self.toggle_favorite()
                return True
            elif key == Qt.Key.Key_B:
                self.container.next_background()
                return True
            elif key == Qt.Key.Key_T:
                self.toggle_always_on_top()
                return True
            elif key == Qt.Key.Key_O:
                self._choose_music_folder()
                return True
            elif key in (Qt.Key.Key_L, Qt.Key.Key_U):
                self.open_add_link_dialog()
                return True
            elif key == Qt.Key.Key_H:
                self.toggle_visibility()
                return True
            elif key == Qt.Key.Key_Right:
                self._seek_relative(5)
                return True
            elif key == Qt.Key.Key_Left:
                self._seek_relative(-5)
                return True
            elif key == Qt.Key.Key_C and not (is_text and getattr(focused, 'hasSelectedText', lambda: False)()):
                self.cycle_view_mode()
                return True

        # 3. Teclas locales cuando la ventana del reproductor está enfocada (y no en campo de texto)
        if not is_text and self.isActiveWindow():
            if key == Qt.Key.Key_Space:
                self.mpris.play_pause()
                return True
            elif key == Qt.Key.Key_Escape:
                if self.view_mode != "expanded":
                    self.hide()
                return True

        return False

    def setup_tray_icon(self) -> None:
        """Inicializa el icono de la bandeja del sistema (System Tray Icon) para ocultar/mostrar la ventana."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        self.tray_icon = QSystemTrayIcon(self)

        # Dibujar icono personalizado 32x32 pastel rosa
        pix = QPixmap(32, 32)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor("#ff55a5"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(2, 2, 28, 28)
        p.setPen(QColor("#ffffff"))
        p.setFont(QFont("DejaVu Sans", 14, QFont.Weight.Bold))
        p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "♫")
        p.end()

        self.tray_icon.setIcon(QIcon(pix))
        self.tray_icon.setToolTip("Custom Floating Music Player")

        # Menú contextual de la bandeja
        tray_menu = QMenu()
        tray_menu.setStyleSheet(MAIN_STYLE)

        show_hide_act = QAction("👁️ Mostrar / Ocultar (Ctrl+H)", self)
        show_hide_act.triggered.connect(self.toggle_visibility)
        tray_menu.addAction(show_hide_act)

        tray_menu.addSeparator()

        play_act = QAction("⏯️ Reproducir / Pausar (Espacio)", self)
        play_act.triggered.connect(self.mpris.play_pause)
        tray_menu.addAction(play_act)

        next_act = QAction("⏭️ Pista Siguiente (Flecha Derecha)", self)
        next_act.triggered.connect(self.mpris.next)
        tray_menu.addAction(next_act)

        prev_act = QAction("⏮️ Pista Anterior (Flecha Izquierda)", self)
        prev_act.triggered.connect(self.mpris.previous)
        tray_menu.addAction(prev_act)

        tray_menu.addSeparator()

        quit_act = QAction("❌ Salir", self)
        quit_act.triggered.connect(QApplication.instance().quit)
        tray_menu.addAction(quit_act)

        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._on_tray_icon_activated)
        self.tray_icon.show()

    def _on_tray_icon_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.toggle_visibility()

    def toggle_visibility(self) -> None:
        """Alterna la visibilidad de la ventana flotante."""
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()

    def _adjust_volume(self, delta: float) -> None:
        """Ajusta progresivamente el volumen (+5% / -5%)."""
        try:
            if hasattr(self.mpris, 'audio_output') and self.mpris.audio_output:
                current_vol = float(self.mpris.audio_output.volume())
            elif hasattr(self, 'slider_volume') and self.slider_volume:
                current_vol = self.slider_volume.value() / 100.0
            else:
                current_vol = 1.0
        except Exception:
            current_vol = 1.0
        new_vol = max(0.0, min(1.0, current_vol + delta))
        self.mpris.set_volume(new_vol)

    def _toggle_mute(self) -> None:
        if self.slider_volume.value() > 0:
            self._last_vol = self.slider_volume.value()
            self.slider_volume.setValue(0)
            if hasattr(self, 'compact_slider_volume') and self.compact_slider_volume:
                self.compact_slider_volume.blockSignals(True)
                self.compact_slider_volume.setValue(0)
                self.compact_slider_volume.blockSignals(False)
            icon_name = get_volume_icon_name(0.0, is_muted=True)
            if hasattr(self, 'btn_mute') and self.btn_mute:
                set_button_icon(self.btn_mute, icon_name, "rgba(255, 255, 255, 0.70)", 16)
            if hasattr(self, 'btn_comp_volume') and self.btn_comp_volume:
                set_button_icon(self.btn_comp_volume, icon_name, "rgba(255, 255, 255, 0.70)", 16)
            self.mpris.set_volume(0.0)
        else:
            last = getattr(self, '_last_vol', 100)
            self.slider_volume.setValue(last)
            if hasattr(self, 'compact_slider_volume') and self.compact_slider_volume:
                self.compact_slider_volume.blockSignals(True)
                self.compact_slider_volume.setValue(last)
                self.compact_slider_volume.blockSignals(False)
            icon_name = get_volume_icon_name(last / 100.0, is_muted=False)
            if hasattr(self, 'btn_mute') and self.btn_mute:
                set_button_icon(self.btn_mute, icon_name, "rgba(255, 255, 255, 0.70)", 16)
            if hasattr(self, 'btn_comp_volume') and self.btn_comp_volume:
                set_button_icon(self.btn_comp_volume, icon_name, "rgba(255, 255, 255, 0.70)", 16)
            self.mpris.set_volume(last / 100.0)

    @pyqtSlot(float)
    def update_volume_ui(self, volume: float) -> None:
        """Sincroniza los sliders de volumen cuando cambia el volumen en DBus/MPRIS."""
        val = int(max(0.0, min(1.0, volume)) * 100)
        self.slider_volume.blockSignals(True)
        self.slider_volume.setValue(val)
        self.slider_volume.blockSignals(False)
        if hasattr(self, 'compact_slider_volume') and self.compact_slider_volume:
            self.compact_slider_volume.blockSignals(True)
            self.compact_slider_volume.setValue(val)
            self.compact_slider_volume.blockSignals(False)
        icon_name = get_volume_icon_name(val / 100.0, is_muted=(val == 0))
        if hasattr(self, 'btn_mute') and self.btn_mute:
            set_button_icon(self.btn_mute, icon_name, "rgba(255, 255, 255, 0.70)", 16)
        if hasattr(self, 'btn_comp_volume') and self.btn_comp_volume:
            set_button_icon(self.btn_comp_volume, icon_name, "rgba(255, 255, 255, 0.70)", 16)
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_volume(volume)

    def _on_volume_slider_changed(self, val: int) -> None:
        """Envia el nuevo volumen al reproductor MPRIS."""
        vol = val / 100.0
        icon_name = get_volume_icon_name(vol, is_muted=(val == 0))
        if hasattr(self, 'btn_mute') and self.btn_mute:
            set_button_icon(self.btn_mute, icon_name, "rgba(255, 255, 255, 0.70)", 16)
        if hasattr(self, 'btn_comp_volume') and self.btn_comp_volume:
            set_button_icon(self.btn_comp_volume, icon_name, "rgba(255, 255, 255, 0.70)", 16)
        self.mpris.set_volume(vol)

    @pyqtSlot(dict)
    def update_metadata(self, metadata: dict):
        if not metadata:
            self.title_label.setText("Sin reproducción")
            self.artist_label.setText("---")
            self.compact_title.setText("Sin reproducción")
            self.compact_artist.setText("---")
            self.set_art_placeholder()
            self._update_like_ui(False)
            return

        title = metadata.get("title", "Sin reproducción")
        artist = metadata.get("artist", "---")
        art_url = metadata.get("art_url", "")
        self.duration_sec = metadata.get("length_sec", 0)

        self.title_label.setText(title)
        self.artist_label.setText(artist)
        self.compact_title.setText(title)
        self.compact_artist.setText(artist)

        if title and title != "Sin reproducción":
            self.config.add_recent_track(metadata)

        if hasattr(self, 'expanded_page') and self.expanded_page:
            try:
                self.expanded_page.update_metadata(metadata, getattr(self.mpris, 'current_index', 0))
            except Exception as e:
                print(f"[PlayerWidget] Error actualizando metadatos en expanded_page: {e}")

        is_fav = self.config.is_favorite(title, artist)
        self._update_like_ui(is_fav)

        track_art_key = (
            metadata.get("custom_art_url", ""),
            art_url,
            metadata.get("file_path", "") or metadata.get("path", ""),
            title,
            artist,
            self.inner_art_mode,
            self.custom_inner_image,
        )
        if track_art_key != getattr(self, '_last_applied_art_key', None):
            self._last_applied_art_key = track_art_key
            self.current_art_url = art_url
            self.load_album_art(art_url)

    @pyqtSlot(str)
    def update_status(self, status: str):
        is_playing = (status == "Playing")
        self.is_playing = is_playing
        if hasattr(self, 'equalizer') and self.equalizer:
            self.equalizer.set_playing(is_playing)
        self.ekg_bg.set_playing(is_playing)
        if hasattr(self, 'container') and self.container:
            self.container.set_video_playing(is_playing)
        if hasattr(self, 'compact_art_widget') and self.compact_art_widget:
            self.compact_art_widget.set_playing(is_playing)
        if hasattr(self, 'compact_waveform') and self.compact_waveform:
            self.compact_waveform.set_playing(is_playing)
        if hasattr(self, 'compact_ekg_bg') and self.compact_ekg_bg:
            self.compact_ekg_bg.set_playing(is_playing)
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.set_playing_status(is_playing)

        play_icon = "pause" if is_playing else "play"
        norm_colors = self._get_button_gradient_colors("normal")
        norm_contrast = get_contrasting_text_color(norm_colors[0]) if norm_colors else "#ffffff"
        set_button_icon(self.btn_play, play_icon, norm_contrast, 20)
        if hasattr(self, 'btn_compact_play') and self.btn_compact_play:
            comp_colors = self._get_button_gradient_colors("compact")
            comp_contrast = get_contrasting_text_color(comp_colors[0]) if comp_colors else "#ffffff"
            set_button_icon(self.btn_compact_play, play_icon, comp_contrast, 20)

    def _resolve_duration(self) -> int:
        if getattr(self, 'duration_sec', 0) > 0:
            return self.duration_sec
        if hasattr(self, 'expanded_page') and self.expanded_page and getattr(self.expanded_page, 'duration_sec', 0) > 0:
            self.duration_sec = self.expanded_page.duration_sec
            return self.duration_sec
        if hasattr(self, 'mpris') and self.mpris:
            if hasattr(self.mpris, 'player'):
                dur = max(0, self.mpris.player.duration() // 1000)
                if dur > 0:
                    self.duration_sec = dur
                    return dur
            if hasattr(self.mpris, 'current_metadata') and isinstance(self.mpris.current_metadata, dict):
                dur = self.mpris.current_metadata.get("length_sec", 0)
                if dur > 0:
                    self.duration_sec = dur
                    return dur
        return 0

    @pyqtSlot(int, int)
    def update_position(self, pos_sec: int, length_sec: int):
        if self.is_user_seeking:
            return
        if time.time() - getattr(self, '_last_seek_time', 0.0) < 0.4:
            return

        total_sec = length_sec if length_sec > 0 else self.duration_sec
        if total_sec > 0:
            self.duration_sec = total_sec
            val = int((pos_sec / total_sec) * 1000)
            self.progress_bar.blockSignals(True)
            self.progress_bar.setValue(val)
            self.progress_bar.blockSignals(False)
            rem_sec = max(0, total_sec - pos_sec)
            force_h = (total_sec >= 3600)

            self.time_left_label.setText(format_time_str(pos_sec, force_h))
            self.time_right_label.setText(format_rem_time_str(rem_sec, force_h))

            if hasattr(self, 'compact_progress_bar') and self.compact_progress_bar:
                self.compact_progress_bar.blockSignals(True)
                self.compact_progress_bar.setValue(val)
                self.compact_progress_bar.blockSignals(False)
            if hasattr(self, 'compact_time_left') and self.compact_time_left:
                self.compact_time_left.setText(format_time_str(pos_sec, force_h))
            if hasattr(self, 'compact_time_right') and self.compact_time_right:
                self.compact_time_right.setText(format_rem_time_str(rem_sec, force_h))
        else:
            self.progress_bar.setValue(0)
            self.time_left_label.setText("0:00")
            self.time_right_label.setText("-0:00")
            if hasattr(self, 'compact_progress_bar') and self.compact_progress_bar:
                self.compact_progress_bar.setValue(0)
            if hasattr(self, 'compact_time_left') and self.compact_time_left:
                self.compact_time_left.setText("0:00")
            if hasattr(self, 'compact_time_right') and self.compact_time_right:
                self.compact_time_right.setText("-0:00")

        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_position(pos_sec, total_sec)

    def _on_slider_pressed(self):
        self.is_user_seeking = True

    def _on_slider_moved(self, val: int) -> None:
        dur = self._resolve_duration()
        if dur > 0:
            pos_sec = max(0, min(dur, int((val / 1000.0) * dur)))
            rem_sec = max(0, dur - pos_sec)
            force_h = (dur >= 3600)
            self.time_left_label.setText(format_time_str(pos_sec, force_h))
            self.time_right_label.setText(format_rem_time_str(rem_sec, force_h))

    def _on_slider_released(self):
        self.is_user_seeking = False
        self._last_seek_time = time.time()
        val = self.progress_bar.value()
        dur = self._resolve_duration()
        if dur > 0:
            target_sec = int((val / 1000.0) * dur)
            self.mpris.set_position(target_sec)

    def _on_compact_slider_moved(self, val: int) -> None:
        dur = self._resolve_duration()
        if dur > 0:
            pos_sec = max(0, min(dur, int((val / 1000.0) * dur)))
            rem_sec = max(0, dur - pos_sec)
            force_h = (dur >= 3600)
            if hasattr(self, 'compact_time_left') and self.compact_time_left:
                self.compact_time_left.setText(format_time_str(pos_sec, force_h))
            if hasattr(self, 'compact_time_right') and self.compact_time_right:
                self.compact_time_right.setText(format_rem_time_str(rem_sec, force_h))

    def _on_compact_slider_released(self):
        self.is_user_seeking = False
        self._last_seek_time = time.time()
        if hasattr(self, 'compact_progress_bar') and self.compact_progress_bar:
            val = self.compact_progress_bar.value()
            dur = self._resolve_duration()
            if dur > 0:
                target_sec = int((val / 1000.0) * dur)
                self.mpris.set_position(target_sec)

    def _on_expanded_seek(self, val: int) -> None:
        self._last_seek_time = time.time()
        dur = self._resolve_duration()
        if dur > 0:
            target_sec = int((val / 1000.0) * dur)
            self.mpris.set_position(target_sec)

    @pyqtSlot(str)
    def update_loop_ui(self, status: str):
        norm_p = self.config.get_personalization("normal")
        comp_p = self.config.get_personalization("compact")
        norm_accent = (norm_p.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        comp_accent = (comp_p.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        norm_grad_on = bool(norm_p.get("btn_gradient_effect", True))
        comp_grad_on = bool(comp_p.get("btn_gradient_effect", True))
        norm_colors = self._get_button_gradient_colors("normal")
        comp_colors = self._get_button_gradient_colors("compact")
        norm_grad = _build_qlineargradient(norm_colors) if (norm_grad_on and norm_colors and len(norm_colors) >= 2) else ""
        comp_grad = _build_qlineargradient(comp_colors) if (comp_grad_on and comp_colors and len(comp_colors) >= 2) else ""

        norm_glass = (
            "QPushButton { background: rgba(25, 28, 44, 0.70); border: 1.5px solid rgba(255, 255, 255, 0.22); border-radius: 16px; font-size: 15px; font-weight: bold; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.22); border: 1.5px solid rgba(255, 255, 255, 0.60); } "
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.32); }"
        )
        norm_active = (
            f"QPushButton {{ background: {norm_grad if norm_grad else norm_accent}; border: 1.5px solid #ffffff; border-radius: 16px; font-size: 15px; font-weight: bold; }} "
            f"QPushButton:hover {{ background: {norm_grad if norm_grad else norm_accent}; border: 2px solid #ffffff; }} "
            f"QPushButton:pressed {{ background: {norm_grad if norm_grad else norm_accent}; opacity: 0.85; }}"
        )
        comp_glass = (
            "QPushButton { background: rgba(25, 28, 44, 0.70); border: 1.5px solid rgba(255, 255, 255, 0.22); border-radius: 17px; font-size: 15px; font-weight: bold; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.22); border: 1.5px solid rgba(255, 255, 255, 0.60); } "
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.32); }"
        )
        comp_active = (
            f"QPushButton {{ background: {comp_grad if comp_grad else comp_accent}; border: 1.5px solid #ffffff; border-radius: 17px; font-size: 15px; font-weight: bold; }} "
            f"QPushButton:hover {{ background: {comp_grad if comp_grad else comp_accent}; border: 2px solid #ffffff; }} "
            f"QPushButton:pressed {{ background: {comp_grad if comp_grad else comp_accent}; opacity: 0.85; }}"
        )

        if status in ("Track", "Playlist"):
            icon_name = "repeat_one" if status == "Track" else "repeat"
            if hasattr(self, 'btn_loop') and self.btn_loop:
                self.btn_loop.setFixedSize(32, 32)
                set_button_icon(self.btn_loop, icon_name, "#ffffff", 16)
                self.btn_loop.setStyleSheet(norm_active)
                self.btn_loop.setToolTip(f"Modo Repetición: {'Pista Actual' if status == 'Track' else 'Lista Completa'}")
            if hasattr(self, 'btn_compact_loop') and self.btn_compact_loop:
                self.btn_compact_loop.setFixedSize(34, 34)
                set_button_icon(self.btn_compact_loop, icon_name, "#ffffff", 16)
                self.btn_compact_loop.setStyleSheet(comp_active)
                self.btn_compact_loop.setToolTip(f"Modo Repetición: {'Pista Actual' if status == 'Track' else 'Lista Completa'}")
        else:
            if hasattr(self, 'btn_loop') and self.btn_loop:
                self.btn_loop.setFixedSize(32, 32)
                set_button_icon(self.btn_loop, "repeat", "#ffffff", 16)
                self.btn_loop.setStyleSheet(norm_glass)
                self.btn_loop.setToolTip("Modo Repetición: Desactivado")
            if hasattr(self, 'btn_compact_loop') and self.btn_compact_loop:
                self.btn_compact_loop.setFixedSize(34, 34)
                set_button_icon(self.btn_compact_loop, "repeat", "#ffffff", 16)
                self.btn_compact_loop.setStyleSheet(comp_glass)
                self.btn_compact_loop.setToolTip("Modo Repetición: Desactivado")
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_loop_status(status)

    @pyqtSlot(bool)
    def update_shuffle_ui(self, enabled: bool):
        norm_p = self.config.get_personalization("normal")
        comp_p = self.config.get_personalization("compact")
        norm_accent = (norm_p.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        comp_accent = (comp_p.get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        norm_grad_on = bool(norm_p.get("btn_gradient_effect", True))
        comp_grad_on = bool(comp_p.get("btn_gradient_effect", True))
        norm_colors = self._get_button_gradient_colors("normal")
        comp_colors = self._get_button_gradient_colors("compact")
        norm_grad = _build_qlineargradient(norm_colors) if (norm_grad_on and norm_colors and len(norm_colors) >= 2) else ""
        comp_grad = _build_qlineargradient(comp_colors) if (comp_grad_on and comp_colors and len(comp_colors) >= 2) else ""

        norm_glass = (
            "QPushButton { background: rgba(25, 28, 44, 0.70); border: 1.5px solid rgba(255, 255, 255, 0.22); border-radius: 16px; font-size: 15px; font-weight: bold; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.22); border: 1.5px solid rgba(255, 255, 255, 0.60); } "
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.32); }"
        )
        norm_active = (
            f"QPushButton {{ background: {norm_grad if norm_grad else norm_accent}; border: 1.5px solid #ffffff; border-radius: 16px; font-size: 15px; font-weight: bold; }} "
            f"QPushButton:hover {{ background: {norm_grad if norm_grad else norm_accent}; border: 2px solid #ffffff; }} "
            f"QPushButton:pressed {{ background: {norm_grad if norm_grad else norm_accent}; opacity: 0.85; }}"
        )
        comp_glass = (
            "QPushButton { background: rgba(25, 28, 44, 0.70); border: 1.5px solid rgba(255, 255, 255, 0.22); border-radius: 17px; font-size: 15px; font-weight: bold; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.22); border: 1.5px solid rgba(255, 255, 255, 0.60); } "
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.32); }"
        )
        comp_active = (
            f"QPushButton {{ background: {comp_grad if comp_grad else comp_accent}; border: 1.5px solid #ffffff; border-radius: 17px; font-size: 15px; font-weight: bold; }} "
            f"QPushButton:hover {{ background: {comp_grad if comp_grad else comp_accent}; border: 2px solid #ffffff; }} "
            f"QPushButton:pressed {{ background: {comp_grad if comp_grad else comp_accent}; opacity: 0.85; }}"
        )

        if hasattr(self, 'btn_shuffle') and self.btn_shuffle:
            self.btn_shuffle.setFixedSize(32, 32)
            if enabled:
                set_button_icon(self.btn_shuffle, "shuffle", "#ffffff", 16)
                self.btn_shuffle.setStyleSheet(norm_active)
                self.btn_shuffle.setToolTip("Modo Aleatorio: Activado")
            else:
                set_button_icon(self.btn_shuffle, "shuffle", "#ffffff", 16)
                self.btn_shuffle.setStyleSheet(norm_glass)
                self.btn_shuffle.setToolTip("Modo Aleatorio: Desactivado")

        if hasattr(self, 'btn_compact_shuffle') and self.btn_compact_shuffle:
            self.btn_compact_shuffle.setFixedSize(34, 34)
            if enabled:
                set_button_icon(self.btn_compact_shuffle, "shuffle", "#ffffff", 16)
                self.btn_compact_shuffle.setStyleSheet(comp_active)
                self.btn_compact_shuffle.setToolTip("Modo Aleatorio: Activado")
            else:
                set_button_icon(self.btn_compact_shuffle, "shuffle", "#ffffff", 16)
                self.btn_compact_shuffle.setStyleSheet(comp_glass)
                self.btn_compact_shuffle.setToolTip("Modo Aleatorio: Desactivado")
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_shuffle_status(enabled)

    def _on_compact_queue_clicked(self) -> None:
        from ui.unified_mode_menu import _show_small_playlist
        _show_small_playlist(self)

    @pyqtSlot(bool, str)
    def on_player_available(self, available: bool, name: str):
        if available and name:
            self.badge_label.setText(f"🎧 {name.upper()}")
        else:
            brand_str = str(self.brand_name).upper()
            self.badge_label.setText(f"🎧 {brand_str}")
            self.title_label.setText("Sin reproductor")
            self.artist_label.setText("Abre Spotify, Strawberry o tu navegador")
            self.compact_title.setText("Sin reproductor")
            self.compact_artist.setText("Abre Spotify, Strawberry o tu navegador")
            self.is_playing = False
            norm_colors = self._get_button_gradient_colors("normal")
            norm_contrast = get_contrasting_text_color(norm_colors[0]) if norm_colors else "#ffffff"
            set_button_icon(self.btn_play, "play", norm_contrast, 20)
            if hasattr(self, 'btn_compact_play') and self.btn_compact_play:
                comp_colors = self._get_button_gradient_colors("compact")
                comp_contrast = get_contrasting_text_color(comp_colors[0]) if comp_colors else "#ffffff"
                set_button_icon(self.btn_compact_play, "play", comp_contrast, 20)
            self.set_art_placeholder()

    def set_art_placeholder(self):
        self.current_art_url = ""
        self.current_pixmap = None
        if hasattr(self, 'container') and self.container:
            if not getattr(self.container, 'is_wallpaper_video', False):
                self.container.stop_video()
        if hasattr(self, 'ekg_bg') and self.ekg_bg:
            self.ekg_bg.set_album_art(None)
        if hasattr(self, 'compact_art_widget') and self.compact_art_widget:
            self.compact_art_widget.set_pixmap(None)
        if hasattr(self, 'compact_art') and self.compact_art:
            self.compact_art.setPixmap(QPixmap())

    def load_album_art(self, art_url: str):
        meta = getattr(self.mpris, 'current_metadata', {})

        p_norm = self.config.get_personalization("normal")
        p_comp = self.config.get_personalization("compact")
        p_exp = self.config.get_personalization("expanded")

        norm_art, _ = resolve_now_playing_art(meta, p_norm.get("custom_inner_image", ""), p_norm.get("inner_art_mode", "auto"))
        comp_art, _ = resolve_now_playing_art(meta, p_comp.get("custom_inner_image", ""), p_comp.get("inner_art_mode", "auto"))
        exp_art, _ = resolve_now_playing_art(meta, p_exp.get("custom_inner_image", ""), p_exp.get("inner_art_mode", "auto"))

        if not norm_art and not comp_art and not exp_art:
            self.set_art_placeholder()
            return

        for a_url in (norm_art, comp_art, exp_art):
            if a_url and (a_url.startswith("http://") or a_url.startswith("https://")):
                pix = get_cached_pixmap(a_url, 250, 250)
                if not pix or pix.isNull():
                    req = QNetworkRequest(QUrl(a_url))
                    self.net_manager.get(req)
                    return

        self._apply_resolved_album_arts(norm_art, comp_art, exp_art)

    @pyqtSlot(QNetworkReply)
    def _on_art_download_finished(self, reply: QNetworkReply):
        if reply.error() == QNetworkReply.NetworkError.NoError:
            data = reply.readAll()
            pixmap = QPixmap()
            pixmap.loadFromData(data)
            url_str = reply.url().toString()
            from ui.image_cache import put_cached_pixmap
            put_cached_pixmap(url_str, pixmap)
            self.load_album_art(self.current_art_url)
        else:
            self.set_art_placeholder()
        reply.deleteLater()

    def _apply_resolved_album_arts(self, norm_art: str, comp_art: str, exp_art: str):
        current_mode = getattr(self, 'view_mode', 'normal')

        p_norm = self.config.get_personalization("normal")
        p_comp = self.config.get_personalization("compact")
        p_exp = self.config.get_personalization("expanded")

        # 1. Modo Normal (self.ekg_bg)
        if hasattr(self, 'ekg_bg') and self.ekg_bg:
            self.ekg_bg.set_art_mode(p_norm.get("inner_art_mode", "auto"))
            self.ekg_bg.set_cover_shape(p_norm.get("cover_shape", "rounded"))
            if norm_art:
                pix_norm = get_cached_pixmap(norm_art, 250, 250)
                if (not pix_norm or pix_norm.isNull()) and is_video_file(norm_art) and os.path.exists(norm_art):
                    from ui.image_cache import extract_video_thumbnail
                    thumb = extract_video_thumbnail(norm_art)
                    if thumb and os.path.exists(thumb):
                        pix_norm = get_cached_pixmap(thumb, 250, 250)
                if not pix_norm or pix_norm.isNull():
                    pix_norm = QPixmap(250, 250)
                    pix_norm.fill(QColor(20, 20, 30))

                pass_p = norm_art if (not is_video_file(norm_art) or current_mode == "normal") else ""
                self.ekg_bg.set_album_art(pix_norm, art_path=pass_p)
                if is_video_file(norm_art) and current_mode != "normal" and hasattr(self.ekg_bg, 'stop_video'):
                    self.ekg_bg.stop_video()
            else:
                self.ekg_bg.set_album_art(None)

        # 2. Modo Compacto (self.compact_art_widget)
        if hasattr(self, 'compact_art_widget') and self.compact_art_widget:
            comp_art_mode = p_comp.get("inner_art_mode", "auto")
            self.compact_art_widget.always_play = (comp_art_mode == "custom_always")
            self.compact_art_widget.set_cover_shape(p_comp.get("cover_shape", "rounded"))
            if comp_art:
                pix_comp = get_cached_pixmap(comp_art, 220, 220)
                if (not pix_comp or pix_comp.isNull()) and is_video_file(comp_art) and os.path.exists(comp_art):
                    from ui.image_cache import extract_video_thumbnail
                    thumb = extract_video_thumbnail(comp_art)
                    if thumb and os.path.exists(thumb):
                        pix_comp = get_cached_pixmap(thumb, 220, 220)
                if not pix_comp or pix_comp.isNull():
                    pix_comp = QPixmap(220, 220)
                    pix_comp.fill(QColor(20, 20, 30))

                pass_p = comp_art if (not is_video_file(comp_art) or current_mode == "compact") else ""
                self.compact_art_widget.set_pixmap(pix_comp, art_path=pass_p)
                if is_video_file(comp_art) and current_mode != "compact" and hasattr(self.compact_art_widget, 'stop_video'):
                    self.compact_art_widget.stop_video()
            else:
                self.compact_art_widget.set_pixmap(None)

        if hasattr(self, 'compact_art') and self.compact_art:
            pix_comp_raw = get_cached_pixmap(comp_art, 100, 100) if comp_art else None
            self.compact_art.setPixmap(pix_comp_raw or QPixmap())

        # 3. Modo Expandido (self.expanded_page.artwork_ekg_widget)
        if hasattr(self, 'expanded_page') and self.expanded_page and hasattr(self.expanded_page, 'artwork_ekg_widget') and self.expanded_page.artwork_ekg_widget:
            exp_art_mode = p_exp.get("inner_art_mode", "auto")
            self.expanded_page.artwork_ekg_widget.always_play = (exp_art_mode == "custom_always")
            if exp_art:
                pix_exp = get_cached_pixmap(exp_art, 1200, 760)
                if (not pix_exp or pix_exp.isNull()) and is_video_file(exp_art) and os.path.exists(exp_art):
                    from ui.image_cache import extract_video_thumbnail
                    thumb = extract_video_thumbnail(exp_art)
                    if thumb and os.path.exists(thumb):
                        pix_exp = get_cached_pixmap(thumb, 1200, 760)
                if not pix_exp or pix_exp.isNull():
                    pix_exp = QPixmap(1200, 760)
                    pix_exp.fill(QColor(20, 20, 30))

                pass_p = exp_art if (not is_video_file(exp_art) or current_mode == "expanded") else ""
                if hasattr(self.expanded_page, 'apply_album_art'):
                    self.expanded_page.apply_album_art(pix_exp, art_path=pass_p)
                else:
                    self.expanded_page.artwork_ekg_widget.set_album_art(pix_exp, art_path=pass_p)
                if is_video_file(exp_art) and current_mode != "expanded" and hasattr(self.expanded_page.artwork_ekg_widget, 'stop_video'):
                    self.expanded_page.artwork_ekg_widget.stop_video()
            else:
                if hasattr(self.expanded_page, 'apply_album_art'):
                    self.expanded_page.apply_album_art(None, art_path="")
                else:
                    self.expanded_page.artwork_ekg_widget.set_album_art(None)

        # 4. Color del degradado automático derivado del arte del modo ACTIVO
        active_art = norm_art if current_mode == "normal" else (comp_art if current_mode == "compact" else exp_art)
        if active_art:
            active_pix = get_cached_pixmap(active_art, 250, 250)
            if (not active_pix or active_pix.isNull()) and is_video_file(active_art) and os.path.exists(active_art):
                from ui.image_cache import extract_video_thumbnail
                thumb = extract_video_thumbnail(active_art)
                if thumb and os.path.exists(thumb):
                    active_pix = get_cached_pixmap(thumb, 250, 250)
            if active_pix and not active_pix.isNull():
                self.current_pixmap = active_pix
                extracted_stops = extract_dominant_gradient_colors(active_pix, max_colors=4)
                self.auto_gradient_colors = extracted_stops
                if self.background_type == "gradient" and self.theme_mode == "gradient_auto":
                    self.config.set_personalization(self.view_mode, "auto_gradient_colors", extracted_stops)
                    self.container.set_gradient_colors(extracted_stops, theme_mode="gradient_auto")
                    if getattr(self, 'button_color_source', 'gradient') == "gradient":
                        self._apply_button_style()

    def toggle_favorite(self):
        meta = self.mpris.current_metadata
        is_fav = self.config.toggle_favorite(meta)
        self._update_like_ui(is_fav)

    def _update_like_ui(self, is_fav: bool):
        norm_accent = (self.config.get_personalization("normal").get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()
        comp_accent = (self.config.get_personalization("compact").get("accent_color", "#ff1744") or "#ff1744").split(';')[0].strip()

        norm_glass_like = (
            "QPushButton { background: rgba(25, 28, 44, 0.60); border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 14px; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border-color: rgba(255, 255, 255, 0.50); }"
        )
        norm_active_like = (
            f"QPushButton {{ background: rgba(25, 28, 44, 0.75); border: 1.5px solid {norm_accent}; border-radius: 14px; }} "
            f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.22); border-color: #ffffff; }}"
        )
        comp_glass_like = (
            "QPushButton { background: rgba(25, 28, 44, 0.60); border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 14px; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 0.20); border-color: rgba(255, 255, 255, 0.50); }"
        )
        comp_active_like = (
            f"QPushButton {{ background: rgba(25, 28, 44, 0.75); border: 1.5px solid {comp_accent}; border-radius: 14px; }} "
            f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.22); border-color: #ffffff; }}"
        )

        if is_fav:
            if hasattr(self, 'btn_like') and self.btn_like:
                self.btn_like.setStyleSheet(norm_active_like)
                set_button_icon(self.btn_like, "favorite", norm_accent, 16)
                self.btn_like.setToolTip("Favorito: Sí (Ctrl+F)")
            if hasattr(self, 'btn_compact_like') and self.btn_compact_like:
                self.btn_compact_like.setStyleSheet(comp_active_like)
                set_button_icon(self.btn_compact_like, "favorite", comp_accent, 16)
                self.btn_compact_like.setToolTip("Favorito: Sí (Ctrl+F)")
        else:
            if hasattr(self, 'btn_like') and self.btn_like:
                self.btn_like.setStyleSheet(norm_glass_like)
                set_button_icon(self.btn_like, "favorite", "#ffffff", 16)
                self.btn_like.setToolTip("Marcar como Favorito (Ctrl+F)")
            if hasattr(self, 'btn_compact_like') and self.btn_compact_like:
                self.btn_compact_like.setStyleSheet(comp_glass_like)
                set_button_icon(self.btn_compact_like, "favorite", "#ffffff", 16)
                self.btn_compact_like.setToolTip("Marcar como Favorito (Ctrl+F)")
        if hasattr(self, 'expanded_page') and self.expanded_page:
            self.expanded_page.update_like_status(is_fav)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta != 0:
            step = 0.05 if delta > 0 else -0.05
            curr_vol = self.slider_volume.value() / 100.0 if hasattr(self, 'slider_volume') else 1.0
            new_vol = max(0.0, min(1.0, curr_vol + step))
            self.mpris.set_volume(new_vol)
            event.accept()

    def _get_resize_edges(self, pos: QPoint) -> Qt.Edge:
        if self.view_mode in ("normal", "compact"):
            return Qt.Edge(0)
        edges = Qt.Edge(0)
        w, h = self.width(), self.height()
        margin = self.RESIZE_MARGIN
        if pos.x() <= margin:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= w - margin:
            edges |= Qt.Edge.RightEdge

        if pos.y() <= margin:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= h - margin:
            edges |= Qt.Edge.BottomEdge

        return edges

    def mousePressEvent(self, event):
        self.setFocus()
        if self.view_mode == "expanded":
            super().mousePressEvent(event)
            return

        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            edges = self._get_resize_edges(pos)
            global_pos = event.globalPosition().toPoint()

            if edges.value != 0:
                if self.windowHandle() and self.windowHandle().startSystemResize(edges):
                    event.accept()
                    return
                # Redimensionamiento manual de respaldo
                self._is_manual_resizing = True
                self._active_edges = edges
                self._resize_start_mouse_pos = global_pos
                self._resize_start_geometry = self.geometry()
                event.accept()
                return
            else:
                if self.windowHandle() and self.windowHandle().startSystemMove():
                    event.accept()
                    return
                # Desplazamiento manual de respaldo
                self._is_manual_moving = True
                self.drag_position = global_pos - self.frameGeometry().topLeft()
                event.accept()
                return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.view_mode == "expanded":
            super().mouseMoveEvent(event)
            return

        global_pos = event.globalPosition().toPoint()

        if self._is_manual_resizing and self._resize_start_geometry and self._resize_start_mouse_pos:
            delta = global_pos - self._resize_start_mouse_pos
            geom = QRect(self._resize_start_geometry)

            min_w = self.minimumWidth()
            min_h = self.minimumHeight()
            max_w = self.maximumWidth()
            max_h = self.maximumHeight()

            edges = self._active_edges

            if edges & Qt.Edge.LeftEdge:
                new_w = max(min_w, min(max_w, geom.width() - delta.x()))
                geom.setLeft(geom.right() - new_w)
            elif edges & Qt.Edge.RightEdge:
                new_w = max(min_w, min(max_w, geom.width() + delta.x()))
                geom.setWidth(new_w)

            if edges & Qt.Edge.TopEdge:
                new_h = max(min_h, min(max_h, geom.height() - delta.y()))
                geom.setTop(geom.bottom() - new_h)
            elif edges & Qt.Edge.BottomEdge:
                new_h = max(min_h, min(max_h, geom.height() + delta.y()))
                geom.setHeight(new_h)

            self.setGeometry(geom)
            event.accept()
            return

        elif self._is_manual_moving:
            self.move(global_pos - self.drag_position)
            event.accept()
            return

        pos = event.position().toPoint()
        edges = self._get_resize_edges(pos)

        if edges.value != 0:
            if (edges & Qt.Edge.RightEdge and edges & Qt.Edge.BottomEdge) or (edges & Qt.Edge.LeftEdge and edges & Qt.Edge.TopEdge):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif (edges & Qt.Edge.LeftEdge and edges & Qt.Edge.BottomEdge) or (edges & Qt.Edge.RightEdge and edges & Qt.Edge.TopEdge):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.view_mode == "expanded":
            super().mouseReleaseEvent(event)
            return

        if event.button() == Qt.MouseButton.LeftButton:
            if self._is_manual_resizing:
                self._is_manual_resizing = False
                w, h = self.width(), self.height()
                if self.view_mode == "compact":
                    self.config.set("compact_width", w)
                    self.config.set("compact_height", h)
                elif self.view_mode == "expanded":
                    self.config.set("expanded_width", w)
                    self.config.set("expanded_height", h)
                else:
                    self.config.set("width", w)
                    self.config.set("height", h)
            self._is_manual_moving = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().mouseReleaseEvent(event)

    def moveEvent(self, event):
        super().moveEvent(event)
        if getattr(self, '_is_programmatic_move', False) or getattr(self, '_handling_mode_change', False) or getattr(self, '_in_apply_mode', False):
            return

        if not self.isMaximized() and not self.isFullScreen():
            curr_x, curr_y = self.x(), self.y()
            if curr_x > 0 or curr_y > 0:
                mode_prefix = "compact" if self.view_mode == "compact" else "normal"
                self.config.set(f"{mode_prefix}_pos_x", curr_x)
                self.config.set(f"{mode_prefix}_pos_y", curr_y)
                self.config.set(f"{mode_prefix}_user_moved", True)
                self.config.set("pos_x", curr_x)
                self.config.set("pos_y", curr_y)

    def is_autostart_enabled(self) -> bool:
        if sys.platform == "win32":
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as key:
                    val, _ = winreg.QueryValueEx(key, "CustomMusicPlayer")
                    return bool(val)
            except Exception:
                return False
        else:
            return os.path.exists(os.path.expanduser("~/.config/autostart/custom-music-player.desktop"))

    def toggle_autostart(self):
        if sys.platform == "win32":
            try:
                import winreg
                run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
                if self.is_autostart_enabled():
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
                        try:
                            winreg.DeleteValue(key, "CustomMusicPlayer")
                        except FileNotFoundError:
                            pass
                else:
                    if getattr(sys, "frozen", False):
                        exe_cmd = f'"{sys.executable}"'
                    else:
                        main_script = os.path.abspath(sys.argv[0])
                        exe_cmd = f'"{sys.executable}" "{main_script}"'
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
                        winreg.SetValueEx(key, "CustomMusicPlayer", 0, winreg.REG_SZ, exe_cmd)
            except Exception as e:
                print(f"[Autostart] Error configurando inicio automático en Windows: {e}")
        else:
            autostart_path = os.path.expanduser("~/.config/autostart/custom-music-player.desktop")
            if os.path.exists(autostart_path):
                os.remove(autostart_path)
            else:
                os.makedirs(os.path.dirname(autostart_path), exist_ok=True)
                if getattr(sys, "frozen", False):
                    exec_cmd = f'"{sys.executable}"'
                    work_dir = os.path.dirname(sys.executable)
                else:
                    main_script = os.path.abspath(sys.argv[0])
                    exec_cmd = f'"{sys.executable}" "{main_script}"'
                    work_dir = os.path.dirname(main_script)
                content = f"""[Desktop Entry]
Type=Application
Name=Custom Floating Music Player
Comment=Reproductor flotante de música personalizado
Exec={exec_cmd}
WorkingDirectory={work_dir}
Icon=multimedia-audio-player
Terminal=false
Categories=AudioVideo;Player;
X-GNOME-Autostart-enabled=true
X-KDE-autostart-after=panel
"""
                with open(autostart_path, "w", encoding="utf-8") as f:
                    f.write(content)
                os.chmod(autostart_path, 0o755)

    def align_bottom_left(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen:
            geom = screen.availableGeometry()
            target_h = COMPACT_HEIGHT if self.view_mode == "compact" else NORMAL_HEIGHT
            x = geom.x() + 40
            y = geom.y() + geom.height() - target_h - 40
            self._is_programmatic_move = True
            try:
                self.move(x, y)
                mode_prefix = "compact" if self.view_mode == "compact" else "normal"
                self.config.set(f"{mode_prefix}_pos_x", x)
                self.config.set(f"{mode_prefix}_pos_y", y)
                self.config.set(f"{mode_prefix}_user_moved", False)
                self.config.set("pos_x", x)
                self.config.set("pos_y", y)
            finally:
                QTimer.singleShot(150, self._clear_programmatic_move)

    def _choose_music_folder(self) -> None:
        current = self.config.get("music_folder", "")
        folder = QFileDialog.getExistingDirectory(self, "Seleccionar Carpeta de Música Local", current)
        if folder and hasattr(self.mpris, "load_music_folder"):
            self.mpris.load_music_folder(folder, auto_play=True)

    def toggle_always_on_top(self) -> None:
        self.stays_on_top = not self.stays_on_top
        self.config.set_personalization(self.view_mode, "stays_on_top", self.stays_on_top)
        self.set_window_flags()
        self.show()

    def _toggle_slideshow_menu(self) -> None:
        new_state = self.container.toggle_slideshow()
        self.config.set_personalization(self.view_mode, "bg_slideshow_enabled", new_state)

    def _set_bg_aspect_mode(self, mode: str) -> None:
        self.container.set_aspect_mode(mode)
        self.config.set_personalization(self.view_mode, "bg_aspect_mode", mode)

    def _choose_inner_image(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, f"Seleccionar Carátula Personalizada ({self.view_mode})", "", "Medios soportados (*.png *.jpg *.jpeg *.webp *.gif *.mp4 *.webm *.mkv);;Videos (*.mp4 *.webm *.mkv);;Animaciones (*.gif);;Imágenes (*.png *.jpg *.jpeg *.webp);;Todos (*.*)"
        )
        if file_path:
            self.custom_inner_image = file_path
            self.inner_art_mode = "custom_always"
            self.config.set_personalization(self.view_mode, "custom_inner_image", file_path)
            self.config.set_personalization(self.view_mode, "inner_art_mode", "custom_always")
            self._last_applied_art_key = None
            self.load_album_art(self.current_art_url)
            if hasattr(self, 'expanded_page') and self.expanded_page:
                if hasattr(self.expanded_page, 'refresh_library_views'):
                    self.expanded_page.refresh_library_views()

    def _set_inner_art_mode(self, mode: str) -> None:
        self.inner_art_mode = mode
        if hasattr(self, 'ekg_bg') and self.ekg_bg and self.view_mode == "normal":
            self.ekg_bg.set_art_mode(mode)
        self.config.set_personalization(self.view_mode, "inner_art_mode", mode)
        self.load_album_art(getattr(self, 'current_art_url', None))

    def _choose_bg_image(self) -> None:
        media_filters = (
            "Todos los medios soportados (*.png *.jpg *.jpeg *.webp *.jfif *.bmp *.gif *.mp4 *.webm *.mkv *.avi *.mov *.wmv *.flv *.m4v *.ts *.ogv *.3gp);;"
            "Videos (*.mp4 *.webm *.mkv *.avi *.mov *.wmv *.flv *.m4v *.ts *.ogv *.3gp);;"
            "Imágenes y GIFs (*.png *.jpg *.jpeg *.webp *.jfif *.bmp *.gif);;"
            "Todos los archivos (*)"
        )
        file_path, _ = QFileDialog.getOpenFileName(
            self, f"Seleccionar Fondo ({self.view_mode})", "", media_filters
        )
        if file_path:
            self.background_type = "image"
            if self.container.set_custom_image(file_path):
                self.config.set_personalization(self.view_mode, "background_image", file_path)
                self.config.set_personalization(self.view_mode, "background_type", "image")

    def _choose_bg_folder(self) -> None:
        folder_path = QFileDialog.getExistingDirectory(
            self, f"Seleccionar Carpeta de Fondos ({self.view_mode})", ""
        )
        if folder_path:
            self.background_type = "image"
            if self.container.set_folder_path(folder_path):
                self.config.set_personalization(self.view_mode, "bg_folder", folder_path)
                self.config.set_personalization(self.view_mode, "background_type", "image")

    def _update_compact_play_style(self) -> None:
        if not hasattr(self, 'btn_compact_play') or not self.btn_compact_play:
            return
        self._apply_button_style()

    def _on_bg_image_changed(self, image_path: str) -> None:
        if not image_path:
            return
        self.config.set_personalization(self.view_mode, "background_image", image_path)

        # Solo modificar el color de tema si el modo activo está en tipo 'image' y origen de botones 'wallpaper' con auto-extracción
        if getattr(self, 'background_type', 'gradient') != "image":
            return
        if getattr(self, 'button_color_source', 'gradient') != "wallpaper":
            return
        if not getattr(self, 'auto_extract_wallpaper_color', True):
            return

        pix = get_cached_pixmap(image_path, 0, 0)
        if not pix or pix.isNull():
            pix = QPixmap(image_path)

        if pix and not pix.isNull():
            wp_colors = extract_dominant_gradient_colors(pix, max_colors=4)
            if wp_colors:
                self.wallpaper_gradient_colors = wp_colors
                self.config.set_personalization(self.view_mode, "wallpaper_gradient_colors", wp_colors)

        # 1. Comprobar si esta imagen ya tiene un color de tema asignado expresamente en este modo
        saved_color = self.config.get_theme_color_for_image(image_path, mode=self.view_mode)
        if saved_color:
            self._set_theme_color(saved_color, save_to_img=False)
            return

        # 2. Si no tiene color asignado, extraer color vibrante de la imagen
        if pix and not pix.isNull():
            new_color = extract_vibrant_accent_color(pix, fallback_hex="#ff1744")
        else:
            new_color = "#ff1744"

        self.config.set_theme_color_for_image(image_path, new_color, mode=self.view_mode)
        self._set_theme_color(new_color, save_to_img=False)

    def _set_theme_color(self, hex_color: str, save_to_img: bool = True, mode: Optional[str] = None) -> None:
        target_mode = self.view_mode if mode is None else ("normal" if mode in ("normal", "small", None) else mode)
        self.config.set_personalization(target_mode, "accent_color", hex_color)

        if target_mode == self.view_mode:
            self.accent_color = hex_color

        p_cfg = self.config.get_personalization(target_mode)
        curr_bg = getattr(self.container, 'bg_path', '') or p_cfg.get("background_image", "")
        if curr_bg and save_to_img and p_cfg.get("background_type", "gradient") == "image":
            self.config.set_theme_color_for_image(curr_bg, hex_color, mode=target_mode)

        if target_mode == "normal":
            self._apply_normal_mode_style()
        elif target_mode == "compact":
            self._apply_compact_mode_style()
        elif target_mode == "expanded":
            self._apply_expanded_mode_style()

        if target_mode == self.view_mode:
            # 1. Badge label y Top Bar
            clean_fam = getattr(self, 'font_family', 'Sans Serif') or 'Sans Serif'
            if hasattr(self, 'badge_label') and self.badge_label:
                self.badge_label.setStyleSheet(
                    f"color: #ffffff; background-color: rgba(0, 0, 0, 0.45); padding: 3px 10px; border-radius: 10px; border: 1px solid {hex_color}; font-weight: bold; font-size: 11px; font-family: '{clean_fam}', 'Sans Serif', sans-serif;"
                )
            if hasattr(self, 'btn_compact_toggle') and self.btn_compact_toggle:
                self.btn_compact_toggle.setStyleSheet(f"QPushButton {{ font-size: 11px; font-weight: bold; border-radius: 10px; border: none; background: transparent; color: {hex_color}; }} QPushButton:hover {{ color: #ffffff; }}")

            self._apply_button_style()

        self.config.save(force=True)
        if hasattr(self, 'container') and self.container:
            self.container.update()
        if hasattr(self, 'ekg_bg') and self.ekg_bg:
            self.ekg_bg.update()
        if hasattr(self, 'compact_ekg_bg') and self.compact_ekg_bg:
            self.compact_ekg_bg.update()
        if hasattr(self, 'compact_waveform') and self.compact_waveform:
            self.compact_waveform.update()

    def _pick_custom_color(self) -> None:
        color = QColorDialog.getColor(QColor(self.accent_color), self, "Seleccionar Color de Tema")
        if color.isValid():
            self._set_theme_color(color.name(), save_to_img=True)




