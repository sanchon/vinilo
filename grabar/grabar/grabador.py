"""Grabador de vinilos (contenedor ``vinilo-grabar``, issue #7).

Escucha ``/vinilo.flac`` de Icecast como un oyente más mientras el capturador
emite y graba **tomas**: de que empieza la música al «plato parado» (45 s por
debajo de −42 dB) o al corte del stream. Al cerrar cada toma lee lo que Shazam
reconoció de verdad (registro ``vinilo-reconocidas.jsonl`` del reconocedor; las
anticipaciones no cuentan), elige disco y edición, corta las canciones solo en
los silencios (``cortes.py``) y guarda cada una en FLAC en el álbum
``/vinilos/<Artista>/<Álbum (año)>/``. Diseño:
docs/superpowers/specs/2026-11-29-vinilo-grabar-canciones-design.md.

Antes de guardar, la propuesta del algoritmo pasa por el revisor (pi, servicio
``vinilo-revisor`` del host; diseño 2026-12-08-vinilo-revisor): al cerrar la
toma se escribe ``/vinilos/.revision/<toma>/encargo.json`` y la toma queda
pendiente. Con el stream suelto se guarda la más antigua en cuanto hay
``decision.json`` válido (``revision.validar``), ``error.txt`` o pasan
``ESPERA_REVISION_S``; si no, la propuesta, «sin revisar» y con el motivo.

Al cerrar una toma se desconecta de Icecast (el capturador cuenta oyentes
para volver al reposo) y no vuelve hasta que el plato suene de nuevo. Si se
cae, el directo sigue igual: solo es un oyente.

Entorno:
  VINILO_GRABAR_JELLYFIN_URL / VINILO_GRABAR_JELLYFIN_KEY   aviso a Jellyfin
  VINILO_GRABAR_STREAM       (http://icecast:8000/vinilo.flac)
  VINILO_GRABAR_RECONOCIDAS  (/estado/vinilo-reconocidas.jsonl)
  VINILO_GRABAR_RAIZ (/vinilos)   VINILO_GRABAR_ESTADO (/estado)
  VINILO_GRABAR_CONTROL (/control)   VINILO_GRABAR_DATOS (/datos)
  VINILO_GRABAR_RAIZ_HOST (/srv/vinilos)   la raíz vista desde el host (encargos)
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
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from grabar import aviso, letras, revision
from grabar import biblioteca as bib
from grabar import herramientas
from grabar.caras import Cara, _letra, _pistas_en_vinilo, clave, identificar
from grabar.cortador import BYTES_POR_S, Cortador
from grabar.cortes import cortar

REGRABAR_CADUCA_H = 24
INACTIVO_S = 240                # conectado sin toma: se suelta el stream
CONSULTA_S = 10                 # cada cuánto se mira el registro durante la toma (panel)
ESPERA_S = 2
BLOQUE = BYTES_POR_S // 8       # 0,125 s
MARGEN_REGISTRO_S = 5           # una línea de justo antes de la toma aún cuenta
TOMAS_DIAS = 7
ESPERA_REVISION_S = 900         # plazo del revisor desde el cierre de la toma
REINTENTO_MB_S = 300            # encargo retomado sin MusicBrainz: se reintenta
INTENTOS_GUARDAR = 3            # una toma que no se deja guardar no atasca la cola
NIVEL_VENTANA_S = 0.1
NIVEL_RADIO_S = 1.0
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


def extraer(toma: Path, inicio: float, fin: float, destino: Path) -> None:
    """El trozo [inicio, fin] (segundos) de la toma, en FLAC, con precisión de muestra."""
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(toma), "-ss", f"{inicio:.3f}",
                    "-to", f"{fin:.3f}", "-c:a", "flac", str(destino)], check=True)


def nivel_min(flac: Path, t: float) -> float:
    """Nivel mínimo (dB) en ventanas de 0,1 s de t−1 a t+1 s de la toma (ffmpeg)."""
    medidas = herramientas.niveles(flac, max(0.0, t - NIVEL_RADIO_S), t + NIVEL_RADIO_S,
                                   NIVEL_VENTANA_S)
    return min((db for _, db in medidas), default=0.0)


def _leer_registro(ruta: Path) -> list[dict]:
    lineas = []
    try:
        texto = ruta.read_text(encoding="utf-8")
    except OSError:
        return []
    for l in texto.splitlines():
        try:
            lineas.append(json.loads(l))
        except ValueError:
            continue
    return lineas


def _epoch(iso: str) -> float | None:
    # La misma conversión que registro.epoch del reconocedor (otra imagen).
    for formato in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(iso or "", formato).timestamp()
        except ValueError:
            continue
    return None


class MusicBrainzCaido(Exception):
    """MusicBrainz no responde al validar una decisión: se reintenta luego."""


@dataclass
class Deps:
    estado: Callable[[], dict]              # vinilo.json
    reconocidas: Callable[[], list[dict]]   # líneas de vinilo-reconocidas.jsonl
    lector: Callable[[], object]            # .leer(n) -> bytes, .parar()
    ediciones: Callable[[str], list]        # musicbrainz.ediciones
    portada: Callable[[str], bytes | None]
    avisar: Callable[[Path], bool]
    ahora: Callable[[], datetime] = lambda: datetime.now().astimezone()
    dormir: Callable[[float], None] = time.sleep
    log: Callable[[str], None] = log
    codificador: Callable[[Path], object] = Codificador
    extraer: Callable[[Path, float, float, Path], None] = extraer
    avisar_vuelta: Callable[[str, str], bool] | None = None   # webhook de HA (aviso.py)
    # letras.buscar(artista, título, álbum, segundos) -> (texto, extensión) | None
    letra: Callable[[str, str, str, float | None], tuple[str, str] | None] | None = None
    en_segundo_plano: Callable[[Callable[[], None]], None] = \
        lambda f: threading.Thread(target=f, daemon=True).start()
    nivel_min: Callable[[Path, float], float] = nivel_min     # validar cortes de pi


def _mmss(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def _tramos(lineas: list[dict]) -> list[tuple[str, list[dict]]]:
    """Las líneas, en tramos seguidos con el mismo disco. Una línea suelta de
    otro disco entre dos del mismo (falso positivo de Shazam) no parte el
    tramo; las líneas sin disco van con el tramo vecino."""
    r = [l.get("musicbrainz") or "" for l in lineas]
    for i in range(1, len(r) - 1):
        if r[i] != r[i - 1] and r[i - 1] == r[i + 1]:
            r[i] = r[i - 1]
    for i in range(1, len(r)):
        if not r[i]:
            r[i] = r[i - 1]
    for i in range(len(r) - 2, -1, -1):
        if not r[i]:
            r[i] = r[i + 1]
    tramos: list[tuple[str, list[dict]]] = []
    for rgid, l in zip(r, lineas):
        if tramos and tramos[-1][0] == rgid:
            tramos[-1][1].append(l)
        else:
            tramos.append((rgid, [l]))
    return tramos


class Grabador:
    def __init__(self, deps: Deps, raiz: Path, control: Path, datos: Path,
                 raiz_host: str = "/srv/vinilos") -> None:
        self.d, self.raiz, self.control, self.datos = deps, raiz, control, datos
        self.raiz_host = raiz_host
        self.tomas = raiz / ".tomas"
        self.revision = raiz / ".revision"
        # Tomas cerradas que esperan al revisor, la más antigua primero.
        self.pendientes: list[dict] = []
        self.fallidas_seguidas = 0      # tomas con disco guardadas sin revisar, seguidas
        self.cortador = Cortador()
        self.lector = None
        self.bloqueado = False      # tras cerrar: no volver hasta un «Sonando» nuevo
        self.visto_parado = False
        self.inactivo = 0
        self.toma: dict | None = None
        self.sustituidas: set[str] = set()
        self.bandera_mtime: float | None = None
        self.ultimo = None
        self.ultima_toma = None
        # Ediciones traídas en segundo plano durante la toma: con la toma
        # abierta no se puede esperar a MusicBrainz (Icecast echa al oyente
        # que deja de leer, con ~4 s de cola).
        self._eds: dict[str, list] = {}
        self._trayendo: set[str] = set()

    # ── Ciclo ────────────────────────────────────────────────────────────

    def arrancar(self) -> None:
        trabajo = self.raiz / ".trabajo"
        if trabajo.exists():
            shutil.rmtree(trabajo)
        trabajo.mkdir(parents=True)
        self.tomas.mkdir(parents=True, exist_ok=True)
        anterior = _leer_json(self.datos / "estado" / "estado.json").get("revision") or {}
        if isinstance(anterior.get("fallidas_seguidas"), int):
            self.fallidas_seguidas = anterior["fallidas_seguidas"]
        # Antes de limpiar: un encargo pendiente de más de 7 días se guarda
        # (la limpieza respeta las pendientes), no se borra sin decir nada.
        self._retomar_encargos()
        self._limpiar_tomas()
        self._publicar()

    def paso(self) -> None:
        if self.lector is None:
            e = self.d.estado()
            activa = e.get("emision") == "Activa"
            if not activa:
                self.bloqueado = False
            elif self.bloqueado:
                if e.get("estado") != "Sonando":
                    self.visto_parado = True
                elif self.visto_parado:
                    self.bloqueado = False
            if activa and not self.bloqueado:
                self.lector, self.inactivo = self.d.lector(), 0
                return
            # Solo con el stream suelto: extraer y guardar lleva su tiempo, e
            # Icecast echa al oyente que deja de leer.
            if not self._guardar_pendiente():
                self.d.dormir(ESPERA_S)
            return

        bloque = self.lector.leer(BLOQUE)
        eventos = self.cortador.alimentar(bloque) if bloque else self.cortador.cortar()
        for tipo, dato in eventos:
            if tipo == "empieza":
                self._empieza()
            elif tipo == "audio" and self.toma:
                if self.toma["inicio"] is None:
                    # El primer audio de la toma lleva los 2 s previos: su
                    # primer byte es el segundo 0 de la toma.
                    self.toma["inicio"] = self.d.ahora().timestamp() - len(dato) / BYTES_POR_S
                self.toma["cod"].escribir(dato)
                self.toma["bytes"] += len(dato)
            elif tipo == "cierra":
                self._cierra(dato)
                break
        if self.toma:
            sa = self.cortador.silencio_actual
            if sa and sa[1] >= aviso.SILENCIO_S and self.toma["mirado"] != sa[0]:
                self.toma["mirado"] = sa[0]
                self._quizas_avisar(sa[0])
            self.toma["sin_consultar"] += len(bloque)
            if self.toma["sin_consultar"] >= CONSULTA_S * BYTES_POR_S:
                self.toma["sin_consultar"] = 0
                self._provisional()
        elif self.lector is not None:
            self.inactivo += len(bloque)
            if self.inactivo >= INACTIVO_S * BYTES_POR_S:
                self._desconectar(bloquear=True)
        if not bloque:
            self._desconectar(bloquear=False)
            self.d.dormir(ESPERA_S)

    def _desconectar(self, bloquear: bool) -> None:
        if self.lector is not None:
            self.lector.parar()
            self.lector = None
        self.cortador = Cortador()
        if bloquear:
            self.bloqueado, self.visto_parado = True, False

    # ── Tomas ────────────────────────────────────────────────────────────

    def _empieza(self) -> None:
        self.tomas.mkdir(parents=True, exist_ok=True)
        nombre = str(int(self.d.ahora().timestamp() * 1000))
        flac = self.tomas / f"{nombre}.flac"
        self.toma = {"nombre": nombre, "flac": flac, "inicio": None, "bytes": 0,
                     "sin_consultar": 0, "disco": None, "cod": self.d.codificador(flac),
                     "mirado": None, "avisadas": set()}
        self.d.log("empieza una toma")
        self._publicar()

    def _lineas(self, inicio: float, fin: float) -> list[dict]:
        lineas = []
        for l in self.d.reconocidas() or []:
            t = _epoch(l.get("captura"))
            if t is not None and l.get("cancion") and inicio - MARGEN_REGISTRO_S <= t <= fin:
                lineas.append(dict(l, _t=t - inicio))
        return sorted(lineas, key=lambda l: l["_t"])

    def _traer(self, rgid: str) -> None:
        if rgid in self._eds or rgid in self._trayendo:
            return
        self._trayendo.add(rgid)

        def tarea() -> None:
            try:
                self._eds[rgid] = self.d.ediciones(rgid)
            except OSError:
                pass
            finally:
                self._trayendo.discard(rgid)

        self.d.en_segundo_plano(tarea)

    def _provisional(self) -> None:
        """El disco que va diciendo el reconocedor, solo para el panel."""
        t = self.toma
        if t["inicio"] is None:
            return
        con_disco = [l for l in self._lineas(t["inicio"], self.d.ahora().timestamp())
                     if l.get("musicbrainz")]
        if not con_disco:
            return
        l = con_disco[-1]
        self._traer(l["musicbrainz"])
        if not t["disco"] or t["disco"]["musicbrainz"] != l["musicbrainz"]:
            t["disco"] = {k: l.get(k) or "" for k in ("musicbrainz", "artista", "album")}
            self.d.log(f"grabando: probablemente {l.get('artista')} — {l.get('album')}")
            self._publicar()

    def _vuelta(self, titulo: str, mensaje: str) -> None:
        if self.d.avisar_vuelta is None:
            return
        if self.d.avisar_vuelta(titulo, mensaje):
            self.d.log(f"aviso de dar la vuelta: {mensaje}")
        else:
            self.d.log("aviso de dar la vuelta fallido (la grabación sigue)")

    def _quizas_avisar(self, t_silencio: float) -> None:
        """Con 10 s de silencio: ¿se ha acabado una cara? (diseño §7b)."""
        t = self.toma
        if t["inicio"] is None:
            return
        tramos = [tr for tr in _tramos(self._lineas(t["inicio"], self.d.ahora().timestamp()))
                  if tr[0]]
        if not tramos:
            return
        rgid, lineas = tramos[-1]
        eds = self._eds.get(rgid)
        if eds is None:               # aún no ha llegado: sin aviso esta vez
            self._traer(rgid)
            return
        pasadas = self._pasadas(rgid, lineas, eds, avisar=False)
        if not pasadas:
            return
        p = pasadas[-1]
        cara, anclas = p["cara"], p["anclas"]
        letra = _letra(cara.canciones[max(anclas)[0]]["posicion"])
        fin = aviso.fin_de_cara(cara.canciones, anclas, letra)
        if fin is None or t_silencio < fin - aviso.MARGEN_FIN_S or (rgid, letra) in t["avisadas"]:
            return
        t["avisadas"].add((rgid, letra))
        todas = _pistas_en_vinilo(p["release"]) if p["release"] else []
        ultima = bool(todas) and _letra(todas[-1]["posicion"]) == letra
        self._vuelta(*aviso.texto(p["linea"].get("album") or p["release"].get("title", ""),
                                  letra, ultima))

    def _cierra(self, motivo: str) -> None:
        toma, self.toma = self.toma, None
        silencios = list(self.cortador.silencios)
        if motivo == "silencio":
            self._desconectar(bloquear=True)
        if toma is None:
            return
        toma["cod"].cerrar()
        duracion = toma["bytes"] / BYTES_POR_S
        inicio = toma["inicio"] if toma["inicio"] is not None else self.d.ahora().timestamp()
        toma["inicio"] = inicio
        meta = {"inicio": datetime.fromtimestamp(inicio).astimezone().isoformat(),
                "duracion": duracion, "silencios": silencios, "motivo": motivo}
        toma["flac"].with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False))
        toma = {k: toma[k] for k in ("nombre", "flac", "inicio")}
        segmentos = self._proponer(toma, inicio, duracion, silencios)
        lineas = self._lineas(inicio, inicio + duracion)
        if not segmentos and not lineas:
            # Nada reconocido: entera a «Vinilo desconocido», sin revisor.
            if motivo == "silencio":
                self._vuelta("Vinilo", "El disco se ha parado")
            self._cerrada(toma, [], None)
        else:
            # Con canciones oídas hay encargo aunque la propuesta quede vacía
            # (disco sin edición en vinilo en MusicBrainz): el revisor puede
            # saber qué disco es (la colección de Discogs).
            carpeta = self.revision / toma["nombre"]
            albumes = self._albumes(segmentos, self._otros_oidos(segmentos, lineas))
            revision.escribir(carpeta, "encargo.json", revision.encargo(
                toma, meta, lineas, segmentos, albumes, self.raiz_host))
            self.pendientes.append({"toma": toma, "meta": meta, "carpeta": carpeta,
                                    "segmentos": segmentos,
                                    "plazo": self.d.ahora().timestamp() + ESPERA_REVISION_S})
            self.d.log(f"toma {toma['nombre']} cerrada: la propuesta, a revisión "
                       f"({sum(len(s['grupos']) for s in segmentos)} grupos)")
        self._limpiar_tomas()
        self._publicar()

    def _cerrada(self, toma: dict, segmentos: list[dict], sin_revisar: str | None,
                 revision_: str = "algoritmo") -> None:
        """Guarda los segmentos (o la toma entera, si no hay) y lo apunta en el
        log y en `ultima_toma`. `sin_revisar`: el motivo, None si no aplica."""
        cuenta = {"guardadas": 0, "descartadas": 0, "sin_corte": 0}
        album = self._guardar(toma, segmentos, cuenta, revision_)
        resultado = "desconocido" if album is None else ("guardada" if cuenta["guardadas"] else "nada")
        revisada = revision_ == "pi"
        nota = ""
        if album is not None or revisada or sin_revisar:
            nota = " (revisado por pi)" if revisada else f" (sin revisar: {sin_revisar})"
            self.fallidas_seguidas = 0 if revisada else self.fallidas_seguidas + 1
        self.d.log(f"toma cerrada: {cuenta['guardadas']} guardadas, {cuenta['descartadas']} "
                   f"descartadas, {cuenta['sin_corte']} sin corte"
                   + (f" ({album})" if album else " (disco no reconocido)") + nota)
        self.ultima_toma = {"album": album or bib.DESCONOCIDO, **cuenta, "resultado": resultado,
                            "cuando": self.d.ahora().isoformat(timespec="seconds"),
                            "revisada": revisada,
                            "motivo_sin_revisar": "" if revisada or not sin_revisar else sin_revisar}

    # ── Revisión ─────────────────────────────────────────────────────────

    def _albumes(self, segmentos: list[dict], otros: list[dict] = ()) -> dict:
        """Los álbumes ya guardados de los discos de la propuesta y de `otros`
        (de `_seg_disco`: discos oídos, o elegidos por pi, que la propuesta no
        trae). Van en `encargo.json` y en la validación de la decisión."""
        albumes = {}
        for seg in [*segmentos, *otros]:
            dir_album = bib.carpeta(self.raiz, self._disco(seg), self.d.ahora())
            guardada = bib.release_guardada(dir_album)
            if guardada:
                albumes[seg["rgid"]] = {"release_id": guardada,
                                        "grabadas": sorted(bib.posiciones_grabadas(dir_album)),
                                        "regrabar": self._regrabar(seg["rgid"])}
        return albumes

    def _seg_disco(self, rgid: str, eds: list, lineas: list[dict],
                   release_id: str | None = None) -> dict:
        """Lo justo de un disco que no está en la propuesta para saber la
        carpeta de su álbum (`_disco`): la edición pedida (o la primera) y la
        línea del reconocedor que usa `revision.validar` al guardarlo."""
        release = next((r for r in eds if r.get("id") == release_id), None) or \
            (eds[0] if eds else {})
        return {"rgid": rgid, "release": release,
                "linea": revision.linea_disco(rgid, lineas, release),
                "cara": Cara(letras=[], completa=False, release_id=release.get("id"))}

    def _otros_oidos(self, segmentos: list[dict], lineas: list[dict]) -> list[dict]:
        """Los discos oídos en la toma que la propuesta no trae (el reconocedor
        dio la canción de otro disco y `_reasignar` la movió): pi puede
        elegirlos y tiene que saber si su álbum ya está guardado."""
        propuestos = {s["rgid"] for s in segmentos}
        otros = []
        for rgid in dict.fromkeys(l["musicbrainz"] for l in lineas if l.get("musicbrainz")):
            if rgid in propuestos:
                continue
            try:
                eds = self.d.ediciones(rgid)
            except (OSError, ValueError) as e:
                self.d.log(f"MusicBrainz no responde ({e}): el encargo va sin el álbum de {rgid}")
                continue
            otros.append(self._seg_disco(rgid, eds, lineas))
        return otros

    def _retomar_encargos(self) -> None:
        """Al arrancar: los encargos sin `guardado`, en orden. Los segmentos se
        recalculan al guardar (hace falta MusicBrainz)."""
        ya = {p["toma"]["nombre"] for p in self.pendientes}
        carpetas = sorted((c for c in self.revision.iterdir() if c.is_dir()),
                          key=lambda c: (len(c.name), c.name)) if self.revision.exists() else []
        for carpeta in carpetas:
            if carpeta.name in ya or (carpeta / "guardado").exists():
                continue
            flac = self.tomas / f"{carpeta.name}.flac"
            if not flac.exists():
                self.d.log(f"encargo {carpeta.name} sin toma (borrada): lo descarto")
                (carpeta / "guardado").touch()
                continue
            enc = _leer_json(carpeta / "encargo.json")
            meta = _leer_json(flac.with_suffix(".json"))     # el de la toma, el que escribe _cierra
            try:
                inicio = datetime.fromisoformat(meta["inicio"]).timestamp()
                plazo = inicio + float(meta["duracion"]) + ESPERA_REVISION_S
                list(meta["silencios"])
            except (KeyError, TypeError, ValueError) as e:
                self.d.log(f"encargo {carpeta.name}: la toma no tiene un .json legible ({e!r}): "
                           "lo descarto")
                (carpeta / "guardado").touch()
                continue
            self.pendientes.append({
                "toma": {"nombre": carpeta.name, "flac": flac, "inicio": inicio}, "meta": meta,
                "carpeta": carpeta, "segmentos": None, "plazo": plazo,
                "rgids": [p.get("rgid") for p in enc.get("propuesta") or [] if isinstance(p, dict)]})
            self.d.log(f"encargo {carpeta.name} pendiente: lo retomo")

    def _guardar_pendiente(self) -> bool:
        """Guarda la toma pendiente más antigua si ya está lista (decisión,
        error del revisor o plazo vencido). True si ha guardado algo."""
        if not self.pendientes:
            return False
        p = self.pendientes[0]
        ahora = self.d.ahora().timestamp()
        if p.get("reintento", 0) > ahora:
            return False
        carpeta, toma, meta = p["carpeta"], p["toma"], p["meta"]
        decision = revision.leer_decision(carpeta)
        error = carpeta / "error.txt"
        if decision is None and not error.exists() and ahora < p["plazo"]:
            return False          # un decision.json a medio escribir cuenta como «aún no»
        try:
            return self._guardar_lista(p, decision, error, ahora)
        except Exception as e:  # noqa: BLE001 - una toma rota no puede parar la cola ni el bucle
            if not self.pendientes or self.pendientes[0] is not p:
                raise         # ya estaba guardada y quitada de la cola: falló después (_publicar)
            intentos = self._intento_fallido(p)
            if intentos >= INTENTOS_GUARDAR:
                self.d.log(f"no consigo guardar la toma {toma['nombre']} tras {intentos} intentos: "
                           f"{e!r}; la dejo en .tomas {TOMAS_DIAS} días para rehacerla a mano")
                self.fallidas_seguidas += 1
                self.ultima_toma = {
                    "album": "", "guardadas": 0, "descartadas": 0, "sin_corte": 0,
                    "resultado": "error", "cuando": self.d.ahora().isoformat(timespec="seconds"),
                    "revisada": False, "motivo_sin_revisar": f"no se pudo guardar: {e}"}
                self._hecha(carpeta)
            else:
                self.d.log(f"no consigo guardar la toma {toma['nombre']} (intento {intentos} de "
                           f"{INTENTOS_GUARDAR}): {e!r}")
            if isinstance(e, (OSError, subprocess.CalledProcessError)):
                raise         # disco lleno, ffmpeg…: el bucle para el latido y Monit avisa
            return True

    def _intento_fallido(self, p: dict) -> int:
        """Suma un intento fallido de guardar y devuelve cuántos van. Se lleva
        en memoria y en `<carpeta>/intentos` (sobrevive a un reinicio); con el
        disco lleno el fichero no se escribe, y manda la cuenta en memoria."""
        ruta = p["carpeta"] / "intentos"
        try:
            n = int(ruta.read_text().strip() or 0)
        except (OSError, ValueError):
            n = 0
        p["intentos"] = max(p.get("intentos", 0), n) + 1
        try:
            ruta.write_text(f"{p['intentos']}\n")
        except OSError:
            pass
        return p["intentos"]

    def _guardar_lista(self, p: dict, decision: dict | None, error: Path, ahora: float) -> bool:
        carpeta, toma, meta = p["carpeta"], p["toma"], p["meta"]
        if not toma["flac"].exists():
            self.d.log(f"encargo {toma['nombre']} sin toma (borrada): lo descarto")
            return self._hecha(carpeta)
        silencios, duracion = meta["silencios"], meta["duracion"]
        if p["segmentos"] is None:
            # Retomado al arrancar: sin MusicBrainz, la propuesta saldría vacía
            # y la toma iría a «Vinilo desconocido».
            try:
                for rgid in p["rgids"]:
                    if rgid:
                        self.d.ediciones(rgid)
            except (OSError, ValueError) as e:
                self.d.log(f"MusicBrainz no responde ({e}): la toma {toma['nombre']} sigue pendiente")
                p["reintento"] = ahora + REINTENTO_MB_S
                return False
            p["segmentos"] = self._proponer(toma, toma["inicio"], duracion, silencios)
        else:
            # Otra toma del mismo disco pudo guardarse mientras esta esperaba.
            for seg in p["segmentos"]:
                self._cortar_segmento(seg, silencios)
        segmentos, motivo, revisados = p["segmentos"], None, None
        if decision is not None:
            try:
                revisados, motivo = self._validar(decision, p, silencios, duracion)
            except MusicBrainzCaido as e:
                # Una decisión buena no se tira por un 503: se reintenta como
                # el encargo retomado, hasta INTENTOS_GUARDAR veces.
                p["mb_fallos"] = p.get("mb_fallos", 0) + 1
                if p["mb_fallos"] < INTENTOS_GUARDAR:
                    self.d.log(f"MusicBrainz no responde ({e}): la decisión de pi espera "
                               f"(intento {p['mb_fallos']} de {INTENTOS_GUARDAR})")
                    p["reintento"] = ahora + REINTENTO_MB_S
                    return False
                motivo = f"MusicBrainz no responde ({p['mb_fallos']} intentos)"
            if revisados is None:
                self.d.log(f"decisión de pi rechazada: {motivo}")
            else:
                if decision.get("resumen"):
                    self.d.log(f"pi: {str(decision['resumen']).strip()[:300]}")
                self._sin_decir(segmentos, revisados)
        elif error.exists():
            try:
                linea = (error.read_text(encoding="utf-8").strip().splitlines() or [""])[0]
            except (OSError, ValueError):
                linea = ""
            motivo = f"el revisor falló: {linea[:200]}" if linea else "el revisor falló"
        else:
            motivo = f"el revisor no respondió en {ESPERA_REVISION_S // 60} min"
        # Si el proceso muere entre _cerrada y _hecha (sin `guardado`), al
        # arrancar se retoma: las canciones salen «ya grabada», pero la toma
        # cuenta otra vez en fallidas_seguidas. Se acepta: es una ventana corta.
        if revisados is not None:
            self._cerrada(toma, revisados, None, "pi")
        else:
            self._cerrada(toma, segmentos, motivo)
        return self._hecha(carpeta)

    def _hecha(self, carpeta: Path) -> bool:
        try:
            (carpeta / "guardado").touch()
        except OSError as e:
            self.d.log(f"no puedo marcar el encargo {carpeta.name} como guardado: {e!r}")
        self.pendientes.pop(0)
        self._publicar()
        return True

    def _validar(self, decision: dict, p: dict, silencios: list,
                 duracion: float) -> tuple[list[dict] | None, str]:
        toma = p["toma"]
        discos = decision.get("discos")
        eds: dict[str, list] = {}
        for d in discos if isinstance(discos, list) else []:
            rgid = d.get("rgid") if isinstance(d, dict) else None
            if isinstance(rgid, str) and rgid and rgid not in eds:
                try:
                    eds[rgid] = self.d.ediciones(rgid)
                except (OSError, ValueError) as e:
                    raise MusicBrainzCaido(str(e)) from e
        lineas = self._lineas(toma["inicio"], toma["inicio"] + duracion)
        oidos = {l["musicbrainz"] for l in lineas if l.get("musicbrainz")}
        # Los álbumes ya guardados de todos los discos de la decisión, también
        # los que pi añade (si no, cambiaría la edición de un álbum guardado).
        propuestos = {s["rgid"] for s in p["segmentos"]}
        otros = [self._seg_disco(d["rgid"], eds[d["rgid"]], lineas, d.get("release_id"))
                 for d in (discos if isinstance(discos, list) else [])
                 if isinstance(d, dict) and isinstance(d.get("rgid"), str)
                 and d["rgid"] in eds and d["rgid"] not in propuestos]
        return revision.validar(decision, p["segmentos"], eds, silencios, duracion,
                                lambda t: self.d.nivel_min(toma["flac"], t),
                                self._albumes(p["segmentos"], otros), self._coleccion(), oidos,
                                self._discogs_edicion, self._album_discogs, lineas)

    def _sin_decir(self, propuesta: list[dict], revisados: list[dict]) -> None:
        """Apunta en el log las canciones que la propuesta guardaba y que pi ni
        guarda ni descarta (por título: pi puede cambiar de disco o edición)."""
        dichas = set()
        for seg in revisados:
            canciones = seg["cara"].canciones
            for idx in [gr.indices for gr in seg["grupos"]] + \
                    [d["indices"] for d in seg.get("descartes") or []]:
                dichas |= {clave(canciones[i]["titulo"]) for i in idx}
        faltan = [c for seg in propuesta for gr in seg["grupos"]
                  if gr.guardar and gr.motivo != "fuera"
                  for c in (seg["cara"].canciones[i] for i in gr.indices)
                  if clave(c["titulo"]) not in dichas]
        if faltan:
            self.d.log("pi deja fuera, sin descartarlas, "
                       + ", ".join(f"{c['posicion']} {c['titulo']}" for c in faltan)
                       + ", que la propuesta guardaba")

    def _discogs_edicion(self, ident: int) -> dict:
        """La edición de Discogs de la caché de las herramientas del revisor (el
        grabador no tiene el token). OSError/ValueError si no se consultó."""
        ed = json.loads((self.datos / "cache" / f"discogs-{ident}.json").read_text(encoding="utf-8"))
        if not isinstance(ed, dict) or not isinstance(ed.get("pistas"), list):
            raise ValueError("edición de Discogs mal formada")
        return ed

    def _album_discogs(self, ed: dict) -> dict | None:
        """El álbum ya guardado en la carpeta de una edición de Discogs: su
        `discogs_release` (None si no es de Discogs), o None si no hay álbum."""
        seg = {"release": ed, "discogs_release": ed.get("id"), "cara": None, "linea": {}}
        dir_album = bib.carpeta(self.raiz, self._disco(seg), self.d.ahora())
        if not (dir_album / bib.ESTADO).is_file():
            return None
        return {"discogs_release": bib.discogs_guardada(dir_album)}

    def _coleccion(self) -> set[int]:
        """Los ids de la colección de Discogs, de la caché de las herramientas
        (el grabador no habla con Discogs: no tiene el token)."""
        discos = _leer_json(self.datos / "cache" / "discogs-coleccion.json").get("discos")
        return {d["id"] for d in discos if isinstance(d, dict) and isinstance(d.get("id"), int)
                and not isinstance(d.get("id"), bool)} if isinstance(discos, list) else set()

    def _proponer(self, toma: dict, inicio: float, duracion: float, silencios: list) -> list[dict]:
        """Qué hay en la toma: un dict por segmento (las claves de `_pasadas`
        más `w0`, `w1` y `grupos`, con los tiempos absolutos de la toma). Lista
        vacía: disco no reconocido. No escribe nada."""
        segmentos = []
        for rgid, lineas in self._reasignar(_tramos(self._lineas(inicio, inicio + duracion))):
            if not rgid:
                continue
            try:
                eds = self.d.ediciones(rgid)
            except OSError as e:
                self.d.log(f"MusicBrainz no responde ({e}): no sé qué edición es")
                continue
            segmentos += self._pasadas(rgid, lineas, eds)

        # Ventana de cada segmento: de un corte de disco (o pasada) al siguiente.
        cortes = [0.0]
        for previo, seg in zip(segmentos, segmentos[1:]):
            desde = previo["ultimo_t"]
            hasta = seg["primer_t"]
            cand = [(a, b) for a, b in silencios if b >= desde and a <= hasta + 5 and b <= hasta + 5]
            cortes.append((cand[-1][0] + cand[-1][1]) / 2 if cand else hasta)
        cortes.append(duracion)
        for seg, w0, w1 in zip(segmentos, cortes, cortes[1:]):
            seg["w0"], seg["w1"] = w0, w1
            self._cortar_segmento(seg, silencios)
        return segmentos

    def _guardar(self, toma: dict, segmentos: list[dict], cuenta: dict,
                 revision_: str = "algoritmo") -> str | None:
        """Guarda los grupos de cada segmento. Devuelve el álbum (el último), o
        None si no se reconoció ningún disco (entonces la toma entera va a
        «Vinilo desconocido»). Las notas del revisor van en `seg["notas"]`:
        {posición de la primera del grupo: nota}."""
        if not segmentos:
            destino = self.raiz / ".trabajo" / f"{toma['nombre']}-desconocido.flac"
            shutil.copyfile(toma["flac"], destino)
            final = bib.guardar_desconocido(destino, self.raiz, datetime.fromtimestamp(toma["inicio"]))
            self.d.log(f"disco no reconocido: la toma entera a {final.parent.name}")
            self.d.avisar(final)
            return None
        album = None
        for seg in segmentos:
            album = self._guardar_segmento(toma, seg, cuenta, revision_)
        return album

    def _reasignar(self, tramos: list[tuple[str, list[dict]]]) -> list[tuple[str, list[dict]]]:
        """Un tramo cuyas canciones están todas en una edición en vinilo del
        disco del tramo siguiente es de ese disco: el reconocedor tardó en dar
        con él (*The Immaculate Collection*, 2026-12-08: «Holiday» y «Lucky
        Star» salieron del primer LP de Madonna y «Borderline» de otro
        recopilatorio, y se perdió la cara A)."""
        tramos = list(tramos)
        for k in range(len(tramos) - 2, -1, -1):
            (rgid, lineas), (sig, siguientes) = tramos[k], tramos[k + 1]
            if not rgid or not sig or rgid == sig:
                continue
            try:
                eds = self.d.ediciones(sig)
            except OSError:
                continue
            claves = {clave(l["cancion"]) for l in lineas}
            if any(claves <= {clave(p["titulo"]) for p in _pistas_en_vinilo(r)} for r in eds):
                tramos[k:k + 2] = [(sig, lineas + siguientes)]
        return tramos

    def _pasadas(self, rgid: str, lineas: list[dict], eds: list, avisar: bool = True) -> list[dict]:
        """Las pasadas de un disco: se parte cuando la aguja vuelve atrás (una
        canción anterior a la última reconocida)."""
        oidas = []
        for l in lineas:
            if not oidas or clave(oidas[-1]) != clave(l["cancion"]):
                oidas.append(l["cancion"])
        cara = identificar(eds, oidas)
        if cara is None:
            if avisar:
                self.d.log(f"sin edición en vinilo que case con lo oído ({len(oidas)} canciones)")
            return []
        release = next((r for r in eds if r.get("id") == cara.release_id), {})
        claves = [clave(c["titulo"]) for c in cara.canciones]
        pasadas: list[dict] = []
        ultimo, visto = -1, {}           # visto: índice → inicio de esa pista en esta pasada
        for l in lineas:
            k = clave(l["cancion"])
            idx = [i for i, c in enumerate(claves) if c == k]
            if not idx:
                continue
            i = next((j for j in idx if j >= ultimo), idx[0])
            t = l["_t"] - (l["offset"] if l.get("offset") is not None else 0)
            # Pasada nueva si la aguja vuelve atrás: una canción anterior, o la
            # misma que vuelve a empezar (más de media duración después).
            otra_vez = i in visto and t - visto[i] > (cara.canciones[i].get("duracion") or 0) / 2
            if otra_vez and avisar:
                self.d.log(f"{cara.canciones[i]['posicion']} {cara.canciones[i]['titulo']} "
                           "suena otra vez (aguja atrás): la cuento aparte")
            if not pasadas or i < ultimo or otra_vez:
                visto = {}
                pasadas.append({"rgid": rgid, "cara": cara, "release": release, "linea": l,
                                "anclas": [], "oidos": [], "primer_t": t, "ultimo_t": t, "eds": eds,
                                "oidas": oidas})
            pasadas[-1]["oidos"].append((i, l["_t"]))
            if l.get("offset") is not None:
                pasadas[-1]["anclas"].append((i, t))
                visto.setdefault(i, t)
            pasadas[-1]["ultimo_t"] = max(pasadas[-1]["ultimo_t"], l["_t"])
            pasadas[-1]["linea"] = l
            ultimo = i
        return [p for p in pasadas if p["anclas"]]

    def _cortar_segmento(self, seg: dict, silencios: list) -> None:
        """Pone en el segmento la edición que ya guarda su álbum (si la hay) y
        sus `grupos`, con los tiempos absolutos de la toma. No escribe nada."""
        cara = seg["cara"]
        dir_album = bib.carpeta(self.raiz, self._disco(seg), self.d.ahora())
        guardada = bib.release_guardada(dir_album)
        if guardada and guardada != cara.release_id:
            otra = next((r for r in seg["eds"] if r.get("id") == guardada), None)
            misma = identificar([otra], seg["oidas"]) if otra else None
            if misma is not None:
                claves = [clave(c["titulo"]) for c in misma.canciones]
                for k in ("anclas", "oidos"):
                    seg[k] = [(claves.index(clave(cara.canciones[i]["titulo"])), t)
                              for i, t in seg[k]
                              if clave(cara.canciones[i]["titulo"]) in claves]
                seg["cara"], cara = misma, misma

        w0, w1 = seg["w0"], seg["w1"]
        sil = [(max(a, w0) - w0, min(b, w1) - w0) for a, b in silencios if b > w0 and a < w1]
        anclas = [(i, t - w0) for i, t in seg["anclas"]]
        oidos = [(i, t - w0) for i, t in seg["oidos"]]
        seg["grupos"] = [replace(gr, inicio=w0 + gr.inicio, fin=w0 + gr.fin)
                         for gr in cortar(cara.canciones, anclas, sil, w1 - w0, oidos)]

    def _disco(self, seg: dict) -> bib.Disco:
        cara, release, linea = seg["cara"], seg["release"], seg["linea"]
        if seg.get("discogs_release"):
            # Sin edición en vinilo en MusicBrainz: los datos de Discogs, sin portada.
            return bib.Disco(rgid=None, artista=release.get("artista", ""),
                             album=release.get("titulo", ""), ano=str(release.get("ano") or ""),
                             portada=None, release_id=None, artista_id=None,
                             discogs_release=seg["discogs_release"])
        credito = release.get("artist-credit") or []
        artista = "".join(c.get("name", "") + c.get("joinphrase", "") for c in credito) \
            or linea.get("artista", "")
        return bib.Disco(rgid=seg["rgid"], artista=artista,
                         album=linea.get("album") or release.get("title", ""),
                         ano=(linea.get("ano") or release.get("date") or "")[:4],
                         portada=linea.get("portada") or None, release_id=cara.release_id,
                         artista_id=(credito[0].get("artist") or {}).get("id") if credito else None)

    def _guardar_segmento(self, toma: dict, seg: dict, cuenta: dict, revision_: str) -> str:
        cara, rgid, grupos = seg["cara"], seg["rgid"], seg["grupos"]
        notas = seg.get("notas") or {}
        disco = self._disco(seg)
        dir_album = bib.carpeta(self.raiz, disco, self.d.ahora())
        regrabar = self._regrabar(rgid)
        portada = None
        for gr in grupos:
            cans = [cara.canciones[i] for i in gr.indices]
            posiciones = [c["posicion"] for c in cans]
            nombre = f"{posiciones[0]} {cans[0]['titulo']}" + \
                (f" (+{len(cans) - 1})" if len(cans) > 1 else "")
            largo = gr.fin - gr.inicio
            if gr.motivo == "fuera":
                continue
            if not gr.guardar:
                ref = sum(c.get("duracion") or 0 for c in cans)
                self.d.log(f"{nombre}: a medias ({_mmss(largo)} de {_mmss(ref)}), la descarto")
                cuenta["descartadas"] += 1
                continue
            if not bib.pendientes(dir_album, posiciones, regrabar):
                self.d.log(f"{nombre}: {_mmss(largo)} → ya grabada")
                continue
            sustituye = regrabar and not bib.pendientes(dir_album, posiciones, False)
            letras = []
            for c in cans:
                letra = _letra(c["posicion"])
                if letra not in letras:
                    letras.append(letra)
            completas = letras if all(
                {c["posicion"] for c in cara.canciones if _letra(c["posicion"]) == l} <= set(posiciones)
                for l in letras) else []
            titulo = bib.titulo_grupo(cans, completas)
            if portada is None and disco.portada:
                portada = self.d.portada(disco.portada) or b""
            tmp = self.raiz / ".trabajo" / f"{toma['nombre']}-{posiciones[0]}.flac"
            self.d.extraer(toma["flac"], gr.inicio, gr.fin, tmp)
            nota = notas.get(posiciones[0], "")
            destino = bib.guardar_grupo(tmp, dir_album, disco, cans, titulo, gr.confianza,
                                        toma["nombre"], portada or None, nota, revision_)
            self._letra(destino, cans, disco)
            if not self.d.avisar(destino):
                self.d.log("aviso a Jellyfin fallido (lo verá en su próximo escaneo)")
            cuenta["guardadas"] += 1
            if gr.confianza == "sin_corte":
                cuenta["sin_corte"] += 1
            self.d.log(f"{nombre}: {_mmss(largo)}, corte {gr.confianza} → "
                       + ("sustituida" if sustituye else "guardada")
                       + (f" ({nota})" if nota else ""))
            if sustituye:
                self._sustituida(posiciones, dir_album)
        for desc in seg.get("descartes") or []:
            cans = [cara.canciones[i] for i in desc["indices"]]
            nombre = f"{cans[0]['posicion']} {cans[0]['titulo']}" + \
                (f" (+{len(cans) - 1})" if len(cans) > 1 else "")
            self.d.log(f"{nombre}: descartada por pi" + (f" ({desc['nota']})" if desc["nota"] else ""))
            cuenta["descartadas"] += 1
        self.ultimo = {"rgid": rgid, "artista": disco.artista, "album": disco.album}
        return disco.album

    def _letra(self, destino: Path, cans: list[dict], disco: bib.Disco) -> None:
        """La letra junto a la canción (solo si va sola en su fichero)."""
        if self.d.letra is None or len(cans) != 1:
            return
        c = cans[0]
        letra = self.d.letra(c.get("artista") or disco.artista, c["titulo"], disco.album,
                             c.get("duracion"))
        if letra:
            destino.with_suffix(letra[1]).write_text(letra[0], encoding="utf-8")

    def _limpiar_tomas(self) -> None:
        """Tomas y carpetas de revisión de más de 7 días."""
        ahora = self.d.ahora().timestamp()
        pendientes = {p["toma"]["nombre"] for p in self.pendientes}
        for d in (self.tomas, self.revision):
            for f in d.glob("*") if d.exists() else []:
                try:
                    if ahora - f.stat().st_mtime <= TOMAS_DIAS * 86400 or \
                            f.name.split(".", 1)[0] in pendientes:
                        continue
                    if f.is_dir():
                        shutil.rmtree(f)
                    else:
                        f.unlink()
                except OSError:
                    pass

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

    def _sustituida(self, posiciones: list[str], dir_album: Path) -> None:
        self.sustituidas |= set(posiciones)
        if set(bib.posiciones_grabadas(dir_album)) <= self.sustituidas:
            (self.control / "regrabar").unlink(missing_ok=True)
            self.d.log("todas las canciones del disco vueltas a grabar: quito la orden")

    # ── Estado para el panel ─────────────────────────────────────────────

    def _publicar(self) -> None:
        grabando = None
        if self.toma is not None:
            dt = self.toma["disco"] or {}
            desde = self.toma["inicio"] or self.d.ahora().timestamp()
            grabando = {"artista": dt.get("artista", ""), "album": dt.get("album", ""),
                        "desde": datetime.fromtimestamp(desde).astimezone().isoformat(timespec="seconds")}
        e = {"grabando": grabando, "ultimo": self.ultimo, "ultima_toma": self.ultima_toma,
             "revision": {"pendientes": len(self.pendientes),
                          "fallidas_seguidas": self.fallidas_seguidas},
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
    reconocidas = Path(os.environ.get("VINILO_GRABAR_RECONOCIDAS",
                                      "/estado/vinilo-reconocidas.jsonl"))
    stream = os.environ.get("VINILO_GRABAR_STREAM", "http://icecast:8000/vinilo.flac")
    url = os.environ.get("VINILO_GRABAR_JELLYFIN_URL", "")
    clave_jf = os.environ.get("VINILO_GRABAR_JELLYFIN_KEY", "")
    jf_raiz = os.environ.get("VINILO_GRABAR_JELLYFIN_RAIZ", "/media/vinilos").rstrip("/")
    url_aviso = os.environ.get("VINILO_GRABAR_AVISO_URL", "")
    raiz_host = os.environ.get("VINILO_GRABAR_RAIZ_HOST", "/srv/vinilos")

    def avisar(ruta: Path) -> bool:
        return bool(url and clave_jf) and jellyfin.avisar(
            url, clave_jf, f"{jf_raiz}/{ruta.relative_to(raiz)}")

    deps = Deps(estado=lambda: _leer_json(estado / "vinilo.json"),
                reconocidas=lambda: _leer_registro(reconocidas),
                lector=lambda: LectorIcecast(stream),
                ediciones=musicbrainz.ediciones, portada=_portada, avisar=avisar,
                avisar_vuelta=(lambda t, m: aviso.enviar(url_aviso, t, m)) if url_aviso else None,
                letra=letras.buscar)
    grabador = Grabador(deps, raiz, control, datos, raiz_host)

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
        except (OSError, subprocess.CalledProcessError) as exc:
            # Disco lleno, permisos, ffmpeg…: se para el latido para que Monit avise.
            log(f"ERROR: {exc!r} — paro el latido para que avise Monit")
            sano.clear()
            grabador.toma = None
            grabador._desconectar(bloquear=False)
            time.sleep(30)


if __name__ == "__main__":                                   # pragma: no cover
    main()
