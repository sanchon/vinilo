"""Tests de grabador.py: el bucle entero con un stream simulado (sin red).

Un ``Guion`` hace de Icecast, de vinilo.json y del registro del reconocedor
(vinilo-reconocidas.jsonl) a la vez. Es una lista de tramos (segundos, tipo y
canción): «m» es música, «s» surco entre canciones (−50 dB) y «r» surco final
(−45 dB: «Sonando» para capturar.sh, silencio para el cortador). Cada tramo de
música con canción publica una línea en el registro a los 5 s, con offset 5,
como haría Shazam. El reloj avanza con lo que se lee y con ``dormir``.

La edición es sintética (canciones de 20 s): con las duraciones reales cada
test movería cientos de MB de audio. La identificación con datos reales ya
está en test_caras.py.
"""

import json
import math
import os
import random
import shutil
import struct
from datetime import datetime, timedelta, timezone

from mutagen.flac import FLAC

from grabar import grabador as g
from grabar.cortador import BYTES_POR_S

T0 = datetime(2026, 11, 29, 20, 0, tzinfo=timezone(timedelta(hours=1)))
RGID = "822d9247-6059-3716-b1f9-f7b95526f721"
OTRO = "11111111-2222-3333-4444-555555555555"
RECOPILATORIO = "99999999-8888-7777-6666-555555555555"
PRIMER_LP = "77777777-6666-5555-4444-333333333333"
LARGO = "44444444-3333-2222-1111-000000000000"      # canciones de 40 s: grupos revisables (≥30 s)
S = 20.0          # duración de cada canción
CARA_A = ["Uno", "Dos", "Tres", "Cuatro", "Cinco"]
CARA_B = ["Seis", "Siete", "Ocho", "Nueve", "Diez"]
PORTADA = b"\xff\xd8\xff\xe0portada"


def release(rid, caras, artista="Phil Collins", s=S):
    pistas = []
    for letra, titulos in caras.items():
        for k, t in enumerate(titulos, 1):
            pistas.append({"number": f"{letra}{k}", "title": t, "length": int(s * 1000),
                           "id": f"trk-{t}", "recording": {"id": f"rec-{t}"}})
    return {"id": rid, "title": "Disco", "artist-credit": [{"name": artista, "artist": {"id": "art"}}],
            "media": [{"format": '12" Vinyl', "position": 1, "tracks": pistas}]}


EDICIONES = {RGID: [release("lp-1", {"A": CARA_A, "B": CARA_B})],
             OTRO: [release("lp-2", {"A": ["Alfa", "Beta", "Gamma"]}, artista="Otro")],
             RECOPILATORIO: [release("lp-3", {"A": ["Tres", "Zeta"]}, artista="Varios")],
             PRIMER_LP: [release("lp-4", {"A": ["Dos", "Uno", "Omega"]})],
             LARGO: [release("lp-5", {"A": ["Norte", "Sur", "Este", "Oeste"]}, artista="Largo", s=40)]}


def _medio_s(db, ruido):
    rnd = random.Random(3)
    amp = 32768 * 10 ** (db / 20) * (math.sqrt(3) if ruido else math.sqrt(2))
    return b"".join(struct.pack("<hh", v, v) for v in
                    ((int(rnd.uniform(-amp, amp)) if ruido else int(amp * math.sin(2 * math.pi * i / 48)))
                     for i in range(24000)))


PCM = {"m": _medio_s(-20, False), "s": _medio_s(-50, True), "r": _medio_s(-45, True)}


def cancion(titulo, rgid=RGID, album="…But Seriously"):
    return {"cancion": titulo, "artista": "Phil Collins", "musicbrainz": rgid, "album": album,
            "ano": "1989", "portada": "https://x/cover.jpg"}


def cara(titulos, hueco=3, s=S, **kw):
    """Las canciones de una cara: s segundos de música cada una y, entre
    ellas, un hueco de surco (0 = encadenadas)."""
    tramos = []
    for k, t in enumerate(titulos):
        tramos.append((s, "m", cancion(t, **kw) if isinstance(t, str) else t))
        if hueco and k < len(titulos) - 1:
            tramos.append((hueco, "s", None))
    return tramos


class Guion:
    def __init__(self, tramos, emision="Activa"):
        self.datos, self.lineas, self.estados = b"", [], []
        for s, tipo, cn in tramos:
            inicio = len(self.datos)
            self.datos += PCM[tipo] * int(s * 2)
            if cn is not None:
                cuando = inicio / BYTES_POR_S + min(5.0, s / 2)
                self.lineas.append((int(cuando * BYTES_POR_S), dict(
                    cn, captura=(T0 + timedelta(seconds=cuando)).strftime("%Y-%m-%dT%H:%M:%S.%f%z"),
                    offset=min(5.0, s / 2) + cn.get("_mal", 0))))
            self.estados.append((inicio, "En silencio" if tipo == "s" else "Sonando"))
        self.pos, self.emision, self.lectores, self.abiertos = 0, emision, 0, 0
        self.pausa_en, self.paradas, self.sin_registro = None, [], False

    def ahora(self):
        return T0 + timedelta(seconds=self.pos / BYTES_POR_S)

    def dormir(self, s):
        self.pos = min(len(self.datos), self.pos + int(s * BYTES_POR_S) // 4 * 4)

    @property
    def fin(self):
        return self.pos >= len(self.datos)

    def estado(self):
        if self.fin or (self.pausa_en is not None and self.pos >= self.pausa_en):
            return {"estado": "Pausado", "emision": "Parada"}
        return {"estado": [e for p, e in self.estados if p <= self.pos][-1], "emision": self.emision}

    def reconocidas(self):
        return [] if self.sin_registro else [l for p, l in self.lineas if p <= self.pos]

    def lector(self):
        guion = self
        guion.lectores += 1
        guion.abiertos += 1

        class Lector:
            vivo = True

            def leer(self, n):
                if not self.vivo:
                    return b""
                limite = len(guion.datos) if guion.pausa_en is None else guion.pausa_en
                b = guion.datos[guion.pos:min(guion.pos + n, limite)]
                guion.pos += len(b)
                return b

            def parar(self):
                if self.vivo:
                    self.vivo = False
                    guion.abiertos -= 1
                    guion.paradas.append(guion.pos / BYTES_POR_S)

        return Lector()


def _error_al_instante(carpeta):
    (carpeta / "error.txt").write_text("revisor simulado: sin decisión\n")


class Mundo:
    """El grabador con un Guion. `revisor(carpeta)` hace de vinilo-revisor:
    se llama una vez por encargo nuevo, justo tras el paso que lo escribe, y
    puede dejar `decision.json`, `error.txt` o nada (None: nada). Por defecto
    falla al instante, así que se guarda la propuesta del algoritmo como antes.
    `adelanto` mueve el reloj (segundos) sin leer el stream."""

    def __init__(self, tmp_path, tramos, **kw):
        self.guion = Guion(tramos, **kw)
        self.raiz, self.control, self.datos = tmp_path / "vinilos", tmp_path / "control", \
            tmp_path / "datos"
        self.control.mkdir(exist_ok=True)
        self.revisor = _error_al_instante
        self.encargos_vistos = set()
        self.adelanto = 0.0
        self.niveles = []               # (flac, t) pedidos a nivel_min
        self.lineas, self.avisos, self.estados_json, self.vueltas = [], [], [], []
        self.webhook_ok = True
        self.letras = []                # (artista, título, álbum, segundos) pedidas a LrcLib
        self.en_fondo = False           # ¿se está ejecutando algo «en segundo plano»?
        self.eds_en_toma = []           # llamadas a ediciones con la toma abierta y fuera del fondo

        def ediciones(rgid):
            if self.grabador.toma is not None and not self.en_fondo:
                self.eds_en_toma.append(rgid)
            return EDICIONES[rgid]

        def fondo(f):
            self.en_fondo = True
            try:
                f()
            finally:
                self.en_fondo = False
        deps = g.Deps(estado=self.guion.estado, reconocidas=self.guion.reconocidas,
                      lector=self.guion.lector, ediciones=ediciones, en_segundo_plano=fondo,
                      portada=lambda url: PORTADA,
                      avisar=lambda ruta: self.avisos.append(ruta) or True,
                      ahora=self.ahora, dormir=self.guion.dormir, log=self.lineas.append,
                      avisar_vuelta=self._vuelta, letra=self._letra, nivel_min=self._nivel_min)
        self.grabador = g.Grabador(deps, self.raiz, self.control, self.datos)
        paso = self.grabador.paso

        def paso_y_revisor():
            paso()
            self._revisar()
        self.grabador.paso = paso_y_revisor
        self.grabador.arrancar()

    def ahora(self):
        return self.guion.ahora() + timedelta(seconds=self.adelanto)

    def _nivel_min(self, flac, t):
        self.niveles.append((flac, t))
        return g.nivel_min(flac, t)         # el de producción, con ffmpeg sobre la toma

    def _revisar(self):
        rev = self.raiz / ".revision"
        for c in sorted(rev.iterdir()) if rev.exists() else []:
            if c.name not in self.encargos_vistos and (c / "encargo.json").exists():
                self.encargos_vistos.add(c.name)
                if self.revisor:
                    self.revisor(c)

    def _letra(self, artista, titulo, album, segundos):
        self.letras.append((artista, titulo, album, segundos))
        return None if titulo == "Tres" else (f"[00:01.00] {titulo}", ".lrc")

    def _vuelta(self, titulo, mensaje):
        self.vueltas.append((self.guion.pos / BYTES_POR_S, titulo, mensaje))
        return self.webhook_ok

    def correr(self, extra=5):
        for _ in range(200000):
            self.grabador.paso()
            ruta = self.datos / "estado" / "estado.json"
            if ruta.exists():
                e = json.loads(ruta.read_text())
                if not self.estados_json or self.estados_json[-1] != e:
                    self.estados_json.append(e)
            if self.guion.fin and self.guion.abiertos == 0:
                extra -= 1
                if extra < 0:
                    return self
        raise AssertionError("el bucle no termina")

    def log(self, texto):
        return [l for l in self.lineas if texto in l]

    @property
    def album(self):
        return self.raiz / "Phil Collins" / "…But Seriously (1989)"

    def ficheros(self, d=None):
        return sorted(p.name for p in (d or self.album).glob("*.flac"))


def test_cara_con_huecos_guarda_cada_cancion(tmp_path):
    m = Mundo(tmp_path, [(5, "s", None)] + cara(CARA_A) + [(50, "s", None)]).correr()
    assert m.ficheros() == ["01 Uno.flac", "02 Dos.flac", "03 Tres.flac", "04 Cuatro.flac",
                            "05 Cinco.flac"]
    f = FLAC(str(m.album / "03 Tres.flac"))
    assert f["title"] == ["Tres"] and f["tracknumber"] == ["3"] and f["album"] == ["…But Seriously (vinilo)"]
    assert abs(f.info.length - (S + 3)) < 1.5          # la canción y medio hueco a cada lado
    assert len(m.avisos) == 5 and m.log("toma cerrada: 5 guardadas")
    assert not list((m.raiz / ".trabajo").iterdir())


def test_vuelta_rapida_y_lenta(tmp_path):
    for nombre, vuelta in (("rapida", 20), ("lenta", 90)):
        d = tmp_path / nombre
        d.mkdir()
        m = Mundo(d, cara(CARA_A) + [(vuelta, "s", None)] + cara(CARA_B) + [(50, "s", None)]).correr()
        assert m.ficheros() == [f"{n:02d} {t}.flac" for n, t in enumerate(CARA_A + CARA_B, 1)], nombre


def test_cara_sin_silencios(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A, hueco=0) + [(50, "s", None)]).correr()
    assert m.ficheros() == ["01 Cara A.flac"]
    assert "A5 Cinco" in FLAC(str(m.album / "01 Cara A.flac"))["comment"][0]


def test_aguja_levantada(tmp_path):
    tramos = cara(CARA_A[:4]) + [(3, "s", None), (8, "m", cancion("Cinco")), (50, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    assert m.ficheros() == ["01 Uno.flac", "02 Dos.flac", "03 Tres.flac", "04 Cuatro.flac"]
    assert m.log("A5 Cinco") and m.log("a medias")


def test_corte_del_stream_a_media_cancion(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(50, "s", None)])
    m.guion.pausa_en = int((2 * (S + 3) + 10) * BYTES_POR_S)     # a mitad de «Tres»
    m.correr()
    assert m.ficheros() == ["01 Uno.flac", "02 Dos.flac"]


def test_cancion_repetida_en_la_toma(tmp_path):
    # Se vuelve atrás con la aguja: «Dos» suena dos veces. Se guarda una vez.
    tramos = cara(["Uno", "Dos"]) + [(3, "s", None)] + cara(["Dos", "Tres"]) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    assert m.ficheros() == ["01 Uno.flac", "02 Dos.flac", "03 Tres.flac"]
    assert m.log("ya grabada")


def test_linea_suelta_de_otro_disco_no_parte(tmp_path):
    # Shazam atribuye «Tres» a un recopilatorio que también la tiene: es un
    # falso positivo en medio del disco, no un cambio de disco.
    titulos = CARA_A[:2] + [cancion("Tres", rgid=RECOPILATORIO, album="Éxitos")] + CARA_A[3:]
    m = Mundo(tmp_path, cara(titulos) + [(50, "s", None)]).correr()
    assert len(m.ficheros()) == 5
    assert not (m.raiz / "Varios").exists()


def test_primeras_canciones_atribuidas_a_otro_disco(tmp_path):
    # The Immaculate Collection, 2026-12-08: el reconocedor dio las primeras
    # canciones de la cara A como del primer LP (que también las tiene) hasta
    # acertar con el disco. Son del disco que vino después.
    titulos = [cancion(t, rgid=PRIMER_LP, album="Primer LP") for t in CARA_A[:2]] + CARA_A[2:]
    m = Mundo(tmp_path, cara(titulos) + [(50, "s", None)]).correr()
    assert len(m.ficheros()) == 5
    assert not (m.raiz / "Phil Collins" / "Primer LP (1989)").exists()


def test_cambio_de_disco_en_la_toma(tmp_path):
    otro = cara(["Alfa", "Beta", "Gamma"], rgid=OTRO, album="Otro disco")
    m = Mundo(tmp_path, cara(CARA_A[:3]) + [(12, "s", None)] + otro + [(50, "s", None)]).correr()
    assert m.ficheros() == ["01 Uno.flac", "02 Dos.flac", "03 Tres.flac"]
    assert m.ficheros(m.raiz / "Otro" / "Otro disco (1989)") == \
        ["01 Alfa.flac", "02 Beta.flac", "03 Gamma.flac"]


def test_registro_ausente_es_desconocido(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A[:2]) + [(50, "s", None)])
    m.guion.sin_registro = True
    m.correr()
    guardadas = list((m.raiz / "Vinilo desconocido").glob("*/*.flac"))
    assert len(guardadas) == 1 and not m.album.exists()
    assert abs(FLAC(str(guardadas[0])).info.length - (2 * S + 3 + 2)) < 1.5


def test_segunda_escucha_completa_el_album(tmp_path):
    tramos = cara(CARA_A) + [(50, "s", None), (5, "r", None)] + cara(CARA_B) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    assert m.ficheros() == [f"{n:02d} {t}.flac" for n, t in enumerate(CARA_A + CARA_B, 1)]
    assert len(m.log("toma cerrada")) == 2


def _regrabar(m, edad_h=0):
    f = m.control / "regrabar"
    f.write_text(RGID)
    t = (T0 - timedelta(hours=edad_h)).timestamp()
    os.utime(f, (t, t))


def test_regrabar_sustituye(tmp_path):
    tramos = cara(CARA_A[:2]) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos + tramos)
    while not m.log("toma cerrada"):
        m.grabador.paso()
    antes = (m.album / "01 Uno.flac").stat().st_mtime_ns
    _regrabar(m)
    m.correr()
    assert m.log("sustituida") and not (m.control / "regrabar").exists()
    assert (m.album / "01 Uno.flac").stat().st_mtime_ns != antes


def test_segunda_escucha_sin_regrabar_no_graba(tmp_path):
    tramos = cara(CARA_A[:2]) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos + tramos).correr()
    assert len(m.log("ya grabada")) == 2 and len(m.avisos) == 2


def test_tomas_se_borran_a_los_7_dias(tmp_path):
    tomas = tmp_path / "vinilos" / ".tomas"
    tomas.mkdir(parents=True)
    for nombre, dias in (("vieja", 8), ("nueva", 6)):
        for ext in (".flac", ".json"):
            f = tomas / f"{nombre}{ext}"
            f.write_bytes(b"x")
            t = (T0 - timedelta(days=dias)).timestamp()
            os.utime(f, (t, t))
    Mundo(tmp_path, [(1, "s", None)])
    assert sorted(p.name for p in tomas.iterdir()) == ["nueva.flac", "nueva.json"]


def test_la_toma_se_conserva_con_sus_silencios(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A[:2]) + [(50, "s", None)]).correr()
    metas = list((m.raiz / ".tomas").glob("*.json"))
    assert len(metas) == 1 and metas[0].with_suffix(".flac").exists()
    meta = json.loads(metas[0].read_text())
    assert meta["motivo"] == "silencio" and len(meta["silencios"]) >= 1 and meta["inicio"]


def test_proponer_no_escribe_nada(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(50, "s", None)]).correr()
    meta_ruta = next((m.raiz / ".tomas").glob("*.json"))
    meta = json.loads(meta_ruta.read_text())
    toma = {"nombre": meta_ruta.stem, "flac": meta_ruta.with_suffix(".flac")}
    shutil.rmtree(m.raiz / "Phil Collins")           # como si el álbum aún no existiera
    avisos = len(m.avisos)
    segmentos = m.grabador._proponer(toma, g._epoch(meta["inicio"]), meta["duracion"],
                                     meta["silencios"])
    assert len(segmentos) == 1 and len(segmentos[0]["grupos"]) == 5
    assert all(gr.guardar for gr in segmentos[0]["grupos"])
    assert {"w0", "w1"} <= set(segmentos[0])
    assert sorted(p.name for p in m.raiz.iterdir()) == [".revision", ".tomas", ".trabajo"]
    assert not list((m.raiz / ".trabajo").iterdir()) and len(m.avisos) == avisos


def test_se_desconecta_al_cerrar(tmp_path):
    tramos = cara(CARA_A[:2]) + [(120, "s", None)] + cara(CARA_B[:2]) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    while not m.log("toma cerrada"):
        m.grabador.paso()
    assert m.guion.abiertos == 0
    lectores = m.guion.lectores
    for _ in range(20):
        m.grabador.paso()
    assert m.guion.abiertos == 0 and m.guion.lectores == lectores
    m.correr()
    assert m.guion.lectores == lectores + 1 and "07 Siete.flac" in m.ficheros()


def test_surco_final_no_reconecta_hasta_levantar_la_aguja(tmp_path):
    tramos = cara(CARA_A[:2]) + [(120, "r", None), (10, "s", None)] + cara(CARA_B[:2]) + \
        [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    while not m.log("toma cerrada"):
        m.grabador.paso()
    for _ in range(30):
        m.grabador.paso()
    assert m.guion.lectores == 1
    m.correr()
    assert m.guion.lectores == 2 and "06 Seis.flac" in m.ficheros()


def test_sin_musica_no_retiene_al_capturador(tmp_path):
    m = Mundo(tmp_path, [(300, "s", None)]).correr()
    assert m.guion.abiertos == 0 and m.guion.lectores == 1
    assert abs(m.guion.paradas[0] - g.INACTIVO_S) < 1


def test_estado_json(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A[:3]) + [(50, "s", None)]).correr()
    grabando = [e for e in m.estados_json if e["grabando"]]
    assert grabando and grabando[-1]["grabando"]["album"] == "…But Seriously"
    final = m.estados_json[-1]
    assert final["grabando"] is None
    assert final["ultimo"] == {"rgid": RGID, "artista": "Phil Collins", "album": "…But Seriously"}
    u = final["ultima_toma"]
    assert (u["album"], u["guardadas"], u["descartadas"], u["sin_corte"], u["resultado"]) == \
        ("…But Seriously", 3, 0, 0, "guardada")
    assert final["actualizado"]


def test_arranque_vacia_trabajo(tmp_path):
    (tmp_path / "vinilos" / ".trabajo").mkdir(parents=True)
    (tmp_path / "vinilos" / ".trabajo" / "viejo.flac").write_bytes(b"x")
    m = Mundo(tmp_path, [(1, "s", None)])
    assert not list((m.raiz / ".trabajo").iterdir())


# --- Aviso para darle la vuelta -------------------------------------------------

def _fin_musica(tramos):
    return sum(t[0] for t in tramos)


def test_aviso_al_acabar_la_cara(tmp_path):
    tramos = cara(CARA_A)
    m = Mundo(tmp_path, tramos + [(60, "s", None)]).correr()
    assert len(m.vueltas) == 1
    cuando, titulo, mensaje = m.vueltas[0]
    assert (titulo, mensaje) == ("Vinilo", "Se ha acabado la cara A de …But Seriously: dale la vuelta")
    assert 9 <= cuando - _fin_musica(tramos) <= 12          # a los 10 s de silencio


def test_aviso_de_la_ultima_cara(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(20, "s", None)] + cara(CARA_B) + [(60, "s", None)]).correr()
    assert [v[2] for v in m.vueltas] == [
        "Se ha acabado la cara A de …But Seriously: dale la vuelta",
        "Se ha acabado …But Seriously (cara B)"]


def test_sin_aviso_a_media_cara(tmp_path):
    # Aguja levantada en «Tres»: el silencio cae lejos del fin de la cara.
    tramos = cara(CARA_A[:2]) + [(3, "s", None), (8, "m", cancion("Tres")), (60, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    assert m.vueltas == []


def test_un_aviso_por_cara(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(40, "s", None)] + cara(CARA_B[:1]) + [(60, "s", None)])
    m.correr()
    assert sum("cara A" in v[2] for v in m.vueltas) == 1


def test_aviso_disco_desconocido_al_cerrar(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A[:2]) + [(60, "s", None)])
    m.guion.sin_registro = True
    m.correr()
    assert [v[1:] for v in m.vueltas] == [("Vinilo", "El disco se ha parado")]


def test_webhook_caido_no_para_la_grabacion(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(60, "s", None)])
    m.webhook_ok = False
    m.correr()
    assert len(m.ficheros()) == 5 and m.log("aviso de dar la vuelta fallido")


def test_musicbrainz_nunca_frena_la_lectura(tmp_path):
    # Con la toma abierta no se puede esperar a MusicBrainz: Icecast echa al
    # oyente que deja de leer (~4 s de cola). Las ediciones se piden en segundo
    # plano en cuanto aparece el disco, y el aviso usa solo lo ya traído.
    m = Mundo(tmp_path, cara(CARA_A) + [(20, "s", None)] + cara(CARA_B) + [(60, "s", None)]).correr()
    assert m.eds_en_toma == []
    assert len(m.vueltas) == 2 and len(m.ficheros()) == 10


def test_offset_equivocado_tras_la_vuelta(tmp_path):
    # Shazam da para B1 un inicio 12 s tarde (…But Seriously, 2026-11-29):
    # aun así se corta en la vuelta y no se juntan A5 y B1.
    b = cara(CARA_B)
    b[0] = (b[0][0], "m", dict(b[0][2], _mal=-12))
    m = Mundo(tmp_path, cara(CARA_A) + [(30, "s", None)] + b + [(50, "s", None)]).correr()
    assert m.ficheros() == [f"{n:02d} {t}.flac" for n, t in enumerate(CARA_A + CARA_B, 1)]


def test_letras_junto_a_cada_cancion(tmp_path):
    m = Mundo(tmp_path, [(5, "s", None)] + cara(CARA_A[:3]) + [(5, "s", None)]
              + cara(CARA_A[3:], hueco=0) + [(50, "s", None)]).correr()
    lrc = sorted(p.name for p in m.album.glob("*.lrc"))
    assert lrc == ["01 Uno.lrc", "02 Dos.lrc"]          # Tres no tiene; Cuatro y Cinco van juntas
    assert (m.album / "01 Uno.lrc").read_text() == "[00:01.00] Uno"
    assert ("Phil Collins", "Uno", "…But Seriously", S) in m.letras   # con la duración de MusicBrainz
    assert not [l for l in m.letras if l[1] in ("Cuatro", "Cinco")]


# --- Revisión de pi (diseño 2026-12-08, vinilo-revisor) ------------------------

def _largo(t):
    return cancion(t, rgid=LARGO, album="Largo")


# Sur y Este separadas por medio segundo de surco: no llega a silencio de la
# toma (≥1 s), así que el algoritmo las junta; con ventana fina sí se ve.
TRAMOS_LARGO = [(5, "s", None), (40, "m", _largo("Norte")), (3, "s", None), (40, "m", _largo("Sur")),
                (0.5, "s", None), (40, "m", _largo("Este")), (3, "s", None),
                (40, "m", _largo("Oeste")), (50, "s", None)]
HUECO_SUR_ESTE = 5 + 40 + 3 + 40 + 0.25        # segundo del stream


def _album_largo(m):
    return m.raiz / "Largo" / "Largo (1989)"


def _encargos(m):
    rev = m.raiz / ".revision"
    return sorted(rev.iterdir()) if rev.exists() else []


def _encargo(m, n=0):
    carpeta = _encargos(m)[n]
    return carpeta, json.loads((carpeta / "encargo.json").read_text())


def _segundo_de_toma(enc, segundo_stream):
    return segundo_stream - (datetime.fromisoformat(enc["inicio"]) - T0).total_seconds()


def _decision(enc, grupos=None, nota=None):
    """La propuesta del encargo como decisión de pi (o con otros grupos)."""
    discos = []
    for p in enc["propuesta"]:
        gs = grupos if grupos is not None else [
            {k: gr[k] for k in ("posiciones", "inicio", "fin", "confianza")}
            for gr in p["grupos"] if gr["guardar"]]
        if nota:
            gs = [dict(gr, nota=nota) for gr in gs]
        discos.append({"rgid": p["rgid"], "release_id": p["release_id"], "inicio": p["inicio"],
                       "fin": p["fin"], "grupos": gs})
    return {"resumen": "revisado en el test", "discos": discos}


def _escribir_decision(carpeta, decision):
    (carpeta / "decision.json").write_text(json.dumps(decision, ensure_ascii=False))


def _estado(m):
    return json.loads((m.datos / "estado" / "estado.json").read_text())


def _pistas(d):
    return json.loads((d / ".vinilo-grabar.json").read_text())["pistas"]


def test_decision_revisada_se_guarda(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    m.correr()
    assert not _album_largo(m).exists()               # nada guardado sin la decisión
    carpeta, enc = _encargo(m)
    assert [gr["posiciones"] for gr in enc["propuesta"][0]["grupos"]] == [["A1"], ["A2", "A3"], ["A4"]]
    sur_este = enc["propuesta"][0]["grupos"][1]
    hueco = _segundo_de_toma(enc, HUECO_SUR_ESTE)
    grupos = [{k: gr[k] for k in ("posiciones", "inicio", "fin", "confianza")}
              for gr in enc["propuesta"][0]["grupos"]]
    grupos[1:2] = [{"posiciones": ["A2"], "inicio": sur_este["inicio"], "fin": hueco, "confianza": "alta"},
                   {"posiciones": ["A3"], "inicio": hueco, "fin": sur_este["fin"], "confianza": "alta",
                    "nota": "Discogs: 3:57"}]
    _escribir_decision(carpeta, _decision(enc, grupos))
    m.correr()
    assert m.ficheros(_album_largo(m)) == ["01 Norte.flac", "02 Sur.flac", "03 Este.flac",
                                           "04 Oeste.flac"]
    pistas = _pistas(_album_largo(m))
    assert {p["revision"] for p in pistas.values()} == {"pi"}
    assert pistas["A3"]["nota"] == "Discogs: 3:57" and pistas["A2"]["nota"] == ""
    assert m.log("A3 Este: ") and m.log("A3 Este: ")[0].endswith("→ guardada (Discogs: 3:57)")
    assert m.log("toma cerrada: 4 guardadas") and m.log("(revisado por pi)")
    assert m.niveles and all(f.name == f"{enc['toma']}.flac" for f, _ in m.niveles)
    assert (carpeta / "guardado").exists()
    e = _estado(m)
    assert e["ultima_toma"]["revisada"] is True and e["ultima_toma"]["motivo_sin_revisar"] == ""
    assert e["revision"] == {"pendientes": 0, "fallidas_seguidas": 0}


def test_sin_decision_a_los_15_min_guarda_la_propuesta(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    m.correr()
    m.adelanto = g.ESPERA_REVISION_S - 60
    m.correr()
    assert not _album_largo(m).exists()
    assert _estado(m)["revision"]["pendientes"] == 1
    m.adelanto = g.ESPERA_REVISION_S + 1
    m.correr()
    assert m.ficheros(_album_largo(m)) == ["01 Norte.flac", "02 Sur _ Este.flac", "04 Oeste.flac"]
    assert {p["revision"] for p in _pistas(_album_largo(m)).values()} == {"algoritmo"}
    assert m.log("toma cerrada: 3 guardadas") and \
        m.log("(sin revisar: el revisor no respondió en 15 min)")
    e = _estado(m)
    assert e["revision"] == {"pendientes": 0, "fallidas_seguidas": 1}
    assert e["ultima_toma"]["revisada"] is False
    assert e["ultima_toma"]["motivo_sin_revisar"] == "el revisor no respondió en 15 min"


def test_error_del_revisor_guarda_la_propuesta(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = lambda c: (c / "error.txt").write_text("pi no responde (HTTP 502)\nmás detalle\n")
    m.correr()
    assert m.ficheros(_album_largo(m)) == ["01 Norte.flac", "02 Sur _ Este.flac", "04 Oeste.flac"]
    assert m.log("(sin revisar: el revisor falló: pi no responde (HTTP 502))")
    assert _estado(m)["revision"]["fallidas_seguidas"] == 1


def test_decision_no_valida_guarda_la_propuesta(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    grupos = [{k: gr[k] for k in ("posiciones", "inicio", "fin", "confianza")}
              for gr in enc["propuesta"][0]["grupos"]]
    sur_este = grupos[1]
    medio = _segundo_de_toma(enc, HUECO_SUR_ESTE - 10)     # en plena música de Sur
    grupos[1:2] = [dict(sur_este, posiciones=["A2"], fin=medio),
                   dict(sur_este, posiciones=["A3"], inicio=medio)]
    _escribir_decision(carpeta, _decision(enc, grupos))
    m.correr()
    assert m.ficheros(_album_largo(m)) == ["01 Norte.flac", "02 Sur _ Este.flac", "04 Oeste.flac"]
    rechazo = m.log("(sin revisar: A2: corte en el segundo")
    assert rechazo and "en plena música" in rechazo[0]
    assert {p["revision"] for p in _pistas(_album_largo(m)).values()} == {"algoritmo"}


def test_no_guarda_mientras_esta_conectado(tmp_path):
    # La decisión de la primera toma llega con la segunda sonando: nada se
    # guarda hasta cerrar la segunda, y el stream se lee sin cortes.
    tramos = cara(CARA_A, hueco=0) + [(50, "s", None), (5, "r", None)] + \
        cara(CARA_B, hueco=0) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    m.revisor = None
    while len(m.log("empieza una toma")) < 2:
        m.grabador.paso()
    carpeta, enc = _encargo(m)
    _escribir_decision(carpeta, _decision(enc, nota="como la propuesta"))
    while m.grabador.toma is not None:
        m.grabador.paso()
        assert not m.album.exists() and not (carpeta / "guardado").exists()
    assert m.guion.paradas and len(m.guion.paradas) == 2   # una por cierre, ninguna más
    _error_al_instante(_encargos(m)[1])
    m.correr()
    assert m.ficheros() == ["01 Cara A.flac", "06 Cara B.flac"]
    pistas = _pistas(m.album)
    assert pistas["A1"]["revision"] == "pi" and pistas["B1"]["revision"] == "algoritmo"
    assert len(m.guion.paradas) == 2 and m.guion.lectores == 2


def test_dos_tomas_pendientes_en_orden(tmp_path):
    tramos = cara(CARA_A, hueco=0) + [(50, "s", None), (5, "r", None)] + \
        cara(CARA_B, hueco=0) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    m.revisor = None
    m.correr()
    assert len(_encargos(m)) == 2 and _estado(m)["revision"]["pendientes"] == 2
    primera, enc1 = _encargo(m, 0)
    segunda, enc2 = _encargo(m, 1)
    _escribir_decision(segunda, _decision(enc2, nota="segunda"))     # la segunda llega antes
    m.correr()
    assert not m.album.exists()                       # en orden: espera a la primera
    _escribir_decision(primera, _decision(enc1, nota="primera"))
    m.correr()
    assert m.ficheros() == ["01 Cara A.flac", "06 Cara B.flac"]
    cerradas = m.log("toma cerrada")
    assert len(cerradas) == 2 and all("(revisado por pi)" in l for l in cerradas)
    assert m.log("A1 Uno (+4)")[0] and \
        m.lineas.index(m.log("A1 Uno (+4)")[0]) < m.lineas.index(m.log("B1 Seis (+4)")[0])
    assert (_pistas(m.album)["A1"]["nota"], _pistas(m.album)["B1"]["nota"]) == ("primera", "segunda")
    assert _estado(m)["revision"]["pendientes"] == 0


def test_decision_a_medias_espera(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A, hueco=0) + [(50, "s", None)])
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    texto = json.dumps(_decision(enc))
    (carpeta / "decision.json").write_text(texto[:len(texto) // 2])
    m.correr()
    assert not m.album.exists() and _estado(m)["revision"]["pendientes"] == 1
    (carpeta / "decision.json").write_text(texto)
    m.correr()
    assert m.ficheros() == ["01 Cara A.flac"] and m.log("(revisado por pi)")


def test_arranque_retoma_encargo(tmp_path):
    tramos = cara(CARA_A, hueco=0) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    _escribir_decision(carpeta, _decision(enc, nota="tras reiniciar"))
    # El grabador se reinicia: otro proceso, con el registro ya escrito.
    m2 = Mundo(tmp_path, tramos)
    m2.guion.pos = len(m2.guion.datos)
    assert _estado(m2)["revision"]["pendientes"] == 1
    m2.correr()
    assert m2.ficheros() == ["01 Cara A.flac"]
    assert _pistas(m2.album)["A1"] ["revision"] == "pi" and m2.log("(revisado por pi)")
    assert (carpeta / "guardado").exists()
    m3 = Mundo(tmp_path, tramos)                      # ya guardado: no se retoma
    assert _estado(m3)["revision"]["pendientes"] == 0


def test_arranque_con_plazo_vencido_guarda_lo_suyo(tmp_path):
    tramos = cara(CARA_A, hueco=0) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    m.revisor = None
    m.correr()
    m2 = Mundo(tmp_path, tramos)
    m2.revisor = None
    m2.guion.pos = len(m2.guion.datos)
    m2.adelanto = g.ESPERA_REVISION_S
    m2.correr()
    assert m2.ficheros() == ["01 Cara A.flac"] and m2.log("sin revisar: el revisor no respondió")


def test_encargo_sin_toma_se_descarta(tmp_path):
    carpeta = tmp_path / "vinilos" / ".revision" / "1796000000000"
    carpeta.mkdir(parents=True)
    (carpeta / "encargo.json").write_text(json.dumps({
        "version": 1, "toma": "1796000000000", "flac": "/srv/vinilos/.tomas/1796000000000.flac",
        "inicio": "2026-11-20T10:00:00+01:00", "duracion": 100.0, "silencios": [],
        "motivo": "silencio", "reconocidas": [], "propuesta": [], "albumes": {}}))
    m = Mundo(tmp_path, cara(CARA_A[:2]) + [(50, "s", None)])
    assert m.log("encargo 1796000000000 sin toma (borrada): lo descarto")
    assert (carpeta / "guardado").exists() and _estado(m)["revision"]["pendientes"] == 0
    m.correr()
    assert m.ficheros() == ["01 Uno.flac", "02 Dos.flac"]


def test_disco_desconocido_no_encarga(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A[:2]) + [(50, "s", None)])
    m.guion.sin_registro = True          # ninguna línea reconocida
    m.revisor = None
    m.correr()
    assert _encargos(m) == []
    assert len(list((m.raiz / "Vinilo desconocido").glob("*/*.flac"))) == 1
    assert m.log("toma cerrada") and not m.log("sin revisar") and not m.log("revisado")
    assert m.vueltas and m.vueltas[0][2] == "El disco se ha parado"
    assert _estado(m)["revision"] == {"pendientes": 0, "fallidas_seguidas": 0}


def test_fallidas_seguidas_vuelve_a_cero(tmp_path):
    tramos = cara(CARA_A[:2], hueco=0) + [(50, "s", None), (5, "r", None)]
    tramos = tramos + tramos + tramos[:-1]
    m = Mundo(tmp_path, tramos)
    revisiones = iter(["error", "error", "pi"])

    def revisor(c):
        if next(revisiones) == "error":
            _error_al_instante(c)
        else:
            _escribir_decision(c, _decision(json.loads((c / "encargo.json").read_text())))
    m.revisor = revisor
    fallidas = []
    for _ in range(200000):
        m.grabador.paso()
        cerradas = len(m.log("toma cerrada"))
        if cerradas > len(fallidas):
            fallidas.append(_estado(m)["revision"]["fallidas_seguidas"])
        if cerradas == 3:
            break
    assert fallidas == [1, 2, 0]


def test_revision_se_borra_a_los_7_dias(tmp_path):
    rev = tmp_path / "vinilos" / ".revision"
    for nombre, dias in (("vieja", 8), ("nueva", 6)):
        (rev / nombre).mkdir(parents=True)
        (rev / nombre / "encargo.json").write_text("{}")
        (rev / nombre / "guardado").write_text("")
        t = (T0 - timedelta(days=dias)).timestamp()
        os.utime(rev / nombre, (t, t))
    Mundo(tmp_path, [(1, "s", None)])
    assert sorted(p.name for p in rev.iterdir()) == ["nueva"]


def test_nivel_min_con_ffmpeg(tmp_path):
    # La toma de un Guion: música a −20 dB con medio segundo de surco a −50.
    m = Mundo(tmp_path, [(5, "m", None), (0.5, "s", None), (5, "m", None), (50, "s", None)]).correr()
    flac = next((m.raiz / ".tomas").glob("*.flac"))
    # La toma empieza 0 s después del stream (la música ya sonaba).
    assert g.nivel_min(flac, 5.25) < -45
    assert g.nivel_min(flac, 2.5) > -25
    assert g.nivel_min(flac, 0.2) > -25                  # cerca del principio no falla


def test_toma_borrada_mientras_espera(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A, hueco=0) + [(50, "s", None)])
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    (m.raiz / ".tomas" / f"{enc['toma']}.flac").unlink()
    _error_al_instante(carpeta)
    m.correr()
    assert m.log(f"encargo {enc['toma']} sin toma (borrada): lo descarto")
    assert (carpeta / "guardado").exists() and not m.album.exists()
    assert _estado(m)["revision"]["pendientes"] == 0


def test_fallidas_seguidas_sobreviven_al_reinicio(tmp_path):
    estado = tmp_path / "datos" / "estado"
    estado.mkdir(parents=True)
    (estado / "estado.json").write_text(json.dumps({"revision": {"pendientes": 0,
                                                                 "fallidas_seguidas": 2}}))
    m = Mundo(tmp_path, cara(CARA_A, hueco=0) + [(50, "s", None)])
    assert _estado(m)["revision"]["fallidas_seguidas"] == 2
    m.correr()
    assert _estado(m)["revision"]["fallidas_seguidas"] == 3


def _pasos_como_main(m, hasta, n=200000):
    """Como el bucle de main(): un OSError no para el servicio. Devuelve cuántos hubo."""
    errores = 0
    for _ in range(n):
        try:
            m.grabador.paso()
        except OSError:
            errores += 1
            m.grabador.toma = None
            m.grabador._desconectar(bloquear=False)
        if hasta():
            return errores
    raise AssertionError("el bucle no termina")


def test_toma_que_no_se_guarda_no_atasca_la_cola(tmp_path):
    tramos = cara(CARA_A, hueco=0) + [(50, "s", None), (5, "r", None)] + \
        cara(CARA_B, hueco=0) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    m.revisor = None
    m.correr()
    primera, enc1 = _encargo(m, 0)
    segunda, _ = _encargo(m, 1)
    extraer = m.grabador.d.extraer

    def extraer_roto(toma, inicio, fin, destino):
        if toma.stem == enc1["toma"]:
            raise OSError("disco lleno (simulado)")
        extraer(toma, inicio, fin, destino)
    m.grabador.d.extraer = extraer_roto
    _error_al_instante(primera)
    _error_al_instante(segunda)
    errores = _pasos_como_main(m, lambda: (segunda / "guardado").exists())
    assert errores == 3 and (primera / "intentos").read_text().strip() == "3"
    assert len(m.log(f"no consigo guardar la toma {enc1['toma']} (intento")) == 2
    assert m.log(f"no consigo guardar la toma {enc1['toma']} tras 3 intentos: OSError(")
    assert m.log("la dejo en .tomas 7 días para rehacerla a mano")
    assert (primera / "guardado").exists() and (m.raiz / ".tomas" / f"{enc1['toma']}.flac").exists()
    assert m.ficheros() == ["06 Cara B.flac"]
    assert _estado(m)["revision"] == {"pendientes": 0, "fallidas_seguidas": 2}


def test_intentos_sobreviven_al_reinicio(tmp_path):
    tramos = cara(CARA_A, hueco=0) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    (carpeta / "intentos").write_text("2\n")          # dos intentos de un proceso anterior
    _error_al_instante(carpeta)
    m2 = Mundo(tmp_path, tramos)
    m2.guion.pos = len(m2.guion.datos)

    def extraer_roto(*a):
        raise OSError("ffmpeg (simulado)")
    m2.grabador.d.extraer = extraer_roto
    assert _pasos_como_main(m2, lambda: (carpeta / "guardado").exists()) == 1
    assert m2.log("tras 3 intentos")


def test_un_error_raro_al_guardar_no_mata_el_bucle(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A, hueco=0) + [(50, "s", None)])

    def extraer_raro(*a):
        raise TypeError("dato raro (simulado)")
    m.grabador.d.extraer = extraer_raro
    m.correr()                                        # paso() nunca lanza
    carpeta, enc = _encargo(m)
    assert (carpeta / "guardado").exists() and m.log("tras 3 intentos: TypeError(")
    e = _estado(m)
    assert e["revision"] == {"pendientes": 0, "fallidas_seguidas": 1}
    assert e["ultima_toma"]["resultado"] == "error" and e["ultima_toma"]["revisada"] is False
    assert "dato raro" in e["ultima_toma"]["motivo_sin_revisar"]


def test_encargo_viejo_sin_guardar_se_retoma_y_no_se_borra_en_silencio(tmp_path):
    tramos = cara(CARA_A, hueco=0) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    _error_al_instante(carpeta)
    viejo = (T0 - timedelta(days=8)).timestamp()
    for f in [carpeta, *(m.raiz / ".tomas").iterdir()]:
        os.utime(f, (viejo, viejo))
    m2 = Mundo(tmp_path, tramos)
    assert m2.log(f"encargo {enc['toma']} pendiente: lo retomo")
    assert carpeta.exists() and (m.raiz / ".tomas" / f"{enc['toma']}.flac").exists()
    m2.guion.pos = len(m2.guion.datos)
    m2.correr()
    assert m2.ficheros() == ["01 Cara A.flac"] and m2.log("sin revisar: el revisor falló")


def test_intentos_sin_poder_escribirlos(tmp_path, monkeypatch):
    # Disco lleno: tampoco se puede escribir `intentos`. La cuenta en memoria
    # basta para soltar la toma a los 3 intentos y seguir con la siguiente.
    tramos = cara(CARA_A, hueco=0) + [(50, "s", None), (5, "r", None)] + \
        cara(CARA_B, hueco=0) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    m.revisor = None
    m.correr()
    primera, enc1 = _encargo(m, 0)
    segunda, _ = _encargo(m, 1)
    escribir = g.Path.write_text

    def write_text(self, *a, **kw):
        if self.name == "intentos":
            raise OSError(28, "No space left on device (simulado)")
        return escribir(self, *a, **kw)
    monkeypatch.setattr(g.Path, "write_text", write_text)
    extraer = m.grabador.d.extraer

    def extraer_roto(toma, inicio, fin, destino):
        if toma.stem == enc1["toma"]:
            raise OSError(28, "No space left on device (simulado)")
        extraer(toma, inicio, fin, destino)
    m.grabador.d.extraer = extraer_roto
    _error_al_instante(primera)
    _error_al_instante(segunda)
    assert _pasos_como_main(m, lambda: (segunda / "guardado").exists(), n=5000) == 3
    assert not (primera / "intentos").exists() and (primera / "guardado").exists()
    assert m.log("tras 3 intentos") and m.ficheros() == ["06 Cara B.flac"]


# ── Discos de la colección sin edición en vinilo en MusicBrainz (Tarea 5) ───

DISCOGS = 555
ED_DISCOGS = {"id": DISCOGS, "artista": "Artista D", "titulo": "Disco D", "ano": 1990,
              "pistas": [{"posicion": f"A{k}", "titulo": t, "duracion": 40.0}
                         for k, t in enumerate(["Polo", "Sur", "Sol", "Luna"], 1)]}


def _cache_discogs(m, coleccion=(DISCOGS,), edicion=ED_DISCOGS):
    cache = m.datos / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "discogs-coleccion.json").write_text(json.dumps(
        {"epoch": 0, "discos": [{"id": i, "artista": "x", "titulo": "y", "ano": 1990}
                                for i in coleccion]}))
    if edicion:
        (cache / f"discogs-{edicion['id']}.json").write_text(json.dumps(edicion))


def _decision_discogs(enc, ident=DISCOGS):
    dec = _decision(enc)
    for d in dec["discos"]:
        d.update(rgid=None, release_id=None, discogs_release=ident)
    return dec


def _album_discogs(m):
    return m.raiz / "Artista D" / "Disco D (1990)"


def _revisar_con(tmp_path, preparar):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    preparar(m)
    m.correr()
    carpeta, enc = _encargo(m)
    return m, carpeta, enc


def test_disco_de_la_coleccion_sin_edicion_en_mb_se_guarda_con_discogs(tmp_path):
    m, carpeta, enc = _revisar_con(tmp_path, _cache_discogs)
    _escribir_decision(carpeta, _decision_discogs(enc))
    m.correr()
    album = _album_discogs(m)
    assert m.ficheros(album) == ["01 Polo.flac", "02 Sur _ Sol.flac", "04 Luna.flac"]
    assert not _album_largo(m).exists()
    f = FLAC(str(album / "02 Sur _ Sol.flac"))
    assert f["title"] == ["Sur / Sol"] and f["album"] == ["Disco D (vinilo)"] and f["albumartist"] == ["Artista D"]
    assert f["date"] == ["1990"] and f["tracknumber"] == ["2"] and f["tracktotal"] == ["4"]
    assert f["discogs_release_id"] == [str(DISCOGS)]
    assert not [k for k in f.keys() if k.startswith("musicbrainz")]
    assert not f.pictures and not (album / "cover.jpg").exists()
    estado = json.loads((album / ".vinilo-grabar.json").read_text())
    assert estado["discogs_release"] == DISCOGS and estado["rgid"] is None
    assert estado["release_id"] is None and set(estado["pistas"]) == {"A1", "A2", "A3", "A4"}
    assert {p["revision"] for p in estado["pistas"].values()} == {"pi"}
    assert m.log("(revisado por pi)")


def test_discogs_fuera_de_la_coleccion_guarda_la_propuesta(tmp_path):
    m, carpeta, enc = _revisar_con(tmp_path, lambda m: _cache_discogs(m, coleccion=(1,)))
    _escribir_decision(carpeta, _decision_discogs(enc))
    m.correr()
    assert not _album_discogs(m).exists()
    assert m.log("decisión de pi rechazada") and m.log("colección")
    assert {p["revision"] for p in _pistas(_album_largo(m)).values()} == {"algoritmo"}


def test_discogs_sin_consultar_guarda_la_propuesta(tmp_path):
    m, carpeta, enc = _revisar_con(tmp_path, lambda m: _cache_discogs(m, edicion=None))
    _escribir_decision(carpeta, _decision_discogs(enc))
    m.correr()
    assert not _album_discogs(m).exists()
    assert m.log(f"edición de Discogs {DISCOGS} no consultada")
    assert {p["revision"] for p in _pistas(_album_largo(m)).values()} == {"algoritmo"}


def test_discogs_album_ya_guardado_con_otra_edicion(tmp_path):
    def preparar(m):
        _cache_discogs(m)
        album = _album_discogs(m)
        album.mkdir(parents=True)
        (album / ".vinilo-grabar.json").write_text(json.dumps(
            {"rgid": None, "release_id": None, "discogs_release": 99, "pistas": {}}))
    m, carpeta, enc = _revisar_con(tmp_path, preparar)
    _escribir_decision(carpeta, _decision_discogs(enc))
    m.correr()
    assert m.log("el álbum ya está guardado con otra edición de Discogs")
    assert m.ficheros(_album_discogs(m)) == []
    assert {p["revision"] for p in _pistas(_album_largo(m)).values()} == {"algoritmo"}


# ── Toma con canciones oídas de un disco sin edición en vinilo en MusicBrainz ─

SIN_VINILO = "00000000-aaaa-bbbb-cccc-dddddddddddd"
EDICIONES[SIN_VINILO] = [{"id": "cd-1", "title": "Disco D", "media": [
    {"format": "CD", "position": 1, "tracks": [{"number": "1", "title": "Polo", "length": 40000}]}]}]


def _tramos_sin_vinilo():
    return [(5, "s", None)] + cara([cancion(t, rgid=SIN_VINILO, album="Disco D")
                                    for t in ("Polo", "Sur", "Sol", "Luna")], s=40) + [(50, "s", None)]


def _decision_sin_mb(enc, ident=DISCOGS):
    """Cuatro grupos, cortados en el medio de los silencios de la toma."""
    sil = [s for s in enc["silencios"] if s[1] - s[0] >= 2 and 2 < s[0] < enc["duracion"] - 2]
    cortes = [0.0] + [(a + b) / 2 for a, b in sil[:3]] + [enc["duracion"]]
    return {"resumen": "Discogs 555", "discos": [{
        "rgid": None, "release_id": None, "discogs_release": ident, "inicio": 0.0,
        "fin": enc["duracion"], "grupos": [
            {"posiciones": [f"A{k + 1}"], "inicio": cortes[k], "fin": cortes[k + 1],
             "confianza": "alta"} for k in range(4)]}]}


def _sin_vinilo(tmp_path, preparar=_cache_discogs):
    m = Mundo(tmp_path, _tramos_sin_vinilo())
    m.revisor = None
    preparar(m)
    m.correr()
    carpeta, enc = _encargo(m)
    return m, carpeta, enc


def test_disco_sin_vinilo_en_mb_genera_encargo_vacio(tmp_path):
    m, carpeta, enc = _sin_vinilo(tmp_path)
    assert enc["propuesta"] == [] and len(enc["reconocidas"]) == 4
    assert not (m.raiz / "Vinilo desconocido").exists()     # espera al revisor
    assert not m.vueltas                                      # no «se ha parado»: hay canciones


def test_disco_sin_vinilo_en_mb_con_decision_de_discogs(tmp_path):
    m, carpeta, enc = _sin_vinilo(tmp_path)
    _escribir_decision(carpeta, _decision_sin_mb(enc))
    m.correr()
    assert m.ficheros(_album_discogs(m)) == ["01 Polo.flac", "02 Sur.flac", "03 Sol.flac",
                                             "04 Luna.flac"]
    assert not (m.raiz / "Vinilo desconocido").exists()
    assert m.log("(revisado por pi)")
    e = _estado(m)
    assert e["ultima_toma"]["revisada"] is True and e["revision"]["fallidas_seguidas"] == 0


def test_disco_sin_vinilo_en_mb_error_del_revisor_va_a_desconocido(tmp_path):
    m, carpeta, enc = _sin_vinilo(tmp_path)
    _error_al_instante(carpeta)
    m.correr()
    assert len(list((m.raiz / "Vinilo desconocido").glob("*/*.flac"))) == 1
    assert m.log("sin revisar: el revisor falló")
    e = _estado(m)
    assert e["revision"] == {"pendientes": 0, "fallidas_seguidas": 1}
    assert e["ultima_toma"]["revisada"] is False and e["ultima_toma"]["resultado"] == "desconocido"


def test_decision_sin_discos_es_un_desconocido_revisado(tmp_path):
    m, carpeta, enc = _sin_vinilo(tmp_path)
    _escribir_decision(carpeta, {"resumen": "no reconozco este disco", "discos": []})
    m.correr()
    assert len(list((m.raiz / "Vinilo desconocido").glob("*/*.flac"))) == 1
    assert m.log("pi: no reconozco este disco") and m.log("(revisado por pi)")
    e = _estado(m)
    assert e["revision"] == {"pendientes": 0, "fallidas_seguidas": 0}
    assert e["ultima_toma"]["revisada"] is True and e["ultima_toma"]["resultado"] == "desconocido"


def test_decision_sin_discos_con_propuesta_guarda_la_propuesta(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    _escribir_decision(carpeta, {"resumen": "no reconozco nada", "discos": []})
    m.correr()
    assert m.log("me quedo con la propuesta")
    assert {p["revision"] for p in _pistas(_album_largo(m)).values()} == {"algoritmo"}


# ── Discos que pi elige y el algoritmo no propuso (revisión final, hallazgo 1) ─

NUEVO = "aaaaaaaa-0000-0000-0000-000000000001"
COMP = "aaaaaaaa-0000-0000-0000-000000000002"


def _nuevo_y_comp(monkeypatch):
    """NUEVO (dos ediciones con las mismas posiciones) y un recopilatorio que
    también trae Norte: en la 2.ª toma el algoritmo atribuye Norte al
    recopilatorio (`_reasignar`) y solo propone COMP."""
    monkeypatch.setitem(EDICIONES, NUEVO, [release("ed-a", {"A": ["Norte", "Sur"]}, artista="Largo", s=40),
                                           release("ed-b", {"A": ["Norte", "Sur"]}, artista="Largo", s=40)])
    monkeypatch.setitem(EDICIONES, COMP, [release("ed-c", {"A": ["Norte", "Sur", "Pez"]},
                                                  artista="Varios", s=40)])
    norte = cancion("Norte", rgid=NUEVO, album="Nuevo")
    sur = cancion("Sur", rgid=COMP, album="Recopilatorio")
    return ([(5, "s", None), (40, "m", norte), (50, "s", None), (5, "r", None)]
            + [(40, "m", norte), (3, "s", None), (40, "m", sur), (50, "s", None)])


def _pi_elige_nuevo(tmp_path, monkeypatch, otra_edicion=False):
    m = Mundo(tmp_path, _nuevo_y_comp(monkeypatch))
    encargos = []

    def revisor(c):
        enc = json.loads((c / "encargo.json").read_text())
        if not any(l["musicbrainz"] == COMP for l in enc["reconocidas"]):
            return _error_al_instante(c)            # 1.ª toma: la propuesta (Norte en ed-a)
        encargos.append(enc)
        assert [p["rgid"] for p in enc["propuesta"]] == [COMP]
        guardada = (enc["albumes"].get(NUEVO) or {}).get("release_id", "ed-a")
        pedida = {"ed-a": "ed-b", "ed-b": "ed-a"}[guardada] if otra_edicion else guardada
        dec = _decision(enc)
        for d in dec["discos"]:
            d.update(rgid=NUEVO, release_id=pedida)
        _escribir_decision(c, dec)
    m.revisor = revisor
    m.correr()
    return m, encargos


def test_disco_no_propuesto_ya_guardado_va_a_su_album(tmp_path, monkeypatch):
    m, encargos = _pi_elige_nuevo(tmp_path, monkeypatch)
    album = m.raiz / "Largo" / "Nuevo (1989)"
    # El encargo trae el álbum ya guardado de un disco oído que no está en la propuesta.
    assert encargos and encargos[0]["albumes"][NUEVO]["grabadas"] == ["A1"]
    # Nombre y año, los del reconocedor (no «Disco» sin año de la release): sin carpeta duplicada.
    assert m.ficheros(album) == ["01 Norte.flac", "02 Sur.flac"]
    assert not (m.raiz / "Largo" / "Disco").exists()
    assert m.log("A1 Norte: ") and m.log("→ ya grabada")
    assert len(m.log("(revisado por pi)")) == 1


def test_disco_no_propuesto_ya_guardado_no_cambia_de_edicion(tmp_path, monkeypatch):
    m, encargos = _pi_elige_nuevo(tmp_path, monkeypatch, otra_edicion=True)
    album = m.raiz / "Largo" / "Nuevo (1989)"
    guardada = encargos[0]["albumes"][NUEVO]["release_id"]
    rechazo = m.log("decisión de pi rechazada")
    assert rechazo and "distinto del del álbum ya guardado" in rechazo[0]
    assert json.loads((album / ".vinilo-grabar.json").read_text())["release_id"] == guardada
    assert not (m.raiz / "Largo" / "Disco").exists()


# ── Lo que pi descarta o deja sin decir queda en el log (revisión final, hallazgo 5) ─

def _grupos_largo(enc):
    return [{k: gr[k] for k in ("posiciones", "inicio", "fin", "confianza")}
            for gr in enc["propuesta"][0]["grupos"]]


def test_descartes_de_pi_en_el_log_y_en_la_cuenta(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    dec = _decision(enc, _grupos_largo(enc)[:2])          # A1 y A2+A3; A4, descartada
    dec["discos"][0]["descartes"] = [{"posiciones": ["A4"], "nota": "aguja levantada a 0:20"}]
    _escribir_decision(carpeta, dec)
    m.correr()
    assert m.log("A4 Oeste: descartada por pi (aguja levantada a 0:20)")
    assert m.log("toma cerrada: 2 guardadas, 1 descartadas") and m.log("(revisado por pi)")
    assert not m.log("sin descartarlas")
    assert _estado(m)["ultima_toma"]["descartadas"] == 1


def test_lo_que_pi_deja_sin_decir_queda_en_el_log(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    _escribir_decision(carpeta, _decision(enc, _grupos_largo(enc)[:1]))     # solo A1
    m.correr()
    faltan = m.log("sin descartarlas")
    assert faltan and "A2 Sur, A3 Este, A4 Oeste" in faltan[0]
    assert m.log("toma cerrada: 1 guardadas, 0 descartadas") and m.log("(revisado por pi)")


# ── MusicBrainz caído al validar una decisión (revisión final, hallazgo 6) ───

def _mb_caido(m):
    def falla(rgid):
        raise OSError("MusicBrainz no responde: 503")
    buena = m.grabador.d.ediciones
    m.grabador.d.ediciones = falla
    return buena


def test_musicbrainz_caido_al_validar_reintenta(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    _escribir_decision(carpeta, _decision(enc, nota="revisada"))
    buena = _mb_caido(m)
    m.correr()
    assert not _album_largo(m).exists() and _estado(m)["revision"]["pendientes"] == 1
    assert m.log("la decisión de pi espera") and not m.log("decisión de pi rechazada")
    m.grabador.d.ediciones = buena
    m.adelanto = g.REINTENTO_MB_S + 1
    m.correr()
    assert m.log("(revisado por pi)") and \
        {p["revision"] for p in _pistas(_album_largo(m)).values()} == {"pi"}


def test_musicbrainz_caido_al_validar_acaba_guardando_la_propuesta(tmp_path):
    m = Mundo(tmp_path, TRAMOS_LARGO)
    m.revisor = None
    m.correr()
    carpeta, enc = _encargo(m)
    _escribir_decision(carpeta, _decision(enc))
    _mb_caido(m)
    for k in range(1, g.INTENTOS_GUARDAR + 1):
        m.adelanto = k * (g.REINTENTO_MB_S + 1)
        m.correr()
    assert len(m.log("la decisión de pi espera")) == g.INTENTOS_GUARDAR - 1
    assert m.log(f"(sin revisar: MusicBrainz no responde ({g.INTENTOS_GUARDAR} intentos))")
    assert {p["revision"] for p in _pistas(_album_largo(m)).values()} == {"algoritmo"}
