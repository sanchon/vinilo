"""Aviso para darle la vuelta al disco (diseño 2026-11-29, §7b).

Mientras la toma sigue abierta, con 10 s de silencio, el grabador mira si ese
silencio cae donde debería acabar la cara: el inicio de la última canción
reconocida (ancla) más lo que le queda a la cara según MusicBrainz. Si es así,
manda un POST al webhook de Home Assistant (package ``vinilo_avisos.yaml``),
que avisa al iPhone y a las teles encendidas.
"""

from __future__ import annotations

import json
import urllib.request

from grabar.caras import _letra

SILENCIO_S = 10          # silencio seguido para mirar si se ha acabado la cara
MARGEN_FIN_S = 20        # el silencio tiene que empezar a 20 s o menos del fin previsto


def fin_de_cara(canciones: list[dict], anclas: list[tuple[int, float]], letra: str) -> float | None:
    """Segundo de la toma en que acaba la cara *letra*, desde su última ancla."""
    de_la_cara = [(i, t) for i, t in anclas if _letra(canciones[i]["posicion"]) == letra]
    if not de_la_cara:
        return None
    i, t = max(de_la_cara)
    resto = [c for c in canciones[i:] if _letra(c["posicion"]) == letra]
    return t + sum(c.get("duracion") or 0 for c in resto)


def texto(album: str, letra: str, ultima: bool) -> tuple[str, str]:
    if ultima:
        return "Vinilo", f"Se ha acabado {album} (cara {letra})"
    return "Vinilo", f"Se ha acabado la cara {letra} de {album}: dale la vuelta"


def enviar(url: str, titulo: str, mensaje: str, abrir=urllib.request.urlopen) -> bool:
    if not url:
        return False
    req = urllib.request.Request(url, method="POST",
                                 data=json.dumps({"titulo": titulo, "mensaje": mensaje}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with abrir(req, timeout=10):
            return True
    except (OSError, ValueError):
        return False
