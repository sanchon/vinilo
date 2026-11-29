"""Tests de letras.py (sin red)."""

import io
import json
import urllib.error
import urllib.parse

import pytest

from grabar import letras


def _abrir(respuesta=None, fallo=None, pedidas=None):
    def abrir(req, timeout=None):
        if pedidas is not None:
            pedidas.append(req)
        if fallo:
            raise fallo
        return io.BytesIO(json.dumps(respuesta).encode())
    return abrir


def test_sincronizada_va_a_lrc():
    pedidas = []
    r = letras.buscar("Sade", "Pearls", "Love Deluxe", 275.6,
                      abrir=_abrir({"syncedLyrics": "[00:38.42] There is a woman",
                                    "plainLyrics": "There is a woman"}, pedidas=pedidas))
    assert r == ("[00:38.42] There is a woman", ".lrc")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(pedidas[0].full_url).query)
    assert q == {"artist_name": ["Sade"], "track_name": ["Pearls"],
                 "album_name": ["Love Deluxe"], "duration": ["276"]}
    assert pedidas[0].full_url.startswith("https://lrclib.net/api/get?")
    assert "vinilo-grabar" in pedidas[0].get_header("User-agent")


def test_solo_texto_va_a_txt():
    r = letras.buscar("A", "B", "C", 100, abrir=_abrir({"syncedLyrics": None,
                                                       "plainLyrics": "la la"}))
    assert r == ("la la", ".txt")


def test_instrumental_o_vacia_no_da_letra():
    assert letras.buscar("A", "B", "C", 100, abrir=_abrir(
        {"instrumental": True, "syncedLyrics": None, "plainLyrics": None})) is None
    assert letras.buscar("A", "B", "C", 100, abrir=_abrir(
        {"syncedLyrics": "", "plainLyrics": "  "})) is None


@pytest.mark.parametrize("fallo", [
    urllib.error.HTTPError("u", 404, "Not Found", {}, None),
    urllib.error.URLError("sin red"),
    TimeoutError(),
])
def test_sin_letra_o_sin_red_es_none(fallo):
    # Una letra que no llega nunca para el ripeo.
    assert letras.buscar("A", "B", "C", 100, abrir=_abrir(fallo=fallo)) is None


def test_sin_duracion_no_se_pide_nada():
    pedidas = []
    assert letras.buscar("A", "B", "C", None, abrir=_abrir({}, pedidas=pedidas)) is None
    assert pedidas == []
