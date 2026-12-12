"""Encargo al revisor y validación de su decisión (diseño 2026-12-08, vinilo-revisor).

El agente (pi) solo propone: escribe un ``decision.json`` y este módulo lo
comprueba **antes** de guardar nada. Es la red contra un agente que alucina:
ante cualquier duda se rechaza la decisión entera (el grabador cae entonces
a la propuesta del algoritmo) con un motivo en castellano que nombra la
posición o el segundo afectado.

Reglas de ``validar``:
- en el tramo de cada disco suena (según el reconocedor) alguna canción de su edición;
- cada disco tiene edición de MusicBrainz y el release_id que manda es el del
  álbum ya guardado (si existe) o uno de las ediciones de su rgid; sin
  edición en vinilo en MusicBrainz (``rgid`` nulo) vale un disco de la
  colección de Hugo, con la lista de pistas de Discogs (``discogs_edicion``)
  y sin etiquetas de MusicBrainz;
- el disco tiene respaldo: se oyó en la toma, ya está guardado o es de la
  colección de Discogs de Hugo;
- su tramo cae dentro de la toma y los tramos de distintos discos no se solapan;
- los grupos caen en su tramo, en orden y sin solaparse, y ninguno dura menos
  de ``GRUPO_MIN_S``;
- las posiciones existen en la edición, no se repiten y son consecutivas;
- solo se corta en silencio: cada corte interior cae en un silencio de la toma
  o tiene un nivel ≤ ``SILENCIO_DB`` a ≤ ``CORTE_TOL_S``.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Callable

from . import cortes
from .caras import Cara, _letra, _pistas_en_vinilo, clave

GRUPO_MIN_S = 30.0      # ningún grupo dura menos
CORTE_TOL_S = 1.0       # un corte vale a ≤1 s de un silencio
SILENCIO_DB = -42.0     # nivel mínimo (ventana de 0,1 s) por debajo del cual se puede cortar
BORDE_S = 2.0           # los bordes de la toma no son cortes interiores
CONFIANZAS = ("alta", "media", "sin_corte")


def _mmss(s: float) -> str:
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


def encargo(toma: dict, meta: dict, lineas: list[dict], segmentos: list[dict],
            albumes: dict, raiz_host: str) -> dict:
    """El `encargo.json` del revisor: la toma, lo que oyó el reconocedor, la
    propuesta del algoritmo y los álbumes ya guardados. Rutas del host."""
    raiz = os.environ.get("VINILO_GRABAR_RAIZ", "/vinilos").rstrip("/")
    flac = str(toma["flac"])
    if flac == raiz or flac.startswith(raiz + "/"):
        flac = raiz_host.rstrip("/") + flac[len(raiz):]
    propuesta = []
    for seg in segmentos:
        canciones = seg["cara"].canciones
        propuesta.append({
            "rgid": seg["rgid"], "release_id": seg["cara"].release_id,
            "inicio": round(seg["w0"], 3), "fin": round(seg["w1"], 3),
            "grupos": [{"posiciones": [canciones[i]["posicion"] for i in gr.indices],
                        "inicio": round(gr.inicio, 3), "fin": round(gr.fin, 3),
                        "confianza": gr.confianza, "guardar": gr.guardar, "motivo": gr.motivo}
                       for gr in seg["grupos"]]})
    return {
        "version": 1, "toma": toma["nombre"], "flac": flac,
        "inicio": meta["inicio"], "duracion": meta["duracion"],
        "silencios": [list(s) for s in meta["silencios"]], "motivo": meta["motivo"],
        "reconocidas": [{"t": round(l["_t"], 2), "offset": l.get("offset"),
                         "cancion": l.get("cancion"), "artista": l.get("artista"),
                         "musicbrainz": l.get("musicbrainz"), "album": l.get("album")}
                        for l in lineas],
        "propuesta": propuesta, "albumes": albumes,
    }


def escribir(carpeta: Path, nombre: str, datos: dict | str) -> None:
    """Escribe `carpeta/nombre` de golpe: temporal en la misma carpeta y
    `os.replace`, así un lector nunca ve el fichero a medias."""
    carpeta = Path(carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    texto = datos if isinstance(datos, str) else json.dumps(datos, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(dir=carpeta, prefix=f".{nombre}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(texto)
        os.replace(tmp, carpeta / nombre)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def leer_decision(carpeta: Path) -> dict | None:
    """El `decision.json` de la carpeta; None si no existe o no es un JSON
    (objeto) válido."""
    try:
        datos = json.loads((Path(carpeta) / "decision.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return datos if isinstance(datos, dict) else None


def _num(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or x != x:
        return None
    return float(x)


def validar(decision: dict, segmentos: list[dict], eds: dict, silencios: list, duracion: float,
            nivel_min: Callable[[float], float], albumes: dict, coleccion: set,
            oidos: set, discogs_edicion: Callable[[int], dict] | None = None,
            album_discogs: Callable[[dict], dict | None] | None = None,
            lineas: list[dict] | None = None) -> tuple[list[dict] | None, str]:
    """Comprueba la decisión del revisor. Devuelve los segmentos en el formato
    de `Grabador._proponer` (con `notas`) o `(None, motivo)`.

    `discogs_edicion(id)` da la edición de Discogs (la de ``discogs.edicion``) o
    lanza OSError/ValueError si no se consultó; `album_discogs(edicion)` da el
    estado del álbum ya guardado en la carpeta de esa edición (con su
    ``discogs_release``) o None."""
    try:
        return _validar(decision, segmentos, eds, silencios, duracion, nivel_min, albumes,
                        coleccion, oidos, discogs_edicion, album_discogs, lineas or [])
    except Exception as e:  # noqa: BLE001 - la red de seguridad nunca debe romper al grabador
        return None, f"decisión mal formada: {type(e).__name__}: {e}"


def _validar(decision, segmentos, eds, silencios, duracion, nivel_min, albumes, coleccion, oidos,
             discogs_edicion=None, album_discogs=None, lineas=()):
    discos = decision.get("discos") if isinstance(decision, dict) else None
    if not isinstance(discos, list):
        return None, "la decisión no trae la lista de discos"
    if not discos:
        if segmentos:
            return None, "pi no reconoce el disco pero el algoritmo sí: me quedo con la propuesta"
        return [], "ok"     # «no reconozco ningún disco»: decisión válida, la toma va a «Vinilo desconocido»
    resultado: list[dict] = []
    ediciones: dict[str, str] = {}
    for n, d in enumerate(discos, 1):
        if not isinstance(d, dict):
            return None, f"disco {n}: formato incorrecto"
        seg, motivo = _disco(n, d, segmentos, eds, silencios, duracion, nivel_min, albumes,
                             coleccion, oidos, discogs_edicion, album_discogs, lineas)
        if seg is None:
            return None, motivo
        if seg["rgid"] is not None:
            previa = ediciones.setdefault(seg["rgid"], seg["cara"].release_id)
            if previa != seg["cara"].release_id:
                return None, (f"disco {n} ({seg['rgid']}): dos ediciones distintas del mismo disco "
                              f"({previa} y {seg['cara'].release_id})")
        resultado.append(seg)
    resultado.sort(key=lambda s: s["w0"])
    for a, b in zip(resultado, resultado[1:]):
        if b["w0"] < a["w1"]:
            return None, (f"los tramos de dos discos se solapan: hasta {_mmss(a['w1'])} "
                          f"(segundo {a['w1']:.0f}) y desde {_mmss(b['w0'])} (segundo {b['w0']:.0f})")
    return resultado, "ok"


def _pistas_discogs(ed: dict, de_pi=None) -> list[dict] | str:
    """Las pistas de una edición de Discogs en el formato de las de MusicBrainz
    (con su ``letra`` de cara), o el motivo por el que no sirven.

    Si la edición no trae pistas con posición (solo encabezados, como muchas
    de clásica), valen las que dio pi en la decisión (``de_pi``: posición y
    título); si las trae, mandan las de Discogs y las de pi no se miran."""
    origen = [p for p in ed.get("pistas") or [] if p.get("posicion")]
    if not origen and de_pi is not None:
        if not isinstance(de_pi, list) or not all(isinstance(p, dict) for p in de_pi):
            return "las pistas de pi tienen que ser una lista de {posicion, titulo}"
        for p in de_pi:
            if not isinstance(p.get("titulo"), str) or not p["titulo"].strip():
                return f"la pista «{p.get('posicion')}» de pi va sin título"
        origen = [{"posicion": p.get("posicion"), "titulo": p["titulo"].strip()} for p in de_pi]
    pistas = []
    for p in origen:
        pos = str(p.get("posicion") or "").strip().upper()
        letra = _letra(pos)
        if letra is None or len(letra) != 1:
            return f"la posición «{pos}» de la edición de Discogs {ed.get('id')} no es de una cara (A1, B2…)"
        pistas.append({"posicion": pos, "letra": letra, "titulo": p.get("titulo", ""),
                       "duracion": p.get("duracion") or None, "numero": len(pistas) + 1,
                       "disco": (ord(letra) - ord("A")) // 2 + 1, "recording_id": None,
                       "track_id": None, "artista": ed.get("artista", "")})
    if not pistas:
        return (f"la edición de Discogs {ed.get('id')} no trae pistas (y la decisión no da "
                f"«pistas» con posición y título)")
    if len({p["posicion"] for p in pistas}) != len(pistas):
        return f"la edición de Discogs {ed.get('id')} repite posiciones"
    discos = max(p["disco"] for p in pistas)
    for p in pistas:
        p["discos"], p["total"] = discos, len(pistas)
    return pistas


def linea_disco(rgid: str, lineas, release: dict) -> dict:
    """La línea del reconocedor que da nombre, año y portada al álbum de un
    disco que no está en la propuesta: la última oída con ese rgid (la misma
    que usó el algoritmo al guardarlo antes, así no sale otra carpeta). Sin
    ninguna, el título y el año de la edición."""
    oidas = [l for l in lineas or () if isinstance(l, dict) and l.get("musicbrainz") == rgid]
    if oidas:
        return dict(oidas[-1])
    return {"album": release.get("title", ""), "ano": (release.get("date") or "")[:4]}


def _señas(titulo: str) -> set[str]:
    """Lo que identifica un título: números de dos o más cifras y palabras de
    cinco o más letras, normalizados («Kv 550» → «550», «Haffner» → «haffner»)."""
    return {w for w in clave(titulo).split()
            if (w.isdigit() and len(w) >= 2) or (w.isalpha() and len(w) >= 5)}


def _t_linea(l) -> float | None:
    return _num(l.get("_t", l.get("t"))) if isinstance(l, dict) else None


def _disco(n, d, segmentos, eds, silencios, duracion, nivel_min, albumes, coleccion, oidos,
           discogs_edicion=None, album_discogs=None, lineas=()):
    rgid = d.get("rgid")
    dr = d.get("discogs_release")
    en_coleccion = isinstance(dr, int) and not isinstance(dr, bool) and dr in coleccion
    discogs = None
    if not rgid:
        # Sin edición en vinilo en MusicBrainz: la lista de pistas de Discogs.
        if not isinstance(dr, int) or isinstance(dr, bool):
            return None, f"disco {n}: sin rgid hace falta discogs_release"
        if not en_coleccion:
            return None, f"disco {n} (Discogs {dr}): disco sin respaldo (no es de la colección)"
        try:
            if discogs_edicion is None:
                raise ValueError("sin consulta")
            discogs = discogs_edicion(dr)
            if not isinstance(discogs, dict):
                raise ValueError("edición mal formada")
        except (OSError, ValueError, KeyError):
            return None, f"disco {n}: edición de Discogs {dr} no consultada"
        de_pi = not any(p.get("posicion") for p in discogs.get("pistas") or [])
        pistas = _pistas_discogs(discogs, d.get("pistas"))
        if isinstance(pistas, str):
            return None, f"disco {n} (Discogs {dr}): {pistas}"
        previo = album_discogs(discogs) if album_discogs else None
        if previo and previo.get("discogs_release") != dr:
            return None, (f"disco {n} (Discogs {dr}): el álbum ya está guardado con otra edición "
                          f"de Discogs")
        rgid, release_id, release = None, None, discogs
        et_disco = f"Discogs {dr}"
    else:
        if not isinstance(rgid, str):
            return None, f"disco {n}: rgid incorrecto"
        if rgid not in albumes and rgid not in oidos and not en_coleccion:
            return None, f"disco {n} ({rgid}): disco sin respaldo (no se oyó en la toma, no está guardado ni es de la colección)"

        # La edición que manda.
        guardado = (albumes.get(rgid) or {}).get("release_id")
        pedido = d.get("release_id")
        if guardado and pedido and pedido != guardado:
            return None, (f"disco {n} ({rgid}): release_id {pedido} distinto del del álbum ya "
                          f"guardado ({guardado})")
        release_id = guardado or pedido
        release = next((r for r in eds.get(rgid) or [] if r.get("id") == release_id), None) \
            if release_id else None
        if release is None:
            return None, f"disco {n} ({rgid}): la edición {release_id} no es una de las de ese disco"
        pistas = _pistas_en_vinilo(release)
        if not pistas:
            return None, f"disco {n} ({rgid}): la edición {release_id} no tiene pistas en vinilo"
        et_disco = rgid
    indice = {p["posicion"]: i for i, p in enumerate(pistas)}
    ref_ed = release_id or f"Discogs {dr}"

    # Su tramo dentro de la toma.
    w0, w1 = _num(d.get("inicio")), _num(d.get("fin"))
    if w0 is None or w1 is None or not 0 <= w0 < w1 <= duracion + 1e-6:
        return None, (f"disco {n} ({et_disco}): el tramo {d.get('inicio')}–{d.get('fin')} s no cabe "
                      f"en la toma (0–{duracion:.0f} s)")

    # Lo oído tiene que cuadrar con la edición que manda: si no, pi podría
    # poner los títulos de un disco de la colección sobre otro audio.
    # Con los títulos de pi no basta con que coincidan (pi los escribe): lo
    # oído tiene que compartir alguna palabra o número con el título que da
    # Discogs a la edición («KV 550» en «Sinfonie Nr. 40, g-Moll KV 550, Andante»).
    if discogs is not None and de_pi:
        señas = _señas(discogs.get("titulo", ""))
        cuadra = lambda c: bool(señas & _señas(c))
    else:
        claves = {clave(p["titulo"]) for p in pistas}
        cuadra = lambda c: clave(c) in claves
    if not any(_t_linea(l) is not None and w0 <= _t_linea(l) <= w1
               and cuadra(str(l.get("cancion") or "")) for l in lineas):
        return None, f"{et_disco}: ninguna canción oída en su tramo está en esa edición"

    grupos_dec = d.get("grupos")
    if not isinstance(grupos_dec, list) or not grupos_dec:
        return None, f"disco {n} ({et_disco}): sin grupos"
    vistas: set[str] = set()
    ultima: dict[str, int] = {}      # letra de cara → índice de la última pista usada
    grupos, notas = [], {}
    previo_fin = w0
    for g in grupos_dec:
        if not isinstance(g, dict) or not isinstance(g.get("posiciones"), list) or not g["posiciones"]:
            return None, f"disco {n} ({et_disco}): un grupo sin posiciones"
        pos = [str(p).upper() for p in g["posiciones"]]
        ini, fin = _num(g.get("inicio")), _num(g.get("fin"))
        et = "+".join(pos)
        if ini is None or fin is None:
            return None, f"{et}: inicio o fin que no son números"
        for p in pos:
            if p not in indice:
                return None, f"{p}: posición que no existe en la edición {ref_ed}"
            if p in vistas:
                return None, f"{p}: posición repetida en la decisión"
            vistas.add(p)
        idx = [indice[p] for p in pos]
        if idx != list(range(idx[0], idx[0] + len(idx))):
            return None, f"{et}: las posiciones de un grupo tienen que ser consecutivas y en orden"
        for i in idx:
            letra = pistas[i]["letra"]
            if i <= ultima.get(letra, -1):
                return None, (f"{et}: posiciones fuera de orden ({pistas[i]['posicion']} va después "
                              f"de {pistas[ultima[letra]]['posicion']} en la cara {letra})")
            ultima[letra] = i
        if ini < w0 - 1e-6 or fin > w1 + 1e-6:
            return None, f"{et}: el grupo ({ini:.0f}–{fin:.0f} s) cae fuera del tramo del disco ({w0:.0f}–{w1:.0f} s)"
        if fin <= ini:
            return None, f"{et}: el grupo acaba ({fin:.0f} s) antes de empezar ({ini:.0f} s)"
        if ini < previo_fin - 1e-6:
            return None, f"{et}: el grupo empieza en el segundo {ini:.0f}, antes de acabar el anterior ({previo_fin:.0f} s): desorden o solape"
        if fin - ini < GRUPO_MIN_S:
            return None, f"{et}: el grupo dura {fin - ini:.0f} s (menos de {GRUPO_MIN_S:.0f} s)"
        refs = [pistas[i].get("duracion") for i in idx]
        if all(refs):
            ref = sum(refs)
            if fin - ini > 1.3 * ref + 15:
                return None, f"{et}: {_mmss(fin - ini)} es demasiado para {_mmss(ref)} de referencia"
        for t in (ini, fin):
            if t <= BORDE_S or t >= duracion - BORDE_S:
                continue
            if not _corte_valido(t, silencios, nivel_min):
                return None, (f"{et}: corte en el segundo {t:.0f} en plena música (ni silencio de "
                              f"la toma ni nivel ≤ {SILENCIO_DB:.0f} dB)")
        conf = g.get("confianza") if g.get("confianza") in CONFIANZAS else "media"
        grupos.append(cortes.Grupo(indices=idx, inicio=ini, fin=fin, confianza=conf,
                                   guardar=True, motivo="ok"))
        nota = g.get("nota")
        if isinstance(nota, str) and nota.strip():
            notas[pos[0]] = nota.strip()
        previo_fin = fin
    descartes = []
    for desc in d.get("descartes") or []:
        if not isinstance(desc, dict) or not isinstance(desc.get("posiciones") or [], list):
            return None, f"disco {n} ({et_disco}): en los descartes, posiciones debe ser una lista"
        idx = []
        for p in desc.get("posiciones") or []:
            p = str(p).upper()
            if p not in indice:
                return None, f"{p}: descarte de una posición que no existe en la edición {ref_ed}"
            if p in vistas:
                return None, f"{p}: posición a la vez guardada y descartada"
            idx.append(indice[p])
        if idx:
            nota = desc.get("nota")
            descartes.append({"indices": idx,
                              "nota": nota.strip() if isinstance(nota, str) else ""})

    if discogs is not None:
        linea = {"album": discogs.get("titulo", ""), "ano": str(discogs.get("ano") or "")}
        previa = None
    else:
        previa = next((s for s in segmentos if s["rgid"] == rgid), None)
        linea = dict(previa["linea"]) if previa else linea_disco(rgid, lineas, release)
    cara = Cara(letras=sorted({p["letra"] for p in pistas}), completa=True,
                release_id=release_id, canciones=pistas)
    return {"rgid": rgid, "cara": cara, "release": release, "linea": linea, "anclas": [],
            "oidos": [], "primer_t": w0, "ultimo_t": w1,
            "eds": eds[rgid] if rgid else [], "oidas": previa["oidas"] if previa else [],
            "discogs_release": dr if discogs is not None else None,
            "w0": w0, "w1": w1, "grupos": grupos, "notas": notas, "descartes": descartes}, "ok"


def _corte_valido(t: float, silencios: list, nivel_min: Callable[[float], float]) -> bool:
    if any(a <= t <= b for a, b in silencios):
        return True
    return nivel_min(t) <= SILENCIO_DB
