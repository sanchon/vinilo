"""Tests de grabador.py: el bucle entero con un stream simulado (sin red).

Un ``Guion`` hace de Icecast, de vinilo.json y de vinilo-tema.json a la vez:
una lista de tramos (segundos, música o surco, tema que se publica al
empezar el tramo). El reloj avanza con lo que se lee del stream y con
``dormir`` (mientras el grabador está desconectado, el disco sigue girando).
"""

import json
import math
import random
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from mutagen.flac import FLAC

from grabar import grabador as g
from grabar.cortador import BYTES_POR_S

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "rg_but_seriously.json").read_text())
RGID = "822d9247-6059-3716-b1f9-f7b95526f721"
LP = "6d5010d0-ca46-4ad1-b3c7-62779f6d600a"
EDICIONES = [r for r in FIXTURE["releases"]
             if r["id"] == LP or all("Vinyl" not in (m.get("format") or "") for m in r["media"])]
CARA_A = ["Hang in Long Enough (2016 Remastered)", "That’s Just the Way It Is",
          "Find a Way to My Heart", "Colours", "Father to Son"]
CARA_B = ["Another Day in Paradise", "All of My Life",
          "Something Happened on the Way to Heaven", "Do You Remember?",
          "I Wish It Would Rain Down"]
PORTADA = b"\xff\xd8\xff\xe0portada"
T0 = datetime(2026, 11, 29, 20, 0, tzinfo=timezone(timedelta(hours=1)))


def _medio_s(db, ruido):
    rnd = random.Random(3)
    amp = 32768 * 10 ** (db / 20) * (math.sqrt(3) if ruido else math.sqrt(2))
    out = []
    for i in range(24000):
        v = int(rnd.uniform(-amp, amp)) if ruido else int(amp * math.sin(2 * math.pi * i / 48))
        out.append(struct.pack("<hh", v, v))
    return b"".join(out)


# Música; surco entre canciones (−50 dB); surco final (−45 dB: «Sonando» para
# capturar.sh, que usa −50 dB, pero silencio para el cortador, que usa −42).
MUS, SUR, FINAL = _medio_s(-20, False), _medio_s(-50, True), _medio_s(-45, True)
PCM = {"m": MUS, "s": SUR, "r": FINAL}


def tema(cancion, confirmada=True, rgid=RGID, album="…But Seriously"):
    return {"cancion": cancion, "artista": "Phil Collins", "album": album, "ano": "1989",
            "portada": "https://x/cover.jpg", "shazam": "https://shazam/x" if confirmada else "",
            "musicbrainz": rgid}


def cara(titulos, s=10, **kw):
    """Una cara: cada canción, s segundos de música con su tema; huecos de 3 s."""
    tramos = []
    for t in titulos:
        tramos += [(s, "m", tema(t, **kw) if isinstance(t, str) else t), (3, "s", None)]
    return tramos


class Guion:
    def __init__(self, tramos, emision="Activa"):
        self.datos, self.temas, self.estados = b"", [], []
        for s, tipo, tm in tramos:
            inicio = len(self.datos)
            self.datos += PCM[tipo] * int(s * 2)
            if tm is not None:
                self.temas.append((inicio, tm))
            self.estados.append((inicio, "En silencio" if tipo == "s" else "Sonando"))
        self.pos, self.emision, self.lectores, self.abiertos = 0, emision, 0, 0
        self.pausa_en = None
        self.paradas = []           # posición (s) de cada desconexión

    # reloj
    def ahora(self):
        return T0 + timedelta(seconds=self.pos / BYTES_POR_S)

    def dormir(self, s):
        self.pos = min(len(self.datos), self.pos + int(s * BYTES_POR_S) // 4 * 4)

    @property
    def fin(self):
        return self.pos >= len(self.datos)

    # vinilo.json / vinilo-tema.json
    def estado(self):
        if self.fin or (self.pausa_en is not None and self.pos >= self.pausa_en):
            return {"estado": "Pausado", "emision": "Parada"}
        est = [e for p, e in self.estados if p <= self.pos][-1]
        return {"estado": est, "emision": self.emision}

    def tema(self):
        previos = [(p, t) for p, t in self.temas if p <= self.pos]
        if not previos:
            return {}
        p, t = previos[-1]
        actualizado = T0 + timedelta(seconds=p / BYTES_POR_S + 1)
        return dict(t, actualizado=actualizado.strftime("%Y-%m-%dT%H:%M:%S%z"))

    # Icecast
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
    def __init__(self, tmp_path, tramos, ediciones=EDICIONES, **kw):
        self.guion = Guion(tramos, **kw)
        self.raiz, self.control, self.datos = tmp_path / "vinilos", tmp_path / "control", \
            tmp_path / "datos"
        self.control.mkdir()
        self.lineas, self.avisos, self.estados_json = [], [], []
        self._ediciones = ediciones

        def eds(rgid):
            if isinstance(self._ediciones, Exception):
                raise self._ediciones
            assert rgid == RGID
            return self._ediciones

        deps = g.Deps(estado=self.guion.estado, tema=self.guion.tema, lector=self.guion.lector,
                      ediciones=eds, portada=lambda url: PORTADA,
                      avisar=lambda ruta: self.avisos.append(ruta) or True,
                      ahora=self.guion.ahora, dormir=self.guion.dormir, log=self.lineas.append)
        self.grabador = g.Grabador(deps, self.raiz, self.control, self.datos,
                                   min_sin_posiciones_s=20)

    def correr(self, extra=5):
        for _ in range(100000):
            self.grabador.paso()
            if (self.datos / "estado" / "estado.json").exists():
                e = json.loads((self.datos / "estado" / "estado.json").read_text())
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


def test_cara_completa_se_guarda_y_avisa(tmp_path):
    m = Mundo(tmp_path, [(5, "s", None)] + cara(CARA_A) + [(50, "s", None)]).correr()
    f = FLAC(str(m.album / "Cara A.flac"))
    assert f["title"] == ["Cara A"] and f["album"] == ["…But Seriously"]
    assert f["musicbrainz_albumid"] == [LP] and f["tracknumber"] == ["1"]
    assert f["artist"] == ["Phil Collins"] and f["musicbrainz_artistid"]
    assert "A5 Father to Son" in f["comment"][0]
    # 2 s previos + 5 × (10 + 3) − 3 del último hueco + 45 s… solo 2 de cola
    assert abs(f.info.length - (2 + 5 * 13 - 3 + 2)) < 0.6
    assert m.avisos == [m.album / "Cara A.flac"]
    assert m.log("grabando: Phil Collins — …But Seriously")
    assert m.log("cara cerrada (silencio): Cara A, completa") and m.log("→ guardada")
    assert not list((m.raiz / ".trabajo").iterdir())


def test_segunda_escucha_no_graba(tmp_path):
    tramos = cara(CARA_A) + [(50, "s", None)] + cara(CARA_A) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    assert len(m.log("→ guardada")) == 1 and m.log("ya grabada, la descarto")
    assert m.avisos == [m.album / "Cara A.flac"]


def test_dos_caras_seguidas(tmp_path):
    tramos = cara(CARA_A) + [(50, "s", None)] + cara(CARA_B) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    assert sorted(p.name for p in m.album.glob("*.flac")) == ["Cara A.flac", "Cara B.flac"]
    assert FLAC(str(m.album / "Cara B.flac"))["tracknumber"] == ["2"]


def test_vuelta_rapida_caras_juntas(tmp_path):
    tramos = cara(CARA_A) + [(30, "s", None)] + cara(CARA_B) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    assert [p.name for p in m.album.glob("*.flac")] == ["Caras A y B.flac"]


def test_corte_a_media_cara_se_descarta(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(50, "s", None)])
    m.guion.pausa_en = int(30 * BYTES_POR_S)
    m.correr()
    assert m.log("stream cortado a media cara: la descarto")
    assert not m.raiz.joinpath("Phil Collins").exists()
    assert not list((m.raiz / ".trabajo").iterdir())


def test_anticipada_no_cuenta(tmp_path):
    titulos = CARA_A[:-1] + [tema(CARA_A[-1], confirmada=False)]
    m = Mundo(tmp_path, cara(titulos) + [(50, "s", None)]).correr()
    assert m.log("incompleta") and not m.album.exists()


def test_tema_de_antes_de_la_cara_no_cuenta(tmp_path):
    # El vinilo-tema.json que queda de la cara anterior (Father to Son, A5)
    # no puede contar como oída de la cara siguiente.
    # Con «Another Day in Paradise» (B1) colada, B2–B5 pasarían por completa.
    # Shazam tarda: B2 se publica a los 5 s de empezar la cara.
    tramos = [(1, "s", tema(CARA_B[0])), (60, "s", None), (5, "m", None)] + \
        cara(CARA_B[1:]) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    assert m.log("incompleta") and not m.album.exists()


def test_disco_corregido_a_mitad_de_cara(tmp_path):
    otro = "11111111-2222-3333-4444-555555555555"
    titulos = [tema(CARA_A[0], rgid=otro, album="Madonna")] + CARA_A[1:]
    m = Mundo(tmp_path, cara(titulos) + [(50, "s", None)]).correr()
    assert (m.album / "Cara A.flac").exists()


def test_desconocido_largo_se_guarda_corto_no(tmp_path):
    sin = {"cancion": "", "artista": "", "album": "", "ano": "", "portada": "", "shazam": "",
           "musicbrainz": ""}
    tramos = [(22, "m", sin), (50, "s", None), (10, "m", None), (50, "s", None)]
    m = Mundo(tmp_path, tramos).correr()
    guardadas = list((m.raiz / "Vinilo desconocido").glob("*/*.flac"))
    assert [p.name for p in guardadas] == ["Cara 1.flac"]
    assert m.log("Cara 2, incompleta")
    assert g.MIN_SIN_POSICIONES_S == 600


def test_musicbrainz_caido(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A, s=4) + [(50, "s", None)], ediciones=OSError("503"))
    m.correr()
    assert m.log("MusicBrainz no responde")
    assert (m.album / "Cara 1.flac").exists()          # 32 s ≥ 20 s del umbral del test


def _regrabar(m, edad_h=0):
    f = m.control / "regrabar"
    f.write_text(RGID)
    t = (T0 - timedelta(hours=edad_h)).timestamp()
    import os
    os.utime(f, (t, t))


def test_regrabar_sustituye_y_borra_la_bandera(tmp_path):
    tramos = cara(CARA_A) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos + tramos)
    m.grabador.paso()
    # Primera escucha → guardada; bandera; segunda → sustituida y bandera fuera.
    while not m.log("→ guardada"):
        m.grabador.paso()
    _regrabar(m)
    m.correr()
    assert m.log("→ sustituida") and not (m.control / "regrabar").exists()


def test_regrabar_con_cara_incompleta_conserva_la_vieja(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(50, "s", None)] + cara(CARA_A[1:]) + [(50, "s", None)])
    while not m.log("→ guardada"):
        m.grabador.paso()
    antes = (m.album / "Cara A.flac").read_bytes()
    _regrabar(m)
    m.correr()
    assert m.log("incompleta") and (m.album / "Cara A.flac").read_bytes() == antes
    assert (m.control / "regrabar").exists()


def test_regrabar_caduca_a_las_24h(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(50, "s", None)] + cara(CARA_A) + [(50, "s", None)])
    while not m.log("→ guardada"):
        m.grabador.paso()
    _regrabar(m, edad_h=25)
    m.correr()
    assert m.log("ya grabada") and not (m.control / "regrabar").exists()


def test_se_desconecta_al_cerrar(tmp_path):
    tramos = cara(CARA_A) + [(120, "s", None)] + cara(CARA_B) + [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    while not m.log("cara cerrada"):
        m.grabador.paso()
    assert m.guion.abiertos == 0
    lectores = m.guion.lectores
    for _ in range(20):                     # 40 s de surco: sigue desconectado
        m.grabador.paso()
    assert m.guion.abiertos == 0 and m.guion.lectores == lectores
    m.correr()
    assert m.guion.lectores == lectores + 1
    assert (m.album / "Cara B.flac").exists()


def test_sin_musica_no_retiene_al_capturador(tmp_path):
    # Canal abierto sin disco: a los 4 min sin cara se desconecta (si no, el
    # capturador nunca volvería al reposo: cuenta oyentes).
    m = Mundo(tmp_path, [(300, "s", None)])
    m.correr()
    assert m.guion.abiertos == 0 and m.guion.lectores == 1
    assert abs(m.guion.paradas[0] - g.INACTIVO_S) < 1


def test_estado_json(tmp_path):
    m = Mundo(tmp_path, cara(CARA_A) + [(50, "s", None)]).correr()
    grabando = [e for e in m.estados_json if e["grabando"]]
    assert grabando and grabando[-1]["grabando"]["album"] == "…But Seriously"
    final = m.estados_json[-1]
    assert final["grabando"] is None
    assert final["ultimo"] == {"rgid": RGID, "artista": "Phil Collins",
                               "album": "…But Seriously", "caras": ["Cara A"]}
    assert final["ultima_cara"]["nombre"] == "Cara A"
    assert final["ultima_cara"]["resultado"] == "guardada"
    assert final["actualizado"]


def test_arranque_vacia_trabajo(tmp_path):
    (tmp_path / "vinilos" / ".trabajo").mkdir(parents=True)
    (tmp_path / "vinilos" / ".trabajo" / "viejo.flac").write_bytes(b"x")
    m = Mundo(tmp_path, [(1, "s", None)])
    m.grabador.arrancar()
    assert not list((m.raiz / ".trabajo").iterdir())


def test_surco_final_no_reconecta_hasta_levantar_la_aguja(tmp_path):
    # Tras la cara, la aguja sigue en el surco final: capturar.sh dice
    # «Sonando» (−45 dB > −50), pero no hay música. No se vuelve a conectar
    # hasta ver un «En silencio» (aguja levantada) y después «Sonando».
    tramos = cara(CARA_A) + [(120, "r", None), (10, "s", None)] + cara(CARA_B) + \
        [(50, "s", None)]
    m = Mundo(tmp_path, tramos)
    while not m.log("cara cerrada"):
        m.grabador.paso()
    for _ in range(30):                     # 60 s de surco final
        m.grabador.paso()
    assert m.guion.lectores == 1
    m.correr()
    assert m.guion.lectores == 2 and (m.album / "Cara B.flac").exists()


def test_pausa_tras_acabar_la_cara_la_guarda_si_es_completa(tmp_path):
    # Hugo levanta la aguja y pausa a los 10 s de acabar la cara.
    m = Mundo(tmp_path, cara(CARA_A) + [(50, "s", None)])
    m.guion.pausa_en = int((5 * 13 + 10) * BYTES_POR_S)
    m.correr()
    assert (m.album / "Cara A.flac").exists()
    assert m.log("cara cerrada (pausa tras el final): Cara A, completa")


def test_pausa_tras_el_silencio_sin_posiciones_se_descarta(tmp_path):
    # Sin posiciones no se sabe si acabó: un corte nunca se da por completo.
    sin = {"cancion": "", "artista": "", "album": "", "ano": "", "portada": "", "shazam": "",
           "musicbrainz": ""}
    m = Mundo(tmp_path, [(30, "m", sin), (50, "s", None)])
    m.guion.pausa_en = int(40 * BYTES_POR_S)
    m.correr()
    assert not (m.raiz / "Vinilo desconocido").exists()
    assert m.log("incompleta")
