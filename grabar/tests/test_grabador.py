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
S = 20.0          # duración de cada canción
CARA_A = ["Uno", "Dos", "Tres", "Cuatro", "Cinco"]
CARA_B = ["Seis", "Siete", "Ocho", "Nueve", "Diez"]
PORTADA = b"\xff\xd8\xff\xe0portada"


def release(rid, caras, artista="Phil Collins"):
    pistas = []
    for letra, titulos in caras.items():
        for k, t in enumerate(titulos, 1):
            pistas.append({"number": f"{letra}{k}", "title": t, "length": int(S * 1000),
                           "id": f"trk-{t}", "recording": {"id": f"rec-{t}"}})
    return {"id": rid, "title": "Disco", "artist-credit": [{"name": artista, "artist": {"id": "art"}}],
            "media": [{"format": '12" Vinyl', "position": 1, "tracks": pistas}]}


EDICIONES = {RGID: [release("lp-1", {"A": CARA_A, "B": CARA_B})],
             OTRO: [release("lp-2", {"A": ["Alfa", "Beta", "Gamma"]}, artista="Otro")],
             RECOPILATORIO: [release("lp-3", {"A": ["Tres", "Zeta"]}, artista="Varios")],
             PRIMER_LP: [release("lp-4", {"A": ["Dos", "Uno", "Omega"]})]}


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


class Mundo:
    def __init__(self, tmp_path, tramos, **kw):
        self.guion = Guion(tramos, **kw)
        self.raiz, self.control, self.datos = tmp_path / "vinilos", tmp_path / "control", \
            tmp_path / "datos"
        self.control.mkdir()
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
                      ahora=self.guion.ahora, dormir=self.guion.dormir, log=self.lineas.append,
                      avisar_vuelta=self._vuelta, letra=self._letra)
        self.grabador = g.Grabador(deps, self.raiz, self.control, self.datos)
        self.grabador.arrancar()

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
    assert f["title"] == ["Tres"] and f["tracknumber"] == ["3"] and f["album"] == ["…But Seriously"]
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
    assert sorted(p.name for p in m.raiz.iterdir()) == [".tomas", ".trabajo"]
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
