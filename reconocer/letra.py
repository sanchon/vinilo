"""Letra de lo que suena (LRCLIB) para la ficha del canal.

LRCLIB (lrclib.net) es un servicio comunitario, gratuito y sin clave, que da
letras con la marca de tiempo de cada línea (formato LRC). Se busca por
artista y canción y, entre los resultados con letra sincronizada, se prefiere
el que coincide con el disco que suena; si no, la duración más repetida (la
versión «normal» de la canción, no un directo o una edición de radio).
Si solo hay letra sin marcas de tiempo, se usa esa: se reparte a lo largo de
la canción y la ficha la enseña por páginas, sin resaltar línea.

Las letras solo viven en memoria del reconocedor: no se escriben en disco ni
en el log (solo cuántas líneas tienen).

Sincronía: Shazam devuelve el `offset`, en qué segundo de la canción empieza
el trozo que se le mandó. Con la hora a la que se empezó a coger ese trozo,
posicion(t) = offset + (t - t0) + DESFASE. El trozo y el canal de vídeo
salen del mismo mount de Icecast y los dos entran con su ráfaga inicial
(burst-size, ~1,6 s de MP3), así que se compensan y DESFASE ronda 0; se
ajusta con VINILO_LETRA_DESFASE (segundos, + = la letra va antes).
"""
import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request

API = "https://lrclib.net/api/search"
UA = "vinilo-srv3/1.0 (homelab; letra de lo que suena)"
_LRC = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
_cache = {}          # (artista, cancion) -> letra o None (también los fallos de "no hay")


def normalizar(t):
    # Apóstrofos fuera, rectos o tipográficos: «I’ve» quedaba «ive» y «I've»,
    # «i ve», y una anticipación acertada se daba por fallida.
    t = re.sub(r"['’‘`´]", "", t or "")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\s*[\(\[].*?[\)\]]", "", t)          # (Remastered), [Live]...
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def parsear_lrc(texto):
    """[(segundo, línea)] ordenado. Una línea con varias marcas sale varias
    veces; las etiquetas [ar:...] y demás se ignoran."""
    lineas = []
    for fila in (texto or "").splitlines():
        marcas = list(_LRC.finditer(fila))
        if not marcas:
            continue
        resto = fila[marcas[-1].end():].strip()
        for m in marcas:
            seg = int(m.group(1)) * 60 + float(m.group(2).replace(":", "."))
            lineas.append((seg, resto))
    lineas.sort(key=lambda x: x[0])
    return lineas


def _buscar(artista, cancion):
    q = urllib.parse.urlencode({"artist_name": artista, "track_name": cancion})
    req = urllib.request.Request(f"{API}?{q}", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def elegir(resultados, artista, albumes, campo="syncedLyrics"):
    """El resultado con letra (`campo`: syncedLyrics o plainLyrics) que mejor
    encaja, o None."""
    art = normalizar(artista)
    buenos = [r for r in resultados
              if (r.get(campo) or "").strip() and not r.get("instrumental")
              and art and (art in normalizar(r.get("artistName")) or normalizar(r.get("artistName")) in art)]
    if not buenos:
        return None
    albumes = {normalizar(a) for a in albumes if a}
    # Duración más repetida (±2 s): la versión de estudio suele ser mayoría.
    def votos(r):
        d = r.get("duration") or 0
        return sum(1 for o in buenos if abs((o.get("duration") or 0) - d) <= 2)
    return max(buenos, key=lambda r: (normalizar(r.get("albumName")) in albumes, votos(r)))


def copiada(elegido, resultados):
    """La letra sincronizada es de otra versión de la canción. En LRCLIB se
    copia la misma (mismas marcas de tiempo) a otras versiones: la de «A
    Case of You» de estudio (296 s, última línea en el 262) está también en
    las de «Live in Paris» (424 s), con su larga intro de piano, y salía
    desfasada. Entre las entradas con ese mismo LRC, es de la versión en la
    que la última línea cae más cerca del final sin pasarse; si la que suena
    dura más de 20 s distinto, la sincronía no vale."""
    texto = elegido["syncedLyrics"].strip()
    lineas = parsear_lrc(texto)
    if not lineas:
        return False
    ultima = max(s for s, t in lineas if t.strip()) if any(t.strip() for _, t in lineas) else lineas[-1][0]
    durs = {r.get("duration") or 0 for r in resultados
            if (r.get("syncedLyrics") or "").strip() == texto} - {0}
    encajan = [d for d in durs if d >= ultima]
    if len(durs) < 2 or not encajan:
        return False
    propia = min(encajan, key=lambda d: d - ultima)
    return abs((elegido.get("duration") or 0) - propia) > 20


# Letra sin sincronizar: se reparte entre estos tantos por uno de la
# canción (la intro y el final suelen ser instrumentales) y se enseña por
# páginas, sin resaltar ninguna línea.
SIN_SINCRO_DESDE, SIN_SINCRO_HASTA = 0.08, 0.92
DURACION_SUPUESTA = 240


def repartir(texto, duracion):
    """[(segundo estimado, línea)] para una letra sin marcas de tiempo."""
    lineas = [l.strip() for l in (texto or "").splitlines() if l.strip()]
    dur = duracion or DURACION_SUPUESTA
    ini, fin = dur * SIN_SINCRO_DESDE, dur * SIN_SINCRO_HASTA
    paso = (fin - ini) / max(len(lineas), 1)
    return [(ini + n * paso, l) for n, l in enumerate(lineas)]


def buscar(artista, cancion, albumes=(), titulo_corto=None):
    """Letra como {"lineas": [(s, texto)], "duracion": s, "album": ...,
    "sincronizada": bool}, o None si no la hay. Primero la sincronizada; si
    LRCLIB solo tiene la letra sin marcas, esa, con tiempos estimados
    (repartir). Lanza OSError/ValueError si LRCLIB no responde (entonces no
    se guarda en la caché y se reintenta otra vez)."""
    clave = (normalizar(artista), normalizar(cancion))
    if clave in _cache:
        return _cache[clave]
    todos = []
    for titulo in dict.fromkeys(t for t in (cancion, titulo_corto) if t):
        todos += _buscar(artista, titulo)
        if elegir(todos, artista, albumes):
            break
    letra = None
    elegido = elegir(todos, artista, albumes)
    # Si su sincronía es de otra versión, otro LRC distinto que sí sea de
    # esta duración (±20 s); si no lo hay, la copiada, por páginas.
    if elegido and copiada(elegido, todos):
        dur = elegido.get("duration") or 0
        otros = [r for r in todos if (r.get("syncedLyrics") or "").strip()
                 and r["syncedLyrics"].strip() != elegido["syncedLyrics"].strip()
                 and abs((r.get("duration") or 0) - dur) <= 20]
        alternativo = elegir(otros, artista, albumes)
        if alternativo and not copiada(alternativo, todos):
            elegido = alternativo
    if elegido:
        lineas = parsear_lrc(elegido["syncedLyrics"])
        if len(lineas) >= 3 and copiada(elegido, todos):
            # Sincronía de otra versión: por páginas, sin resaltar línea.
            lineas = repartir("\n".join(t for _, t in lineas), elegido.get("duration") or 0)
            letra = {"lineas": lineas, "duracion": elegido.get("duration") or DURACION_SUPUESTA,
                     "album": elegido.get("albumName") or "", "sincronizada": False,
                     "copiada": True}
        elif len(lineas) >= 3:
            letra = {"lineas": lineas, "duracion": elegido.get("duration") or 0,
                     "album": elegido.get("albumName") or "", "sincronizada": True}
    if not letra:
        elegido = elegir(todos, artista, albumes, "plainLyrics")
        if elegido:
            lineas = repartir(elegido["plainLyrics"], elegido.get("duration") or 0)
            if len(lineas) >= 3:
                letra = {"lineas": lineas, "duracion": elegido.get("duration") or DURACION_SUPUESTA,
                         "album": elegido.get("albumName") or "", "sincronizada": False}
    _cache[clave] = letra
    if len(_cache) > 500:
        _cache.pop(next(iter(_cache)))
    return letra


def indice(lineas, posicion):
    """Índice de la línea que toca en `posicion` (s); -1 antes de la primera."""
    i = -1
    for n, (seg, _) in enumerate(lineas):
        if seg <= posicion:
            i = n
        else:
            break
    return i


class Sincro:
    """Dónde va la canción: posicion() = offset + (ahora - t0) + desfase."""

    def __init__(self, offset, t0, desfase=0.0):
        self.offset, self.t0, self.desfase = offset, t0, desfase

    def posicion(self, ahora=None):
        return self.offset + ((ahora if ahora is not None else time.monotonic()) - self.t0) + self.desfase
