#!/bin/sh
# Capturador del tocadiscos USB (contenedor "vinilo").
#
# La entrada ALSA solo admite UN lector a la vez, así que se captura una sola
# vez y se reparte en tres salidas del mismo ffmpeg:
#   - Icecast  -> MP3, para cualquier trasto con navegador o VLC
#   - FIFO PCM -> snapserver, para el multiroom sincronizado
#   - nivel    -> RMS cada N segundos, para el JSON que pinta Homepage
#
# El tocadiscos se apaga cuando no se usa, y al apagarlo desaparece de
# /dev/snd. Eso NO es una avería: el script se queda esperando a que vuelva y
# lo publica como "Apagado". Solo se llama "Error" a que ffmpeg se caiga con
# el aparato encendido, que sí es algo que mirar (CLAUDE.md, "automatismos que
# fallan en silencio": el estado siempre se publica, nunca se calla).
set -eu

ALSA_PATH="${VINILO_ALSA_PATH:?falta VINILO_ALSA_PATH (ruta USB dentro de /dev/snd/by-path)}"
: "${ICECAST_SOURCE_PASSWORD:?falta ICECAST_SOURCE_PASSWORD}"
FIFO="${VINILO_FIFO:-/fifo/snapfifo}"
RATE="${VINILO_RATE:-48000}"
BITRATE="${VINILO_BITRATE:-320k}"
MOUNT="${VINILO_MOUNT:-/vinilo.mp3}"
MOUNT_FLAC="${VINILO_MOUNT_FLAC:-/vinilo.flac}"
# Ganancia analógica de captura (control 'Mic', 0-35). Calibrada midiendo el
# stream: 30 deja los picos en torno a -6 dBFS, con margen y sin recorte.
GANANCIA="${VINILO_GANANCIA:-30}"
ESTADO_JSON="${VINILO_ESTADO_JSON:-/estado/vinilo.json}"
# Por encima de este RMS se considera que suena música y no ruido de fondo.
UMBRAL="${VINILO_UMBRAL_DB:--50}"
# Cada cuántos segundos se recalcula el nivel (un frame de audio por medida).
PERIODO="${VINILO_ESTADO_SEG:-15}"
# Cada cuánto se mira si el tocadiscos ha vuelto.
ESPERA="${VINILO_ESPERA_SEG:-5}"

# --- Estado para Homepage -----------------------------------------------
# Se escribe con tmp+mv para que Homepage nunca lea un JSON a medias.
estado_activo=si
[ -d "$(dirname "$ESTADO_JSON")" ] || {
    echo "AVISO: no existe $(dirname "$ESTADO_JSON"); sigo emitiendo sin estado para Homepage." >&2
    estado_activo=no
}

escribir_estado() {
    [ "$estado_activo" = si ] || return 0
    off=$(date +%z)                       # +0200 -> +02:00 (ISO que entiende JS)
    printf '{"estado":"%s","nivel":"%s","actualizado":"%s%s:%s"}\n' \
        "$1" "$2" "$(date +%Y-%m-%dT%H:%M:%S)" "${off%??}" "${off#???}" \
        > "${ESTADO_JSON}.tmp" && mv -f "${ESTADO_JSON}.tmp" "$ESTADO_JSON"
}

# El bucle de espera pasa por aquí cada pocos segundos: solo se loguean los
# cambios, para que "docker logs vinilo" siga siendo legible.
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
    card="$1"
    # El AGC comprime la dinámica y bombea en los pasajes fuertes: para música
    # es justo lo que no se quiere.
    if amixer -c "$card" sset 'Auto Gain Control' off >/dev/null 2>&1; then
        echo "Mixer: AGC desactivado."
    else
        echo "AVISO: no pude desactivar el AGC (¿otro modelo de conversor?)." >&2
    fi
    if amixer -c "$card" sset 'Mic' "$GANANCIA" >/dev/null 2>&1; then
        echo "Mixer: ganancia de captura fijada en $GANANCIA."
    else
        echo "AVISO: no pude fijar la ganancia de captura en $GANANCIA." >&2
    fi
}

# Lee el stderr de ffmpeg, saca el RMS de las líneas de ametadata (una cada
# $PERIODO s) y lo traduce a estado. Lo que no es una medida se reenvía tal
# cual a la salida, para que "docker logs vinilo" siga sirviendo de algo.
procesar_niveles() {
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
        escribir_estado "$estado" "$nivel"
    done
}

# Emite hasta que ffmpeg termine (por error o porque se fue el tocadiscos).
#   -y: el FIFO ya existe (lo crea snapserver) y ffmpeg se niega a abrir un
#       fichero existente sin él; O_TRUNC no afecta a un FIFO.
#   -password: mantiene la contraseña fuera de la URL, que ffmpeg sí imprime
#       en sus mensajes de error.
#   3ª salida: asetnsamples agrupa el audio en frames de $PERIODO segundos,
#       astats saca el RMS de cada uno y ametadata lo imprime. Un latido por
#       frame, sin sondeos ni cron.
#       OJO: ametadata tiene que escribir por el LOG (sin "file="), que va a
#       stderr y sale al momento. Con "file=-" pasa por el avio de ffmpeg,
#       que bufferiza ~4 KB: con latidos de 50 bytes el estado tardaría horas
#       en aparecer. Por eso también -loglevel info (el log de los filtros es
#       de nivel info) y -nostats (si no, la línea de progreso inunda).
emitir() {
    ffmpeg -hide_banner -loglevel info -nostats -nostdin -y \
        -f alsa -ac 2 -ar "$RATE" -i "hw:$1,0" \
        -map 0:a -c:a libmp3lame -b:a "$BITRATE" \
            -f mp3 -content_type audio/mpeg \
            -ice_name "Vinilo" \
            -ice_description "Tocadiscos USB de srv3" \
            -ice_genre "Vinyl" \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@icecast:8000${MOUNT}" \
        -map 0:a -c:a flac -f ogg -content_type audio/ogg \
            -ice_name "Vinilo (sin pérdida)" \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@icecast:8000${MOUNT_FLAC}" \
        -map 0:a -c:a pcm_s16le -f s16le "$FIFO" \
        -map 0:a -af "asetnsamples=n=$((PERIODO * RATE)):p=0,astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level" \
            -f null /dev/null \
        2>&1 | procesar_niveles
}

trap 'kill 0' INT TERM

while :; do
    if ! card=$(resolver_card); then
        escribir_estado "Apagado" "—"
        log_cambio "Tocadiscos ausente en $ALSA_PATH (apagado o desenchufado); esperando a que vuelva."
        sleep "$ESPERA"
        continue
    fi

    if [ ! -p "$FIFO" ]; then
        escribir_estado "Error" "—"
        log_cambio "ERROR: no existe el FIFO $FIFO. ¿Arrancó snapserver?"
        sleep "$ESPERA"
        continue
    fi

    log_cambio "Tocadiscos: $ALSA_PATH -> hw:$card,0 (${RATE} Hz, estéreo)"
    configurar_mixer "$card"
    escribir_estado "Arrancando" "—"
    emitir "$card" || true

    # ffmpeg ha terminado: distinguir "lo han apagado" de "algo va mal".
    if resolver_card >/dev/null 2>&1; then
        escribir_estado "Error" "—"
        log_cambio "ffmpeg ha terminado con el tocadiscos aún presente; reintento cada ${ESPERA}s."
    else
        escribir_estado "Apagado" "—"
        log_cambio "Tocadiscos desconectado; esperando a que vuelva."
    fi
    sleep "$ESPERA"
done
