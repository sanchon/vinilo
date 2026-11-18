#!/bin/sh
# Canal de vídeo del tocadiscos (contenedor "vinilo-video").
#
# Jellyfin es Live TV: espera vídeo. Con un stream de solo audio el canal se
# ve como pantalla negra, así que aquí se monta una imagen + el audio y se
# publica como un segundo mount de Icecast en MPEG-TS (también lo abre VLC).
# La imagen es la ficha de «lo que suena» (portada, canción, disco) que pinta
# vinilo-reconocer; si no la hay, tocadiscos.png.
#
# Va aparte del capturador A PROPÓSITO: toma el audio ya codificado del mount
# MP3 (-c:a copy, sin recodificar) en vez de abrir la entrada ALSA. Así, si
# esto se cae o se satura, el audio de la casa no se entera.
#
# Codificar la imagen cuesta ~8% de un core a 2 fps. Y la entrada sigue
# capturando (y emitiendo silencio) aunque el plato esté apagado: no tiene
# sentido pagar eso 24 h al día. Por eso el canal se para cuando no entra
# señal, y vuelve solo en cuanto la hay. Mientras alguien lo esté viendo NO
# se corta, aunque el disco esté entre canciones.
set -eu

: "${ICECAST_SOURCE_PASSWORD:?falta ICECAST_SOURCE_PASSWORD}"
IMAGEN="${VINILO_IMAGEN:-/imagen/tocadiscos.png}"
# Ficha de «lo que suena» (portada, canción, disco) que pinta vinilo-reconocer.
FICHA="${VINILO_FICHA:-/fondo/actual.png}"
ICECAST="${VINILO_ICECAST:-icecast:8000}"
FUENTE="${VINILO_FUENTE:-http://$ICECAST/vinilo.mp3}"
MOUNT_TS="${VINILO_MOUNT_TS:-/vinilo.ts}"
# Segundo canal, con el audio sin pops (adeclick en capturar.sh), pedido de
# Hugo el 2026-11-13: «uno limpio y otro original». Mismo ffmpeg: la imagen
# se codifica dos veces (~8 % de un core más), pero el arranque, la parada y
# la guía van juntos. Sin VINILO_FUENTE_LIMPIO, solo el original.
FUENTE_LIMPIO="${VINILO_FUENTE_LIMPIO:-}"
MOUNT_TS_LIMPIO="${VINILO_MOUNT_TS_LIMPIO:-/vinilo-limpio.ts}"
# Sello «SIN POPS» en la esquina del vídeo del canal limpio: en la tele los
# dos canales llevan la misma ficha y había que poder distinguirlos.
SELLO="${VINILO_SELLO_LIMPIO:-/www/img/sello-limpio.png}"
ESTADO_JSON="${VINILO_ESTADO_JSON:-/estado/vinilo.json}"
FPS="${VINILO_FPS:-2}"
ESPERA="${VINILO_ESPERA_SEG:-10}"
# Nivel por debajo del cual se considera que no hay nada que emitir. Más
# sensible que el umbral de "Sonando" (-50 dB) a propósito: con el plato
# girando y la aguja en un surco mudo ya se pasa de -70, así que el canal
# está listo ANTES de que empiece la música.
UMBRAL="${VINILO_VIDEO_UMBRAL_DB:--70}"
# Minutos por debajo del umbral (y sin nadie viendo) antes de cortar.
IDLE_MIN="${VINILO_VIDEO_IDLE_MIN:-5}"
SONDEO="${VINILO_VIDEO_SONDEO_SEG:-2}"
# Bandera que deja canal.ts (vinilo-control) al abrir el canal desde Jellyfin:
# arrancar aunque no haya señal ("ponerlo a emitir sin más", Hugo). Vale
# CANAL_SEG segundos; a partir de ahí lo mantiene vivo quien lo esté viendo.
CANAL="${VINILO_CANAL:-/control/canal}"
CANAL_SEG=90
# Lo crea el capturador tras 45 s seguidos de silencio (fin de cara, plato
# parado) y lo borra al volver la música: la guía pasa a «Plato parado»
# aunque el canal siga abierto. Sin esto, la última canción se quedaba en la
# guía 5 min, o indefinidamente si alguien veía el canal.
SILENCIO="${VINILO_SILENCIO:-/estado/vinilo-silencio}"

# --- Guía de Jellyfin ------------------------------------------------------
# La guía (XMLTV) dice si el plato está girando: al arrancar o parar el
# canal se reescribe con un programa "Sonando un disco" o "Plato parado"
# (cada uno con su imagen) y se pide a Jellyfin que refresque la guía
# (~3 s; solo existe este canal). Va ligado al canal y no al nivel, así que
# no oscila entre canciones: cambia como mucho al poner o quitar un disco.
# Sin clave o sin fichero no se hace nada (el canal funciona igual).
GUIA="${VINILO_GUIA:-/jellyfin/vinilo-epg.xml}"
# Jellyfin copia el XMLTV a cache/xmltv/<id del proveedor>.xml y, mientras
# esa copia sea reciente, la reutiliza SIN volver a leer GUIA: un refresco
# sin borrarla no cambia nada (comprobado). Solo está este proveedor.
GUIA_CACHE="${VINILO_GUIA_CACHE:-/jellyfin-cache-xmltv}"
JELLYFIN="${VINILO_JELLYFIN_URL:-http://jellyfin:8096}"
JELLYFIN_KEY="${VINILO_JELLYFIN_KEY:-}"
# Imágenes servidas por vinilo-control (misma red de Docker que Jellyfin).
IMG="${VINILO_IMG_URL:-http://vinilo-control:8010/img}"
GUIA_ANOS="${VINILO_GUIA_ANOS:-3}"
# Lo que ha reconocido vinilo-reconocer (Shazam). Si existe, el programa
# "Sonando" es la canción y el artista, con el disco en la descripción y la
# portada; la guía se refresca con cada canción (~3 s de Jellyfin).
TEMA_JSON="${VINILO_TEMA_JSON:-/estado/vinilo-tema.json}"

if [ -f "$IMAGEN" ]; then
    echo "Imagen: la ficha $FICHA si la hay; si no, $IMAGEN."
else
    echo "ERROR: no existe $IMAGEN. ¿Se montó en el compose?" >&2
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

# ¿Existe ya el mount MP3? El nivel alto llega ANTES que el MP3: el capturador
# mide en reposo y tarda unos segundos en pasar a emitir. Arrancar sin él daba
# 404, 10 s de espera y la guía diciendo "Sonando" con el canal sin existir
# (Jellyfin fallaba al abrirlo; visto el 2026-11-07).
hay_mp3() {  # el original y, si hay segundo canal, el sin pops
    wget -q -O - --timeout=4 "http://$ICECAST/status-json.xsl" 2>/dev/null \
        | jq -e --arg m "${FUENTE##*/}" --arg l "${FUENTE_LIMPIO##*/}" '
            [.icestats.source] | flatten | [.[].listenurl // empty] as $u
            | ($u | any(endswith("/" + $m)))
              and ($l == "" or ($u | any(endswith("/" + $l))))' \
            >/dev/null 2>&1
}

pedido_canal() {
    [ -f "$CANAL" ] || return 1
    [ $(( $(date +%s) - $(stat -c %Y "$CANAL" 2>/dev/null || echo 0) )) -lt "$CANAL_SEG" ]
}

# Oyentes conectados a los canales (los dos): mientras alguien vea alguno no
# se corta, por muy callado que esté el disco.
oyentes() {
    wget -q -O - --timeout=4 "http://$ICECAST/status-json.xsl" 2>/dev/null \
        | jq -r --arg m "$MOUNT_TS" --arg l "$MOUNT_TS_LIMPIO" '
            [.icestats.source] | flatten
            | map(select(.listenurl != null and ((.listenurl | endswith($m)) or (.listenurl | endswith($l))))
                  | .listeners // 0) | add // 0' 2>/dev/null
}

emitir() {
    # La ficha si está; si no, la imagen fija de siempre. Se decide al
    # arrancar, pero la ficha se puede cambiar en caliente: el demuxer image2
    # con -loop 1 vuelve a abrir el fichero en cada fotograma, y
    # vinilo-reconocer la reemplaza con un rename atómico (comprobado).
    img="$IMAGEN"
    [ -s "$FICHA" ] && img="$FICHA"
    img_actual="$img"
    # -shortest: el fondo es infinito, así que sin esto, al irse el audio
    #     (pausa desde el panel, capturador en reposo) ffmpeg seguía
    #     emitiendo vídeo mudo para siempre y la guía decía "Sonando".
    #     Con él termina y el bucle marca el plato como parado.
    # -g: keyframe cada 2 s. Es lo que permite a Jellyfin engancharse rápido;
    #     con el GOP por defecto tardaría casi un minuto en dar imagen.
    # -c:a copy: el MP3 viaja tal cual dentro del TS; solo se codifica una
    #     imagen casi siempre igual, a $FPS fps (~8% de un core medido a 2).
    # Con el canal sin pops: el mismo ffmpeg, la imagen escalada repartida
    # con split y cada canal con su MP3 tal cual; arrancan y paran juntos.
    vf="scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p"
    x264="-c:v libx264 -preset ultrafast -tune stillimage -g $((FPS * 2)) -b:v 600k -maxrate 600k -bufsize 1200k"
    if [ -n "$FUENTE_LIMPIO" ]; then
        # shellcheck disable=SC2086  # $x264: lista de opciones, se parte a propósito
        ffmpeg -hide_banner -loglevel warning -nostdin \
            -re -f image2 -loop 1 -framerate "$FPS" -i "$img" \
            -i "$FUENTE" -i "$FUENTE_LIMPIO" \
            -filter_complex "[0:v]$vf,split=2[v1][vb];movie=$SELLO[s];[vb][s]overlay=W-w-32:32,format=yuv420p[v2]" \
            -map "[v1]" -map 1:a $x264 -c:a copy -shortest \
                -f mpegts -content_type video/mp2t \
                -password "$ICECAST_SOURCE_PASSWORD" \
                "icecast://source@$ICECAST$MOUNT_TS" \
            -map "[v2]" -map 2:a $x264 -c:a copy -shortest \
                -f mpegts -content_type video/mp2t \
                -password "$ICECAST_SOURCE_PASSWORD" \
                "icecast://source@$ICECAST$MOUNT_TS_LIMPIO" &
    else
        # shellcheck disable=SC2086
        ffmpeg -hide_banner -loglevel warning -nostdin \
            -re -f image2 -loop 1 -framerate "$FPS" -i "$img" \
            -i "$FUENTE" \
            -map 0:v -map 1:a -vf "$vf" $x264 -c:a copy -shortest \
                -f mpegts -content_type video/mp2t \
                -password "$ICECAST_SOURCE_PASSWORD" \
                "icecast://source@$ICECAST$MOUNT_TS" &
    fi
    pid=$!
}

# Escribe la guía: hoy hasta ahora, bloque genérico; de ahora a pasado
# mañana, el estado; y luego un bloque diario genérico durante años, para no
# depender de ninguna tarea programada. Si el refresco falla, el estado viejo
# caduca solo en ≤48 h y queda el genérico.
# $1 = sonando | parado. Con "sonando", el disco sale de $TEMA_JSON si lo hay.
escribir_guia() {
    cancion="" album="" artista="" ano="" portada="" progs="" info="" genero=""
    if [ "$1" = sonando ] && [ -s "$TEMA_JSON" ]; then
        cancion=$(jq -r '.cancion // ""' "$TEMA_JSON" 2>/dev/null || true)
        album=$(jq -r '.album // ""' "$TEMA_JSON" 2>/dev/null || true)
        artista=$(jq -r '.artista // ""' "$TEMA_JSON" 2>/dev/null || true)
        ano=$(jq -r '.ano // ""' "$TEMA_JSON" 2>/dev/null || true)
        portada=$(jq -r '.portada // ""' "$TEMA_JSON" 2>/dev/null || true)
        genero=$(jq -r '.genero // ""' "$TEMA_JSON" 2>/dev/null || true)
        # Créditos de la pista (vinilo-reconocer, de MusicBrainz): «Cara A,
        # pista 3 de «Aidalai» (1991, Ariola). Música y letra: … Producción: …».
        info=$(jq -r 'select((.creditos // {}) != {}) | .creditos as $c |
            def n(k): $c[k] // [] | join(", ");
            ($c.pista // "") as $p |
            (if ($p | test("^[A-Z][0-9]+$")) then "Cara \($p[0:1]), pista \($p[1:]) de "
             elif ($p | test("^[0-9]+$")) then "Pista \($p) de " else "Del disco " end) as $donde |
            ([.ano, (if (.sello // "") != "" then .sello else ($c.sello // "") end)] | map(select(. != null and . != "")) | join(", ")) as $ys |
            [ "\($donde)«\(.album)»" + (if $ys != "" then " (\($ys))" else "" end),
              (if n("musica") != "" and n("musica") == n("letra") then "Música y letra: \(n("musica"))"
               else (if n("musica") != "" then "Música: \(n("musica"))" else empty end),
                    (if n("letra") != "" then "Letra: \(n("letra"))" else empty end) end),
              (if n("arreglos") != "" then "Arreglos: \(n("arreglos"))" else empty end),
              (if n("produccion") != "" then "Producción: \(n("produccion"))" else empty end),
              (if n("musicos") != "" then "Músicos: \(n("musicos"))" else empty end)
            ] | map(. + ".") | join(" ")' "$TEMA_JSON" 2>/dev/null || true)
        # Programación del resto de la cara (vinilo-reconocer, con las
        # duraciones de MusicBrainz): una línea "inicio<TAB>fin<TAB>canción<TAB>
        # artista" para la que suena y otra por cada siguiente, y al final
        # "inicio<TAB><TAB>vuelta|fin<TAB>cara" si se sabe qué viene después.
        progs=$(jq -r 'select(.inicio and .fin) |
            ([.inicio, .fin, .cancion, .artista] | @tsv),
            (.proximas[]? | [.inicio, .fin, .cancion, .artista] | @tsv),
            (.tras // empty | [.inicio, "", .que, .lado] | @tsv)' "$TEMA_JSON" 2>/dev/null || true)
    fi
    # Canales: id|nombre, separados por ";" (los mismos programas en todos).
    # Canales: id|nombre|logo (los nombres, como en vinilo.m3u).
    # Diferencia con UTC en s (las horas de la descripción van en la local).
    off=$(date +%z | awk '{ s = substr($0, 1, 1) == "-" ? -1 : 1; print s * (substr($0, 2, 2) * 3600 + substr($0, 4, 2) * 60) }')
    canales="vinilo|Vinilo (original)|logo.png"
    [ -n "$FUENTE_LIMPIO" ] && canales="$canales;vinilo-limpio|Vinilo (sin pops)|logo-limpio.png"
    CANCION="$cancion" ALBUM="$album" ARTISTA="$artista" ANO="$ano" PORTADA="$portada" PROGS="$progs" INFO="$info" GENERO="$genero" \
    TZ=UTC awk -v estado="$1" -v img="$IMG" -v anos="$GUIA_ANOS" -v canales="$canales" -v off="$off" '
    function ts(t) { return strftime("%Y%m%d%H%M%S +0000", t) }
    function x(t) { gsub(/&/, "\\&amp;", t); gsub(/</, "\\&lt;", t); gsub(/>/, "\\&gt;", t); gsub(/"/, "\\&quot;", t); return t }
    function prog(desde, hasta, titulo, desc, imagen) {
        printf "  <programme start=\"%s\" stop=\"%s\" channel=\"%s\">\n", ts(desde), ts(hasta), canal
        printf "    <title lang=\"es\">%s</title>\n    <desc lang=\"es\">%s</desc>\n", titulo, desc
        printf "    <category lang=\"es\">Música</category>\n"
        if (genero != "") printf "    <category lang=\"es\">%s</category>\n", genero
        printf "    <icon src=\"%s\" />\n  </programme>\n", imagen
    }
    BEGIN {
        ahora = systime(); hoy = ahora - ahora % 86400
        print "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        print "<tv generator-info-name=\"microserver/vinilo\">"
        nc = split(canales, cs, ";")
        for (c = 1; c <= nc; c++) {
            split(cs[c], par, "|")
            printf "  <channel id=\"%s\">\n    <display-name>%s</display-name>\n", par[1], par[2]
            printf "    <icon src=\"%s/%s\" />\n  </channel>\n", img, par[3]
        }
        for (c = 1; c <= nc; c++) {
        split(cs[c], par, "|"); canal = par[1]
        gt = "Vinilo en directo"; gd = "Lo que esté sonando en el tocadiscos de casa."
        fin = hoy + 2 * 86400
        ca = x(ENVIRON["CANCION"]); al = x(ENVIRON["ALBUM"]); ar = x(ENVIRON["ARTISTA"])
        por = x(ENVIRON["PORTADA"])
        np = (estado == "sonando" && ca != "" && ENVIRON["PROGS"] != "") ? split(ENVIRON["PROGS"], ps, "\n") : 0
        # La que suena empieza cuando empezó (si fue hoy); si no, ahora.
        desde = ahora
        if (np) { split(ps[1], f, "\t"); if (f[1] + 0 > hoy && f[1] + 0 < ahora) desde = f[1] + 0 }
        if (desde > hoy) prog(hoy, desde, gt, gd, img "/logo.png")
        dd = ""
        if (al != "") { dd = "Del disco «" al "»"; if (ENVIRON["ANO"] != "") dd = dd " (" x(ENVIRON["ANO"]) ")"; dd = dd ". " }
        # Con créditos (MusicBrainz), el texto entero lo da el jq de arriba.
        if (estado == "sonando" && ca != "" && ENVIRON["INFO"] != "") dd = x(ENVIRON["INFO"]) " "
        if (np) {
            # Un solo programa hasta el fin de la cara (la rejilla de
            # Jellyfin no deja leer programas de 5 min): título, la que suena;
            # descripción, el resto de la cara a su hora prevista (en hora
            # de Madrid: off). Si la que suena se alarga, todo se corre.
            split(ps[1], f, "\t"); corre = (f[2] + 0 < ahora + 60) ? ahora + 60 - f[2] : 0
            e = f[2] + corre; lista = ""
            for (k = 2; k <= np; k++) {
                split(ps[k], f, "\t")
                h = strftime("%H:%M", f[1] + corre + off)
                if (f[2] == "") {          # qué viene tras la cara
                    tt = f[3] == "vuelta" ? "fin de la cara" (f[4] != "" ? " " x(f[4]) : "") " (toca darle la vuelta)" : "fin del disco"
                    lista = (lista != "" ? lista " · " : "") h " " tt
                } else {
                    lista = (lista != "" ? lista " · " : "") h " " x(f[3]); e = f[2] + corre
                }
            }
            t = "♪ " ca; if (ar != "") t = t " — " ar
            d = dd (lista != "" ? "Después: " lista "." : "")
            genero = x(ENVIRON["GENERO"]); prog(desde, e, t, d, por != "" ? por : img "/sonando.png"); genero = ""
            if (e < fin) prog(e, fin, gt, gd, img "/logo.png")
        } else if (estado == "sonando" && ca != "") {
            # La canción (la da Shazam: lo fiable) y el artista en el título;
            # el disco (deducido con MusicBrainz) en la descripción.
            t = "♪ " ca; if (ar != "") t = t " — " ar
            genero = x(ENVIRON["GENERO"])
            prog(ahora, fin, t, dd "Sonando en el tocadiscos (reconocido por Shazam).", por != "" ? por : img "/sonando.png")
            genero = ""
        } else if (estado == "sonando")
            prog(ahora, fin, "♪ Sonando un disco", "El plato está girando: entra y escucha.", img "/sonando.png")
        else
            prog(ahora, fin, "Plato parado", "Ahora no suena nada. Pon un disco y el canal arranca solo en unos segundos.", img "/parado.png")
        for (d = fin; d < hoy + anos * 365 * 86400; d += 86400) prog(d, d + 86400, gt, gd, img "/logo.png")
        }
        print "</tv>"
    }' > "$GUIA.tmp" || return 1
    # En el sitio, no con mv: el fichero es un bind mount y mv cambiaría el
    # inodo (el contenedor seguiría viendo el viejo... y Jellyfin también).
    cat "$GUIA.tmp" > "$GUIA" && rm -f "$GUIA.tmp"
}

refrescar_guia() {
    auth="Authorization: MediaBrowser Token=\"$JELLYFIN_KEY\""
    id=$(wget -q -O - --timeout=10 --header "$auth" "$JELLYFIN/ScheduledTasks" 2>/dev/null \
        | jq -r '.[] | select(.Key == "RefreshGuide") | .Id' 2>/dev/null)
    [ -n "$id" ] || return 1
    rm -f "$GUIA_CACHE"/*.xml 2>/dev/null || true
    wget -q -O /dev/null --timeout=10 --header "$auth" --post-data '' \
        "$JELLYFIN/ScheduledTasks/Running/$id" 2>/dev/null
}

guia_estado=""      # lo último que se publicó con éxito
guia_reintento=0    # epoch a partir del cual reintentar tras un fallo
marcar_guia() {  # $1 = sonando | parado
    [ -n "$JELLYFIN_KEY" ] && [ -f "$GUIA" ] || return 0
    # La clave incluye la canción: cada canción nueva reescribe la guía.
    clave="$1"
    if [ "$1" = sonando ] && [ -s "$TEMA_JSON" ]; then
        # Y la programación: la guía se rehace cuando vinilo-reconocer prevé
        # el resto de la cara (justo después de reconocer) o lo reajusta.
        tema=$(jq -r 'select((.cancion // "") != "") | "\(.cancion)|\(.artista // "")|\(.album // "")|\((.fin // 0) / 60 | floor)|\([.proximas[]?.cancion] | join(","))|\(.tras.que // "")|\(.creditos.pista // "")"' "$TEMA_JSON" 2>/dev/null || true)
        [ -n "$tema" ] && clave="$1|$tema"
    fi
    [ "$clave" = "$guia_estado" ] && return 0
    [ "$(date +%s)" -ge "$guia_reintento" ] || return 0
    if escribir_guia "$1" && refrescar_guia; then
        guia_estado="$clave"
        echo "Guía de Jellyfin: $clave."
    else
        guia_reintento=$(( $(date +%s) + 60 ))
        log_cambio "AVISO: no pude actualizar la guía de Jellyfin ($1); reintento en 60 s."
    fi
}

[ -n "$JELLYFIN_KEY" ] && [ -f "$GUIA" ] \
    || echo "AVISO: sin VINILO_JELLYFIN_KEY o sin $GUIA: la guía no mostrará el estado." >&2

trap 'kill 0' INT TERM

pid=""
img_actual=""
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

    # Emitiendo con la imagen de respaldo y ya hay ficha (al arrancar a la vez
    # que vinilo-reconocer, que aún no la había pintado): reengancharse.
    if [ -n "$pid" ] && [ "$img_actual" != "$FICHA" ] && [ -s "$FICHA" ]; then
        log_cambio "Ya hay ficha: reinicio la emisión para usarla."
        kill "$pid" 2>/dev/null || true
        pkill -TERM -x ffmpeg 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
        pid=""
    fi

    if hay_senal || { [ -z "$pid" ] && pedido_canal; }; then
        silencio_desde=0
        if [ -z "$pid" ]; then
            if hay_mp3; then
                if hay_senal; then
                    log_cambio "Hay señal: arrancando el canal de vídeo en $MOUNT_TS."
                else
                    log_cambio "Canal abierto desde Jellyfin: arrancando sin señal en $MOUNT_TS."
                fi
                emitir
            else
                log_cambio "Espero a que el capturador publique el MP3."
            fi
        fi
        # Solo con música: abierto desde Jellyfin sin disco, la guía sigue
        # diciendo lo que había («Plato parado»).
        # El surco final (~-51 dB) cuenta como señal para el arranque (-70):
        # con silencio largo no se vuelve a «Sonando» o la guía oscilaría.
        if [ -n "$pid" ] && [ -f "$SILENCIO" ]; then
            marcar_guia parado
        elif [ -n "$pid" ] && hay_senal; then
            marcar_guia sonando
        fi
    elif [ -n "$pid" ]; then
        [ -f "$SILENCIO" ] && marcar_guia parado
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
                marcar_guia parado
            fi
        fi
    else
        log_cambio "Sin señal (plato parado o apagado): canal de vídeo en reposo."
        marcar_guia parado
    fi

    sleep "$SONDEO"
done
