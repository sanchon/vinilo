"""Reconoce lo que suena en el vinilo (contenedor "vinilo-reconocer").

Mientras el capturador emite y hay música, coge un trozo del mount MP3 de
Icecast y se lo pasa a Shazam (shazamio: API interna, no oficial; puede dejar
de funcionar sin aviso, y entonces el resto del vinilo sigue igual).

Shazam acierta la CANCIÓN, pero el álbum que da es uno cualquiera de los que
la contienen (original, recopilatorio, reedición...). El disco se deduce
aparte, con MusicBrainz: para cada canción, todos los discos (release groups)
que la contienen; el que suena es uno que tenga TODAS las canciones de esta
sesión (intersección). Entre los que quedan se prefiere: editado en vinilo,
luego álbum de estudio > recopilatorio > directo > single, y luego el más
antiguo. Con una canción sale su álbum original; a partir de la segunda, si
no comparten álbum, el recopilatorio que las tiene. Si la intersección se
vacía, es otro disco y la sesión empieza de nuevo. La portada sale de Cover
Art Archive (la del disco, no la de la reedición digital).

Con el resultado:
  - /estado/vinilo-tema.json (canción, artista, álbum, año, portada), que leen
    el panel y vinilo-video (guía de Jellyfin);
  - la ficha (ficha.py) que emite vinilo-video: portada, canción, artista y
    disco en una imagen 1280x720;
  - "Artista - Canción [Álbum]" como título del mount MP3 en Icecast (VLC,
    apps de radio);
  - la letra en la ficha (letra.py, de LRCLIB), con la línea que suena
    resaltada; si solo hay letra sin sincronizar, por páginas. Shazam da en qué segundo de la canción va el trozo
    (offset) y con eso se sigue la canción, reajustando en cada consulta.
    Contra los falsos positivos de Shazam (una canción de otro artista en
    mitad de un disco): si la canción contradice el disco de la sesión, la
    letra espera a que Shazam la dé dos veces seguidas (la segunda consulta
    se adelanta a CONFIRMAR s). La primera de un disco sale enseguida.
  - Anticipación: siempre que se sepa el disco (ya con una canción), al
    cambiar de pista se pasa ya a la canción siguiente del disco
    (lista de canciones de MusicBrainz), con su letra desde el primer
    segundo, también al dar la vuelta (A6 -> B1). Solo si la canción que
    sonaba estaba acabando (un pasaje bajo a media canción no cuenta). Si no
    hay hueco (directos: los aplausos enlazan las canciones), se pasa igual
    cuando la que suena se agota según Shazam y la duración de MusicBrainz.
    Shazam la confirma a los ~20 s; si no coincide, manda Shazam.

Cuándo pregunta a Shazam: RETARDO_PISTA segundos después de cada cambio de
pista que detecta el capturador (silencedetect, /estado/vinilo-pista) y, como
red de seguridad (discos sin huecos), cada INTERVALO segundos. Sin emisión no hace nada y vacía el tema.
Solo se conecta al MP3 los segundos del trozo, así que no mantiene viva la
emisión (el capturador cuenta los oyentes para irse a reposo).
"""
import asyncio
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from base64 import b64encode

from shazamio import Shazam

# Se lanza con python -I, que no mete la carpeta del script en sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ficha  # noqa: E402
import letra as lrc  # noqa: E402
import registro  # noqa: E402

ICECAST = os.environ.get("VINILO_ICECAST", "icecast:8000")
MOUNT = os.environ.get("VINILO_MOUNT", "/vinilo.mp3")
PASSWORD = os.environ["ICECAST_SOURCE_PASSWORD"]
ESTADO = os.environ.get("VINILO_ESTADO_JSON", "/estado/vinilo.json")
TEMA = os.environ.get("VINILO_TEMA_JSON", "/estado/vinilo-tema.json")
# Ficha de «lo que suena» que emite vinilo-video como imagen (ficha.py).
FICHA = os.environ.get("VINILO_FICHA", "/fondo/actual.png")
# Red de seguridad: lo normal es reconocer al empezar cada pista (abajo).
INTERVALO = int(os.environ.get("VINILO_RECONOCER_SEG", "120"))
# Cambios de pista que detecta el capturador (silencedetect): "<epoch> <s>".
PISTA = os.environ.get("VINILO_PISTA", "/estado/vinilo-pista")
# Lo que Shazam reconoce de verdad, para vinilo-grabar (registro.py).
RECONOCIDAS = os.environ.get("VINILO_RECONOCIDAS", "/estado/vinilo-reconocidas.jsonl")
# Segundos de canción nueva antes de coger el trozo (que dura CLIP).
RETARDO_PISTA = 8
# Una zona muy baja dentro de una canción puede dar varios "huecos" seguidos:
# no preguntar más a menudo que esto.
MIN_ENTRE_CONSULTAS = 20
CLIP = int(os.environ.get("VINILO_CLIP_SEG", "12"))
SONDEO = 3
# Tras un fallo de red o de Shazam (p. ej. 429), no insistir enseguida.
ESPERA_ERROR = 300
# Tanto rato sin música (cambiar de disco, dar la vuelta) -> sesión nueva.
SILENCIO_NUEVO_DISCO = 45
# MusicBrainz pide un User-Agent que identifique la aplicación y como mucho
# una petición por segundo (aquí, una por canción nueva).
UA = "vinilo-srv3/1.0 (homelab; reconocimiento de discos)"
MB = "https://musicbrainz.org/ws/2/recording"
CAA = "https://coverartarchive.org/release-group/{}/front-500"
# Letra: segundos que se adelanta (+) o atrasa (-) respecto a lo calculado.
DESFASE_LETRA = float(os.environ.get("VINILO_LETRA_DESFASE", "0"))
# Segunda consulta para confirmar una canción que aún no casa con el disco.
CONFIRMAR = MIN_ENTRE_CONSULTAS
# Margen tras el final de la letra (s) antes de quitarla: si la canción ya
# acabó y no ha llegado el cambio de pista, mejor la ficha sin letra.
FIN_LETRA = 20
# Letra sin sincronizar: líneas que avanza cada página (la ficha enseña ~10:
# las dos últimas se repiten arriba en la siguiente).
PASO_PAGINA = 7
# Anticipar la siguiente solo si el hueco empezó entre ANTES_FIN s antes y
# DESPUES_FIN s después del final previsto de la que sonaba.
ANTES_FIN, DESPUES_FIN = 30, 20
# Tras pasar a la siguiente por tiempo, un hueco que empieza hasta estos
# segundos después marca su comienzo de verdad (se reajusta la letra).
RESINCRONIZAR = 30
MB_RELEASES = "https://musicbrainz.org/ws/2/release"
# Guía de Jellyfin: segundos que se suponen entre una canción y la siguiente
# (el surco de separación) al prever a qué hora empieza cada una.
HUECO_GUIA = 3

logging.getLogger("asyncio").setLevel(logging.CRITICAL)  # ruido de aiohttp


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def leer_estado():
    try:
        with open(ESTADO) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def escribir_tema(tema):
    tmp = TEMA + ".tmp"
    with open(tmp, "w") as f:
        json.dump(tema, f, ensure_ascii=False)
    os.replace(tmp, TEMA)


def leer_pista():
    """(epoch, duración del hueco) del último cambio de pista, o None."""
    try:
        with open(PISTA) as f:
            ep, dur = f.read().split()[:2]
        return float(ep), float(dur)
    except (OSError, ValueError):
        return None


def capturar_clip():
    """CLIP segundos del MP3 en directo: (bytes MP3 tal cual, instante
    monotónico en que se empezó a recibir, para sincronizar la letra)."""
    datos = bytearray()
    with urllib.request.urlopen(f"http://{ICECAST}{MOUNT}", timeout=10) as r:
        t0 = time.monotonic()
        fin = t0 + CLIP
        while time.monotonic() < fin:
            trozo = r.read(16384)
            if not trozo:
                break
            datos += trozo
    return bytes(datos), t0


def offset_de(resultado):
    """Segundo de la canción en que empieza el trozo, según Shazam, o None."""
    try:
        off = float((resultado.get("matches") or [{}])[0].get("offset"))
    except (TypeError, ValueError):
        return None
    # Negativo = el trozo empieza un poco antes que la grabación de Shazam
    # (−2 s en «Devil May Care» de Live in Paris): vale igual. Descartarlo
    # dejó una canción confirmada sin letra.
    return off if off > -30 else None


# Coletillas de reedición digital: "Love Over Gold (Remastered)", "Brothers In
# Arms (40th Anniversary)", "(Deluxe Edition)"... Solo para el álbum de Shazam,
# que se usa si MusicBrainz no da nada.
REEDICION = re.compile(
    r"\s*[\(\[][^)\]]*(remaster|anniversary|aniversario|deluxe|expanded|edition|"
    r"edición|bonus|reissue|super|legacy)[^)\]]*[\)\]]\s*$", re.I)


def limpiar_album(album):
    album = album or ""
    while True:  # puede haber más de una: "X (Deluxe) [2011 Remaster]"
        limpio = REEDICION.sub("", album).strip()
        if limpio == album:
            return limpio
        album = limpio


def interpretar(resultado):
    tr = resultado.get("track") or {}
    if not tr.get("title"):
        return None
    meta = {}
    for sec in tr.get("sections", []):
        if sec.get("type") == "SONG":
            for m in sec.get("metadata", []):
                meta[m.get("title")] = m.get("text")
    portada = (tr.get("images") or {}).get("coverart") or ""
    # Las portadas de Apple vienen a 400x400; hay más resolución pidiéndola.
    portada = portada.replace("/400x400cc.", "/800x800cc.")
    return {
        "cancion": tr.get("title", ""),
        "artista": tr.get("subtitle", ""),
        "album": limpiar_album(meta.get("Album", "")),
        "ano": meta.get("Released", ""),
        "sello": meta.get("Label", ""),
        "portada": portada,
        "shazam": tr.get("url", ""),
        "genero": (tr.get("genres") or {}).get("primary", ""),
    }


# --- MusicBrainz: qué disco es -------------------------------------------

def titulo_para_buscar(titulo):
    # "Tunnel of Love (Intro/The Carousel Waltz)", "X - Remastered 1996",
    # "Y (Edit)": en MusicBrainz la grabación suele llamarse a secas.
    t = re.sub(r"\s+-\s+.*$", "", titulo)
    return re.sub(r"\s*[\(\[].*?[\)\]]", "", t).strip() or titulo


_ultima_mb = 0.0


def _mb(query, offset=0):
    """Una búsqueda de grabaciones en MusicBrainz, respetando su límite (1/s;
    con peticiones seguidas devolvía 503) y reintentando si aun así lo da."""
    return _mb_get(MB + "?" + urllib.parse.urlencode({"query": query, "limit": 100, "offset": offset, "fmt": "json"}))


def _mb_get(url):
    global _ultima_mb
    for intento in range(4):
        espera = _ultima_mb + 1.5 - time.monotonic()
        if espera > 0:
            time.sleep(espera)
        _ultima_mb = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 503 or intento == 3:
                raise
            time.sleep(3 * (intento + 1))


def discos_con(artista, titulo, grupos=None):
    """{id de edición (release): datos} de las ediciones oficiales con esa
    canción. Se cruza por EDICIÓN y no por disco (release group): la edición
    de 2025 de "Brothers in Arms" lleva "Private Investigations" en directo
    como extra, y cruzando por grupo heredaba el vinilo de 1985, que no la
    tiene, y ganaba a lo que sonaba de verdad.

    grupos: si se da, busca solo dentro de esos discos (rgid). Es lo normal
    con una sesión empezada: la consulta es pequeña y exacta. Sin acotar,
    una canción famosa tiene cientos de grabaciones (directos...) y la que
    importa podía quedar fuera de la primera página ("Sultans of Swing" del
    recopilatorio "Money for Nothing"), así que se pagina."""
    def esc(t):
        return t.replace("\\", "\\\\").replace('"', '\\"')
    q = f'recording:"{esc(titulo_para_buscar(titulo))}" AND artist:"{esc(artista)}"'
    paginas = 4
    if grupos:
        q += " AND rgid:(" + " OR ".join(sorted(grupos)) + ")"
        paginas = 1
    grabaciones = []
    for pagina in range(paginas):
        datos = _mb(q, pagina * 100)
        grabaciones += datos.get("recordings", [])
        if len(grabaciones) >= datos.get("count", 0):
            break
    ediciones = {}
    for rec in grabaciones:
        for rel in rec.get("releases", []):
            if rel.get("status") not in (None, "Official"):
                continue  # bootlegs y promos fuera
            g = rel.get("release-group") or {}
            if not g.get("id") or not rel.get("id"):
                continue
            ediciones[rel["id"]] = {
                "grupo": g["id"], "titulo": g.get("title", ""), "tipo": g.get("primary-type"),
                "sec": g.get("secondary-types") or [], "fecha": rel.get("date") or "9999",
                "vinilo": any("Vinyl" in (m.get("format") or "") for m in rel.get("media", [])),
                # Dónde está la canción en esta edición (la búsqueda solo
                # trae el disco/cara que la contiene): para ver si las
                # canciones de la sesión van seguidas.
                "posiciones": [posicion_en(rel)]}
    return ediciones


def posicion_en(rel):
    m = (rel.get("media") or [{}])[0]
    try:
        return (int(m.get("position") or 1), int(m.get("track-offset")))
    except (TypeError, ValueError):
        return None


def seguidas(posiciones):
    """Cuántas canciones de la sesión van justo detrás de la anterior en la
    edición (misma cara/disco y una más, o la primera del siguiente)."""
    n = 0
    for a, b in zip(posiciones, posiciones[1:]):
        if a and b and (b == (a[0], a[1] + 1) or (b[0] == a[0] + 1 and b[1] == 0)):
            n += 1
    return n


def clave(titulo):
    """Para comparar títulos de Shazam y de MusicBrainz ("Una Calle de Paris"
    / "Una calle de París", "X (Remastered)")."""
    return lrc.normalizar(titulo_para_buscar(titulo or ""))


_listas = {}   # rgid -> {id de edición: [pistas]}


def listas_de(rgid):
    """Lista de canciones de cada edición de un disco: {release: [{titulo,
    artista, dur, lado}]}, en orden. lado = (disco, letra de la cara: "A"
    de "A1"), para saber cuándo hay que dar la vuelta."""
    if rgid not in _listas:
        datos = _mb_get(MB_RELEASES + "?" + urllib.parse.urlencode(
            {"release-group": rgid, "inc": "recordings artist-credits media", "limit": 100, "fmt": "json"}))
        res = {}
        for rel in datos.get("releases", []):
            pistas = []
            for m in rel.get("media", []):
                for t in m.get("tracks", []):
                    art = "".join(c.get("name", "") + c.get("joinphrase", "") for c in t.get("artist-credit", []))
                    pistas.append({"titulo": t.get("title", ""), "artista": art,
                                   "dur": (t.get("length") or 0) / 1000,
                                   "lado": (m.get("position"), re.sub(r"\d.*", "", t.get("number") or ""))})
            res[rel["id"]] = pistas
        _listas[rgid] = res
        if len(_listas) > 50:
            _listas.pop(next(iter(_listas)))
    return _listas[rgid]


_ediciones = {}   # id de edición -> release de MusicBrainz con créditos

# Instrumentos más comunes en castellano (MusicBrainz los da en inglés).
INSTRUMENTOS = {
    "guitar": "guitarra", "electric guitar": "guitarra eléctrica", "acoustic guitar": "guitarra acústica",
    "bass guitar": "bajo", "bass": "bajo", "electric bass guitar": "bajo", "double bass": "contrabajo",
    "drums (drum set)": "batería", "drums": "batería", "percussion": "percusión",
    "piano": "piano", "keyboard": "teclados", "synthesizer": "sintetizador", "organ": "órgano",
    "Hammond organ": "órgano Hammond", "saxophone": "saxo", "tenor saxophone": "saxo tenor",
    "alto saxophone": "saxo alto", "trumpet": "trompeta", "trombone": "trombón", "violin": "violín",
    "cello": "violonchelo", "flute": "flauta", "harmonica": "armónica", "strings": "cuerdas",
    "lead vocals": "voz", "background vocals": "coros", "vocal": "voz", "choir vocals": "coro",
    "programming": "programación",
}


def _anadir(dic, clave_, nombre):
    if nombre and nombre not in dic.setdefault(clave_, []):
        dic[clave_].append(nombre)


def creditos_en(release, titulo):
    """Créditos de la pista `titulo` en una edición: {pista, musica, letra,
    arreglos, produccion, musicos} (listas de nombres; musicos con su
    instrumento), o {} si la pista no está o no tiene ninguno."""
    pista = next((t for m in release.get("media", []) for t in m.get("tracks", [])
                  if clave(t.get("title")) == clave(titulo)), None)
    if not pista:
        return {}
    c = {}
    for r in (pista.get("recording") or {}).get("relations", []):
        tipo, nombre, attrs = r.get("type"), (r.get("artist") or {}).get("name"), r.get("attributes") or []
        if tipo == "producer" and "executive" not in attrs:
            _anadir(c, "produccion", nombre)
        elif tipo in ("instrument", "vocal") and nombre:
            que = ", ".join(INSTRUMENTOS.get(a, a) for a in attrs if a not in ("additional", "guest", "solo")) \
                or ("voz" if tipo == "vocal" else "")
            _anadir(c, "musicos", f"{nombre} ({que})" if que else nombre)
        elif tipo == "performance":
            for w in (r.get("work") or {}).get("relations", []):
                n = (w.get("artist") or {}).get("name")
                if w.get("type") in ("composer", "writer"):
                    _anadir(c, "musica", n)
                elif w.get("type") == "lyricist":
                    _anadir(c, "letra", n)
                elif w.get("type") in ("arranger", "orchestrator"):
                    _anadir(c, "arreglos", n)
        elif tipo in ("arranger", "orchestrator", "instrument arranger"):
            _anadir(c, "arreglos", nombre)
    if c and "produccion" not in c:
        # Sin producción en la grabación: la del disco (sin la ejecutiva).
        for r in release.get("relations", []):
            if r.get("type") == "producer" and "executive" not in (r.get("attributes") or []):
                _anadir(c, "produccion", (r.get("artist") or {}).get("name"))
    if not c:
        return {}
    c["musicos"] = c.get("musicos", [])[:6]
    if not c["musicos"]:
        del c["musicos"]
    c["pista"] = pista.get("number") or ""
    sellos = [li["label"]["name"] for li in release.get("label-info", []) if (li.get("label") or {}).get("name")]
    if sellos:
        c["sello"] = sellos[0]
    return c


def creditos(sesion, titulo):
    """Créditos de la canción en el disco de la sesión: primero la edición
    elegida y, si ahí no hay (muchas ediciones no tienen créditos en
    MusicBrainz), hasta dos más del mismo disco, las de vinilo antes. Una
    petición por edición, que se guarda."""
    if not (sesion.disco and sesion.candidatos):
        return {}
    rgid = sesion.disco[0]
    elegida = elegir(sesion.candidatos)
    orden = sorted((k for k, v in sesion.candidatos.items() if v["grupo"] == rgid),
                   key=lambda k: (sesion.candidatos[k] is not elegida, not sesion.candidatos[k]["vinilo"],
                                  sesion.candidatos[k]["fecha"]))
    for rel in orden[:3]:
        if rel not in _ediciones:
            _ediciones[rel] = _mb_get(f"{MB_RELEASES}/{rel}?" + urllib.parse.urlencode(
                {"inc": "recordings artist-rels recording-level-rels work-rels work-level-rels labels",
                 "fmt": "json"}))
            if len(_ediciones) > 30:
                _ediciones.pop(next(iter(_ediciones)))
        c = creditos_en(_ediciones[rel], titulo)
        if c:
            return c
    return {}


def rango(e):
    if e["tipo"] == "Album" and not e["sec"]:
        return 0                      # álbum de estudio
    if e["tipo"] == "Album" and "Live" not in e["sec"]:
        return 1                      # recopilatorio, banda sonora...
    if e["tipo"] == "Album":
        return 2                      # directo
    return 3                          # single, EP, sin tipo


def elegir(candidatos):
    # La que tiene las canciones de la sesión seguidas, como han sonado (Your
    # Song + Rocket Man: 1 y 2 en «The Very Best of Elton John» de 1990,
    # sueltas en «Greatest Hits» de 1974, que ganaba por más antigua); luego
    # edición en vinilo; el tipo de disco; la más antigua.
    return min(candidatos.values(),
               key=lambda e: (-seguidas(e["posiciones"]), not e["vinilo"], rango(e), e["fecha"]))


def portada_caa(rgid):
    req = urllib.request.Request(CAA.format(rgid), method="HEAD", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:   # sigue el 307
            return CAA.format(rgid) if r.status == 200 else ""
    except OSError:
        return ""


class Sesion:
    """Canciones de lo que se considera el mismo disco."""

    def __init__(self):
        self.reiniciar()

    def reiniciar(self, guardar=False):
        """guardar: hueco largo (dar la vuelta o cambiar de disco). Se guarda
        la sesión por si la siguiente canción es la cara B del mismo disco."""
        if guardar and self.__dict__.get("canciones"):
            self.guardar()
        elif not guardar:
            # Sesiones guardadas, la más reciente primero. Varias: un falso
            # positivo de Shazam seguido de dar la vuelta guardaba el falso
            # y pisaba el disco bueno.
            self.anteriores = []
        self.candidatos = None
        self.canciones = []
        self.disco = None          # (id del grupo, datos, portada)
        self.cuadra = False        # la última canción casó con el disco de la sesión

    def guardar(self):
        self.anteriores = [(self.candidatos, self.canciones, self.disco)] + self.anteriores[:2]

    def restaurar(self):
        """La canción tras el hueco era la anticipada: mismo disco."""
        if self.anteriores:
            self.candidatos, self.canciones, self.disco = self.anteriores.pop(0)

    def siguiente(self):
        """La canción que viene detrás de la última, según las ediciones del
        disco elegido en las que las canciones de la sesión van en ese orden;
        se vota entre ellas (las de vinilo, si hay). Se intenta siempre, ya
        con una canción (Hugo: si falla, Shazam corrige y no se pierde
        nada). Dict con titulo, artista, dur (s), dur_actual (de la que
        suena) y vuelta (cambia de cara), o None."""
        if not (self.canciones and self.candidatos and self.disco):
            return None
        rgid = self.disco[0]
        listas = listas_de(rgid)
        oidas = [clave(c) for c in self.canciones]
        votos = []                       # (vinilo, siguiente, actual)
        vinilo_encaja = False
        for rel, datos in self.candidatos.items():
            pistas = listas.get(rel) if datos["grupo"] == rgid else None
            if not pistas:
                continue
            claves = [clave(p["titulo"]) for p in pistas]
            i = -1
            for k in oidas:
                i = next((j for j in range(i + 1, len(claves)) if claves[j] == k), None)
                if i is None:
                    break
            if i is None:
                continue
            vinilo_encaja = vinilo_encaja or datos["vinilo"]
            if i + 1 < len(pistas):
                votos.append((datos["vinilo"], pistas[i + 1], pistas[i], pistas, i))
        # Si un vinilo encaja, manda el vinilo; y si en él no hay siguiente,
        # se acabó el disco: los extras del CD no suenan en el plato (pasó
        # con la última de la cara B: anticipó un extra del CD).
        if vinilo_encaja:
            votos = [v for v in votos if v[0]]
        if not votos:
            return None
        cuenta = {}
        for v in votos:
            cuenta.setdefault(clave(v[1]["titulo"]), []).append(v)
        gana = max(cuenta.values(), key=len)
        # Hay ediciones en MusicBrainz sin duraciones: mejor una que las tenga.
        _, sig, act, pistas, i = max(gana, key=lambda v: bool(v[2]["dur"]))
        # Para la guía de Jellyfin: lo que queda de esta cara tras la que
        # suena (empezando por `sig`), en esa misma edición, y qué viene
        # después (dar la vuelta o fin del disco).
        cara = [p for p in pistas[i + 1:] if p["lado"] == act["lado"]] \
            if sig["lado"] == act["lado"] else []
        tras = "vuelta" if len(pistas) > i + 1 + len(cara) else "fin"
        return {"titulo": sig["titulo"], "artista": sig["artista"], "dur": sig["dur"],
                "dur_actual": act["dur"], "vuelta": sig["lado"] != act["lado"],
                "cara": [{"cancion": p["titulo"], "artista": p["artista"], "dur": p["dur"]} for p in cara],
                "tras": tras, "lado": act["lado"][1]}

    def anadir(self, artista, titulo):
        """Mete una canción nueva y devuelve el disco elegido (o None)."""
        comunes = {}
        self.cuadra = False
        if self.canciones and clave(self.canciones[-1]) == clave(titulo):
            # La misma otra vez (tras una anticipación fallida, Shazam vuelve
            # a dar la que sonaba): repetida, la sesión ya no casaba con el
            # orden de ninguna edición y no se preveía la siguiente.
            self.cuadra = True
            return self.disco
        def cruzar(cand):
            grupos = {e["grupo"] for e in cand.values()}
            # Con muchos discos candidatos la consulta acotada sería enorme:
            # entonces, búsqueda general (que se cruza igual).
            ed = discos_con(artista, titulo, grupos if len(grupos) <= 60 else None)
            return {k: {**v, "posiciones": v["posiciones"] + ed[k]["posiciones"]}
                    for k, v in cand.items() if k in ed}
        if self.candidatos:
            comunes = cruzar(self.candidatos)
        for i, (cand, canciones, disco) in enumerate(self.anteriores):
            if comunes:
                break
            # El disco de antes, guardado: tras dar la vuelta sin anticipar
            # (buscando entre todos ganaba un recopilatorio: «The Look of
            # Love» de Diana Krall, 2016, en vez de «Live in Paris»), o tras
            # un falso positivo de Shazam a media cara.
            comunes = cruzar(cand)
            if comunes:
                log(f"«{titulo}» es del disco de antes: se recupera.")
                self.canciones, self.disco = canciones, disco
                del self.anteriores[i]
                if self.canciones and clave(self.canciones[-1]) == clave(titulo):
                    self.candidatos, self.cuadra = comunes, True
                    return self.disco      # la que sonaba antes del falso positivo
        if comunes:
            self.candidatos = comunes
            self.cuadra = True
        else:
            ediciones = discos_con(artista, titulo)
            if not ediciones:
                return self.disco
            if self.candidatos:
                # Se guarda: si era un falso positivo de Shazam («Yeahhh» de
                # The Whiteliner a media «'S Wonderful»), la siguiente lo
                # recupera. Antes se perdía el disco entero.
                log(f"«{titulo}» no casa con ningún disco de la sesión: disco nuevo (se guarda el de antes).")
                if self.canciones:
                    self.guardar()
                self.canciones = []
            self.candidatos = ediciones
        self.canciones.append(titulo)
        datos = elegir(self.candidatos)
        rgid = datos["grupo"]
        if not self.disco or self.disco[0] != rgid:
            self.disco = (rgid, datos, portada_caa(rgid))
            log(f"Disco: {datos['titulo']} ({datos['fecha'][:4]}) — "
                f"{len(self.candidatos)} ediciones posibles con {len(self.canciones)} canciones.")
        return self.disco


class Pantalla:
    """Lo que enseña la ficha: el tema y, si la hay y está confirmada, la
    letra con su sincronía. La pinta pintar_ficha; animar() la repinta al
    cambiar de línea."""

    def __init__(self):
        self.tema = None
        self.letra = None          # {"lineas": [(s, texto)], "duracion": s}
        self.sincro = None         # lrc.Sincro
        self.confirmada = False
        self.idx = None            # línea pintada (None = ficha sin letra)
        self.cerrojo = asyncio.Lock()

    def quitar_letra(self):
        self.letra = self.sincro = None
        self.confirmada = False

    def linea(self):
        """Línea que toca ahora, o None si no hay que enseñar letra."""
        if not (self.letra and self.sincro and self.confirmada):
            return None
        pos = self.sincro.posicion()
        lineas = self.letra["lineas"]
        if pos > max(lineas[-1][0], self.letra["duracion"]) + FIN_LETRA:
            return None
        i = lrc.indice(lineas, pos)
        if not self.letra["sincronizada"]:
            # Por páginas: la línea estimada no es fiable, así que se pasa
            # de página cuando la estimación llega a su penúltima línea.
            i = max(i, 0) // PASO_PAGINA * PASO_PAGINA
        return i


pantalla = Pantalla()


async def pintar_ficha(tema=..., forzar=True):
    """Pinta la ficha. tema=... deja el tema actual. Sin forzar, solo si la
    línea de la letra ha cambiado."""
    if tema is not ...:
        pantalla.tema = tema
    if not os.path.isdir(os.path.dirname(FICHA)):
        return
    async with pantalla.cerrojo:
        idx = pantalla.linea()
        if not forzar and idx == pantalla.idx:
            return
        pantalla.idx = idx
        lineas = pantalla.letra["lineas"] if idx is not None else None
        sincronizada = bool(pantalla.letra and pantalla.letra["sincronizada"])
        try:
            await asyncio.to_thread(ficha.pintar, pantalla.tema, FICHA, lineas, idx, sincronizada)
        except Exception as e:  # una ficha rota no debe tumbar el reconocedor
            log(f"AVISO: no pude pintar la ficha ({type(e).__name__}: {e}).")


async def animar():
    """Repinta la ficha cuando cambia la línea de la letra (o se acaba)."""
    while True:
        await asyncio.sleep(0.25)
        if pantalla.letra or pantalla.idx is not None:
            await pintar_ficha(forzar=False)


def buscar_letra(tema, album_shazam):
    try:
        letra = lrc.buscar(tema["artista"], tema["cancion"],
                           (tema.get("album"), album_shazam), titulo_para_buscar(tema["cancion"]))
    except Exception as e:  # LRCLIB caído: ficha sin letra
        log(f"AVISO: LRCLIB no responde ({type(e).__name__}: {e}).")
        return None
    if letra:
        tipo = ("sincronizadas" if letra["sincronizada"] else
                "con la sincronía de otra versión: por páginas" if letra.get("copiada") else
                "SIN sincronizar, por páginas")
        log(f"Letra: {len(letra['lineas'])} líneas {tipo} (LRCLIB, «{letra['album']}», "
            f"{int(letra['duracion'])} s).")
    else:
        log("Letra: LRCLIB no la tiene.")
    return letra


def poner_titulo_icecast(texto):
    q = urllib.parse.urlencode({"mount": MOUNT, "mode": "updinfo", "charset": "UTF-8", "song": texto})
    req = urllib.request.Request(f"http://{ICECAST}/admin/metadata?{q}")
    req.add_header("Authorization", "Basic " + b64encode(f"source:{PASSWORD}".encode()).decode())
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except OSError as e:
        log(f"AVISO: no pude poner el título en Icecast: {e}")


def clave_de(tema):
    return (clave(tema.get("cancion")), lrc.normalizar(tema.get("artista")))


def mismo_tema(a, b):
    """Misma canción aunque Shazam y MusicBrainz la escriban distinto."""
    if not (a and b) or clave(a.get("cancion")) != clave(b.get("cancion")):
        return False
    x, y = lrc.normalizar(a.get("artista")), lrc.normalizar(b.get("artista"))
    return bool(x and y) and (x in y or y in x)


def publicar(tema):
    escribir_tema(tema)
    # Un solo texto libre (StreamTitle): el álbum va entre corchetes.
    titulo = f"{tema['artista']} - {tema['cancion']}"
    if tema.get("album"):
        titulo += f" [{tema['album']}]"
    poner_titulo_icecast(titulo)


def programar(tema, sincro, dur, cara, tras, lado):
    """Programación del resto de la cara para la guía de Jellyfin (la
    escribe vinilo-video como si fueran programas): inicio y fin (epoch) de
    la que suena y de las que faltan, según las duraciones de MusicBrainz, y
    qué viene después (tras: dar la vuelta o fin del disco). Sin duración de
    la que suena no se programa nada; si falta la de una de las siguientes,
    la programación acaba antes de ella."""
    for k in ("inicio", "fin", "proximas", "tras"):
        tema.pop(k, None)
    if not dur:
        return
    ahora = time.time()
    t = ahora - (sincro.posicion() - sincro.desfase) if sincro else ahora
    tema["inicio"], tema["fin"] = round(t), round(t + dur)
    t += dur
    proximas = []
    for p in cara:
        if not p["dur"]:
            break
        t += HUECO_GUIA
        proximas.append({"cancion": p["cancion"], "artista": p["artista"] or tema["artista"],
                         "inicio": round(t), "fin": round(t + p["dur"])})
        t += p["dur"]
    tema["proximas"] = proximas
    if len(proximas) == len(cara):
        tema["tras"] = {"que": tras, "lado": lado or "", "inicio": round(t)}


def cuando_anticipar(prediccion, sincro, actual, pista):
    """Instante (monotónico) en que empezó la canción nueva si toca
    anticipar la prevista, o None. Toca si el hueco empezó cuando la que
    sonaba estaba acabando: un pasaje bajo a media canción no es fin."""
    if not (prediccion and sincro and actual) or prediccion["de"] != clave_de(actual):
        return None
    dur = prediccion["dur_actual"]
    if not dur:
        log("No anticipo: no sé cuánto dura la canción que sonaba.")
        return None
    epoch, hueco = pista
    mono, wall = time.monotonic(), time.time()
    pos = sincro.posicion(mono - (wall - (epoch - hueco))) - sincro.desfase
    if not dur - ANTES_FIN <= pos <= dur + DESPUES_FIN:
        log(f"No anticipo: el hueco empezó en el segundo {pos:.0f} de {dur:.0f} de la canción.")
        return None
    return mono - (wall - epoch)


async def main():
    registro.recortar(RECONOCIDAS)
    shazam = Shazam()
    sesion = Sesion()
    actual = {}            # último tema publicado
    estado_previo = ""
    silencio_desde = None
    proxima = 0.0          # cuándo toca preguntar
    ultima_consulta = 0.0
    pista_vista = leer_pista()
    fallos_seguidos = 0
    sincro = None          # posición en la canción que suena (Shazam o anticipada)
    prediccion = None      # la que viene detrás de `actual`
    anticipada = None      # {"restaurar": bool, "tiempo": epoch si se pasó por tiempo} hasta que Shazam la confirma
    reconocida_wall = 0.0  # epoch en que Shazam dio la última canción nueva
    sin_tiempo = None      # canción cuya duración no cuadra: no pasar por tiempo
    dudosa = False         # la que suena contradecía el disco y falta confirmarla
    escribir_tema({})
    await pintar_ficha(None)
    asyncio.create_task(animar())
    log(f"Reconocedor en marcha: {MOUNT}, cada {INTERVALO} s mientras suene.")

    async def poner_creditos(tema, escribir=True):
        """Compositor, letrista, producción... (MusicBrainz) en el tema, para
        la guía de Jellyfin y el panel. Sin ellos, el tema sigue igual."""
        if not tema or tema.get("creditos"):
            return
        try:
            c = await asyncio.to_thread(creditos, sesion, tema["cancion"])
        except Exception as e:  # MusicBrainz caído: sin créditos
            log(f"AVISO: no pude sacar los créditos ({type(e).__name__}: {e}).")
            return
        if c:
            tema["creditos"] = c
            if c.get("sello") and not tema.get("sello"):
                tema["sello"] = c["sello"]
            if escribir:
                escribir_tema(tema)
            if pantalla.tema is tema:
                await pintar_ficha()     # la ficha de la tele los enseña
            log(f"Créditos: {', '.join(f'{k} {len(v)}' for k, v in c.items() if isinstance(v, list))}.")

    async def preparar():
        """Prevé la siguiente canción y deja su letra en la caché."""
        nonlocal prediccion
        prediccion = None
        # Créditos y parrilla se escriben juntos: un solo refresco de la guía.
        await poner_creditos(actual, escribir=False)
        try:
            p = await asyncio.to_thread(sesion.siguiente)
        except Exception as e:  # MusicBrainz caído: sin anticipación
            log(f"AVISO: no pude prever la siguiente ({type(e).__name__}: {e}).")
            p = None
        if not p:
            if actual:
                escribir_tema(actual)
            return
        p["de"] = clave_de(actual)
        p["artista"] = p["artista"] or actual["artista"]
        if not p["dur_actual"] and pantalla.letra:
            # Sin duración en MusicBrainz: la de LRCLIB (pasó con «Your
            # Song» de Elton John y no se anticipó nada).
            p["dur_actual"] = pantalla.letra["duracion"]
        prediccion = p
        log(f"Siguiente prevista: {p['artista']} - {p['titulo']}" + (" (otra cara)" if p["vuelta"] else "") + ".")
        programar(actual, sincro, p["dur_actual"], p["cara"], p["tras"], p["lado"])
        escribir_tema(actual)
        try:
            await asyncio.to_thread(lrc.buscar, p["artista"], p["titulo"], (actual.get("album"),),
                                    titulo_para_buscar(p["titulo"]))
        except Exception:
            pass                 # ya se intentará al anticiparla

    async def anticipar(inicio, por_tiempo=False):
        """Pasa ya a la prevista, como si hubiera empezado en `inicio`
        (monotónico), hasta que Shazam la confirme o la corrija."""
        nonlocal actual, prediccion, sincro, anticipada
        p = prediccion
        tema = {"cancion": p["titulo"], "artista": p["artista"],
                "album": actual.get("album", ""), "ano": actual.get("ano", ""), "sello": "",
                "portada": actual.get("portada", ""), "shazam": "",
                "musicbrainz": actual.get("musicbrainz", ""),
                "actualizado": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        anticipada = {"restaurar": not sesion.canciones and bool(sesion.anteriores),
                      "tiempo": time.time() if por_tiempo else None, "de": clave_de(actual)}
        actual, prediccion = tema, None
        sincro = lrc.Sincro(0.0, inicio, DESFASE_LETRA)
        # La guía sigue con lo que quedaba de la cara (se rehace al confirmarla).
        # Tras dar la vuelta no: la cara nueva se sabe al confirmar la canción.
        if not p["vuelta"]:
            programar(tema, sincro, p["dur"], p["cara"][1:], p["tras"], p["lado"])
        pantalla.quitar_letra()
        await poner_creditos(tema)
        letra = await asyncio.to_thread(buscar_letra, tema, "")
        if letra:
            pantalla.letra, pantalla.sincro, pantalla.confirmada = letra, sincro, True
        await pintar_ficha(tema)
        publicar(tema)
        log(f"Anticipo{' por tiempo' if por_tiempo else ''}: {tema['artista']} - {tema['cancion']} "
            "(a confirmar con Shazam).")

    while True:
        est = leer_estado()
        emitiendo = est.get("emision") == "Activa"
        sonando = emitiendo and est.get("estado") == "Sonando"
        ahora = time.monotonic()

        if not emitiendo:
            if actual or sesion.canciones:
                log("Sin emisión: borro el tema y la sesión.")
                actual = {}
                sesion.reiniciar()
                sincro = prediccion = anticipada = None
                dudosa = False
                pantalla.quitar_letra()
                escribir_tema({})
                await pintar_ficha(None)
            estado_previo = est.get("estado", "")
            await asyncio.sleep(SONDEO)
            continue

        # Pista nueva (el capturador ha visto acabar un hueco): reconocer en
        # cuanto haya unos segundos de canción. Un hueco largo es cambio de
        # disco (o de cara): sesión nueva, guardando la vieja por si es la
        # cara B. Si la que sonaba estaba acabando y se sabe la siguiente,
        # se anticipa.
        pista = leer_pista()
        if pista and pista != pista_vista:
            pista_vista = pista
            inicio = cuando_anticipar(prediccion, sincro, actual, pista)
            if pista[1] >= SILENCIO_NUEVO_DISCO and sesion.canciones:
                log(f"Hueco de {int(pista[1])} s: posible disco nuevo, sesión nueva.")
                sesion.reiniciar(guardar=True)
            if inicio is not None and reconocida_wall >= pista[0]:
                # Shazam ya oyó la canción nueva en una consulta que pilló el
                # cambio («'Deed I Do» reconocida y aun así anticipada la de
                # después): no anticipar sobre ella.
                inicio = None
            if inicio is None and anticipada and (
                    pista[1] >= SILENCIO_NUEVO_DISCO
                    or (anticipada["tiempo"] is not None
                        and pista[0] - pista[1] - anticipada["tiempo"] <= RESINCRONIZAR)):
                # La anticipada aún sin confirmar empieza aquí: tras dar la
                # vuelta (se anticipó con el hueco del final de la cara) o
                # con un hueco justo detrás de pasar por tiempo (aplausos).
                sincro = lrc.Sincro(0.0, time.monotonic() - (time.time() - pista[0]), DESFASE_LETRA)
                if pantalla.letra:
                    pantalla.sincro = sincro
                anticipada["tiempo"] = None
                log("La anticipada empieza aquí (tras el hueco).")
            elif inicio is not None:
                await anticipar(inicio)
            elif pantalla.sincro:
                # Acabó la canción: la letra fuera hasta reconocer la
                # siguiente. Se guarda: si era un falso cambio (pasaje muy
                # bajo) y Shazam vuelve a dar la misma canción, reaparece.
                pantalla.sincro = None
                await pintar_ficha()
            proxima = min(proxima, max(ahora + RETARDO_PISTA, ultima_consulta + MIN_ENTRE_CONSULTAS))

        if not sonando:
            silencio_desde = silencio_desde or ahora
        else:
            if silencio_desde and ahora - silencio_desde >= SILENCIO_NUEVO_DISCO and sesion.canciones:
                log(f"{int(ahora - silencio_desde)} s sin música: posible disco nuevo, sesión nueva.")
                sesion.reiniciar(guardar=True)
            silencio_desde = None
            # De silencio a música: canción o cara nueva. Preguntar ya.
            if estado_previo != "Sonando":
                proxima = min(proxima, ahora + 5)
        estado_previo = est.get("estado", "")

        # Sin hueco (directos: los aplausos enlazan una canción con otra y el
        # nivel no baja): al agotarse la que suena, según Shazam y la duración
        # de MusicBrainz, se pasa igual a la prevista. Al dar la vuelta no:
        # eso siempre deja un hueco largo.
        if sonando and prediccion and sincro and actual and not prediccion["vuelta"] \
                and prediccion["de"] == clave_de(actual) and prediccion["dur_actual"] \
                and prediccion["de"] != sin_tiempo:
            sobra = sincro.posicion() - sincro.desfase - prediccion["dur_actual"]
            if sobra >= 0:
                log(f"La canción se ha agotado ({prediccion['dur_actual']:.0f} s) sin hueco.")
                await anticipar(time.monotonic() - sobra, por_tiempo=True)
                proxima = min(proxima, max(time.monotonic() + RETARDO_PISTA,
                                           ultima_consulta + MIN_ENTRE_CONSULTAS))
                ahora = time.monotonic()

        if sonando and ahora >= proxima:
            ultima_consulta = ahora
            try:
                clip, t0 = await asyncio.to_thread(capturar_clip)
                resultado = await shazam.recognize(clip)
                tema = interpretar(resultado)
            except Exception as e:  # red, Icecast sin mount, Shazam caído o 429
                log(f"AVISO: fallo al reconocer ({type(e).__name__}: {e}); reintento en {ESPERA_ERROR} s.")
                proxima = ahora + ESPERA_ERROR
                await asyncio.sleep(SONDEO)
                continue
            proxima = time.monotonic() + INTERVALO
            if tema is None:
                fallos_seguidos += 1
                if fallos_seguidos == 1:
                    log("Shazam no reconoce lo que suena (se mantiene el tema anterior).")
            elif mismo_tema(tema, actual):
                fallos_seguidos = 0
                offset = offset_de(resultado)
                if offset is not None:
                    sincro = lrc.Sincro(offset, t0, DESFASE_LETRA)
                if pantalla.letra and sincro:
                    # También sin offset: si un hueco quitó la letra, vuelve
                    # con la sincronía que hubiera.
                    pantalla.sincro = sincro
                if anticipada:
                    # Acertada: entra en la sesión (tras dar la vuelta, la
                    # del disco de antes) y se prevé la siguiente.
                    if anticipada["restaurar"]:
                        sesion.restaurar()
                    anticipada = None
                    log(f"Shazam confirma la anticipada: {actual['cancion']}.")
                    try:
                        await asyncio.to_thread(sesion.anadir, actual["artista"], actual["cancion"])
                    except Exception as e:
                        log(f"AVISO: MusicBrainz no responde ({type(e).__name__}: {e}).")
                    await preparar()
                if dudosa:
                    # Shazam la ha dado dos veces: disco nuevo de verdad.
                    dudosa = False
                    log(f"Confirmada: {actual['cancion']}.")
                    await preparar()
                if pantalla.letra and not pantalla.confirmada:
                    pantalla.confirmada = True
                    log("Letra: canción confirmada, sale la letra.")
                if pantalla.letra:
                    await pintar_ficha()
            else:
                fallos_seguidos = 0
                offset = offset_de(resultado)
                if anticipada:
                    log(f"Anticipación fallida: Shazam dice {tema['artista']} - {tema['cancion']}.")
                    if anticipada["tiempo"] is not None and clave_de(tema) == anticipada["de"]:
                        # Seguía la de antes: dura más que en MusicBrainz y
                        # volvería a saltar en cuanto Shazam la diera.
                        sin_tiempo = clave_de(tema)
                    anticipada = None
                album_shazam = tema["album"]
                pantalla.quitar_letra()
                previas = len(sesion.canciones)
                try:
                    disco = await asyncio.to_thread(sesion.anadir, tema["artista"], tema["cancion"])
                except Exception as e:  # MusicBrainz caído: queda el álbum de Shazam
                    log(f"AVISO: MusicBrainz no responde ({type(e).__name__}: {e}).")
                    disco = sesion.disco
                if disco:
                    rgid, datos, portada = disco
                    tema.update(album=datos["titulo"], ano=datos["fecha"][:4],
                                sello="", musicbrainz=rgid)
                    if portada:
                        tema["portada"] = portada
                tema["actualizado"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                actual = tema
                reconocida_wall = time.time()
                sincro = lrc.Sincro(offset, t0, DESFASE_LETRA) if offset is not None else None
                escribir_tema(tema)
                letra = await asyncio.to_thread(buscar_letra, tema, album_shazam)
                if letra and sincro:
                    pantalla.letra, pantalla.sincro = letra, sincro
                    # Primera canción del disco (no hay con qué contradecirse)
                    # o casa con el disco que ya sonaba: vale. Si contradice
                    # el disco (falso positivo típico de Shazam), a confirmar
                    # con otra consulta enseguida.
                    pantalla.confirmada = previas == 0 or sesion.cuadra
                dudosa = previas > 0 and not sesion.cuadra
                if dudosa:
                    # Contradice el disco (falso positivo típico de Shazam):
                    # otra consulta enseguida, haya letra o no, y nada de
                    # prever ni anticipar a partir de ella hasta confirmarla.
                    proxima = min(proxima, time.monotonic() + CONFIRMAR)
                await pintar_ficha(tema)
                publicar(tema)
                log(f"Suena: {tema['artista']} - {tema['cancion']} ({tema['album']}, {tema['ano']})"
                    + (" — contradice el disco, a confirmar." if dudosa else ""))
                if dudosa:
                    prediccion = None
                else:
                    await preparar()
            if tema is not None:
                # Registro para vinilo-grabar: lo que Shazam acaba de reconocer
                # (nunca una anticipación) y el disco ya deducido. Solo añade:
                # no cambia nada de lo de arriba.
                registro.anotar(RECONOCIDAS, registro.linea(
                    time.time() - (time.monotonic() - t0), offset_de(resultado), tema, actual))

        await asyncio.sleep(SONDEO)


if __name__ == "__main__":
    asyncio.run(main())
