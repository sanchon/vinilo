"""Tests de cortes.py: dónde se corta cada canción (tomas sintéticas)."""

from grabar.cortes import cortar

D = 200.0        # duración de cada pista en MusicBrainz


def pistas(posiciones):
    return [{"posicion": p, "titulo": p, "duracion": D} for p in posiciones]


def toma(huecos, previo=2.0, cola=2.0, ultima=D):
    """Pistas de D s seguidas; huecos[k] = silencio tras la pista k (0 = sin
    silencio). Devuelve (inicios reales, silencios, duración de la toma)."""
    t, inicios, silencios = previo, [], [(0.0, previo)] if previo else []
    for k, h in enumerate(huecos + [None]):
        inicios.append(t)
        largo = ultima if h is None else D
        t += largo
        if h:
            silencios.append((t, t + h))
            t += h
    if cola:
        silencios.append((t, t + cola))
        t += cola
    return inicios, silencios, t


def resumen(grupos):
    return [(g.indices, g.confianza, g.motivo, g.guardar) for g in grupos]


def test_huecos_normales():
    inicios, sil, dur = toma([3, 3, 3, 3])
    anclas = [(0, inicios[0]), (2, inicios[2]), (4, inicios[4])]
    grupos = cortar(pistas(["A1", "A2", "A3", "A4", "A5"]), anclas, sil, dur)
    assert resumen(grupos) == [([i], "alta", "ok", True) for i in range(5)]
    assert abs(grupos[0].inicio - 2.0) < 0.01 and abs(grupos[0].fin - (202 + 1.5)) < 0.01
    assert abs(grupos[-1].fin - (dur - 2.0)) < 0.01


def test_desfase_constante():
    # El reconocedor oye el MP3 4,5 s antes que el FLAC del grabador: las
    # anclas llegan adelantadas. Corregido, los cortes son los mismos y de
    # confianza alta (sin corregir, a 4,5 s, serían de confianza media).
    inicios, sil, dur = toma([3, 3, 3, 3])
    base = cortar(pistas(["A1", "A2", "A3", "A4", "A5"]),
                  [(i, inicios[i]) for i in (0, 2, 4)], sil, dur)
    grupos = cortar(pistas(["A1", "A2", "A3", "A4", "A5"]),
                    [(i, inicios[i] - 4.5) for i in (1, 2, 3)], sil, dur)
    assert resumen(grupos) == resumen(base)
    assert all(abs(a.inicio - b.inicio) < 0.01 and abs(a.fin - b.fin) < 0.01
               for a, b in zip(grupos, base))


def test_cara_sin_silencios_un_solo_fichero():
    inicios, sil, dur = toma([0] * 6)
    anclas = [(i, inicios[i]) for i in range(7)]
    grupos = cortar(pistas([f"A{i}" for i in range(1, 8)]), anclas, sil, dur)
    assert resumen(grupos) == [(list(range(7)), "sin_corte", "ok", True)]


def test_trozo_encadenado():
    inicios, sil, dur = toma([3, 3, 0, 0])
    anclas = [(i, inicios[i]) for i in range(5)]
    grupos = cortar(pistas(["B1", "B2", "B3", "B4", "B5"]), anclas, sil, dur)
    assert [g.indices for g in grupos] == [[0], [1], [2, 3, 4]]
    assert grupos[2].confianza == "sin_corte" and grupos[2].guardar


def test_vuelta_lenta_y_rapida_mismo_resultado():
    res = []
    for vuelta in (15, 120):
        inicios, sil, dur = toma([3, 3, vuelta, 3, 3])
        anclas = [(i, inicios[i]) for i in (0, 2, 3, 5)]
        res.append(resumen(cortar(pistas(["A1", "A2", "A3", "B1", "B2", "B3"]), anclas, sil, dur)))
    assert res[0] == res[1] == [([i], "alta", "ok", True) for i in range(6)]


def test_aguja_levantada_a_mitad():
    # Se levanta la aguja a los 60 s de A5 (la toma se corta ahí); A6 no sonó.
    inicios, sil, dur = toma([3, 3, 3, 3], cola=0, ultima=60.0)
    anclas = [(0, inicios[0]), (2, inicios[2]), (4, inicios[4])]
    grupos = cortar(pistas(["A1", "A2", "A3", "A4", "A5", "A6"]), anclas, sil, dur)
    assert resumen(grupos)[:4] == [([i], "alta", "ok", True) for i in range(4)]
    assert (grupos[4].motivo, grupos[4].guardar) == ("a_medias", False)
    assert (grupos[5].motivo, grupos[5].guardar) == ("fuera", False)


def test_pista_sin_ancla_entre_dos():
    inicios, sil, dur = toma([3, 3])
    grupos = cortar(pistas(["A1", "A2", "A3"]), [(0, inicios[0]), (2, inicios[2])], sil, dur)
    assert resumen(grupos) == [([i], "alta", "ok", True) for i in range(3)]


def test_toma_empezada_a_mitad():
    # La toma empieza a los 100 s de A1 (sin previos: ya sonaba música).
    inicios, sil, dur = toma([3, 3], previo=0, ultima=D)
    sil = [(a - 100, b - 100) for a, b in sil]
    dur -= 100
    anclas = [(0, -100.0), (1, inicios[1] - 100), (2, inicios[2] - 100)]
    grupos = cortar(pistas(["A1", "A2", "A3"]), anclas, sil, dur)
    assert (grupos[0].motivo, grupos[0].guardar) == ("a_medias", False)
    assert resumen(grupos)[1:] == [([1], "alta", "ok", True), ([2], "alta", "ok", True)]


def test_pista_sin_ancla_al_final_solo_con_borde_limpio():
    # A3 no se reconoció y está tras la última ancla: vale porque la toma
    # acaba con su cola de silencio (plato parado).
    inicios, sil, dur = toma([3, 3])
    grupos = cortar(pistas(["A1", "A2", "A3"]), [(0, inicios[0]), (1, inicios[1])], sil, dur)
    assert resumen(grupos)[2] == ([2], "alta", "ok", True)


def test_mas_larga_se_guarda_y_se_marca():
    inicios, sil, dur = toma([3, 3], ultima=230.0)
    grupos = cortar(pistas(["A1", "A2", "A3"]), [(i, inicios[i]) for i in range(3)], sil, dur)
    assert (grupos[2].motivo, grupos[2].guardar) == ("larga", True)


def test_sin_anclas_es_vacio():
    inicios, sil, dur = toma([3])
    assert cortar(pistas(["A1", "A2"]), [], sil, dur) == []


def test_pista_que_no_sono_tras_el_final_esta_fuera():
    # La toma acaba (plato parado) tras A3; A4 empezaría justo en la cola de
    # 2 s: no sonó, no es una canción a medias.
    inicios, sil, dur = toma([3, 3])
    grupos = cortar(pistas(["A1", "A2", "A3", "A4", "A5"]), [(i, inicios[i]) for i in range(3)],
                    sil, dur)
    assert resumen(grupos)[:3] == [([i], "alta", "ok", True) for i in range(3)]
    assert [g.motivo for g in grupos[3:]] == ["fuera", "fuera"]


def test_vuelta_con_chasquidos_es_un_solo_silencio():
    # Los chasquidos de la aguja al dar la vuelta parten el silencio en trozos
    # (ventanas sueltas por encima del umbral). Cuenta como uno: cada
    # canción se queda con 2 s y los crujidos se descartan.
    inicios, sil, dur = toma([3, 3, 120, 3, 3])
    a, b = next(s for s in sil if s[1] - s[0] == 120)
    # Huecos de 0,5 s, 1 s y 1,5 s (el golpe de la aguja al bajar, Köln 2026-11-29).
    trozos = [(a, a + 30), (a + 30.5, a + 70), (a + 71, a + 117), (a + 118.5, b)]
    sil = [s for s in sil if s != (a, b)] + trozos
    sil.sort()
    anclas = [(i, inicios[i]) for i in (0, 2, 3, 5)]
    grupos = cortar(pistas(["A1", "A2", "A3", "B1", "B2", "B3"]), anclas, sil, dur)
    assert resumen(grupos) == [([i], "alta", "ok", True) for i in range(6)]
    assert abs(grupos[2].fin - (a + 2)) < 0.01 and abs(grupos[3].inicio - (b - 2)) < 0.01


def test_anclas_desplazadas_tras_la_vuelta_se_corta_en_la_vuelta():
    # …But Seriously, 2026-11-29: Shazam dio para B1 un inicio 44 s tarde
    # (lejos de cualquier silencio). Lo que Shazam oyó sí es seguro: el
    # último trozo de A3 está dentro de A3 y el primero de B1 dentro de B1,
    # así que el corte es el silencio de la vuelta, que está entre los dos.
    inicios, sil, dur = toma([3, 3, 70, 3, 3])
    anclas = [(0, inicios[0]), (1, inicios[1]), (2, inicios[2]), (3, inicios[3] + 44),
              (4, inicios[4]), (5, inicios[5])]
    oidos = [(i, inicios[i] + 100) for i in range(6)]
    grupos = cortar(pistas(["A1", "A2", "A3", "B1", "B2", "B3"]), anclas, sil, dur, oidos)
    assert [g.indices for g in grupos] == [[i] for i in range(6)]
    assert all(g.guardar and g.motivo == "ok" for g in grupos)
    assert grupos[3].confianza == "media"
    a, b = sil[3]
    assert abs(grupos[2].fin - (a + 2)) < 0.01 and abs(grupos[3].inicio - (b - 2)) < 0.01


def test_el_corte_no_salta_por_encima_de_lo_oido():
    # Con el inicio previsto de B1 6 s antes del silencio B1/B2, ese
    # silencio no vale: tiene que estar antes del primer trozo oído de B1.
    inicios, sil, dur = toma([3, 3, 70, 3, 3])
    anclas = [(0, inicios[0]), (2, inicios[2]), (3, inicios[4] - 6), (4, inicios[4]),
              (5, inicios[5])]
    oidos = [(0, inicios[0] + 50), (2, inicios[2] + 50), (3, inicios[3] + 30),
             (4, inicios[4] + 50), (5, inicios[5] + 50)]
    grupos = cortar(pistas(["A1", "A2", "A3", "B1", "B2", "B3"]), anclas, sil, dur, oidos)
    assert [g.indices for g in grupos] == [[i] for i in range(6)]
    a, b = sil[3]
    assert abs(grupos[3].inicio - (b - 2)) < 0.01


def test_trozo_que_empieza_antes_de_la_cancion():
    # Köln, 2026-11-29: el primer trozo de «Part II a» empezó en la vuelta
    # (offset −1: un poco antes que la música). Lo seguro es que el FINAL del
    # trozo está dentro de la pista, no su principio.
    inicios, sil, dur = toma([3, 3, 70, 3, 3])
    anclas = [(i, inicios[i]) for i in range(6)]
    oidos = [(i, inicios[i] + 100) for i in range(6)]
    oidos[3] = (3, inicios[3] - 3)
    grupos = cortar(pistas(["A1", "A2", "A3", "B1", "B2", "B3"]), anclas, sil, dur, oidos)
    assert [g.indices for g in grupos] == [[i] for i in range(6)]
    assert grupos[3].confianza == "alta"


def test_cara_sin_anclas_tras_la_vuelta_se_coloca_desde_su_cara():
    # The Immaculate Collection, 2026-12-08: Shazam no reconoció B1–B3. Desde
    # A4 (sumando duraciones) caían 60 s antes, en la vuelta; se colocan desde
    # B4, restando. Antes salían dos grupos de duración negativa y B1–B3
    # juntas como «B3».
    inicios, sil, dur = toma([3, 3, 3, 60, 2, 4, 3])
    anclas = [(i, inicios[i]) for i in (0, 1, 2, 3, 7)]
    oidos = [(i, inicios[i] + 100) for i in (0, 1, 2, 3, 7)]
    grupos = cortar(pistas(["A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4"]), anclas, sil, dur,
                    oidos)
    assert [(g.indices, g.motivo, g.guardar) for g in grupos] == [([i], "ok", True) for i in range(8)]
    a, b = sil[4]
    assert abs(grupos[3].fin - (a + 2)) < 0.01 and abs(grupos[4].inicio - (b - 2)) < 0.01
    # Cada corte de la cara B, en el silencio que hay justo antes de su pista.
    assert all(inicios[k] - h < grupos[k].inicio < inicios[k] for k, h in ((5, 2), (6, 4), (7, 3)))


def test_un_silencio_ya_usado_no_vale_para_el_corte_siguiente():
    # A2 y A3 sin ancla y con la duración de A1 mal en MusicBrainz: sus
    # inicios previstos caen lejos de todo silencio, y el más largo entre lo
    # oído es el de A1/A2. Ya se cortó allí: A2/A3 tiene que ir después.
    inicios, sil, dur = toma([10, 3, 3])
    canciones = pistas(["A1", "A2", "A3", "A4"])
    canciones[0]["duracion"] = 170.0
    grupos = cortar(canciones, [(0, inicios[0]), (3, inicios[3])], sil, dur,
                    [(0, inicios[0] + 50), (3, inicios[3] + 50)])
    assert [g.indices for g in grupos] == [[0], [1], [2], [3]]
    assert all(g.fin > g.inicio for g in grupos)
    assert abs(grupos[2].inicio - (inicios[2] - 1.5)) < 0.01


def test_oida_del_principio_al_final_aunque_salga_corta():
    # Rescue Me, 2026-12-08: entra y se apaga por debajo del umbral y salen
    # 11 s menos que en MusicBrainz, pero Shazam la oyó a los 7 s y a 15 s
    # del final: sonó entera.
    inicios, sil, dur = toma([3, 3], ultima=D - 15)
    oidos = [(0, inicios[0] + 50), (1, inicios[1] + 50), (2, inicios[2] + 5),
             (2, inicios[2] + D - 30)]
    grupos = cortar(pistas(["A1", "A2", "A3"]), [(i, inicios[i]) for i in range(3)], sil, dur,
                    oidos)
    assert (grupos[2].motivo, grupos[2].guardar) == ("ok", True)
    # Sin el trozo del final no hay prueba: a medias.
    grupos = cortar(pistas(["A1", "A2", "A3"]), [(i, inicios[i]) for i in range(3)], sil, dur,
                    oidos[:3])
    assert (grupos[2].motivo, grupos[2].guardar) == ("a_medias", False)
