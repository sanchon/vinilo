# Contenedor "vinilo-grabar": escucha /vinilo.flac de Icecast como un oyente
# más, corta las caras por nivel y guarda cada cara completa en FLAC en la
# biblioteca «Vinilos» de Jellyfin (issue #7). Imagen local: WUD no la vigila.
# Contexto: ./vinilo (dockerfile grabar/Dockerfile)
#   docker build --target test -t vinilo-grabar-test -f ~/vinilo/grabar/Dockerfile ~/vinilo
#   docker compose build vinilo-grabar && docker compose up -d vinilo-grabar
FROM python:3.12-slim AS base
# upgrade: los parches de seguridad de Debian llegan antes que la imagen oficial (reconstruir_locales)
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
COPY grabar/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        -r /tmp/requirements.txt

FROM base AS test
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        pytest==9.2.0
COPY grabar /app
WORKDIR /app
CMD ["python", "-m", "pytest", "-q", "/app/tests"]

FROM base AS final
COPY grabar /app
WORKDIR /app
# Sin -I: en modo aislado python no añade /app a sys.path.
RUN python -c "import grabar.grabador"
CMD ["python", "-u", "-m", "grabar.grabador"]
