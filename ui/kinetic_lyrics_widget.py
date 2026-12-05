"""Renderizador de letras animadas (Cinético, Máquina de Escribir Animada y Essential Graphics).

Diseñado para máximo impacto visual y mínimo consumo de CPU:
- Modo 'kinetic': golpes tipográficos cortos (1-2 palabras) con sólido + contorno hueco + capas.
- Modo 'typewriter': máquina de escribir animada carácter por carácter con pop/brillo en
  el carácter recién escrito, cursor neón pulsante y barra de avance del verso.
- Modo 'essential': motion graphics editorial (estilo Essential Graphics) con barra vertical
  de acento desplegable, revelado con máscara deslizante (masked clip slide-up) y regla animada.
- Los QTimer de animación se detienen automáticamente en reposo o cuando la vista está oculta.
"""

import math
import time
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, QTimer, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QSizePolicy, QWidget

from lyrics_manager import LyricLine
from performance_profile import get_performance_profile


_SMALL_JOIN_WORDS = {
    "a", "an", "the", "i", "i'm", "i'ma", "im", "ima", "my", "to", "in", "on", "of", "at",
    "by", "for", "no", "so", "be", "we", "me", "ya", "yo", "el", "la", "de", "en", "un",
    "una", "y", "o", "te", "tu", "mi", "me", "se", "es", "si", "if", "it", "is", "do",
    "or", "up", "oh", "ah", "uh", "u", "ur", "you", "you'll", "don't", "can't", "won't",
}

_STYLES_CYCLE = ("solid_slam", "hollow_outline", "layered_echo", "accent_split")


def split_lyric_into_beats(text: str) -> List[str]:
    """Divide una línea de letra en golpes visuales cortos de alto impacto (1-2 palabras)."""
    clean = " ".join((text or "").strip().split())
    if not clean:
        return ["♪"]

    words = clean.split(" ")
    if len(words) <= 2:
        # Si son 2 palabras largas (>14 chars en total), separarlas para más dinamismo
        if len(words) == 2 and len(clean) > 14 and words[0].lower().strip(".,!?") not in _SMALL_JOIN_WORDS:
            return [words[0], words[1]]
        return [clean]

    chunks: List[str] = []
    i = 0
    n = len(words)
    while i < n:
        w = words[i]
        w_clean = w.lower().strip(".,!?;:\"'()[]")
        if i + 1 < n:
            nxt = words[i + 1]
            combined = f"{w} {nxt}"
            # Unir palabra corta/conector con la siguiente si el resultado cabe bien en un golpe
            if (w_clean in _SMALL_JOIN_WORDS or len(w_clean) <= 3) and len(combined) <= 14:
                chunks.append(combined)
                i += 2
                continue
            # Unir dos palabras muy cortas
            if len(w_clean) <= 4 and len(nxt) <= 4 and len(combined) <= 10:
                chunks.append(combined)
                i += 2
                continue
        chunks.append(w)
        i += 1

    return chunks if chunks else [clean]


def compute_beat_schedule(
    chunks: List[str],
    line_start_ms: int,
    line_end_ms: int,
) -> List[Tuple[int, int, str]]:
    """Asigna ventanas [start_ms, end_ms] a cada golpe ponderadas por peso silábico."""
    if not chunks:
        return []
    total_dur = max(400, line_end_ms - line_start_ms)
    # Limitar la duración efectiva de una línea larga para no estirar demasiado cada palabra
    effective_dur = min(total_dur, max(1200, len(chunks) * 950))
    weights = [max(2.0, float(len(c.replace(" ", "")))) for c in chunks]
    w_sum = sum(weights) or 1.0

    schedule: List[Tuple[int, int, str]] = []
    cursor = float(line_start_ms)
    for idx, (chunk, wt) in enumerate(zip(chunks, weights)):
        seg_dur = effective_dur * (wt / w_sum)
        start_t = int(cursor)
        end_t = line_end_ms if idx == len(chunks) - 1 else int(cursor + seg_dur)
        schedule.append((start_t, max(start_t + 120, end_t), chunk))
        cursor += seg_dur
    return schedule


def _ease_out_back(t: float) -> float:
    t = max(0.0, min(1.0, t))
    c1 = 1.55
    c3 = c1 + 1.0
    return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - ((1.0 - t) ** 3)


class KineticLyricsWidget(QWidget):
    """Canvas cinético ligero para letras sincronizadas (sólido + contorno hueco + eco en capas)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._perf = get_performance_profile()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(140)

        self._lines: List[LyricLine] = []
        self._translated: List[LyricLine] = []
        self._romaji: List[str] = []
        self._is_synced: bool = False
        self._show_translation: bool = False
        self._duration_ms: int = 0
        self._accent_color: str = "#ff1744"
        self._font_family: str = "Sans Serif"
        self._cover_palette: Dict[str, Any] = {}
        self._status_message: str = "♪ Esperando reproducción..."

        # Estado del estilo visual activo ("kinetic" | "typewriter" | "essential")
        self._visual_style: str = "kinetic"

        # Estado del golpe / línea activa
        self._active_line_idx: int = -1
        self._active_beat_idx: int = -1
        self._current_schedule: List[Tuple[int, int, str]] = []
        self._current_beat_text: str = ""
        self._prev_beat_text: str = ""
        self._current_line_text: str = ""
        self._prev_line_text: str = ""
        self._next_line_text: str = ""
        self._current_sub_text: str = ""
        self._current_romaji_text: str = ""
        self._line_start_ms: int = 0
        self._line_end_ms: int = 3500
        self._last_pos_ms: int = 0
        self._typed_chars: int = 0
        self._last_char_pop_ts: float = 0.0
        self._beat_serial: int = 0
        self._current_style: str = "solid_slam"

        # Animación de transición corta que se apaga sola al llegar a 1.0
        self._anim_progress: float = 1.0
        self._anim_start_ts: float = 0.0
        self._anim_duration_sec: float = 0.26

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(self._perf.visualizer_interval_ms)
        self._anim_timer.timeout.connect(self._on_anim_tick)

    def set_visual_style(self, style: str) -> None:
        target = style if style in ("kinetic", "typewriter", "essential") else "kinetic"
        if self._visual_style != target:
            self._visual_style = target
            self._anim_duration_sec = 0.44 if target == "essential" else 0.26
            if target == "typewriter":
                self._anim_timer.setInterval(max(self._perf.visualizer_interval_ms, 50))
            else:
                self._anim_timer.setInterval(self._perf.visualizer_interval_ms)
            if self.isVisible() and self._current_line_text:
                self._anim_progress = 0.0
                self._anim_start_ts = time.monotonic()
                if not self._anim_timer.isActive():
                    self._anim_timer.start()
            elif self._anim_timer.isActive() and target != "typewriter":
                self._anim_timer.stop()
            self.update()

    def set_font_family(self, font_family: str) -> None:
        self._font_family = font_family or "Sans Serif"
        self.update()

    def set_accent_color(self, hex_color: str) -> None:
        if hex_color:
            self._accent_color = hex_color.split(";")[0].strip() or "#ff1744"
            self.update()

    def set_cover_palette(self, palette: Dict[str, Any]) -> None:
        self._cover_palette = dict(palette or {})
        self.update()

    def set_status_message(self, msg: str) -> None:
        self._status_message = msg or ""
        self._lines = []
        self._active_line_idx = -1
        self._active_beat_idx = -1
        self._current_beat_text = ""
        self._prev_beat_text = ""
        self._current_line_text = ""
        self._prev_line_text = ""
        self._next_line_text = ""
        self._current_sub_text = ""
        self._current_romaji_text = ""
        self._typed_chars = 0
        if self._anim_timer.isActive():
            self._anim_timer.stop()
        self.update()

    def set_lyrics_data(
        self,
        lines: List[LyricLine],
        translated: Optional[List[LyricLine]] = None,
        romaji: Optional[List[str]] = None,
        is_synced: bool = True,
        show_translation: bool = False,
        duration_sec: int = 0,
    ) -> None:
        self._lines = list(lines or [])
        self._translated = list(translated or [])
        self._romaji = list(romaji or [])
        self._is_synced = bool(is_synced)
        self._show_translation = bool(show_translation)
        self._duration_ms = max(0, int(duration_sec) * 1000)
        self._active_line_idx = -1
        self._active_beat_idx = -1
        self._current_schedule = []
        self._prev_beat_text = ""
        self._current_beat_text = ""
        self._current_line_text = ""
        self._prev_line_text = ""
        self._next_line_text = ""
        self._current_sub_text = ""
        self._current_romaji_text = ""
        self._typed_chars = 0
        self._status_message = "" if self._lines else "♪ Sin letras disponibles"
        self.update()

    def hideEvent(self, event: Any) -> None:
        super().hideEvent(event)
        if self._anim_timer.isActive():
            self._anim_timer.stop()

    def update_position(self, pos_ms: int) -> None:
        if not self._lines:
            return
        pos_ms = max(0, int(pos_ms))
        self._last_pos_ms = pos_ms

        # 1. Determinar línea activa
        line_idx = -1
        n_lines = len(self._lines)
        if self._is_synced:
            for i, line in enumerate(self._lines):
                if 0 <= line.time_ms <= pos_ms:
                    line_idx = i
                elif line.time_ms > pos_ms:
                    break
        else:
            total_ms = self._duration_ms if self._duration_ms > 0 else max(60000, n_lines * 3500)
            progress = min(0.999, max(0.0, pos_ms / float(total_ms)))
            line_idx = min(n_lines - 1, int(progress * n_lines))

        if line_idx < 0:
            if self._active_line_idx != -1 or self._current_beat_text or self._current_line_text:
                self._active_line_idx = -1
                self._active_beat_idx = -1
                self._current_beat_text = ""
                self._prev_beat_text = ""
                self._current_line_text = ""
                self._prev_line_text = ""
                self._next_line_text = self._lines[0].text if self._lines else ""
                self._current_sub_text = ""
                self._current_romaji_text = ""
                self._typed_chars = 0
                self.update()
            return

        # 2. Si cambió la línea, actualizar texto completo y construir agenda de golpes
        line_changed = line_idx != self._active_line_idx
        if line_changed:
            if self._current_line_text:
                self._prev_line_text = self._current_line_text
            elif line_idx > 0:
                self._prev_line_text = (self._lines[line_idx - 1].text or "").strip()
            else:
                self._prev_line_text = ""

            self._active_line_idx = line_idx
            self._active_beat_idx = -1
            line_obj = self._lines[line_idx]
            self._current_line_text = " ".join((line_obj.text or "").strip().split())

            if self._is_synced:
                line_start = max(0, int(line_obj.time_ms))
                if line_idx + 1 < n_lines and self._lines[line_idx + 1].time_ms > line_start:
                    line_end = int(self._lines[line_idx + 1].time_ms)
                else:
                    line_end = line_start + 3500
            else:
                total_ms = self._duration_ms if self._duration_ms > 0 else max(60000, n_lines * 3500)
                slot = max(1200, total_ms // max(1, n_lines))
                line_start = line_idx * slot
                line_end = (line_idx + 1) * slot

            self._line_start_ms = line_start
            self._line_end_ms = max(line_start + 500, line_end)
            self._typed_chars = 0
            self._last_char_pop_ts = time.monotonic()

            chunks = split_lyric_into_beats(line_obj.text)
            self._current_schedule = compute_beat_schedule(chunks, line_start, line_end)

            # Próxima línea de contexto sutil
            self._next_line_text = self._lines[line_idx + 1].text if (line_idx + 1 < n_lines) else ""

            # Traducción y romaji de la línea activa
            orig_clean = (line_obj.text or "").strip().lower()
            sub_txt = ""
            if self._show_translation and line_idx < len(self._translated):
                cand = (self._translated[line_idx].text or "").strip()
                if cand and cand.lower() != orig_clean:
                    sub_txt = cand
            self._current_sub_text = sub_txt

            rom_txt = ""
            if line_idx < len(self._romaji):
                cand_r = (self._romaji[line_idx] or "").strip()
                if cand_r and cand_r.lower() != orig_clean:
                    rom_txt = cand_r
            self._current_romaji_text = rom_txt

            if self._visual_style in ("typewriter", "essential"):
                self._anim_duration_sec = 0.44 if self._visual_style == "essential" else 0.30
                if self.isVisible():
                    self._anim_progress = 0.0
                    self._anim_start_ts = time.monotonic()
                    if not self._anim_timer.isActive():
                        self._anim_timer.start()
                else:
                    self._anim_progress = 1.0
                self.update()

        # 2b. Avance de caracteres para modo Máquina Animada y barra de progreso en Essential
        if self._visual_style == "typewriter":
            full_len = len(self._current_line_text)
            if full_len > 0:
                line_dur = max(450, self._line_end_ms - self._line_start_ms)
                type_window = min(max(450, int(line_dur * 0.78)), max(1100, full_len * 85))
                elapsed_ms = max(0, pos_ms - self._line_start_ms)
                ratio = min(1.0, elapsed_ms / float(max(1, type_window)))
                new_chars = max(1, int(math.ceil(ratio * full_len))) if elapsed_ms >= 0 else 0
                new_chars = min(full_len, new_chars)
                if new_chars != self._typed_chars:
                    self._typed_chars = new_chars
                    self._last_char_pop_ts = time.monotonic()
                    if self.isVisible() and not self._anim_timer.isActive():
                        self._anim_timer.start()
                    self.update()
            elif line_changed:
                self.update()
            if self.isVisible() and not self._anim_timer.isActive():
                self._anim_timer.start()
            return

        if self._visual_style == "essential":
            if self.isVisible() and not line_changed:
                # Actualizar barra de progreso sutil del verso sin recargar CPU
                self.update()
            return

        # 3. Determinar golpe activo dentro de la línea (modo Cinético)
        beat_idx = 0
        for b_i, (b_start, _b_end, _b_txt) in enumerate(self._current_schedule):
            if pos_ms >= b_start:
                beat_idx = b_i
            else:
                break

        if beat_idx != self._active_beat_idx and 0 <= beat_idx < len(self._current_schedule):
            if self._current_beat_text:
                self._prev_beat_text = self._current_beat_text
            self._active_beat_idx = beat_idx
            self._current_beat_text = self._current_schedule[beat_idx][2]
            self._beat_serial += 1
            self._current_style = _STYLES_CYCLE[self._beat_serial % len(_STYLES_CYCLE)]

            # Disparar transición corta (auto-detenida al completar)
            if self.isVisible():
                self._anim_duration_sec = 0.26
                self._anim_progress = 0.0
                self._anim_start_ts = time.monotonic()
                if not self._anim_timer.isActive():
                    self._anim_timer.start()
            else:
                self._anim_progress = 1.0
            self.update()

    def _on_anim_tick(self) -> None:
        if not self.isVisible():
            self._anim_timer.stop()
            return
        elapsed = time.monotonic() - self._anim_start_ts
        self._anim_progress = min(1.0, elapsed / max(0.05, self._anim_duration_sec))
        self.update()
        if self._visual_style == "typewriter":
            # En máquina animada el cursor sigue pulsando suavemente mientras esté visible con texto
            if not self._current_line_text:
                self._anim_timer.stop()
            return
        if self._anim_progress >= 1.0:
            self._anim_timer.stop()

    def _fit_font_for_text(self, text: str, max_w: float, max_h: float, fam: str, weight: QFont.Weight) -> QFont:
        """Calcula el tamaño de fuente más impactante que quepa sin cortarse."""
        target_pt = max(24.0, min(max_h * 0.44, max_w * 0.22, 118.0))
        font = QFont(fam, int(target_pt), weight)
        font.setCapitalization(QFont.Capitalization.AllUppercase)
        font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 104.0)

        # Reducir iterativamente si el texto desborda el ancho útil
        for _ in range(18):
            fm = QFontMetricsF(font)
            br = fm.boundingRect(text)
            if br.width() <= max_w * 0.90 and br.height() <= max_h * 0.62:
                break
            ratio = min(
                (max_w * 0.88) / max(1.0, br.width()),
                (max_h * 0.58) / max(1.0, br.height()),
            )
            next_pt = max(16.0, font.pointSizeF() * max(0.70, min(0.95, ratio)))
            if abs(next_pt - font.pointSizeF()) < 0.8:
                break
            font.setPointSizeF(next_pt)
        return font

    def _draw_path_text(
        self,
        p: QPainter,
        text: str,
        font: QFont,
        cx: float,
        cy: float,
        fill_brush: Optional[QBrush],
        stroke_pen: Optional[QPen],
        scale_x: float = 1.0,
        scale_y: float = 1.0,
        offset_x: float = 0.0,
        offset_y: float = 0.0,
        opacity: float = 1.0,
    ) -> None:
        if not text or opacity <= 0.01:
            return
        path = QPainterPath()
        path.addText(0.0, 0.0, font, text)
        br = path.boundingRect()
        if br.isEmpty():
            return

        p.save()
        p.setOpacity(max(0.0, min(1.0, opacity)))
        p.translate(cx + offset_x, cy + offset_y)
        p.scale(scale_x, scale_y)
        p.translate(-br.center().x(), -br.center().y())

        if fill_brush is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill_brush)
            p.drawPath(path)
        if stroke_pen is not None:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(stroke_pen)
            p.drawPath(path)
        p.restore()

    def _wrap_text_lines(self, text: str, font: QFont, max_w: float) -> List[str]:
        """Divide una frase en renglones que caben limpiamente dentro de max_w."""
        clean = " ".join((text or "").split())
        if not clean:
            return []
        fm = QFontMetricsF(font)
        words = clean.split(" ")
        lines: List[str] = []
        current = ""
        for word in words:
            cand = f"{current} {word}".strip() if current else word
            if fm.horizontalAdvance(cand) <= max_w or not current:
                current = cand
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines

    def _draw_footer(self, p: QPainter, w: float, h: float, start_y: float, qc_accent: QColor) -> None:
        """Pie compartido limpio: Romaji + Traducción + preview de la siguiente línea."""
        footer_y = start_y
        if self._current_romaji_text:
            f_rom = QFont(self._font_family, 11, QFont.Weight.DemiBold)
            p.setFont(f_rom)
            p.setPen(QColor(255, 224, 130, 225))
            p.drawText(
                QRectF(24.0, footer_y, w - 48.0, 24.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
                self._current_romaji_text,
            )
            footer_y += 24.0

        if self._current_sub_text:
            f_sub = QFont(self._font_family, 12, QFont.Weight.Bold)
            f_sub.setItalic(True)
            p.setFont(f_sub)
            p.setPen(QColor(0, 0, 0, 190))
            p.drawText(
                QRectF(25.0, footer_y + 1.0, w - 48.0, 36.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._current_sub_text,
            )
            p.setPen(qc_accent.lighter(135))
            p.drawText(
                QRectF(24.0, footer_y, w - 48.0, 36.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._current_sub_text,
            )
            footer_y += 38.0

        if self._next_line_text and footer_y < h - 18.0:
            f_next = QFont(self._font_family, 10, QFont.Weight.Medium)
            p.setFont(f_next)
            p.setPen(QColor(255, 255, 255, 110))
            p.drawText(
                QRectF(28.0, h - 30.0, w - 56.0, 22.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
                self._next_line_text,
            )

    def _paint_typewriter(self, p: QPainter, w: float, h: float, qc_accent: QColor) -> None:
        """Estilo Máquina de Escribir Animada: tecleo sincronizado + pop/chispa + cursor neón pulsante."""
        full_text = self._current_line_text
        if not full_text:
            msg = self._status_message or (self._next_line_text if self._next_line_text else "♪ ...")
            p.setPen(QColor(255, 255, 255, 160))
            p.setFont(QFont(self._font_family, 13, QFont.Weight.DemiBold))
            p.drawText(QRectF(20, 20, w - 40, h - 40), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, msg)
            return

        t_ease = _ease_out_cubic(self._anim_progress)
        now = time.monotonic()
        pop_elapsed = max(0.0, now - self._last_char_pop_ts)
        pop_strength = max(0.0, 1.0 - (pop_elapsed / 0.18))  # Chispa/rebote en el carácter recién escrito
        cursor_pulse = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(now * 6.8))

        has_footer = bool(self._current_sub_text or self._current_romaji_text or self._next_line_text)
        stage_h = h * (0.68 if has_footer else 0.84)

        # Verso anterior difuminado arriba
        if self._prev_line_text:
            p.save()
            p.setOpacity(0.34)
            f_prev = QFont(self._font_family, 10, QFont.Weight.Medium)
            p.setFont(f_prev)
            p.setPen(QColor(255, 255, 255, 210))
            p.drawText(
                QRectF(28.0, 14.0 - (1.0 - t_ease) * 8.0, w - 56.0, 24.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
                self._prev_line_text,
            )
            p.restore()

        # Fuente clara y expresiva adaptada al tamaño del área
        base_pt = max(15.0, min(26.0, w * 0.042, stage_h * 0.14))
        font = QFont(self._font_family, int(base_pt), QFont.Weight.Bold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.5)
        fm = QFontMetricsF(font)

        max_text_w = max(140.0, w - 72.0)
        full_wrapped = self._wrap_text_lines(full_text, font, max_text_w)
        if not full_wrapped:
            return

        # Reducir un poco si el verso genera más de 3 renglones
        while len(full_wrapped) > 3 and font.pointSizeF() > 13.0:
            font.setPointSizeF(font.pointSizeF() - 1.5)
            fm = QFontMetricsF(font)
            full_wrapped = self._wrap_text_lines(full_text, font, max_text_w)

        line_h = fm.height() * 1.28
        total_h = line_h * len(full_wrapped)
        top_y = max(44.0, (stage_h - total_h) * 0.52)

        # Cortar los renglones exactamente hasta _typed_chars para mantener layout estable (sin saltos de línea!)
        visible_budget = max(0, min(len(full_text), self._typed_chars))
        remaining = visible_budget
        cursor_x = w * 0.5
        cursor_y = top_y + fm.ascent()

        for row_idx, full_row in enumerate(full_wrapped):
            row_w = fm.horizontalAdvance(full_row)
            row_x = (w - row_w) * 0.5
            baseline_y = top_y + row_idx * line_h + fm.ascent()

            # Sombra fantasma sutil de guía (muy tenue) del renglón completo
            if not self._perf.is_low_resource:
                p.setFont(font)
                p.setPen(QColor(255, 255, 255, 18))
                p.drawText(QPointF(row_x, baseline_y), full_row)

            if remaining <= 0:
                continue

            take = min(len(full_row), remaining)
            visible_part = full_row[:take]
            remaining -= take
            # Descontar el espacio separador entre renglones envueltos
            if row_idx + 1 < len(full_wrapped) and remaining > 0:
                remaining -= 1

            is_tip_row = (remaining == 0)
            p.setFont(font)

            if is_tip_row and len(visible_part) >= 1 and pop_strength > 0.02:
                stable_part = visible_part[:-1]
                tip_char = visible_part[-1]
                stable_w = fm.horizontalAdvance(stable_part)
                tip_x = row_x + stable_w
                tip_dy = -4.0 * pop_strength

                # Parte estable
                if stable_part:
                    p.setPen(QColor(0, 0, 0, 195))
                    p.drawText(QPointF(row_x + 1.5, baseline_y + 2.0), stable_part)
                    p.setPen(QColor("#ffffff"))
                    p.drawText(QPointF(row_x, baseline_y), stable_part)

                # Carácter recién tecleado con rebote + halo de acento
                if not self._perf.is_low_resource:
                    glow_col = QColor(qc_accent.red(), qc_accent.green(), qc_accent.blue(), int(125 * pop_strength))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QBrush(glow_col))
                    char_w = max(8.0, fm.horizontalAdvance(tip_char))
                    p.drawEllipse(QPointF(tip_x + char_w * 0.5, baseline_y - fm.ascent() * 0.35 + tip_dy), char_w * 0.75, fm.ascent() * 0.65)

                p.setPen(QColor(0, 0, 0, 195))
                p.drawText(QPointF(tip_x + 1.5, baseline_y + 2.0 + tip_dy), tip_char)
                blended = QColor(
                    int(255 + (qc_accent.lighter(145).red() - 255) * pop_strength),
                    int(255 + (qc_accent.lighter(145).green() - 255) * pop_strength),
                    int(255 + (qc_accent.lighter(145).blue() - 255) * pop_strength),
                )
                p.setPen(blended)
                p.drawText(QPointF(tip_x, baseline_y + tip_dy), tip_char)
                cursor_x = tip_x + fm.horizontalAdvance(tip_char) + 4.0
                cursor_y = baseline_y
            else:
                p.setPen(QColor(0, 0, 0, 195))
                p.drawText(QPointF(row_x + 1.5, baseline_y + 2.0), visible_part)
                p.setPen(QColor("#ffffff"))
                p.drawText(QPointF(row_x, baseline_y), visible_part)
                if is_tip_row:
                    cursor_x = row_x + fm.horizontalAdvance(visible_part) + 4.0
                    cursor_y = baseline_y

        # Cursor neón animado pulsante
        cur_h = fm.ascent() * 1.05
        cur_top = cursor_y - fm.ascent() * 0.92
        cur_w = 3.2
        if not self._perf.is_low_resource:
            halo_c = QColor(qc_accent.red(), qc_accent.green(), qc_accent.blue(), int(95 * cursor_pulse))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(halo_c))
            p.drawRoundedRect(QRectF(cursor_x - 3.0, cur_top - 2.0, cur_w + 6.0, cur_h + 4.0), 4.0, 4.0)

        cur_col = QColor(qc_accent.red(), qc_accent.green(), qc_accent.blue(), int(255 * cursor_pulse))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(cur_col))
        p.drawRoundedRect(QRectF(cursor_x, cur_top, cur_w, cur_h), 1.6, 1.6)

        # Barra fina de progreso de escritura debajo del bloque
        bar_w = min(w - 84.0, 260.0)
        bar_x = (w - bar_w) * 0.5
        bar_y = min(stage_h - 8.0, top_y + total_h + 12.0)
        prog = min(1.0, visible_budget / float(max(1, len(full_text))))
        p.setBrush(QBrush(QColor(255, 255, 255, 28)))
        p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, 2.5), 1.2, 1.2)
        p.setBrush(QBrush(qc_accent))
        p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w * prog, 2.5), 1.2, 1.2)

        self._draw_footer(p, w, h, stage_h + 4.0, qc_accent)

    def _paint_essential_graphics(self, p: QPainter, w: float, h: float, qc_accent: QColor) -> None:
        """Estilo Essential Graphics: motion title editorial con barra de acento, máscara deslizante y regla animada."""
        full_text = self._current_line_text
        if not full_text:
            msg = self._status_message or (self._next_line_text if self._next_line_text else "♪ ...")
            p.setPen(QColor(255, 255, 255, 160))
            p.setFont(QFont(self._font_family, 13, QFont.Weight.DemiBold))
            p.drawText(QRectF(20, 20, w - 40, h - 40), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, msg)
            return

        t_raw = self._anim_progress
        t_rail = _ease_out_cubic(min(1.0, t_raw / 0.55))
        t_rule = _ease_out_cubic(max(0.0, min(1.0, (t_raw - 0.18) / 0.62)))
        t_sub = _ease_out_cubic(max(0.0, min(1.0, (t_raw - 0.25) / 0.75)))

        line_dur = max(500, self._line_end_ms - self._line_start_ms)
        line_prog = min(1.0, max(0.0, (self._last_pos_ms - self._line_start_ms) / float(line_dur)))

        # Tarjeta editorial flotante centrada
        card_w = min(w - 40.0, 560.0)
        card_x = (w - card_w) * 0.5
        inner_x = card_x + 24.0
        inner_w = max(140.0, card_w - 40.0)

        # Calcular tipografía principal limpia (moderna editorial)
        base_pt = max(15.0, min(25.0, card_w * 0.044, h * 0.095))
        font = QFont(self._font_family, int(base_pt), QFont.Weight.ExtraBold)
        fm = QFontMetricsF(font)
        wrapped = self._wrap_text_lines(full_text, font, inner_w)
        while len(wrapped) > 3 and font.pointSizeF() > 13.0:
            font.setPointSizeF(font.pointSizeF() - 1.5)
            fm = QFontMetricsF(font)
            wrapped = self._wrap_text_lines(full_text, font, inner_w)

        line_h = fm.height() * 1.18
        text_block_h = line_h * max(1, len(wrapped))
        has_sub = bool(self._current_romaji_text or self._current_sub_text)
        sub_h = (22.0 if self._current_romaji_text else 0.0) + (30.0 if self._current_sub_text else 0.0)
        card_h = min(h - 68.0, 34.0 + text_block_h + (16.0 + sub_h if has_sub else 12.0) + 14.0)
        card_y = max(36.0, (h - card_h) * 0.48)

        # Verso anterior arriba como contexto editorial tenue
        if self._prev_line_text and card_y > 32.0:
            p.save()
            p.setOpacity(0.32)
            p.setFont(QFont(self._font_family, 9, QFont.Weight.Medium))
            p.setPen(QColor(255, 255, 255, 210))
            p.drawText(
                QRectF(card_x + 12.0, card_y - 26.0, card_w - 24.0, 20.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine,
                self._prev_line_text,
            )
            p.restore()

        # Placa glass motion-graphics (borde izquierdo limpio + gradiente sutil)
        p.save()
        p.setOpacity(0.25 + 0.75 * t_rail)
        plate_rect = QRectF(card_x, card_y, card_w, card_h)
        grad = QLinearGradient(card_x, card_y, card_x + card_w, card_y)
        grad.setColorAt(0.0, QColor(12, 16, 28, 168))
        grad.setColorAt(0.75, QColor(12, 16, 28, 118))
        grad.setColorAt(1.0, QColor(12, 16, 28, 48))
        p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(plate_rect, 12.0, 12.0)

        # Barra de acento vertical animada (Accent Rail desplegándose desde el centro)
        rail_h = (card_h - 16.0) * t_rail
        rail_y = card_y + (card_h - rail_h) * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(qc_accent))
        p.drawRoundedRect(QRectF(card_x + 7.0, rail_y, 4.5, max(4.0, rail_h)), 2.2, 2.2)

        # Micro-etiqueta superior estilo Essential Graphics ("● VERSO 04")
        tag_y = card_y + 10.0
        p.setBrush(QBrush(qc_accent))
        p.drawEllipse(QPointF(inner_x + 3.5, tag_y + 6.5), 3.0, 3.0)
        f_tag = QFont(self._font_family, 8, QFont.Weight.Bold)
        f_tag.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.4)
        p.setFont(f_tag)
        p.setPen(qc_accent.lighter(140))
        verse_num = max(1, self._active_line_idx + 1)
        p.drawText(
            QRectF(inner_x + 12.0, tag_y, 160.0, 14.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"LYRIC • {verse_num:02d}",
        )
        p.restore()

        # Texto principal con Masked Slide-Up Reveal (stagger por renglón)
        text_top = card_y + 28.0
        for row_idx, row_txt in enumerate(wrapped):
            stagger = row_idx * 0.12
            row_t = _ease_out_cubic(max(0.0, min(1.0, (t_raw - stagger) / max(0.25, 0.72 - stagger * 0.5))))
            row_rect = QRectF(inner_x, text_top + row_idx * line_h, inner_w, line_h + 2.0)
            slide_y = (1.0 - row_t) * (line_h * 0.85)

            p.save()
            p.setClipRect(row_rect)
            p.setOpacity(max(0.05, row_t))
            p.setFont(font)
            baseline_y = row_rect.top() + fm.ascent() + slide_y
            p.setPen(QColor(0, 0, 0, 185))
            p.drawText(QPointF(inner_x + 1.5, baseline_y + 1.8), row_txt)
            p.setPen(QColor("#ffffff"))
            p.drawText(QPointF(inner_x, baseline_y), row_txt)
            p.restore()

        # Regla horizontal animada debajo del texto principal
        rule_y = text_top + text_block_h + 6.0
        rule_w = inner_w * t_rule
        p.setPen(Qt.PenStyle.NoPen)
        rule_grad = QLinearGradient(inner_x, rule_y, inner_x + max(1.0, rule_w), rule_y)
        rule_grad.setColorAt(0.0, qc_accent)
        rule_grad.setColorAt(1.0, QColor(qc_accent.red(), qc_accent.green(), qc_accent.blue(), 20))
        p.setBrush(QBrush(rule_grad))
        p.drawRoundedRect(QRectF(inner_x, rule_y, rule_w, 2.0), 1.0, 1.0)

        # Subtítulos (Romaji + Traducción) con masked reveal debajo de la regla
        cur_sub_y = rule_y + 6.0
        if self._current_romaji_text:
            r_rect = QRectF(inner_x, cur_sub_y, inner_w, 20.0)
            p.save()
            p.setClipRect(r_rect)
            p.setOpacity(t_sub)
            p.setFont(QFont(self._font_family, 10, QFont.Weight.DemiBold))
            p.setPen(QColor(255, 224, 130, 235))
            p.drawText(
                QRectF(inner_x, cur_sub_y + (1.0 - t_sub) * 14.0, inner_w, 20.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine,
                self._current_romaji_text,
            )
            p.restore()
            cur_sub_y += 20.0

        if self._current_sub_text:
            s_rect = QRectF(inner_x, cur_sub_y, inner_w, 28.0)
            p.save()
            p.setClipRect(s_rect)
            p.setOpacity(t_sub)
            f_sub = QFont(self._font_family, 11, QFont.Weight.Bold)
            f_sub.setItalic(True)
            p.setFont(f_sub)
            p.setPen(qc_accent.lighter(142))
            p.drawText(
                QRectF(inner_x, cur_sub_y + (1.0 - t_sub) * 16.0, inner_w, 28.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                self._current_sub_text,
            )
            p.restore()

        # Barra inferior de barrido de tiempo del verso actual
        bar_y = card_y + card_h - 3.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(255, 255, 255, 22)))
        p.drawRoundedRect(QRectF(card_x + 12.0, bar_y, card_w - 24.0, 2.5), 1.2, 1.2)
        p.setBrush(QBrush(qc_accent))
        p.drawRoundedRect(QRectF(card_x + 12.0, bar_y, (card_w - 24.0) * line_prog, 2.5), 1.2, 1.2)

        # Preview del siguiente verso debajo de la tarjeta
        if self._next_line_text and (card_y + card_h + 26.0) < h:
            p.setFont(QFont(self._font_family, 9, QFont.Weight.Medium))
            p.setPen(QColor(255, 255, 255, 118))
            p.drawText(
                QRectF(card_x + 12.0, card_y + card_h + 8.0, card_w - 24.0, 20.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine,
                f"▸ {self._next_line_text}",
            )

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        w = float(self.width())
        h = float(self.height())
        if w <= 10 or h <= 10:
            p.end()
            return

        pal = self._cover_palette or {}
        accent_hex = (pal.get("cover_accent") or self._accent_color or "#ff1744").split(";")[0].strip()
        qc_accent = QColor(accent_hex)
        if not qc_accent.isValid():
            qc_accent = QColor("#ff1744")

        # Contenedor cristal traslúcido muy sutil (permite apreciar el fondo/video detrás)
        c_bg = QColor(8, 11, 20, 62)
        c_border = QColor(255, 255, 255, 24)
        p.setPen(QPen(c_border, 1.0))
        p.setBrush(QBrush(c_bg))
        p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), 16.0, 16.0)

        if self._visual_style == "typewriter":
            self._paint_typewriter(p, w, h, qc_accent)
            p.end()
            return

        if self._visual_style == "essential":
            self._paint_essential_graphics(p, w, h, qc_accent)
            p.end()
            return

        if not self._current_beat_text:
            msg = self._status_message or (self._next_line_text if self._next_line_text else "♪ ...")
            p.setPen(QColor(255, 255, 255, 160))
            p.setFont(QFont(self._font_family, 13, QFont.Weight.DemiBold))
            p.drawText(QRectF(20, 20, w - 40, h - 40), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, msg)
            p.end()
            return

        t_raw = self._anim_progress
        t_ease = _ease_out_cubic(t_raw)
        t_back = _ease_out_back(t_raw)

        # Zona principal del golpe tipográfico
        has_footer = bool(self._current_sub_text or self._current_romaji_text or self._next_line_text)
        stage_h = h * (0.68 if has_footer else 0.84)
        cx = w * 0.5
        cy = stage_h * 0.54

        display_text = self._current_beat_text.upper()
        main_font = self._fit_font_for_text(display_text, w - 36.0, stage_h, self._font_family, QFont.Weight.Black)

        # 1. Capa trasera fantasma / eco tipográfico (inspirada en KARMA / CRAZY / FIRE)
        bg_word = (self._prev_beat_text or self._current_beat_text).upper()
        if bg_word and not self._perf.is_low_resource:
            bg_font = self._fit_font_for_text(bg_word, w * 0.96, stage_h * 1.18, self._font_family, QFont.Weight.Black)
            if self._current_style == "layered_echo":
                # Eco grande en contorno hueco estirado verticalmente detrás
                echo_pen = QPen(QColor(255, 255, 255, 95), 1.8)
                self._draw_path_text(
                    p, bg_word, bg_font, cx, cy,
                    fill_brush=None,
                    stroke_pen=echo_pen,
                    scale_x=1.08,
                    scale_y=1.32,
                    offset_y=-4.0 * (1.0 - t_ease),
                    opacity=0.60,
                )
            elif self._current_style == "hollow_outline":
                # Sutil halo acento detrás del contorno hueco
                ghost_brush = QBrush(QColor(qc_accent.red(), qc_accent.green(), qc_accent.blue(), 34))
                self._draw_path_text(
                    p, display_text, main_font, cx, cy,
                    fill_brush=ghost_brush,
                    stroke_pen=None,
                    scale_x=1.06 + (1.0 - t_ease) * 0.10,
                    scale_y=1.06 + (1.0 - t_ease) * 0.10,
                    opacity=0.85,
                )

        # 2. Golpe principal según el estilo activo del ciclo
        if self._current_style == "solid_slam":
            # Sólido blanco gigante con impacto slam (1.24 -> 1.0)
            sc = 1.0 + (1.0 - t_ease) * 0.24
            # Sombra nítida de corte
            self._draw_path_text(
                p, display_text, main_font, cx, cy,
                fill_brush=QBrush(QColor(0, 0, 0, 175)),
                stroke_pen=None,
                scale_x=sc, scale_y=sc,
                offset_x=2.0, offset_y=4.0,
                opacity=t_ease,
            )
            self._draw_path_text(
                p, display_text, main_font, cx, cy,
                fill_brush=QBrush(QColor("#ffffff")),
                stroke_pen=None,
                scale_x=sc, scale_y=sc,
                opacity=min(1.0, 0.35 + 0.65 * t_ease),
            )

        elif self._current_style == "hollow_outline":
            # Contorno hueco gigante (transparente por dentro — se ve el video/portada!)
            sc = 0.86 + 0.14 * t_back
            stroke_w = max(1.6, min(3.2, main_font.pointSizeF() * 0.036))
            # Sombra sutil del contorno para legibilidad sobre fondos claros
            self._draw_path_text(
                p, display_text, main_font, cx, cy,
                fill_brush=None,
                stroke_pen=QPen(QColor(0, 0, 0, 170), stroke_w + 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin),
                scale_x=sc, scale_y=sc,
                offset_y=2.0,
                opacity=t_ease,
            )
            self._draw_path_text(
                p, display_text, main_font, cx, cy,
                fill_brush=None,
                stroke_pen=QPen(QColor("#ffffff"), stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin),
                scale_x=sc, scale_y=sc,
                opacity=min(1.0, 0.30 + 0.70 * t_ease),
            )

        elif self._current_style == "layered_echo":
            # Deslizamiento vertical nítido sólido encima del eco hueco
            sc = 0.94 + 0.06 * t_back
            dy = (1.0 - t_ease) * 26.0
            self._draw_path_text(
                p, display_text, main_font, cx, cy,
                fill_brush=QBrush(QColor(0, 0, 0, 185)),
                stroke_pen=None,
                scale_x=sc, scale_y=sc,
                offset_x=2.0, offset_y=dy + 3.0,
                opacity=t_ease,
            )
            self._draw_path_text(
                p, display_text, main_font, cx, cy,
                fill_brush=QBrush(QColor("#ffffff")),
                stroke_pen=None,
                scale_x=sc, scale_y=sc,
                offset_y=dy,
                opacity=min(1.0, 0.30 + 0.70 * t_ease),
            )

        else:  # accent_split
            # Entrada lateral rápida con relleno blanco + contorno brillante en color acento
            sc = 0.92 + 0.08 * t_back
            dx = (1.0 - t_ease) * (-34.0 if (self._beat_serial % 2 == 0) else 34.0)
            stroke_w = max(1.4, min(2.6, main_font.pointSizeF() * 0.028))
            self._draw_path_text(
                p, display_text, main_font, cx, cy,
                fill_brush=QBrush(QColor(qc_accent.red(), qc_accent.green(), qc_accent.blue(), 190)),
                stroke_pen=None,
                scale_x=sc, scale_y=sc,
                offset_x=dx + 3.0, offset_y=3.0,
                opacity=0.85 * t_ease,
            )
            self._draw_path_text(
                p, display_text, main_font, cx, cy,
                fill_brush=QBrush(QColor("#ffffff")),
                stroke_pen=QPen(qc_accent, stroke_w * 0.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin),
                scale_x=sc, scale_y=sc,
                offset_x=dx,
                opacity=min(1.0, 0.35 + 0.65 * t_ease),
            )

        # 3. Pie limpio: Romaji + Traducción + Preview sutil de la siguiente línea
        footer_y = stage_h + 4.0
        if self._current_romaji_text:
            f_rom = QFont(self._font_family, 11, QFont.Weight.DemiBold)
            p.setFont(f_rom)
            p.setPen(QColor(255, 224, 130, 225))
            p.drawText(
                QRectF(24.0, footer_y, w - 48.0, 24.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
                self._current_romaji_text,
            )
            footer_y += 24.0

        if self._current_sub_text:
            f_sub = QFont(self._font_family, 12, QFont.Weight.Bold)
            f_sub.setItalic(True)
            p.setFont(f_sub)
            p.setPen(QColor(0, 0, 0, 190))
            p.drawText(
                QRectF(25.0, footer_y + 1.0, w - 48.0, 36.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._current_sub_text,
            )
            p.setPen(qc_accent.lighter(135))
            p.drawText(
                QRectF(24.0, footer_y, w - 48.0, 36.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._current_sub_text,
            )
            footer_y += 38.0

        if self._next_line_text and footer_y < h - 18.0:
            f_next = QFont(self._font_family, 10, QFont.Weight.Medium)
            p.setFont(f_next)
            p.setPen(QColor(255, 255, 255, 110))
            p.drawText(
                QRectF(28.0, h - 30.0, w - 56.0, 22.0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
                self._next_line_text,
            )

        p.end()
