"""Grabador de caras de vinilo (contenedor ``vinilo-grabar``, issue #7).

Escucha ``/vinilo.flac`` de Icecast como un oyente más mientras el capturador
emite, corta las caras por nivel (``cortador.py``), apunta lo que
``vinilo-reconocer`` publica en ``vinilo-tema.json`` y, al cerrar cada cara,
decide con MusicBrainz qué cara es y si está completa. Las completas van en
FLAC a ``/vinilos/<Artista>/<Álbum (año)>/Cara A.flac`` (biblioteca «Vinilos»
de Jellyfin); se conserva la primera grabación completa de cada cara.

Al cerrar una cara se desconecta de Icecast (el capturador cuenta oyentes
para volver al reposo) y no vuelve hasta que el plato suene de nuevo. Si se
cae, el directo sigue igual: solo es un oyente.

Entorno:
  VINILO_GRABAR_JELLYFIN_URL / VINILO_GRABAR_JELLYFIN_KEY   aviso a Jellyfin
  VINILO_GRABAR_STREAM   (http://icecast:8000/vinilo.flac)
  VINILO_GRABAR_RAIZ     (/vinilos)       VINILO_GRABAR_ESTADO (/estado)
  VINILO_GRABAR_CONTROL  (/control)       VINILO_GRABAR_DATOS  (/datos)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from grabar import biblioteca as bib
from grabar.caras import identificar
from grabar.cortador import BYTES_POR_S, Cortador

MIN_SIN_POSICIONES_S = 600      # sin posiciones, una cara de ≥10 min se da por completa
REGRABAR_CADUCA_H = 24
INACTIVO_S = 240                # conectado sin cara: se suelta el stream
CONSULTA_TEMA_S = 2
ESPERA_S = 2
BLOQUE = BYTES_POR_S // 8       # 0,125 s
MARGEN_TEMA_S = 5               # un tema publicado antes de la cara no cuenta
USER_AGENT = "vinilo-grabar/1.0 ( homelab )"


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


class Codificador:
    """ffmpeg que recibe PCM por stdin y escribe un FLAC."""

    def __init__(self, ruta: Path) -> None:
        self.ruta = ruta
        self.proc = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "s16le", "-ar", "48000", "-ac", "2",
             "-i", "-", "-c:a", "flac", str(ruta)], stdin=subprocess.PIPE)

    def escribir(self, datos: bytes) -> None:
        self.proc.stdin.write(datos)

    def cerrar(self) -> None:
        self.proc.stdin.close()
        if self.proc.wait() != 0:
            raise OSError(f"ffmpeg salió con {self.proc.returncode} codificando {self.ruta.name}")

    def descartar(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        self.proc.wait()
        self.ruta.unlink(missing_ok=True)


class LectorIcecast:
    def __init__(self, url: str) -> None:
        self.proc = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-i", url, "-f", "s16le", "-ar", "48000",
             "-ac", "2", "-"], stdout=subprocess.PIPE)

    def leer(self, n: int) -> bytes:
        return self.proc.stdout.read(n) or b""

    def parar(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        self.proc.stdout.close()


@dataclass
class Deps:
    estado: Callable[[], dict]              # vinilo.json
    tema: Callable[[], dict]                # vinilo-tema.json
    lector: Callable[[], object]            # .leer(n) -> bytes, .parar()
    ediciones: Callable[[str], list]        # musicbrainz.ediciones
    portada: Callable[[str], bytes | None]
    avisar: Callable[[Path], bool]
    ahora: Callable[[], datetime] = lambda: datetime.now().astimezone()
    dormir: Callable[[float], None] = time.sleep
    log: Callable[[str], None] = log
    codificador: Callable[[Path], object] = Codificador


def _fecha(texto: str | None) -> datetime | None:
    try:
        return datetime.strptime(texto or "", "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def _mmss(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


class Grabador:
    def __init__(self, deps: Deps, raiz: Path, control: Path, datos: Path,
                 min_sin_posiciones_s: float = MIN_SIN_POSICIONES_S) -> None:
        self.d, self.raiz, self.control, self.datos = deps, raiz, control, datos
        self.min_s = min_sin_posiciones_s
        self.cortador = Cortador()
        self.lector = None
        self.bloqueado = False      # tras cerrar: no volver hasta un «Sonando» nuevo
        self.visto_parado = False
        self.inactivo = 0
        self.cara: dict | None = None
        self.sesion: dict = {}       # rgid (o None) → caras cerradas
        self.dir_desconocido: Path | None = None
        self.sustituidas: set[str] = set()
        self.bandera_mtime: float | None = None
        self.ultimo = None
        self.ultima_cara = None

    # ── Ciclo ────────────────────────────────────────────────────────────

    def arrancar(self) -> None:
        trabajo = self.raiz / ".trabajo"
        if trabajo.exists():
            shutil.rmtree(trabajo)
        trabajo.mkdir(parents=True)
        self._publicar()

    def paso(self) -> None:
        if self.lector is None:
            e = self.d.estado()
            activa = e.get("emision") == "Activa"
            if not activa:
                self.sesion, self.dir_desconocido = {}, None
                self.bloqueado = False
            elif self.bloqueado:
                if e.get("estado") != "Sonando":
                    self.visto_parado = True
                elif self.visto_parado:
                    self.bloqueado = False
            if activa and not self.bloqueado:
                self.lector, self.inactivo = self.d.lector(), 0
                return
            self.d.dormir(ESPERA_S)
            return

        bloque = self.lector.leer(BLOQUE)
        if bloque:
            eventos = self.cortador.alimentar(bloque)
        else:
            eventos = self.cortador.cortar()
            self._desconectar(bloquear=False)
        for tipo, dato in eventos:
            if tipo == "empieza":
                self._empieza()
            elif tipo == "audio" and self.cara:
                self.cara["cod"].escribir(dato)
                self.cara["bytes"] += len(dato)
            elif tipo == "cierra":
                self._cierra(dato)
                break
        if self.cara:
            self.cara["sin_consultar"] += len(bloque)
            if self.cara["sin_consultar"] >= CONSULTA_TEMA_S * BYTES_POR_S:
                self.cara["sin_consultar"] = 0
                self._consultar_tema()
        elif self.lector is not None:
            self.inactivo += len(bloque)
            if self.inactivo >= INACTIVO_S * BYTES_POR_S:
                self._desconectar(bloquear=True)
        if not bloque:
            self.d.dormir(ESPERA_S)

    def _desconectar(self, bloquear: bool) -> None:
        if self.lector is not None:
            self.lector.parar()
            self.lector = None
        self.cortador = Cortador()
        if bloquear:
            self.bloqueado, self.visto_parado = True, False

    # ── Caras ────────────────────────────────────────────────────────────

    def _empieza(self) -> None:
        trabajo = self.raiz / ".trabajo"
        trabajo.mkdir(parents=True, exist_ok=True)
        ahora = self.d.ahora()
        tmp = trabajo / f"{int(ahora.timestamp() * 1000)}.flac"
        self.cara = {"inicio": ahora, "oidas": [], "disco": None, "bytes": 0,
                     "sin_consultar": 0, "tmp": tmp, "cod": self.d.codificador(tmp)}
        self.d.log("empieza una cara")
        self._consultar_tema()
        self._publicar()

    def _consultar_tema(self) -> None:
        t = self.d.tema() or {}
        cuando = _fecha(t.get("actualizado"))
        if cuando is None or cuando < self.cara["inicio"] - timedelta(seconds=MARGEN_TEMA_S):
            return
        oidas = self.cara["oidas"]
        if t.get("shazam") and t.get("cancion") and (not oidas or oidas[-1] != t["cancion"]):
            oidas.append(t["cancion"])
        if t.get("musicbrainz"):
            nuevo = {k: t.get(k) or "" for k in ("musicbrainz", "artista", "album", "ano",
                                                 "portada")}
            viejo = self.cara["disco"]
            self.cara["disco"] = nuevo
            if not viejo or viejo["musicbrainz"] != nuevo["musicbrainz"]:
                self.d.log(f"grabando: {nuevo['artista']} — {nuevo['album']}")
                self._publicar()

    def _cierra(self, motivo: str) -> None:
        cara, self.cara = self.cara, None
        ahora = self.d.ahora()
        if cara is None:
            return
        if motivo == "corte":
            cara["cod"].descartar()
            self.d.log("stream cortado a media cara: la descarto")
            self.ultima_cara = {"nombre": "—", "resultado": "cortada",
                                "cuando": ahora.isoformat(timespec="seconds")}
            self._publicar()
            return
        self._desconectar(bloquear=True)
        self.cara = cara
        self._consultar_tema()
        self.cara = None
        cara["cod"].cerrar()
        duracion = cara["bytes"] / BYTES_POR_S
        dt = cara["disco"]
        rgid = dt["musicbrainz"] if dt else None

        cara_mb = release = None
        if rgid:
            try:
                eds = self.d.ediciones(rgid)
                cara_mb = identificar(eds, cara["oidas"])
                if cara_mb:
                    release = next((r for r in eds if r.get("id") == cara_mb.release_id), None)
            except OSError as e:
                self.d.log(f"MusicBrainz no responde ({e}): la cara se juzga por su duración")
        if cara_mb:
            completa, letras, canciones = cara_mb.completa, cara_mb.letras, cara_mb.canciones
        else:
            # Tras una pausa no se sabe si la cara había acabado: sin posiciones,
            # un corte nunca se da por completo.
            completa = motivo == "silencio" and duracion >= self.min_s
            letras, canciones = None, []

        self.sesion[rgid] = self.sesion.get(rgid, 0) + 1
        nombre = bib.nombre_cara(letras, self.sesion[rgid])
        disco = None
        if dt:
            credito = (release or {}).get("artist-credit") or []
            artista = "".join(c.get("name", "") + c.get("joinphrase", "") for c in credito) \
                or dt["artista"]
            disco = bib.Disco(rgid=rgid, artista=artista, album=dt["album"], ano=dt["ano"][:4],
                              portada=dt["portada"] or None,
                              release_id=cara_mb.release_id if cara_mb else None,
                              artista_id=(credito[0].get("artist") or {}).get("id")
                              if credito else None)
        if disco is None:
            if self.dir_desconocido is None:
                self.dir_desconocido = bib.carpeta(self.raiz, None, cara["inicio"])
            dir_album = self.dir_desconocido
        else:
            dir_album = bib.carpeta(self.raiz, disco, ahora)

        regrabar = self._regrabar(rgid)
        decision = bib.decidir(dir_album, nombre, completa, regrabar)
        texto = {"guardar": "guardada", "sustituir": "sustituida",
                 "ya_grabada": "ya grabada, la descarto",
                 "incompleta": "incompleta, la descarto"}[decision]
        resultado = {"guardar": "guardada", "sustituir": "sustituida",
                     "ya_grabada": "ya_grabada", "incompleta": "incompleta"}[decision]
        if decision in ("guardar", "sustituir"):
            portada = self.d.portada(disco.portada) if disco and disco.portada else None
            destino = bib.guardar(cara["tmp"], dir_album, nombre, disco, canciones,
                                  bib.numero(letras, self.sesion[rgid]), duracion, portada)
            if not self.d.avisar(destino):
                self.d.log("aviso a Jellyfin fallido (lo verá en su próximo escaneo)")
            if decision == "sustituir":
                self._sustituida(rgid, nombre, dir_album)
        else:
            cara["tmp"].unlink(missing_ok=True)
        como = "silencio" if motivo == "silencio" else "pausa tras el final"
        self.d.log(f"cara cerrada ({como}): {nombre}, "
                   f"{'completa' if completa else 'incompleta'}, {_mmss(duracion)} → {texto}")
        if disco and rgid:
            self.ultimo = {"rgid": rgid, "artista": disco.artista, "album": disco.album,
                           "caras": bib.ya_grabadas(dir_album)}
        self.ultima_cara = {"nombre": nombre, "resultado": resultado,
                            "cuando": ahora.isoformat(timespec="seconds")}
        self._publicar()

    # ── Volver a grabar ──────────────────────────────────────────────────

    def _regrabar(self, rgid: str | None) -> bool:
        bandera = self.control / "regrabar"
        try:
            mtime = bandera.stat().st_mtime
        except OSError:
            return False
        if mtime != self.bandera_mtime:
            self.bandera_mtime, self.sustituidas = mtime, set()
        if self.d.ahora().timestamp() - mtime > REGRABAR_CADUCA_H * 3600:
            bandera.unlink(missing_ok=True)
            self.d.log("la orden de volver a grabar ha caducado (24 h): la quito")
            return False
        try:
            return bool(rgid) and bandera.read_text().strip() == rgid
        except OSError:
            return False

    def _sustituida(self, rgid: str, nombre: str, dir_album: Path) -> None:
        self.sustituidas.add(nombre)
        if set(bib.ya_grabadas(dir_album)) <= self.sustituidas:
            (self.control / "regrabar").unlink(missing_ok=True)
            self.d.log("todas las caras del disco vueltas a grabar: quito la orden")

    # ── Estado para el panel ─────────────────────────────────────────────

    def _publicar(self) -> None:
        grabando = None
        if self.cara is not None:
            dt = self.cara["disco"] or {}
            grabando = {"artista": dt.get("artista", ""), "album": dt.get("album", ""),
                        "desde": self.cara["inicio"].isoformat(timespec="seconds")}
        e = {"grabando": grabando, "ultimo": self.ultimo, "ultima_cara": self.ultima_cara,
             "actualizado": self.d.ahora().isoformat(timespec="seconds")}
        carpeta = self.datos / "estado"
        carpeta.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".estado-", suffix=".json", dir=carpeta)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(e, fh, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o644)
        os.replace(tmp, carpeta / "estado.json")


# ── Servicio ─────────────────────────────────────────────────────────────────

def _leer_json(ruta: Path) -> dict:
    try:
        return json.loads(ruta.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _portada(url: str) -> bytes | None:                      # pragma: no cover - red
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    except (OSError, ValueError):
        return None


def main() -> None:                                          # pragma: no cover - servicio
    from grabar import jellyfin, musicbrainz

    estado = Path(os.environ.get("VINILO_GRABAR_ESTADO", "/estado"))
    raiz = Path(os.environ.get("VINILO_GRABAR_RAIZ", "/vinilos"))
    control = Path(os.environ.get("VINILO_GRABAR_CONTROL", "/control"))
    datos = Path(os.environ.get("VINILO_GRABAR_DATOS", "/datos"))
    stream = os.environ.get("VINILO_GRABAR_STREAM", "http://icecast:8000/vinilo.flac")
    url = os.environ.get("VINILO_GRABAR_JELLYFIN_URL", "")
    clave = os.environ.get("VINILO_GRABAR_JELLYFIN_KEY", "")
    jf_raiz = os.environ.get("VINILO_GRABAR_JELLYFIN_RAIZ", "/media/vinilos").rstrip("/")

    def avisar(ruta: Path) -> bool:
        return bool(url and clave) and jellyfin.avisar(
            url, clave, f"{jf_raiz}/{ruta.relative_to(raiz)}")

    deps = Deps(estado=lambda: _leer_json(estado / "vinilo.json"),
                tema=lambda: _leer_json(estado / "vinilo-tema.json"),
                lector=lambda: LectorIcecast(stream),
                ediciones=musicbrainz.ediciones, portada=_portada, avisar=avisar)
    grabador = Grabador(deps, raiz, control, datos)

    latido = datos / "latido"
    sano = threading.Event()
    sano.set()

    def latir() -> None:
        while True:
            if sano.is_set():
                try:
                    latido.write_text(datetime.now().isoformat() + "\n")
                except OSError as exc:
                    log(f"no puedo escribir el latido: {exc}")
            time.sleep(30)

    threading.Thread(target=latir, daemon=True).start()
    grabador.arrancar()
    log(f"escuchando {stream} → {raiz}")
    while True:
        try:
            grabador.paso()
            sano.set()
        except OSError as exc:
            # Disco lleno, permisos…: se para el latido para que Monit avise.
            log(f"ERROR: {exc!r} — paro el latido para que avise Monit")
            sano.clear()
            if grabador.cara:
                grabador.cara["cod"].descartar()
                grabador.cara = None
            grabador._desconectar(bloquear=False)
            time.sleep(30)


if __name__ == "__main__":                                   # pragma: no cover
    main()
