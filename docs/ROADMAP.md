# Roadmap

Este proyecto se divide en dos lineas de trabajo con objetivos distintos:

- `rpi-capture`: cerrar el caso Raspberry Pi + CSI/MIPI + snapshots maximos + streaming estable.
- `node-hub`: evolucionar el proyecto a un nodo general para miniPC capaz de agregar y publicar fuentes locales y remotas.

## Ramas

- `rpi-capture`
- `node-hub`

## Principios

- Mantener `mediamtx` como broker principal de salida.
- Evitar transcodificar y reescalar por defecto en `node-hub`.
- Separar claramente capacidades de `stream` y capacidades de `snapshot`.
- Modelar todas las camaras y entradas como `sources`.
- Mantener las credenciales fuera del frontend y fuera de logs.

## Track 1: rpi-capture

Objetivo:
cerrar una version operativa y estable para Raspberry Pi, priorizando camaras CSI/MIPI y USB locales.

Alcance:

- streaming estable con `rpicam` y `v4l2`
- validacion realista de limites del encoder H.264
- snapshots a maxima resolucion desde API e interfaz
- separacion explicita entre perfil de stream y perfil de snapshot
- mensajes de error y diagnostico utiles
- documentacion de limites por sensor y backend

Hitos:

1. Separar capacidades de stream y snapshot en backend y UI.
2. Garantizar captura a maxima resolucion desde UI y API.
3. Cerrar presets seguros de streaming para CSI.
4. Mejorar observabilidad: errores, health, debug y mensajes en UI.
5. Documentar limites reales de Raspberry Pi 4 y sensores soportados.

Fuera de alcance:

- ONVIF
- PTZ
- agregacion de multiples camaras IP
- transcodificacion avanzada

## Track 2: node-hub

Objetivo:
convertir el proyecto en un nodo general desplegable en un miniPC, capaz de centralizar y publicar fuentes locales y remotas.

Tipos de fuente previstos:

- `csi`
- `usb`
- `rtsp`
- `onvif`
- `custom`

Cada `source` deberia tener como minimo:

- `id`
- `name`
- `type`
- `enabled`
- `credentials_ref`
- `transport`
- `device_path` o `rtsp_url`
- `capabilities`
- `ptz_capable`
- `health`

Principios de funcionamiento:

- relay/remux por defecto
- sin recodificacion salvo necesidad explicita
- ONVIF para descubrimiento, perfiles, metadata y PTZ
- RTSP como transporte principal de video remoto
- publicacion uniforme en `mediamtx`

Hitos:

1. Introducir un modelo comun `Source`.
2. Alta manual de fuentes USB.
3. Alta manual de fuentes RTSP.
4. Descubrimiento ONVIF basico.
5. Gestion de credenciales por fuente.
6. PTZ basico para camaras compatibles.
7. Health checks, reconexion y catalogo unificado.
8. Medicion de rendimiento en relay puro antes de permitir transcodificacion opcional.

Limitaciones conocidas:

- si recodificas varias camaras, CPU y memoria suben rapido
- ONVIF varia mucho segun fabricante
- la red puede convertirse en el cuello de botella aunque no recodifiques
- el numero de viewers simultaneos condiciona el hardware necesario

## Orden recomendado

1. Cerrar `rpi-capture`.
2. Congelar una version estable.
3. Crear `node-hub` desde esa base.
4. Refactorizar backend alrededor de `sources`.
5. Anadir `usb` y `rtsp`.
6. Anadir `onvif`, credenciales y PTZ.
7. Afinar observabilidad y rendimiento.

## Proxima iteracion recomendada

Para `rpi-capture`, el siguiente bloque de trabajo deberia ser:

1. exponer limites separados de stream y snapshot en la API
2. reflejar esos limites de forma explicita en la UI
3. definir presets de stream por sensor/backend
4. mantener snapshots maximos independientes de los limites H.264 del stream
