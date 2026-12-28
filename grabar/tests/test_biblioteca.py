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



def test_carpeta_conocido_y_desconocido(tmp_path):
    ahora = datetime(2026, 11, 29, 21, 5)
    assert bib.carpeta(tmp_path, DISCO, ahora) == tmp_path / "Phil Collins" / "…But Seriously (1989)"
    acdc = Disco(None, "AC/DC", "Back in Black: Live", "", None, None, None)
    assert bib.carpeta(tmp_path, acdc, ahora) == tmp_path / "AC_DC" / "Back in Black_ Live"
    assert bib.carpeta(tmp_path, None, ahora) == (
        tmp_path / "Vinilo desconocido" / "Vinilo desconocido (2026-11-29 21_05)")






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
                "album": "…But Seriously (vinilo)", "albumartist": "Phil Collins", "date": "1989",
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


def test_cancion_borrada_desde_jellyfin_vuelve_a_estar_pendiente(tmp_path):
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 11, 29))
    destino = bib.guardar_grupo(flac(tmp_path / ".trabajo" / "1.flac"), d, DISCO, A[:1],
                                "Hang In Long Enough", "alta", "t1", None)
    destino.unlink()
    assert bib.pendientes(d, ["A1"], False)
    assert bib.posiciones_grabadas(d) == []


def test_sustituir_borra_tambien_la_letra_vieja(tmp_path):
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 11, 29))
    junto = bib.guardar_grupo(flac(tmp_path / ".trabajo" / "1.flac"), d, DISCO, A[:2],
                              "Hang In Long Enough / That’s Just the Way It Is", "sin_corte", "t1", None)
    sola = d / "01 Hang In Long Enough.flac"
    vieja = bib.guardar_grupo(flac(tmp_path / ".trabajo" / "0.flac"), d, DISCO, A[:1],
                              "Hang In Long Enough", "alta", "t0", None)
    assert vieja == sola
    vieja.with_suffix(".lrc").write_text("x")
    # La vuelve a sustituir otra toma con otro nombre de fichero (el grupo).
    bib.guardar_grupo(flac(tmp_path / ".trabajo" / "2.flac"), d, DISCO, A[:2],
                      "Hang In Long Enough / That’s Just the Way It Is", "sin_corte", "t2", None)
    assert not sola.exists() and not sola.with_suffix(".lrc").exists()


def test_guardar_grupo_anota_nota_y_revision(tmp_path):
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 12, 8))
    bib.guardar_grupo(flac(tmp_path / ".trabajo" / "1.flac"), d, DISCO, A[:2], "x / y", "alta",
                      "t1", None, nota="Discogs: 3:57", revision="pi")
    bib.guardar_grupo(flac(tmp_path / ".trabajo" / "2.flac"), d, DISCO, A[2:], "z", "media",
                      "t1", None)
    pistas = json.loads((d / ".vinilo-grabar.json").read_text())["pistas"]
    assert {pistas[p]["nota"] for p in ("A1", "A2")} == {"Discogs: 3:57"}
    assert {pistas[p]["revision"] for p in ("A1", "A2")} == {"pi"}
    assert (pistas["A3"]["nota"], pistas["A3"]["revision"]) == ("", "algoritmo")


def test_guardar_grupo_discogs_sin_etiquetas_de_musicbrainz(tmp_path):
    disco = Disco(None, "Artista D", "Disco D", "1990", None, None, None, discogs_release=555)
    d = bib.carpeta(tmp_path, disco, datetime(2026, 12, 8))
    assert d == tmp_path / "Artista D" / "Disco D (1990)"
    canciones = [{"posicion": "A1", "titulo": "Polo", "duracion": 40.0, "numero": 1, "total": 2,
                  "disco": 1, "discos": 1}]
    destino = bib.guardar_grupo(flac(tmp_path / ".trabajo" / "g.flac"), d, disco, canciones, "Polo",
                                "alta", "1", None)
    f = FLAC(str(destino))
    assert f["discogs_release_id"] == ["555"] and f["album"] == ["Disco D (vinilo)"]
    assert not [k for k in f.keys() if k.startswith("musicbrainz")]
    estado = json.loads((d / ".vinilo-grabar.json").read_text())
    assert estado["discogs_release"] == 555 and estado["rgid"] is None and estado["release_id"] is None
    assert bib.discogs_guardada(d) == 555 and bib.release_guardada(d) is None
    assert bib.discogs_guardada(tmp_path / "no existe") is None


def test_la_etiqueta_del_album_dice_que_es_el_vinilo(tmp_path):
    """La ficha de un artista de Jellyfin junta los álbumes de todas las bibliotecas:
    el título distingue el vinilo del digital. La carpeta sigue sin la marca."""
    d = bib.carpeta(tmp_path, DISCO, datetime(2026, 12, 28))
    p = bib.guardar_grupo(flac(tmp_path / ".trabajo" / "g.flac"), d, DISCO, A[:1], A[0]["titulo"],
                          "alta", "1", None)
    assert FLAC(str(p))["album"] == ["…But Seriously (vinilo)"]
    assert d.name == "…But Seriously (1989)"
    assert DISCO.album == "…But Seriously"
