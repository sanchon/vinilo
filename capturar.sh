#!/bin/sh
# Capturador del tocadiscos USB (contenedor "vinilo").
#
# La entrada ALSA solo admite UN lector a la vez, así que se captura una sola
# vez y se reparte en tres salidas del mismo ffmpeg:
#   - Icecast  -> MP3, para cualquier trasto con navegador o VLC
#   - FIFO PCM -> snapserver, para el multiroom sincronizado
#   - nivel    -> RMS cada N segundos, para el JSON que pinta Homepage
#
# Todo lo que puede faltar se comprueba ANTES de arrancar y sale con rc!=0
# (restart: unless-stopped lo reintenta). Nunca queda "arrancado" sin emitir
# -- ver CLAUDE.md, "automatismos que fallan en silencio".
set -eu

ALSA_PATH="${VINILO_ALSA_PATH:?falta VINILO_ALSA_PATH (ruta USB dentro de /dev/snd/by-path)}"
: "${ICECAST_SOURCE_PASSWORD:?falta ICECAST_SOURCE_PASSWORD}"
FIFO="${VINILO_FIFO:-/fifo/snapfifo}"
RATE="${VINILO_RATE:-48000}"
BITRATE="${VINILO_BITRATE:-320k}"
MOUNT="${VINILO_MOUNT:-/vinilo.mp3}"
ESTADO_JSON="${VINILO_ESTADO_JSON:-/estado/vinilo.json}"
# Por encima de este RMS se considera que suena música y no ruido de fondo.
UMBRAL="${VINILO_UMBRAL_DB:--50}"
# Cada cuántos segundos se recalcula el nivel (un frame de audio por medida).
PERIODO="${VINILO_ESTADO_SEG:-15}"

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

# Lee el stderr de ffmpeg, saca el RMS de las líneas de ametadata (una cada
# $PERIODO s) y lo traduce a estado. Lo que no es una medida se reenvía tal
# cual a la salida, para que "docker logs vinilo" siga sirviendo de algo.
# Si ffmpeg termina, el bucle acaba y deja constancia de que ya no se emite.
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
    escribir_estado "Parado" "—"
}

# 1) Resolver el índice de tarjeta ALSA por la ruta del puerto USB. El índice
#    (card 0, 1, ...) depende del orden de arranque y puede bailar; la ruta
#    del puerto no. El dispositivo no tiene número de serie, así que el puerto
#    es el único ancla estable (mismo criterio que las bahías de disco).
ctrl=$(readlink -f "/dev/snd/by-path/$ALSA_PATH" 2>/dev/null || true)
case "$ctrl" in
    */controlC[0-9]*) card="${ctrl##*/controlC}" ;;
    *)
        escribir_estado "Parado" "—"
        echo "ERROR: no hay tarjeta de sonido en /dev/snd/by-path/$ALSA_PATH." >&2
        echo "       ¿Tocadiscos desenchufado, apagado o movido de puerto USB?" >&2
        echo "       Entradas disponibles ahora mismo:" >&2
        ls -l /dev/snd/by-path/ >&2 || true
        exit 1
        ;;
esac
echo "Tocadiscos: $ALSA_PATH -> hw:$card,0 (${RATE} Hz, estéreo)"

# 2) Esperar al FIFO, que lo crea snapserver al arrancar.
i=0
while [ ! -p "$FIFO" ]; do
    i=$((i + 1))
    if [ "$i" -gt 30 ]; then
        escribir_estado "Parado" "—"
        echo "ERROR: $FIFO no existe tras 30 s. ¿Arrancó snapserver?" >&2
        exit 1
    fi
    sleep 1
done

# 3) Emitir.
#    -y: el FIFO ya existe (lo crea snapserver) y ffmpeg se niega a abrir un
#        fichero existente sin él; O_TRUNC no afecta a un FIFO.
#    -password: mantiene la contraseña fuera de la URL, que ffmpeg sí imprime
#        en sus mensajes de error.
#    3ª salida: asetnsamples agrupa el audio en frames de $PERIODO segundos,
#        astats saca el RMS de cada uno y ametadata lo imprime. Un latido por
#        frame, sin sondeos ni cron.
#        OJO: ametadata tiene que escribir por el LOG (sin "file="), que va a
#        stderr y sale al momento. Con "file=-" pasa por el avio de ffmpeg,
#        que bufferiza ~4 KB: con latidos de 50 bytes el estado tardaría horas
#        en aparecer. Por eso también -loglevel info (el log de los filtros es
#        de nivel info) y -nostats (si no, la línea de progreso inunda).
escribir_estado "Arrancando" "—"
trap 'kill 0' INT TERM

ffmpeg -hide_banner -loglevel info -nostats -nostdin -y \
    -f alsa -ac 2 -ar "$RATE" -i "hw:$card,0" \
    -map 0:a -c:a libmp3lame -b:a "$BITRATE" \
        -f mp3 -content_type audio/mpeg \
        -ice_name "Vinilo" \
        -ice_description "Tocadiscos USB de srv3" \
        -ice_genre "Vinyl" \
        -password "$ICECAST_SOURCE_PASSWORD" \
        "icecast://source@icecast:8000${MOUNT}" \
    -map 0:a -c:a pcm_s16le -f s16le "$FIFO" \
    -map 0:a -af "asetnsamples=n=$((PERIODO * RATE)):p=0,astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level" \
        -f null /dev/null \
    2>&1 | procesar_niveles
