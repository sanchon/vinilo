# Tocadiscos → toda la casa

Emite en directo lo que suena en el tocadiscos conectado a srv3, vía
Icecast (MP3 320 kbps y FLAC sin pérdida): cualquier trasto con navegador,
VLC o apps de radio, sin instalar nada.


**Dónde vive:** este repo se clona en `~/vinilo` de srv3. Los servicios (`vinilo`,
`vinilo-control`, `vinilo-video`, `vinilo-reconocer`, `vinilo-grabar`, `icecast`) están en
el compose del repo `microserver`, que construye desde `~/vinilo`; el revisor es un servicio
systemd de usuario enlazado desde `~/.config/systemd/user/`. Las imágenes las reconstruye cada
domingo el eslabón `reconstruir_locales` de `microserver` (aplaza si el plato suena o este repo
tiene cambios sin commit). Discogs (colección, tiendas): `docs/vinilo/discogs.md` de `microserver`.

## Piezas

```
tocadiscos ──▶ USB (PCM2900C) ──▶ [vinilo] ffmpeg ──▶ [icecast] :8000/vinilo.mp3 (y .flac)
                                     │ nivel, cambios de pista          │
                                     ▼                                  ▼
                       vinilo.json, vinilo-pista ──▶ [vinilo-reconocer] trozos de 12 s
                                                       │ Shazam + MusicBrainz
                                                       ▼
                         vinilo-tema.json, ficha (actual.png), título del MP3
                                                       │
        [vinilo-video] ficha + audio copiado ◀─────────┘ (y la guía de Jellyfin)
                    └──▶ [icecast] :8000/vinilo.ts ──▶ canal de Jellyfin / VLC
```

- **`vinilo`** — `capturar.sh`: resuelve la tarjeta ALSA por su **nombre en
  `/dev/snd/by-id`** (o, si no está ahí, en `/dev/snd/by-path`;
  `VINILO_ALSA_PATH` en `.env`), no por el índice de tarjeta, que baila entre
  arranques. Desde el **2026-11-07** la entrada es el **conversor USB del
  tocadiscos nuevo** (TI/Burr-Brown PCM2900C,
  `usb-BurrBrown_from_Texas_Instruments_USB_AUDIO_CODEC-00`): by-id no cambia
  aunque se enchufe en otro puerto. Si la tarjeta no está (plato
  desenchufado), **espera a que vuelva** (mirando cada 5 s) y lo publica como
  `Apagado`.
- **`vinilo-control`** — panel web con el estado y un botón de parar/arrancar,
  para enlazarlo desde Homepage. Solo crea o borra un fichero-bandera; **no
  tiene el socket de Docker** a propósito (dárselo a una página web es dar
  root del host).
- **`vinilo-video`** — `video.sh`: el canal de Jellyfin (y de VLC), con la
  ficha de lo que suena y la guía (ver «Canal en Jellyfin»).
- **`vinilo-reconocer`** — identifica lo que suena con Shazam y deduce el
  disco con MusicBrainz (ver «Reconocimiento»). Imagen propia,
  `vinilo-reconocer-local`.
- **`icecast`** — imagen `libretime/icecast`. Contraseñas por variables de
  entorno (`.env`), sin fichero de config.
- **`vinilo-grabar`** — graba cada cara completa en FLAC en la biblioteca
  «Vinilos» de Jellyfin (`/srv/vinilos`), escuchando `/vinilo.flac` como un
  oyente más; cada toma la revisa pi (`vinilo-revisor`, servicio de usuario en srv3) antes de guardarla. Detalle: [`grabar/README.md`](grabar/README.md) y [`revisor/README.md`](revisor/README.md).

### Los tres modos del capturador

Apagar el plato puede no quitar la entrada (con la integrada nunca la
quitaba): la tarjeta sigue ahí, capturando silencio. Codificar para nadie
costaba ~19% de un core las 24 horas, de ahí los modos:

| Modo | Qué hace | CPU (medido) |
|---|---|---|
| **Emitiendo** | Todas las salidas: MP3 y FLAC | ~19% de un core |
| **Reposo** | Solo entrada ALSA y análisis de nivel, sin codificar nada. Es lo que permite enterarse de que ha vuelto la música | **2,9%** |
| **Pausado** | Ni ffmpeg. Lo pone el botón del panel, o él solo tras 15 min sin señal; libera la entrada ALSA, así que también sirve para grabar el plato desde otro sitio | **0%** |

Pasa a *Emitiendo* en cuanto el nivel supera `VINILO_EMITIR_UMBRAL_DB`
(−70 dB) **o** hay alguien escuchando, y vuelve a *Reposo* tras
`VINILO_IDLE_MIN` (5 min) por debajo de ese umbral y sin oyentes. Mismo
criterio que `vinilo-video`, que va de ~9% a 0%. Tras
`VINILO_AUTOPAUSA_MIN` (**15 min** contados desde que deja de sonar; si en
ese momento hay alguien escuchando o viendo el canal, espera) se pone **en
pausa él solo** (la misma bandera que el botón;
petición de Hugo, 2026-11-08). Al contar oyentes descuenta a `vinilo-video`,
que escucha el MP3 mientras el canal existe: la primera versión los contaba
y el contador no empezaba hasta que se paraba el canal (~20 min reales).
Tampoco cuenta una conexión de Jellyfin a un `.ts` si ninguna sesión de
Jellyfin está reproduciendo un canal de TV: Jellyfin abre una conexión por
canal y a veces no la cierra cuando el cliente cambia a otra cosa (el
2026-12-01 MPV Shim pasó del canal a un concierto y la conexión siguió viva
32 h, emitiendo silencio y sin pausa). Para distinguirla, `capturar.sh`
consulta la lista de clientes de Icecast (`ICECAST_ADMIN_PASSWORD`, por el
user-agent `Jellyfin-Server`) y las sesiones de Jellyfin
(`VINILO_JELLYFIN_KEY`); si falta una clave o falla una consulta, cuenta
como oyente (prefiere no pausar a cortar a alguien). Una conexión huérfana
que ya esté abierta se cierra con `POST /LiveStreams/Close?liveStreamId=…`
(el id sale en `docker logs jellyfin | grep 'Closing live stream\|LiveStreamId'`).
De la pausa se sale con el panel o **abriendo
el canal** (Jellyfin o VLC, ver `canal.ts`).

**Arranque rápido**: en reposo no espera a la medida de 15 s. La medida fina
de 0,5 s (`detectar_pistas`) avisa de «señal» en cuanto hay 2 s seguidos por
encima de −70 dB tras ≥10 s por debajo, y el bucle mira cada 2 s: emite a
los ~2–4 s de bajar la aguja (antes, hasta 15 s más).

**La contrapartida**: en reposo o en pausa no hay mounts. Las URL directas
de Icecast dan 404 hasta que vuelve la señal (o se pulsa *Escuchar*); el
canal de vídeo, abierto por `canal.ts`, arranca solo.

**Publicado en Internet tras Authelia** (`two_factor`, grupo `admins`):

| URL | Qué es |
|---|---|
| `https://tocadiscos.example.org` | **El panel**: estado, botón de parar/arrancar y "Escuchar". La raíz ya no va al stream: desde que el capturador descansa sin señal, el mount no siempre existe y daba el 404 de Icecast |
| `https://tocadiscos.example.org/vinilo.mp3` | El stream (también `.flac` y `.ts`) |

Authelia protege con una cookie de sesión, así que **desde fuera solo se puede
escuchar por navegador**: VLC y las apps de radio no saben autenticarse. Para
esas, la URL directa de la LAN, que sigue abierta sin login.

## Cómo escuchar

| Dispositivo | Cómo |
|---|---|
| Navegador (dentro o fuera de casa) | `https://tocadiscos.example.org` (login de Authelia): en el panel, *Escuchar* → original o sin pops, MP3 o FLAC (el FLAC, en Ogg, puede no sonar en Safari/iPad) |
| PC, tablet, móvil en la LAN | `http://servidor.lan:8000/vinilo.mp3` (sin login) |
| Cualquiera con VLC | Medio → Abrir ubicación de red → la URL de la LAN |
| Sin pérdida (VLC, navegador) | `http://servidor.lan:8000/vinilo.flac` (Ogg FLAC, solo LAN) |
| Sin pops | `http://servidor.lan:8000/vinilo-limpio.mp3` y `.flac` (ver «Calidad del audio») |
| FireTV / AndroidTV | VLC for Android → *Nueva transmisión* → la URL de la LAN |
| Dar de alta la emisora (VLC, apps de radio) | `http://servidor.lan:8010/vinilo.m3u`: MP3, FLAC y el canal con portada (vídeo, por `canal.ts`: arranca aunque esté en pausa), con nombre y logo (`escuchar.m3u`, servida por el panel; solo LAN) |

Lo que suena viaja **dentro del MP3** (metadatos ICY): `StreamTitle='Artista -
Canción [Álbum]'`, que es lo que enseñan VLC y las apps de radio (ver
«Reconocimiento»). La m3u es fija, no lleva la canción. El **FLAC no lleva
título**: en Ogg habría que inyectarlo en el propio flujo desde el capturador.

## Calidad del audio

| Vía | Qué llega |
|---|---|
| `/vinilo.flac` | Ogg FLAC — **sin pérdida**, para VLC o navegador en la LAN |
| `/vinilo.mp3` | MP3 320 kbps — el compatible con todo |
| `/vinilo-limpio.mp3` y `.flac` | lo mismo **sin pops** (`adeclick`) |
| Canales de Jellyfin | *Vinilo* con el MP3 original y *Vinilo sin pops* con el limpio, copiados sin recodificar dentro del TS |

**Sin pops** (desde 2026-11-13, pedido de Hugo tras oír un A/B). `capturar.sh`
pasa la captura por `adeclick=t=4` (`VINILO_DECLICK`) una sola vez y la
reparte a `/vinilo-limpio.mp3` y `/vinilo-limpio.flac`; las salidas de
siempre quedan **intactas** y de ellas reconoce `vinilo-reconocer`. Medido
con 2 min de la cara C de *Live in Paris* (Diana Krall, disco nuevo): de 32
pops a 2; la diferencia con el original queda ~44 dB bajo la música y se
concentra en los pops (los demás cambios caen en clics menores, no en los
ataques del piano); ~30x más rápido que tiempo real. `t=2` quita lo mismo y
toca más. Los pops de ese disco eran aleatorios (no a cada vuelta: no es el
prensado) y casi todos en un canal: suciedad del surco; lavarlo es lo que de
verdad los quita. Son 6 emisiones en Icecast (`ICECAST_MAX_SOURCES=8`).

Ajustes del mixer. `capturar.sh` los reaplica **en cada arranque**, porque en
el host no hay `alsactl` que restaure el estado de ALSA: tras un reinicio la
entrada vuelve muteada y a cero. Solo toca los controles que la tarjeta
declare: el **PCM2900C no tiene ninguno de captura** (ganancia fija; el log
dice «la tarjeta no tiene controles de captura») y `VINILO_GANANCIA` no se
usa. Los dos de abajo son los del ALC233 (entrada anterior):

- **`Input Source` = `Mic`.** El ALC233 declara dos pines de micro frontales
  y solo uno es el jack de verdad; `Mic 1` no trae señal (medido con el plato
  sonando).
- **Ganancia de captura fija en 20 de 63** (`VINILO_GANANCIA`), calibrada
  midiendo el propio stream: deja los picos en torno a **−6 dBFS** sin recorte
  (`Flat factor: 0`). El control va en pasos de 0,75 dB desde −17,25 dB.
- **Filtro subsónico `highpass=20`** en las tres salidas y, sobre todo, por
  delante del análisis de nivel: casi todo el ruido de esta entrada está por
  debajo de 20 Hz, donde no hay música.

### Historial de entradas

Desde el **2026-11-07**: tocadiscos nuevo, por su conversor USB PCM2900C
(16 bit / 48 kHz, estéreo). Suelo con el plato parado: −88 dB RMS sin
filtrar. Con un disco (20 s, `highpass=20`): picos de **−12 dBFS**, RMS
−29 dB, sin recorte (`Flat factor: 0`). Unos 6 dB por debajo del objetivo
de −6 dBFS, pero en 16 bit eso no cuesta ruido apreciable y el conversor no
tiene ganancia que subir: se deja así. Los umbrales (−50/−70 dB) siguen
valiendo.

Lo de abajo es del **plato anterior**. Hasta el **2026-09-25** se capturaba
por el conversor **C-Media** del propio tocadiscos (USB). Se cambió a la **salida de línea del plato → jack frontal**
tras medir las dos entradas con el mismo disco:

| | C-Media (USB) | Integrada (ALC233) |
|---|---|---|
| Suelo de ruido, aguja levantada | −84 a −86 dB | **−88,9 dB** (con `highpass=20`) |
| Sin filtrar | — | −75,9 dB, de los cuales −76,6 dB son **&lt; 20 Hz** |
| Zumbido de red (50/100 Hz) | — | −110 / −118 dB: no hay lazo de masa |
| Estéreo | sí | sí (L−R a solo 9,5 dB de L+R: imagen real) |
| Formato | 16 bit / 48 kHz | 16 bit / 48 kHz |

Es decir: **3–5 dB más limpia en la banda audible**, gratis y con un anclaje
más estable (el bus PCI no depende de en qué puerto se enchufe nada). Lo que
no mejora es el formato: sigue siendo 16/48. Para subir de ahí hace falta
otro cacharro — un preamp de phono decente y una interfaz USB con mejor ADC.

El jack frontal es **entrada de micro**, no line-in, pero funciona como tal:
`Mic Boost` está a 0 dB y el pin admite nivel de línea de sobra (con la
ganancia al mínimo los picos ya iban a −24 dBFS). Sigue con la polarización
de micro puesta (`Pin-ctls: 0x24: IN VREF_80`); quitarla con `hda-verb`
bajaría ese ruido subsónico en origen, pero exige `sudo` y no sobrevive a un
reinicio, así que se resuelve con el filtro.

## Estado en Homepage

La entrada **Vinilo** del grupo *Aplicaciones* (definida en
`apps-config/homepage/services.yaml`) enlaza al stream y muestra dos cosas:

- **El chip del contenedor** (`container: vinilo`): lo pinta Homepage con el
  estado real del daemon Docker. Responde a "¿está el capturador vivo?".
- **El widget `customapi`**: lee `vinilo.json`, que escribe el propio
  capturador cada 15 s con el nivel RMS de lo que está entrando. Responde a
  "¿está sonando algo ahora mismo?".

```json
{"estado":"Sonando","nivel":"-22.3 dB","emision":"Activa","actualizado":"2026-11-08T00:44:31+01:00"}
```

`emision`: `Activa` (emitiendo), `En reposo` (solo midiendo), `Parada`.
En la misma carpeta escriben también `vinilo-pista` (el capturador: último
cambio de pista), `vinilo-silencio` (el capturador: existe mientras dura un
silencio de ≥45 s; ver «Canal en Jellyfin») y `vinilo-tema.json` (el
reconocedor: lo que suena); ver «Reconocimiento».

El JSON va a `/opt/dockerapps/homepage-status/`, que ya sirve el contenedor
`homepage-status`. Los estados combinan las dos señales — si el aparato está
encendida (presencia de la tarjeta) y si entra audio (nivel RMS):

| `estado` | Qué significa |
|---|---|
| `Sonando` | Hay entrada y señal por encima del umbral |
| `En silencio` | Hay entrada, pero sin señal: entre canciones, sin disco puesto, o con el plato apagado |
| `Apagado` | La tarjeta no está: el USB del plato desenchufado (o el plato sin corriente, si alimenta el conversor), o `VINILO_ALSA_PATH` mal |
| `Error` | ffmpeg se ha caído. Esto sí hay que mirarlo (en rojo en Homepage) |
| `Arrancando` | Transitorio de los primeros 15 s, hasta la primera medida |

No hay sondeo ni tarea programada: el latido lo genera el mismo ffmpeg que
emite (`asetnsamples` + `astats` + `ametadata`), una medida por cada bloque de
15 segundos de audio.

**Calibración del umbral** (`VINILO_UMBRAL_DB`):

| Situación | Plato anterior (2026-09-05) | Plato nuevo, USB (2026-11-07) |
|---|---|---|
| Disco sonando | −21 a −38 dB | −20 a −37 dB |
| Hueco entre pistas (ruido de surco) | — | −42 a −53 dB |
| Plato parado / aguja levantada | −85 dB | −86 a −88 dB |
| **Umbral elegido** | **−50 dB** | sigue valiendo |

## Canal en Jellyfin

`vinilo.m3u` registra el tocadiscos como **dos canales** de **Live TV**, para
que salga en las apps de Jellyfin que ya hay en las teles sin teclear URLs:
*Vinilo (original)*, con el audio original (`canal.ts` → `/vinilo.ts`), y
*Vinilo (sin pops)*, con el limpio (`canal-limpio.ts`, copia del
mismo CGI hecha en el Dockerfile → `/vinilo-limpio.ts`). Los dos los emite el
mismo ffmpeg de `vinilo-video` (la imagen escalada una vez y codificada dos,
~8 % de un core más): arrancan, se paran y salen en la guía juntos, con los
mismos programas. Sin `VINILO_FUENTE_LIMPIO`, solo el original. Para
distinguirlos en la tele (pedido de Hugo): nombres *Vinilo (original)* y
*Vinilo (sin pops)*, números 1 y 2 (`tvg-chno`), logo propio
(`img/logo-limpio.png`, el de siempre con una franja «SIN POPS») y el sello
`img/sello-limpio.png` superpuesto en la esquina del vídeo del canal limpio.
Los dos PNG se generaron con Pillow (DejaVu Sans Bold) en la imagen de
`vinilo-reconocer`, que es la que tiene fuentes; el ffmpeg de `vinilo-local`
no las tiene (por eso el sello es una imagen y no `drawtext`).

Live TV espera **vídeo**: un canal de solo audio se ve como pantalla negra y,
peor, **no aparece en la pestaña Guía si no hay EPG** (parece que no hay
ningún canal, aunque esté en la pestaña Canales). Por eso hay dos piezas más:

- **`vinilo-video`** envuelve el audio con una **imagen**, la **ficha de lo
  que suena** (portada, canción, artista y disco; la pinta `vinilo-reconocer`,
  ver «Reconocimiento»), y lo publica como segundo mount, `/vinilo.ts`
  (MPEG-TS, H.264 720p a 2 fps + el MP3 copiado sin recodificar). También se
  abre en VLC: es la forma de ver la portada fuera de Jellyfin. Toma el audio
  del mount MP3, **no** de la entrada ALSA: si se cae, el audio de la casa
  sigue. Cuesta **~9% de un core** emitiendo (medido), 0% en reposo.

  La ficha (`/opt/dockerapps/vinilo/fondo/actual.png`) cambia en caliente:
  el demuxer `image2` con `-loop 1` vuelve a abrir el fichero en cada
  fotograma y el reconocedor la reemplaza con un rename atómico (comprobado:
  cambia en plena emisión). Si al arrancar aún no existe, emite
  `tocadiscos.png` y se reengancha a la ficha en cuanto aparece.

  Del 2026-11-07 hubo unas horas un vídeo en bucle de un plato girando
  (clip de Mixkit, copiado sin recodificar, ~1% de CPU); Hugo lo cambió por
  la imagen con la portada. El clip y su `preparar_video.sh` están en el
  historial de git.

  Se apaga solo, porque la entrada sigue capturando silencio aunque el plato
  esté apagado, y codificar vídeo 24 h al día para nadie no tiene sentido:

  | Situación | Qué hace |
  |---|---|
  | Nivel por encima de `VINILO_VIDEO_UMBRAL_DB` (−70 dB) **y ya existe el MP3** | Arranca el canal (~2 s) |
  | Por debajo, durante `VINILO_VIDEO_IDLE_MIN` (5 min), **sin oyentes** | Para el canal y retira el mount |
  | Por debajo, pero **con alguien viendo** | Sigue emitiendo: no se corta a media escucha |
  | Desaparece el MP3 (pausa desde el panel, capturador en reposo) | El canal termina al momento (`-shortest`) y la guía pasa a «Plato parado» |

  El nivel alto llega **antes** que el MP3 (el capturador mide en reposo y
  tarda unos segundos en emitir): sin esperar al mount, el canal arrancaba
  con 404, la guía ya decía «Sonando» y Jellyfin fallaba al abrirlo. Desde
  que quitas la pausa hasta que el canal se puede abrir pasan ~20–25 s (15 s
  de la primera medida + el paso a emitir + el sondeo de 2 s).

  Sin `-shortest`, el fondo infinito (la imagen en bucle) mantenía vivo a ffmpeg
  emitiendo vídeo mudo tras la pausa, y la guía seguía en «Sonando»
  (visto el 2026-11-07).

  El umbral de arranque (−70 dB) es más sensible que el de "Sonando" (−50) a
  propósito: con el plato girando y la aguja en un surco mudo ya se supera, o
  sea que el canal está listo antes de que empiece la música.

  También arranca **sin señal** si lo pide `canal.ts` (bandera `canal` en
  `/opt/dockerapps/vinilo/control/`, montada en solo lectura; vale 90 s): es
  lo que pasa al abrir el canal en Jellyfin con el plato parado o en pausa.
  Sin música, la guía no pasa a «Sonando»: se queda en «Plato parado».

  **Silencio largo**: el capturador (`detectar_pistas`, la misma medida de
  0,5 s) crea `vinilo-silencio` tras **45 s** seguidos por debajo de −42 dB y
  lo borra al volver la música (o al arrancar). Mientras exista, la guía dice
  «Plato parado» aunque el canal siga abierto; antes se quedaba con la última
  canción 5 min, o indefinidamente si alguien veía el canal (petición de Hugo,
  2026-11-08). Ojo: el surco final (~−51 dB) supera el umbral de arranque
  (−70) y cuenta como «señal»; por eso con silencio largo nunca se vuelve a
  «Sonando», o la guía oscilaría. Probado con audio sintético (aviso a los
  45 s; ninguno con el umbral a 60) y en real (aviso 45 s después de arrancar
  sin señal). El panel y la ficha siguen con la última canción hasta que el
  canal se para.

  El nivel lo lee del `vinilo.json` que escribe el capturador (montado en solo
  lectura), y los oyentes del `status-json.xsl` de Icecast.
- **La guía (XMLTV) con el estado del plato**, desde 2026-11-07. La escribe
  el propio `vinilo-video` (`escribir_guia` en `video.sh`, awk) en
  `/opt/dockerapps/jellyfin/config/vinilo-epg.xml`, que tiene montado (solo
  ese fichero; se escribe en el sitio, no con `mv`, por ser bind mount):

  | Cuándo | Programa «ahora» en Jellyfin |
  |---|---|
  | Arranca el canal (hay señal) | **♪ Sonando un disco**, imagen `sonando.png`; en cuanto hay canción reconocida, **♪ Canción — Artista** (ver «Reconocimiento») |
  | Se para (5 min sin señal ni oyentes), o arranca el contenedor sin señal | **Plato parado**, imagen `parado.png` (en gris) |
  | **45 s de silencio** con el canal aún abierto (fin de cara, plato parado, alguien viéndolo) | **Plato parado**; vuelve a la canción al volver la música |

  Tras escribirla **borra la copia que Jellyfin guarda en
  `cache/xmltv/<id>.xml`** (si no, Jellyfin la reutiliza y no relee la guía:
  pasó al probarlo) y lanza **Refresh Guide** por API (~3 s; solo hay este
  canal) con su propia clave, `VINILO_JELLYFIN_KEY` (fila `vinilo` de
  `ApiKeys`). Va ligado al arranque y parada del canal (y a cada canción
  reconocida), no al nivel, así que no oscila en los silencios entre
  canciones. El bloque del estado dura hasta pasado mañana y detrás van
  bloques diarios genéricos («Vinilo en directo») durante 3 años:
  si un refresco falla (reintenta cada 60 s), el estado viejo caduca solo y
  el canal nunca se queda sin guía.
- **Logo e imágenes** (`img/`: `logo.png`, `sonando.png`, `parado.png`,
  sacadas del clip de Mixkit que hubo de vídeo; `sonando.png` es también la
  ficha por defecto del reconocedor): van dentro de la imagen y las sirve `vinilo-control` en
  `http://vinilo-control:8010/img/`, que Jellyfin alcanza por la red de
  Docker. El logo del canal lo dan `tvg-logo` en la m3u y `<icon>` en la guía.

Ficheros y dónde vive la copia viva:

| Repo | Copia que lee Jellyfin |
|---|---|
| `vinilo/vinilo.m3u` | `/opt/dockerapps/jellyfin/config/vinilo.m3u` (copia a mano) |
| `escribir_guia` en `vinilo/video.sh` | `/opt/dockerapps/jellyfin/config/vinilo-epg.xml` (la escribe el contenedor) |

**Al tocar la m3u hay que copiarla a `/config` y refrescar**: `POST
/ScheduledTasks/Running/<id de RefreshGuide>` (o *Panel → Tareas → Refresh
Guide*). Al cambiar las imágenes: rebuild de la imagen y recrear
`vinilo-control`. El sintonizador y el proveedor se dieron de alta por
API (`/LiveTv/TunerHosts` y `/LiveTv/ListingProviders`); se revisan en *Panel
→ Live TV*.

### Abrir el canal lo arranca: `canal.ts`

Desde el 2026-11-08 la m3u de Jellyfin no apunta a Icecast sino a
**`http://vinilo-control:8010/canal.ts`**, un CGI del panel. Al abrir el
canal:

1. Si el mount `.ts` ya existe, redirige (302) a Icecast al momento.
2. Si no (reposo o **pausa**): quita la pausa, deja `forzar` (el capturador
   emite aunque no haya señal) y `canal` (vinilo-video arranca aunque no haya
   señal), espera a que aparezca el mount (máx. 40 s) y redirige. Medido
   desde pausa: **302 en 8 s**, con el canal emitiendo. Si no aparece, 503.
   Desde Jellyfin (2026-11-08): la acepta sin problema (espera y
   redirección); de abrir el canal en pausa a ver imagen, ~20 s.

Detalles con su porqué:
- Se llama **`.ts`** a propósito: Jellyfin decide cómo tratar un canal M3U por
  la **extensión de la URL** (`.ts` → flujo compartido sin más; sin extensión
  hace un HEAD; con otra, otro tipo de flujo). `httpd.conf` hace que los `.ts`
  de `/www` se ejecuten como CGI (`*.ts:/bin/sh`).
- busybox httpd no interpreta la cabecera `Status:` de un CGI: la línea de
  estado (`HTTP/1.0 302 Found`) la escribe el script entera.
- Destino según quién pregunte: por la red de Docker (`vinilo-control:8010`,
  Jellyfin) → `http://icecast:8000/vinilo.ts`; por la LAN (`servidor.lan:8010`,
  VLC con `vinilo.m3u`) → `http://servidor.lan:8000/vinilo.ts`.
- **Refrescar la guía no abre las URL de los canales** (solo lee la m3u):
  comprobado, 0 peticiones a `canal.ts` en un Refresh Guide. Si no fuera así,
  cada refresco quitaría la pausa.
- Cada petición queda en `docker logs vinilo-control` («canal.ts: …»).

La pública (`tocadiscos.example.org`) no sirve para esto: está tras Authelia y
Jellyfin no sabría autenticarse.

## Reconocimiento (Shazam)

**Registro para el grabador** (`reconocer/registro.py`, desde 2026-11-29): cada respuesta de Shazam que reconoce una canción añade una línea a `/opt/dockerapps/homepage-status/vinilo-reconocidas.jsonl` con `captura` (hora en que empezó a recibirse el trozo), `offset` (segundo de la canción en que empieza el trozo), canción y artista según Shazam y el disco deducido en ese momento. Las anticipaciones no se escriben. Se recorta a 7 días al arrancar. Lo lee `vinilo-grabar` para saber qué sonó y cuándo empezó cada canción ([`grabar/README.md`](grabar/README.md)). Tests: `docker run --rm --user 1000:1000 -e PYTHONDONTWRITEBYTECODE=1 -v ~/microserver/vinilo/reconocer:/r -w /r vinilo-grabar-test python -m pytest -q -p no:cacheprovider tests`.

Desde el 2026-11-07, `vinilo-reconocer` (`reconocer/reconocer.py`, Python +
**shazamio**, la API interna de Shazam: **no oficial**, decisión de Hugo;
puede dejar de funcionar sin aviso y el resto del vinilo sigue igual) dice
qué disco y qué canción suenan:

- **Cuándo**: solo con la emisión activa y estado `Sonando`.
  - **Al empezar cada pista**: el capturador detecta el hueco entre pistas
    (`detectar_pistas` en `capturar.sh`: nivel medio en ventanas de 0,5 s;
    hueco = ≥1,5 s por debajo de −42 dB, y pista nueva cuando una ventana pasa
    de −38) y lo publica en `/opt/dockerapps/homepage-status/vinilo-pista`
    («<epoch> <duración>»). El reconocedor coge el trozo **8 s después**: la
    canción sale en la guía, el panel y la ficha a los **~30 s** de empezar
    (medido: 32 s; 8 de espera + 12 de trozo + Shazam, MusicBrainz y la
    portada). Como mucho una
    consulta cada 20 s (un pasaje muy bajo puede dar varios «huecos»).
  - **Cada 2 min** (`VINILO_RECONOCER_SEG`), como red de seguridad para
    discos sin huecos (directos, temas encadenados).
  - Un hueco de ≥45 s (cambio de disco o de cara) reinicia la sesión del
    disco.
  - Medido el 2026-11-07 con el plato nuevo: canciones −20 a −37 dB; hueco
    −42 a −53 (el surco suena: no es silencio digital); aguja levantada −86;
    la canción nueva entra a −35. Sobre 4 min grabados detectó exactamente el
    movimiento de aguja y el paso a la canción siguiente, y nada dentro de
    las canciones (ni el final muy bajo de *Private Investigations*).
    **`silencedetect` no vale**: compara cada muestra suelta y los chasquidos
    del surco le rompen el silencio (no vio ese hueco).

  Cada vez lee 12 s del mount MP3 (se conecta solo esos segundos, así que no
  impide que el capturador pase a reposo) y se los manda a Shazam. Si falla
  la red o Shazam, espera 5 min. Si no reconoce, mantiene el tema anterior.
- **Salidas**:
  - `/opt/dockerapps/homepage-status/vinilo-tema.json`: `cancion`,
    `artista`, `album`, `ano`, `portada`, `musicbrainz` (id del disco),
    `shazam` (enlace) y `actualizado`. Disco, año y portada salen de
    MusicBrainz / Cover Art Archive; si MusicBrainz no responde, de Shazam
    (con `sello` y la portada de Apple a 800×800). `{}` sin emisión.
  - **Título del mount MP3** en Icecast (`/admin/metadata`, con la contraseña
    de fuente): «Artista - Canción [Álbum]» en VLC y apps de radio. El FLAC
    (Ogg) y el TS no lo llevan (el TS enseña la ficha).
  - **Guía de Jellyfin**: el programa es **la canción y el artista** («♪
    Tunnel of Love — Dire Straits»), con el disco y el año en la descripción
    y la portada como imagen. Se refresca con **cada canción** (~3 s de
    Jellyfin). Hasta el 2026-11-08 era el disco, pero la canción es lo fiable
    (la da Shazam; el disco es una deducción) y lo útil (pedido de Hugo).
  - **Créditos de la pista** (desde 2026-11-18, pedido de Hugo):
    `creditos()` en `reconocer.py` pide a MusicBrainz la edición elegida
    con sus relaciones (`recording-level-rels work-level-rels`, una
    petición por edición, en caché) y saca de la pista: posición («A3»),
    música, letra, arreglos, producción (la del disco si la pista no tiene;
    nunca la ejecutiva), hasta 6 músicos con su instrumento (traducidos los
    comunes) y el sello. Si la edición elegida no tiene créditos (muchas no
    los tienen), prueba hasta dos más del mismo disco, las de vinilo antes.
    Van en `creditos` de `vinilo-tema.json` y salen en la **ficha de la
    tele** (`ficha.py`: «cara B,
    pista 2» junto al disco y, sin letra, un renglón por papel, hasta 5; con
    letra, todos en un renglón pequeño en la cabecera, cortado con «…») y,
    música, letra y producción, en el panel. **En la guía no** (Hugo, el
    mismo día: la guía, solo la canción y el resto de la cara). Se piden en
    `preparar` y al anticipar; al llegar se repinta la ficha.
  - **Parrilla del resto de la cara** (desde 2026-11-18, pedido de Hugo):
    sabido el disco, al prever la siguiente (`Sesion.siguiente`, la misma
    edición que vota la anticipación) `reconocer.py` (`programar`) añade a
    `vinilo-tema.json` `inicio`/`fin` (epoch) de la que suena (por el offset
    de Shazam) y `proximas` (las que faltan de la cara, con su hora según las
    duraciones de MusicBrainz y `HUECO_GUIA` = 3 s entre pistas), más `tras`:
    «Fin de la cara A» (toca la vuelta) o «Fin del disco», bloque de 10 min.
    `video.sh` lo escribe como **un solo programa hasta el fin de la cara**:
    título, la que suena; descripción, el disco y «Después: 20:27 Naturaleza muerta ·
    20:32 1917 · 20:36 fin de la cara A» (hora local). Se probó un programa
    por canción (como una parrilla de tele) y se descartó el mismo día: la
    rejilla de Jellyfin no deja leer programas de ~5 min. Si falta la
    duración de la que suena no hay parrilla (solo la canción, como antes);
    si falta la de una siguiente, la lista acaba antes de ella. Si la que
    suena se alarga, todo se corre. Tras dar la vuelta, la cara nueva sale
    al confirmar Shazam la primera. La clave de refresco incluye la lista y
    el fin en minutos, así que la guía se rehace al preverla (justo después
    de reconocer cada canción).
  - **Panel**: portada, canción, artista y álbum.
  - **Ficha para el canal de vídeo** (`ficha.py`, Pillow): 1280×720 con la
    portada sobre un fondo hecho con ella misma desenfocada, y canción,
    artista y disco a la derecha (cortados con «…» si no caben). Sin tema, el
    plato con «♪ Sonando». En `/opt/dockerapps/vinilo/fondo/actual.png`
    (montado en `vinilo-video`, solo lectura).
    Con letra, otro diseño (ver «Letra en el canal»).
- **Qué disco es: MusicBrainz, no Shazam.** Shazam acierta la canción, pero
  el álbum que da es uno cualquiera de los que la contienen («Tunnel of Love»
  salió como el recopilatorio *Private Investigations* de 2005 cuando sonaba
  *Money for Nothing*). Para cada canción nueva se buscan en MusicBrainz las
  **ediciones** (releases) oficiales que la contienen y se cruzan con las de
  la sesión: el disco es una edición con *todas* las canciones. Entre las que
  quedan: editada en vinilo > álbum de estudio > recopilatorio > directo >
  single > la más antigua. Detalles que salieron al probarlo:
  - Se cruza por **edición**, no por disco: la edición de 2025 de *Brothers in
    Arms* lleva *Private Investigations* en directo como extra y, cruzando
    por disco, heredaba el vinilo de 1985 y ganaba.
  - Con sesión empezada, la canción se busca **solo dentro de los discos
    candidatos** (`rgid:(…)`): sin acotar, *Sultans of Swing* tiene cientos
    de grabaciones y la del recopilatorio quedaba fuera de la primera página.
    Si ahí no aparece, búsqueda general paginada (hasta 400) y disco nuevo.
  - **Canciones seguidas** (desde 2026-11-08): antes que vinilo, tipo y
    fecha, gana la edición en la que las canciones de la sesión van **una
    detrás de otra**, como han sonado. La búsqueda ya trae dónde está cada
    canción en cada edición (`track-offset`), sin peticiones extra. Con
    *Your Song* + *Rocket Man* ganaba *Greatest Hits* (1974, más antiguo,
    donde son la 1 y la 6) y sonaba *The Very Best of Elton John* (1990,
    la 1 y la 2). Así también acierta la anticipación (*Honky Cat*).
  - **Sesión** = mismo disco. Se reinicia sin emisión o tras ≥45 s sin música
    (cambiar de disco o darle la vuelta). Sin pausa entre discos, una canción
    de otro disco puede casar con una caja recopilatoria que tenga las dos.
  - Una petición a MusicBrainz por canción nueva, espaciadas ≥1,5 s (con
    peticiones seguidas devuelve 503) y con reintentos. Si no responde, queda
    el álbum de Shazam, limpio de coletillas de reedición («(Remastered)»,
    «(40th Anniversary)»…).
  - Probado con Dire Straits: cada canción suelta da su álbum original (*Love
    Over Gold*, *Brothers in Arms*, *Making Movies*); tres o más del
    recopilatorio dan *Money for Nothing* (1988), que era el que sonaba.
- **Letra en el canal** (desde 2026-11-08, `reconocer/letra.py`): la ficha
  pasa a cabecera pequeña (portada, canción, artista, disco) y debajo **un
  párrafo** de letra: 2 líneas ya cantadas, la actual en negrita blanca y las
  siguientes hasta llenar la pantalla. Párrafo y no una sola línea a
  propósito (Hugo): si la sincronía se va unos segundos, la línea buena sigue
  a la vista.
  - **Fuente: LRCLIB** (`lrclib.net/api/search`, comunitario, gratis, sin
    clave): letras con la marca de tiempo de cada línea (LRC). Shazam no da
    letra con estas canciones. Entre los resultados con letra sincronizada
    del mismo artista: el del disco que suena (MusicBrainz o Shazam) y, si
    no, la duración más repetida. Las letras solo viven en la memoria del
    reconocedor (caché de 500 canciones): ni disco ni log, que dice solo
    cuántas líneas.
  - **Sincronía**: Shazam devuelve `offset`, el segundo de la canción en que
    empieza el trozo; con el instante en que se empezó a recibir,
    `posición = offset + (ahora − t0) + VINILO_LETRA_DESFASE`. Cada consulta
    a Shazam de la misma canción la reajusta. El trozo y el canal salen del
    mismo mount y los dos entran con la ráfaga de Icecast (`burst-size`
    64 KB ≈ 1,6 s), que se compensa: con desfase 0 Hugo la vio a la par en
    la tele (2026-11-08, *Una calle de París*). `timeskew` del plato medido:
    0,03 % (despreciable). La tarea `animar()` mira la línea cada 0,25 s y repinta
    solo al cambiar (0,15 s por repintado: el fondo desenfocado y la portada
    se guardan por canción).
  - **Falsos positivos**: Shazam dio una vez *Safe and Sound* (Capital
    Cities) en mitad de Duncan Dhu. Si la canción **contradice el disco**
    de la sesión, la letra espera a que Shazam la dé dos veces seguidas (la
    segunda consulta se adelanta a 20 s). La **primera de un disco** (o de
    una cara) sale en cuanto Shazam la reconoce (~25 s): no hay con qué
    contradecirse y, si falla, la siguiente consulta corrige (Hugo, para no
    esperar ~1 min).
  - **Letra sin sincronizar** (si LRCLIB solo tiene `plainLyrics`; la
    sincronizada siempre manda): se reparten las líneas entre el 8 % y el
    92 % de la canción (intro y final suelen ser instrumentales) y se
    enseña **por páginas** de ~9 líneas, sin resaltar ninguna, con «letra
    sin sincronizar» abajo. Pasa de página cuando la estimación llega a la
    penúltima (las 2 últimas se repiten arriba en la siguiente). Decisión de
    Hugo: mejor una estimación con 9 líneas a la vista que nada.
  - **Se quita**: con un cambio de pista sin anticipación (vuelve si Shazam da otra vez la
    misma canción: pasaje bajo tomado por hueco), 20 s después del final de
    la letra, sin emisión, o si LRCLIB no tiene letra / es instrumental
    / LRCLIB no responde (ficha normal; el resto sigue).
- **Anticipar la canción siguiente** (desde 2026-11-08): **siempre** que
  se sepa el disco, ya con una canción reconocida, al cambiar de pista pasa **ya** a la siguiente (ficha, guía,
  título del MP3 y letra desde el primer segundo, contada desde la hora del
  cambio de pista en `vinilo-pista`) en vez de esperar ~30 s a Shazam, que
  la confirma a los ~20 s (y entonces no hace falta su segunda consulta);
  si no coincide, manda Shazam. En el log: «Siguiente prevista», «Anticipo»,
  «Shazam confirma la anticipada» o «Anticipación fallida».
  - **Qué viene detrás**: lista de canciones de las ediciones candidatas
    del disco elegido (MusicBrainz `release?release-group=…&inc=recordings`,
    una petición por disco, en caché). Valen las ediciones que tienen las canciones de la
    sesión **en el orden en que han sonado**; se vota la siguiente entre
    ellas (solo las de vinilo, si las hay: dan la cara, A/B). Si un vinilo
    encaja pero no tiene siguiente, es el final del disco y no se anticipa:
    la primera vez, tras la última de la cara B, anticipó un extra del CD
    con los chasquidos del surco final. Se prevé tras cada canción y su
    letra queda en caché.
  - **Ya con una canción**, aunque el disco sea una deducción (podría ser un
    recopilatorio): decisión de Hugo, «no perdemos nada»; si falla, Shazam
    corrige a los ~20 s.
  - **Solo si la que sonaba estaba acabando**: el hueco tiene que empezar
    entre 30 s antes y 20 s después de su final según la lista de canciones
    y la posición de Shazam. Hay ediciones en MusicBrainz sin duraciones: se
    prefiere una que las tenga y, si no, la duración de LRCLIB (sin ninguna,
    «No anticipo: no sé cuánto dura…»; pasó con *Your Song*). Un pasaje bajo a media canción que el
    capturador tome por hueco no la hace avanzar.
  - **Al dar la vuelta** (pedido de Hugo): tras la última de la cara A
    anticipa B1. El hueco de ≥45 s reinicia la sesión como siempre, pero la
    guarda; si Shazam confirma B1, se recupera (mismo disco, sigue
    anticipando). Si se pone otro disco, sale B1 hasta que Shazam lo
    corrige (~20 s).
  - **Tras la vuelta sin anticipar** (desde 2026-11-13, pedido de Hugo): la
    primera canción tras un hueco de ≥45 s se busca antes en los discos de la
    sesión guardada; si está, sigue ese disco con sus canciones («… es del
    disco de antes: otra cara»), también al pasar al 2.º disco de un doble
    (B → C). Antes buscaba entre todos y ganaba un recopilatorio: *Live in
    Paris* de Diana Krall, cara B, salió como *The Look of Love* (2016).
  - **Sin hueco: por tiempo** (desde 2026-11-13, pedido de Hugo). En los
    directos los aplausos enlazan las canciones y el nivel no baja de −42 dB
    (*Live in Paris*: ningún hueco entre A1 y A2, y A2 salió ~2,5 min tarde,
    con la consulta periódica). Cuando la que suena se agota según la
    posición de Shazam y la duración de MusicBrainz, pasa a la prevista
    igual («La canción se ha agotado…», «Anticipo por tiempo»). No al dar la
    vuelta (eso deja siempre hueco). Si llega un hueco hasta 30 s después,
    la canción empieza ahí (se reajusta la letra). Si Shazam dice que sigue
    la de antes (dura más que en MusicBrainz), esa canción ya no se pasa por
    tiempo, para no ir y volver.
  - **Guardas** (2026-11-13): si una consulta periódica de Shazam ya pilló la
    canción nueva, el cambio de pista que llega a la vez no anticipa la de
    después; y la misma canción dada dos veces seguidas (tras una
    anticipación fallida) no se repite en la sesión, que dejaba de casar con
    el orden de las ediciones y no preveía nada. Los títulos se comparan sin
    apóstrofos: MusicBrainz pone `I’ve` y Shazam `I've`, y una anticipación
    acertada se dio por fallida.
  - **Letra tras la vuelta** (2026-11-13): la anticipada con el hueco del
    final de la cara empieza a contar cuando acaba el hueco largo de la
    vuelta (antes contaba desde el final de la cara anterior). Y vale el
    offset negativo de Shazam (el trozo empieza un poco antes que su
    grabación: −2 s en *Devil May Care*): descartarlo dejó la canción
    confirmada sin letra.
  - **Falso positivo de Shazam a media cara** (2026-11-13: «Yeahhh» de The
    Whiteliner en mitad de «'S Wonderful»): antes borraba la sesión del
    disco. Ahora una canción que no casa con el disco guarda la sesión
    (se guardan las 3 últimas, también las de dar la vuelta), se vuelve a
    preguntar a Shazam a los 20 s (haya letra o no) y, hasta confirmarla, no
    se prevé ni anticipa nada a partir de ella. Si la siguiente es del disco
    guardado, se recupera («… es del disco de antes: se recupera»).
- **Letra con la sincronía de otra versión** (2026-11-13): LRCLIB copia el
  mismo LRC (mismas marcas) a otras versiones; el de «A Case of You» de
  estudio (296 s) está en las de *Live in Paris* (424 s, intro de piano más
  larga) y salía muy desfasado. Entre las entradas con ese LRC, es de la
  versión en la que la última línea cae más cerca del final sin pasarse; si
  la que suena dura >20 s distinto, se busca otro LRC de su duración (lo hay
  para «Just the Way You Are») y, si no, esa letra va por páginas («con la
  sincronía de otra versión: por páginas»). `letra.copiada()`.
- **Portada que no baja**: la ficha reintenta como mucho una vez por minuto;
  antes el fallo quedaba en caché y, como todo el disco comparte portada, se
  quedó sin ella (corte de red, 2026-11-13).
  - Probado contra MusicBrainz con *El grito del tiempo* (2026-11-08): A3,
    A4 → A5; A5, A6 → B1 con cambio de cara; con una sola canción también
    acierta (*Tu sonrisa* → *Señales en el cielo*, A6 → B1); fuera de
    orden, nada. Las pruebas detectan que falte la guarda de final de
    canción o la preferencia por el vinilo.
- **Portada**: la de Cover Art Archive del disco elegido (`front-500`, la del
  disco y no la de la reedición digital); si no hay, la de Shazam.
- Versiones fijadas en `reconocer/Dockerfile` (`shazamio==0.9.0`,
  `shazamio_core==2.0.0`, `pillow==13.0.0`, más `fonts-dejavu-core` para la
  ficha). Va aparte de `vinilo-local` porque `shazamio_core` es Rust sin
  ruedas para alpine (musl). Se construye con contexto `./vinilo` (para meter
  `img/sonando.png`).

## El panel de control

| Dónde | URL |
|---|---|
| Desde Homepage o fuera de casa | `https://tocadiscos.example.org/control` (tras Authelia) |
| En la LAN, sin login | `http://servidor.lan:8010/` |

Muestra estado, nivel y modo de emisión, lo que suena (portada, canción,
artista y disco, de `vinilo-tema.json`), un botón que alterna entre parar y
arrancar y un enlace **Escuchar**. También sirve `/vinilo.m3u` (ver «Cómo
escuchar») y las imágenes de `img/`. Por dentro solo maneja dos ficheros en
`/opt/dockerapps/vinilo/control/`:

| Fichero | Quién lo crea | Qué hace |
|---|---|---|
| `pausa` | El botón, o el capturador tras 15 min sin señal | Mientras exista, `capturar.sh` no arranca ningún ffmpeg y publica `Pausado` |
| `forzar` | El enlace *Escuchar* y `canal.ts` | Pide emisión aunque no haya señal. De un solo uso: lo borra el capturador al atenderlo |
| `canal` | `canal.ts` | vinilo-video arranca el canal aunque no haya señal (vale 90 s desde que se crea) |
| `regrabar` | El botón *Volver a grabar este disco* | `vinilo-grabar` sustituye las caras ya grabadas de ese disco (contiene su *release group*; se valida como UUID). La borra el grabador cuando las ha vuelto a grabar todas, o a las 24 h; *No volver a grabarlo* la quita antes |

Con `vinilo-grabar` desplegado, el panel enseña además una línea de grabación
(«● Grabando: probablemente Artista — Álbum» o «Última escucha: 5 canciones
guardadas de Álbum (21:05)»), leída de `/opt/dockerapps/vinilo-grabar/estado/estado.json`
(montado en `/grabar`). Sin ese fichero no sale nada. Tests del panel:
`docker run --rm -v ~/vinilo:/v:ro --entrypoint sh vinilo-local /v/tests/test_control_cgi.sh`.

`forzar` existe porque en reposo no hay mount y el stream daría 404: al pulsar
*Escuchar* se pide la emisión y se abre el **reproductor** del panel, que
reintenta cada 2 s hasta que aparece el mount (medido: ~8 s). Si el oyente se
queda, lo mantiene vivo el recuento de oyentes; si no, en `VINILO_IDLE_MIN` se
vuelve al reposo.

El reproductor (2026-11-29) es un `<audio>` con Media Session en la propia
página: sigue sonando con la pantalla bloqueada o en otra app, y la pantalla
de bloqueo enseña portada, canción y disco (`?accion=tema`, cada 15 s). El ▶
vuelve a pedir la emisión (`?accion=pedir`), por si tras una pausa larga el
capturador está en reposo. Por la URL pública el stream va por el mismo origen
(vale la sesión de Authelia); desde la LAN, a Icecast directo
(`http://<host>:8000/…`), y entonces ofrece también «Abrir en VLC» (iPhone,
`vlc-x-callback://`) u «otra app» (Android, `intent://`). Con su manifiesto
(`?accion=manifiesto`, icono `?accion=icono` = `img/logo.png`) se puede añadir
a la pantalla de inicio como app; en iOS esa app tiene sus propias cookies y
pide el login de Authelia una vez. Todo va por el CGI porque, por Traefik,
el panel solo recibe `/` y `/control…`.

Detalles con su porqué, por si alguien los toca:

- Tras *Parar* o *Arrancar* el panel **redirige (303) a la URL sin la
  acción** (`Location: ?`). Antes la página se quedaba en `?accion=parar` y su
  refresco automático de 15 s volvía a pausar cada vez: deshizo la pausa que
  quita `canal.ts` y el canal no arrancó desde Jellyfin (2026-11-08).

- El httpd de busybox (que viene en `busybox-extras`, no en el busybox base
  de alpine) **no sabe usar un `.cgi` como índice**, así que la vía pública
  usa un `replacepath` a `/control.cgi` — no un `stripprefix` — y la LAN se
  cubre con un `index.html` que redirige. La query string, que es la que
  lleva la acción del botón, se conserva.
- El estado `Pausado` se reescribe en cada vuelta del bucle y no solo al
  entrar en pausa: al matar ffmpeg, su parser todavía alcanza a publicar una
  última medida y dejaría el widget diciendo `En silencio`.
- **Parar el pipeline no basta con matar el subshell**: ffmpeg es su nieto y
  solo se entera cuando escribe en el pipe roto, lo que con latidos cada 15 s
  puede tardar. Hay que matarlo aparte (`pkill -x ffmpeg`) y **esperar a que
  suelte la tarjeta**, o el arranque siguiente se encuentra
  `cannot open audio device hw:N,0 (Resource busy)` y la captura no vuelve.
  Pasó de verdad al arrancar desde el panel.

## Diagnóstico

```bash
docker logs -n 30 vinilo                                   # ¿encuentra la tarjeta?
cat /opt/dockerapps/homepage-status/vinilo.json            # estado que ve Homepage
curl -s http://servidor.lan:8000/status-json.xsl | jq .       # ¿hay fuente conectada?
ls -l /dev/snd/by-id/ /dev/snd/by-path/                   # ¿sigue enchufado?
docker logs vinilo 2>&1 | grep 'pista nueva' | tail       # ¿detecta los cambios de pista?
docker logs -n 20 vinilo-reconocer                         # qué reconoce y qué disco deduce
cat /opt/dockerapps/homepage-status/vinilo-tema.json       # lo que suena ahora
docker logs vinilo-video 2>&1 | grep 'Guía'                # refrescos de la guía de Jellyfin
```

**Si cambias la entrada** (otra tarjeta, o vuelta al jack frontal,
`pci-0000:00:1f.3`): `ls /dev/snd/by-id/ /dev/snd/by-path/`, copia el nombre a
`VINILO_ALSA_PATH` en `.env` y `docker compose up -d vinilo`.
`configurar_mixer` solo fija `Input Source` y `Capture` si la tarjeta los
tiene; otro cacharro con controles distintos necesitará retocarlo.

Mientras `vinilo` esté en marcha ocupa la entrada de audio: para grabar o
usarla desde otro sitio, `docker stop vinilo` primero.

## Mantenimiento

`vinilo-local`, `vinilo-grabar-local` y `vinilo-reconocer-local` son imágenes locales: WUD **no**
las vigila. Desde el 2026-12-16 las reconstruye cada domingo el eslabón `reconstruir_locales`
(`procesos-planificados/reconstruir-locales/`: base y paquetes nuevos, tests, vuelta atrás; no toca
nada si el plato suena o se graba). A mano, si hace falta:

```bash
cd ~/microserver && docker compose build --pull vinilo vinilo-reconocer && docker compose up -d vinilo vinilo-video vinilo-control vinilo-reconocer
```

## Decisiones y lo descartado

- **Snapcast** (multiroom sincronizado) se montó el 2026-09-05 y se quitó el
  2026-09-09 porque no se usaba, no por un fallo técnico: funcionaba. Si se
  pide multiroom, ya está probado.
- **Conversor USB de salida**: el HRT Music Streamer II es un DAC de salida
  (su `stream0` solo declara `Playback`); no puede digitalizar nada.
- **Retasking del jack** (quitar `VREF_80` del pin 0x19): exige `hda-verb` y
  CAP_SYS_RAWIO, que el contenedor no tiene ni con `/dev/snd` entero. No hace
  falta, lo resuelve el filtro; y no sobrevive a un reinicio.
- **Comparar dos entradas**: conectarlas a la vez, medirlas en paralelo con el
  mismo pasaje, igualar los picos con la ganancia (lo que suena más alto
  parece mejor) y emitir cada una a su mount (`/antiguo.flac`, `/nuevo.flac`)
  como procesos sueltos dentro de `vinilo`.
- **Canal de radio en Jellyfin** en vez de tele: el sintonizador M3U no
  distingue radio de tele (no lee ningún atributo para eso y mete siempre
  una pista de vídeo de relleno; mirado en el código, 2026-11-07). Un mount de
  solo audio se veía en negro: por eso el canal lleva vídeo.
- **Pendiente**: probar el canal de Live TV en los dispositivos reales
  (FireTV y AndroidTV).
