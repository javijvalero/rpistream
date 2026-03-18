# rpistream

Aplicación base para Raspberry Pi 4 que:

- detecta cámaras conectadas (`/dev/video*`),
- crea pipelines de entrada usando `ffmpeg` (V4L2) o `rpicam-vid` (CSI/libcamera),
- publica salida en `RTSP` y `WebRTC` a través de `MediaMTX`,
- ofrece una web de control en `http://localhost:8080`.

## Tracks de trabajo

El proyecto queda dividido en dos lineas:

- `rpi-capture`: foco en Raspberry Pi, CSI/MIPI, snapshots maximos y streaming estable.
- `node-hub`: foco en miniPC, agregacion de fuentes `CSI`, `USB`, `RTSP`, `ONVIF` y otras entradas locales/remotas.

El roadmap operativo esta en [docs/ROADMAP.md](docs/ROADMAP.md).

## Requisitos

- Docker + Docker Compose
- Raspberry Pi 4 (probado en Debian 13 / kernel RPi)
- Acceso a dispositivos de vídeo (`/dev/video*`)

## Arranque

```bash
cd /home/mobeye/Documents/rpistream
HOST_RTSP_PORT=18554 HOST_HLS_PORT=18888 HOST_WEBRTC_PORT=18889 HOST_WEBRTC_UDP_PORT=18189 HOST_WEBRTC_TCP_PORT=18189 docker compose up -d --build
```

UI:

- `http://<IP_RPI>:8080`

Salidas:

- RTSP: `rtsp://<IP_RPI>:18554/<path>`
- HLS: `http://<IP_RPI>:18888/<path>/index.m3u8`
- WebRTC (WHEP): `http://<IP_RPI>:18889/<path>/whep`

WebRTC LAN: en `mediamtx.yml` está configurado `webrtcAdditionalHosts` con `192.168.1.22`.
Si cambias la IP de la RPi, actualiza ese valor.

Si los puertos están libres y prefieres los default:

```bash
docker compose up -d --build
```

## Backends de captura

En la UI/API puedes elegir `backend`:

- `auto`: selecciona `rpicam` para fuentes tipo `unicam` (CSI) y `v4l2` para resto.
- `rpicam`: usa `rpicam-vid` (hardware H264) + `ffmpeg -c:v copy` hacia RTSP.
- `v4l2`: usa `ffmpeg -f v4l2` y codifica con `h264_v4l2m2m` (hardware).
- Ambos aplican flags de salida RTSP de baja latencia y GOP corto en `rpicam`.

Nota: en esta versión `rpicam-vid` se usa desde el host (montado en contenedor) para evitar un problema de firma del repo de Raspberry en builds de Debian 13 de 2026.
Si tu sensor no es `ov5647`, ajusta `RPICAM_TUNING_FILE` en `docker-compose.yml` (ejemplo: `imx219.json`).

Esto permite mantener aceleración HW en Pi4 y facilita portabilidad a hardware similar.

### CSI/libcamera: comportamiento actual de UI

- Para cámaras CSI en backend `rpicam`, la UI ya no expone sólo los modos RAW nativos del sensor.
- La lista de resoluciones ofrece perfiles de salida más utilizables (`1920x1080`, `1280x720`, `640x480`, etc.) además de algunos modos nativos.
- La lista de FPS ofrece valores enteros habituales (`30`, `25`, `15`, etc.) en lugar de los máximos exactos con decimales que anuncia libcamera para cada modo del sensor.
- Internamente el sensor sigue teniendo sus modos nativos RAW; la salida final se apoya en `rpicam-vid` con `--width`, `--height` y `--framerate`, que permite reescalado/recorte para obtener un flujo más práctico.
- Los formatos tipo `SRGGB10_CSI2P`, `SRGGB12_CSI2P` y `SRGGB8` son correctos para sensores CSI/libcamera; son formatos RAW del sensor, no perfiles finales de vídeo.

## API rápida

- `GET /api/cameras` lista cámaras.
- `GET /api/cameras/capabilities?camera=/dev/videoX` lista formatos y resoluciones.
- `POST /api/streams/start` inicia stream.
- `POST /api/streams/stop` detiene stream.
- `GET /api/streams` lista streams activos.
- `POST /api/snapshot/capture` captura snapshot.
- `GET /api/debug/system` ayuda a diagnóstico.

Ejemplo start con `rpicam` (CSI):

```bash
curl -X POST http://localhost:8080/api/streams/start \
  -H 'Content-Type: application/json' \
  -d '{
    "camera":"/dev/video0",
    "backend":"rpicam",
    "camera_id":0,
    "path":"cam0",
    "width":1280,
    "height":720,
    "fps":30,
    "bitrate":"2500k"
  }'
```

Ejemplo start con `v4l2` (USB):

```bash
curl -X POST http://localhost:8080/api/streams/start \
  -H 'Content-Type: application/json' \
  -d '{
    "camera":"/dev/video2",
    "backend":"v4l2",
    "path":"usb0",
    "width":1280,
    "height":720,
    "fps":30,
    "bitrate":"2500k",
    "input_format":"mjpeg"
  }'
```

Snapshot JPG en máxima calidad:

```bash
curl -X POST http://localhost:8080/api/snapshot/capture \
  -H 'Content-Type: application/json' \
  -d '{
    "camera":"/dev/video0",
    "backend":"auto",
    "camera_id":0,
    "width":1920,
    "height":1080,
    "format":"jpg",
    "jpeg_quality":100
  }'
```

Snapshot PNG (sin pérdida):

```bash
curl -X POST http://localhost:8080/api/snapshot/capture \
  -H 'Content-Type: application/json' \
  -d '{
    "camera":"/dev/video0",
    "backend":"auto",
    "camera_id":0,
    "width":1920,
    "height":1080,
    "format":"png"
  }'
```

## Portabilidad

- La arquitectura (FastAPI + FFmpeg + MediaMTX) es portable.
- Para otro hardware normalmente cambias codec/flags de ffmpeg y/o backend de captura.
- En esta versión la detección automática prioriza CSI en Raspberry cuando detecta `unicam`.
- El backend `rpicam` y varios mounts del contenedor dependen hoy de Raspberry Pi y de un host `aarch64` con binarios/rutas compatibles.
- El backend `v4l2` es la base más reutilizable para otras placas, pero no se ha cerrado aún una capa de autodetección de encoder HW multiplataforma.

### Pendiente para rama futura

- Separar claramente soporte `rpicam` (Raspberry) de soporte genérico `v4l2`.
- Detectar el encoder de `ffmpeg` disponible en cada host en vez de asumir `h264_v4l2m2m`.
- Parametrizar o desactivar mounts/rutas específicas de Raspberry cuando la plataforma no las tenga.
- Validar compatibilidad real en Raspberry Pi 5 y definir estrategia para placas no Raspberry como Rockchip u Orange Pi.

## Verificación de este entorno

Detección realizada en esta máquina:

- `Raspberry Pi 4 Model B Rev 1.2`
- `Debian GNU/Linux 13 (trixie)`
