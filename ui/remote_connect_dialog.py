from __future__ import annotations

from typing import Any, List, Optional

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class RemoteConnectDialog(QDialog):
    """Diálogo estilo Spotify Connect para vincular el teléfono (QR, PIN, Wi-Fi auto-discovery y Handoff)."""

    def __init__(
        self,
        remote_server: Any,
        accent_color: str = "#ff1744",
        font_family: str = "Sans Serif",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.remote_server = remote_server
        self.accent_color = accent_color or "#ff1744"
        self.font_family = font_family or "Sans Serif"

        self.setWindowTitle("Conectar Teléfono — Spotify Connect")
        self.setMinimumWidth(460)
        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: #0b0d14;
                color: #f5f5f7;
                font-family: "{self.font_family}", "Sans Serif";
            }}
            QFrame#Card {{
                background-color: rgba(20, 24, 38, 0.92);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 14px;
            }}
            QLabel#Title {{
                font-size: 18px;
                font-weight: 800;
                color: #ffffff;
            }}
            QLabel#Subtitle {{
                font-size: 12px;
                color: #a0a6ba;
            }}
            QLabel#PinBadge {{
                font-size: 26px;
                font-weight: 900;
                letter-spacing: 6px;
                color: {self.accent_color};
                background-color: rgba(255, 255, 255, 0.05);
                border: 1px solid {self.accent_color};
                border-radius: 10px;
                padding: 8px 16px;
            }}
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.08);
                color: #ffffff;
                border: 1px solid rgba(255, 255, 255, 0.2);
                border-radius: 10px;
                padding: 8px 14px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.16);
                border-color: {self.accent_color};
            }}
            QPushButton#PrimaryBtn {{
                background-color: {self.accent_color};
                border: 1px solid {self.accent_color};
                color: #ffffff;
            }}
            QPushButton#PrimaryBtn:hover {{
                background-color: #ff4569;
            }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # Header
        lbl_title = QLabel("📱 Conectar Teléfono (reproductor.tlfno)")
        lbl_title.setObjectName("Title")
        root.addWidget(lbl_title)

        lbl_sub = QLabel(
            "Escanea el QR, usa el autodescubrimiento Wi-Fi o ingresa IP + PIN en tu teléfono."
        )
        lbl_sub.setObjectName("Subtitle")
        lbl_sub.setWordWrap(True)
        root.addWidget(lbl_sub)

        # QR + Connection Details Card
        card = QFrame()
        card.setObjectName("Card")
        card_layout = QHBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(18)

        self.qr_label = QLabel()
        self.qr_label.setFixedSize(190, 190)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setStyleSheet(
            "background: #ffffff; border-radius: 12px; padding: 6px; color: #111;"
        )
        card_layout.addWidget(self.qr_label)

        info_col = QVBoxLayout()
        info_col.setSpacing(8)

        self.lbl_status = QLabel()
        self.lbl_status.setWordWrap(True)
        info_col.addWidget(self.lbl_status)

        self.lbl_addr = QLabel()
        self.lbl_addr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_addr.setStyleSheet("font-size: 13px; font-weight: 700; color: #e2e8f0;")
        info_col.addWidget(self.lbl_addr)

        lbl_pin_hint = QLabel("PIN de emparejamiento:")
        lbl_pin_hint.setObjectName("Subtitle")
        info_col.addWidget(lbl_pin_hint)

        self.lbl_pin = QLabel()
        self.lbl_pin.setObjectName("PinBadge")
        self.lbl_pin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_pin.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info_col.addWidget(self.lbl_pin)

        self.btn_regen_pin = QPushButton("🔄 Nuevo PIN / QR")
        self.btn_regen_pin.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_regen_pin.clicked.connect(self._on_regen_pin)
        info_col.addWidget(self.btn_regen_pin)

        info_col.addStretch()
        card_layout.addLayout(info_col, 1)
        root.addWidget(card)

        # Connected devices & Handoff Card
        dev_card = QFrame()
        dev_card.setObjectName("Card")
        dev_layout = QVBoxLayout(dev_card)
        dev_layout.setContentsMargins(16, 12, 16, 12)
        dev_layout.setSpacing(8)

        self.lbl_clients = QLabel()
        self.lbl_clients.setWordWrap(True)
        self.lbl_clients.setStyleSheet("font-size: 13px; color: #dbe2f0;")
        dev_layout.addWidget(self.lbl_clients)

        btn_row = QHBoxLayout()
        self.btn_output_pc = QPushButton("🖥️ Sonar en esta PC")
        self.btn_output_pc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_output_pc.clicked.connect(self._on_output_pc)
        btn_row.addWidget(self.btn_output_pc)

        self.btn_handoff = QPushButton("📲 Sonar en teléfono")
        self.btn_handoff.setObjectName("PrimaryBtn")
        self.btn_handoff.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_handoff.clicked.connect(self._on_handoff_to_phone)
        btn_row.addWidget(self.btn_handoff)

        self.btn_revoke = QPushButton("🔒 Desvincular")
        self.btn_revoke.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_revoke.clicked.connect(self._on_revoke_all)
        btn_row.addWidget(self.btn_revoke)
        dev_layout.addLayout(btn_row)

        root.addWidget(dev_card)

        # Close row
        close_row = QHBoxLayout()
        close_row.addStretch()
        btn_close = QPushButton("Cerrar")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)
        close_row.addWidget(btn_close)
        root.addLayout(close_row)

        if self.remote_server:
            self.remote_server.clients_changed.connect(self._update_clients_ui)
            self.remote_server.pin_changed.connect(self._on_pin_changed)
            self.remote_server.status_changed.connect(self._on_status_changed)
            if hasattr(self.remote_server, "active_output_changed"):
                self.remote_server.active_output_changed.connect(self._on_active_output_changed)

        self._refresh_all(defer_qr_if_uncached=True)

    def _on_pin_changed(self, _pin: str) -> None:
        self._refresh_all(defer_qr_if_uncached=False)

    def _on_status_changed(self, _ok: bool, _msg: str) -> None:
        self._refresh_all(defer_qr_if_uncached=False)

    def _on_active_output_changed(self, _out: str) -> None:
        if self.remote_server:
            self._update_clients_ui(self.remote_server.get_connected_clients())

    def done(self, result: int) -> None:
        if self.remote_server:
            for sig_name, slot in (
                ("clients_changed", self._update_clients_ui),
                ("pin_changed", self._on_pin_changed),
                ("status_changed", self._on_status_changed),
                ("active_output_changed", self._on_active_output_changed),
            ):
                sig = getattr(self.remote_server, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect(slot)
                    except Exception:
                        pass
        super().done(result)

    def _apply_qr_bytes(self, png_bytes: Optional[bytes]) -> None:
        if png_bytes:
            pix = QPixmap()
            pix.loadFromData(png_bytes, "PNG")
            self.qr_label.setPixmap(
                pix.scaled(
                    178,
                    178,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            self.qr_label.setText("Instala 'qrcode'\npara ver QR")

    def _render_qr_deferred(self) -> None:
        if not self.remote_server:
            return
        png_bytes = self.remote_server.generate_qr_png_bytes()
        self._apply_qr_bytes(png_bytes)

    def _refresh_all(self, defer_qr_if_uncached: bool = False) -> None:
        if not self.remote_server:
            self.lbl_status.setText("🔴 Servidor remoto no inicializado")
            return

        if not self.remote_server.is_running:
            self.remote_server.start()

        ip = self.remote_server.get_lan_ip()
        port = self.remote_server.port
        self.lbl_status.setText(
            "🟢 Servidor activo (Wi-Fi Auto-Discovery + WebSocket)"
            if self.remote_server.is_running
            else "🟡 Iniciando servidor..."
        )
        self.lbl_addr.setText(f"IP: {ip}   •   Puerto: {port}")
        self.lbl_pin.setText(self.remote_server.pin)

        cached_qr = getattr(self.remote_server, "_cached_qr_png", None)
        if defer_qr_if_uncached and not cached_qr:
            self.qr_label.setText("Generando QR...")
            QTimer.singleShot(15, lambda: self._render_qr_deferred() if not sip.isdeleted(self) else None)
        else:
            png_bytes = self.remote_server.generate_qr_png_bytes()
            self._apply_qr_bytes(png_bytes)

        self._update_clients_ui(self.remote_server.get_connected_clients())

    def _update_clients_ui(self, clients: List[dict]) -> None:
        paired_count = len(self.remote_server.get_paired_devices()) if self.remote_server else 0
        active_out = getattr(self.remote_server, "active_output_device", "pc") if self.remote_server else "pc"
        if clients:
            names = ", ".join(c.get("device_name", "Teléfono") for c in clients)
            out_label = "🖥️ Esta PC" if active_out == "pc" else f"📱 {next((c.get('device_name', 'Teléfono') for c in clients if c.get('device_id') == active_out), 'Teléfono')}"
            self.lbl_clients.setText(
                f"🟢 Conectado ahora ({len(clients)}): {names}\n"
                f"Salida activa: {out_label}   •   Vinculados: {paired_count}"
            )
            self.btn_handoff.setEnabled(True)
            self.btn_output_pc.setEnabled(True)
        else:
            self.lbl_clients.setText(
                f"⚪ Ningún teléfono conectado en vivo.\n"
                f"Salida activa: 🖥️ Esta PC   •   Vinculados: {paired_count}"
            )
            self.btn_handoff.setEnabled(False)
            self.btn_output_pc.setEnabled(False)

    def _on_output_pc(self) -> None:
        if self.remote_server:
            self.remote_server.set_active_output_device("pc", send_handoff=False)

    def _on_regen_pin(self) -> None:
        if self.remote_server:
            # regenerate_pin() ya emite pin_changed -> _refresh_all()
            self.remote_server.regenerate_pin()

    def _on_handoff_to_phone(self) -> None:
        if self.remote_server:
            clients = self.remote_server.get_connected_clients()
            target_id = clients[0].get("device_id", "") if clients else ""
            self.remote_server.set_active_output_device(target_id, send_handoff=True)

    def _on_revoke_all(self) -> None:
        if self.remote_server:
            self.remote_server.revoke_all_devices()
            self._refresh_all()
