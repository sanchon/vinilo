# Imagen local del tocadiscos USB: snapserver + ffmpeg + ALSA en un solo
# alpine (~50 MB). Se usa en DOS contenedores del compose (snapserver y
# vinilo), con distinto command. Mismo patrón que rsnapshot-local: no se
# publica en ningún registry y WUD no la vigila.
#
# La construye "docker compose up -d" si no existe. Para actualizarla:
#   docker compose build --pull snapserver && docker compose up -d snapserver vinilo
FROM alpine
RUN apk add --no-cache snapcast-server ffmpeg alsa-lib alsa-utils tzdata jq
COPY capturar.sh video.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/capturar.sh /usr/local/bin/video.sh
