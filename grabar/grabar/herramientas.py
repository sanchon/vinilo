"""Herramientas de línea de órdenes del agente que revisa una toma.

    python -m grabar.herramientas <orden> --encargo <carpeta> [argumentos]

La carpeta lleva un ``encargo.json`` (ver ``vinilo/grabar/README.md``) cuyo
``flac`` es una ruta del host; aquí se traduce a la del contenedor. Cada
orden escribe a stdout texto compacto para un LLM y sale con 0; un fallo es
una línea ``ERROR: …`` y salida 1. El agente solo lee: nada se escribe en la
biblioteca (solo ``shazam.json`` y su cerrojo ``shazam.lock`` en la carpeta
del encargo, y la caché).
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from grabar import cortador, discogs, musicbrainz
from grabar.caras import _pistas_en_vinilo
from grabar.cortador import BYTES_POR_S, nivel_db

ENTRE_SHAZAM_S = 10.0
CLIP_SHAZAM_S = 12
LIMITADO = "Shazam no disponible en esta revisión (RateLimited)"
MAX_VENTANAS = 600
SILENCIO_MIN_S = cortador.SILENCIO_MIN_S


def cache_dir() -> Path:
    return Path(os.environ.get("VINILO_GRABAR_CACHE", "/cache"))


def ruta_local(ruta: str) -> Path:
    """Ruta del host (``/srv/vinilos/…``) → ruta en el contenedor (``/vinilos/…``)."""
    raiz = os.environ.get("VINILO_GRABAR_RAIZ_HOST", "/srv/vinilos").rstrip("/")
    if ruta == raiz or ruta.startswith(raiz + "/"):
        return Path("/vinilos" + ruta[len(raiz):])
    return Path(ruta)


def _pcm(flac: Path, desde: float, hasta: float):
    """Proceso de ffmpeg que escribe PCM s16le 48 kHz estéreo de [desde, hasta)."""
    return subprocess.Popen(
        ["ffmpeg", "-v", "error", "-ss", f"{desde}", "-t", f"{hasta - desde}", "-i", str(flac),
         "-f", "s16le", "-ar", "48000", "-ac", "2", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def niveles(flac: Path, desde: float, hasta: float, ventana: float) -> list[tuple[float, float]]:
    """``[(segundo, dB)]`` por ventanas de *ventana* s entre *desde* y *hasta*."""
    if hasta <= desde or ventana <= 0:
        raise ValueError("rango o ventana no válidos")
    tam = int(BYTES_POR_S * ventana) // 4 * 4
    proc = _pcm(flac, desde, hasta)
    salida: list[tuple[float, float]] = []
    try:
        while True:
            bloque = proc.stdout.read(tam)
            if len(bloque) < tam // 2:          # el resto de media ventana no cuenta
                break
            salida.append((round(desde + len(salida) * ventana, 3), nivel_db(bloque)))
    finally:
        proc.stdout.close()
        error = proc.stderr.read().decode("utf-8", "replace").strip()
        proc.stderr.close()
        proc.wait()
    if not salida and (proc.returncode or error):
        raise OSError(f"ffmpeg no pudo leer el FLAC: {error.splitlines()[-1] if error else proc.returncode}")
    return salida


def silencios(flac: Path, umbral: float, desde: float, hasta: float,
              ventana: float = 0.5) -> list[tuple[float, float]]:
    """Tramos de al menos 1 s con el nivel por debajo de *umbral* dB, medidos
    con las mismas ventanas de 0,5 s que el cortador."""
    tramos, inicio, fin = [], None, desde
    for t, db in niveles(flac, desde, hasta, ventana):
        fin = t + ventana
        if db < umbral:
            if inicio is None:
                inicio = t
        elif inicio is not None:
            if t - inicio >= SILENCIO_MIN_S:
                tramos.append((inicio, t))
            inicio = None
    if inicio is not None and fin - inicio >= SILENCIO_MIN_S:
        tramos.append((inicio, fin))
    return tramos


def _offset(resultado: dict) -> float | None:
    try:
        return float((resultado.get("matches") or [{}])[0].get("offset"))
    except (TypeError, ValueError):
        return None


def _shazam_real(mp3: bytes) -> dict:
    import contextlib
    import gc
    import io
    from shazamio import Shazam
    resultado = asyncio.run(Shazam().recognize(mp3))
    # shazamio deja la sesión de aiohttp sin cerrar y avisa por stderr al recogerla.
    with contextlib.redirect_stderr(io.StringIO()):
        gc.collect()
    return resultado


def shazam(flac: Path, segundo: float, estado: Path, reconocer=_shazam_real,
           reloj=time.time, dormir=time.sleep) -> str:
    """Pregunta a Shazam por 12 s a partir de *segundo*. Deja ≥ 10 s entre
    consultas y, tras un ``RateLimited``, no vuelve a preguntar en la revisión."""
    estado.parent.mkdir(parents=True, exist_ok=True)
    # Cerrojo exclusivo durante todo el ciclo: dos consultas en paralelo no
    # pueden saltarse la espera de 10 s.
    with open(estado.with_suffix(".lock"), "w") as cerrojo:
        fcntl.flock(cerrojo, fcntl.LOCK_EX)
        return _shazam_bloqueado(flac, segundo, estado, reconocer, reloj, dormir)


def _shazam_bloqueado(flac, segundo, estado, reconocer, reloj, dormir) -> str:
    try:
        previo = json.loads(estado.read_text())
    except (OSError, ValueError):
        previo = {}
    if previo.get("limitado"):
        return LIMITADO
    falta = ENTRE_SHAZAM_S - (reloj() - previo.get("ultima", 0))
    if falta > 0:
        dormir(falta)

    def guardar(limitado: bool) -> None:
        estado.parent.mkdir(parents=True, exist_ok=True)
        estado.write_text(json.dumps({"ultima": reloj(), "limitado": limitado}))

    guardar(False)          # la consulta cuenta aunque falle
    mp3 = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{segundo}", "-t", f"{CLIP_SHAZAM_S}", "-i", str(flac),
         "-vn", "-ar", "44100", "-ac", "2", "-b:a", "128k", "-f", "mp3", "-"],
        capture_output=True, check=True).stdout
    try:
        resultado = reconocer(mp3)
    except Exception as e:  # red, Shazam caído o 429
        if "RateLimited" in type(e).__name__:
            guardar(True)
            return LIMITADO
        return f"Shazam falló ({type(e).__name__}: {e})"
    pista = resultado.get("track") or {}
    if not pista.get("title"):
        return "sin coincidencia"
    texto = f"{pista.get('subtitle', '')} — {pista['title']}"
    off = _offset(resultado)
    return texto + (f" (offset {off:.1f} s)" if off is not None else "")


def _mmss(s: float | None) -> str:
    if s is None:
        return "?"
    return f"{int(s) // 60}:{int(s) % 60:02d}"


def _token() -> str:
    token = os.environ.get("DISCOGS_TOKEN", "")
    if not token:
        raise RuntimeError("falta DISCOGS_TOKEN")
    return token


def _encargo(carpeta: str) -> tuple[dict, Path]:
    try:
        datos = json.loads((Path(carpeta) / "encargo.json").read_text())
        return datos, ruta_local(datos["flac"])
    except (OSError, ValueError, KeyError) as e:
        raise RuntimeError(f"encargo ilegible en {carpeta} ({type(e).__name__})") from e


def _ejecutar(a: argparse.Namespace) -> list[str]:
    encargo, flac = _encargo(a.encargo)
    if a.orden == "niveles":
        n = (a.hasta - a.desde) / a.ventana if a.ventana > 0 else 0
        if n > MAX_VENTANAS:
            raise RuntimeError(f"demasiadas ventanas ({int(n)}); "
                               "acota el tramo o usa una ventana mayor")
        return [f"{t:.1f} s: {db:.1f} dB" if db != float("-inf") else f"{t:.1f} s: -inf dB"
                for t, db in niveles(flac, a.desde, a.hasta, a.ventana)]
    if a.orden == "silencios":
        desde = a.desde if a.desde is not None else 0.0
        hasta = a.hasta if a.hasta is not None else float(encargo.get("duracion") or 0)
        if hasta <= desde:
            raise RuntimeError("falta --hasta (el encargo no trae la duración)")
        tramos = silencios(flac, a.umbral, desde, hasta)
        return [f"{i:.1f}–{f:.1f} ({f - i:.1f} s)" for i, f in tramos] or ["ningún silencio"]
    if a.orden == "coleccion":
        return [f"{d['id']} | {d['artista']} — {d['titulo']} ({d['ano'] or '?'})"
                for d in discogs.coleccion(_token(), cache_dir())] or ["colección vacía"]
    if a.orden == "discogs":
        ed = discogs.edicion(a.release_id, _token(), cache_dir())
        return [f"{ed['id']} | {ed['artista']} — {ed['titulo']} ({ed['ano'] or '?'})"] + \
               ([f"{p['posicion']} {p['titulo']} {_mmss(p['duracion'])}" for p in ed["pistas"]]
                or ["sin lista de pistas con posición: pon tú «pistas» en la decisión (regla 14)"])
    if a.orden == "musicbrainz":
        salida = []
        for r in musicbrainz.ediciones(a.rgid):
            pistas = _pistas_en_vinilo(r)
            if not pistas:
                continue
            salida.append(f"{r.get('id')} | {r.get('title', '')} "
                          f"({r.get('country') or '?'} {r.get('date') or '?'}) | {len(pistas)} pistas")
            salida += [f"  {p['posicion']} {p['titulo']} {_mmss(p['duracion'])}" for p in pistas]
        return salida or ["sin ediciones en vinilo"]
    if a.orden == "shazam":
        return [shazam(flac, a.segundo, Path(a.encargo) / "shazam.json")]
    raise RuntimeError(f"orden desconocida: {a.orden}")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="grabar.herramientas")
    sub = p.add_subparsers(dest="orden", required=True)

    def orden(nombre: str):
        s = sub.add_parser(nombre)
        s.add_argument("--encargo", required=True, help="carpeta con encargo.json")
        return s

    s = orden("niveles")
    s.add_argument("desde", type=float)
    s.add_argument("hasta", type=float)
    s.add_argument("--ventana", type=float, default=0.5)
    s = orden("silencios")
    s.add_argument("umbral", type=float)
    s.add_argument("--desde", type=float)
    s.add_argument("--hasta", type=float)
    orden("coleccion")
    orden("discogs").add_argument("release_id", type=int)
    orden("musicbrainz").add_argument("rgid")
    orden("shazam").add_argument("segundo", type=float)
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        lineas = _ejecutar(args)
    except Exception as e:
        print("ERROR: " + " ".join(f"{e}".split()) if str(e) else f"ERROR: {type(e).__name__}")
        return 1
    print("\n".join(lineas))
    return 0


if __name__ == "__main__":
    sys.exit(main())
