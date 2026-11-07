"""Ficha de «lo que suena» para el canal de vídeo (1280x720 PNG).

La pinta vinilo-reconocer al cambiar de canción y la emite vinilo-video como
imagen fija (ffmpeg la vuelve a leer en cada fotograma, así que basta con
reemplazar el fichero). Portada a la izquierda sobre un fondo hecho con la
propia portada desenfocada y oscurecida; canción, artista y disco a la
derecha. Sin tema, el plato con «♪ Sonando».
"""
import io
import os
import urllib.request

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ANCHO, ALTO = 1280, 720
LADO = 520                     # portada
MARGEN = 90
FUENTES = "/usr/share/fonts/truetype/dejavu"
POR_DEFECTO = "/app/sonando.png"
UA = "vinilo-srv3/1.0 (homelab; reconocimiento de discos)"


def _fuente(negrita, tam):
    nombre = "DejaVuSans-Bold.ttf" if negrita else "DejaVuSans.ttf"
    return ImageFont.truetype(os.path.join(FUENTES, nombre), tam)


def _bajar(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:   # CAA redirige: se sigue
        return Image.open(io.BytesIO(r.read())).convert("RGB")


def _partir(dibujo, texto, fuente, ancho, max_lineas):
    """Corta en líneas que quepan en `ancho`; la última, con «…» si sobra."""
    palabras, lineas, actual = texto.split(), [], ""
    for p in palabras:
        prueba = f"{actual} {p}".strip()
        if dibujo.textlength(prueba, font=fuente) <= ancho:
            actual = prueba
        else:
            if actual:
                lineas.append(actual)
            actual = p
    if actual:
        lineas.append(actual)
    if len(lineas) > max_lineas:
        lineas = lineas[:max_lineas]
        lineas[-1] += "…"
    # Una palabra sola más larga que el ancho: recortarla.
    return [_recortar(dibujo, l, fuente, ancho) for l in lineas]


def _recortar(dibujo, linea, fuente, ancho):
    if dibujo.textlength(linea, font=fuente) <= ancho:
        return linea
    while linea and dibujo.textlength(linea + "…", font=fuente) > ancho:
        linea = linea[:-1]
    return linea + "…"


def _rellenar(img, ancho, alto):
    """Escala y recorta al centro para cubrir ancho x alto."""
    escala = max(ancho / img.width, alto / img.height)
    img = img.resize((round(img.width * escala), round(img.height * escala)), Image.LANCZOS)
    x, y = (img.width - ancho) // 2, (img.height - alto) // 2
    return img.crop((x, y, x + ancho, y + alto))


def pintar(tema, destino):
    """Escribe la ficha en `destino` (con reemplazo atómico). tema=None o sin
    canción -> imagen por defecto. Si la portada no baja, ficha sin ella."""
    if not tema or not tema.get("cancion"):
        lienzo = _rellenar(Image.open(POR_DEFECTO).convert("RGB"), ANCHO, ALTO)
    else:
        portada = None
        if tema.get("portada"):
            try:
                portada = _bajar(tema["portada"])
            except Exception:
                portada = None
        if portada:
            fondo = _rellenar(portada, ANCHO, ALTO).filter(ImageFilter.GaussianBlur(40))
            lienzo = ImageEnhance.Brightness(fondo).enhance(0.35)
        else:
            lienzo = Image.new("RGB", (ANCHO, ALTO), (18, 18, 24))
        d = ImageDraw.Draw(lienzo)
        y0 = (ALTO - LADO) // 2
        x_texto = MARGEN
        if portada:
            # Sombra suave y portada.
            sombra = Image.new("RGBA", (LADO + 60, LADO + 60), (0, 0, 0, 0))
            ImageDraw.Draw(sombra).rectangle((30, 30, LADO + 30, LADO + 30), fill=(0, 0, 0, 170))
            sombra = sombra.filter(ImageFilter.GaussianBlur(14))
            lienzo.paste(sombra, (MARGEN - 30 + 8, y0 - 30 + 12), sombra)
            lienzo.paste(portada.resize((LADO, LADO), Image.LANCZOS), (MARGEN, y0))
            x_texto = MARGEN + LADO + 60
        ancho_texto = ANCHO - x_texto - MARGEN

        bloques = [
            (_fuente(True, 50), tema.get("cancion", ""), (255, 255, 255), 3),
            (_fuente(False, 36), tema.get("artista", ""), (225, 225, 232), 2),
        ]
        disco = tema.get("album", "")
        if tema.get("ano"):
            disco = f"{disco} · {tema['ano']}" if disco else tema["ano"]
        if disco:
            bloques.append((_fuente(False, 30), disco, (170, 170, 182), 2))

        lineas = []
        for fuente, texto, color, maximo in bloques:
            for l in _partir(d, texto, fuente, ancho_texto, maximo):
                lineas.append((fuente, l, color))
            lineas.append(None)          # separación entre bloques
        lineas = lineas[:-1]
        alto_linea = lambda f: f.size + 14
        total = sum(alto_linea(x[0]) if x else 18 for x in lineas)
        y = (ALTO - total) // 2
        for x in lineas:
            if x is None:
                y += 18
                continue
            fuente, texto, color = x
            d.text((x_texto, y), texto, font=fuente, fill=color)
            y += alto_linea(fuente)
        d.text((x_texto, ALTO - MARGEN + 20), "♪ Vinilo · en directo", font=_fuente(False, 22), fill=(150, 150, 160))

    tmp = destino + ".tmp.png"
    lienzo.save(tmp, "PNG")
    os.replace(tmp, destino)
