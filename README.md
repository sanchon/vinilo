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
tocadiscos USB ──▶ [vinilo] ffmpeg ──┬──▶ [icecast] :8000/vinilo.mp3 ──┐
   (ALSA hw:N,0)                     └──▶ FIFO ──▶ [snapserver] :1704  │
                                                                       │
        [vinilo-video] imagen fija + audio copiado ◀──────────────────┘
                    └──▶ [icecast] :8000/vinilo.ts ──▶ canal de Jellyfin
```

- **`vinilo`** — `capturar.sh`: resuelve la tarjeta ALSA por la **ruta del
  puerto USB** (`VINILO_ALSA_PATH` en `.env`), no por el índice de tarjeta,
  que baila entre arranques; el cacharro no tiene número de serie.
  El tocadiscos se apaga cuando no se usa y entonces desaparece de `/dev/snd`:
  el script **espera a que vuelva** (mirando cada 5 s) y lo publica como
  `Apagado`. Al encenderlo, vuelve a emitir solo.
- **`icecast`** — imagen `libretime/icecast`. Contraseñas por variables de
  entorno (`.env`), sin fichero de config.
- **`snapserver`** — imagen local `vinilo-local` (alpine + snapcast + ffmpeg),
  `network_mode: host`. Config en `snapserver.conf`.

**Publicado en Internet tras Authelia** (`one_factor`, grupo `admins`):

| URL | Qué es |
|---|---|
| `https://tocadiscos.example.org` | El stream. Suena al abrirlo: un router aparte reescribe `/` a `/vinilo.mp3` sin redirigir |
| `https://snapcast.example.org` | Snapweb (`apps-config/traefik/rules/snapcast-rules.yml`, por fichero porque snapserver va en host network) |

Authelia protege con una cookie de sesión, así que **desde fuera solo se puede
escuchar por navegador**: VLC y las apps de radio no saben autenticarse. Para
esas, la URL directa de la LAN, que sigue abierta sin login. El protocolo
nativo de snapclient (TCP 1704) tampoco pasa por el 443: para clientes nativos
desde fuera, VPN.

## Cómo escuchar

| Dispositivo | Cómo |
|---|---|
| Navegador (dentro o fuera de casa) | `https://tocadiscos.example.org` (login de Authelia) |
| PC, tablet, móvil en la LAN | `http://servidor.lan:8000/vinilo.mp3` (sin login) |
| Cualquiera con VLC | Medio → Abrir ubicación de red → la URL de la LAN |
| Sin pérdida (VLC, navegador) | `http://servidor.lan:8000/vinilo.flac` (Ogg FLAC, solo LAN) |
| FireTV / AndroidTV | VLC for Android → *Nueva transmisión* → la URL de la LAN |
| Multiroom sincronizado | App **Snapcast** (Play Store / F-Droid), servidor `servidor.lan`. En PC: `snapclient -h servidor.lan` |
| Control de volúmenes | `https://snapcast.example.org`, o `http://servidor.lan:1780` en la LAN |

El descubrimiento automático (mDNS) está **desactivado**: pedía montar el
socket de D-Bus del host dentro del contenedor. Por eso hay que teclear la IP
una vez en cada cliente. Para activarlo: `mdns_enabled = true` en
`snapserver.conf` + montar `/run/dbus` en el compose.

## Calidad del audio

| Vía | Qué llega |
|---|---|
| Snapcast | FLAC 48 kHz/16 bit — **sin pérdida** |
| `/vinilo.flac` | Ogg FLAC — **sin pérdida**, para VLC o navegador en la LAN |
| `/vinilo.mp3` | MP3 320 kbps — el compatible con todo |
| Canal de Jellyfin | ese mismo MP3, copiado sin recodificar dentro del TS |

Ajustes del conversor. `capturar.sh` los reaplica **cada vez que el aparato
aparece**, porque ALSA no los conserva al desenchufarlo:

- **AGC desactivado.** Venía puesto de fábrica: subía la ganancia en los
  pasajes suaves y frenaba los fuertes, que es justo lo que no se quiere con
  música. Era lo que más daño hacía al sonido.
- **Ganancia de captura fija en 30 de 35 (+18 dB)** (`VINILO_GANANCIA`),
  calibrada midiendo el propio stream: deja los picos en torno a **−6 dBFS**
  sin recorte (`Flat factor: 0`). Con el AGC quitado y la ganancia de fábrica
  los picos se quedaban en −18 dB (se desperdiciaban bits); con el máximo, 35,
  subían a −1,9 dB, demasiado justo para un disco más caliente.

El techo lo pone el hardware: el conversor C-Media captura **16 bit / 48 kHz**
y no admite más (`cat /proc/asound/card1/stream0`). A partir de aquí, mejorar
de verdad significa otro cacharro — un preamp de phono decente y una interfaz
USB con mejor ADC.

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

El JSON va a `/opt/dockerapps/homepage-status/`, que ya sirve el contenedor
`homepage-status`. Los estados combinan las dos señales — si el aparato está
encendido (presencia USB) y si entra audio (nivel RMS):

| `estado` | Qué significa |
|---|---|
| `Sonando` | Hay tocadiscos y entra señal por encima del umbral |
| `En silencio` | Hay tocadiscos, pero sin señal: entre canciones, o sin disco puesto |
| `Apagado` | El USB no está: tocadiscos apagado o desenchufado. **Es normal**, no una avería |
| `Error` | ffmpeg se ha caído con el tocadiscos encendido. Esto sí hay que mirarlo (en rojo en Homepage) |
| `Arrancando` | Transitorio de los primeros 15 s, hasta la primera medida |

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

## Canal en Jellyfin

`vinilo.m3u` registra el tocadiscos como canal de **Live TV**, para que salga
en las apps de Jellyfin que ya hay en las teles sin teclear URLs: *Live TV →
Vinilo (tocadiscos)*.

Live TV espera **vídeo**: un canal de solo audio se ve como pantalla negra y,
peor, **no aparece en la pestaña Guía si no hay EPG** (parece que no hay
ningún canal, aunque esté en la pestaña Canales). Por eso hay dos piezas más:

- **`vinilo-video`** envuelve el audio con la imagen `tocadiscos.png` y lo
  publica como segundo mount, `/vinilo.ts` (MPEG-TS, H.264 720p a 3 fps +
  el MP3 copiado sin recodificar). Toma el audio del mount MP3, **no** de la
  entrada ALSA: si se cae, el audio de la casa sigue.
  Cuesta **~22% de un core** mientras emite (medido), y **0% en reposo**.

  Se apaga solo, porque el conversor USB sigue enchufado y emitiendo silencio
  aunque el plato esté apagado, y codificar vídeo 24 h al día para nadie no
  tiene sentido:

  | Situación | Qué hace |
  |---|---|
  | Nivel por encima de `VINILO_VIDEO_UMBRAL_DB` (−70 dB) | Arranca el canal (~2 s) |
  | Por debajo, durante `VINILO_VIDEO_IDLE_MIN` (5 min), **sin oyentes** | Para el canal y retira el mount |
  | Por debajo, pero **con alguien viendo** | Sigue emitiendo: no se corta a media escucha |

  El umbral de arranque (−70 dB) es más sensible que el de "Sonando" (−50) a
  propósito: con el plato girando y la aguja en un surco mudo ya se supera, o
  sea que el canal está listo antes de que empiece la música. **La
  contrapartida**: si abres el canal en Jellyfin con el plato parado, no
  existe y da error. Pon el disco primero.

  El nivel lo lee del `vinilo.json` que escribe el capturador (montado en solo
  lectura), y los oyentes del `status-json.xsl` de Icecast.
  Para cambiar la imagen por una foto de verdad: sustituir `tocadiscos.png` y
  `docker compose restart vinilo-video`.
- **`generar_epg.py`** genera la guía XMLTV (un bloque diario "Vinilo en
  directo", 3 años por delante) para que el canal salga en la Guía. Está dado
  de alta como proveedor de listados apuntando a `/config/vinilo-epg.xml`.

Ficheros y dónde vive la copia viva:

| Repo | Copia que lee Jellyfin |
|---|---|
| `vinilo/vinilo.m3u` | `/opt/dockerapps/jellyfin/config/vinilo.m3u` |
| `vinilo/generar_epg.py` → salida | `/opt/dockerapps/jellyfin/config/vinilo-epg.xml` |

**Al tocar cualquiera de los dos hay que copiar la salida a `/config` y
refrescar**: `POST /ScheduledTasks/Running/<id de RefreshGuide>` (o *Panel →
Tareas → Refresh Guide*). El sintonizador y el proveedor se dieron de alta por
API (`/LiveTv/TunerHosts` y `/LiveTv/ListingProviders`); se revisan en *Panel
→ Live TV*.

La URL del canal es la **interna** (`http://icecast:8000/vinilo.ts`) a
propósito: la pública está tras Authelia y Jellyfin no sabría autenticarse.
Con el tocadiscos apagado no hay mount y el canal da error al abrirlo: es lo
esperado, no hay nada que oír.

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
