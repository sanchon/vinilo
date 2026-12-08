"""Tests de revision.py: encargo, escritura atómica y validación de la decisión."""

import json
import threading
from copy import deepcopy
from pathlib import Path

from grabar import cortes, revision as rv
from grabar.caras import Cara, _pistas_en_vinilo

RGID = "822d9247-6059-3716-b1f9-f7b95526f721"
DURACION = 500.0


def _release(rid="lp-1"):
    pistas = []
    for letra in "AB":
        for k in range(1, 6):
            pistas.append({"number": f"{letra}{k}", "title": f"{letra}{k} t", "length": 20000,
                           "id": f"trk-{letra}{k}", "recording": {"id": f"rec-{letra}{k}"}})
    return {"id": rid, "title": "Disco", "date": "1989-01-01",
            "artist-credit": [{"name": "Phil Collins", "artist": {"id": "art"}}],
            "media": [{"format": '12" Vinyl', "position": 1, "tracks": pistas}]}


EDS = {RGID: [_release("lp-1"), _release("lp-2")]}
SILENCIOS = [(0.0, 2.0), (498.0, 500.0)]
# Cada canción 40 s en 10 grupos: A1 2–42, A2 50–90 …, silencio de 3 s entre ellas.
CORTES = [(2 + 48 * k, 42 + 48 * k) for k in range(10)]
SILENCIOS += [(42 + 48 * k - 1, 50 + 48 * k + 1) for k in range(9)]


def _grupos(n=5):
    pos = [f"A{k}" for k in range(1, 6)] + [f"B{k}" for k in range(1, 6)]
    return [{"posiciones": [pos[k]], "inicio": CORTES[k][0], "fin": CORTES[k][1], "confianza": "alta",
             "nota": f"nota {pos[k]}"} for k in range(n)]


def decision(**kw):
    d = {"rgid": RGID, "release_id": "lp-1", "inicio": 0.0, "fin": DURACION, "grupos": _grupos()}
    d.update(kw)
    return {"resumen": "x", "discos": [d]}


def nivel(t):
    return -20.0


def validar(dec, nivel_min=nivel, silencios=None, albumes=None, coleccion=None, oidos=None,
            segmentos=None):
    return rv.validar(dec, segmentos if segmentos is not None else [], EDS,
                      SILENCIOS if silencios is None else silencios, DURACION, nivel_min,
                      {} if albumes is None else albumes, set() if coleccion is None else coleccion,
                      {RGID} if oidos is None else oidos)


def test_decision_buena():
    segs, motivo = validar(decision())
    assert motivo == "ok" and len(segs) == 1
    s = segs[0]
    assert len(s["grupos"]) == 5 and all(isinstance(g, cortes.Grupo) for g in s["grupos"])
    assert [g.indices for g in s["grupos"]] == [[k] for k in range(5)]
    assert all(g.guardar and g.motivo == "ok" for g in s["grupos"])
    assert s["rgid"] == RGID and s["cara"].release_id == "lp-1" and s["release"]["id"] == "lp-1"
    assert s["cara"].canciones[0]["posicion"] == "A1" and s["w0"] == 0.0 and s["w1"] == DURACION
    assert s["notas"]["A1"] == "nota A1" and s["linea"]["album"] == "Disco"


def test_grupo_fuera_de_la_toma():
    d = decision()
    d["discos"][0]["grupos"][4]["fin"] = 600.0
    segs, m = validar(d)
    assert segs is None and "A5" in m


def test_tramo_fuera_de_la_toma():
    segs, m = validar(decision(fin=900.0))
    assert segs is None and "900" in m


def test_grupo_fuera_del_tramo():
    segs, m = validar(decision(inicio=100.0))
    assert segs is None and "A1" in m


def test_solape():
    d = decision()
    d["discos"][0]["grupos"][1]["inicio"] = 40.0
    segs, m = validar(d, nivel_min=lambda t: -50.0)
    assert segs is None and "A2" in m and "solape" in m


def test_desorden():
    d = decision()
    gs = d["discos"][0]["grupos"]
    gs[0], gs[1] = gs[1], gs[0]
    segs, m = validar(d)
    assert segs is None and ("A1" in m)


def test_posicion_inexistente():
    d = decision()
    d["discos"][0]["grupos"][2]["posiciones"] = ["A9"]
    segs, m = validar(d)
    assert segs is None and "A9" in m


def test_posicion_repetida():
    d = decision()
    d["discos"][0]["grupos"][2]["posiciones"] = ["A1"]
    segs, m = validar(d)
    assert segs is None and "A1" in m and "repetida" in m


def test_posiciones_no_consecutivas():
    d = decision()
    d["discos"][0]["grupos"][0]["posiciones"] = ["A1", "A3"]
    segs, m = validar(d)
    assert segs is None and "A1+A3" in m


def test_descarte_de_posicion_guardada():
    d = decision()
    d["discos"][0]["descartes"] = [{"posiciones": ["A1"], "nota": "x"}]
    segs, m = validar(d)
    assert segs is None and "A1" in m


def test_corte_en_plena_musica():
    d = decision()
    d["discos"][0]["grupos"][1]["inicio"] = 52.0
    d["discos"][0]["grupos"][0]["fin"] = 52.0
    segs, m = validar(d, silencios=[(0.0, 2.0), (498.0, 500.0)])
    assert segs is None and "52" in m and "plena música" in m


def test_mismo_corte_con_nivel_bajo_vale():
    d = decision()
    d["discos"][0]["grupos"][1]["inicio"] = 52.0
    d["discos"][0]["grupos"][0]["fin"] = 52.0
    segs, m = validar(d, silencios=[(0.0, 2.0), (498.0, 500.0)], nivel_min=lambda t: -45.0)
    assert segs is not None and m == "ok"


def test_grupo_de_25_s():
    d = decision()
    d["discos"][0]["grupos"][0]["fin"] = 27.0
    segs, m = validar(d, nivel_min=lambda t: -50.0)
    assert segs is None and "A1" in m and "25" in m


def test_release_distinto_del_album_guardado():
    segs, m = validar(decision(release_id="lp-2"),
                      albumes={RGID: {"release_id": "lp-1", "grabadas": [], "regrabar": False}})
    assert segs is None and "lp-2" in m and "lp-1" in m


def test_release_del_album_guardado_manda():
    segs, m = validar(decision(release_id=None),
                      albumes={RGID: {"release_id": "lp-2", "grabadas": [], "regrabar": False}})
    assert segs is not None and segs[0]["cara"].release_id == "lp-2"


def test_release_que_no_es_del_disco():
    segs, m = validar(decision(release_id="otro"))
    assert segs is None and "otro" in m


def test_disco_sin_respaldo():
    segs, m = validar(decision(discogs_release=5), oidos=set(), coleccion={7})
    assert segs is None and "sin respaldo" in m


def test_respaldo_por_coleccion():
    segs, m = validar(decision(discogs_release=7), oidos=set(), coleccion={7})
    assert segs is not None


def test_respaldo_por_album_guardado():
    segs, m = validar(decision(), oidos=set(),
                      albumes={RGID: {"release_id": "lp-1", "grabadas": [], "regrabar": False}})
    assert segs is not None


def test_rgid_nulo_aun_no_soportado():
    segs, m = validar(decision(rgid=None, release_id=None, discogs_release=7), coleccion={7})
    assert segs is None and "aún no soportado" in m


def test_tramos_solapados_de_dos_discos():
    d = decision(inicio=0.0, fin=300.0)
    d["discos"][0]["grupos"] = _grupos(5)[:5]
    otro = deepcopy(d["discos"][0])
    otro["inicio"], otro["fin"] = 200.0, 500.0
    otro["grupos"] = [{"posiciones": ["B1"], "inicio": 250.0, "fin": 290.0}]
    d["discos"].append(otro)
    segs, m = validar(d, nivel_min=lambda t: -50.0)
    assert segs is None and "solapan" in m


def test_posicion_repetida_entre_discos_no_es_error_pero_dos_discos_ok():
    d = decision(inicio=0.0, fin=250.0)
    d["discos"][0]["grupos"] = _grupos(5)[:5]
    otro = deepcopy(d["discos"][0])
    otro["inicio"], otro["fin"] = 250.0, 500.0
    otro["grupos"] = [{"posiciones": ["A1"], "inicio": 260.0, "fin": 300.0}]
    d["discos"].append(otro)
    segs, m = validar(d, nivel_min=lambda t: -50.0)
    assert segs is not None and [s["w0"] for s in segs] == [0.0, 250.0]


def test_sin_discos():
    segs, m = validar({"resumen": "x", "discos": []})
    assert segs is None and m


def test_linea_de_un_segmento_previo():
    previa = {"rgid": RGID, "linea": {"album": "Álbum de Shazam", "ano": "1990"}, "oidas": ["a"]}
    segs, _ = validar(decision(), segmentos=[previa])
    assert segs[0]["linea"]["album"] == "Álbum de Shazam"


def test_compatible_con_pistas():
    segs, _ = validar(decision())
    assert segs[0]["cara"].canciones == _pistas_en_vinilo(EDS[RGID][0])


def test_encargo():
    toma = {"nombre": "123", "flac": Path("/vinilos/.tomas/123.flac")}
    meta = {"inicio": "2026-12-08T11:03:08+01:00", "duracion": 500.0, "silencios": [(0.0, 2.0)],
            "motivo": "silencio"}
    lineas = [{"_t": 4.8, "offset": -9.69, "cancion": "A1 t", "artista": "X", "musicbrainz": RGID,
               "album": "Disco", "captura": "secreto"}]
    segs, _ = validar(decision())
    e = rv.encargo(toma, meta, lineas, segs, {RGID: {"release_id": "lp-1", "grabadas": [],
                                                    "regrabar": False}}, "/srv/vinilos")
    assert e["flac"] == "/srv/vinilos/.tomas/123.flac" and e["toma"] == "123" and e["version"] == 1
    assert e["silencios"] == [[0.0, 2.0]] and e["reconocidas"][0]["t"] == 4.8
    assert "captura" not in e["reconocidas"][0]
    p = e["propuesta"][0]
    assert p["rgid"] == RGID and p["release_id"] == "lp-1" and p["grupos"][0]["posiciones"] == ["A1"]
    json.dumps(e)


def test_escribir_y_leer(tmp_path):
    assert rv.leer_decision(tmp_path) is None
    (tmp_path / "decision.json").write_text("{no")
    assert rv.leer_decision(tmp_path) is None
    rv.escribir(tmp_path, "decision.json", {"a": "ñ"})
    assert rv.leer_decision(tmp_path) == {"a": "ñ"}
    rv.escribir(tmp_path, "error.txt", "fallo")
    assert (tmp_path / "error.txt").read_text() == "fallo"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["decision.json", "error.txt"]


def test_escribir_atomico(tmp_path):
    grande = {"x": ["y" * 100] * 20000}
    rv.escribir(tmp_path, "decision.json", grande)
    parar, fallos, lecturas = threading.Event(), [], [0]

    def lector():
        while not parar.is_set():
            try:
                d = json.loads((tmp_path / "decision.json").read_text())
                if d != grande:
                    fallos.append("parcial")
                lecturas[0] += 1
            except Exception as e:  # noqa: BLE001
                fallos.append(repr(e))

    t = threading.Thread(target=lector)
    t.start()
    try:
        for _ in range(200):
            rv.escribir(tmp_path, "decision.json", grande)
    finally:
        parar.set()
        t.join()
    assert lecturas[0] > 0 and not fallos
