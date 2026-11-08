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
  - la letra sincronizada en la ficha (letra.py, de LRCLIB), con la línea
    que suena resaltada. Shazam da en qué segundo de la canción va el trozo
    (offset) y con eso se sigue la canción, reajustando en cada consulta.
    Contra los falsos positivos de Shazam (una canción de otro artista en
    mitad de un disco), la letra solo sale cuando la canción está
    confirmada: casa con el disco de la sesión o Shazam la da dos veces
    seguidas (la segunda consulta se adelanta a CONFIRMAR s).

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
    return off if off >= 0 else None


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
    global _ultima_mb
    url = MB + "?" + urllib.parse.urlencode({"query": query, "limit": 100, "offset": offset, "fmt": "json"})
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
                "vinilo": any("Vinyl" in (m.get("format") or "") for m in rel.get("media", []))}
    return ediciones


def rango(e):
    if e["tipo"] == "Album" and not e["sec"]:
        return 0                      # álbum de estudio
    if e["tipo"] == "Album" and "Live" not in e["sec"]:
        return 1                      # recopilatorio, banda sonora...
    if e["tipo"] == "Album":
        return 2                      # directo
    return 3                          # single, EP, sin tipo


def elegir(candidatos):
    # Edición en vinilo; luego el tipo de disco; luego la más antigua.
    return min(candidatos.values(), key=lambda e: (not e["vinilo"], rango(e), e["fecha"]))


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

    def reiniciar(self):
        self.candidatos = None
        self.canciones = []
        self.disco = None          # (id del grupo, datos, portada)
        self.cuadra = False        # la última canción casó con el disco de la sesión

    def anadir(self, artista, titulo):
        """Mete una canción nueva y devuelve el disco elegido (o None)."""
        comunes = {}
        self.cuadra = False
        if self.candidatos:
            grupos = {e["grupo"] for e in self.candidatos.values()}
            # Con muchos discos candidatos la consulta acotada sería enorme:
            # entonces, búsqueda general (que se cruza igual).
            ed = discos_con(artista, titulo, grupos if len(grupos) <= 60 else None)
            comunes = {k: v for k, v in self.candidatos.items() if k in ed}
        if comunes:
            self.candidatos = comunes
            self.cuadra = True
        else:
            ediciones = discos_con(artista, titulo)
            if not ediciones:
                return self.disco
            if self.candidatos:
                log(f"«{titulo}» no casa con ningún disco de la sesión: disco nuevo.")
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
        return lrc.indice(lineas, pos)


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
        try:
            await asyncio.to_thread(ficha.pintar, pantalla.tema, FICHA, lineas, idx)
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
        log(f"Letra: {len(letra['lineas'])} líneas sincronizadas (LRCLIB, «{letra['album']}», "
            f"{int(letra['duracion'])} s).")
    else:
        log("Letra: no hay letra sincronizada.")
    return letra


def poner_titulo_icecast(texto):
    q = urllib.parse.urlencode({"mount": MOUNT, "mode": "updinfo", "charset": "UTF-8", "song": texto})
    req = urllib.request.Request(f"http://{ICECAST}/admin/metadata?{q}")
    req.add_header("Authorization", "Basic " + b64encode(f"source:{PASSWORD}".encode()).decode())
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except OSError as e:
        log(f"AVISO: no pude poner el título en Icecast: {e}")


async def main():
    shazam = Shazam()
    sesion = Sesion()
    actual = {}            # último tema publicado
    estado_previo = ""
    silencio_desde = None
    proxima = 0.0          # cuándo toca preguntar
    ultima_consulta = 0.0
    pista_vista = leer_pista()
    fallos_seguidos = 0
    escribir_tema({})
    await pintar_ficha(None)
    asyncio.create_task(animar())
    log(f"Reconocedor en marcha: {MOUNT}, cada {INTERVALO} s mientras suene.")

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
                pantalla.quitar_letra()
                escribir_tema({})
                await pintar_ficha(None)
            estado_previo = est.get("estado", "")
            await asyncio.sleep(SONDEO)
            continue

        # Pista nueva (el capturador ha visto acabar un hueco): reconocer en
        # cuanto haya unos segundos de canción. Un hueco largo es cambio de
        # disco (o de cara): sesión nueva.
        pista = leer_pista()
        if pista and pista != pista_vista:
            pista_vista = pista
            # Acabó la canción: la letra fuera hasta reconocer la siguiente.
            # Se guarda la letra: si era un falso cambio (pasaje muy
            # bajo) y Shazam vuelve a dar la misma canción, reaparece.
            if pantalla.sincro:
                pantalla.sincro = None
                await pintar_ficha()
            if pista[1] >= SILENCIO_NUEVO_DISCO and sesion.canciones:
                log(f"Hueco de {int(pista[1])} s: posible disco nuevo, sesión nueva.")
                sesion.reiniciar()
            proxima = min(proxima, max(ahora + RETARDO_PISTA, ultima_consulta + MIN_ENTRE_CONSULTAS))

        if not sonando:
            silencio_desde = silencio_desde or ahora
        else:
            if silencio_desde and ahora - silencio_desde >= SILENCIO_NUEVO_DISCO and sesion.canciones:
                log(f"{int(ahora - silencio_desde)} s sin música: posible disco nuevo, sesión nueva.")
                sesion.reiniciar()
            silencio_desde = None
            # De silencio a música: canción o cara nueva. Preguntar ya.
            if estado_previo != "Sonando":
                proxima = min(proxima, ahora + 5)
        estado_previo = est.get("estado", "")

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
            else:
                fallos_seguidos = 0
                offset = offset_de(resultado)
                misma = (tema["artista"], tema["cancion"]) == (actual.get("artista"), actual.get("cancion"))
                if misma and pantalla.letra and offset is not None:
                    # Reajuste de la sincronía; y segunda vez seguida: confirmada.
                    pantalla.sincro = lrc.Sincro(offset, t0, DESFASE_LETRA)
                    if not pantalla.confirmada:
                        pantalla.confirmada = True
                        log("Letra: canción confirmada, sale la letra.")
                    await pintar_ficha()
                if not misma:
                    album_shazam = tema["album"]
                    pantalla.quitar_letra()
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
                    escribir_tema(tema)
                    letra = await asyncio.to_thread(buscar_letra, tema, album_shazam)
                    if letra and offset is not None:
                        pantalla.letra = letra
                        pantalla.sincro = lrc.Sincro(offset, t0, DESFASE_LETRA)
                        # Casa con el disco que ya sonaba (≥2 canciones): vale.
                        # Si no, a confirmar con otra consulta enseguida.
                        pantalla.confirmada = sesion.cuadra and len(sesion.canciones) >= 2
                        if not pantalla.confirmada:
                            proxima = min(proxima, time.monotonic() + CONFIRMAR)
                    await pintar_ficha(tema)
                    # Un solo texto libre (StreamTitle): el álbum va entre corchetes.
                    titulo = f"{tema['artista']} - {tema['cancion']}"
                    if tema.get("album"):
                        titulo += f" [{tema['album']}]"
                    poner_titulo_icecast(titulo)
                    log(f"Suena: {tema['artista']} - {tema['cancion']} ({tema['album']}, {tema['ano']})")

        await asyncio.sleep(SONDEO)


if __name__ == "__main__":
    asyncio.run(main())
