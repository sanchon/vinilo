"""Reconoce lo que suena en el vinilo (contenedor "vinilo-reconocer").

Mientras el capturador emite y hay música, coge un trozo del mount MP3 de
Icecast y se lo pasa a Shazam (shazamio: API interna, no oficial; puede dejar
de funcionar sin aviso, y entonces el resto del vinilo sigue igual). Con el
resultado:

  - escribe /estado/vinilo-tema.json (canción, artista, álbum, año, portada),
    que leen el panel y vinilo-video (guía de Jellyfin);
  - pone "Artista - Canción" como título del mount MP3 en Icecast, que es lo
    que enseñan VLC y las apps de radio.

Cuándo pregunta: al pasar de silencio a música (cambio de canción o de cara)
y, mientras sigue sonando, cada INTERVALO segundos. Sin emisión no hace nada
y vacía el tema. Solo se conecta al MP3 los segundos del trozo, así que no
mantiene viva la emisión (el capturador cuenta los oyentes para irse a
reposo).
"""
import asyncio
import json
import logging
import os
import re
import time
import urllib.parse
import urllib.request
from base64 import b64encode

from shazamio import Shazam

ICECAST = os.environ.get("VINILO_ICECAST", "icecast:8000")
MOUNT = os.environ.get("VINILO_MOUNT", "/vinilo.mp3")
PASSWORD = os.environ["ICECAST_SOURCE_PASSWORD"]
ESTADO = os.environ.get("VINILO_ESTADO_JSON", "/estado/vinilo.json")
TEMA = os.environ.get("VINILO_TEMA_JSON", "/estado/vinilo-tema.json")
INTERVALO = int(os.environ.get("VINILO_RECONOCER_SEG", "90"))
CLIP = int(os.environ.get("VINILO_CLIP_SEG", "12"))
SONDEO = 3
# Tras un fallo de red o de Shazam (p. ej. 429), no insistir enseguida.
ESPERA_ERROR = 300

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


def capturar_clip():
    """CLIP segundos del MP3 en directo (bytes MP3 tal cual)."""
    datos = bytearray()
    with urllib.request.urlopen(f"http://{ICECAST}{MOUNT}", timeout=10) as r:
        fin = time.monotonic() + CLIP
        while time.monotonic() < fin:
            trozo = r.read(16384)
            if not trozo:
                break
            datos += trozo
    return bytes(datos)


# Coletillas de reedición digital: "Love Over Gold (Remastered)", "Brothers In
# Arms (40th Anniversary)", "(Deluxe Edition)"... En el plato suena el disco,
# no la reedición que tenga Shazam.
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
    actual = {}            # último tema publicado
    estado_previo = ""
    proxima = 0.0          # cuándo toca preguntar
    fallos_seguidos = 0
    escribir_tema({})
    log(f"Reconocedor en marcha: {MOUNT}, cada {INTERVALO} s mientras suene.")

    while True:
        est = leer_estado()
        emitiendo = est.get("emision") == "Activa"
        sonando = emitiendo and est.get("estado") == "Sonando"

        if not emitiendo:
            if actual:
                log("Sin emisión: borro el tema.")
                actual = {}
                escribir_tema({})
            estado_previo = est.get("estado", "")
            await asyncio.sleep(SONDEO)
            continue

        ahora = time.monotonic()
        # De silencio a música: canción o cara nueva. Preguntar ya (con unos
        # segundos de margen para no pillar el arranque del surco).
        if sonando and estado_previo != "Sonando":
            proxima = min(proxima, ahora + 5)
        estado_previo = est.get("estado", "")

        if sonando and ahora >= proxima:
            try:
                clip = await asyncio.to_thread(capturar_clip)
                tema = interpretar(await shazam.recognize(clip))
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
                if (tema["artista"], tema["cancion"]) != (actual.get("artista"), actual.get("cancion")):
                    tema["actualizado"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                    actual = tema
                    escribir_tema(tema)
                    poner_titulo_icecast(f"{tema['artista']} - {tema['cancion']}")
                    log(f"Suena: {tema['artista']} - {tema['cancion']} ({tema['album']}, {tema['ano']})")

        await asyncio.sleep(SONDEO)


if __name__ == "__main__":
    asyncio.run(main())
