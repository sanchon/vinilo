"""Tests de biblioteca.py (FLAC reales generados con ffmpeg, sin red)."""

import json
import subprocess
from datetime import datetime
from pathlib import Path

from mutagen.flac import FLAC

from grabar import biblioteca as bib
from grabar.biblioteca import Disco

PORTADA = b"\xff\xd8\xff\xe0" + b"JFIF-falso" * 10
DISCO = Disco(rgid="822d9247-6059-3716-b1f9-f7b95526f721", artista="Phil Collins",
              album="…But Seriously", ano="1989", portada="https://x/cover.jpg",
              release_id="6d5010d0-ca46-4ad1-b3c7-62779f6d600a",
              artista_id="e5db18cb-4b1f-496d-a308-548b611090d3")
CANCIONES = [{"posicion": "A1", "titulo": "Hang In Long Enough", "duracion": 285.0},
             {"posicion": "A2", "titulo": "That’s Just the Way It Is", "duracion": 320.0},
             {"posicion": "A3", "titulo": "Sin duración", "duracion": None}]


def flac(ruta: Path, segundos: float = 1) -> Path:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"sine=frequency=1000:duration={segundos}", "-ac", "2", "-ar", "48000",
                    "-c:a", "flac", str(ruta)], check=True)
    return ruta


def test_nombres():
    assert bib.nombre_cara(["A"], 1) == "Cara A"
    assert bib.nombre_cara(["A", "B"], 1) == "Caras A y B"
    assert bib.nombre_cara(["A", "B", "C"], 1) == "Caras A, B y C"
    assert bib.nombre_cara(None, 2) == "Cara 2"
    assert bib.nombre_cara([], 1) == "Cara 1"


def test_numero():
    assert bib.numero(["A"], 5) == 1
    assert bib.numero(["C", "D"], 1) == 3
    assert bib.numero(None, 2) == 2


def test_carpeta_conocido_y_desconocido(tmp_path):
    ahora = datetime(2026, 11, 29, 21, 5)
    assert bib.carpeta(tmp_path, DISCO, ahora) == tmp_path / "Phil Collins" / "…But Seriously (1989)"
    acdc = Disco(None, "AC/DC", "Back in Black: Live", "", None, None, None)
    assert bib.carpeta(tmp_path, acdc, ahora) == tmp_path / "AC_DC" / "Back in Black_ Live"
    assert bib.carpeta(tmp_path, None, ahora) == (
        tmp_path / "Vinilo desconocido" / "Vinilo desconocido (2026-11-29 21_05)")


def test_decidir_las_cuatro_salidas(tmp_path):
    d = tmp_path / "A" / "B"
    assert bib.decidir(d, "Cara A", False, False) == "incompleta"
    assert bib.decidir(d, "Cara A", False, True) == "incompleta"
    assert bib.decidir(d, "Cara A", True, False) == "guardar"
    d.mkdir(parents=True)
    (d / ".vinilo-grabar.json").write_text(json.dumps(
        {"rgid": "x", "caras": {"Cara A": {"grabada": "2026-11-29T10:00:00", "duracion": 1}}}))
    assert bib.decidir(d, "Cara A", True, False) == "ya_grabada"
    assert bib.decidir(d, "Cara A", True, True) == "sustituir"
    assert bib.decidir(d, "Caras A y B", True, False) == "guardar"
    assert bib.decidir(d, "Cara B", True, False) == "guardar"


def test_guardar_etiqueta_y_mueve(tmp_path):
    tmp = flac(tmp_path / ".trabajo" / "1.flac")
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 11, 29))
    destino = bib.guardar(tmp, d, "Cara A", DISCO, CANCIONES, 1, 1322.5, PORTADA)
    assert destino == d / "Cara A.flac" and destino.exists() and not tmp.exists()
    f = FLAC(str(destino))
    esperado = {"title": "Cara A", "album": "…But Seriously", "artist": "Phil Collins",
                "albumartist": "Phil Collins", "date": "1989", "tracknumber": "1",
                "musicbrainz_releasegroupid": DISCO.rgid,
                "musicbrainz_albumid": DISCO.release_id,
                "musicbrainz_artistid": DISCO.artista_id,
                "musicbrainz_albumartistid": DISCO.artista_id}
    for k, v in esperado.items():
        assert f[k] == [v], k
    lista = "A1 Hang In Long Enough (4:45)\nA2 That’s Just the Way It Is (5:20)\nA3 Sin duración"
    assert f["comment"] == [lista] and f["description"] == [lista]
    assert len(f.pictures) == 1 and f.pictures[0].type == 3 and f.pictures[0].data == PORTADA
    assert (d / "cover.jpg").read_bytes() == PORTADA
    estado = json.loads((d / ".vinilo-grabar.json").read_text())
    assert estado["rgid"] == DISCO.rgid and estado["caras"]["Cara A"]["duracion"] == 1322.5


def test_guardar_desconocido_sin_portada(tmp_path):
    tmp = flac(tmp_path / ".trabajo" / "2.flac")
    d = bib.carpeta(tmp_path, None, datetime(2026, 11, 29, 21, 5))
    destino = bib.guardar(tmp, d, "Cara 1", None, [], 1, 700.0, None)
    f = FLAC(str(destino))
    assert f["album"] == ["Vinilo desconocido (2026-11-29 21_05)"]
    assert f["artist"] == ["Vinilo desconocido"] and "musicbrainz_releasegroupid" not in f
    assert not f.pictures and not (d / "cover.jpg").exists()


def test_sustituir_cambia_el_fichero_y_la_fecha(tmp_path):
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 11, 29))
    bib.guardar(flac(tmp_path / ".trabajo" / "1.flac", 1), d, "Cara A", DISCO, CANCIONES, 1, 1.0,
                PORTADA)
    antes = json.loads((d / ".vinilo-grabar.json").read_text())["caras"]["Cara A"]["grabada"]
    (d / "cover.jpg").write_bytes(b"la de Hugo")
    bib.guardar(flac(tmp_path / ".trabajo" / "2.flac", 2), d, "Cara A", DISCO, CANCIONES, 1, 2.0,
                PORTADA)
    cara = json.loads((d / ".vinilo-grabar.json").read_text())["caras"]["Cara A"]
    assert cara["duracion"] == 2.0 and cara["grabada"] >= antes
    assert abs(FLAC(str(d / "Cara A.flac")).info.length - 2) < 0.1
    assert (d / "cover.jpg").read_bytes() == b"la de Hugo"      # si ya hay, no se toca
    assert sorted(p.name for p in d.iterdir()) == [".vinilo-grabar.json", "Cara A.flac",
                                                   "cover.jpg"]


# --- Por canciones y grupos (diseño 2026-11-29) -------------------------------

def _c(pos, titulo, numero, duracion=200.0, disco=1, discos=1, total=10, artista="Phil Collins"):
    return {"posicion": pos, "titulo": titulo, "duracion": duracion, "numero": numero,
            "disco": disco, "discos": discos, "total": total, "artista": artista,
            "recording_id": f"rec-{pos}", "track_id": f"trk-{pos}"}


A = [_c("A1", "Hang In Long Enough", 1), _c("A2", "That’s Just the Way It Is", 2),
     _c("A3", "Find a Way to My Heart", 3)]


def test_titulo_grupo():
    assert bib.titulo_grupo(A[:1], []) == "Hang In Long Enough"
    assert bib.titulo_grupo(A, ["A"]) == "Cara A"
    assert bib.titulo_grupo(A, ["A", "B"]) == "Caras A y B"
    assert bib.titulo_grupo(A, []) == \
        "Hang In Long Enough / That’s Just the Way It Is / Find a Way to My Heart"


def test_nombre_fichero():
    assert bib.nombre_fichero(_c("A1", "Sentinel", 3), "Sentinel") == "03 Sentinel.flac"
    assert bib.nombre_fichero(_c("III", "Part II b", 3, disco=2, discos=2), "Part II b") == \
        "2-03 Part II b.flac"
    largo = bib.nombre_fichero(A[0], "x" * 300)
    assert largo.endswith(".flac") and len(largo) <= 120 + len(".flac")
    assert bib.nombre_fichero(A[0], "AC/DC: Live") == "01 AC_DC_ Live.flac"


def test_guardar_grupo_etiquetas(tmp_path):
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 11, 29))
    tmp = flac(tmp_path / ".trabajo" / "g.flac")
    destino = bib.guardar_grupo(tmp, d, DISCO, A[:2], "Hang In Long Enough / That’s Just the Way It Is",
                                "sin_corte", "1795943457662", PORTADA)
    assert destino == d / "01 Hang In Long Enough _ That’s Just the Way It Is.flac"
    assert not tmp.exists()
    f = FLAC(str(destino))
    esperado = {"title": "Hang In Long Enough / That’s Just the Way It Is", "artist": "Phil Collins",
                "album": "…But Seriously", "albumartist": "Phil Collins", "date": "1989",
                "tracknumber": "1", "tracktotal": "10", "discnumber": "1", "disctotal": "1",
                "musicbrainz_trackid": "rec-A1", "musicbrainz_releasetrackid": "trk-A1",
                "musicbrainz_albumid": DISCO.release_id,
                "musicbrainz_releasegroupid": DISCO.rgid}
    for k, v in esperado.items():
        assert f[k] == [v], k
    assert f["comment"] == ["A1 Hang In Long Enough (3:20)\nA2 That’s Just the Way It Is (3:20)"]
    assert len(f.pictures) == 1 and (d / "cover.jpg").exists()
    estado = json.loads((d / ".vinilo-grabar.json").read_text())
    assert estado["release_id"] == DISCO.release_id and estado["rgid"] == DISCO.rgid
    assert set(estado["pistas"]) == {"A1", "A2"}
    assert estado["pistas"]["A1"]["fichero"] == destino.name
    assert estado["pistas"]["A2"]["confianza"] == "sin_corte"
    assert bib.release_guardada(d) == DISCO.release_id


def test_pendientes_y_regrabar(tmp_path):
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 11, 29))
    assert bib.pendientes(d, ["A1"], False)
    bib.guardar_grupo(flac(tmp_path / ".trabajo" / "1.flac"), d, DISCO, A[:1], "Hang In Long Enough",
                      "alta", "t1", None)
    assert not bib.pendientes(d, ["A1"], False)
    assert bib.pendientes(d, ["A1"], True)
    assert bib.pendientes(d, ["A1", "A2"], False)


def test_sustituir_borra_el_fichero_viejo(tmp_path):
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 11, 29))
    junto = bib.guardar_grupo(flac(tmp_path / ".trabajo" / "1.flac"), d, DISCO, A[:2],
                              "Hang In Long Enough / That’s Just the Way It Is", "sin_corte", "t1", None)
    suelta = bib.guardar_grupo(flac(tmp_path / ".trabajo" / "2.flac"), d, DISCO, A[:1],
                               "Hang In Long Enough", "alta", "t2", None)
    assert junto.exists()                      # A2 sigue en el fichero de las dos
    bib.guardar_grupo(flac(tmp_path / ".trabajo" / "3.flac"), d, DISCO, A[1:2],
                      "That’s Just the Way It Is", "alta", "t3", None)
    assert not junto.exists() and suelta.exists()
    estado = json.loads((d / ".vinilo-grabar.json").read_text())
    assert estado["pistas"]["A1"]["toma"] == "t2" and estado["pistas"]["A2"]["toma"] == "t3"


def test_guardar_desconocido(tmp_path):
    destino = bib.guardar_desconocido(flac(tmp_path / ".trabajo" / "u.flac"), tmp_path,
                                      datetime(2026, 11, 29, 21, 5))
    nombre = "Vinilo desconocido (2026-11-29 21_05)"
    assert destino == tmp_path / "Vinilo desconocido" / nombre / f"{nombre}.flac"
    f = FLAC(str(destino))
    assert f["album"] == [nombre] and f["title"] == [nombre]
    assert f["artist"] == ["Vinilo desconocido"]
