"""Qué cara del vinilo ha sonado y si está completa, con las ediciones de
MusicBrainz y los títulos que Shazam confirmó.

Reglas (plan de la issue #7):

- Solo cuentan los medios con ``format`` que contenga «Vinyl» y cuyas pistas
  tengan letra de cara («A1», «B3»…).
- Una edición vale si contiene las oídas (comparadas por :func:`clave`) y las
  caras que tocan son consecutivas (A; A y B; C y D). Las oídas que no están
  en la edición se ignoran (un falso positivo de Shazam a media cara), siempre
  que queden al menos 2; con una sola oída, tiene que estar.
- Entre las que valen gana la que las tiene en el mismo orden en que sonaron;
  si empatan, la primera de MusicBrainz.
- Completa: la primera oída es la primera pista de la primera cara y la
  última oída, la última pista de la última cara.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field


@dataclass
class Cara:
    letras: list[str]
    completa: bool
    release_id: str | None
    canciones: list[dict] = field(default_factory=list)


def _normalizar(t: str) -> str:
    # Copia de ``normalizar`` de vinilo/reconocer/letra.py (otra imagen: no se
    # importa). Apóstrofos fuera, rectos o tipográficos («I’ve» = «I've»).
    t = re.sub(r"['’‘`´]", "", t or "")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\s*[\(\[].*?[\)\]]", "", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _titulo_para_buscar(titulo: str) -> str:
    # Copia de ``titulo_para_buscar`` de vinilo/reconocer/reconocer.py:
    # «X - Remastered 1996», «Y (Edit)» → a secas.
    t = re.sub(r"\s+-\s+.*$", "", titulo)
    return re.sub(r"\s*[\(\[].*?[\)\]]", "", t).strip() or titulo


def clave(titulo: str) -> str:
    """Copia de ``clave`` de vinilo/reconocer/reconocer.py: para comparar
    títulos de Shazam y de MusicBrainz («Una Calle de Paris» / «Una calle de
    París», «X (Remastered)»)."""
    return _normalizar(_titulo_para_buscar(titulo or ""))


_ROMANOS = {"I": "A", "II": "B", "III": "C", "IV": "D", "V": "E", "VI": "F", "VII": "G",
            "VIII": "H", "IX": "I", "X": "J"}


def _letra(numero: str) -> str | None:
    """Letra de la cara: «A1» → A. Las caras en romanos («III», como en la
    edición original de The Köln Concert) se traducen a letras (III → C)."""
    m = re.match(r"([A-Za-z]+)\d*$", (numero or "").strip())
    if not m:
        return None
    letra = m.group(1).upper()
    solo_cara = m.group(0) == m.group(1)          # «III», no «I3» (cara I de una caja)
    return _ROMANOS.get(letra, letra) if solo_cara else letra


def _credito(credito: list[dict]) -> str:
    return "".join(c.get("name", "") + c.get("joinphrase", "") for c in credito or [])


def _pistas_en_vinilo(release: dict) -> list[dict]:
    """Todas las pistas en vinilo de la edición, en orden, con su número en
    el álbum entero (1…n), su disco y los identificadores de MusicBrainz."""
    medios = [m for m in release.get("media") or [] if "Vinyl" in (m.get("format") or "")]
    pistas = []
    for n_disco, medio in enumerate(medios, 1):
        for t in medio.get("tracks") or []:
            letra = _letra(t.get("number", ""))
            if letra is None:
                return []           # vinilo sin letras de cara: no sirve
            largo = t.get("length") or (t.get("recording") or {}).get("length")
            pistas.append({"posicion": t["number"].upper(), "letra": letra,
                           "titulo": t.get("title", ""),
                           "duracion": largo / 1000 if largo else None,
                           "numero": len(pistas) + 1, "disco": n_disco, "discos": len(medios),
                           "recording_id": (t.get("recording") or {}).get("id"),
                           "track_id": t.get("id"),
                           "artista": _credito(t.get("artist-credit"))
                           or _credito(release.get("artist-credit"))})
    for p in pistas:
        p["total"] = len(pistas)
    return pistas


def _consecutivas(letras: list[str]) -> bool:
    if len(letras) == 1:
        return True
    if any(len(l) != 1 for l in letras):
        return False
    return all(ord(b) - ord(a) == 1 for a, b in zip(letras, letras[1:]))


def _evaluar(release: dict, oidas: list[str]):
    pistas = _pistas_en_vinilo(release)
    if not pistas:
        return None
    claves = [clave(p["titulo"]) for p in pistas]
    indices = []                    # índice de pista de cada oída que está
    for o in oidas:
        k = clave(o)
        candidatos = [i for i, c in enumerate(claves) if c == k]
        if not candidatos:
            continue
        posterior = [i for i in candidatos if not indices or i >= indices[-1]]
        indices.append((posterior or candidatos)[0])
    if not indices or (len(indices) < len(oidas) and len(indices) < 2):
        return None
    letras = sorted({pistas[i]["letra"] for i in indices}, key=lambda l: (len(l), l))
    if not _consecutivas(letras):
        return None
    en_orden = all(a <= b for a, b in zip(indices, indices[1:]))
    de_las_caras = [p for p in pistas if p["letra"] in letras]
    primera = next(i for i, p in enumerate(pistas) if p["letra"] == letras[0])
    ultima = max(i for i, p in enumerate(pistas) if p["letra"] == letras[-1])
    completa = indices[0] == primera and indices[-1] == ultima
    cara = Cara(letras=letras, completa=completa, release_id=release.get("id"),
                canciones=[{k: v for k, v in p.items() if k != "letra"} for p in de_las_caras])
    return len(indices), en_orden, cara


def identificar(ediciones: list[dict], oidas: list[str]) -> Cara | None:
    """La cara que ha sonado, o None si ninguna edición en vinilo encaja."""
    mejor = None
    for orden, release in enumerate(ediciones):
        r = _evaluar(release, oidas)
        if r is None:
            continue
        n, en_orden, cara = r
        clave_orden = (-n, not en_orden, orden)
        if mejor is None or clave_orden < mejor[0]:
            mejor = (clave_orden, cara)
    return mejor[1] if mejor else None
