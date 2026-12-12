"""Detección automática de hardware y perfil adaptativo de rendimiento.

Clasifica automáticamente el equipo en tres niveles ('low', 'balanced', 'high')
según núcleos de CPU y memoria RAM total sin requerir dependencias externas,
permitiendo que la app escale FPS, resolución de carátulas/video, caché en RAM
y efectos gráficos de forma transparente hasta en equipos de bajos recursos.
"""

from dataclasses import dataclass
import os
import subprocess
import sys
from typing import Optional, Tuple


def _detect_total_ram_mb() -> int:
    """Detecta la RAM física total en MB de forma multiplataforma y rápida (<1 ms)."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            return max(512, int(parts[1]) // 1024)
        elif sys.platform == "win32":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return max(512, int(stat.ullTotalPhys // (1024 * 1024)))
        elif sys.platform == "darwin":
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], timeout=1.0).decode().strip()
            return max(512, int(out) // (1024 * 1024))
    except Exception:
        pass
    return 4096


def _detect_cpu_cores() -> int:
    try:
        cores = os.cpu_count()
        if cores and cores > 0:
            return int(cores)
    except Exception:
        pass
    return 2


def _classify_tier(cpu_cores: int, total_ram_mb: int) -> str:
    env_override = (os.environ.get("CMP_PERF_TIER") or "").strip().lower()
    if env_override in ("low", "balanced", "high"):
        return env_override

    # Equipos de bajos recursos: <=2 hilos, <=4 GB RAM, o <=4 hilos con <=6 GB RAM
    if cpu_cores <= 2 or total_ram_mb <= 4200 or (cpu_cores <= 4 and total_ram_mb <= 6200):
        return "low"
    # Equipos de gama media: <=4 hilos o <=9 GB RAM
    if cpu_cores <= 4 or total_ram_mb <= 9200:
        return "balanced"
    return "high"


@dataclass(frozen=True)
class PerformanceProfile:
    tier: str  # 'low' | 'balanced' | 'high'
    cpu_cores: int
    total_ram_mb: int

    # Intervalos de timers visuales (ms)
    visualizer_interval_ms: int
    visualizer_bg_interval_ms: int
    expanded_anim_interval_ms: int
    expanded_anim_bg_interval_ms: int
    marquee_interval_ms: int
    marquee_step_px: int
    fade_interval_ms: int
    fade_step: float

    # Video / GIF / Imágenes
    video_frame_min_interval: float
    video_frame_bg_min_interval: float
    video_max_dim: int
    video_proxy_max_dim: int
    video_proxy_fps: int
    ffmpeg_proxy_threads: int
    expanded_art_max_size: Tuple[int, int]
    normal_art_size: Tuple[int, int]
    compact_art_size: Tuple[int, int]

    # Caché en memoria
    pixmap_cache_max: int
    rounded_cache_max: int
    color_cache_max: int

    # Efectos y debounce
    enable_lyrics_active_shadow: bool
    enable_shockwaves: bool
    enable_full_bleed_pulse: bool
    radial_bar_count: int
    track_art_debounce_ms: int

    @property
    def is_low_resource(self) -> bool:
        return self.tier == "low"

    @property
    def is_high_resource(self) -> bool:
        return self.tier == "high"


def _build_profile() -> PerformanceProfile:
    cores = _detect_cpu_cores()
    ram_mb = _detect_total_ram_mb()
    tier = _classify_tier(cores, ram_mb)

    if tier == "low":
        return PerformanceProfile(
            tier="low",
            cpu_cores=cores,
            total_ram_mb=ram_mb,
            visualizer_interval_ms=66,       # ~15 FPS
            visualizer_bg_interval_ms=125,   # ~8 FPS si flotante sin foco
            expanded_anim_interval_ms=66,    # ~15 FPS
            expanded_anim_bg_interval_ms=125,
            marquee_interval_ms=80,          # 12.5 FPS
            marquee_step_px=2,
            fade_interval_ms=40,
            fade_step=0.08,
            video_frame_min_interval=0.066,  # ~15 FPS
            video_frame_bg_min_interval=0.125,
            video_max_dim=480,
            video_proxy_max_dim=640,
            video_proxy_fps=20,
            ffmpeg_proxy_threads=1,
            expanded_art_max_size=(640, 420),
            normal_art_size=(200, 200),
            compact_art_size=(180, 180),
            pixmap_cache_max=90,
            rounded_cache_max=90,
            color_cache_max=80,
            enable_lyrics_active_shadow=False,
            enable_shockwaves=False,
            enable_full_bleed_pulse=False,
            radial_bar_count=48,
            track_art_debounce_ms=120,
        )

    if tier == "balanced":
        return PerformanceProfile(
            tier="balanced",
            cpu_cores=cores,
            total_ram_mb=ram_mb,
            visualizer_interval_ms=42,       # ~24 FPS
            visualizer_bg_interval_ms=85,    # ~12 FPS si flotante sin foco
            expanded_anim_interval_ms=42,    # ~24 FPS
            expanded_anim_bg_interval_ms=85,
            marquee_interval_ms=50,          # 20 FPS
            marquee_step_px=1,
            fade_interval_ms=25,
            fade_step=0.05,
            video_frame_min_interval=0.045,  # ~22 FPS
            video_frame_bg_min_interval=0.090,
            video_max_dim=720,
            video_proxy_max_dim=720,
            video_proxy_fps=24,
            ffmpeg_proxy_threads=2,
            expanded_art_max_size=(960, 620),
            normal_art_size=(240, 240),
            compact_art_size=(210, 210),
            pixmap_cache_max=160,
            rounded_cache_max=160,
            color_cache_max=120,
            enable_lyrics_active_shadow=True,
            enable_shockwaves=True,
            enable_full_bleed_pulse=True,
            radial_bar_count=60,
            track_art_debounce_ms=90,
        )

    return PerformanceProfile(
        tier="high",
        cpu_cores=cores,
        total_ram_mb=ram_mb,
        visualizer_interval_ms=35,           # ~28 FPS
        visualizer_bg_interval_ms=75,        # ~13 FPS si flotante sin foco
        expanded_anim_interval_ms=33,        # ~30 FPS
        expanded_anim_bg_interval_ms=75,
        marquee_interval_ms=40,              # 25 FPS
        marquee_step_px=1,
        fade_interval_ms=20,
        fade_step=0.04,
        video_frame_min_interval=0.040,      # 25 FPS
        video_frame_bg_min_interval=0.080,
        video_max_dim=960,
        video_proxy_max_dim=854,
        video_proxy_fps=30,
        ffmpeg_proxy_threads=2,              # Máx 2 hilos con nice bajo para no competir con juegos
        expanded_art_max_size=(1200, 760),
        normal_art_size=(250, 250),
        compact_art_size=(220, 220),
        pixmap_cache_max=220,
        rounded_cache_max=220,
        color_cache_max=150,
        enable_lyrics_active_shadow=True,
        enable_shockwaves=True,
        enable_full_bleed_pulse=True,
        radial_bar_count=72,
        track_art_debounce_ms=75,
    )


_PROFILE_INSTANCE: Optional[PerformanceProfile] = None


def get_performance_profile() -> PerformanceProfile:
    """Retorna la instancia singleton del perfil de rendimiento auto-detectado."""
    global _PROFILE_INSTANCE
    if _PROFILE_INSTANCE is None:
        _PROFILE_INSTANCE = _build_profile()
    return _PROFILE_INSTANCE
