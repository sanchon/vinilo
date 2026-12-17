"""Letras de LrcLib para cada canción grabada (copia de ``buscar`` de
cd_bandeja/letras.py del repo cd-bandeja, que va en otra imagen).

Se guardan junto a la pista (``NN Título.lrc`` si están sincronizadas,
``.txt`` si solo hay texto) y Jellyfin las lee como letras externas. Sin letra
o sin red, la pista se queda sin ella.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request

_UA = "vinilo-grabar/1.0 (homelab)"


def buscar(artista: str, titulo: str, album: str, segundos: float | None,
           abrir=urllib.request.urlopen) -> tuple[str, str] | None:
    """(texto, extensión) de la letra, o None.

    LrcLib necesita la duración (admite ±2 s) para dar con la versión buena.
    """
    if not segundos:
        return None
    q = urllib.parse.urlencode({"artist_name": artista, "track_name": titulo,
                                "album_name": album, "duration": round(segundos)})
    req = urllib.request.Request(f"https://lrclib.net/api/get?{q}", headers={"User-Agent": _UA})
    try:
        with abrir(req, timeout=15) as r:
            datos = json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    if datos.get("instrumental"):
        return None
    for clave, ext in (("syncedLyrics", ".lrc"), ("plainLyrics", ".txt")):
        texto = (datos.get(clave) or "").strip()
        if texto:
            return texto, ext
    return None
