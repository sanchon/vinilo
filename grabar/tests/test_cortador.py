"""Tests de cortador.py con PCM sintético (48 kHz, estéreo, s16le)."""

import math
import random
import struct

from grabar.cortador import BYTES_POR_S, CIERRE_S, Cortador, nivel_db


def musica(s: float, db: float = -20.0) -> bytes:
    """Seno de 1 kHz con RMS de *db* dBFS."""
    amp = 32768 * 10 ** (db / 20) * math.sqrt(2)
    n = int(48000 * s)
    return b"".join(struct.pack("<hh", v, v) for v in
                    (int(amp * math.sin(2 * math.pi * 1000 * i / 48000)) for i in range(n)))


def surco(s: float, db: float = -50.0) -> bytes:
    """Ruido uniforme con RMS de *db* dBFS (los chasquidos del surco)."""
    rnd = random.Random(7)
    a = 32768 * 10 ** (db / 20) * math.sqrt(3)
    n = int(48000 * s)
    return b"".join(struct.pack("<hh", v, v) for v in
                    (int(rnd.uniform(-a, a)) for _ in range(n)))


def ceros(s: float) -> bytes:
    return bytes(int(BYTES_POR_S * s))


def pasar(c: Cortador, datos: bytes, trozo: int | None = None) -> list:
    if trozo is None:
        return c.alimentar(datos)
    ev = []
    for i in range(0, len(datos), trozo):
        ev += c.alimentar(datos[i:i + trozo])
    return ev


def segundos_de_audio(eventos) -> float:
    return sum(len(d) for t, d in eventos if t == "audio") / BYTES_POR_S


def tipos(eventos):
    return [(t, d) for t, d in eventos if t != "audio"]


def test_nivel_db():
    assert abs(nivel_db(musica(0.5)) - -20) < 0.3
    assert abs(nivel_db(surco(0.5)) - -50) < 0.5
    assert nivel_db(ceros(0.5)) == float("-inf")


def test_no_empieza_con_surco_ni_silencio():
    c = Cortador()
    assert pasar(c, surco(60)) == []
    assert pasar(c, ceros(10)) == []


def test_empieza_con_musica_y_guarda_2s_previos():
    c = Cortador()
    ev = pasar(c, surco(10) + musica(5))
    assert tipos(ev) == [("empieza", None)]
    assert abs(segundos_de_audio(ev) - 7) < 1e-9


def test_hueco_entre_canciones_no_cierra():
    c = Cortador()
    ev = pasar(c, musica(30) + surco(4) + musica(30) + surco(44))
    assert tipos(ev) == [("empieza", None)]
    # El hueco de 4 s va entero; los 44 s finales aún están retenidos.
    assert abs(segundos_de_audio(ev) - 64) < 1e-9


def test_cierra_a_los_45s_y_deja_2s_de_cola():
    c = Cortador()
    ev = pasar(c, musica(60) + surco(CIERRE_S - 0.5))
    assert tipos(ev) == [("empieza", None)]
    ev2 = pasar(c, surco(0.5))
    assert tipos(ev2) == [("cierra", "silencio")]
    assert abs(segundos_de_audio(ev + ev2) - 62) < 1e-9
    assert tipos(pasar(c, surco(5))) == []


def test_corte_del_stream():
    c = Cortador()
    ev = pasar(c, musica(30))
    fin = c.cortar()
    assert tipos(ev + fin) == [("empieza", None), ("cierra", "corte")]


def test_cortar_sin_cara_no_hace_nada():
    c = Cortador()
    pasar(c, surco(5))
    assert c.cortar() == []


def test_tras_cerrar_espera_musica_nueva():
    c = Cortador()
    pasar(c, musica(20) + surco(50))
    assert tipos(pasar(c, surco(30, db=-51))) == []
    ev = pasar(c, musica(3))
    assert tipos(ev) == [("empieza", None)]
    assert abs(segundos_de_audio(ev) - 5) < 1e-9      # 2 s previos + 3


def test_bloques_de_tamano_arbitrario():
    datos = musica(20) + surco(50) + surco(30, db=-51) + musica(3)
    esperado = None
    for trozo in (None, 4096, 1001):
        c = Cortador()
        ev = pasar(c, datos, trozo)
        res = (tipos(ev), round(segundos_de_audio(ev), 6),
               b"".join(d for t, d in ev if t == "audio"))
        if esperado is None:
            esperado = res
        assert res == esperado
    assert esperado[0] == [("empieza", None), ("cierra", "silencio"), ("empieza", None)]


def test_corte_tras_el_final_de_la_cara_no_es_a_media_cara():
    # Se acaba la cara y se pausa antes de los 45 s: el corte llega con ≥5 s
    # de silencio retenido. Se cierra como «corte_en_silencio», con su cola.
    c = Cortador()
    ev = pasar(c, musica(30) + surco(10))
    fin = c.cortar()
    assert tipos(ev + fin) == [("empieza", None), ("cierra", "corte_en_silencio")]
    assert abs(segundos_de_audio(ev + fin) - 32) < 1e-9


def test_corte_en_un_hueco_corto_es_a_media_cara():
    c = Cortador()
    pasar(c, musica(30) + surco(3))
    assert tipos(c.cortar()) == [("cierra", "corte")]


def _aprox(a, b, tol=0.5):
    return len(a) == len(b) and all(abs(x - y) <= tol and abs(u - v) <= tol
                                    for (x, u), (y, v) in zip(a, b))


def test_silencios_de_la_toma():
    # La toma empieza con los 2 s previos (surco): (0, 2); el hueco de 4 s
    # entre canciones: (12, 16); y la cola de 2 s al cerrar: (26, 28).
    c = Cortador()
    ev = pasar(c, surco(5) + musica(10) + surco(4) + musica(10) + surco(50))
    assert ("cierra", "silencio") in tipos(ev)
    assert _aprox(c.silencios, [(0.0, 2.0), (12.0, 16.0), (26.0, 28.0)]), c.silencios


def test_hueco_de_medio_segundo_no_es_silencio():
    c = Cortador()
    pasar(c, musica(10) + surco(0.5) + musica(10))
    assert c.silencios == []


def test_silencios_se_vacian_con_cada_toma():
    c = Cortador()
    pasar(c, musica(10) + surco(4) + musica(10) + surco(50))
    assert len(c.silencios) == 2
    pasar(c, musica(3))
    assert c.silencios == [(0.0, 2.0)]      # solo los 2 s previos de esta toma
