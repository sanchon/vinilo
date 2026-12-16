# Reconocedor del vinilo (contenedor "vinilo-reconocer"): Python + shazamio,
# letra de LRCLIB (letra.py, sin dependencias) y Pillow para pintar la ficha que emite el canal de vídeo. Imagen aparte de
# vinilo-local porque shazamio_core es un módulo de Rust sin ruedas para musl
# (alpine). Local, como vinilo-local: WUD no la vigila. Contexto: ./vinilo
# (para coger img/sonando.png).
#   docker compose build --pull vinilo-reconocer && docker compose up -d vinilo-reconocer
FROM python:3.12-slim
# upgrade: los parches de seguridad de Debian llegan antes que la imagen oficial (reconstruir_locales)
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        shazamio==0.9.0 shazamio_core==2.0.0 pillow==13.0.0
COPY img/sonando.png /app/sonando.png
COPY reconocer/reconocer.py reconocer/ficha.py reconocer/letra.py reconocer/registro.py /app/
CMD ["python", "-I", "-u", "/app/reconocer.py"]
