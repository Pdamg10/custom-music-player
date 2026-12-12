from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import QWidget
from performance_profile import get_performance_profile


class MarqueeLabel(QWidget):
    def __init__(self, text="", font=None, color_str="#ffffff", parent=None):
        super().__init__(parent)
        prof = get_performance_profile()
        self._text = text
        self._color_str = color_str
        self._offset = 0
        self._scroll_speed = prof.marquee_step_px
        self._base_interval_ms = prof.marquee_interval_ms
        self._suspended = False
        self._throttled = False
        self._text_width = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.setInterval(self._base_interval_ms)

        if font:
            self.setFont(font)

        self.setText(text)

    def set_suspended(self, suspended: bool) -> None:
        self._suspended = bool(suspended)
        self._sync_timer_state()

    def set_throttled(self, throttled: bool) -> None:
        self._throttled = bool(throttled)
        target_interval = max(self._base_interval_ms * 2, 100) if self._throttled else self._base_interval_ms
        if self._timer.interval() != target_interval:
            self._timer.setInterval(target_interval)

    def _sync_timer_state(self) -> None:
        should_run = (
            not self._suspended
            and self.isVisible()
            and self._text_width > self.width()
            and self.width() > 0
        )
        if should_run:
            if not self._timer.isActive():
                self._timer.start()
        else:
            if self._timer.isActive():
                self._timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer_state()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def setFont(self, font: QFont):
        super().setFont(font)
        if hasattr(self, '_timer'):
            self._update_text_width()
        self.update()

    def setText(self, text: str):
        self._text = text
        self.setToolTip(text)
        self._offset = 0
        self._update_text_width()
        self.update()

    def set_color(self, color_str: str, shadow_color_str: str = ""):
        from ui.icon_manager import parse_color
        clean = color_str.split(';')[0].strip() if color_str else "#ffffff"
        if "color:" in clean:
            clean = clean.split("color:")[1].strip()
        c = parse_color(clean)
        self._color_str = c.name()
        self._text_qcolor = c
        if shadow_color_str:
            sc = parse_color(shadow_color_str)
            self._shadow_color = sc if sc.isValid() else None
        else:
            self._shadow_color = None
        if self._shadow_color and self._shadow_color.isValid():
            self._resolved_shadow_qcolor = self._shadow_color
        else:
            lum = (0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()) / 255.0
            self._resolved_shadow_qcolor = QColor(255, 255, 255, 200) if lum < 0.45 else QColor(0, 0, 0, 220)
        self.update()

    def text(self) -> str:
        return self._text

    def _update_text_width(self):
        metrics = QFontMetrics(self.font())
        self._text_width = metrics.horizontalAdvance(self._text)
        self._font_ascent = metrics.ascent()
        self._font_descent = metrics.descent()
        if self._text_width <= self.width() or self.width() <= 0:
            self._offset = 0
        self._sync_timer_state()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_text_width()

    def _on_tick(self):
        if self._suspended or not self.isVisible():
            self._timer.stop()
            return
        if self._text_width <= self.width():
            self._offset = 0
            self._timer.stop()
            self.update()
            return

        # Scroll continuo con espacio
        spacing = 40
        total_cycle = max(1, self._text_width + spacing)
        self._offset = (self._offset + self._scroll_speed) % total_cycle
        self.update()

    def paintEvent(self, event):
        if self.width() <= 0 or self.height() <= 0 or not self._text:
            return
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if not hasattr(self, "_font_ascent"):
            metrics = QFontMetrics(self.font())
            self._font_ascent = metrics.ascent()
            self._font_descent = metrics.descent()
        y = (self.height() + self._font_ascent - self._font_descent) // 2

        c = getattr(self, "_text_qcolor", None)
        if c is None or not c.isValid():
            clean = self._color_str.split(';')[0].strip() if self._color_str else "#ffffff"
            c = QColor(clean)
            if not c.isValid():
                c = QColor("#ffffff")
            self._text_qcolor = c

        shadow_color = getattr(self, "_resolved_shadow_qcolor", None)
        if shadow_color is None or not shadow_color.isValid():
            if hasattr(self, '_shadow_color') and self._shadow_color and self._shadow_color.isValid():
                shadow_color = self._shadow_color
            else:
                lum = (0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()) / 255.0
                shadow_color = QColor(255, 255, 255, 200) if lum < 0.45 else QColor(0, 0, 0, 220)
            self._resolved_shadow_qcolor = shadow_color

        if self._text_width <= self.width():
            # Texto centrado estático con sombra proyectada de alto contraste
            x = max(0, (self.width() - self._text_width) // 2)
            painter.setPen(shadow_color)
            painter.drawText(x + 1, y + 1, self._text)
            painter.setPen(c)
            painter.drawText(x, y, self._text)
        else:
            # Texto desplazable en marquesina con sombra de alto contraste
            spacing = 40
            x1 = int(-self._offset)
            x2 = int(x1 + self._text_width + spacing)

            # Sombra
            painter.setPen(shadow_color)
            painter.drawText(x1 + 1, y + 1, self._text)
            painter.drawText(x2 + 1, y + 1, self._text)

            # Texto frontal
            painter.setPen(c)
            painter.drawText(x1, y, self._text)
            painter.drawText(x2, y, self._text)
