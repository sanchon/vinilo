#!/bin/sh
# La emisión completa de capturar.sh no se bloquea y sigue midiendo el nivel.
# Ejecuta la función ffmpeg_completo real con ruido sintético en vez de la ALSA
# y ficheros en vez de Icecast (~20 s). En la imagen, con el ffmpeg de producción:
#   docker run --rm -v ~/vinilo:/v:ro --entrypoint sh vinilo-local /v/tests/test_ffmpeg_completo.sh
set -u
SRC="${SRC:-/v/capturar.sh}"
T=$(mktemp -d)
RATE=48000 PERIODO=15 BITRATE=320k ICECAST=x ICECAST_SOURCE_PASSWORD=x
FILTRO="highpass=f=20" DECLICK="adeclick=t=4"
MOUNT=/1 MOUNT_FLAC=/2 MOUNT_LIMPIO=/3 MOUNT_LIMPIO_FLAC=/4
eval "$(sed -n -e '/^MEDIDAS=/p' -e '/^ANALISIS=/p' -e '/^ffmpeg_completo() {/,/^}/p' "$SRC")"

ffmpeg() {  # cambia la entrada ALSA y las URL de Icecast; el resto, tal cual
    n=$#; previo=""
    while [ "$n" -gt 0 ]; do
        a="$1"; shift; n=$((n - 1))
        case "$previo $a" in
            "-f alsa") set -- "$@" lavfi ;;
            "-ac 2"|"-ar $RATE"|*" -ac"|*" -ar") ;;
            "-i hw:"*) set -- "$@" "anoisesrc=r=$RATE:a=0.05:d=18,aformat=sample_fmts=s16:channel_layouts=stereo" ;;
            *" icecast://"*) set -- "$@" "$T/${a##*/}" ;;
            *" -password"|"-password "*|*" -ice_"*|"-ice_"*|*" -content_type"|"-content_type "*) ;;
            *) set -- "$@" "$a" ;;
        esac
        previo="$a"
    done
    timeout -s KILL 30 ffmpeg -re "$@"
}
ffmpeg_completo 0 > "$T/log"; rc=$?
fallos=0
[ "$rc" = 0 ] || { echo "FALLA ffmpeg no terminó (rc=$rc; 137 = bloqueado)"; tail -3 "$T/log"; fallos=1; }
for f in 1 2 3 4; do
    [ -s "$T/$f" ] && echo "ok   salida $f" || { echo "FALLA salida $f vacía"; fallos=1; }
done
finas=$(grep -c 'astats\.1\.RMS_level=' "$T/log"); largas=$(grep -c 'Overall\.RMS_level=' "$T/log")
[ "$finas" -ge 34 ] && [ "$largas" -ge 1 ] && echo "ok   medidas ($finas de 0,5 s, $largas de 15 s)" \
    || { echo "FALLA medidas: $finas de 0,5 s, $largas de 15 s"; fallos=1; }
rm -rf "$T"
exit "$fallos"
