"""Dónde va cada cara, si se guarda y cómo se etiqueta.

``/srv/vinilos/<Artista>/<Álbum (año)>/Cara A.flac`` + ``cover.jpg``, con el
estado del álbum en ``.vinilo-grabar.json``: ``{"rgid", "caras": {nombre:
{"grabada": iso, "duracion": s}}}``. Se conserva la primera grabación
completa de cada cara; una incompleta nunca se guarda (issue #7).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mutagen.flac import FLAC, Picture

ESTADO = ".vinilo-grabar.json"
DESCONOCIDO = "Vinilo desconocido"


@dataclass
class Disco:
    rgid: str | None
    artista: str
    album: str
    ano: str
    portada: str | None
    release_id: str | None
    artista_id: str | None


# Copia de ``nombre_seguro`` de cd-bandeja/cd_bandeja/nombres.py (otra imagen).
_RE_PROHIBIDOS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVADOS = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)),
                         *(f"LPT{n}" for n in range(1, 10))})


def nombre_seguro(texto: str, max_len: int = 120) -> str:
    r = _RE_PROHIBIDOS.sub("_", texto).rstrip(". ")
    if not r:
        return "_"
    if r.split(".", 1)[0].upper() in _RESERVADOS:
        r = "_" + r
    if len(r) > max_len:
        r = r[:max_len].rstrip(". ") or "_"
    return r


def nombre_cara(letras: list[str] | None, orden: int) -> str:
    """«Cara A», «Caras A y B», «Caras A, B y C»; sin letras, «Cara <orden>»."""
    if not letras:
        return f"Cara {orden}"
    if len(letras) == 1:
        return f"Cara {letras[0]}"
    return f"Caras {', '.join(letras[:-1])} y {letras[-1]}"


def numero(letras: list[str] | None, orden: int) -> int:
    """Número de pista: posición de la primera letra (A=1) o el orden."""
    if letras and len(letras[0]) == 1 and letras[0].isalpha():
        return ord(letras[0].upper()) - ord("A") + 1
    return orden


def carpeta(raiz: Path, disco: Disco | None, ahora: datetime) -> Path:
    if disco is None:
        return raiz / DESCONOCIDO / nombre_seguro(
            f"{DESCONOCIDO} ({ahora:%Y-%m-%d %H:%M})")
    album = f"{disco.album} ({disco.ano})" if disco.ano else disco.album
    return raiz / nombre_seguro(disco.artista) / nombre_seguro(album)


def _estado(dir_album: Path) -> dict:
    try:
        return json.loads((dir_album / ESTADO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"rgid": None, "caras": {}}


def ya_grabadas(dir_album: Path) -> list[str]:
    return list(_estado(dir_album).get("caras", {}))


def decidir(dir_album: Path, nombre: str, completa: bool, regrabar: bool) -> str:
    """``"guardar"``, ``"sustituir"``, ``"ya_grabada"`` o ``"incompleta"``."""
    if not completa:
        return "incompleta"
    if nombre not in _estado(dir_album).get("caras", {}):
        return "guardar"
    return "sustituir" if regrabar else "ya_grabada"


def _mmss(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def lista_canciones(canciones: list[dict]) -> str:
    return "\n".join(f"{c['posicion']} {c['titulo']}"
                     + (f" ({_mmss(c['duracion'])})" if c.get("duracion") else "")
                     for c in canciones)


def guardar(tmp_flac: Path, dir_album: Path, nombre: str, disco: Disco | None,
            canciones: list[dict], numero: int, duracion: float,
            portada: bytes | None) -> Path:
    """Etiqueta *tmp_flac* y lo mueve a ``dir_album/<nombre>.flac``."""
    f = FLAC(str(tmp_flac))
    f.delete()
    f.clear_pictures()
    album = disco.album if disco else dir_album.name
    artista = disco.artista if disco else DESCONOCIDO
    etiquetas = {"title": nombre, "album": album, "artist": artista,
                 "albumartist": artista, "tracknumber": str(numero)}
    if disco:
        etiquetas.update({"date": disco.ano, "musicbrainz_releasegroupid": disco.rgid,
                          "musicbrainz_albumid": disco.release_id,
                          "musicbrainz_artistid": disco.artista_id,
                          "musicbrainz_albumartistid": disco.artista_id})
    if canciones:
        lista = lista_canciones(canciones)
        etiquetas.update({"comment": lista, "description": lista})
    for k, v in etiquetas.items():
        if v:
            f[k] = v
    if portada:
        p = Picture()
        p.type, p.mime, p.data = 3, "image/jpeg", portada
        f.add_picture(p)
    f.save()

    dir_album.mkdir(parents=True, exist_ok=True)
    destino = dir_album / f"{nombre_seguro(nombre)}.flac"
    os.replace(tmp_flac, destino)
    if portada and not (dir_album / "cover.jpg").exists():
        (dir_album / "cover.jpg").write_bytes(portada)
    e = _estado(dir_album)
    e["rgid"] = disco.rgid if disco else None
    e.setdefault("caras", {})[nombre] = {"grabada": datetime.now().isoformat(timespec="seconds"),
                                        "duracion": duracion}
    fd, tmp = tempfile.mkstemp(prefix=".vinilo-grabar-", suffix=".json", dir=dir_album)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(e, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, dir_album / ESTADO)
    return destino
