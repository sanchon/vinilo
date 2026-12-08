"""Mitad «grabador» de la prueba real con la toma de *The Immaculate Collection*.

Corre en la imagen de test del grabador (``vinilo-grabar-test``), lanzada por
``probar-madonna.sh``. No escribe en la biblioteca: el grabador trabaja con
una raíz vacía en un temporal (ningún álbum guardado, como la primera vez).

    python prueba_madonna.py encargo <prueba> <carpeta> [--antigua]
        Escribe <carpeta>/encargo.json con la propuesta de `Grabador._proponer`
        (o con <prueba>/propuesta-antigua.json si --antigua). Su `inicio` es
        «ahora − duración», para que el revisor tenga el plazo entero.
    python prueba_madonna.py validar <prueba> <carpeta> <cache>
        Pasa <carpeta>/decision.json por `Grabador._validar` (la misma
        validación que antes de guardar: niveles del FLAC de verdad y la
        colección y las ediciones de Discogs de <cache>). Imprime «validada»
        o «rechazada: <motivo>» y sale con 0 o 1.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from grabar import musicbrainz, revision
from grabar import grabador as G

TOMA = "1796724190898"


def _grabador(prueba: Path, datos: Path) -> tuple[G.Grabador, dict, dict]:
    meta = json.loads((prueba / f"{TOMA}.json").read_text(encoding="utf-8"))
    lineas = [json.loads(l) for l in (prueba / "reconocidas.jsonl").read_text(encoding="utf-8")
              .splitlines() if l.strip()]
    raiz = Path(tempfile.mkdtemp(prefix="raiz-vacia-"))
    deps = G.Deps(estado=lambda: {}, reconocidas=lambda: lineas, lector=lambda: None,
                  ediciones=musicbrainz.ediciones, portada=lambda u: None,
                  avisar=lambda p: True, log=lambda m: print(m, file=sys.stderr))
    g = G.Grabador(deps, raiz, raiz / "control", datos)
    inicio = datetime.fromisoformat(meta["inicio"]).timestamp()
    toma = {"nombre": TOMA, "flac": prueba / f"{TOMA}.flac", "inicio": inicio}
    return g, toma, meta


def encargo(prueba: Path, carpeta: Path, antigua: bool) -> None:
    g, toma, meta = _grabador(prueba, Path(tempfile.mkdtemp(prefix="datos-")))
    segmentos = g._proponer(toma, toma["inicio"], meta["duracion"], meta["silencios"])
    lineas = g._lineas(toma["inicio"], toma["inicio"] + meta["duracion"])
    ahora = datetime.now().astimezone()
    meta = dict(meta, inicio=(ahora - timedelta(seconds=meta["duracion"])).isoformat())
    enc = revision.encargo(toma, meta, lineas, segmentos, {}, "/srv/vinilos")
    if antigua:
        enc["propuesta"] = json.loads((prueba / "propuesta-antigua.json").read_text(encoding="utf-8"))
    revision.escribir(carpeta, "encargo.json", enc)
    guardables = [g_ for d in enc["propuesta"] for g_ in d["grupos"] if g_["guardar"]]
    print(f"encargo {'con la propuesta ANTIGUA' if antigua else 'con la propuesta actual'}: "
          f"{len(enc['propuesta'])} discos, {len(guardables)} grupos guardables, "
          f"{len(enc['reconocidas'])} líneas oídas")


def validar(prueba: Path, carpeta: Path, cache: Path) -> int:
    datos = Path(tempfile.mkdtemp(prefix="datos-"))
    (datos / "cache").symlink_to(cache)
    g, toma, meta = _grabador(prueba, datos)
    decision = revision.leer_decision(carpeta)
    if decision is None:
        print("rechazada: no hay decision.json (o no es un objeto JSON)")
        return 1
    segmentos = g._proponer(toma, toma["inicio"], meta["duracion"], meta["silencios"])
    p = {"toma": toma, "segmentos": segmentos}
    resultado, motivo = g._validar(decision, p, meta["silencios"], meta["duracion"])
    if resultado is None:
        print(f"rechazada: {motivo}")
        return 1
    print(f"validada ({sum(len(s['grupos']) for s in resultado)} grupos)")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[0] == "encargo":
        encargo(Path(argv[1]), Path(argv[2]), "--antigua" in argv[3:])
        return 0
    if len(argv) == 4 and argv[0] == "validar":
        return validar(Path(argv[1]), Path(argv[2]), Path(argv[3]))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
