"""Ficha de «lo que suena» para el canal de vídeo (1280x720 PNG).

La pinta vinilo-reconocer al cambiar de canción y la emite vinilo-video como
imagen fija (ffmpeg la vuelve a leer en cada fotograma, así que basta con
reemplazar el fichero). Portada a la izquierda sobre un fondo hecho con la
propia portada desenfocada y oscurecida; canción, artista y disco a la
derecha, con la pista y sus créditos (MusicBrainz) debajo. Sin tema, el
plato con «♪ Sonando». Con letra sincronizada
(letra.py), cabecera pequeña arriba y la letra debajo, con la línea que
suena resaltada; se repinta en cada línea.
"""
import io
import re
import time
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


def _fondo(tema):
    """(lienzo, portada) sin texto. La portada (bajarla, desenfocar el fondo)
    es lo caro: con letra se repinta en cada línea, así que se guarda la
    última."""
    clave = tema.get("portada", "")
    # Una descarga fallida no se queda en la caché para siempre: todo un
    # disco comparte portada y se quedó sin ella por un corte de red
    # (2026-11-13). Se reintenta, como mucho una vez por minuto (con letra se
    # repinta en cada línea).
    reintentar = (clave and _cache_fondo.get("portada") is None
                  and time.monotonic() >= _cache_fondo.get("reintento", 0))
    if _cache_fondo.get("clave") != clave or reintentar:
        portada = None
        if clave:
            try:
                portada = _bajar(clave)
            except Exception:
                portada = None
        if portada:
            fondo = _rellenar(portada, ANCHO, ALTO).filter(ImageFilter.GaussianBlur(40))
            lienzo = ImageEnhance.Brightness(fondo).enhance(0.35)
        else:
            lienzo = Image.new("RGB", (ANCHO, ALTO), (18, 18, 24))
        _cache_fondo.clear()
        _cache_fondo.update(clave=clave, lienzo=lienzo, portada=portada, lados={},
                            reintento=time.monotonic() + 60)
    return _cache_fondo["lienzo"].copy(), _cache_fondo["portada"]


_cache_fondo = {}


def _con_sombra(lienzo, portada, lado, x, y):
    lados = _cache_fondo.setdefault("lados", {})
    if lado not in lados:
        sombra = Image.new("RGBA", (lado + 60, lado + 60), (0, 0, 0, 0))
        ImageDraw.Draw(sombra).rectangle((30, 30, lado + 30, lado + 30), fill=(0, 0, 0, 170))
        lados[lado] = (sombra.filter(ImageFilter.GaussianBlur(14)),
                       portada.resize((lado, lado), Image.LANCZOS))
    sombra, mini = lados[lado]
    lienzo.paste(sombra, (x - 30 + 8, y - 30 + 12), sombra)
    lienzo.paste(mini, (x, y))


def _texto_disco(tema):
    disco = tema.get("album", "")
    if tema.get("ano"):
        disco = f"{disco} · {tema['ano']}" if disco else tema["ano"]
    pista = (tema.get("creditos") or {}).get("pista", "")
    if re.fullmatch(r"[A-Z]\d+", pista):
        pista = f"cara {pista[0]}, pista {pista[1:]}"
    elif pista.isdigit():
        pista = f"pista {pista}"
    else:
        pista = ""
    if disco and pista:
        disco = f"{disco} · {pista}"
    return disco


def _texto_creditos(tema):
    """Créditos de la pista (MusicBrainz, ver creditos() en reconocer.py),
    una cadena por papel: «Música y letra: …», «Producción: …»."""
    c = tema.get("creditos") or {}
    n = lambda k: ", ".join(c.get(k) or [])
    res = []
    if n("musica") and n("musica") == n("letra"):
        res.append(f"Música y letra: {n('musica')}")
    else:
        res += [f"{t}: {n(k)}" for t, k in (("Música", "musica"), ("Letra", "letra")) if n(k)]
    res += [f"{t}: {n(k)}" for t, k in (("Arreglos", "arreglos"), ("Producción", "produccion"),
                                         ("Músicos", "musicos")) if n(k)]
    return res


def _guardar(lienzo, destino):
    tmp = destino + ".tmp.png"
    lienzo.save(tmp, "PNG")
    os.replace(tmp, destino)


def pintar(tema, destino, letra=None, idx=None, sincronizada=True):
    """Escribe la ficha en `destino` (con reemplazo atómico). tema=None o sin
    canción -> imagen por defecto. Si la portada no baja, ficha sin ella.
    Con `letra` (lista de (segundo, línea)) e `idx` (línea actual; -1 antes
    de la primera), el diseño con letra; sin sincronizar, `idx` es la
    primera línea de la página y no se resalta ninguna."""
    if tema and tema.get("cancion") and letra:
        return _guardar(_con_letra(tema, letra, idx, sincronizada), destino)
    if not tema or not tema.get("cancion"):
        lienzo = _rellenar(Image.open(POR_DEFECTO).convert("RGB"), ANCHO, ALTO)
    else:
        lienzo, portada = _fondo(tema)
        d = ImageDraw.Draw(lienzo)
        y0 = (ALTO - LADO) // 2
        x_texto = MARGEN
        if portada:
            _con_sombra(lienzo, portada, LADO, MARGEN, y0)
            x_texto = MARGEN + LADO + 60
        ancho_texto = ANCHO - x_texto - MARGEN

        bloques = [
            (_fuente(True, 50), tema.get("cancion", ""), (255, 255, 255), 3),
            (_fuente(False, 36), tema.get("artista", ""), (225, 225, 232), 2),
        ]
        disco = _texto_disco(tema)
        if disco:
            bloques.append((_fuente(False, 30), disco, (170, 170, 182), 2))
        # Créditos: hasta 5 renglones en total, cada papel en el suyo.
        quedan = 5
        for credito in _texto_creditos(tema):
            if quedan <= 0:
                break
            bloques.append((_fuente(False, 23), credito, (150, 150, 165), min(2, quedan), "pegado"))
            quedan -= len(_partir(d, credito, _fuente(False, 23), ancho_texto, 2))

        lineas = []
        for fuente, texto, color, maximo, *pegado in bloques:
            if pegado and len(lineas) > 1 and lineas[-1] is None and lineas[-2][0].size == fuente.size:
                lineas.pop()             # créditos seguidos, sin separación
            for l in _partir(d, texto, fuente, ancho_texto, maximo):
                lineas.append((fuente, l, color))
            lineas.append(None)          # separación entre bloques
        lineas = lineas[:-1]
        alto_linea = lambda f: f.size + (8 if f.size < 25 else 14)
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

    _guardar(lienzo, destino)


# --- Con letra: cabecera pequeña y un párrafo de letra debajo -------------
# Un párrafo y no una sola línea: si la sincronía se va unos segundos, la
# línea buena sigue a la vista (Hugo). La actual, resaltada; ANTES líneas
# ya cantadas encima y las siguientes hasta llenar la pantalla.
MINI = 170                     # portada en la cabecera
X_LETRA = 90
Y_LETRA = 270                  # dónde empieza el párrafo
ANTES = 2


def _con_letra(tema, letra, idx, sincronizada=True):
    lienzo, portada = _fondo(tema)
    d = ImageDraw.Draw(lienzo)
    y0 = 50
    x_texto = MARGEN
    if portada:
        _con_sombra(lienzo, portada, MINI, MARGEN, y0)
        x_texto = MARGEN + MINI + 45
    ancho = ANCHO - x_texto - MARGEN
    cab = [(_fuente(True, 38), tema.get("cancion", ""), (255, 255, 255)),
           (_fuente(False, 28), tema.get("artista", ""), (225, 225, 232)),
           (_fuente(False, 24), _texto_disco(tema), (170, 170, 182)),
           # Los créditos, en un renglón (cortado con «…» si no caben).
           (_fuente(False, 19), " · ".join(_texto_creditos(tema)), (145, 145, 160))]
    cab = [(f, _partir(d, t, f, ancho, 1)[0], c) for f, t, c in cab if t]
    total = sum(f.size + 10 for f, _, _ in cab)
    y = y0 + (MINI - total) // 2
    for f, t, c in cab:
        d.text((x_texto, y), t, font=f, fill=c)
        y += f.size + 10

    ancho = ANCHO - 2 * X_LETRA
    f_actual, f_otra = _fuente(True, 32), _fuente(False, 29)
    salto = 41                 # alto de renglón
    y, fin = Y_LETRA, ALTO - 30
    if not sincronizada:
        # Página de letra sin marcas de tiempo: todas iguales, sin resaltar.
        d.text((X_LETRA, ALTO - 38), "letra sin sincronizar", font=_fuente(False, 18), fill=(120, 120, 130))
        y, fin = Y_LETRA, ALTO - 50
        for texto in (t for _, t in letra[max(idx, 0):]):
            for renglon in _partir(d, texto, f_otra, ancho, 2):
                if y + salto > fin:
                    return lienzo
                d.text((X_LETRA, y), renglon, font=f_otra, fill=(215, 215, 222))
                y += salto
        return lienzo
    # Empezar ANTES líneas con texto por encima de la actual.
    desde, vistas = max(idx, 0), 0
    while desde > 0 and vistas < ANTES:
        desde -= 1
        vistas += bool(letra[desde][1])
    for i in range(desde, len(letra)):
        texto = letra[i][1]
        if not texto:          # pausa instrumental: «♪» solo si es la actual
            if i != idx:
                continue
            texto = "♪"
        if i == idx:
            fuente, color = f_actual, (255, 255, 255)
        elif i < idx:
            fuente, color = f_otra, (125, 125, 135)
        else:
            fuente, color = f_otra, (170, 170, 180)
        for renglon in _partir(d, texto, fuente, ancho, 2):
            if y + salto > fin:
                return lienzo
            d.text((X_LETRA, y), renglon, font=fuente, fill=color)
            y += salto
    return lienzo
