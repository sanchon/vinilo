#!/bin/sh
# Canal del vinilo para Jellyfin (y VLC): abre el stream de vídeo aunque el
# capturador esté en pausa o en reposo. Es un CGI (httpd.conf: *.ts -> sh) y
# se llama .ts a propósito: Jellyfin decide cómo tratar un canal M3U por la
# extensión de la URL, y con .ts lo abre como flujo compartido, igual que
# cuando apuntaba directo a Icecast.
#
# Al abrirlo: quita la pausa, pide la emisión (forzar) y avisa a vinilo-video
# para que arranque aunque no suene nada (canal) — "ponerlo a emitir sin
# más", Hugo, 2026-11-08 —; espera a que exista el mount .ts y redirige a
# Icecast. Si no aparece a tiempo, 503.
PAUSA="${VINILO_PAUSA:-/control/pausa}"
FORZAR="${VINILO_FORZAR:-/control/forzar}"
CANAL="${VINILO_CANAL:-/control/canal}"
ICECAST="${VINILO_ICECAST:-icecast:8000}"
ESPERA_MAX=40
# Dos canales con el mismo CGI (2026-11-13): canal.ts -> /vinilo.ts (audio
# original) y canal-limpio.ts (copia en el Dockerfile) -> /vinilo-limpio.ts
# (sin pops). Los arranca a los dos el mismo ffmpeg de vinilo-video.
case "${SCRIPT_NAME:-$0}" in
    *limpio*) MOUNT=vinilo-limpio.ts ;;
    *)        MOUNT=vinilo.ts ;;
esac

hay_ts() {
    wget -q -O - --timeout=3 "http://$ICECAST/status-json.xsl" 2>/dev/null \
        | jq -e '[.icestats.source] | flatten
                 | any(.[]; .listenurl != null and (.listenurl | endswith("/'"$MOUNT"'")))' \
        >/dev/null 2>&1
}

echo "canal.ts: petición de ${REMOTE_ADDR:-?} (${HTTP_USER_AGENT:-?})" >&2

if ! hay_ts; then
    rm -f "$PAUSA" 2>/dev/null
    : > "$FORZAR" 2>/dev/null
    : > "$CANAL" 2>/dev/null
    i=0
    while [ "$i" -lt "$ESPERA_MAX" ] && ! hay_ts; do
        sleep 1
        i=$((i + 1))
    done
fi

if ! hay_ts; then
    # Línea de estado entera y con HTTP/1.1, o busybox httpd (1.38) antepone
    # un "200 OK" (tests/test_httpd.sh).
    printf 'HTTP/1.1 503 Service Unavailable\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n'
    printf 'El canal del vinilo no ha arrancado en %s s.\n' "$ESPERA_MAX"
    echo "canal.ts: el mount no apareció en ${ESPERA_MAX} s" >&2
    exit 0
fi

# Jellyfin llega por la red de Docker (vinilo-control:8010) y necesita
# icecast:8000; desde la LAN (<servidor>:8010), el mismo host en el 8000.
host="${HTTP_HOST:-vinilo-control:8010}"
case "$host" in
    vinilo-control*) destino="http://$ICECAST/$MOUNT" ;;
    *)               destino="http://${host%:*}:8000/$MOUNT" ;;
esac
printf 'HTTP/1.1 302 Found\r\nLocation: %s\r\nContent-Length: 0\r\n\r\n' "$destino"
echo "canal.ts: redirijo a $destino" >&2
