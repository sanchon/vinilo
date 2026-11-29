"""Tests de registro.py: el registro de lo que reconoce Shazam (solo stdlib).

Se ejecutan con la imagen de tests de vinilo-grabar (trae pytest):
  docker run --rm --user 1000:1000 -e PYTHONDONTWRITEBYTECODE=1 -v ~/microserver/vinilo/reconocer:/r -w /r vinilo-grabar-test python -m pytest -q -p no:cacheprovider tests
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import registro  # noqa: E402

TEMA = {"cancion": "Köln, January 24, 1975, Part II c (Live)", "artista": "Keith Jarrett",
        "shazam": "https://shazam/x", "album": "The Köln Concert"}
ACTUAL = {"cancion": "otra", "artista": "otro", "musicbrainz": "516d4629-7bf3-3ac3-907a-ed9a022db840",
          "album": "The Köln Concert", "ano": "1975", "portada": "https://p/x.jpg"}


def test_linea_lleva_lo_de_shazam_y_el_disco_deducido():
    l = registro.linea(1795943557.25, 98.4, TEMA, ACTUAL)
    assert l["cancion"] == TEMA["cancion"] and l["artista"] == "Keith Jarrett"
    assert l["musicbrainz"] == ACTUAL["musicbrainz"] and l["album"] == "The Köln Concert"
    assert l["ano"] == "1975" and l["portada"] == "https://p/x.jpg" and l["offset"] == 98.4
    # Hora local con desfase y décimas: se puede volver a epoch sin perder el segundo.
    assert abs(registro.epoch(l["captura"]) - 1795943557.25) < 0.01


def test_linea_sin_offset_ni_disco():
    l = registro.linea(1795943557.0, None, TEMA, {})
    assert l["offset"] is None and l["musicbrainz"] == "" and l["album"] == ""


def test_anotar_y_recortar(tmp_path):
    ruta = tmp_path / "vinilo-reconocidas.jsonl"
    ahora = time.time()
    registro.anotar(ruta, registro.linea(ahora - 8 * 86400, 1.0, TEMA, ACTUAL))
    registro.anotar(ruta, registro.linea(ahora - 86400, 2.0, TEMA, ACTUAL))
    with open(ruta, "a") as f:
        f.write("{esto no es json\n")
    assert len(ruta.read_text().splitlines()) == 3
    registro.recortar(ruta, ahora)
    lineas = [json.loads(x) for x in ruta.read_text().splitlines()]
    assert [l["offset"] for l in lineas] == [2.0]


def test_anotar_sin_carpeta_no_revienta(tmp_path):
    registro.anotar(tmp_path / "no" / "existe" / "r.jsonl", registro.linea(time.time(), 1.0, TEMA, ACTUAL))
    registro.recortar(tmp_path / "no" / "existe" / "r.jsonl", time.time())
