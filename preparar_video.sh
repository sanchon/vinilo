#!/bin/sh
# Convierte un vídeo cualquiera en el bucle que emite vinilo-video
# (vinilo/vinilo.mp4). Se ejecuta UNA vez, a mano; el contenedor luego solo
# lo repite copiando el H.264 sin recodificar (casi 0% de CPU).
#
#   vinilo/preparar_video.sh ORIGEN [FOTOGRAMAS]
#
# FOTOGRAMAS: cuántos fotogramas del principio quedarse. Sirve para cortar
# en el punto que más se parece al primero y que el salto del bucle no se
# note (con el clip de Mixkit, 634: ver README, «Canal de Jellyfin»).
#
# Salida: 720p, H.264 sin audio (suena el vinilo, no el clip), fotograma
# clave cada 2 s para que Jellyfin enganche rápido y GOP cerrado para que
# cada vuelta del bucle arranque limpia.
set -eu

[ $# -ge 1 ] || { echo "uso: $0 ORIGEN [FOTOGRAMAS]" >&2; exit 2; }
origen=$(readlink -f "$1")
[ -f "$origen" ] || { echo "no existe $origen" >&2; exit 1; }
dir=$(cd "$(dirname "$0")" && pwd)
corte=""
[ $# -ge 2 ] && corte="-frames:v $2"

# ffmpeg no está en el host: se usa el de la imagen del propio vinilo.
docker run --rm --user "$(id -u):$(id -g)" -v "$origen:/in/origen:ro" -v "$dir:/out" \
    --entrypoint ffmpeg vinilo-local -hide_banner -v warning -y \
    -i /in/origen $corte -an \
    -vf "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=30000/1001,format=yuv420p" \
    -c:v libx264 -preset slow -crf 24 -maxrate 2500k -bufsize 5000k \
    -profile:v high -level 4.0 -g 60 -keyint_min 60 -sc_threshold 0 \
    -flags +cgop -x264-params repeat-headers=1 -movflags +faststart \
    /out/vinilo.mp4.tmp.mp4
mv -f "$dir/vinilo.mp4.tmp.mp4" "$dir/vinilo.mp4"
ls -l "$dir/vinilo.mp4"
