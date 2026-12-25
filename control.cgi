#!/bin/sh
# Panel de control del vinilo (contenedor "vinilo-control").
#
# Solo crea o borra un fichero-bandera que vigila capturar.sh. NO habla con
# Docker a propósito: darle el socket a una página web es dar root del host.
# Pausar libera además la entrada ALSA, así que sirve para grabar el plato
# desde otro sitio.
PAUSA="${VINILO_PAUSA:-/control/pausa}"
FORZAR="${VINILO_FORZAR:-/control/forzar}"
ESTADO="${VINILO_ESTADO_JSON:-/estado/vinilo.json}"
TEMA="${VINILO_TEMA_JSON:-/estado/vinilo-tema.json}"
STREAM="${VINILO_STREAM_URL:-/vinilo.mp3}"
# vinilo-grabar (grabar/README.md): su estado y la bandera para volver
# a grabar el último disco (contiene su release group de MusicBrainz).
GRABAR="${VINILO_GRABAR_ESTADO:-/grabar/estado.json}"
REGRABAR="${VINILO_REGRABAR:-/control/regrabar}"
# Icono del reproductor y de «Añadir a pantalla de inicio».
ICONO="${VINILO_ICONO:-/www/img/logo.png}"
# Qué escuchar (2026-11-13): canal original o sin pops, en MP3 o FLAC. Solo
# estos cuatro (lista cerrada: el parámetro viene de la URL). Todos cuelgan
# de la misma base que STREAM; por Traefik todo lo que no es / ni /control va
# a Icecast.
BASE="${STREAM%/*}"
fuente="vinilo.mp3"
case "${QUERY_STRING:-}" in
    *fuente=vinilo.flac*)        fuente="vinilo.flac" ;;
    *fuente=vinilo-limpio.mp3*)  fuente="vinilo-limpio.mp3" ;;
    *fuente=vinilo-limpio.flac*) fuente="vinilo-limpio.flac" ;;
esac
STREAM="$BASE/$fuente"

# Tras parar/arrancar, redirección a la URL sin la acción (Location "?": misma
# ruta, query vacía). Sin esto, la página se quedaba en ?accion=parar y su
# refresco automático (cada 15 s) volvía a pausar una y otra vez: deshacía la
# pausa que quita canal.ts al abrir el canal desde Jellyfin (2026-11-08).
# La línea de estado va entera y con HTTP/1.1: busybox httpd (1.38) antepone un
# "200 OK" a cualquier otra (tests/test_httpd.sh).
volver() {
    printf 'HTTP/1.1 303 See Other\r\nLocation: ?\r\nContent-Length: 0\r\n\r\n'
    exit 0
}

case "${QUERY_STRING:-}" in
    *accion=parar*)    : > "$PAUSA" 2>/dev/null; volver ;;
    *accion=arrancar*) rm -f "$PAUSA" 2>/dev/null; volver ;;
    *accion=no_regrabar*) rm -f "$REGRABAR" 2>/dev/null; volver ;;
    *accion=regrabar*)
        # El rgid viene de un fichero, pero aquí no se escribe nada que no sea
        # un UUID de MusicBrainz.
        rgid=$(jq -r '.ultimo.rgid // ""' "$GRABAR" 2>/dev/null)
        if printf '%s' "$rgid" | grep -Eqx '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'; then
            printf '%s\n' "$rgid" > "$REGRABAR" 2>/dev/null
        fi
        volver ;;
    *accion=pedir*)
        # El botón ▶ del reproductor: pide la emisión otra vez (tras una pausa
        # larga el capturador puede haber pasado a reposo).
        rm -f "$PAUSA" 2>/dev/null
        : > "$FORZAR" 2>/dev/null
        printf 'HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n'
        exit 0 ;;
    *accion=tema*)
        # Lo que suena, para la pantalla de bloqueo (Media Session).
        printf 'Content-Type: application/json; charset=utf-8\r\nCache-Control: no-store\r\n\r\n'
        jq -c 'select(type == "object") | {cancion, artista, album, portada}' "$TEMA" 2>/dev/null \
            | grep . || echo '{}'
        exit 0 ;;
    *accion=icono*)
        printf 'Content-Type: image/png\r\nCache-Control: max-age=86400\r\n\r\n'
        cat "$ICONO"
        exit 0 ;;
    *accion=manifiesto*)
        printf 'Content-Type: application/manifest+json; charset=utf-8\r\n\r\n'
        cat <<'MANIFIESTO'
{
  "name": "Vinilo",
  "short_name": "Vinilo",
  "start_url": "./control.cgi?accion=escuchar&fuente=vinilo.mp3",
  "display": "standalone",
  "background_color": "#0f0f13",
  "theme_color": "#0f0f13",
  "icons": [{"src": "control.cgi?accion=icono", "sizes": "512x512", "type": "image/png"}]
}
MANIFIESTO
        exit 0 ;;
    *accion=escuchar*)
        # Reproductor en la propia página (2026-11-29): un <audio> con Media
        # Session sigue sonando con la pantalla bloqueada o en otra app, y
        # saca portada y controles en la pantalla de bloqueo. En reposo aún
        # no hay mount: el reproductor reintenta hasta que aparece (~8 s).
        rm -f "$PAUSA" 2>/dev/null
        : > "$FORZAR" 2>/dev/null
        # Por la URL pública, el stream va por el mismo origen (la sesión de
        # Authelia vale para el <audio>); en casa, Icecast directo (sin login).
        publico="${STREAM#*://}"; publico="${publico%%/*}"
        host="${HTTP_HOST:-}"; host="${host%%:*}"
        if ! printf '%s' "$host" | grep -Eqx '[A-Za-z0-9.-]+'; then host="$publico"; fi
        vlc=""
        if [ "$host" = "$publico" ]; then
            src="/$fuente"
        else
            src="http://$host:8000/$fuente"
            tipo="audio/mpeg"; case "$fuente" in *.flac) tipo="audio/ogg" ;; esac
            cod=$(printf '%s' "$src" | sed -e 's/%/%25/g' -e 's/:/%3A/g' -e 's#/#%2F#g')
            vlc="<p class=\"apps\"><a id=\"vlc-ios\" href=\"vlc-x-callback://x-callback-url/stream?url=$cod\">Abrir en VLC (iPhone/iPad)</a>
  <a id=\"vlc-android\" href=\"intent://$host:8000/$fuente#Intent;scheme=http;type=$tipo;end\">Abrir en otra app (Android)</a></p>"
        fi
        printf 'Content-Type: text/html; charset=utf-8\r\n\r\n'
        cat <<REPRODUCTOR
<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Vinilo">
<link rel="manifest" href="?accion=manifiesto">
<link rel="apple-touch-icon" href="?accion=icono">
<title>Vinilo</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#0f0f13; color:#e9e9ee; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; text-align:center; }
  .caja { width:min(92vw,420px); }
  img { width:100%; border-radius:12px; display:block; margin:0 0 16px; }
  #titulo { font-size:1.25rem; font-weight:600; margin:0; }
  #artista { color:#c9c9d2; margin:4px 0 0; }
  #album { color:#8a8a95; font-size:.9rem; margin:2px 0 0; }
  #play { width:96px; height:96px; border-radius:50%; border:0; margin:24px 0 8px; font-size:2.4rem;
          background:#16321f; color:#8ff0b0; }
  #msg { color:#8a8a95; margin:0 0 18px; }
  a { color:#7dd3fc; }
  .apps a { display:block; margin:8px 0; }
  .volver { font-size:.85rem; }
</style>
</head>
<body><div class="caja">
  <img id="portada" src="?accion=icono" alt="">
  <p id="titulo">Vinilo</p><p id="artista"></p><p id="album"></p>
  <audio id="audio" preload="none" data-src="$src"></audio>
  <button id="play" aria-label="Reproducir">▶</button>
  <p id="msg">Toca ▶ para escuchar</p>
  $vlc
  <p class="volver"><a href="?">Volver al panel</a></p>
</div>
<script>
REPRODUCTOR
        cat <<'JS'
const a = document.getElementById('audio'), b = document.getElementById('play'),
      msg = document.getElementById('msg');
const ua = navigator.userAgent, ios = /iPhone|iPad|iPod/.test(ua) || (/Mac/.test(ua) && 'ontouchend' in document);
for (const [id, ver] of [['vlc-ios', ios], ['vlc-android', /Android/.test(ua)]]) {
  const e = document.getElementById(id); if (e && !ver) e.remove();
}
let quiere = false, intentos = 0;
function cargar() {
  a.src = a.dataset.src + '?t=' + Date.now();      // sin caché: es en directo
  a.play().catch(() => {});
}
function empezar() {
  quiere = true; intentos = 0; b.textContent = '⏸'; msg.textContent = 'Arrancando la emisión…';
  fetch('?accion=pedir', {cache: 'no-store'}).catch(() => {}); cargar();
}
function parar() {
  quiere = false; a.pause(); a.removeAttribute('src'); a.load();
  b.textContent = '▶'; msg.textContent = 'En pausa';
}
b.onclick = () => quiere ? parar() : empezar();
a.addEventListener('playing', () => { intentos = 0; msg.textContent = 'Sonando'; });
function reintentar() {
  if (!quiere) return;
  if (++intentos > 20) { parar(); msg.textContent = 'No hay emisión: ¿está sonando el plato?'; return; }
  setTimeout(cargar, 2000);
}
a.addEventListener('error', reintentar);
a.addEventListener('ended', reintentar);            // se cortó el stream
function tema() {
  fetch('?accion=tema', {cache: 'no-store'}).then(r => r.json()).then(t => {
    document.getElementById('titulo').textContent = t.cancion || 'Vinilo';
    document.getElementById('artista').textContent = t.artista || '';
    document.getElementById('album').textContent = t.album || '';
    document.getElementById('portada').src = t.portada || '?accion=icono';
    if ('mediaSession' in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: t.cancion || 'Vinilo', artist: t.artista || '', album: t.album || '',
        artwork: t.portada ? [{src: t.portada, sizes: '500x500', type: 'image/jpeg'}]
                           : [{src: '?accion=icono', sizes: '512x512', type: 'image/png'}]});
    }
  }).catch(() => {});
}
if ('mediaSession' in navigator) {
  navigator.mediaSession.setActionHandler('play', () => { if (!quiere) empezar(); });
  navigator.mediaSession.setActionHandler('pause', () => { if (quiere) parar(); });
}
tema(); setInterval(tema, 15000);
</script>
</body></html>
JS
        exit 0 ;;
esac

# El estado lo publica capturar.sh cada 15 s; al pulsar un botón aún no le ha
# dado tiempo a reaccionar, así que la bandera manda en lo que se muestra.
if [ -f "$PAUSA" ]; then
    estado="Pausado"; nivel="—"; emision="Parada"
else
    estado=$(jq -r '.estado // "?"' "$ESTADO" 2>/dev/null || echo "?")
    nivel=$(jq -r '.nivel // "—"' "$ESTADO" 2>/dev/null || echo "—")
    emision=$(jq -r '.emision // "—"' "$ESTADO" 2>/dev/null || echo "—")
    # Acabamos de quitar la pausa y el capturador aún no ha publicado: no
    # enseñar el estado viejo, que confunde (la página se refresca sola).
    if [ "$estado" = "Pausado" ]; then
        estado="Arrancando…"; nivel="—"; emision="Activándose"
    fi
fi

case "$estado" in
    Sonando)      color="#4ade80" ;;
    "Arrancando…") color="#7dd3fc" ;;
    "En silencio") color="#facc15" ;;
    Pausado)      color="#94a3b8" ;;
    Apagado)      color="#94a3b8" ;;
    *)            color="#f87171" ;;
esac

# Lo que suena, si vinilo-reconocer lo ha identificado (Shazam). @html escapa
# lo que venga en los títulos.
tema=""
if [ ! -f "$PAUSA" ] && [ "$emision" = "Activa" ] && [ -s "$TEMA" ]; then
    tema=$(jq -r 'select(.cancion != null and .cancion != "") |
        "<div class=\"tema\">"
        + (if (.portada // "") != "" then "<img src=\"\(.portada|@html)\" alt=\"\">" else "" end)
        + "<p class=\"cancion\">\(.cancion|@html)</p>"
        + "<p class=\"artista\">\(.artista // ""|@html)</p>"
        + "<p class=\"album\">\(.album // ""|@html)\(if (.ano // "") != "" then " · " + (.ano|@html) else "" end)</p>"
        + ((.creditos // {}) as $c | [
              (if ($c.musica // []) != [] and $c.musica == $c.letra then "Música y letra: " + ($c.musica | join(", "))
               else (if ($c.musica // []) != [] then "Música: " + ($c.musica | join(", ")) else empty end),
                    (if ($c.letra // []) != [] then "Letra: " + ($c.letra | join(", ")) else empty end) end),
              (if ($c.produccion // []) != [] then "Producción: " + ($c.produccion | join(", ")) else empty end)
           ] | if length > 0 then "<p class=\"creditos\">\(join(" · ")|@html)</p>" else "" end)
        + "</div>"' "$TEMA" 2>/dev/null || true)
fi

# Grabación (vinilo-grabar): qué graba ahora o cómo acabó la última toma (y
# si la revisó pi: «revisado» / «sin revisar»; el motivo, en el log), y
# el botón de volver a grabar el último disco. Sin estado.json (grabador
# caído o sin desplegar) no sale nada.
grabacion=""
if [ -s "$GRABAR" ]; then
    if [ -e "$REGRABAR" ]; then regrabar=si; else regrabar=no; fi
    grabacion=$(jq -r --arg regrabar "$regrabar" '
        (.ultima_toma.cuando // "")[11:16] as $hora |
        (if .grabando then
            "<p class=\"grabacion\">● Grabando"
            + (if (.grabando.album // "") != "" then ": probablemente \(.grabando.artista|@html) — \(.grabando.album|@html)"
               else "" end) + "</p>"
         elif .ultima_toma then
            "<p class=\"grabacion\">Última escucha: "
            + (.ultima_toma as $u |
               if $u.resultado == "desconocido" then "disco no reconocido, guardado entero"
               elif $u.resultado == "error" then "no se pudo guardar (ver el log del grabador)"
               elif $u.resultado == "nada" then "nada guardado de \($u.album|@html) (ya estaba grabado o a medias)"
               else "\($u.guardadas) \(if $u.guardadas == 1 then "canción guardada" else "canciones guardadas" end) de \($u.album|@html)" end)
            + " (\($hora|@html)"
            + (.ultima_toma as $u |
               if ($u | has("revisada")) and $u.resultado != "desconocido" then
                   (if $u.revisada then ", revisado" else ", sin revisar" end)
               else "" end)
            + ")</p>"
         else "" end)
        + (if (.ultimo.rgid // "") != "" then
            (if $regrabar == "si" then
                "<p class=\"grabacion\">Se volverá a grabar: \(.ultimo.album|@html)</p>"
                + "<a class=\"btn gris\" href=\"?accion=no_regrabar\">✕ No volver a grabarlo</a>"
             else "<a class=\"btn gris\" href=\"?accion=regrabar\">⟳ Volver a grabar este disco</a>" end)
           else "" end)' "$GRABAR" 2>/dev/null || true)
fi

if [ -f "$PAUSA" ]; then
    boton='<a class="btn on" href="?accion=arrancar">▶ Arrancar la captura</a>'
else
    boton='<a class="btn off" href="?accion=parar">⏸ Parar la captura</a>'
fi

printf 'Content-Type: text/html; charset=utf-8\r\n\r\n'
cat <<HTML
<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="15">
<link rel="manifest" href="?accion=manifiesto">
<link rel="apple-touch-icon" href="?accion=icono">
<title>Vinilo</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#0f0f13; color:#e9e9ee; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; }
  .caja { width:min(92vw,420px); background:#17171d; border:1px solid #26262f; border-radius:16px; padding:28px; }
  h1 { margin:0 0 4px; font-size:1.4rem; letter-spacing:.02em; }
  .sub { margin:0 0 22px; color:#8a8a95; font-size:.85rem; }
  .estado { font-size:2rem; font-weight:600; color:$color; margin:0 0 6px; }
  .datos { color:#8a8a95; font-size:.9rem; margin:0 0 24px; }
  .btn { display:block; text-align:center; text-decoration:none; padding:14px; border-radius:10px;
         font-weight:600; margin-bottom:10px; }
  .btn.off { background:#3a2326; color:#ffb4b4; border:1px solid #5b3238; }
  .btn.on  { background:#16321f; color:#8ff0b0; border:1px solid #245735; }
  .btn.gris { background:#1f1f27; color:#c9c9d2; border:1px solid #33333d; font-weight:500; }
  .grabacion { color:#c9c9d2; font-size:.9rem; margin:0 0 10px; }
  .tema { margin:0 0 22px; }
  .tema img { width:100%; border-radius:10px; display:block; margin-bottom:12px; }
  .tema p { margin:0; }
  .tema .creditos { margin-top:8px; font-size:.85em; opacity:.75; }
  .cancion { font-size:1.15rem; font-weight:600; }
  .artista { color:#c9c9d2; }
  .album { color:#8a8a95; font-size:.85rem; }
  .elige { margin:18px 0 8px; color:#8a8a95; font-size:.85rem; text-transform:uppercase; letter-spacing:.08em; }
  .fuentes { display:grid; grid-template-columns:auto 1fr 1fr; gap:8px; align-items:center; }
  .fuentes span { color:#c9c9d2; font-size:.95rem; padding-right:6px; }
  .fuentes a { text-align:center; text-decoration:none; padding:12px; border-radius:10px; font-weight:600;
               background:#1d2a33; color:#7dd3fc; border:1px solid #2b4352; }
  .nota { color:#6b6b75; font-size:.75rem; margin:10px 0 0; }
</style>
</head>
<body>
  <div class="caja">
    <h1>Vinilo</h1>
    <p class="sub">Tocadiscos USB · srv3</p>
    <p class="estado">$estado</p>
    <p class="datos">Nivel $nivel · Emisión: $emision</p>
    $tema
    $boton
    $grabacion
    <p class="elige">Escuchar</p>
    <div class="fuentes">
      <span>Original</span>
      <a href="?accion=escuchar&amp;fuente=vinilo.mp3">MP3</a>
      <a href="?accion=escuchar&amp;fuente=vinilo.flac">FLAC</a>
      <span>Sin pops</span>
      <a href="?accion=escuchar&amp;fuente=vinilo-limpio.mp3">MP3</a>
      <a href="?accion=escuchar&amp;fuente=vinilo-limpio.flac">FLAC</a>
    </div>
    <p class="nota">Suena en esta página y sigue con la pantalla bloqueada. MP3 320 kbps suena en todo; FLAC (sin pérdida, en Ogg) puede no sonar en Safari / iPad. Para tenerlo como app: Compartir → Añadir a pantalla de inicio.</p>
  </div>
</body>
</html>
HTML
