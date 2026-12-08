"""Tests de comparar.py con el esperado.json de la toma de Madonna."""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import comparar  # noqa: E402

ESPERADO = {"disco": "b14e", "release_id": "9938", "pistas": [
    {"posicion": "A1", "titulo": "Holiday", "inicio": 14.0, "fin": 255.5},
    {"posicion": "A2", "titulo": "Lucky Star", "inicio": 259.5, "fin": 475.5},
    {"posicion": "A3", "titulo": "Borderline", "inicio": 476.5, "fin": 710.5}]}
REAL = Path("/srv/vinilos/.pruebas/2026-12-08-immaculate-collection/esperado.json")


def decision_de(esperado: dict) -> dict:
    return {"resumen": "x", "discos": [{
        "rgid": esperado["disco"], "release_id": esperado["release_id"], "inicio": 0.0, "fin": 5000.0,
        "grupos": [{"posiciones": [p["posicion"]], "inicio": p["inicio"], "fin": p["fin"],
                    "confianza": "alta"} for p in esperado["pistas"]]}]}


def test_igual_que_esperado():
    lineas, ok = comparar.comparar(decision_de(ESPERADO), ESPERADO)
    assert ok
    assert lineas[2] == "A3 Borderline: inicio +0,0 s, fin +0,0 s ✓"


def test_borde_a_1_s_vale_y_a_1_5_no():
    d = decision_de(ESPERADO)
    d["discos"][0]["grupos"][1]["fin"] += 1.0
    assert comparar.comparar(d, ESPERADO)[1]
    d["discos"][0]["grupos"][1]["fin"] += 0.5
    lineas, ok = comparar.comparar(d, ESPERADO)
    assert not ok
    assert lineas[1].startswith("A2 Lucky Star: inicio +0,0 s, fin +1,5 s ✗")


def test_inicio_negativo_lleva_menos():
    d = decision_de(ESPERADO)
    d["discos"][0]["grupos"][2]["inicio"] -= 1.5
    lineas, ok = comparar.comparar(d, ESPERADO)
    assert not ok and lineas[2].startswith("A3 Borderline: inicio −1,5 s")


def test_falta_una_pista():
    d = decision_de(ESPERADO)
    del d["discos"][0]["grupos"][0]
    lineas, ok = comparar.comparar(d, ESPERADO)
    assert not ok and lineas[0] == "A1 Holiday: falta ✗"


def test_dos_pistas_en_un_grupo():
    d = decision_de(ESPERADO)
    g = d["discos"][0]["grupos"]
    g[0:2] = [{"posiciones": ["A1", "A2"], "inicio": 14.0, "fin": 475.5}]
    assert not comparar.comparar(d, ESPERADO)[1]


def test_pista_de_mas_o_otra_edicion():
    d = decision_de(ESPERADO)
    d["discos"][0]["grupos"].append({"posiciones": ["A4"], "inicio": 716.0, "fin": 906.0})
    assert not comparar.comparar(d, ESPERADO)[1]
    d = decision_de(ESPERADO)
    d["discos"][0]["release_id"] = "otra"
    assert not comparar.comparar(d, ESPERADO)[1]


@pytest.mark.skipif(not REAL.exists(), reason="sin la toma de prueba")
def test_cli_con_el_esperado_real(tmp_path):
    esperado = json.loads(REAL.read_text(encoding="utf-8"))
    casos = {"igual": (decision_de(esperado), 0)}
    d = decision_de(esperado)
    d["discos"][0]["grupos"][5]["inicio"] += 1.5
    casos["borde"] = (d, 1)
    d = decision_de(esperado)
    d["discos"][0]["grupos"].pop()
    casos["menos"] = (d, 1)
    for nombre, (dec, rc) in casos.items():
        f = tmp_path / f"{nombre}.json"
        f.write_text(json.dumps(dec))
        r = subprocess.run([sys.executable, "-I", str(Path(comparar.__file__)), str(f), str(REAL)],
                           capture_output=True, text=True)
        assert r.returncode == rc, (nombre, r.stdout)
        assert len(r.stdout.splitlines()) == 18, r.stdout   # 17 pistas + resumen
