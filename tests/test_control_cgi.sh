#!/bin/sh
# Arnés de control.cgi (panel del vinilo): estado del grabador y botón de
# volver a grabar. Se ejecuta en la imagen del panel (busybox sh + jq):
#   docker run --rm -v ~/vinilo:/v:ro --entrypoint sh vinilo-local /v/tests/test_control_cgi.sh
set -u
CGI="${CGI:-/v/control.cgi}"
T=$(mktemp -d)
fallos=0
RGID=822d9247-6059-3716-b1f9-f7b95526f721

preparar() {
    rm -rf "$T"/*; mkdir -p "$T/control" "$T/estado" "$T/grabar"
    echo '{"estado":"Sonando","nivel":"-20.0 dB","emision":"Activa"}' > "$T/estado/vinilo.json"
}
cgi() {
    QUERY_STRING="$1" VINILO_PAUSA="$T/control/pausa" VINILO_FORZAR="$T/control/forzar" \
    VINILO_ESTADO_JSON="$T/estado/vinilo.json" VINILO_TEMA_JSON="$T/estado/vinilo-tema.json" \
    VINILO_GRABAR_ESTADO="$T/grabar/estado.json" VINILO_REGRABAR="$T/control/regrabar" \
    VINILO_STREAM_URL="https://tocadiscos.example.org/vinilo.mp3" VINILO_ICONO="${CGI%/*}/img/logo.png" \
    HTTP_HOST="${HOST:-tocadiscos.example.org}" \
        sh "$CGI"
}
ok()   { echo "ok   $1"; }
mal()  { echo "FALLA $1"; fallos=$((fallos + 1)); }
tiene()   { if printf '%s' "$2" | grep -qF -- "$3"; then ok "$1"; else mal "$1 (falta: $3)"; fi; }
notiene() { if printf '%s' "$2" | grep -qF -- "$3"; then mal "$1 (sobra: $3)"; else ok "$1"; fi; }

ultimo() {  # $1 = rgid, $2 = resultado (guardada), $3 = guardadas (5), $4 = revisión (sin la clave)
    if [ -n "${4:-}" ]; then rev=", \"revisada\": $4, \"motivo_sin_revisar\": \"x\""; else rev=""; fi
    cat > "$T/grabar/estado.json" <<J
{"grabando": null,
 "ultimo": {"rgid": "$1", "artista": "Phil Collins", "album": "…But Seriously <b>"},
 "ultima_toma": {"album": "…But Seriously <b>", "guardadas": ${3:-5}, "descartadas": 1, "sin_corte": 0,
                 "resultado": "${2:-guardada}", "cuando": "2026-11-29T21:05:33+01:00"$rev},
 "actualizado": "2026-11-29T21:05:33+01:00"}
J
}

# 1. Sin estado del grabador: el panel sigue como siempre.
preparar
html=$(cgi "")
notiene "sin grabador no hay línea de grabación" "$html" "Última escucha"
notiene "sin grabador no hay botón" "$html" "regrabar"
tiene   "sin grabador el panel sale" "$html" "Parar la captura"

# 2. Grabando.
preparar
echo '{"grabando":{"artista":"Phil Collins","album":"…But Seriously","desde":"2026-11-29T21:00:00+01:00"},"ultimo":null,"ultima_cara":null,"actualizado":"x"}' \
    > "$T/grabar/estado.json"
html=$(cgi "")
tiene "grabando" "$html" "● Grabando: probablemente Phil Collins — …But Seriously"

# 3. Última cara y botón; el título va escapado.
preparar; ultimo "$RGID"
html=$(cgi "")
tiene "última escucha" "$html" "Última escucha: 5 canciones guardadas de …But Seriously &lt;b&gt; (21:05)"
preparar; ultimo "$RGID" guardada 1
tiene "una canción" "$html$(cgi "")" "Última escucha: 1 canción guardada de"
preparar; ultimo "$RGID" nada 0
tiene "nada guardado" "$(cgi "")" "Última escucha: nada guardado de …But Seriously &lt;b&gt; (ya estaba grabado o a medias) (21:05)"
preparar; ultimo "$RGID" desconocido 0
tiene "desconocido" "$(cgi "")" "Última escucha: disco no reconocido, guardado entero (21:05)"
preparar; ultimo "$RGID" guardada 5 true
tiene "revisado por pi" "$(cgi "")" "Última escucha: 5 canciones guardadas de …But Seriously &lt;b&gt; (21:05, revisado)"
preparar; ultimo "$RGID" guardada 5 false
tiene "sin revisar" "$(cgi "")" "Última escucha: 5 canciones guardadas de …But Seriously &lt;b&gt; (21:05, sin revisar)"
preparar; ultimo "$RGID" error 0 false
tiene "no se pudo guardar" "$(cgi "")" "Última escucha: no se pudo guardar (ver el log del grabador) (21:05, sin revisar)"
preparar; ultimo "$RGID" desconocido 0 false
tiene "desconocido no se revisa" "$(cgi "")" "Última escucha: disco no reconocido, guardado entero (21:05)</p>"
preparar; ultimo "$RGID"
html=$(cgi "")
tiene "botón volver a grabar" "$html" 'href="?accion=regrabar"'
tiene "texto del botón" "$html" "⟳ Volver a grabar este disco"

# 4. accion=regrabar escribe el rgid y vuelve al panel.
resp=$(cgi "accion=regrabar")
tiene "regrabar redirige" "$resp" "303 See Other"
if [ "$(cat "$T/control/regrabar" 2>/dev/null)" = "$RGID" ]; then ok "regrabar escribe el rgid"
else mal "regrabar escribe el rgid"; fi
html=$(cgi "")
tiene "con bandera, aviso" "$html" "Se volverá a grabar: …But Seriously &lt;b&gt;"
tiene "con bandera, deshacer" "$html" 'href="?accion=no_regrabar"'
notiene "con bandera, sin el otro botón" "$html" 'href="?accion=regrabar"'

# 5. accion=no_regrabar la borra.
cgi "accion=no_regrabar" > /dev/null
if [ -e "$T/control/regrabar" ]; then mal "no_regrabar borra la bandera"; else ok "no_regrabar borra la bandera"; fi

# 6. Un rgid malformado no escribe nada.
for malo in '../../etc/passwd' "$RGID; rm -rf /" '822D9247-6059-3716-B1F9-F7B95526F721x' ''; do
    preparar; ultimo "$malo"
    cgi "accion=regrabar" > /dev/null
    if [ -e "$T/control/regrabar" ]; then mal "rgid malformado no escribe ($malo)"
    else ok "rgid malformado no escribe ($malo)"; fi
done

# 7. Escuchar: reproductor en la propia página (sigue con la pantalla
#    bloqueada), no una redirección al stream.
preparar; : > "$T/control/pausa"
html=$(cgi "accion=escuchar&fuente=vinilo.mp3")
tiene   "reproductor" "$html" '<audio id="audio" preload="none" data-src="/vinilo.mp3"'
tiene   "botón de play" "$html" 'id="play"'
tiene   "media session" "$html" "navigator.mediaSession"
notiene "sin refresco (cortaría el audio)" "$html" 'http-equiv="refresh"'
notiene "público: sin VLC (no pasa por Authelia)" "$html" "vlc-x-callback"
if [ -e "$T/control/pausa" ]; then mal "escuchar quita la pausa"; else ok "escuchar quita la pausa"; fi
if [ -e "$T/control/forzar" ]; then ok "escuchar pide la emisión"; else mal "escuchar pide la emisión"; fi
tiene "FLAC" "$(cgi "accion=escuchar&fuente=vinilo-limpio.flac")" 'data-src="/vinilo-limpio.flac"'
html=$(HOST=servidor.lan:8010 cgi "accion=escuchar&fuente=vinilo.mp3")
tiene "LAN: Icecast directo" "$html" 'data-src="http://servidor.lan:8000/vinilo.mp3"'
tiene "LAN: VLC en iPhone" "$html" "vlc-x-callback://x-callback-url/stream?url=http%3A%2F%2Fservidor.lan%3A8000%2Fvinilo.mp3"
tiene "LAN: Android elige app" "$html" "intent://servidor.lan:8000/vinilo.mp3#Intent;scheme=http;type=audio/mpeg;end"
html=$(HOST='x"><script>' cgi "accion=escuchar")
notiene "host raro no se cuela" "$html" '"><script>'

# 7b. Al pulsar ▶ se vuelve a pedir la emisión (tras una pausa larga el
#     capturador puede estar en reposo).
preparar; : > "$T/control/pausa"
tiene "pedir responde sin cuerpo" "$(cgi "accion=pedir")" "204 No Content"
if [ -e "$T/control/forzar" ] && [ ! -e "$T/control/pausa" ]; then ok "pedir quita la pausa y fuerza"
else mal "pedir quita la pausa y fuerza"; fi

# 8. Lo que suena, en JSON, para la pantalla de bloqueo.
preparar
echo '{"cancion":"Colours","artista":"Phil Collins","album":"…But Seriously","portada":"https://x/c.jpg","creditos":{}}' > "$T/estado/vinilo-tema.json"
resp=$(cgi "accion=tema")
tiene "tema es JSON" "$resp" "Content-Type: application/json"
tiene "tema lleva la canción" "$resp" '"cancion":"Colours"'
preparar
tiene "sin tema, JSON vacío" "$(cgi "accion=tema")" "{}"

# 9. Manifiesto e icono (añadir a la pantalla de inicio).
resp=$(cgi "accion=manifiesto")
tiene "manifiesto" "$resp" '"display": "standalone"'
tiene "manifiesto abre el reproductor" "$resp" '"start_url": "./control.cgi?accion=escuchar&fuente=vinilo.mp3"'
tiene "icono PNG" "$(cgi "accion=icono" | head -c 200)" "Content-Type: image/png"
html=$(cgi "")
tiene "panel enlaza el manifiesto" "$html" '<link rel="manifest" href="?accion=manifiesto">'
tiene "panel con icono de iOS" "$html" '<link rel="apple-touch-icon" href="?accion=icono">'

# 10. La lista para VLC (vinilo.m3u) usa el host por el que se pidió, no una IP fija.
m3u=$(HTTP_HOST=servidor.lan:8010 sh "${CGI%/*}/escuchar.m3u" 2>&1)
tiene "m3u: cabecera" "$m3u" "Content-Type: audio/x-mpegurl"
notiene "m3u: sin línea de estado (la pone busybox)" "$m3u" "HTTP/1.0 200"
tiene "m3u: MP3 por el host" "$m3u" "http://servidor.lan:8000/vinilo.mp3"
tiene "m3u: canal por el host" "$m3u" "http://servidor.lan:8010/canal-limpio.ts"
tiene "m3u: logo por el host" "$m3u" 'tvg-logo="http://servidor.lan:8010/img/logo-limpio.png"'
notiene "m3u: sin IP fija" "$m3u" "10.0.1."

rm -rf "$T"
[ "$fallos" -eq 0 ] && echo "TODO OK" || { echo "$fallos FALLOS"; exit 1; }
