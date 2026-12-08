#!/bin/bash
# Instala (o reinstala) el revisor de tomas del tocadiscos. Idempotente y sin
# sudo: corre como hugo, que tiene linger, así que el servicio de usuario
# arranca con srv3. Antes hay que reconstruir la imagen de las herramientas:
#   docker compose build vinilo-grabar && docker compose up -d --no-deps vinilo-grabar
# (sin ella el revisor arranca pero no late y avisa Monit; README.md).
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
UNIT_DIR="$HOME/.config/systemd/user"
CACHE=/opt/dockerapps/vinilo-grabar/cache
LATIDO=/opt/dockerapps/vinilo-grabar/revisor-latido

# La caché la crea hugo: si la creara docker, sería de root.
mkdir -p "$CACHE"
mkdir -p "$UNIT_DIR"
ln -sf "$DIR/vinilo-revisor.service" "$UNIT_DIR/vinilo-revisor.service"
systemctl --user daemon-reload
systemctl --user enable vinilo-revisor.service
systemctl --user restart vinilo-revisor.service

# Instalar ≠ funcionar: el latido solo se escribe con las herramientas sanas.
antes=$(stat -c %Y "$LATIDO" 2>/dev/null || echo 0)
for _ in $(seq 1 24); do
    sleep 5
    ahora=$(stat -c %Y "$LATIDO" 2>/dev/null || echo 0)
    if [ "$ahora" -gt "$antes" ]; then
        echo "vinilo-revisor activo y latiendo ($(date -d "@$ahora" +%H:%M:%S))"
        exit 0
    fi
done
echo "vinilo-revisor NO late en 2 min; mira: journalctl --user -u vinilo-revisor -n 30" >&2
exit 1
