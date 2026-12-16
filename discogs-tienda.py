#!/usr/bin/env python3
"""Busca artistas en el inventario de una tienda de Discogs (solo vinilo).

La API de Discogs no busca dentro del inventario de otro vendedor y la web
responde 403 (Cloudflare) a curl; Byparr (contenedor del stack, API de
FlareSolverr) abre la web con un navegador de verdad. Ver vinilo/discogs.md.

Uso:
  python3 -I vinilo/discogs-tienda.py [--lp] [--json salida.json] <tienda> "<artista>" ["<artista>" ...]

  --lp    descarta los singles de 7"
  Saca una línea por anuncio cuyo artista contiene lo buscado (la web busca en
  todo el texto y devuelve también créditos y notas):
  artista buscado | precio € | disco/funda | título (formato) | URL del anuncio
"""
import html, json, re, subprocess, sys, time, unicodedata, urllib.parse, urllib.request

args = sys.argv[1:]
solo_lp = "--lp" in args
salida = None
if "--json" in args:
    i = args.index("--json"); salida = args[i + 1]; del args[i:i + 2]
args = [a for a in args if a != "--lp"]
if len(args) < 2:
    sys.exit(__doc__)
tienda, artistas = args[0], args[1:]

ip = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                     "byparr"], capture_output=True, text=True, check=True).stdout.strip()

def pagina(url):
    req = urllib.request.Request(f"http://{ip}:8191/v1", method="POST",
        data=json.dumps({"cmd": "request.get", "url": url, "maxTimeout": 90000}).encode(),
        headers={"Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=150))
    if r.get("status") != "ok" or r["solution"]["status"] != 200:
        raise RuntimeError(f"{url}: {r.get('message')} {r.get('solution', {}).get('status')}")
    return r["solution"]["response"]

norm = lambda s: unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
corto = lambda s: re.sub(r"\s*\(.*", "", s)
res = []
for a in artistas:
    url = (f"https://www.discogs.com/es/seller/{tienda}/profile?"
           + urllib.parse.urlencode({"q": a, "format": "Vinyl", "limit": 250}))
    filas = pagina(url).split('class="item_description"')[1:]
    if len(filas) >= 250:
        print(f"# {a}: 250 resultados, la búsqueda está cortada", file=sys.stderr)
    for f in filas:
        m = re.search(r'href="(/es/sell/item/\d+)" class="item_description_title"[^>]*>([^<]*)<', f)
        if not m:
            continue
        titulo = html.unescape(m.group(2))
        if not re.search(r"\b" + re.escape(norm(a)) + r"\b", norm(titulo.split(" - ")[0])):
            continue
        if solo_lp and '(7"' in titulo:
            continue
        estado = re.search(r'class="item_condition">.*?<span>\s*([^<]+?)\s*<', f, re.S)
        funda = re.search(r'item_sleeve_condition">([^<]*)<', f)
        precio = re.search(r'class="price"[^>]*data-pricevalue="([\d.]+)"', f)
        x = {"busqueda": a, "tienda": tienda, "titulo": titulo, "url": "https://www.discogs.com" + m.group(1),
             "estado": estado.group(1) if estado else "", "funda": funda.group(1) if funda else "",
             "precio": float(precio.group(1)) if precio else None}
        res.append(x)
        print(f'{a} | {x["precio"]} € | {corto(x["estado"])}/{corto(x["funda"])} | {titulo} | {x["url"]}')
    time.sleep(2)
if salida:
    json.dump(res, open(salida, "w"), ensure_ascii=False, indent=1)
