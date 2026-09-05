# Tocadiscos USB → toda la casa

Emite en directo lo que suena en el tocadiscos USB enchufado a srv3, por dos
vías a la vez (una captura, dos salidas: la entrada ALSA solo admite **un**
lector simultáneo).

| Vía | Latencia | Para qué |
|---|---|---|
| **Icecast** (MP3 320 kbps) | 3-10 s | Cualquier trasto: navegador, VLC, apps de radio. Cero instalación. |
| **Snapcast** (FLAC) | ~500 ms | Varias habitaciones **sincronizadas entre sí**. Requiere cliente snapclient. |

No mezcles las dos vías en la misma habitación: van desfasadas varios segundos.

## Piezas

```
tocadiscos USB ──▶ [vinilo] ffmpeg ──┬──▶ [icecast]    :8000/vinilo.mp3
   (ALSA hw:N,0)                     └──▶ FIFO ──▶ [snapserver] :1704
```

- **`vinilo`** — `capturar.sh`: resuelve la tarjeta ALSA por la **ruta del
  puerto USB** (`VINILO_ALSA_PATH` en `.env`), no por el índice de tarjeta,
  que baila entre arranques; el cacharro no tiene número de serie.
  Si el tocadiscos no está, sale con error y Docker reintenta — no se queda
  arrancado sin emitir.
- **`icecast`** — imagen `libretime/icecast`. Contraseñas por variables de
  entorno (`.env`), sin fichero de config.
- **`snapserver`** — imagen local `vinilo-local` (alpine + snapcast + ffmpeg),
  `network_mode: host`. Config en `snapserver.conf`.

**Solo LAN**: ninguno lleva labels de Traefik a propósito.

## Cómo escuchar

| Dispositivo | Cómo |
|---|---|
| PC, tablet, móvil | Navegador → `http://servidor.lan:8000/vinilo.mp3` |
| Cualquiera con VLC | Medio → Abrir ubicación de red → esa misma URL |
| FireTV / AndroidTV | VLC for Android → *Nueva transmisión* → esa URL |
| Multiroom sincronizado | App **Snapcast** (Play Store / F-Droid), servidor `servidor.lan`. En PC: `snapclient -h servidor.lan` |
| Control de volúmenes | Snapweb → `http://servidor.lan:1780` |

El descubrimiento automático (mDNS) está **desactivado**: pedía montar el
socket de D-Bus del host dentro del contenedor. Por eso hay que teclear la IP
una vez en cada cliente. Para activarlo: `mdns_enabled = true` en
`snapserver.conf` + montar `/run/dbus` en el compose.

## Estado en Homepage

La entrada **Vinilo** del grupo *Aplicaciones* (definida en
`apps-config/homepage/services.yaml`) enlaza al stream y muestra dos cosas:

- **El chip del contenedor** (`container: vinilo`): lo pinta Homepage con el
  estado real del daemon Docker. Responde a "¿está el capturador vivo?".
- **El widget `customapi`**: lee `vinilo.json`, que escribe el propio
  capturador cada 15 s con el nivel RMS de lo que está entrando. Responde a
  "¿está sonando algo ahora mismo?".

```json
{"estado":"Sonando","nivel":"-22.3 dB","actualizado":"2026-09-05T19:58:01+02:00"}
```

`estado` es `Sonando`, `En silencio`, `Arrancando` o `Parado` (esta última la
escribe el propio script al terminar ffmpeg, así que una parada ordenada se ve
en el widget en rojo). El JSON va a `/opt/dockerapps/homepage-status/`, que ya
sirve el contenedor `homepage-status`.

No hay sondeo ni tarea programada: el latido lo genera el mismo ffmpeg que
emite (`asetnsamples` + `astats` + `ametadata`), una medida por cada bloque de
15 segundos de audio.

**Calibración del umbral** (`VINILO_UMBRAL_DB`, medido el 2026-09-05 con este
tocadiscos y este preamp):

| Situación | RMS |
|---|---|
| Disco sonando | −21 a −38 dB |
| Plato parado (suelo de ruido) | −85 dB |
| **Umbral elegido** | **−50 dB** |

## Diagnóstico

```bash
docker logs -n 30 vinilo                                   # ¿encuentra la tarjeta?
cat /opt/dockerapps/homepage-status/vinilo.json            # estado que ve Homepage
curl -s http://servidor.lan:8000/status-json.xsl | jq .       # ¿hay fuente conectada?
docker logs -n 30 snapserver                               # clientes y stream
ls -l /dev/snd/by-path/                                    # ¿sigue enchufado?
```

**Si cambias el tocadiscos de puerto USB**: `ls /dev/snd/by-path/`, copia la
ruta nueva a `VINILO_ALSA_PATH` en `.env` y `docker compose up -d vinilo`.

Mientras `vinilo` esté en marcha ocupa la entrada de audio: para grabar o
usarla desde otro sitio, `docker stop vinilo` primero.

## Mantenimiento

`vinilo-local` es imagen local (como `rsnapshot-local`): WUD **no** la vigila.
Se reconstruye a mano de higos a brevas:

```bash
cd ~/microserver && docker compose build --pull snapserver && docker compose up -d snapserver vinilo
```
