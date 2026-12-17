#!/usr/bin/env bash
# Prueba real del revisor con la toma de The Immaculate Collection (8-dic):
# arma un encargo en un temporal, lanza pi una vez de verdad (cuesta unos
# céntimos), pasa la decisión por la validación del grabador y compara los
# cortes con esperado.json. Sale con 0 solo si la validación y la comparación
# pasan.
#
#   ~/vinilo/revisor/probar-madonna.sh [--antigua]
#
# --antigua: el encargo lleva la propuesta del algoritmo de antes del arreglo
# (c2964fd^: 11 grupos, el «Into the Groove» de 11:42), para medir al agente
# y no al algoritmo. Modelo: VINILO_REVISOR_MODELO (admite «:medium» para el
# razonamiento). Imagen de las herramientas: VINILO_REVISOR_IMAGEN
# (vinilo-grabar-test por defecto; la de producción no se reconstruye hasta
# el despliegue). Todo queda en /tmp/claude-1000/vinilo-madonna.*: no se toca
# /srv/vinilos (salvo leer la prueba) ni /opt/dockerapps.
set -euo pipefail

ANTIGUA=()
case "${1:-}" in
  --antigua) ANTIGUA=(--antigua) ;;
  "") ;;
  *) echo "uso: $0 [--antigua]" >&2; exit 2 ;;
esac

DIR=$(cd "$(dirname "$0")" && pwd)
PRUEBA=/srv/vinilos/.pruebas/2026-12-08-immaculate-collection
TOMA=1796724190898
IMAGEN=${VINILO_REVISOR_IMAGEN:-vinilo-grabar-test}
export VINILO_REVISOR_MODELO=${VINILO_REVISOR_MODELO:-deepseek/deepseek-v4-pro:max}

mkdir -p /tmp/claude-1000
TMP=$(mktemp -d /tmp/claude-1000/vinilo-madonna.XXXXXX)
RAIZ=$TMP/revision
CARPETA=$RAIZ/$TOMA
CACHE=$TMP/cache
mkdir -p "$CARPETA" "$CACHE"
echo "carpeta de la prueba: $TMP (modelo $VINILO_REVISOR_MODELO${ANTIGUA:+, propuesta antigua})"

# La mitad «grabador», en la imagen de test con el código del repo.
grabador() {
  docker run --rm --user "$(id -u):$(id -g)" -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/app \
    -v "$DIR/../grabar:/app:ro" -v "$DIR/prueba_madonna.py:/prueba_madonna.py:ro" \
    -v "$PRUEBA:$PRUEBA:ro" -v "$TMP:$TMP" \
    "$IMAGEN" python /prueba_madonna.py "$@"
}

grabador encargo "$PRUEBA" "$CARPETA" "${ANTIGUA[@]}"

# pi, como lo lanza el servicio (revisor.revisar), con el token de Discogs del .env.
VINILO_REVISOR_RAIZ=$RAIZ VINILO_REVISOR_IMAGEN=$IMAGEN VINILO_REVISOR_CACHE=$CACHE \
  python3 -I - "$DIR" "$CARPETA" <<'EOF'
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import revisor
if not os.environ.get("DISCOGS_TOKEN"):
    revisor.cargar_token(Path(os.environ.get("VINILO_REVISOR_ENV",
                                             str(Path.home() / "microserver" / ".env"))))
revisor.revisar(Path(sys.argv[2]))
EOF

echo
grep -m1 '^- Empezó' "$CARPETA/revision.md" || true
grep -m1 '^- Resultado' "$CARPETA/revision.md" || true
if [[ ! -f $CARPETA/decision.json ]]; then
  echo "SIN DECISIÓN: $(cat "$CARPETA/error.txt" 2>/dev/null)"
  exit 1
fi
python3 -I -c 'import json,sys; print("resumen:", json.load(open(sys.argv[1])).get("resumen"))' \
  "$CARPETA/decision.json"

echo
echo "== Validación del grabador =="
valida=0
grabador validar "$PRUEBA" "$CARPETA" "$CACHE" || valida=1

echo
echo "== Cortes contra esperado.json =="
cuadra=0
python3 -I "$DIR/comparar.py" "$CARPETA/decision.json" "$PRUEBA/esperado.json" || cuadra=1

echo
echo "revision.md: $CARPETA/revision.md"
if (( valida == 0 && cuadra == 0 )); then
  echo "PRUEBA SUPERADA"
  exit 0
fi
echo "PRUEBA FALLIDA ($( ((valida)) && echo 'validación ')$( ((cuadra)) && echo 'cortes'))"
exit 1
