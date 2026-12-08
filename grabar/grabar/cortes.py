"""Dónde se corta cada canción de una toma (diseño 2026-11-29, §4 y §5).

Entradas: las pistas de las caras tocadas (``Cara.canciones``, con su
duración en MusicBrainz), las anclas (segundo de la toma en que empezó una
pista según Shazam: ``captura − offset − inicio de la toma``) y los silencios
de la toma (``Cortador.silencios``).

1. Desfase entre streams: mediana de (fin del silencio más cercano − ancla),
   en las anclas con un silencio que acabe a ±5 s; 0 si no hay ninguna.
2. Inicio previsto de cada pista: la mediana de sus anclas; sin ancla, desde
   la vecina sumando o restando duraciones, primero desde una vecina de la
   misma cara (el silencio de la vuelta no está en MusicBrainz: *The
   Immaculate Collection*, 2026-12-08, con B1–B3 sin reconocer).
3. Solo se corta en silencio (Hugo): cada frontera busca un silencio a ±8 s
   del inicio previsto de la pista siguiente y corta en su centro. Sin
   silencio no se corta: las dos pistas van en el mismo grupo. En un silencio
   de más de 4 s (vuelta del disco) cada lado se queda con 2 s y el resto se
   descarta. Los silencios separados por ≤2 s de ruido (los chasquidos y el
   golpe de la aguja al dar la vuelta) cuentan como uno solo.
4. Bordes: el primer grupo empieza al final del silencio previo (o en 0); el
   último acaba al empezar el silencio final (o al final de la toma).
   El corte siempre cae entre el principio del último trozo que Shazam oyó
   de una pista y el final del primero de la siguiente; si no hay silencio a ±8 s del inicio previsto
   (offset de Shazam equivocado), vale el silencio más largo entre ambos
   (confianza media). Cada corte va después del anterior: un silencio ya
   usado no vale para la frontera siguiente.
5. Cada grupo se compara con la suma de sus duraciones: más corto de
   max(5 s, 3 %) es una canción a medias y no se guarda, salvo que Shazam
   la oyera del principio al final (un trozo en sus primeros 30 s y otro en
   sus últimos 30 s; 15 % de la canción si es más corta): entonces lo que falta es una entrada o un final por
   debajo del umbral de silencio (*Rescue Me*, 2026-12-08).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from statistics import median

Ancla = tuple  # (índice en canciones, segundo de la toma)

DESFASE_MAX_S = 5.0
FRONTERA_S = 8.0
ALTA_S = 3.0
BORDE_LIMPIO_S = 3.0
MARGEN_S = 2.0          # en un silencio largo (vuelta del disco), cada lado se queda con 2 s
TROZO_S = 12.0          # lo que dura cada trozo que el reconocedor manda a Shazam (VINILO_CLIP_SEG)
OIDO_TOL_S = 1.0        # margen del desfase entre streams al comparar con lo oído
JUNTAR_S = 2.0          # silencios separados por ≤2 s de ruido (chasquidos, la aguja al bajar) son uno
ENTERA_S = 30.0         # oída en sus primeros y en sus últimos 30 s (15 % si es corta): sonó entera


@dataclass
class Grupo:
    indices: list[int]
    inicio: float
    fin: float
    confianza: str          # "alta" | "media" | "sin_corte"
    guardar: bool
    motivo: str             # "ok" | "a_medias" | "larga" | "fuera"


def _cara(posicion: str) -> str:
    m = re.match(r"[A-Za-z]+", posicion or "")
    return m.group(0).upper() if m else ""


def _distancia(x: float, tramo: tuple[float, float]) -> float:
    a, b = tramo
    return 0.0 if a <= x <= b else min(abs(x - a), abs(x - b))


def _juntar(silencios) -> list[tuple[float, float]]:
    juntos: list[tuple[float, float]] = []
    for a, b in sorted(silencios):
        if juntos and a - juntos[-1][1] <= JUNTAR_S:
            juntos[-1] = (juntos[-1][0], max(juntos[-1][1], b))
        else:
            juntos.append((a, b))
    return juntos


def _desfase(anclas: list[Ancla], silencios) -> float:
    medidas = []
    for _, t in anclas:
        cerca = [b - t for _, b in silencios if abs(b - t) <= DESFASE_MAX_S]
        if cerca:
            medidas.append(min(cerca, key=abs))
    return median(medidas) if medidas else 0.0


def _inicios(n: int, duraciones: list[float], anclas: list[Ancla],
             caras: list[str]) -> list[float]:
    por_pista: dict[int, list[float]] = {}
    for i, t in anclas:
        por_pista.setdefault(i, []).append(t)
    inicio: list[float | None] = [median(por_pista[i]) if i in por_pista else None
                                  for i in range(n)]
    for misma_cara in (True, False):
        for i in range(1, n):
            if inicio[i] is None and inicio[i - 1] is not None and \
                    (not misma_cara or caras[i] == caras[i - 1]):
                inicio[i] = inicio[i - 1] + duraciones[i - 1]
        for i in range(n - 2, -1, -1):
            if inicio[i] is None and inicio[i + 1] is not None and \
                    (not misma_cara or caras[i] == caras[i + 1]):
                inicio[i] = inicio[i + 1] - duraciones[i]
    return inicio  # type: ignore[return-value]


def _tolerancia(ref: float) -> float:
    return max(5.0, 0.03 * ref)


def _entera(indices: list[int], inicio: list[float], dur: list[float], oidos: list[Ancla]) -> bool:
    """Shazam oyó el grupo al principio de su primera pista y al final de la
    última (un trozo dura TROZO_S)."""
    primera, ultima = indices[0], indices[-1]
    margen = min(ENTERA_S, 0.15 * dur[primera]), min(ENTERA_S, 0.15 * dur[ultima])
    al_principio = [t - inicio[primera] for k, t in oidos if k == primera]
    al_final = [t + TROZO_S - inicio[ultima] for k, t in oidos if k == ultima]
    return bool(al_principio and al_final) and min(al_principio) <= margen[0] \
        and max(al_final) >= dur[ultima] - margen[1]


def cortar(canciones: list[dict], anclas: list[Ancla], silencios: list[tuple[float, float]],
           duracion: float, oidos: list[Ancla] | None = None) -> list[Grupo]:
    """*oidos*: (índice, segundo de la toma) de cada trozo que Shazam reconoció
    (el principio del trozo, que está seguro dentro de esa pista)."""
    if not anclas or not canciones:
        return []
    silencios = _juntar(silencios)
    n = len(canciones)
    dur = [float(c.get("duracion") or 0.0) for c in canciones]
    d = _desfase(anclas, silencios)
    anclas = [(i, t + d) for i, t in anclas]
    oidos = [(i, t + d) for i, t in oidos] if oidos else []
    inicio = _inicios(n, dur, anclas, [_cara(c.get("posicion", "")) for c in canciones])
    anclados = sorted({i for i, _ in anclas})

    # Pistas que no caen en la toma (no sonaron): fuera, cada una sola. La
    # toma va del fin de su silencio inicial (los 2 s previos) al principio
    # del final (la cola del plato parado).
    ini_toma = next((b for a, b in silencios if a <= 0.01), 0.0)
    fin_toma = next((a for a, b in silencios if abs(b - duracion) < 0.01), duracion)
    dentro = [i for i in range(n)
              if inicio[i] < fin_toma - 1 and inicio[i] + dur[i] > ini_toma + 1]

    # Fronteras: corte en el centro del silencio más cercano, a ±8 s.
    corte: dict[int, tuple[float, float, str]] = {}   # i → (fin de i, inicio de i+1, confianza)
    previo = float("-inf")          # inicio del grupo que dejó el último corte
    for i, j in zip(dentro, dentro[1:]):
        if j != i + 1:
            continue
        # El corte está entre el principio del último trozo oído de i y el
        # final del primero oído de j (el principio puede caer antes de que
        # empiece j: offset negativo).
        lo = max((t for k, t in oidos if k <= i), default=None)
        hi = min((t + TROZO_S for k, t in oidos if k >= j), default=None)

        def entre(s, lo=lo, hi=hi, previo=previo) -> bool:
            return s[0] >= previo and \
                (lo is None or s[0] >= lo - OIDO_TOL_S) and (hi is None or s[1] <= hi + OIDO_TOL_S)

        cand = [(s, _distancia(inicio[j], s)) for s in silencios if entre(s)]
        cand = [(s, x) for s, x in cand if x <= FRONTERA_S]
        if not cand and lo is not None and hi is not None:
            # Inicio previsto sin silencio cerca (Shazam se equivocó de
            # offset): el silencio más largo entre lo oído de una y de otra.
            entre_ambas = [s for s in silencios if entre(s)]
            if entre_ambas:
                cand = [(max(entre_ambas, key=lambda s: s[1] - s[0]), FRONTERA_S)]
        if cand:
            (a, b), x = min(cand, key=lambda c: c[1])
            margen = min((b - a) / 2, MARGEN_S)
            corte[i] = (a + margen, b - margen, "alta" if x <= ALTA_S else "media")
            previo = b - margen

    # Bordes de la toma.
    previos = [(a, b) for a, b in silencios if dentro and abs(b - inicio[dentro[0]]) <= FRONTERA_S]
    borde_ini = min(previos, key=lambda s: abs(s[1] - inicio[dentro[0]])) if previos else None
    final = next(((a, b) for a, b in silencios if abs(b - duracion) < 0.01), None)

    grupos: list[Grupo] = []
    actual: list[int] = []
    for k, i in enumerate(dentro):
        actual.append(i)
        if k == len(dentro) - 1 or i in corte:
            grupos.append(Grupo(actual, 0.0, 0.0, "", False, ""))
            actual = []

    for g in grupos:
        primera, ultima = g.indices[0], g.indices[-1]
        if primera == dentro[0]:
            g.inicio = borde_ini[1] if borde_ini else 0.0
            c_ini = "alta"
        else:
            _, g.inicio, c_ini = corte[primera - 1]
        if ultima == dentro[-1]:
            g.fin = final[0] if final else duracion
            c_fin = "alta"
        else:
            g.fin, _, c_fin = corte[ultima]
        g.confianza = "sin_corte" if len(g.indices) > 1 else \
            ("media" if "media" in (c_ini, c_fin) else "alta")

        # Una pista sin ancla en un extremo vale solo con un borde limpio.
        limpio = True
        if anclados and ultima < anclados[0]:
            primera_de_cara = primera == 0 or \
                _cara(canciones[primera]["posicion"]) != _cara(canciones[primera - 1]["posicion"])
            al_empezar = borde_ini is None or borde_ini[0] <= 0.01   # el principio de la toma
            limpio = (primera != dentro[0]) or (al_empezar and primera_de_cara) or \
                (borde_ini is not None and borde_ini[1] - borde_ini[0] >= BORDE_LIMPIO_S)
        elif anclados and primera > anclados[-1]:
            limpio = final is not None or (ultima != dentro[-1])
        ref = sum(dur[i] for i in g.indices)
        largo = g.fin - g.inicio
        if not limpio:
            g.motivo, g.guardar = "fuera", False
        elif largo < ref - _tolerancia(ref) and not _entera(g.indices, inicio, dur, oidos):
            g.motivo, g.guardar = "a_medias", False
        elif largo > ref + _tolerancia(ref):
            g.motivo, g.guardar = "larga", True
        else:
            g.motivo, g.guardar = "ok", True

    for i in range(n):
        if i not in dentro:
            grupos.append(Grupo([i], inicio[i], inicio[i] + dur[i], "alta", False, "fuera"))
    grupos.sort(key=lambda g: g.indices[0])
    return grupos
