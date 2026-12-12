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


def _corte(d, t, fin1=83.0):
    """El corte entre A1 y A2 en el segundo t (A2 acaba en fin1)."""
    gs = d["discos"][0]["grupos"]
    gs[0]["fin"] = t
    gs[1]["inicio"], gs[1]["fin"] = t, fin1


def nivel(t):
    return -20.0


# Lo que oyó el reconocedor: una canción de cada edición cerca del principio de cada tramo.
OIDAS = [{"_t": t, "cancion": c} for t in (10.0, 260.0, 450.0) for c in ("A1 t", "A1 d")]


def validar(dec, nivel_min=nivel, silencios=None, albumes=None, coleccion=None, oidos=None,
            segmentos=None, lineas=None):
    return rv.validar(dec, segmentos if segmentos is not None else [], EDS,
                      SILENCIOS if silencios is None else silencios, DURACION, nivel_min,
                      {} if albumes is None else albumes, set() if coleccion is None else coleccion,
                      {RGID} if oidos is None else oidos, lineas=OIDAS if lineas is None else lineas)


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
    _corte(d, 43.0)
    segs, m = validar(d, silencios=[(0.0, 2.0), (498.0, 500.0)])
    assert segs is None and "43" in m and "plena música" in m


def test_mismo_corte_con_nivel_bajo_vale():
    d = decision()
    _corte(d, 43.0)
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


def _discogs(ident=7, letras="AB", n=5, dur=20.0):
    return {"id": ident, "artista": "Phil Collins", "titulo": "Disco D", "ano": 1990,
            "pistas": [{"posicion": f"{l}{k}", "titulo": f"{l}{k} d", "duracion": dur}
                       for l in letras for k in range(1, n + 1)]}


def sin_mb(**kw):
    return decision(rgid=None, release_id=None, discogs_release=7, **kw)


def validar_dg(dec, ed=None, coleccion=None, album_discogs=None, **kw):
    ed = _discogs() if ed is None else ed

    def consulta(i):
        if i != ed["id"]:
            raise FileNotFoundError(i)
        return ed
    return rv.validar(dec, [], EDS, SILENCIOS, DURACION, kw.get("nivel_min", nivel), {},
                      {7} if coleccion is None else coleccion, set(),
                      discogs_edicion=consulta, album_discogs=album_discogs,
                      lineas=kw.get("lineas", OIDAS))


def test_discogs_sin_edicion_en_vinilo_se_guarda_con_la_lista_de_discogs():
    segs, m = validar_dg(sin_mb())
    assert m == "ok" and len(segs) == 1
    s = segs[0]
    assert s["rgid"] is None and s["discogs_release"] == 7 and s["cara"].release_id is None
    c = s["cara"].canciones
    assert [x["posicion"] for x in c][:3] == ["A1", "A2", "A3"] and c[0]["titulo"] == "A1 d"
    assert [x["numero"] for x in c] == list(range(1, 11)) and {x["total"] for x in c} == {10}
    assert {x["disco"] for x in c} == {1} and {x["discos"] for x in c} == {1}
    assert c[0]["duracion"] == 20.0 and c[0]["artista"] == "Phil Collins"
    assert s["release"]["titulo"] == "Disco D" and s["linea"]["album"] == "Disco D"
    assert s["linea"]["ano"] == "1990" and s["notas"]["A1"] == "nota A1"
    assert len(s["grupos"]) == 5 and s["w0"] == 0.0


def test_discogs_caras_c_d_son_el_disco_2():
    ed = _discogs(letras="ABCD")
    segs, m = validar_dg(sin_mb(), ed=ed)
    assert m == "ok", m
    c = segs[0]["cara"].canciones
    assert [(x["posicion"], x["disco"], x["discos"]) for x in c if x["posicion"] in ("B3", "C1", "D3")] \
        == [("B3", 1, 2), ("C1", 2, 2), ("D3", 2, 2)]
    assert [x["numero"] for x in c] == list(range(1, 21))


def test_discogs_fuera_de_la_coleccion():
    segs, m = validar_dg(sin_mb(), coleccion={8})
    assert segs is None and "colección" in m


def test_discogs_release_obligatorio_con_rgid_nulo():
    segs, m = validar_dg(decision(rgid=None, release_id=None))
    assert segs is None and "discogs_release" in m


def test_discogs_edicion_no_consultada():
    segs, m = validar_dg(sin_mb(), ed=_discogs(ident=9))
    assert segs is None and "edición de Discogs 7 no consultada" in m


def test_discogs_sin_funcion_de_consulta_rechaza():
    segs, m = rv.validar(sin_mb(), [], EDS, SILENCIOS, DURACION, nivel, {}, {7}, set(), lineas=OIDAS)
    assert segs is None and "no consultada" in m


def test_discogs_posicion_inexistente():
    d = sin_mb()
    d["discos"][0]["grupos"][0]["posiciones"] = ["Z9"]
    segs, m = validar_dg(d)
    assert segs is None and "Z9" in m and "posición que no existe" in m


def test_discogs_posiciones_sin_letra_de_cara():
    ed = _discogs()
    for i, p in enumerate(ed["pistas"], 1):
        p["posicion"] = str(i)
    d = sin_mb()
    d["discos"][0]["grupos"][0]["posiciones"] = ["1"]
    segs, m = validar_dg(d, ed=ed)
    assert segs is None and "cara" in m


def test_discogs_aplica_las_reglas_de_siempre():
    segs, m = validar_dg(sin_mb(), nivel_min=lambda t: -20.0, ed=_discogs(dur=5.0))
    assert segs is None and "demasiado para" in m
    d = sin_mb()
    _corte(d, 43.0)
    segs, m = rv.validar(d, [], EDS, [(0.0, 2.0), (498.0, 500.0)], DURACION, nivel, {}, {7}, set(),
                         discogs_edicion=lambda i: _discogs(), lineas=OIDAS)
    assert segs is None and "plena música" in m


def test_discogs_album_existente_con_otra_edicion():
    segs, m = validar_dg(sin_mb(), album_discogs=lambda ed: {"discogs_release": 99})
    assert segs is None and "otra edición de Discogs" in m


def test_discogs_album_existente_misma_edicion():
    segs, m = validar_dg(sin_mb(), album_discogs=lambda ed: {"discogs_release": 7})
    assert m == "ok"
    segs, m = validar_dg(sin_mb(), album_discogs=lambda ed: None)
    assert m == "ok"


def test_rgid_nulo_sin_discogs_release_no_vale():
    segs, m = validar(decision(rgid=None, release_id=None))
    assert segs is None and "discogs_release" in m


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
    for dec in ({"resumen": "x"}, {"resumen": "x", "discos": "A"}, {"discos": None}):
        segs, m = validar(dec)
        assert segs is None and m


def test_discos_vacios_es_un_no_reconocido_valido():
    segs, m = validar({"resumen": "no sé qué disco es", "discos": []})
    assert segs == [] and m == "ok"


def test_validar_y_encargo_con_propuesta_vacia():
    segs, m = rv.validar(sin_mb(), [], EDS, SILENCIOS, DURACION, nivel, {}, {7}, set(),
                         discogs_edicion=lambda i: _discogs(), lineas=OIDAS)
    assert m == "ok" and len(segs) == 1
    enc = rv.encargo({"nombre": "1", "flac": Path("/vinilos/.tomas/1.flac")},
                     {"inicio": "2026-12-08T10:00:00+01:00", "duracion": 5.0, "silencios": [],
                      "motivo": "silencio"}, [], [], {}, "/srv/vinilos")
    assert enc["propuesta"] == [] and enc["albumes"] == {}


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


SIN_SIL = [(0.0, 2.0), (498.0, 500.0)]


# silencios de la toma salvo los de A1/A2 (los cambia cada test)
SIL_RESTO = [(0.0, 2.0), (38.0, 42.0), (82.0, 84.0), (97.0, 99.0), (137.0, 139.0), (145.0, 147.0),
             (185.0, 187.0), (193.0, 195.0), (233.0, 235.0), (498.0, 500.0)]


def test_corte_pasado_de_silencio_no_vale():
    d = decision()
    _corte(d, 42.8)      # el silencio acaba en 42: el corte está 0,8 s dentro de la música
    segs, m = validar(d, silencios=SIL_RESTO)
    assert segs is None and "43" in m
    _corte(d, 42.0)
    segs, m = validar(d, silencios=SIL_RESTO)
    assert segs is not None, m


def test_posiciones_fuera_de_orden_entre_grupos():
    d = decision()
    d["discos"][0]["grupos"][0]["posiciones"] = ["A2"]
    d["discos"][0]["grupos"][1]["posiciones"] = ["A1"]
    segs, m = validar(d)
    assert segs is None and "A1" in m and "orden" in m


def test_cara_b_antes_que_la_a_vale():
    d = decision()
    for g, p in zip(d["discos"][0]["grupos"], ["B1", "B2", "A1", "A2", "A3"]):
        g["posiciones"] = [p]
    segs, m = validar(d)
    assert segs is not None, m


def test_mismo_rgid_con_dos_ediciones():
    d = decision(inicio=0.0, fin=250.0)
    d["discos"][0]["grupos"] = _grupos(5)[:5]
    otro = deepcopy(d["discos"][0])
    otro["release_id"] = "lp-2"
    otro["inicio"], otro["fin"] = 250.0, 500.0
    otro["grupos"] = [{"posiciones": ["A1"], "inicio": 260.0, "fin": 300.0}]
    d["discos"].append(otro)
    segs, m = validar(d, nivel_min=lambda t: -50.0)
    assert segs is None and "lp-1" in m and "lp-2" in m


def test_discogs_release_no_hashable():
    for dr in ([1], {"a": 1}, True, "7"):
        segs, m = validar(decision(discogs_release=dr), oidos=set(), coleccion={1, 7})
        assert segs is None and "sin respaldo" in m


def test_descartes_posiciones_como_texto():
    d = decision()
    d["discos"][0]["descartes"] = [{"posiciones": "B5", "nota": "x"}]
    segs, m = validar(d)
    assert segs is None and "lista" in m


def test_basura_nunca_lanza():
    basura = [{}, {"discos": "x"}, {"discos": [None]}, {"discos": [{"rgid": RGID, "release_id": [1]}]},
              {"discos": [{"rgid": [1]}]},
              decision(grupos=[{"posiciones": [1], "inicio": 0, "fin": 90}]),
              decision(grupos=[None]), decision(inicio="a"),
              decision(descartes=5), decision(descartes=[None]), decision(descartes=[{"posiciones": [[1]]}])]
    for b in basura:
        segs, m = validar(b)
        assert segs is None and m, b
    segs, m = validar(None)
    assert segs is None and m


def _con_referencia(ms):
    ed = deepcopy(EDS)
    ed[RGID][0]["media"][0]["tracks"][0]["length"] = ms
    return ed


def test_grupo_demasiado_largo_para_su_referencia():
    d = decision(fin=800.0)
    d["discos"][0]["grupos"] = [{"posiciones": ["A1"], "inicio": 0.0, "fin": 702.0}]
    segs, m = rv.validar(d, [], _con_referencia(249700), [], 800.0, lambda t: -50.0, {}, set(), {RGID},
                         lineas=OIDAS)
    assert segs is None and "A1" in m and "11:42" in m and "4:10" in m


def test_grupo_mas_corto_que_la_referencia_vale():
    d = decision(fin=800.0)
    d["discos"][0]["grupos"] = [{"posiciones": ["A1"], "inicio": 0.0, "fin": 234.0}]
    segs, m = rv.validar(d, [], _con_referencia(321900), [], 800.0, lambda t: -50.0, {}, set(), {RGID},
                         lineas=OIDAS)
    assert segs is not None, m


def test_sin_referencia_no_se_comprueba_el_largo():
    d = decision(fin=800.0)
    d["discos"][0]["grupos"] = [{"posiciones": ["A1"], "inicio": 0.0, "fin": 702.0}]
    segs, m = rv.validar(d, [], _con_referencia(None), [], 800.0, lambda t: -50.0, {}, set(), {RGID},
                         lineas=OIDAS)
    assert segs is not None, m


def _linea(t, cancion):
    return {"_t": t, "cancion": cancion}


def test_discogs_sin_cancion_oida_en_su_lista_se_rechaza():
    segs, m = validar_dg(sin_mb(), lineas=[_linea(10.0, "Otra cosa"), _linea(20.0, "Y otra")])
    assert segs is None and "ninguna canción oída en su tramo está en esa edición" in m
    assert m.startswith("Discogs 7:")


def test_discogs_con_un_titulo_oido_coincidente_por_clave_vale():
    ed = _discogs()
    ed["pistas"][0]["titulo"] = "Canción Única"
    for oida in ("cancion unica", "CANCIÓN ÚNICA (Remix)", "Canción Única - Remastered 1999"):
        segs, m = validar_dg(sin_mb(), ed=ed, lineas=[_linea(10.0, "Nada"), _linea(30.0, oida)])
        assert m == "ok", (oida, m)


def test_discogs_la_cancion_oida_tiene_que_caer_en_el_tramo():
    ed = _discogs()
    d = sin_mb(inicio=100.0)
    d["discos"][0]["grupos"] = [{"posiciones": ["A1"], "inicio": 100.0, "fin": 140.0}]
    nivel_bajo = lambda t: -50.0
    segs, m = validar_dg(d, nivel_min=nivel_bajo, lineas=[_linea(50.0, "A1 d")])   # antes de su tramo
    assert segs is None and "ninguna canción oída" in m
    segs, m = validar_dg(d, nivel_min=nivel_bajo, lineas=[_linea(120.0, "A1 d")])
    assert m == "ok", m


def test_mb_con_rgid_oido_pero_sin_titulo_coincidente_en_su_tramo():
    segs, m = validar(decision(), lineas=[_linea(10.0, "Otra"), _linea(20.0, "Zzz")])
    assert segs is None and f"{RGID}: ninguna canción oída en su tramo está en esa edición" in m


def test_discos_vacios_con_propuesta_se_rechaza():
    seg, _ = validar(decision())
    segs, m = validar({"resumen": "x", "discos": []}, segmentos=seg)
    assert segs is None and "me quedo con la propuesta" in m


# Edición de Discogs sin lista de pistas (solo encabezados, como la 7345633):
# pi da las posiciones y los títulos, y lo oído tiene que cuadrar con el título.
ED_SIN_PISTAS = {"id": 7, "artista": "Wolfgang Amadeus Mozart", "ano": 1977, "pistas": [],
                 "titulo": "Sinfonía Nº 40 En Sol Menor, Kv 550 / Sinfonía Nº 35 En Re Mayor Kv 385"}
PISTAS_PI = [{"posicion": f"{l}{k}", "titulo": f"Movimiento {l}{k}"} for l in "AB" for k in range(1, 6)]
OIDAS_KV550 = [{"_t": 10.0, "cancion": "Sinfonie Nr. 40, g-Moll KV 550, Andante"}]


def test_discogs_sin_pistas_usa_las_de_pi():
    segs, m = validar_dg(sin_mb(pistas=PISTAS_PI), ed=ED_SIN_PISTAS, lineas=OIDAS_KV550)
    assert m == "ok" and len(segs) == 1
    c = segs[0]["cara"].canciones
    assert [x["posicion"] for x in c] == [p["posicion"] for p in PISTAS_PI]
    assert c[0]["titulo"] == "Movimiento A1" and c[0]["duracion"] is None
    assert c[0]["artista"] == "Wolfgang Amadeus Mozart" and {x["total"] for x in c} == {10}
    assert segs[0]["linea"]["album"] == ED_SIN_PISTAS["titulo"]


def test_discogs_sin_pistas_y_sin_las_de_pi_rechaza():
    segs, m = validar_dg(sin_mb(), ed=ED_SIN_PISTAS, lineas=OIDAS_KV550)
    assert segs is None and "no trae pistas" in m


def test_discogs_con_pistas_ignora_las_de_pi():
    segs, m = validar_dg(sin_mb(pistas=PISTAS_PI))
    assert m == "ok" and segs[0]["cara"].canciones[0]["titulo"] == "A1 d"


def test_pistas_de_pi_mal_formadas():
    for malas, motivo in (
            ([{"posicion": "A1"}] + PISTAS_PI[1:], "sin título"),
            ([{"posicion": "1", "titulo": "x"}] + PISTAS_PI[1:], "no es de una cara"),
            (PISTAS_PI + [PISTAS_PI[0]], "repite posiciones"),
            ("A1", "lista")):
        segs, m = validar_dg(sin_mb(pistas=malas), ed=ED_SIN_PISTAS, lineas=OIDAS_KV550)
        assert segs is None and motivo in m, (malas, m)


def test_pistas_de_pi_con_lo_oido_de_otro_disco_rechaza():
    segs, m = validar_dg(sin_mb(pistas=PISTAS_PI), ed=ED_SIN_PISTAS,
                         lineas=[{"_t": 10.0, "cancion": "I Cry For You (Instrumental Mix)"}])
    assert segs is None and "ninguna canción oída" in m
