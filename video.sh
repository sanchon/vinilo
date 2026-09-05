#!/bin/sh
# Canal de vídeo del tocadiscos (contenedor "vinilo-video").
#
# Jellyfin es Live TV: espera vídeo. Con un stream de solo audio el canal se
# ve como pantalla negra, así que aquí se monta una imagen fija + el audio y
# se publica como un segundo mount de Icecast en MPEG-TS.
#
# Va aparte del capturador A PROPÓSITO: toma el audio ya codificado del mount
# MP3 (-c:a copy, sin recodificar) en vez de abrir la entrada ALSA. Así, si
# esto se cae o se satura, el audio de la casa no se entera.
set -eu

: "${ICECAST_SOURCE_PASSWORD:?falta ICECAST_SOURCE_PASSWORD}"
IMAGEN="${VINILO_IMAGEN:-/imagen/tocadiscos.png}"
ICECAST="${VINILO_ICECAST:-icecast:8000}"
FUENTE="${VINILO_FUENTE:-http://$ICECAST/vinilo.mp3}"
MOUNT_TS="${VINILO_MOUNT_TS:-/vinilo.ts}"
FPS="${VINILO_FPS:-3}"
ESPERA="${VINILO_ESPERA_SEG:-10}"

[ -f "$IMAGEN" ] || {
    echo "ERROR: no existe la imagen $IMAGEN. ¿Se montó el fichero en el compose?" >&2
    exit 1
}

ultimo_log=""
log_cambio() {
    [ "$1" = "$ultimo_log" ] && return 0
    ultimo_log="$1"
    echo "$1"
}

# El tocadiscos se apaga cuando no se usa: entonces no hay mount MP3 y no hay
# nada que envolver. Se comprueba antes de arrancar ffmpeg para no llenar el
# log de intentos fallidos.
hay_audio() {
    wget -q -O - --timeout=4 "http://$ICECAST/status-json.xsl" 2>/dev/null | grep -q 'vinilo\.mp3'
}

while :; do
    if ! hay_audio; then
        log_cambio "Sin emisión de audio (¿tocadiscos apagado?); esperando."
        sleep "$ESPERA"
        continue
    fi

    log_cambio "Emitiendo el canal de vídeo en $MOUNT_TS ($IMAGEN, ${FPS} fps)."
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
        "icecast://source@$ICECAST$MOUNT_TS" || true

    log_cambio "El canal de vídeo se ha cortado; reintento cada ${ESPERA}s."
    sleep "$ESPERA"
done
