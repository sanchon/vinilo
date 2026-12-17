"""Discogs para el revisor: la colección del dueño del token y duraciones de una edición.

Con caché en disco (la colección 24 h; cada edición sin caducidad, no
cambia) y una pausa de más de 1 s entre peticiones (Discogs deja 60/min con
token). El token solo viaja en la cabecera ``Authorization``: nunca se
escribe en la caché ni en lo que se devuelve.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import urllib.request
from pathlib import Path

API = "https://api.discogs.com"
USER_AGENT = "vinilo-grabar/1.0"
# Sin DISCOGS_USUARIO, el dueño del token (``/oauth/identity``).
USUARIO = os.environ.get("DISCOGS_USUARIO", "")
CADUCIDAD_S = 24 * 3600
ENTRE_PETICIONES_S = 1.1


def _pedir(url: str, token: str, abrir) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Authorization": f"Discogs token={token}"})
    with abrir(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def _artistas(lista: list[dict]) -> str:
    """«Madonna» o «A, B»: los nombres con su unión; Discogs a veces añade «(2)»."""
    texto = ""
    for i, a in enumerate(lista or []):
        texto += re.sub(r"\s*\(\d+\)$", "", a.get("name", ""))
        if i < len(lista) - 1:
            union = (a.get("join") or ",").strip()
            texto += (" " + union + " ") if union not in (",", "") else ", "
    return texto


def _segundos(duracion: str) -> float | None:
    """«3:57» → 237.0; «1:02:03» → 3723.0; vacío o raro → None."""
    try:
        total = 0
        for parte in (duracion or "").strip().split(":"):
            total = total * 60 + int(parte)
        return float(total) if (duracion or "").strip() else None
    except ValueError:
        return None


def _guardar(fichero: Path, datos) -> None:
    """Escribe la caché de golpe (temporal en la misma carpeta y `os.replace`):
    el grabador u otra herramienta que la lea a la vez nunca ve un JSON a medias."""
    fichero.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=fichero.parent, prefix=f".{fichero.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False)
        os.chmod(tmp, 0o644)
        os.replace(tmp, fichero)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def coleccion(token: str, cache: Path, abrir=urllib.request.urlopen, ahora=time.time,
              dormir=time.sleep) -> list[dict]:
    """Los discos de la colección: ``{"id", "artista", "titulo", "ano"}``."""
    fichero = Path(cache) / "discogs-coleccion.json"
    try:
        guardado = json.loads(fichero.read_text())
        if ahora() - guardado["epoch"] < CADUCIDAD_S:
            return guardado["discos"]
    except (OSError, ValueError, KeyError):
        pass
    usuario = USUARIO
    if not usuario:
        usuario = _pedir(f"{API}/oauth/identity", token, abrir)["username"]
        dormir(ENTRE_PETICIONES_S)
    discos, pagina, paginas = [], 1, 1
    while pagina <= paginas:
        if pagina > 1:
            dormir(ENTRE_PETICIONES_S)
        datos = _pedir(f"{API}/users/{usuario}/collection/folders/0/releases"
                       f"?per_page=100&page={pagina}", token, abrir)
        paginas = (datos.get("pagination") or {}).get("pages", 1)
        for r in datos.get("releases") or []:
            b = r.get("basic_information") or {}
            discos.append({"id": r["id"], "artista": _artistas(b.get("artists")),
                           "titulo": b.get("title", ""), "ano": b.get("year") or None})
        pagina += 1
    _guardar(fichero, {"epoch": ahora(), "discos": discos})
    return discos


def edicion(release_id: int, token: str, cache: Path, abrir=urllib.request.urlopen,
            dormir=time.sleep) -> dict:
    """La edición con sus pistas y duraciones (``None`` si Discogs no las da)."""
    fichero = Path(cache) / f"discogs-{release_id}.json"
    try:
        return json.loads(fichero.read_text())
    except (OSError, ValueError):
        pass
    datos = _pedir(f"{API}/releases/{release_id}", token, abrir)
    ed = {"id": datos.get("id", release_id), "artista": _artistas(datos.get("artists")),
          "titulo": datos.get("title", ""), "ano": datos.get("year") or None,
          "pistas": [{"posicion": p["position"], "titulo": p.get("title", ""),
                      "duracion": _segundos(p.get("duration"))}
                     for p in datos.get("tracklist") or [] if p.get("position")]}
    _guardar(fichero, ed)
    return ed
