import ctypes
import ctypes.util
import os
import sys
import traceback

os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"] = ""
os.environ["QT_FFMPEG_ENCODING_HW_DEVICE_TYPES"] = ""
os.environ["QT_LOGGING_RULES"] = "qt.gui.icc*=false;qt.gui.image*=false;qt.multimedia*=false;*.debug=false"

# En Windows NO se debe forzar QT_QPA_PLATFORM=xcb; Qt usa el backend nativo "windows".
if sys.platform == "win32" and os.environ.get("QT_QPA_PLATFORM") == "xcb":
    os.environ.pop("QT_QPA_PLATFORM", None)

# Identificador AppUserModelID para agrupar icono y notificaciones correctamente en la barra de tareas de Windows
if sys.platform == "win32":
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CustomTools.CustomMusicPlayer.Desktop")
    except Exception:
        pass

# Silenciar advertencias de bajo nivel de FFmpeg si avutil está presente en el entorno
try:
    _av_lib = ctypes.util.find_library("avutil")
    if _av_lib:
        _avutil = ctypes.CDLL(_av_lib)
        if hasattr(_avutil, "av_log_set_level"):
            _avutil.av_log_set_level(16)  # AV_LOG_ERROR
except Exception:
    pass

from PyQt6.QtCore import qInstallMessageHandler


def qt_message_handler(mode, context, message):
    if any(
        k in message
        for k in (
            "fromIccProfile",
            "QFFmpeg",
            "wildcard call disconnects",
            "qt.multimedia",
            "Could not read mimetype",
            "Could not open media",
        )
    ):
        return
    sys.stderr.write(f"{message}\n")


qInstallMessageHandler(qt_message_handler)


def global_exception_handler(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    sys.stderr.write("".join(traceback.format_exception(exc_type, exc_value, exc_traceback)))


sys.excepthook = global_exception_handler

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from config_manager import get_config_manager
from audio_engine import AudioEngine
from ui.player_widget import FloatingMusicPlayer
from ui.unified_mode_menu import install as install_unified_mode_menu
from ui.styles import NORMAL_HEIGHT, COMPACT_HEIGHT


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Custom Floating Music Player")
    app.setOrganizationName("CustomTools")

    # Configurar icono de la aplicación (prioriza .ico en Windows con fallback a .png)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    icon_ico = os.path.join(base_dir, "assets", "icon.ico")
    icon_png = os.path.join(base_dir, "assets", "icon.png")
    app_icon = None
    if os.path.exists(icon_ico):
        app_icon = QIcon(icon_ico)
    elif os.path.exists(icon_png):
        app_icon = QIcon(icon_png)
    if app_icon is not None:
        app.setWindowIcon(app_icon)

    # Configuración y Persistencia
    config = get_config_manager()

    # Motor de Audio Nativo Local
    audio_engine = AudioEngine(config=config)

    # Ventana flotante
    player_widget = FloatingMusicPlayer(audio_engine=audio_engine, config=config)
    if app_icon is not None:
        player_widget.setWindowIcon(app_icon)
    install_unified_mode_menu(player_widget)

    # Servidor de Medios Windows (SMTC)
    media_server = None
    if sys.platform == "win32":
        try:
            from win_media_client import WindowsMediaServer
            media_server = WindowsMediaServer(audio_engine=audio_engine, window=player_widget)
        except Exception as e:
            print(f"[Main] Error inicializando WindowsMediaServer: {e}")
    player_widget.media_server = media_server

    # Servidor Remoto tipo Spotify Connect (HTTP + WebSocket + mDNS + UDP LAN)
    remote_server = None
    try:
        from remote_server import RemoteConnectServer
        remote_server = RemoteConnectServer(audio_engine=audio_engine, config=config, window=player_widget)
        player_widget.remote_server = remote_server
        if config.get("remote_enabled", True):
            remote_server.start()
    except Exception as e:
        print(f"[Main] Error inicializando RemoteConnectServer: {e}")

    # Limpieza al cerrar la aplicación
    def _cleanup():
        if remote_server and hasattr(remote_server, "shutdown"):
            try:
                remote_server.shutdown()
            except Exception:
                pass
        if media_server and hasattr(media_server, "shutdown"):
            try:
                media_server.shutdown()
            except Exception:
                pass
        audio_engine.shutdown()
        try:
            config.flush()
        except Exception:
            pass

    app.aboutToQuit.connect(_cleanup)

    if player_widget.view_mode == "expanded":
        player_widget.showMaximized()
    else:
        # Restaurar posición guardada o colocar en la parte inferior izquierda por defecto
        mode = player_widget.view_mode
        prefix = "compact" if mode == "compact" else "normal"
        user_moved = bool(config.get(f"{prefix}_user_moved", False))
        saved_x = config.get(f"{prefix}_pos_x") if user_moved else None
        saved_y = config.get(f"{prefix}_pos_y") if user_moved else None

        screen_geometry = app.primaryScreen().availableGeometry()
        h = COMPACT_HEIGHT if mode == "compact" else NORMAL_HEIGHT
        default_x = screen_geometry.x() + 40
        default_y = screen_geometry.y() + screen_geometry.height() - h - 40

        if saved_x is not None and saved_y is not None and not (saved_x == 0 and saved_y == 0):
            player_widget.move(saved_x, saved_y)
        else:
            player_widget.move(default_x, default_y)

        player_widget.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
