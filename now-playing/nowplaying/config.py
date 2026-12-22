"""Configuración. Todo tiene un valor por defecto razonable; se puede
sobreescribir con un archivo TOML (ver config.example.toml)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path


@dataclass
class AudioConfig:
    device: str | int | None = None  # None = micrófono por defecto del sistema
    samplerate: int = 44100
    channels: int = 1
    buffer_seconds: float = 30.0  # audio que se guarda siempre en memoria
    block_seconds: float = 0.1


@dataclass
class EngineConfig:
    tick_seconds: float = 0.2
    # Nivel (dBFS) por debajo del cual consideramos que hay silencio.
    # Usá `python -m nowplaying levels` para calibrarlo con tu equipo.
    silence_db: float = -50.0
    # Silencio relativo: si el nivel cae esta cantidad de dB por debajo del
    # volumen al que venía sonando la música, cuenta como silencio aunque el
    # ruido de la habitación esté por encima de silence_db.
    relative_drop_db: float = 15.0
    # ...y además tiene que quedar a menos de estos dB del ruido de fondo de
    # la habitación (así un pasaje suave de un tema no cuenta como silencio).
    floor_margin_db: float = 6.0
    # En reposo con ruido de fondo: arrancar a buscar cuando el nivel sube
    # esta cantidad de dB sobre ese ruido (y se sostiene 1 s).
    onset_rise_db: float = 8.0
    # Sin tema en pantalla: si no reconoce nada en este tiempo, deja de buscar
    # y vuelve al reloj. (Con un tema en pantalla solo deja de buscar.)
    give_up_after: float = 45.0
    # ...y además tiene que haber recibido esta cantidad de respuestas reales
    # "no lo conozco" de Shazam (si Shazam está bloqueado, no se rinde).
    give_up_misses: int = 2
    # Con un tema en pantalla que no se puede volver a confirmar y sin silencio
    # (p.ej. después del tema sigue la tele): sacarlo tras este tiempo. Si se
    # conoce la duración, lo saca antes: 15 s después del final previsto.
    lost_after: float = 180.0
    # En reposo pero con sonido que no es el ruido de la habitación (música
    # que sigue después de un tema no reconocido): reintentar cada N s.
    idle_probe_every: float = 30.0
    # Silencio mínimo para considerar que terminó un tema (surco entre temas).
    gap_seconds: float = 1.5
    # Silencio tras el cual la pantalla deja el tema y pasa al reloj. Más que
    # la pausa entre temas de un vinilo (2-4 s) para que no parpadee.
    idle_after: float = 8.0
    # Cuándo disparar intentos (segundos después de detectar música). Los
    # intentos se superponen: el primero que acierta gana.
    attempt_at: tuple[float, ...] = (5.0, 10.0, 16.0)
    retry_every: float = 6.0  # si ninguno acertó, reintentar cada N s
    slow_retry_after: float = 60.0  # tras N s sin acierto, reintentar más lento
    slow_retry_every: float = 20.0
    min_window: float = 3.0
    max_window: float = 12.0  # Shazam no devuelve nada con ventanas >= 15 s
    # Con un tema identificado: verificación periódica (para CD/streaming sin
    # silencios entre temas).
    verify_every: float = 60.0
    verify_window: float = 8.0
    verify_max_every: float = 120.0  # tope del espaciado de verificaciones
    # Detector de cambio de tema por espectro (gapless / DJ mixes).
    change_detection: bool = True
    change_threshold: float = 4.5
    change_cooldown: float = 15.0
    # Límite de pedidos a Shazam.
    max_inflight: int = 2
    min_request_interval: float = 1.0
    # Presupuesto de consultas: hasta `request_burst` seguidas (para reconocer
    # rápido cuando arranca un tema) y en promedio no más de
    # `requests_per_minute`. Shazam bloquea si se le pregunta mucho.
    request_burst: int = 2
    requests_per_minute: float = 2.0
    # Espera ante un bloqueo de Shazam: arranca acá, se duplica si vuelve a
    # bloquear (hasta rate_limit_max) y baja a la mitad con cada respuesta buena.
    rate_limit_backoff: float = 60.0
    rate_limit_max: float = 600.0
    # Tope de seguridad: consultas a Shazam en 24 h.
    max_requests_per_day: int = 300
    # En reposo con sonido, cada reintento que no reconoce nada espera el
    # doble (idle_probe_every, x2, x4... hasta probe_backoff_max).
    probe_backoff_max: float = 600.0
    # Detector local de música (YAMNet, sin internet): solo se consulta a
    # Shazam / AudD cuando lo que se oye es música, no voces, tele ni ruidos.
    # music_threshold: puntaje mínimo (0..1). music_wait: segundos que una
    # búsqueda espera a oír música antes de abandonarse sin consultar.
    music_detect: bool = True
    music_threshold: float = 0.3
    music_check_every: float = 2.0
    music_window: float = 4.0
    music_hold: float = 6.0
    music_wait: float = 20.0
    # Con un tema en pantalla: si pasa este tiempo sin oír música, lo saca.
    music_lost: float = 60.0
    # Respaldo (AudD) mientras Shazam bloquea: una consulta por búsqueda, con
    # al menos esta cantidad de segundos de audio, y nunca más seguido que
    # fallback_min_interval. Con música sin reconocer en reposo: cada
    # fallback_probe_every segundos como mucho.
    fallback_after: float = 8.0
    fallback_min_interval: float = 60.0
    fallback_per_session: int = 2  # si AudD no lo reconoce, reintentar una vez
    fallback_per_hour: int = 10
    # Si AudD tampoco reconoce varias veces seguidas, probablemente no es
    # música (tele, charla): no consultarlo por un rato.
    fallback_pause_after_misses: int = 3
    fallback_pause: float = 1800.0
    fallback_probe_every: float = 300.0
    # Rechazar coincidencias con desfase de velocidad mayor (fracción).
    # 0.02 tolera tocadiscos un poco descalibrados; None = aceptar todo.
    max_skew: float | None = 0.02


@dataclass
class RecognizerConfig:
    language: str = "es-ES"
    country: str = "AR"
    timeout_seconds: float = 8.0
    # Buscar duración del tema en iTunes (permite barra de progreso y
    # adelantarse al final del tema).
    fetch_duration: bool = True
    # Respaldo cuando Shazam bloquea: clave de https://audd.io (vacío = no usar).
    audd_token: str = ""
    audd_daily_limit: int = 25  # tope de consultas a AudD por día


@dataclass
class ServerConfig:
    host: str = "0.0.0.0"
    port: int = 8080
    history_db: str = "~/.local/share/now-playing/history.sqlite3"


@dataclass
class DisplayConfig:
    # Imagen (archivo) o carpeta de imágenes para mostrar de fondo cuando no
    # suena nada. Vacío = solo el reloj.
    idle_image: str = ""
    slide_seconds: float = 30.0  # con una carpeta: cada cuánto cambia la foto
    show_recent: bool = True  # mostrar "Sonó recién" debajo del reloj
    # "cover": la foto llena la pantalla (se recorta). "contain": se ve entera
    # (para pinturas), con un fondo difuminado de la misma imagen.
    # "auto": contain si la carpeta tiene captions.json (pinturas).
    photo_fit: str = "auto"
    show_caption: bool = False  # título y autor de la pintura arriba a la derecha


@dataclass
class Config:
    audio: AudioConfig = field(default_factory=AudioConfig)
    engine: EngineConfig = field(default_factory=EngineConfig)
    recognizer: RecognizerConfig = field(default_factory=RecognizerConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)


def _apply(obj, data: dict) -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"Opción desconocida en config: {key}")
        current = getattr(obj, key)
        if is_dataclass(current):
            _apply(current, value)
        elif isinstance(current, tuple):
            setattr(obj, key, tuple(value))
        else:
            setattr(obj, key, value)


def load_config(path: str | Path | None) -> Config:
    cfg = Config()
    if path:
        with open(path, "rb") as fh:
            _apply(cfg, tomllib.load(fh))
    return cfg
