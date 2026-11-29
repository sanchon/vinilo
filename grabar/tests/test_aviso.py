"""Tests de aviso.py: el aviso para darle la vuelta al disco (sin red)."""

import io
import json

from grabar import aviso


def _c(pos, dur=200.0):
    return {"posicion": pos, "titulo": pos, "duracion": dur}


CANCIONES = [_c("A1"), _c("A2"), _c("A3"), _c("A4"), _c("A5"), _c("B1"), _c("B2")]


def test_fin_de_cara_con_la_ultima_sin_reconocer():
    # Ancla en A3 a los 400 s; quedan A3, A4 y A5 (200 s cada una) → 1000 s.
    assert aviso.fin_de_cara(CANCIONES, [(0, 2.0), (2, 400.0)], "A") == 1000.0


def test_fin_de_cara_sin_ancla_en_esa_cara():
    assert aviso.fin_de_cara(CANCIONES, [(5, 1300.0)], "A") is None


def test_texto_y_ultima_cara():
    assert aviso.texto("…But Seriously", "A", False) == \
        ("Vinilo", "Se ha acabado la cara A de …But Seriously: dale la vuelta")
    assert aviso.texto("The Köln Concert", "D", True) == \
        ("Vinilo", "Se ha acabado The Köln Concert (cara D)")


class Red:
    def __init__(self, falla=False):
        self.peticiones, self.falla = [], falla

    def __call__(self, req, timeout=None):
        self.peticiones.append((req.get_method(), req.full_url, req.data, timeout))
        if self.falla:
            raise OSError("sin red")
        return io.BytesIO(b"")


def test_enviar_post_json_y_fallo():
    red = Red()
    assert aviso.enviar("http://ha:8123/api/webhook/x", "Vinilo", "Hola", abrir=red)
    metodo, url, datos, timeout = red.peticiones[0]
    assert (metodo, url, timeout) == ("POST", "http://ha:8123/api/webhook/x", 10)
    assert json.loads(datos) == {"titulo": "Vinilo", "mensaje": "Hola"}
    assert not aviso.enviar("http://ha:8123/api/webhook/x", "Vinilo", "Hola", abrir=Red(falla=True))
    assert not aviso.enviar("", "Vinilo", "Hola", abrir=red)
