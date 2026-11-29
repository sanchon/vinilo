"""Registro de lo que Shazam reconoce de verdad (para vinilo-grabar).

Una línea JSON por cada respuesta de Shazam que reconoce una canción, sea
cual sea el camino del bucle (canción nueva, confirmación de una anticipada,
anticipación fallida o la misma canción otra vez). Las anticipaciones y las
respuestas sin coincidencia no se escriben. vinilo-grabar lo lee al cerrar
cada toma para saber qué sonó y cuándo empezó cada canción: ``captura`` es la
hora en que se empezó a recibir el trozo y ``offset`` el segundo de la
canción en que empieza, así que la canción empezó en ``captura − offset``.

Solo librería estándar. Un fallo al escribir nunca tumba al reconocedor.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path

DIAS = 7
_FORMATO = "%Y-%m-%dT%H:%M:%S.%f%z"


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().strftime(_FORMATO)


def epoch(iso: str) -> float:
    """Inverso de la hora de ``captura`` (admite también sin décimas)."""
    for formato in (_FORMATO, "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(iso, formato).timestamp()
        except (TypeError, ValueError):
            continue
    raise ValueError(f"hora no válida: {iso!r}")


def linea(captura: float, offset: float | None, tema: dict, actual: dict) -> dict:
    """La línea de un reconocimiento: canción y artista según Shazam (*tema*)
    y el disco que el reconocedor tiene deducido (*actual*)."""
    actual = actual or {}
    return {"captura": _iso(captura), "offset": offset,
            "cancion": tema.get("cancion", ""), "artista": tema.get("artista", ""),
            "musicbrainz": actual.get("musicbrainz", "") or "",
            "album": actual.get("album", "") or "", "ano": actual.get("ano", "") or "",
            "portada": actual.get("portada", "") or ""}


def anotar(ruta: Path, entrada: dict) -> None:
    try:
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(json.dumps(entrada, ensure_ascii=False) + "\n")
    except OSError:
        pass


def recortar(ruta: Path, ahora: float | None = None, dias: int = DIAS) -> None:
    """Deja solo las líneas de los últimos *dias* que se puedan leer."""
    ahora = time.time() if ahora is None else ahora
    try:
        texto = Path(ruta).read_text(encoding="utf-8")
    except OSError:
        return
    quedan = []
    for l in texto.splitlines():
        try:
            if ahora - epoch(json.loads(l)["captura"]) <= dias * 86400:
                quedan.append(l)
        except (ValueError, KeyError, TypeError):
            continue
    try:
        fd, tmp = tempfile.mkstemp(dir=Path(ruta).parent, prefix=".reconocidas-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("".join(l + "\n" for l in quedan))
        os.chmod(tmp, 0o644)
        os.replace(tmp, ruta)
    except OSError:
        pass
