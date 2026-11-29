"""Tests de musicbrainz.py (sin red)."""

import io
import json
import urllib.error

import pytest

from grabar import musicbrainz


class Red:
    def __init__(self, respuestas):
        self.respuestas, self.urls = list(respuestas), []

    def __call__(self, req, timeout=None):
        self.urls.append((req.full_url, req.get_header("User-agent")))
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return io.BytesIO(json.dumps(r).encode())


def _503():
    return urllib.error.HTTPError("u", 503, "Service Unavailable", {}, None)


@pytest.fixture(autouse=True)
def limpio():
    musicbrainz._cache.clear()
    musicbrainz._ultima[0] = None


def test_ediciones_reintenta_503_y_cachea():
    red, esperas = Red([_503(), _503(), {"releases": [{"id": "r1"}]}]), []
    eds = musicbrainz.ediciones("rg1", abrir=red, esperar=esperas.append, reloj=lambda: 0.0)
    assert eds == [{"id": "r1"}]
    assert len(red.urls) == 3 and 3 in esperas and 6 in esperas
    url, ua = red.urls[0]
    assert url == ("https://musicbrainz.org/ws/2/release?release-group=rg1"
                   "&inc=recordings+artist-credits+media&limit=100&fmt=json")
    assert ua.startswith("vinilo-grabar/")
    assert musicbrainz.ediciones("rg1", abrir=red, esperar=esperas.append) == [{"id": "r1"}]
    assert len(red.urls) == 3


def test_ediciones_espacia_peticiones():
    red, esperas = Red([{"releases": []}, {"releases": []}]), []
    musicbrainz.ediciones("rg1", abrir=red, esperar=esperas.append, reloj=lambda: 100.0)
    musicbrainz.ediciones("rg2", abrir=red, esperar=esperas.append, reloj=lambda: 100.0)
    assert esperas and max(esperas) >= 1.5


def test_ediciones_sin_respuesta_lanza_oserror():
    red = Red([_503()] * 4)
    with pytest.raises(OSError):
        musicbrainz.ediciones("rg1", abrir=red, esperar=lambda s: None, reloj=lambda: 0.0)
    assert len(red.urls) == 4
    assert "rg1" not in musicbrainz._cache


def test_ediciones_404_no_reintenta():
    red = Red([urllib.error.HTTPError("u", 404, "Not Found", {}, None)])
    with pytest.raises(OSError):
        musicbrainz.ediciones("rg1", abrir=red, esperar=lambda s: None, reloj=lambda: 0.0)
    assert len(red.urls) == 1
