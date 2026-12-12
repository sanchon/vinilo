"""Tests de herramientas.py (FLAC sintético, sin red)."""

import array
import json
import math
import subprocess

import pytest

from grabar import herramientas


def _tono(segundos, db):
    n = int(48000 * segundos)
    amp = 32768 * 10 ** (db / 20) * math.sqrt(2)
    mono = [int(amp * math.sin(2 * math.pi * 440 * i / 48000)) for i in range(n)]
    est = array.array("h")
    for m in mono:
        est.extend((m, m))
    return est.tobytes()


@pytest.fixture(scope="module")
def flac(tmp_path_factory):
    ruta = tmp_path_factory.mktemp("toma") / "toma.flac"
    pcm = _tono(10, -20) + _tono(5, -50) + _tono(15, -20)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "s16le", "-ar", "48000", "-ac", "2",
                    "-i", "-", str(ruta)], input=pcm, check=True)
    return ruta


def test_niveles(flac):
    medidas = herramientas.niveles(flac, 8, 17, 0.5)
    por_t = dict(medidas)
    assert abs(por_t[8.0] - -20) < 1.5
    assert abs(por_t[11.0] - -50) < 1.5
    assert abs(por_t[16.0] - -20) < 1.5
    assert len(medidas) == 18


def test_silencios(flac):
    assert herramientas.silencios(flac, -45.0, 0, 30) == [(10.0, 15.0)]
    assert herramientas.silencios(flac, -60.0, 0, 30) == []


def test_silencios_cli(flac, tmp_path, capsys):
    (tmp_path / "encargo.json").write_text(json.dumps({"flac": str(flac), "duracion": 30.0}))
    assert herramientas.main(["silencios", "-45", "--encargo", str(tmp_path)]) == 0
    sal = capsys.readouterr().out
    assert "10.0" in sal and "15.0" in sal


def test_error_una_linea(tmp_path, capsys):
    assert herramientas.main(["niveles", "0", "1", "--encargo", str(tmp_path)]) == 1
    sal = capsys.readouterr().out
    assert sal.startswith("ERROR: ") and len(sal.strip().splitlines()) == 1


def test_discogs_sin_token(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("DISCOGS_TOKEN", raising=False)
    (tmp_path / "encargo.json").write_text(json.dumps({"flac": "/x.flac"}))
    assert herramientas.main(["coleccion", "--encargo", str(tmp_path)]) == 1
    assert capsys.readouterr().out.strip() == "ERROR: falta DISCOGS_TOKEN"


def test_ruta_host(monkeypatch):
    monkeypatch.setenv("VINILO_GRABAR_RAIZ_HOST", "/srv/vinilos")
    assert str(herramientas.ruta_local("/srv/vinilos/.tomas/a.flac")) == "/vinilos/.tomas/a.flac"
    assert str(herramientas.ruta_local("/tmp/x.flac")) == "/tmp/x.flac"


class Falso:
    def __init__(self, *resultados):
        self.resultados, self.llamadas = list(resultados), 0

    def __call__(self, mp3):
        self.llamadas += 1
        r = self.resultados.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class RateLimited(Exception):
    pass


def _res(titulo, artista, off):
    return {"track": {"title": titulo, "subtitle": artista}, "matches": [{"offset": off}]}


def test_shazam_espacia_y_limita(flac, tmp_path):
    estado = tmp_path / "shazam.json"
    reloj = [100.0]
    dormidas = []
    falso = Falso(_res("Material Girl", "Madonna", 37.2), {"matches": []}, RateLimited("429"))

    def dormir(s):
        dormidas.append(s)
        reloj[0] += s

    kw = dict(reconocer=falso, reloj=lambda: reloj[0], dormir=dormir)
    assert herramientas.shazam(flac, 0, estado, **kw) == "Madonna — Material Girl (offset 37.2 s)"
    assert dormidas == []
    reloj[0] += 3
    assert herramientas.shazam(flac, 12, estado, **kw) == "sin coincidencia"
    assert dormidas == [pytest.approx(7)]
    reloj[0] += 20
    texto = herramientas.shazam(flac, 12, estado, **kw)
    assert "RateLimited" in texto and json.loads(estado.read_text())["limitado"] is True
    llamadas = falso.llamadas
    assert herramientas.shazam(flac, 12, estado, **kw) == \
        "Shazam no disponible en esta revisión (RateLimited)"
    assert falso.llamadas == llamadas


def test_shazam_otro_error_no_limita(flac, tmp_path):
    estado = tmp_path / "shazam.json"
    falso = Falso(OSError("red"))
    texto = herramientas.shazam(flac, 0, estado, reconocer=falso, reloj=lambda: 50.0,
                                dormir=lambda s: None)
    assert texto.startswith("Shazam falló")
    assert json.loads(estado.read_text())["limitado"] is False


def test_niveles_demasiadas_ventanas(tmp_path, capsys):
    (tmp_path / "encargo.json").write_text(json.dumps({"flac": "/x.flac"}))
    assert herramientas.main(["niveles", "0", "4600", "--encargo", str(tmp_path)]) == 1
    sal = capsys.readouterr().out.strip()
    assert sal == "ERROR: demasiadas ventanas (9200); acota el tramo o usa una ventana mayor"


def test_shazam_en_paralelo_serializa_esperas(flac, tmp_path):
    import threading
    import time as t
    estado = tmp_path / "shazam.json"
    reloj, dormidas, textos = [100.0], [], []

    def lento(mp3):
        t.sleep(0.3)            # el otro hilo llega mientras este consulta
        return {"matches": []}

    def dormir(s):
        dormidas.append(s)
        reloj[0] += s

    def reloj_lento():
        t.sleep(0.2)            # ensancha la ventana entre leer y escribir el estado
        return reloj[0]

    def uno():
        textos.append(herramientas.shazam(flac, 0, estado, reconocer=lento,
                                          reloj=reloj_lento, dormir=dormir))

    hilos = [threading.Thread(target=uno) for _ in range(2)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(textos) == 2 and len(dormidas) == 1 and dormidas[0] == pytest.approx(10)


def test_discogs_sin_pistas_lo_dice(tmp_path, monkeypatch, capsys):
    # Clásica: Discogs solo trae encabezados; pi tiene que saber que le toca dar la lista.
    monkeypatch.setenv("DISCOGS_TOKEN", "x")
    monkeypatch.setattr(herramientas.discogs, "edicion", lambda *a, **k: {
        "id": 7, "artista": "Mozart", "titulo": "Sinfonía Nº 40", "ano": 1977, "pistas": []})
    (tmp_path / "encargo.json").write_text(json.dumps({"flac": "/x.flac"}))
    assert herramientas.main(["discogs", "7", "--encargo", str(tmp_path)]) == 0
    sal = capsys.readouterr().out
    assert "Sinfonía Nº 40" in sal and "pon tú «pistas»" in sal
