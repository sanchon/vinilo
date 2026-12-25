#!/bin/sh
# Capturador del tocadiscos (contenedor "vinilo").
#
# Desde el 2026-11-07 el tocadiscos (nuevo) entra por su propio conversor USB
# (TI/Burr-Brown PCM2900C), que no tiene mixer de captura: la ganancia es fija.
# Antes, del 2026-09-25 a esa fecha, el plato anterior entraba por el jack
# frontal de srv3 (Realtek ALC233). El script vale para las dos: el mixer solo
# toca los controles que la tarjeta tenga (detalle en README).
#
# La entrada ALSA solo admite UN lector a la vez, así que se captura una sola
# vez y se reparte en varias salidas del mismo ffmpeg:
#   - Icecast MP3  -> para cualquier trasto con navegador o VLC
#   - Icecast FLAC -> lo mismo, sin pérdida
#   - Icecast MP3 y FLAC "limpios" -> lo mismo sin pops (adeclick); de aquí
#     toma el audio el canal «sin pops» de la tele (vinilo-video)
#   - nivel        -> RMS cada N segundos, para el JSON que pinta Homepage
#
# Tres modos, porque la entrada sigue capturando silencio
# aunque el plato esté apagado, y codificar formatos para nadie cuesta
# ~19% de un core las 24 horas:
#
#   completo -> todas las salidas. Cuando hay señal, o alguien escuchando.
#   medida   -> solo la entrada ALSA y el análisis de nivel, sin codificar
#               nada. Es el reposo: cuesta una fracción, y es lo que permite
#               enterarse de que ha vuelto la música.
#   pausado  -> ni ffmpeg. Lo activa el botón de Homepage (fichero "pausa");
#               libera la entrada ALSA, así que también sirve para grabar.
set -eu

ALSA_PATH="${VINILO_ALSA_PATH:?falta VINILO_ALSA_PATH (nombre dentro de /dev/snd/by-id o by-path)}"
: "${ICECAST_SOURCE_PASSWORD:?falta ICECAST_SOURCE_PASSWORD}"
RATE="${VINILO_RATE:-48000}"
BITRATE="${VINILO_BITRATE:-320k}"
ICECAST="${VINILO_ICECAST:-icecast:8000}"
MOUNT="${VINILO_MOUNT:-/vinilo.mp3}"
MOUNT_FLAC="${VINILO_MOUNT_FLAC:-/vinilo.flac}"
# Salida sin pops (2026-11-13): adeclick quitó 30 de 32 pops medidos en la
# intro de «Devil May Care» (Live in Paris) sin tocar lo demás (la diferencia
# queda ~44 dB bajo la música) y va ~30x más rápido que tiempo real. t=4 es
# el ajuste prudente: quita lo mismo que t=2 y toca menos. Las salidas de
# siempre siguen intactas (y de ellas reconoce vinilo-reconocer).
MOUNT_LIMPIO="${VINILO_MOUNT_LIMPIO:-/vinilo-limpio.mp3}"
MOUNT_LIMPIO_FLAC="${VINILO_MOUNT_LIMPIO_FLAC:-/vinilo-limpio.flac}"
DECLICK="${VINILO_DECLICK:-adeclick=t=4}"
ESTADO_JSON="${VINILO_ESTADO_JSON:-/estado/vinilo.json}"
PAUSA="${VINILO_PAUSA:-/control/pausa}"
# Bandera de un solo uso que deja el panel al pulsar "Escuchar": arranca la
# emisión aunque no haya señal, para que quien abre la URL no se encuentre un
# 404 mientras el plato calienta. A partir de ahí mandan la señal y los oyentes.
FORZAR="${VINILO_FORZAR:-/control/forzar}"
# Ganancia de captura, solo si la tarjeta tiene control 'Capture' (el ALC233
# sí: 0-63, pasos de 0,75 dB desde -17,25 dB; el PCM2900C no). Calibrada
# midiendo el stream: 20 dejaba los picos en torno a -6 dBFS en el ALC233.
GANANCIA="${VINILO_GANANCIA:-20}"
# Filtro subsónico. Casi todo el ruido de la entrada integrada vivía por debajo
# de 20 Hz (-76 dB sin filtrar, -89 dB con el filtro), donde no hay música:
# solo rumble del plato y deriva del pin. Va SIEMPRE por delante del análisis
# de nivel, o los umbrales de abajo se medirían contra ese ruido.
FILTRO="highpass=f=${VINILO_HP_HZ:-20}"
# Por encima de este RMS se considera que suena música y no ruido de fondo.
UMBRAL="${VINILO_UMBRAL_DB:--50}"
# Nivel a partir del cual merece la pena emitir (más sensible que el de
# "Sonando": con el plato girando y la aguja en un surco mudo ya se pasa).
UMBRAL_EMITIR="${VINILO_EMITIR_UMBRAL_DB:--70}"
# Minutos por debajo de ese umbral, y sin nadie escuchando, antes de volver
# al reposo.
IDLE_MIN="${VINILO_IDLE_MIN:-5}"
# Cada cuántos segundos se recalcula el nivel (un frame de audio por medida).
PERIODO="${VINILO_ESTADO_SEG:-15}"
# Cambio de pista, para que vinilo-reconocer reconozca la canción nueva. El
# RMS de 15 s de arriba no ve un hueco de 2-4 s; para esto hay una segunda
# medida, de nivel medio en ventanas de 0,5 s, con histéresis: hueco = al
# menos PISTA_VENTANAS ventanas seguidas por debajo de PISTA_DB; se sale de él
# (= pista nueva) cuando una ventana pasa de PISTA_SALIDA_DB. Medido el
# 2026-11-07 con el plato nuevo: canciones -20 a -37 dB; hueco entre pistas
# -42 a -53 (el surco suena: no es silencio digital) y aguja levantada -86;
# la canción nueva entra a -35. NO vale silencedetect: mira cada muestra
# suelta y los chasquidos del surco le rompen el silencio (no vio el hueco).
PISTA_DB="${VINILO_PISTA_DB:--42}"
PISTA_SALIDA_DB="${VINILO_PISTA_SALIDA_DB:--38}"
PISTA_VENTANAS="${VINILO_PISTA_VENTANAS:-3}"
PISTA="${VINILO_PISTA:-/estado/vinilo-pista}"
# Silencio largo (fin de cara, plato parado con el canal aún abierto): tras
# SILENCIO_LARGO_SEG seguidos en hueco se crea este fichero y se borra al
# volver la música. vinilo-video pone entonces la guía en «Plato parado».
SILENCIO="${VINILO_SILENCIO:-/estado/vinilo-silencio}"
SILENCIO_LARGO_SEG="${VINILO_SILENCIO_LARGO_SEG:-45}"
# Minutos sin señal (y sin oyentes) tras los que el capturador se pone en
# pausa él solo, como el botón del panel: suelta la tarjeta y no gasta nada.
# Se reanuda desde el panel o abriendo el canal en Jellyfin (canal.ts).
# Petición de Hugo (2026-11-08). 0 = nunca.
AUTOPAUSA_MIN="${VINILO_AUTOPAUSA_MIN:-15}"
# Para no contar como espectador una conexión huérfana de Jellyfin
# (hay_oyentes_reales): clientes de Icecast y sesiones de Jellyfin.
ICECAST_ADMIN_PASSWORD="${ICECAST_ADMIN_PASSWORD:-}"
JELLYFIN="${VINILO_JELLYFIN_URL:-http://jellyfin:8096}"
JELLYFIN_KEY="${VINILO_JELLYFIN_KEY:-}"
# Cada cuánto se revisa si hay que cambiar de modo.
SONDEO="${VINILO_SONDEO_SEG:-2}"
ESPERA="${VINILO_ESPERA_SEG:-5}"

# --- Estado para Homepage -----------------------------------------------
estado_activo=si
[ -d "$(dirname "$ESTADO_JSON")" ] || {
    echo "AVISO: no existe $(dirname "$ESTADO_JSON"); sigo emitiendo sin estado para Homepage." >&2
    estado_activo=no
}

# Se escribe con tmp+mv para que Homepage nunca lea un JSON a medias.
# $1 = estado, $2 = nivel, $3 = emisión (Activa | En reposo | Parada)
escribir_estado() {
    [ "$estado_activo" = si ] || return 0
    off=$(date +%z)                       # +0200 -> +02:00 (ISO que entiende JS)
    printf '{"estado":"%s","nivel":"%s","emision":"%s","actualizado":"%s%s:%s"}\n' \
        "$1" "$2" "$3" "$(date +%Y-%m-%dT%H:%M:%S)" "${off%??}" "${off#???}" \
        > "${ESTADO_JSON}.tmp" && mv -f "${ESTADO_JSON}.tmp" "$ESTADO_JSON"
}

ultimo_log=""
log_cambio() {
    [ "$1" = "$ultimo_log" ] && return 0
    ultimo_log="$1"
    echo "$1"
}

# Índice de tarjeta ALSA a partir del nombre estable del dispositivo. El
# índice (card 0, 1, ...) depende del orden de arranque y puede bailar; los
# symlinks de /dev/snd no. Se busca primero en by-id (un USB conserva el nombre
# aunque cambie de puerto) y luego en by-path (la integrada solo tiene ruta
# PCI, pci-0000:00:1f.3, que no cambia nunca).
resolver_card() {
    ctrl=""
    for dir in /dev/snd/by-id /dev/snd/by-path; do
        [ -e "$dir/$ALSA_PATH" ] && { ctrl=$(readlink -f "$dir/$ALSA_PATH"); break; }
    done
    case "$ctrl" in
        */controlC[0-9]*) printf '%s' "${ctrl##*/controlC}" ;;
        *) return 1 ;;
    esac
}

# La entrada arranca MUTEADA y a cero: en el host no hay alsactl que restaure
# el estado del mixer tras un reinicio, así que lo fija el capturador cada vez.
# Si falla no se aborta: el audio es lo importante, pero se avisa (nada de
# fallar en silencio).
# Solo se tocan los controles que la tarjeta declara: un conversor USB como el
# PCM2900C no tiene ninguno de captura y su ganancia es fija.
configurar_mixer() {
    controles=$(amixer -c "$1" scontrols 2>/dev/null || true)
    tocado=no
    # ALC233: declara dos pines de micro frontales y solo uno es el jack:
    # 'Mic' trae señal, 'Mic 1' no (medido con el plato sonando).
    if printf '%s\n' "$controles" | grep -q "'Input Source'"; then
        tocado=si
        if amixer -c "$1" sset 'Input Source' Mic >/dev/null 2>&1; then
            echo "Mixer: entrada seleccionada ('Input Source' = Mic)."
        else
            echo "AVISO: no pude seleccionar la entrada 'Mic'." >&2
        fi
    fi
    # 'Capture' es volumen + interruptor: hay que desmutear ("cap"), no basta
    # con dar la ganancia.
    if printf '%s\n' "$controles" | grep -q "'Capture'"; then
        tocado=si
        if amixer -c "$1" sset 'Capture' "$GANANCIA" cap >/dev/null 2>&1; then
            echo "Mixer: captura activada con ganancia $GANANCIA."
        else
            echo "AVISO: no pude activar la captura con ganancia $GANANCIA." >&2
        fi
    fi
    [ "$tocado" = si ] || echo "Mixer: la tarjeta no tiene controles de captura; ganancia fija del conversor."
}

# Lee el stderr de ffmpeg, saca el RMS de las líneas de ametadata (una cada
# $PERIODO s) y lo traduce a estado. Lo que no es una medida se reenvía tal
# cual a la salida, para que "docker logs vinilo" siga sirviendo de algo.
# $1 = texto de emisión que acompaña al estado.
procesar_niveles() {
    emision="$1"
    ultimo=""
    while IFS= read -r linea; do
        case "$linea" in
            *lavfi.astats.Overall.RMS_level=*) rms="${linea##*RMS_level=}" ;;
            *Parsed_ametadata*) continue ;;   # el "frame:N pts:..." de cada medida
            "senal alta "*)
                # De detectar_pistas: vuelve la señal. Se publica ya, sin
                # esperar a la medida de 15 s, para que el bucle (y
                # vinilo-video) arranquen al momento.
                v="${linea##* }"
                if awk -v v="$v" -v u="$UMBRAL" 'BEGIN{exit !(v+0 > u+0)}'; then
                    estado="Sonando"
                else
                    estado="En silencio"
                fi
                nivel="$(awk -v v="$v" 'BEGIN{printf "%.1f dB", v+0}')"
                escribir_estado "$estado" "$nivel" "$emision"
                rm -f "$SILENCIO" 2>/dev/null
                echo "señal ($nivel)"
                continue ;;
            "silencio largo")
                [ "$estado_activo" = si ] && date +%s > "$SILENCIO"
                echo "silencio largo (${SILENCIO_LARGO_SEG} s en hueco)"
                continue ;;
            "pista nueva "*)
                # De detectar_pistas: vuelve la música tras un hueco de <dur>
                # s. Se publica como "<epoch> <duración>".
                dur="${linea##* }"
                if [ "$estado_activo" = si ]; then
                    printf '%s %s\n' "$(date +%s)" "$dur" > "$PISTA.tmp" && mv -f "$PISTA.tmp" "$PISTA"
                fi
                rm -f "$SILENCIO" 2>/dev/null
                echo "pista nueva (hueco de ${dur} s)"
                continue ;;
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
        escribir_estado "$estado" "$nivel" "$emision"
    done
}

# Lee la salida de ffmpeg antes que procesar_niveles: se queda con las medidas
# de 0,5 s (canal 1, "lavfi.astats.1.RMS_level") y, cuando acaba un hueco,
# escribe "pista nueva <duración>". El resto lo deja pasar. fflush: si no, awk
# acumula la salida y los avisos llegarían tarde.
# También avisa de "senal alta <dB>" en cuanto hay 2 s seguidos por encima de
# UMBRAL_EMITIR tras al menos 10 s por debajo: en reposo, la medida de 15 s
# tardaba hasta 15 s en enterarse de que había vuelto la música.
detectar_pistas() {
    awk -v lim="$PISTA_DB" -v sal="$PISTA_SALIDA_DB" -v n="$PISTA_VENTANAS" -v emi="$UMBRAL_EMITIR" -v largo="$((SILENCIO_LARGO_SEG * 2))" '
    BEGIN { callado = 20 }   # al arrancar cuenta como "venía de silencio"
    /lavfi\.astats\.1\.RMS_level=/ {
        v = $0; sub(/.*RMS_level=/, "", v)
        if (v ~ /inf/) v = -120
        v += 0
        if (v > emi) {
            alto++
            if (alto == 4 && callado >= 20) { printf "senal alta %.1f\n", v; fflush() }
            if (alto >= 4) callado = 0
        } else { alto = 0; callado++ }
        if (v < lim) {
            bajo++
            if (bajo == largo) { print "silencio largo"; fflush() }
        } else if (v > sal) {
            if (bajo >= n) { printf "pista nueva %.1f\n", bajo * 0.5; fflush() }
            bajo = 0
        }
        next
    }
    { print; fflush() }'
}

# Filtro de análisis: asetnsamples agrupa el audio en frames de $PERIODO
# segundos, astats saca el RMS de cada uno y ametadata lo imprime. Un latido
# por frame, sin sondeos ni cron.
# OJO: ametadata tiene que escribir por el LOG (sin "file="), que va a stderr
# y sale al momento. Con "file=-" pasa por el avio de ffmpeg, que bufferiza
# ~4 KB: con latidos de 50 bytes el estado tardaría horas en aparecer. Por eso
# también -loglevel info (el log de los filtros es de nivel info) y -nostats.
# Solo mide: ni codifica ni publica nada. Es el reposo.
# Dos medidas en cadena: la de 0,5 s para los cambios de pista (imprime el
# canal 1, para distinguirla) y la de $PERIODO s del estado (imprime Overall).
MEDIDAS="asetnsamples=n=$((RATE / 2)):p=0,astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.1.RMS_level,asetnsamples=n=$((PERIODO * RATE)):p=0,astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level"
ANALISIS="$FILTRO,$MEDIDAS"

ffmpeg_medida() {
    ffmpeg -hide_banner -loglevel info -nostats -nostdin \
        -f alsa -ac 2 -ar "$RATE" -i "hw:$1,0" \
        -map 0:a -af "$ANALISIS" \
            -f null /dev/null 2>&1
}

# Todas las salidas.
#   -password: mantiene la contraseña fuera de la URL, que ffmpeg sí imprime
#       en sus mensajes de error.
#   -filter_complex: el declick se calcula una vez para las dos salidas limpias.
#       Las medidas van en el mismo grafo y acaban en anullsink, NO en una
#       salida "-f null" propia: esa salida solo da un frame cada $PERIODO s y,
#       con ffmpeg 9.1, el planificador se bloquea esperándola (nada emitido y
#       la ALSA en XRUN). Lo comprueba tests/test_ffmpeg_completo.sh.
ffmpeg_completo() {
    ffmpeg -hide_banner -loglevel info -nostats -nostdin \
        -f alsa -ac 2 -ar "$RATE" -i "hw:$1,0" \
        -filter_complex "[0:a]$FILTRO,asplit=2[x][m];[x]$DECLICK,asplit=2[limpio_mp3][l];[l]aformat=sample_fmts=s16[limpio_flac];[m]$MEDIDAS,anullsink" \
        -map 0:a -af "$FILTRO" -c:a libmp3lame -b:a "$BITRATE" \
            -f mp3 -content_type audio/mpeg \
            -ice_name "Vinilo" \
            -ice_description "Tocadiscos de srv3" \
            -ice_genre "Vinyl" \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@$ICECAST$MOUNT" \
        -map 0:a -af "$FILTRO" -c:a flac -f ogg -content_type audio/ogg \
            -ice_name "Vinilo (sin pérdida)" \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@$ICECAST$MOUNT_FLAC" \
        -map "[limpio_mp3]" -c:a libmp3lame -b:a "$BITRATE" \
            -f mp3 -content_type audio/mpeg \
            -ice_name "Vinilo (sin pops)" \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@$ICECAST$MOUNT_LIMPIO" \
        -map "[limpio_flac]" -c:a flac -f ogg -content_type audio/ogg \
            -ice_name "Vinilo (sin pops, sin pérdida)" \
            -password "$ICECAST_SOURCE_PASSWORD" \
            "icecast://source@$ICECAST$MOUNT_LIMPIO_FLAC" 2>&1
}

# --- Gestión del proceso ------------------------------------------------
pid=""
modo=""

parar_ffmpeg() {
    [ -n "$pid" ] || { pid=""; modo=""; return 0; }
    kill "$pid" 2>/dev/null || true
    # Matar el subshell del pipeline NO arrastra a ffmpeg, que es su nieto y
    # solo se entera cuando escribe en el pipe roto (con latidos cada 15 s,
    # puede tardar). Hay que matarlo aparte y, sobre todo, ESPERAR a que
    # suelte la tarjeta: si no, el siguiente arranque se encuentra la entrada
    # ocupada ("cannot open audio device hw:N,0 (Resource busy)") y la captura
    # no vuelve. Fallo real al quitar la pausa desde el panel.
    pkill -TERM -x ffmpeg 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
    i=0
    while pkill -0 -x ffmpeg 2>/dev/null; do
        i=$((i + 1))
        if [ "$i" -gt 10 ]; then
            pkill -KILL -x ffmpeg 2>/dev/null || true
            sleep 1
            break
        fi
        sleep 1
    done
    pid=""
    modo=""
}

arrancar_ffmpeg() {  # $1 = medida|completo, $2 = card
    if [ "$1" = completo ]; then
        ( ffmpeg_completo "$2" | detectar_pistas | procesar_niveles "Activa" ) &
    else
        ( ffmpeg_medida "$2" | detectar_pistas | procesar_niveles "En reposo" ) &
    fi
    pid=$!
    modo="$1"
}

# Nivel que acaba de publicar el propio parser.
nivel_actual() {
    jq -r '.nivel // ""' "$ESTADO_JSON" 2>/dev/null | grep -oE '^-?[0-9]+([.][0-9]+)?' || true
}

hay_senal() {
    n="$(nivel_actual)"
    [ -n "$n" ] || return 1
    awk -v v="$n" -v u="$UMBRAL_EMITIR" 'BEGIN{exit !(v+0 > u+0)}'
}

# Oyentes de los mounts de audio: mientras alguien escuche no se vuelve al
# reposo, por muy callado que esté el disco.
# Oyentes de verdad: descuenta a vinilo-video, que escucha un MP3 por cada
# canal de vídeo que existe (original y sin pops: uno por mount .ts).
#
# Los del canal (.ts) se miran aparte: Jellyfin abre una sola conexión por
# canal y a veces no la cierra al cambiar el cliente a otra cosa (2026-12-01:
# MPV Shim pasó del canal a un concierto y la conexión siguió abierta 32 h, sin
# pausa automática). Una conexión de Jellyfin solo cuenta si alguna sesión de
# Jellyfin está reproduciendo un canal de TV (solo existen los del vinilo).
# Si falta una clave o falla una consulta, se cuenta como oyente: mejor no
# pausar que cortarle el canal a alguien.
icecast_auth() {
    printf 'Authorization: Basic %s' "$(printf 'admin:%s' "$ICECAST_ADMIN_PASSWORD" | base64 | tr -d '\n')"
}

# ¿Hay en algún .ts un oyente que no sea una conexión huérfana de Jellyfin?
hay_espectadores_reales() {
    [ -n "$ICECAST_ADMIN_PASSWORD" ] && [ -n "$JELLYFIN_KEY" ] || return 0
    for mount in $1; do
        clientes=$(wget -q -O - --timeout=4 --header "$(icecast_auth)" \
            "http://$ICECAST/admin/listclients?mount=$mount" 2>/dev/null) || return 0
        uas=$(printf '%s' "$clientes" | grep -o '<useragent>[^<]*' | sed 's/<useragent>//')
        [ -n "$uas" ] || continue
        # Alguien que no es Jellyfin (VLC, una app de radio...): real.
        printf '%s\n' "$uas" | grep -qv '^Jellyfin-Server' && return 0
        # Solo Jellyfin: real si alguna sesión ve un canal de TV.
        n=$(wget -q -O - --timeout=4 \
                --header "Authorization: MediaBrowser Token=\"$JELLYFIN_KEY\"" \
                "$JELLYFIN/Sessions?activeWithinSeconds=86400" 2>/dev/null \
            | jq -r '[.[] | select(.NowPlayingItem.Type == "TvChannel")] | length' 2>/dev/null)
        case "$n" in ''|*[!0-9]*) return 0 ;; esac
        [ "$n" -gt 0 ] && return 0
        log_cambio "Conexión de Jellyfin a $mount sin nadie viendo el canal: no la cuento."
    done
    return 1
}

hay_oyentes_reales() {
    st=$(wget -q -O - --timeout=4 "http://$ICECAST/status-json.xsl" 2>/dev/null) || return 0
    audio=$(printf '%s' "$st" | jq -r '[.icestats.source] | flatten
                 | ([.[] | select((.listenurl // "") | endswith(".ts") | not) | .listeners // 0] | add // 0)
                   - ([.[] | select((.listenurl // "") | endswith(".ts"))] | length)' 2>/dev/null)
    case "$audio" in ""|*[!0-9-]*) return 0 ;; esac
    [ "$audio" -gt 0 ] && return 0
    canales=$(printf '%s' "$st" | jq -r '[.icestats.source] | flatten | .[]
                 | select((.listenurl // "") | endswith(".ts")) | select((.listeners // 0) > 0)
                 | .listenurl | sub("^https?://[^/]+"; "")' 2>/dev/null)
    [ -n "$canales" ] || return 1
    hay_espectadores_reales "$canales"
}

hay_oyentes() {
    total=$(wget -q -O - --timeout=4 "http://$ICECAST/status-json.xsl" 2>/dev/null \
        | jq -r '[.icestats.source] | flatten | map(.listeners // 0) | add // 0' 2>/dev/null)
    [ -n "$total" ] && [ "$total" -gt 0 ] 2>/dev/null
}

trap 'kill 0' INT TERM

silencio_desde=0
sin_senal_desde=0
# Un silencio largo de antes de arrancar no vale: el awk empieza de cero y no
# borraría el fichero al volver la música si no ve antes un hueco.
rm -f "$SILENCIO" 2>/dev/null

while :; do
    # 1) ¿Está el aparato?
    if ! card=$(resolver_card); then
        parar_ffmpeg
        escribir_estado "Apagado" "—" "Parada"
        log_cambio "Entrada de audio ausente en $ALSA_PATH; esperando a que vuelva."
        sleep "$ESPERA"
        continue
    fi

    # 2) ¿Pausa manual desde Homepage?
    if [ -f "$PAUSA" ]; then
        if [ -n "$pid" ] || [ "$modo" != pausado ]; then
            parar_ffmpeg
            modo=pausado
            log_cambio "Pausado ($PAUSA): la entrada de audio queda libre."
        fi
        # Se reescribe en cada vuelta y no solo al entrar en pausa: al matar
        # ffmpeg, su parser aún alcanza a publicar una última medida y dejaría
        # el widget diciendo "En silencio" cuando en realidad está parado.
        escribir_estado "Pausado" "—" "Parada"
        sleep "$SONDEO"
        continue
    fi
    [ "$modo" = pausado ] && { modo=""; log_cambio "Pausa quitada: vuelvo a vigilar la entrada."; }

    # 3) ¿Se ha caído ffmpeg por su cuenta?
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
        wait "$pid" 2>/dev/null || true
        pid=""; modo=""
        log_cambio "ffmpeg ha terminado; reintento en ${ESPERA}s."
        sleep "$ESPERA"
        continue
    fi

    # 4) Sin ffmpeg: arrancar midiendo (el modo barato) y aplicar el mixer.
    if [ -z "$pid" ]; then
        log_cambio "Entrada: $ALSA_PATH -> hw:$card,0 (${RATE} Hz, estéreo)"
        configurar_mixer "$card"
        # Transitorio: hasta la primera medida pasan $PERIODO segundos, y sin
        # esto el widget se quedaría con el estado anterior (típicamente
        # "Pausado", justo después de arrancarlo desde el panel).
        escribir_estado "Arrancando" "—" "Activándose"
        arrancar_ffmpeg medida "$card"
        sleep "$SONDEO"
        continue
    fi

    # 5) Decidir el modo según la señal y quién esté escuchando.
    if hay_senal || hay_oyentes || [ -f "$FORZAR" ]; then
        silencio_desde=0
        # El contador de la pausa automática solo se reinicia con música (o
        # con una petición de emisión): vinilo-video escucha el MP3 mientras
        # el canal está abierto y, contando oyentes, nunca empezaba a contar.
        if hay_senal || [ -f "$FORZAR" ]; then sin_senal_desde=0; fi
        if [ "$modo" != completo ]; then
            if [ -f "$FORZAR" ]; then
                log_cambio "Emisión pedida desde el panel: arrancando."
            else
                log_cambio "Hay señal: emitiendo a Icecast."
            fi
            parar_ffmpeg
            arrancar_ffmpeg completo "$card"
        fi
        # De un solo uso: ya está servida. Si el que la pidió se conecta, lo
        # mantiene vivo hay_oyentes; si no, en $IDLE_MIN vuelve al reposo.
        [ -f "$FORZAR" ] && rm -f "$FORZAR" 2>/dev/null
    elif [ "$modo" = completo ]; then
        [ "$silencio_desde" -eq 0 ] && silencio_desde="$(date +%s)"
        if [ $(( $(date +%s) - silencio_desde )) -ge $((IDLE_MIN * 60)) ]; then
            log_cambio "Sin señal desde hace ${IDLE_MIN} min y sin oyentes: vuelvo al reposo."
            parar_ffmpeg
            arrancar_ffmpeg medida "$card"
            silencio_desde=0
        fi
    fi

    # 6) Pausa automática a los AUTOPAUSA_MIN de dejar de sonar (el reposo
    # llega antes, a los IDLE_MIN). Es la misma bandera que el botón. Si al
    # cumplirse hay alguien escuchando o viendo el canal, se espera.
    if [ "$AUTOPAUSA_MIN" -gt 0 ]; then
        if [ "$sin_senal_desde" -eq 0 ]; then
            hay_senal || sin_senal_desde="$(date +%s)"
        elif [ $(( $(date +%s) - sin_senal_desde )) -ge $((AUTOPAUSA_MIN * 60)) ] && ! hay_oyentes_reales; then
            log_cambio "Sin señal desde hace ${AUTOPAUSA_MIN} min: me pongo en pausa (se reanuda desde el panel o abriendo el canal)."
            : > "$PAUSA" 2>/dev/null || true
            sin_senal_desde=0
        fi
    fi

    sleep "$SONDEO"
done
