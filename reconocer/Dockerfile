# Reconocedor del vinilo (contenedor "vinilo-reconocer"): Python + shazamio.
# Imagen aparte de vinilo-local porque shazamio_core es un módulo de Rust sin
# ruedas para musl (alpine). Local, como vinilo-local: WUD no la vigila.
#   docker compose build --pull vinilo-reconocer && docker compose up -d vinilo-reconocer
FROM python:3.12-slim
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        shazamio==0.9.0 shazamio_core==2.0.0
COPY reconocer.py /app/reconocer.py
CMD ["python", "-I", "-u", "/app/reconocer.py"]
