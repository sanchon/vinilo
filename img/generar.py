"""Genera las imágenes del canal y del panel (logo, sonando, parado, logo sin pops).

Dibujadas aquí con Pillow, sin material de terceros. Se ejecuta en la imagen de
vinilo-reconocer, que trae Pillow y DejaVu (desde la raíz del repo):

    docker run --rm -u 1000:1000 -v "$PWD/img:/img" --entrypoint python \
        vinilo-reconocer-local /img/generar.py /img
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

NEGRITA = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONDO_ARRIBA, FONDO_ABAJO = (28, 28, 34), (10, 10, 12)
ETIQUETA = (200, 148, 44)      # el ocre de tocadiscos.png
VERDE_LIMPIO = (33, 165, 133)  # la franja «SIN POPS» de siempre


def fondo(w: int, h: int) -> Image.Image:
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / max(h - 1, 1)
        d.line([(0, y), (w, y)], fill=tuple(round(a + (b - a) * t)
                                            for a, b in zip(FONDO_ARRIBA, FONDO_ABAJO)))
    return im


def disco(im: Image.Image, cx: int, cy: int, r: int, etiqueta=ETIQUETA) -> None:
    """Un vinilo visto desde arriba: surcos, brillo suave, etiqueta y agujero."""
    capa = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(capa)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(8, 8, 10, 255),
              outline=(52, 52, 60, 255), width=max(2, r // 120))
    for i in range(1, 12):
        rr = r - i * r // 13
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(30, 30, 36, 255), width=1)
    brillo = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(brillo).pieslice([cx - r, cy - r, cx + r, cy + r], 200, 250,
                                    fill=(255, 255, 255, 28))
    capa.alpha_composite(brillo.filter(ImageFilter.GaussianBlur(r // 12)))
    re = int(r * 0.28)
    d = ImageDraw.Draw(capa)
    d.ellipse([cx - re, cy - re, cx + re, cy + re], fill=etiqueta + (255,))
    ra = max(3, r // 32)
    d.ellipse([cx - ra, cy - ra, cx + ra, cy + ra], fill=(8, 8, 10, 255))
    base = im.convert("RGBA")
    base.alpha_composite(capa)
    im.paste(base.convert("RGB"))


def texto(im, xy, cadena, tam, color=(245, 245, 245), caja=None):
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(NEGRITA, tam)
    if caja:
        x0, y0, x1, y1 = d.textbbox(xy, cadena, font=f)
        d.rectangle([x0 - 22, y0 - 18, x1 + 22, y1 + 18], fill=caja)
    d.text(xy, cadena, font=f, fill=color)


def logo(limpio: bool) -> Image.Image:
    im = fondo(512, 512)
    disco(im, 256, 230 if limpio else 256, 200 if limpio else 220)
    if limpio:
        d = ImageDraw.Draw(im)
        d.rectangle([0, 384, 512, 512], fill=VERDE_LIMPIO)
        f = ImageFont.truetype(NEGRITA, 68)
        w = d.textlength("SIN POPS", font=f)
        d.text(((512 - w) / 2, 410), "SIN POPS", font=f, fill=(255, 255, 255))
    return im


def guia(parado: bool) -> Image.Image:
    im = fondo(960, 540)
    disco(im, 640, 250, 230, etiqueta=(150, 150, 150) if parado else ETIQUETA)
    if parado:
        im = im.convert("L").convert("RGB")
        texto(im, (50, 425), "Plato parado", 56, color=(225, 225, 225))
    else:
        texto(im, (52, 422), "♪ Sonando", 56, caja=(0, 0, 0))
    return im


def main(destino: str) -> None:
    out = Path(destino)
    logo(False).save(out / "logo.png", optimize=True)
    logo(True).save(out / "logo-limpio.png", optimize=True)
    guia(False).save(out / "sonando.png", optimize=True)
    guia(True).save(out / "parado.png", optimize=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).parent))
