#!/bin/sh
# Capturador del tocadiscos USB (contenedor "vinilo").
#
# La entrada ALSA solo admite UN lector a la vez, así que se captura una sola
# vez y se reparte en varias salidas del mismo ffmpeg:
#   - Icecast MP3  -> para cualquier trasto con navegador o VLC
#   - Icecast FLAC -> lo mismo, sin pérdida
#   - FIFO PCM     -> snapserver, para el multiroom sincronizado
#   - nivel        -> RMS cada N segundos, para el JSON que pinta Homepage
#
# Tres modos, porque el conversor USB sigue enchufado (y capturando silencio)
# aunque el plato esté apagado, y codificar tres formatos para nadie cuesta
# ~19% de un core las 24 horas:
#
#   completo -> todas las salidas. Cuando hay señal, o alguien escuchando.
#   medida   -> solo la entrada ALSA y el análisis de nivel, sin codificar
#               nada. Es el reposo: cuesta una fracción, y es lo que permite
#               enterarse de que ha vuelto la música.
#   pausado  -> ni ffmpeg. Lo activa el botón de Homepage (fichero "pausa");
#               libera la entrada ALSA, así que también sirve para grabar.
set -eu

ALSA_PATH="${VINILO_ALSA_PATH:?falta VINILO_ALSA_PATH (ruta USB dentro de /dev/snd/by-path)}"
: "${ICECAST_SOURCE_PASSWORD:?falta ICECAST_SOURCE_PASSWORD}"
FIFO="${VINILO_FIFO:-/fifo/snapfifo}"
RATE="${VINILO_RATE:-48000}"
BITRATE="${VINILO_BITRATE:-320k}"
ICECAST="${VINILO_ICECAST:-icecast:8000}"
MOUNT="${VINILO_MOUNT:-/vinilo.mp3}"
MOUNT_FLAC="${VINILO_MOUNT_FLAC:-/vinilo.flac}"
ESTADO_JSON="${VINILO_ESTADO_JSON:-/estado/vinilo.json}"
PAUSA="${VINILO_PAUSA:-/control/pausa}"
# Bandera de un solo uso que deja el panel al pulsar "Escuchar": arranca la
# emisión aunque no haya señal, para que quien abre la URL no se encuentre un
# 404 mientras el plato calienta. A partir de ahí mandan la señal y los oyentes.
FORZAR="${VINILO_FORZAR:-/control/forzar}"
# Ganancia analógica de captura (control 'Mic', 0-35). Calibrada midiendo el
# stream: 30 deja los picos en torno a -6 dBFS, con margen y sin recorte.
GANANCIA="${VINILO_GANANCIA:-30}"
# Por encima de este RMS se considera que suena música y no ruido de fondo.
UMBRAL="${VINILO_UMBRAL_DB:--50}"
# Nivel a partir del cual merece la pena emitir (más sensible que el de
# "Sonando": con el plato girando y la aguja en un surco mudo ya se pasa).
UMBRAL_EMITIR="${VINILO_EMITIR_UMBRAL_DB:--70}"
# Minutos por debajo de ese umbral, y sin nadie escuchando, antes de volver
# al reposo.
IDLE_MIN="${VINILO_IDLE_MIN:-5}"
# Cada cuántos segundos se recalcula el nivel (un frame de audio por medida).
PERIODO="${VINILO_ESTADO_SEG:-15}"
# Cada cuánto se revisa si hay que cambiar de modo.
SONDEO="${VINILO_SONDEO_SEG:-5}"
ESPERA="${VINILO_ESPERA_SEG:-5}"

# --- Estado para Homepage -----------------------------------------------
estado_activo=si
[ -d "$(dirname "$ESTADO_JSON")" ] || {
    echo "AVISO: no existe $(dirname "$ESTADO_JSON"); sigo emitiendo sin estado para Homepage." >&2
    estado_activo=no
}

# Se escribe con tmp+mv para que Homepage nunca lea un JSON a medias.
# $1 = estado, $2 = nivel, $3 = emisión (Activa | En reposo | Parada)
escribir_estado() {
    [ "$estado_activo" = si ] || return 0
    off=$(date +%z)                       # +0200 -> +02:00 (ISO que entiende JS)
    printf '{"estado":"%s","nivel":"%s","emision":"%s","actualizado":"%s%s:%s"}\n' \
        "$1" "$2" "$3" "$(date +%Y-%m-%dT%H:%M:%S)" "${off%??}" "${off#???}" \
        > "${ESTADO_JSON}.tmp" && mv -f "${ESTADO_JSON}.tmp" "$ESTADO_JSON"
}

ultimo_log=""
log_cambio() {
    [ "$1" = "$ultimo_log" ] && return 0
    ultimo_log="$1"
    echo "$1"
}

# Índice de tarjeta ALSA a partir de la ruta del puerto USB. El índice
# (card 0, 1, ...) depende del orden de arranque y puede bailar; la ruta del
# puerto no. El dispositivo no tiene número de serie, así que el puerto es el
# único ancla estable (mismo criterio que las bahías de disco).
resolver_card() {
    ctrl=$(readlink -f "/dev/snd/by-path/$ALSA_PATH" 2>/dev/null || true)
    case "$ctrl" in
        */controlC[0-9]*) printf '%s' "${ctrl##*/controlC}" ;;
        *) return 1 ;;
    esac
}

# El conversor viene de fábrica con el AGC puesto y una ganancia baja. Los
# ajustes de ALSA no sobreviven a desenchufar el aparato, así que se reaplican
# cada vez que aparece. Si fallan no se aborta: el audio es lo importante, pero
# se avisa (nada de fallar en silencio).
configurar_mixer() {
    # El AGC comprime la dinámica y bombea en los pasajes fuertes: para música
    # es justo lo que no se quiere.
    if amixer -c "$1" sset 'Auto Gain Control' off >/dev/null 2>&1; then
        echo "Mixer: AGC desactivado."
    else
        echo "AVISO: no pude desactivar el AGC (¿otro modelo de conversor?)." >&2
    fi
    if amixer -c "$1" sset 'Mic' "$GANANCIA" >/dev/null 2>&1; then
        echo "Mixer: ganancia de captura fijada en $GANANCIA."
    else
        echo "AVISO: no pude fijar la ganancia de captura en $GANANCIA." >&2
    fi
}

# Lee el stderr de ffmpeg, saca el RMS de las líneas de ametadata (una cada
# $PERIODO s) y lo traduce a estado. Lo que no es una medida se reenvía tal
# cual a la salida, para que "docker logs vinilo" siga sirviendo de algo.
# $1 = texto de emisión que acompaña al estado.
procesar_niveles() {
    emision="$1"
    ultimo=""
    while IFS= read -r linea; do
        case "$linea" in
            *lavfi.astats.Overall.RMS_level=*) rms="${linea##*RMS_level=}" ;;
            *Parsed_ametadata*) continue ;;   # el "frame:N pts:..." de cada medida
            *) printf '%s\n' "$linea"; continue ;;
        esac
        case "$rms" in
            *inf*|"")   # silencio digital absoluto
                estado="En silencio"; nivel="—" ;;
            *)
                nivel="$(awk -v v="$rms" 'BEGIN{printf "%.1f dB", v+0}')"
                if awk -v v="$rms" -v u="$UMBRAL" 'BEGIN{exit !(v+0 > u+0)}'; then
                    estado="Sonando"
                else
                    estado="En silencio"
                fi ;;
        esac
        # Al log solo los cambios: una línea cada $PERIODO s no la quiere nadie.
        if [ "$estado" != "$ultimo" ]; then
            echo "estado: $estado ($nivel)"
            ultimo="$estado"
        fi
        escribir_estado "$estado" "$nivel" "$emision"
    done
}

# Filtro de análisis: asetnsamples agrupa el audio en frames de $PERIODO
# segundos, astats saca el RMS de cada uno y ametadata lo imprime. Un latido
# por frame, sin sondeos ni cron.
# OJO: ametadata tiene que escribir por el LOG (sin "file="), que va a stderr
# y sale al momento. Con "file=-" pasa por el avio de ffmpeg, que bufferiza
# ~4 KB: con latidos de 50 bytes el estado tardaría horas en aparecer. Por eso
# también -loglevel info (el log de los filtros es de nivel info) y -nostats.
# Solo mide: ni codifica ni publica nada. Es el reposo.
ffmpeg_medida() {
    ffmpeg -hide_banner -loglevel info -nostats -nostdin \
        -f alsa -ac 2 -ar "$RATE" -i "hw:$1,0" \
        -map 0:a -af "asetnsamples=n=$((PERIODO * RATE)):p=0,astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level" \
            -f null /dev/null 2>&1
}

# Todas las salidas.
#   -y: el FIFO ya existe (lo crea snapserver) y ffmpeg se niega a abrir un
#       fichero existente sin él; O_TRUNC no afecta a un FIFO.
#   -password: mantiene la contraseña fuera de la URL, que ffmpeg sí imprime
#       en sus mensajes de error.
ffmpeg_completo() {
    ffmpeg -hide_banner -loglevel info -nostats -nostdin -y \
        -f alsa -ac 2 -ar "$RATE" -i "hw:$1,0" \
        -map 0:a -c:a libmp3lame -b:a "$BITRATE" \
            -f mp3 -content_type audio/mpeg \
            -ice_name "Vinilo" \
            -ice_description "Tocadiscos USB de srv3" \
            -ice_genre "Vinyl" \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@$ICECAST$MOUNT" \
        -map 0:a -c:a flac -f ogg -content_type audio/ogg \
            -ice_name "Vinilo (sin pérdida)" \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@$ICECAST$MOUNT_FLAC" \
        -map 0:a -c:a pcm_s16le -f s16le "$FIFO" \
        -map 0:a -af "asetnsamples=n=$((PERIODO * RATE)):p=0,astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level" \
            -f null /dev/null 2>&1
}

# --- Gestión del proceso ------------------------------------------------
pid=""
modo=""

parar_ffmpeg() {
    [ -n "$pid" ] || { pid=""; modo=""; return 0; }
    kill "$pid" 2>/dev/null || true
    # Matar el subshell del pipeline NO arrastra a ffmpeg, que es su nieto y
    # solo se entera cuando escribe en el pipe roto (con latidos cada 15 s,
    # puede tardar). Hay que matarlo aparte y, sobre todo, ESPERAR a que
    # suelte la tarjeta: si no, el siguiente arranque se encuentra la entrada
    # ocupada ("cannot open audio device hw:N,0 (Resource busy)") y la captura
    # no vuelve. Fallo real al quitar la pausa desde el panel.
    pkill -TERM -x ffmpeg 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
    i=0
    while pkill -0 -x ffmpeg 2>/dev/null; do
        i=$((i + 1))
        if [ "$i" -gt 10 ]; then
            pkill -KILL -x ffmpeg 2>/dev/null || true
            sleep 1
            break
        fi
        sleep 1
    done
    pid=""
    modo=""
}

arrancar_ffmpeg() {  # $1 = medida|completo, $2 = card
    if [ "$1" = completo ]; then
        ( ffmpeg_completo "$2" | procesar_niveles "Activa" ) &
    else
        ( ffmpeg_medida "$2" | procesar_niveles "En reposo" ) &
    fi
    pid=$!
    modo="$1"
}

# Nivel que acaba de publicar el propio parser.
nivel_actual() {
    jq -r '.nivel // ""' "$ESTADO_JSON" 2>/dev/null | grep -oE '^-?[0-9]+([.][0-9]+)?' || true
}

hay_senal() {
    n="$(nivel_actual)"
    [ -n "$n" ] || return 1
    awk -v v="$n" -v u="$UMBRAL_EMITIR" 'BEGIN{exit !(v+0 > u+0)}'
}

# Oyentes de los mounts de audio: mientras alguien escuche no se vuelve al
# reposo, por muy callado que esté el disco.
hay_oyentes() {
    total=$(wget -q -O - --timeout=4 "http://$ICECAST/status-json.xsl" 2>/dev/null \
        | jq -r '[.icestats.source] | flatten | map(.listeners // 0) | add // 0' 2>/dev/null)
    [ -n "$total" ] && [ "$total" -gt 0 ] 2>/dev/null
}

trap 'kill 0' INT TERM

silencio_desde=0

while :; do
    # 1) ¿Está el aparato?
    if ! card=$(resolver_card); then
        parar_ffmpeg
        escribir_estado "Apagado" "—" "Parada"
        log_cambio "Tocadiscos ausente en $ALSA_PATH (apagado o desenchufado); esperando a que vuelva."
        sleep "$ESPERA"
        continue
    fi

    # 2) ¿Pausa manual desde Homepage?
    if [ -f "$PAUSA" ]; then
        if [ -n "$pid" ] || [ "$modo" != pausado ]; then
            parar_ffmpeg
            modo=pausado
            log_cambio "Pausado a mano ($PAUSA): la entrada de audio queda libre."
        fi
        # Se reescribe en cada vuelta y no solo al entrar en pausa: al matar
        # ffmpeg, su parser aún alcanza a publicar una última medida y dejaría
        # el widget diciendo "En silencio" cuando en realidad está parado.
        escribir_estado "Pausado" "—" "Parada"
        sleep "$SONDEO"
        continue
    fi
    [ "$modo" = pausado ] && { modo=""; log_cambio "Pausa quitada: vuelvo a vigilar la entrada."; }

    # 3) ¿Se ha caído ffmpeg por su cuenta?
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
        wait "$pid" 2>/dev/null || true
        pid=""; modo=""
        log_cambio "ffmpeg ha terminado; reintento en ${ESPERA}s."
        sleep "$ESPERA"
        continue
    fi

    # 4) Sin ffmpeg: arrancar midiendo (el modo barato) y aplicar el mixer.
    if [ -z "$pid" ]; then
        [ -p "$FIFO" ] || {
            escribir_estado "Error" "—" "Parada"
            log_cambio "ERROR: no existe el FIFO $FIFO. ¿Arrancó snapserver?"
            sleep "$ESPERA"
            continue
        }
        log_cambio "Tocadiscos: $ALSA_PATH -> hw:$card,0 (${RATE} Hz, estéreo)"
        configurar_mixer "$card"
        # Transitorio: hasta la primera medida pasan $PERIODO segundos, y sin
        # esto el widget se quedaría con el estado anterior (típicamente
        # "Pausado", justo después de arrancarlo desde el panel).
        escribir_estado "Arrancando" "—" "Activándose"
        arrancar_ffmpeg medida "$card"
        sleep "$SONDEO"
        continue
    fi

    # 5) Decidir el modo según la señal y quién esté escuchando.
    if hay_senal || hay_oyentes || [ -f "$FORZAR" ]; then
        silencio_desde=0
        if [ "$modo" != completo ]; then
            if [ -f "$FORZAR" ]; then
                log_cambio "Emisión pedida desde el panel: arrancando."
            else
                log_cambio "Hay señal: emitiendo a Icecast y Snapcast."
            fi
            parar_ffmpeg
            arrancar_ffmpeg completo "$card"
        fi
        # De un solo uso: ya está servida. Si el que la pidió se conecta, lo
        # mantiene vivo hay_oyentes; si no, en $IDLE_MIN vuelve al reposo.
        [ -f "$FORZAR" ] && rm -f "$FORZAR" 2>/dev/null
    elif [ "$modo" = completo ]; then
        [ "$silencio_desde" -eq 0 ] && silencio_desde="$(date +%s)"
        if [ $(( $(date +%s) - silencio_desde )) -ge $((IDLE_MIN * 60)) ]; then
            log_cambio "Sin señal desde hace ${IDLE_MIN} min y sin oyentes: vuelvo al reposo."
            parar_ffmpeg
            arrancar_ffmpeg medida "$card"
            silencio_desde=0
        fi
    fi

    sleep "$SONDEO"
done
