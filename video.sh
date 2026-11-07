#!/bin/sh
# Canal de vídeo del tocadiscos (contenedor "vinilo-video").
#
# Jellyfin es Live TV: espera vídeo. Con un stream de solo audio el canal se
# ve como pantalla negra, así que aquí se monta un vídeo en bucle (un plato
# girando, vinilo.mp4) + el audio y se publica como un segundo mount de
# Icecast en MPEG-TS. Si no está el vídeo, una imagen fija (tocadiscos.png).
#
# Va aparte del capturador A PROPÓSITO: toma el audio ya codificado del mount
# MP3 (-c:a copy, sin recodificar) en vez de abrir la entrada ALSA. Así, si
# esto se cae o se satura, el audio de la casa no se entera.
#
# El bucle de vídeo ya viene codificado (preparar_video.sh) y se copia tal
# cual: casi gratis. La imagen fija, en cambio, hay que codificarla en
# directo: ~20% de un core. Y la entrada sigue capturando
# (y emitiendo silencio) aunque el plato esté apagado: no tiene sentido pagar
# eso 24 h al día. Por eso el canal se para cuando no entra señal, y vuelve
# solo en cuanto la hay. Mientras alguien lo esté viendo NO se corta, aunque
# el disco esté entre canciones.
set -eu

: "${ICECAST_SOURCE_PASSWORD:?falta ICECAST_SOURCE_PASSWORD}"
IMAGEN="${VINILO_IMAGEN:-/imagen/tocadiscos.png}"
VIDEO="${VINILO_VIDEO:-/imagen/vinilo.mp4}"
ICECAST="${VINILO_ICECAST:-icecast:8000}"
FUENTE="${VINILO_FUENTE:-http://$ICECAST/vinilo.mp3}"
MOUNT_TS="${VINILO_MOUNT_TS:-/vinilo.ts}"
ESTADO_JSON="${VINILO_ESTADO_JSON:-/estado/vinilo.json}"
FPS="${VINILO_FPS:-3}"
ESPERA="${VINILO_ESPERA_SEG:-10}"
# Nivel por debajo del cual se considera que no hay nada que emitir. Más
# sensible que el umbral de "Sonando" (-50 dB) a propósito: con el plato
# girando y la aguja en un surco mudo ya se pasa de -70, así que el canal
# está listo ANTES de que empiece la música.
UMBRAL="${VINILO_VIDEO_UMBRAL_DB:--70}"
# Minutos por debajo del umbral (y sin nadie viendo) antes de cortar.
IDLE_MIN="${VINILO_VIDEO_IDLE_MIN:-5}"
SONDEO="${VINILO_VIDEO_SONDEO_SEG:-5}"

if [ -f "$VIDEO" ]; then
    echo "Fondo: vídeo en bucle $VIDEO (copiado sin recodificar)."
elif [ -f "$IMAGEN" ]; then
    echo "AVISO: no está el vídeo $VIDEO; uso la imagen fija $IMAGEN." >&2
else
    echo "ERROR: no existe ni $VIDEO ni $IMAGEN. ¿Se montaron en el compose?" >&2
    exit 1
fi

ultimo_log=""
log_cambio() {
    [ "$1" = "$ultimo_log" ] && return 0
    ultimo_log="$1"
    echo "$1"
}

# Nivel RMS que publica el capturador (una medida cada 15 s). Devuelve el
# número en dB, o nada si aún no hay medida ("—", fichero ausente...).
nivel_actual() {
    jq -r '.nivel // ""' "$ESTADO_JSON" 2>/dev/null | grep -oE '^-?[0-9]+([.][0-9]+)?' || true
}

hay_senal() {
    n="$(nivel_actual)"
    [ -n "$n" ] || return 1
    awk -v v="$n" -v u="$UMBRAL" 'BEGIN{exit !(v+0 > u+0)}'
}

# Oyentes conectados al canal: mientras alguien lo esté viendo no se corta,
# por muy callado que esté el disco.
oyentes() {
    wget -q -O - --timeout=4 "http://$ICECAST/status-json.xsl" 2>/dev/null \
        | jq -r --arg m "$MOUNT_TS" '
            [.icestats.source] | flatten | .[]
            | select(.listenurl != null and (.listenurl | endswith($m)))
            | .listeners // 0' 2>/dev/null | head -1
}

emitir() {
    if [ -f "$VIDEO" ]; then
        # -stream_loop -1: repite el clip sin fin, con marcas de tiempo
        #     continuas. -re lo lee a velocidad real (el audio ya llega en
        #     directo). Fotograma clave cada 2 s y GOP cerrado vienen hechos
        #     de preparar_video.sh: es lo que deja copiar sin recodificar.
        ffmpeg -hide_banner -loglevel warning -nostdin \
            -re -stream_loop -1 -i "$VIDEO" \
            -i "$FUENTE" \
            -map 0:v -map 1:a -c:v copy -c:a copy \
            -f mpegts -content_type video/mp2t \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@$ICECAST$MOUNT_TS" &
        pid=$!
        return
    fi
    # Imagen fija (respaldo).
    # -g: keyframe cada 2 s. Es lo que permite a Jellyfin engancharse rápido;
    #     con el GOP por defecto tardaría casi un minuto en dar imagen.
    # -c:a copy: el MP3 viaja tal cual dentro del TS, así esto solo codifica
    #     una imagen que no cambia (unos pocos kb/s de vídeo real).
    ffmpeg -hide_banner -loglevel warning -nostdin \
        -re -loop 1 -framerate "$FPS" -i "$IMAGEN" \
        -i "$FUENTE" \
        -map 0:v -map 1:a \
        -c:v libx264 -preset ultrafast -tune stillimage -pix_fmt yuv420p \
        -g "$((FPS * 2))" -b:v 400k -maxrate 400k -bufsize 800k \
        -c:a copy \
        -f mpegts -content_type video/mp2t \
        -password "$ICECAST_SOURCE_PASSWORD" \
        "icecast://source@$ICECAST$MOUNT_TS" &
    pid=$!
}

trap 'kill 0' INT TERM

pid=""
silencio_desde=0

while :; do
    # ¿se ha caído ffmpeg por su cuenta? (se cortó el audio, Icecast reinició...)
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
        wait "$pid" 2>/dev/null || true
        pid=""
        log_cambio "El canal de vídeo se ha cortado; vuelve en cuanto haya audio."
        sleep "$ESPERA"
        continue
    fi

    if hay_senal; then
        silencio_desde=0
        if [ -z "$pid" ]; then
            log_cambio "Hay señal: arrancando el canal de vídeo en $MOUNT_TS."
            emitir
        fi
    elif [ -n "$pid" ]; then
        # Sin señal y emitiendo: cortar solo si nadie está viendo el canal.
        if [ "$(oyentes)" != "0" ]; then
            silencio_desde=0
            log_cambio "Sin señal, pero hay alguien viendo el canal: sigo emitiendo."
        else
            [ "$silencio_desde" -eq 0 ] && silencio_desde="$(date +%s)"
            if [ $(( $(date +%s) - silencio_desde )) -ge $((IDLE_MIN * 60)) ]; then
                log_cambio "Sin señal desde hace ${IDLE_MIN} min y sin oyentes: paro el canal."
                kill "$pid" 2>/dev/null || true
                wait "$pid" 2>/dev/null || true
                pid=""
                silencio_desde=0
            fi
        fi
    else
        log_cambio "Sin señal (plato parado o apagado): canal de vídeo en reposo."
    fi

    sleep "$SONDEO"
done
