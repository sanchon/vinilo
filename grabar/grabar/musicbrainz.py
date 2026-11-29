"""Ediciones de un *release group* de MusicBrainz, con caché, espaciado y
reintentos (MusicBrainz da 503 a menudo, como en ``cd-bandeja``)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

USER_AGENT = "vinilo-grabar/1.0 ( homelab )"
INTERVALO_S = 1.5
ESPERAS_S = (3, 6, 9)               # 4 intentos

_cache: dict[str, list[dict]] = {}
_ultima: list[float | None] = [None]   # instante de la última petición


def ediciones(rgid: str, abrir=urllib.request.urlopen, esperar=time.sleep,
              reloj=time.monotonic) -> list[dict]:
    """Las ediciones (con pistas y medios) del release group *rgid*.
    Lanza ``OSError`` si MusicBrainz no responde."""
    if rgid in _cache:
        return _cache[rgid]
    url = (f"https://musicbrainz.org/ws/2/release?release-group={rgid}"
           "&inc=recordings+artist-credits+media&limit=100&fmt=json")
    error: OSError | None = None
    for intento in range(len(ESPERAS_S) + 1):
        if intento:
            esperar(ESPERAS_S[intento - 1])
        if _ultima[0] is not None:
            falta = INTERVALO_S - (reloj() - _ultima[0])
            if falta > 0:
                esperar(falta)
        _ultima[0] = reloj()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with abrir(req, timeout=30) as r:
                datos = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code != 503:
                raise
            error = e
            continue
        except (urllib.error.URLError, TimeoutError) as e:
            error = e
            continue
        _cache[rgid] = datos.get("releases") or []
        return _cache[rgid]
    raise OSError(f"MusicBrainz no responde: {error}")
