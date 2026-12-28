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
# En el título del álbum (no en la carpeta): la ficha de un artista en Jellyfin junta los
# álbumes de todas las bibliotecas, y así el vinilo se distingue del digital.
MARCA = " (vinilo)"


@dataclass
class Disco:
    rgid: str | None
    artista: str
    album: str
    ano: str
    portada: str | None
    release_id: str | None
    artista_id: str | None
    discogs_release: int | None = None     # disco sin edición en vinilo en MusicBrainz


# Copia de ``nombre_seguro`` de cd_bandeja/nombres.py del repo cd-bandeja (otra imagen).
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




def _mmss(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def lista_canciones(canciones: list[dict]) -> str:
    return "\n".join(f"{c['posicion']} {c['titulo']}"
                     + (f" ({_mmss(c['duracion'])})" if c.get("duracion") else "")
                     for c in canciones)



# ── Por canciones y grupos (diseño 2026-11-29) ───────────────────────────────
#
# Estado del álbum: {"rgid", "release_id", "pistas": {posición: {"fichero",
# "grabada", "duracion", "confianza", "toma", "nota", "revision"}}}. Las pistas de un grupo
# (encadenadas, sin silencio entre ellas) comparten fichero.

def titulo_grupo(canciones: list[dict], letras_completas: list[str]) -> str:
    """Una pista: su título. Caras enteras: «Cara A», «Caras A y B». Un trozo
    encadenado: los títulos unidos con « / »."""
    if len(canciones) == 1:
        return canciones[0]["titulo"]
    if letras_completas:
        return nombre_cara(letras_completas, 1)
    return " / ".join(c["titulo"] for c in canciones)


def nombre_fichero(primera: dict, titulo: str) -> str:
    prefijo = f"{primera['numero']:02d}"
    if primera.get("discos", 1) > 1:
        prefijo = f"{primera['disco']}-{prefijo}"
    return nombre_seguro(f"{prefijo} {titulo}") + ".flac"


def _estado_pistas(dir_album: Path) -> dict:
    """El estado del álbum, sin las pistas cuyo fichero ya no está (borradas
    desde Jellyfin): esas vuelven a grabarse en la próxima escucha."""
    e = _estado(dir_album)
    e["pistas"] = {pos: p for pos, p in e.get("pistas", {}).items()
                   if (dir_album / p.get("fichero", "")).is_file()}
    return e


def pendientes(dir_album: Path, posiciones: list[str], regrabar: bool) -> bool:
    grabadas = _estado_pistas(dir_album)["pistas"]
    return regrabar or any(p not in grabadas for p in posiciones)


def posiciones_grabadas(dir_album: Path) -> list[str]:
    return list(_estado_pistas(dir_album)["pistas"])


def release_guardada(dir_album: Path) -> str | None:
    return _estado_pistas(dir_album).get("release_id")


def discogs_guardada(dir_album: Path) -> int | None:
    """La edición de Discogs con la que se guardó el álbum (discos sin edición
    en vinilo en MusicBrainz), o None."""
    return _estado_pistas(dir_album).get("discogs_release")


def _escribir_estado(dir_album: Path, e: dict) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".vinilo-grabar-", suffix=".json", dir=dir_album)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(e, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, dir_album / ESTADO)


def _portada(f: FLAC, dir_album: Path, portada: bytes | None) -> None:
    if not portada:
        return
    p = Picture()
    p.type, p.mime, p.data = 3, "image/jpeg", portada
    f.add_picture(p)
    if not (dir_album / "cover.jpg").exists():
        (dir_album / "cover.jpg").write_bytes(portada)


def guardar_grupo(tmp_flac: Path, dir_album: Path, disco: Disco, canciones: list[dict],
                  titulo: str, confianza: str, toma: str, portada: bytes | None,
                  nota: str = "", revision: str = "algoritmo") -> Path:
    """Etiqueta el trozo *tmp_flac* de un grupo de pistas y lo deja en el álbum.
    `nota` (del revisor) y `revision` («pi» o «algoritmo») van a cada pista."""
    dir_album.mkdir(parents=True, exist_ok=True)
    primera = canciones[0]
    artistas = {c.get("artista") for c in canciones if c.get("artista")}
    f = FLAC(str(tmp_flac))
    f.delete()
    f.clear_pictures()
    etiquetas = {"title": titulo, "artist": artistas.pop() if len(artistas) == 1 else disco.artista,
                 "album": disco.album + MARCA, "albumartist": disco.artista, "date": disco.ano,
                 "tracknumber": str(primera["numero"]), "tracktotal": str(primera.get("total", "")),
                 "discnumber": str(primera.get("disco", 1)),
                 "disctotal": str(primera.get("discos", 1)),
                 "musicbrainz_trackid": primera.get("recording_id"),
                 "musicbrainz_releasetrackid": primera.get("track_id"),
                 "musicbrainz_albumid": disco.release_id,
                 "musicbrainz_releasegroupid": disco.rgid,
                 "musicbrainz_artistid": disco.artista_id,
                 "musicbrainz_albumartistid": disco.artista_id,
                 "discogs_release_id": str(disco.discogs_release) if disco.discogs_release else None,
                 "comment": lista_canciones(canciones)}
    for k, v in etiquetas.items():
        if v:
            f[k] = v
    _portada(f, dir_album, portada)
    f.save()

    destino = dir_album / nombre_fichero(primera, titulo)
    os.replace(tmp_flac, destino)
    e = _estado_pistas(dir_album)
    viejos = {e["pistas"][c["posicion"]]["fichero"] for c in canciones
              if c["posicion"] in e["pistas"]}
    ahora = datetime.now().isoformat(timespec="seconds")
    for c in canciones:
        e["pistas"][c["posicion"]] = {"fichero": destino.name, "grabada": ahora,
                                      "duracion": c.get("duracion"), "confianza": confianza,
                                      "toma": toma, "nota": nota, "revision": revision}
    e["rgid"], e["release_id"] = disco.rgid, disco.release_id
    if disco.discogs_release:
        e["discogs_release"] = disco.discogs_release
    en_uso = {p["fichero"] for p in e["pistas"].values()}
    for viejo in viejos - en_uso:
        for f in (viejo, Path(viejo).with_suffix(".lrc").name, Path(viejo).with_suffix(".txt").name):
            (dir_album / f).unlink(missing_ok=True)
    _escribir_estado(dir_album, e)
    return destino


def guardar_desconocido(tmp_flac: Path, raiz: Path, inicio: datetime) -> Path:
    """La toma entera de un disco no reconocido, sin cortar."""
    nombre = nombre_seguro(f"{DESCONOCIDO} ({inicio:%Y-%m-%d %H:%M})")
    dir_album = raiz / DESCONOCIDO / nombre
    dir_album.mkdir(parents=True, exist_ok=True)
    f = FLAC(str(tmp_flac))
    f.delete()
    for k, v in {"title": nombre, "album": nombre, "artist": DESCONOCIDO,
                 "albumartist": DESCONOCIDO, "tracknumber": "1"}.items():
        f[k] = v
    f.save()
    destino = dir_album / f"{nombre}.flac"
    os.replace(tmp_flac, destino)
    return destino
