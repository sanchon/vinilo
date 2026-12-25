#!/bin/sh
# Las respuestas de los CGI, servidas por el httpd de verdad: redirecciones y
# errores llegan con su código (busybox 1.38 convertía «HTTP/1.0 302» en 200).
#   docker run --rm -v ~/vinilo:/v:ro --entrypoint sh vinilo-local /v/tests/test_httpd.sh
set -u
SRC="${SRC:-/v}"
T=$(mktemp -d); mkdir -p "$T/www" "$T/ice" "$T/control"
cp "$SRC/control.cgi" "$SRC/canal.ts" "$SRC/httpd.conf" "$T/www/"
cp "$T/www/canal.ts" "$T/www/canal-limpio.ts"
# Icecast simulado con los dos canales
echo '{"icestats":{"source":[{"listenurl":"http://x/vinilo.ts"},{"listenurl":"http://x/vinilo-limpio.ts"}]}}' > "$T/ice/status-json.xsl"
busybox-extras httpd -p 127.0.0.1:8099 -h "$T/ice"
VINILO_ICECAST=127.0.0.1:8099 VINILO_PAUSA="$T/control/pausa" VINILO_FORZAR="$T/control/forzar" \
VINILO_CANAL="$T/control/canal" VINILO_REGRABAR="$T/control/regrabar" \
    busybox-extras httpd -p 127.0.0.1:8010 -h "$T/www" -c "$T/www/httpd.conf"
sleep 1
fallos=0
prueba() {  # $1 = ruta, $2 = código, $3 = Location esperada ("" = no mirar)
    r=$(printf 'GET %s HTTP/1.1\r\nHost: vinilo-control:8010\r\nConnection: close\r\n\r\n' "$1" | timeout 5 nc 127.0.0.1 8010 2>/dev/null | tr -d '\r')
    cod=$(printf '%s\n' "$r" | sed -n '1s/^[^ ]* \([0-9]*\).*/\1/p')
    if [ "$cod" = "$2" ] && { [ -z "$3" ] || printf '%s\n' "$r" | grep -qxF "Location: $3"; }; then
        echo "ok   $1 -> $2 $3"
    else
        echo "FALLA $1: esperaba $2 $3, llegó: $(printf '%s' "$r" | head -3 | tr '\n' '|')"; fallos=1
    fi
}
prueba /canal.ts 302 "http://127.0.0.1:8099/vinilo.ts"
prueba /canal-limpio.ts 302 "http://127.0.0.1:8099/vinilo-limpio.ts"
prueba '/control.cgi?accion=parar' 303 "?"
prueba '/control.cgi?accion=arrancar' 303 "?"
prueba '/control.cgi?accion=pedir' 204 ""
prueba /control.cgi 200 ""
exit "$fallos"
