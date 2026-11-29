"""Tests de jellyfin.py (sin red)."""

import io
import json

from grabar import jellyfin

BIBLIOTECAS = [
    {"Name": "Música", "Locations": ["/media/musica/Music"], "ItemId": "musica"},
    {"Name": "Vinilos", "Locations": ["/media/vinilos"], "ItemId": "b099"},
]


class Red:
    def __init__(self, caida=False):
        self.peticiones = []
        self.caida = caida

    def __call__(self, req, timeout=None):
        self.peticiones.append((req.get_method(), req.full_url, dict(req.header_items())))
        if self.caida:
            raise OSError("sin red")
        if req.full_url.endswith("/Library/VirtualFolders"):
            return io.BytesIO(json.dumps(BIBLIOTECAS).encode())
        return io.BytesIO(b"")


def test_avisar_reescanea_la_biblioteca_que_contiene_la_ruta():
    # Con solo Media/Updated, una carpeta de álbum creada antes que su primera
    # pista se quedaba como «Folder» y no como álbum (2026-11-28); el refresco
    # recursivo de la biblioteca la reclasifica.
    red = Red()
    ok = jellyfin.avisar("http://jf:8101/", "CLAVE",
                         "/media/vinilos/Sade/Diamond Life (1984)/Cara A.flac",
                         abrir=red)
    assert ok
    metodo, url, cab = red.peticiones[-1]
    assert (metodo, url) == ("POST", "http://jf:8101/Items/b099/Refresh?Recursive=true"
                             "&MetadataRefreshMode=Default&ImageRefreshMode=Default")
    assert cab["Authorization"] == 'MediaBrowser Token="CLAVE"'


def test_avisar_sin_biblioteca_o_sin_red_es_false():
    assert not jellyfin.avisar("http://jf:8101", "C", "/media/otra/x.m4a", abrir=Red())
    assert not jellyfin.avisar("http://jf:8101", "C", "/media/vinilos/a.flac",
                               abrir=Red(caida=True))


def test_no_confunde_prefijos_de_ruta():
    red = Red()
    assert not jellyfin.avisar("http://jf:8101", "C", "/media/vinilos-otra/a.flac",
                               abrir=red)
