# Now Playing 🎶

Una Raspberry Pi con micrófono y pantalla que escucha lo que suena en tu equipo
de audio (vinilo, CD, radio, streaming) y muestra tapa, tema, artista, disco y
progreso. La idea viene de *now-spinning*, pero está armada para **reconocer
mucho más rápido**.

![pantalla](docs/playing-800x480.png)

## Por qué es más rápido

Los proyectos tipo now-spinning hacen un ciclo fijo: grabar ~10 s → mandar a
Shazam → esperar la respuesta (con reintentos de hasta un minuto) → dormir →
repetir. Desde que empieza un tema hasta verlo en pantalla pasan fácil 15–30 s.
Además no se enteran de que cambió el tema hasta la siguiente vuelta del ciclo.

| | Ciclo clásico | Now Playing |
|---|---|---|
| Grabación | graba 10 s *y recién después* pregunta | el micrófono graba siempre en un buffer circular de 30 s; el audio ya está cuando hace falta |
| Primer intento | a los ~10 s | a los **3 s** de detectar música |
| Si no acierta | espera otro ciclo completo | intentos **superpuestos** a los 5, 8 y 12 s, sin esperar al anterior; gana el primero que acierta |
| Errores de red / límite | shazamio reintenta hasta 20 veces, hasta 60 s cada vez | falla rápido (timeout 8 s) y el siguiente intento ya está en camino; backoff sólo si Shazam limita pedidos |
| Cambio de tema | se entera en la próxima vuelta | detecta el **silencio entre temas**, **predice el final** del tema (offset de Shazam + duración de iTunes), detecta **cambios de timbre** (discos sin pausas) y verifica cada 30 s como red de seguridad |
| Pedidos a Shazam | constantes | casi ninguno mientras suena un tema ya identificado |

Resultado típico: **~4–6 s** desde que arranca un tema hasta que aparece en
pantalla (Shazam suele reconocer con 3–5 s de audio limpio).

## Hardware

- **Raspberry Pi 4 o 5** (la Pi 3B+ / Zero 2 W también sirven; el procesamiento es liviano, lo pesado es Chromium).
- **Micrófono USB** omnidireccional (cualquier mic USB "plug & play" sirve). Ubicalo cerca de un parlante, no pegado.
  - *Alternativa con mejor reconocimiento:* una placa de sonido USB con entrada de línea conectada a la salida REC/TAPE del amplificador. Mismo software, cero ruido ambiente.
- **Pantalla**: la interfaz se adapta sola a horizontal (p.ej. 800×480, 1024×600, 7" oficial) o cuadrada/vertical (p.ej. HyperPixel 4 Square 720×720).
- Raspberry Pi OS **con escritorio** (Bookworm o Trixie, 64 bits) y conexión a internet.

## Instalación en la Raspberry

```bash
git clone <este repo>
```

```bash
cp -r prueba-tenis/now-playing ~/now-playing
```

```bash
bash ~/now-playing/deploy/install.sh
```

Eso instala dependencias, crea el entorno de Python, deja la app corriendo como
servicio y configura Chromium en modo kiosco al iniciar el escritorio.

### Calibrar

1. Elegí el micrófono:
   ```bash
   ~/now-playing/.venv/bin/python -m nowplaying devices
   ```
   y poné su número o nombre en `~/now-playing/config.toml` (`[audio] device = ...`).
2. Medí el nivel con el equipo en pausa y sonando:
   ```bash
   ~/now-playing/.venv/bin/python -m nowplaying levels
   ```
   Poné `silence_db` en un valor intermedio (p.ej. si en pausa da -62 y sonando -30, usá -50).
3. Reiniciá:
   ```bash
   systemctl --user restart now-playing
   ```

Logs en vivo (muestra cuánto tarda cada reconocimiento):

```bash
sudo journalctl _SYSTEMD_USER_UNIT=now-playing.service -f
```

La pantalla también se puede ver desde cualquier navegador de la red en
`http://<ip-de-la-pi>:8080`. El historial está en `http://<ip>:8080/api/history`.

## Probar sin la Raspberry

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
```

```bash
.venv/bin/python -m nowplaying run --demo
```

`--demo` usa un reconocedor falso (sin internet) y `--file algo.wav` reemplaza
el micrófono por un WAV reproducido en tiempo real. Con un WAV de un tema real y
sin `--demo` se prueba el reconocimiento de punta a punta. Tests:

```bash
.venv/bin/python -m pytest
```

## Ajustes útiles (`config.toml`)

| Opción | Para qué |
|---|---|
| `engine.silence_db` | umbral de silencio (calibrar con `levels`) |
| `engine.relative_drop_db` / `engine.floor_margin_db` | silencio relativo: aunque haya ruido de fondo, cuenta como silencio si el nivel cae 15 dB respecto de la música y queda cerca del ruido de la habitación |
| `engine.give_up_after` | sin tema en pantalla: si no reconoce nada en este tiempo, deja de buscar (45 s), siempre que Shazam haya contestado "no lo conozco" al menos `give_up_misses` veces (2); si Shazam está bloqueando, no se rinde |
| `engine.request_burst` / `engine.requests_per_minute` | presupuesto de consultas a Shazam: hasta 2 seguidas al arrancar un tema y en promedio 2 por minuto (Shazam bloquea con más). Si Shazam bloquea seguido, bajá `requests_per_minute` |
| `engine.rate_limit_backoff` / `engine.rate_limit_max` | espera cuando Shazam bloquea: 60 s, se duplica si vuelve a bloquear (hasta 600 s) y baja a la mitad cada 5 min sin bloqueos |
| `recognizer.audd_token` / `recognizer.audd_daily_limit` | respaldo pago [AudD](https://audd.io) (300 consultas gratis): se usa solo mientras Shazam bloquea, una vez por tema y como mucho 1 por minuto, con tope diario (25). El uso queda en `~/.local/share/now-playing/audd_usage.json` |
| `engine.lost_after` | con un tema en pantalla que ya no se puede confirmar y sin silencio (p.ej. sigue la tele): lo saca tras este tiempo (180 s; antes si se conoce la duración) |
| `engine.idle_probe_every` / `engine.probe_backoff_max` | en reposo pero con música sonando (p.ej. después de un tema que Shazam no reconoció): reintenta a los 30 s, y cada reintento fallido espera el doble (hasta 10 min) |
| `engine.music_detect` / `engine.music_threshold` | detector local de música (YAMNet, sin internet, ~4 MB, incluido): solo consulta a Shazam / AudD cuando lo que se oye es música; charlas, tele y ruidos de la casa no gastan consultas. Probarlo con `.venv/bin/python -m nowplaying music` (con la app detenida). Si no está instalado `ai-edge-litert`, la app funciona sin filtro |
| `engine.music_lost` | con un tema en pantalla: si pasan 60 s sin oír música (sigue la tele sin silencio), vuelve al reloj |
| `engine.max_requests_per_day` | tope de seguridad de consultas a Shazam en 24 h (300); cada hora el log resume cuántas hubo |
| `engine.gap_seconds` | silencio mínimo entre temas (vinilo: 1–2 s) |
| `engine.attempt_at` | cuándo se disparan los intentos superpuestos |
| `engine.verify_every` | verificación periódica con un tema en pantalla |
| `engine.change_threshold` | sensibilidad del detector de cambio de timbre (subilo si dispara de más) |
| `engine.max_skew` | rechaza coincidencias dudosas; 0.02 tolera un tocadiscos levemente fuera de velocidad |
| `engine.idle_after` | segundos de silencio hasta sacar el tema y mostrar el reloj (por defecto 8) |
| `display.idle_image` | imagen o carpeta de fotos de fondo cuando no suena nada (rotan cada `display.slide_seconds`) |
| `python -m nowplaying pinturas` | baja pinturas famosas de dominio público (The Met y Art Institute of Chicago) a `~/Pictures/pinturas`, con `captions.json` (título · autor, año; se muestra arriba a la derecha con `display.show_caption = true`). Usarla con `display.idle_image = "/home/USUARIO/Pictures/pinturas"` y `display.slide_seconds = 300` |
| `display.photo_fit` | `"auto"` (por defecto): con `captions.json` las imágenes se ven enteras sobre un fondo difuminado; si no, llenan la pantalla. También `"cover"` o `"contain"` |
| `display.show_recent` | mostrar o no "Sonó recién" debajo del reloj |

## Cómo está armado

```
nowplaying/
  audio.py       captura continua → buffer circular; WAV normalizado con pasa-altos
  engine.py      la lógica de cuándo preguntar (sesiones, intentos superpuestos, detección de cambios)
  recognizer.py  Shazam (shazamio) sin reintentos largos + duración vía iTunes
  audd.py        respaldo AudD (solo mientras Shazam bloquea)
  server.py      servidor local + Server-Sent Events hacia la pantalla
  history.py     historial en SQLite
  static/        la pantalla (HTML/CSS/JS, sin dependencias externas)
deploy/          servicio systemd, kiosco de Chromium, instalador
```

Nota: usa la API no oficial de Shazam (vía `shazamio`), igual que now-spinning.
Es para uso personal; si Shazam cambia algo, actualizar `shazamio` suele
alcanzar.
