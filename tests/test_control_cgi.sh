#!/bin/sh
# Arnés de control.cgi (panel del vinilo): estado del grabador y botón de
# volver a grabar. Se ejecuta en la imagen del panel (busybox sh + jq):
#   docker run --rm -v ~/microserver/vinilo:/v:ro --entrypoint sh vinilo-local /v/tests/test_control_cgi.sh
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
        sh "$CGI"
}
ok()   { echo "ok   $1"; }
mal()  { echo "FALLA $1"; fallos=$((fallos + 1)); }
tiene()   { if printf '%s' "$2" | grep -qF -- "$3"; then ok "$1"; else mal "$1 (falta: $3)"; fi; }
notiene() { if printf '%s' "$2" | grep -qF -- "$3"; then mal "$1 (sobra: $3)"; else ok "$1"; fi; }

ultimo() {  # $1 = rgid, $2 = resultado (guardada), $3 = guardadas (5)
    cat > "$T/grabar/estado.json" <<J
{"grabando": null,
 "ultimo": {"rgid": "$1", "artista": "Phil Collins", "album": "…But Seriously <b>"},
 "ultima_toma": {"album": "…But Seriously <b>", "guardadas": ${3:-5}, "descartadas": 1, "sin_corte": 0,
                 "resultado": "${2:-guardada}", "cuando": "2026-11-29T21:05:33+01:00"},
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

rm -rf "$T"
[ "$fallos" -eq 0 ] && echo "TODO OK" || { echo "$fallos FALLOS"; exit 1; }
