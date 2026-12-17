# Imagen local del tocadiscos USB: ffmpeg + ALSA en un solo alpine (~50 MB).
# La usan varios contenedores del compose (vinilo, vinilo-video,
# vinilo-control), con distinto command. Mismo patrón que rsnapshot-local: no
# se publica en ningún registry y WUD no la vigila.
#
# La construye "docker compose up -d" si no existe. Para actualizarla:
#   docker compose build --pull vinilo && docker compose up -d vinilo vinilo-video vinilo-control
FROM alpine
# upgrade: parches de Alpine antes que la imagen oficial (reconstruir_locales)
RUN apk upgrade --no-cache && apk add --no-cache ffmpeg alsa-lib alsa-utils tzdata jq busybox-extras
COPY capturar.sh video.sh /usr/local/bin/
COPY control.cgi canal.ts httpd.conf index.html /www/
# Logo del canal e imágenes de la guía de Jellyfin (las pide por HTTP).
COPY img/ /www/img/
# Lista para dar de alta la emisora en VLC o apps de radio (solo LAN; CGI).
COPY escuchar.m3u /www/vinilo.m3u
RUN chmod +x /usr/local/bin/capturar.sh /usr/local/bin/video.sh /www/control.cgi /www/canal.ts /www/vinilo.m3u \
    && cp -p /www/canal.ts /www/canal-limpio.ts
