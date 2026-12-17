"""Tests de discogs.py (sin red)."""

import io
import json
from pathlib import Path

import pytest

from grabar import discogs

TOKEN = "tok-secreto-123"


class Red:
    def __init__(self, respuestas):
        self.respuestas, self.reqs = list(respuestas), []

    def __call__(self, req, timeout=None):
        self.reqs.append(req)
        return io.BytesIO(json.dumps(self.respuestas.pop(0)).encode())


def _rel(i):
    return {"id": i, "basic_information": {
        "title": f"Disco {i}", "year": 1980 + i,
        "artists": [{"name": "Madonna", "join": ","}, {"name": "Otro", "join": ""}]}}


def _pagina(ids, n, total):
    return {"pagination": {"page": n, "pages": total}, "releases": [_rel(i) for i in ids]}


def _sin_espera(_):
    pass


@pytest.fixture(autouse=True)
def _usuario_fijo(monkeypatch):
    monkeypatch.setattr(discogs, "USUARIO", "prueba")


def test_coleccion_usa_el_usuario_configurado(tmp_path, monkeypatch):
    monkeypatch.setattr(discogs, "USUARIO", "otro")
    red = Red([_pagina([1], 1, 1)])
    discogs.coleccion(TOKEN, tmp_path, abrir=red, ahora=lambda: 1.0, dormir=_sin_espera)
    assert len(red.reqs) == 1 and "/users/otro/collection/" in red.reqs[0].full_url


def test_coleccion_sin_usuario_lo_saca_del_token(tmp_path, monkeypatch):
    monkeypatch.setattr(discogs, "USUARIO", "")
    red = Red([{"id": 1, "username": "alguien"}, _pagina([1], 1, 1)])
    esperas = []
    discos = discogs.coleccion(TOKEN, tmp_path, abrir=red, ahora=lambda: 1.0,
                               dormir=esperas.append)
    assert [d["id"] for d in discos] == [1]
    assert red.reqs[0].full_url.endswith("/oauth/identity")
    assert red.reqs[0].get_header("Authorization") == f"Discogs token={TOKEN}"
    assert "/users/alguien/collection/" in red.reqs[1].full_url
    assert esperas and all(e >= 1.1 for e in esperas)


def test_coleccion_pagina_cachea_y_caduca(tmp_path):
    red = Red([_pagina(range(1, 11), 1, 2), _pagina(range(11, 16), 2, 2)])
    ahora = [1000.0]
    discos = discogs.coleccion(TOKEN, tmp_path, abrir=red, ahora=lambda: ahora[0],
                               dormir=_sin_espera)
    assert len(discos) == 15
    assert discos[0] == {"id": 1, "artista": "Madonna, Otro", "titulo": "Disco 1", "ano": 1981}
    assert len(red.reqs) == 2
    assert red.reqs[0].get_header("Authorization") == f"Discogs token={TOKEN}"
    assert red.reqs[0].get_header("User-agent") == "vinilo-grabar/1.0"
    assert TOKEN not in json.dumps(discos)
    # Segunda llamada: caché, sin red.
    ahora[0] += 3600
    assert discogs.coleccion(TOKEN, tmp_path, abrir=Red([]), ahora=lambda: ahora[0]) == discos
    # A las 25 h, de nuevo con red.
    ahora[0] = 1000.0 + 25 * 3600
    red2 = Red([_pagina([99], 1, 1)])
    nuevos = discogs.coleccion(TOKEN, tmp_path, abrir=red2, ahora=lambda: ahora[0],
                               dormir=_sin_espera)
    assert [d["id"] for d in nuevos] == [99] and len(red2.reqs) == 1
    assert TOKEN not in (tmp_path / "discogs-coleccion.json").read_text()


def test_coleccion_espacia_peticiones(tmp_path):
    red = Red([_pagina([1], 1, 2), _pagina([2], 2, 2)])
    esperas = []
    discogs.coleccion(TOKEN, tmp_path / "nueva", abrir=red, ahora=lambda: 5.0,
                      dormir=esperas.append)
    assert esperas and all(e >= 1.1 for e in esperas)


def test_edicion_convierte_duraciones_y_cachea(tmp_path):
    datos = {"id": 12854953, "title": "True Blue", "year": 1986,
             "artists": [{"name": "Madonna", "join": ""}],
             "tracklist": [
                 {"position": "A1", "title": "Papa Don't Preach", "duration": "4:29"},
                 {"position": "A2", "title": "Borderline", "duration": "3:57"},
                 {"position": "", "title": "Cabecera", "duration": ""},
                 {"position": "B1", "title": "Sin duración", "duration": ""}]}
    red = Red([datos])
    ed = discogs.edicion(12854953, TOKEN, tmp_path / "c", abrir=red, dormir=_sin_espera)
    assert ed["artista"] == "Madonna" and ed["ano"] == 1986 and ed["titulo"] == "True Blue"
    pistas = {p["posicion"]: p for p in ed["pistas"]}
    assert pistas["A2"]["duracion"] == 237.0
    assert pistas["B1"]["duracion"] is None
    assert "" not in pistas                     # las cabeceras sin posición no son pistas
    assert red.reqs[0].get_header("Authorization") == f"Discogs token={TOKEN}"
    assert TOKEN not in json.dumps(ed)
    # Segunda vez, de caché.
    assert discogs.edicion(12854953, TOKEN, tmp_path / "c", abrir=Red([])) == ed


def test_duracion_con_horas():
    assert discogs._segundos("1:02:03") == 3723.0
    assert discogs._segundos("abc") is None


def test_artista_sin_sufijo_de_homonimo(tmp_path):
    datos = {"id": 1, "title": "T", "year": 2000,
             "artists": [{"name": "Prince (2)", "join": ","}, {"name": "Sade", "join": ""}],
             "tracklist": []}
    ed = discogs.edicion(1, TOKEN, tmp_path, abrir=Red([datos]), dormir=_sin_espera)
    assert ed["artista"] == "Prince, Sade"
    assert discogs._artistas([{"name": "Nirvana (2)"}]) == "Nirvana"
    assert discogs._artistas([{"name": "Blink-182"}]) == "Blink-182"


def test_la_cache_se_escribe_de_golpe(tmp_path, monkeypatch):
    # Temporal en la misma carpeta y os.replace: el grabador (u otra
    # herramienta) que lee la caché a la vez nunca ve un JSON a medias.
    reemplazos = []
    real = discogs.os.replace

    def replace(src, dst):
        reemplazos.append((str(src), str(dst)))
        return real(src, dst)
    monkeypatch.setattr(discogs.os, "replace", replace)
    discogs.coleccion(TOKEN, tmp_path, abrir=Red([_pagina([1], 1, 1)]), ahora=lambda: 1.0,
                      dormir=_sin_espera)
    discogs.edicion(77, TOKEN, tmp_path, abrir=Red([{"id": 77, "title": "X", "tracklist": []}]),
                    dormir=_sin_espera)
    destinos = {dst for _, dst in reemplazos}
    assert destinos == {str(tmp_path / "discogs-coleccion.json"), str(tmp_path / "discogs-77.json")}
    assert all(src != dst and Path(src).parent == tmp_path for src, dst in reemplazos)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["discogs-77.json", "discogs-coleccion.json"]
    assert json.loads((tmp_path / "discogs-77.json").read_text())["id"] == 77
