"""Compara los cortes de una decisión del revisor con los buenos de una toma.

    python3 -I comparar.py <decision.json> <esperado.json>

Una línea por pista de `esperado.json` (``A3 Borderline: inicio +0,3 s, fin
−0,1 s ✓``) y otra por cada cosa de más. Sale con 0 solo si están todas, cada
una sola en su grupo, con los dos bordes a ≤ 1 s, del mismo disco y edición, y
nada más. Solo compara los cortes: si el grabador aceptaría la decisión lo
dice `prueba_madonna.py validar`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

TOLERANCIA_S = 1.0


def _s(x: float) -> str:
    return f"{x:+.1f}".replace(".", ",").replace("-", "−") + " s"


def comparar(decision: dict, esperado: dict) -> tuple[list[str], bool]:
    lineas: list[str] = []
    ok = True
    grupos: dict[str, list[dict]] = {}
    for d in decision.get("discos") or []:
        if d.get("rgid") != esperado.get("disco") or d.get("release_id") != esperado.get("release_id"):
            lineas.append(f"✗ disco {d.get('rgid')} edición {d.get('release_id')}: se esperaba "
                          f"{esperado.get('disco')} edición {esperado.get('release_id')}")
            ok = False
        for g in d.get("grupos") or []:
            for p in g.get("posiciones") or []:
                grupos.setdefault(str(p).upper(), []).append(g)
    for pista in esperado["pistas"]:
        pos, nombre = pista["posicion"], f"{pista['posicion']} {pista['titulo']}"
        lista = grupos.pop(pos, [])
        if not lista:
            lineas.append(f"{nombre}: falta ✗")
            ok = False
            continue
        g = lista[0]
        if len(lista) > 1 or len(g.get("posiciones") or []) > 1:
            lineas.append(f"{nombre}: en un grupo con {'+'.join(g.get('posiciones') or [])} "
                          f"({len(lista)} vez/veces) ✗")
            ok = False
            continue
        try:
            di, df = float(g["inicio"]) - pista["inicio"], float(g["fin"]) - pista["fin"]
        except (KeyError, TypeError, ValueError):
            lineas.append(f"{nombre}: inicio o fin que no son números ✗")
            ok = False
            continue
        bien = abs(di) <= TOLERANCIA_S + 1e-9 and abs(df) <= TOLERANCIA_S + 1e-9
        ok = ok and bien
        lineas.append(f"{nombre}: inicio {_s(di)}, fin {_s(df)} {'✓' if bien else '✗'}"
                      + ("" if bien else f" (decisión {g['inicio']}–{g['fin']}, "
                                         f"esperado {pista['inicio']}–{pista['fin']})"))
    for pos, lista in grupos.items():
        lineas.append(f"{pos}: de más ({lista[0].get('inicio')}–{lista[0].get('fin')}) ✗")
        ok = False
    lineas.append(f"{'OK' if ok else 'MAL'}: {sum(l.endswith('✓') for l in lineas)} de "
                  f"{len(esperado['pistas'])} pistas a ≤ {TOLERANCIA_S:.0f} s")
    return lineas, ok


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    decision = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    esperado = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    lineas, ok = comparar(decision, esperado)
    print("\n".join(lineas))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
