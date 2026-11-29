"""Tests de caras.py con la fixture real de «…But Seriously» (Phil Collins)."""

import json
from pathlib import Path

from grabar.caras import clave, identificar

EDICIONES = json.loads((Path(__file__).parent / "fixtures" / "rg_but_seriously.json")
                       .read_text())["releases"]
LP = "6d5010d0-ca46-4ad1-b3c7-62779f6d600a"       # 1 LP, A1–A5 y B1–B5
CARA_A = ["Hang In Long Enough", "That’s Just the Way It Is", "Find a Way to My Heart",
          "Colours", "Father to Son"]
CARA_B = ["Another Day in Paradise", "All of My Life",
          "Something Happened on the Way to Heaven", "Do You Remember?",
          "I Wish It Would Rain Down"]


def solo_lp():
    """Las ediciones en CD y el LP sencillo (el doble y los otros LP fuera, para
    saber qué edición debe salir)."""
    return [r for r in EDICIONES
            if r["id"] == LP or all("Vinyl" not in (m.get("format") or "") for m in r["media"])]


def test_cara_a_completa():
    cara = identificar(solo_lp(), CARA_A)
    assert cara.letras == ["A"] and cara.completa and cara.release_id == LP
    assert [c["posicion"] for c in cara.canciones] == ["A1", "A2", "A3", "A4", "A5"]
    primera = cara.canciones[0]
    assert (primera["posicion"], primera["titulo"], primera["duracion"]) == \
        ("A1", "Hang In Long Enough", 285.0)


def test_cara_a_sin_la_ultima_no_es_completa():
    cara = identificar(solo_lp(), CARA_A[:-1])
    assert cara.letras == ["A"] and not cara.completa


def test_cara_a_sin_la_primera_no_es_completa():
    cara = identificar(solo_lp(), CARA_A[1:])
    assert cara.letras == ["A"] and not cara.completa


def test_caras_juntas():
    cara = identificar(solo_lp(), CARA_A + CARA_B)
    assert cara.letras == ["A", "B"] and cara.completa
    assert len(cara.canciones) == 10


def test_cara_b_completa():
    cara = identificar(solo_lp(), CARA_B)
    assert cara.letras == ["B"] and cara.completa


def test_titulos_con_coletilla_y_apostrofo():
    oidas = ["Hang in Long Enough (2016 Remastered)", "That's Just the Way It Is",
             "Find a Way to My Heart - 2016 Remaster", "Colours", "Father To Son"]
    cara = identificar(solo_lp(), oidas)
    assert cara.letras == ["A"] and cara.completa
    assert clave("I’ve") == clave("I've")
    assert clave("Una Calle de Paris") == clave("Una calle de París")


def test_falso_positivo_a_media_cara_se_ignora():
    oidas = CARA_A[:2] + ["Sussudio"] + CARA_A[2:]
    cara = identificar(solo_lp(), oidas)
    assert cara.letras == ["A"] and cara.completa and cara.release_id == LP


def test_una_sola_oida_que_no_esta_no_identifica():
    assert identificar(solo_lp(), ["Hang In Long Enough", "Sussudio", "Easy Lover"]) is None


def test_caras_no_consecutivas_no_valen():
    # «Do You Remember?» y «Find a Way to My Heart»: B4 y A3 en los LP sencillos,
    # A3 y D3 en el doble. El doble no puede salir (caras A y D).
    cara = identificar(EDICIONES, ["Do You Remember?", "Find a Way to My Heart"])
    assert cara is not None and not cara.release_id.startswith("5b1badf5")
    assert cara.letras == ["A", "B"]


def test_gana_la_del_mismo_orden():
    # «Something Happened…» y «Colours»: B1 y B2 en el doble, B3 y A4 en los
    # sencillos. Valen todas; gana la que las tiene en el orden en que sonaron.
    cara = identificar(EDICIONES, ["Something Happened on the Way to Heaven", "Colours"])
    assert cara.release_id.startswith("5b1badf5") and cara.letras == ["B"]
    cara = identificar(EDICIONES, ["Colours", "Something Happened on the Way to Heaven"])
    assert not cara.release_id.startswith("5b1badf5") and cara.letras == ["A", "B"]


def test_sin_edicion_en_vinilo_es_none():
    solo_cd = [r for r in EDICIONES
               if all("Vinyl" not in (m.get("format") or "") for m in r["media"])]
    assert identificar(solo_cd, CARA_A) is None


KOLN = json.loads((Path(__file__).parent / "fixtures" / "rg_koln_concert.json")
                  .read_text())["releases"]          # 1.ª: caras I–IV (ECM, 1975); 2.ª: A–D


def test_caras_en_romanos_se_llaman_con_letras():
    # The Köln Concert: una parte por cara. La edición original numera las
    # caras I–IV; sin traducir saldría «Cara III» (2026-11-29).
    cara = identificar(KOLN[:1], ["Köln, January 24, 1975, Part II b (Live)"])
    assert cara.letras == ["C"] and cara.completa
    assert [(c["posicion"], c["titulo"]) for c in cara.canciones] == \
        [("III", "Köln, January 24, 1975, Part II b")]
    juntas = identificar(KOLN[:1], ["Köln, January 24, 1975, Part I (Live)",
                                    "Köln, January 24, 1975, Part II a (Live)"])
    assert juntas.letras == ["A", "B"] and juntas.completa


def test_letra_romana_con_numero_es_una_letra():
    from grabar.caras import _letra
    assert _letra("III") == "C" and _letra("IV") == "D" and _letra("I") == "A"
    assert _letra("I3") == "I" and _letra("A1") == "A" and _letra("C") == "C"


def test_canciones_traen_numero_y_ids():
    cara = identificar(solo_lp(), CARA_B)
    b1 = cara.canciones[0]
    assert b1["posicion"] == "B1" and b1["numero"] == 6 and b1["total"] == 10
    assert b1["disco"] == 1 and b1["discos"] == 1
    assert b1["recording_id"] and b1["track_id"] and b1["artista"] == "Phil Collins"
    koln = identificar(KOLN[:1], ["Köln, January 24, 1975, Part II b (Live)"])
    c = koln.canciones[0]
    assert c["numero"] == 3 and c["disco"] == 2 and c["discos"] == 2 and c["total"] == 4
