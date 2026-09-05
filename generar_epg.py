#!/usr/bin/env python3
"""Genera la guía (XMLTV) del canal de Live TV del tocadiscos.

Jellyfin abre "Televisión en directo" por la pestaña Guía, y un canal sin EPG
no aparece ahí: parece que no hay ningún canal. Como el tocadiscos emite lo
que haya puesto Hugo, no hay programación real que descargar; se rellena con
un bloque diario continuo para que el canal se vea y se pueda sintonizar.

Cubre AÑOS años por delante para no depender de ninguna tarea programada (la
cadena nocturna tiene un único arranque y no merece un eslabón por esto).
Cuando se acabe, volver a lanzarlo:

    python3 vinilo/generar_epg.py > /opt/dockerapps/jellyfin/config/vinilo-epg.xml
"""
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

CANAL = "vinilo"          # debe coincidir con el tvg-id de vinilo.m3u
NOMBRE = "Vinilo (tocadiscos)"
TITULO = "Vinilo en directo"
DESC = "Lo que esté sonando ahora mismo en el tocadiscos de casa."
ANOS = 3

fmt = "%Y%m%d%H%M%S +0000"
inicio = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

print('<?xml version="1.0" encoding="UTF-8"?>')
print('<tv generator-info-name="microserver/vinilo">')
print(f'  <channel id="{CANAL}">')
print(f"    <display-name>{escape(NOMBRE)}</display-name>")
print("  </channel>")
for dia in range(365 * ANOS):
    desde = inicio + timedelta(days=dia)
    hasta = desde + timedelta(days=1)
    print(f'  <programme start="{desde.strftime(fmt)}" stop="{hasta.strftime(fmt)}" channel="{CANAL}">')
    print(f"    <title lang=\"es\">{escape(TITULO)}</title>")
    print(f"    <desc lang=\"es\">{escape(DESC)}</desc>")
    print('    <category lang="es">Música</category>')
    print("  </programme>")
print("</tv>")
