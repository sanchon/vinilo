"""Aviso a Jellyfin de que hay una cara nueva (copia de ``avisar`` de
cd_bandeja/jellyfin.py del repo cd-bandeja; va en otra imagen).

Se pide un refresco recursivo de la biblioteca que contiene la ruta: con el
aviso ``/Library/Media/Updated`` no bastaba (la carpeta del álbum quedaba como
«Folder»). ``MetadataRefreshMode=Default`` relee además las etiquetas.
"""

from __future__ import annotations

import json
import urllib.request


def _peticion(url: str, clave: str, metodo: str = "GET") -> urllib.request.Request:
    return urllib.request.Request(
        url, method=metodo, data=b"" if metodo == "POST" else None,
        headers={"Authorization": f'MediaBrowser Token="{clave}"'})


def avisar(url: str, clave: str, ruta_jellyfin: str, abrir=urllib.request.urlopen) -> bool:
    """Refresca la biblioteca que contiene *ruta_jellyfin* (ruta vista por Jellyfin).

    Un fallo no detiene el ripeo: se devuelve ``False`` y el llamante lo
    registra (Jellyfin lo verá igualmente en su próximo escaneo).
    """
    base = url.rstrip("/")
    try:
        with abrir(_peticion(f"{base}/Library/VirtualFolders", clave), timeout=15) as r:
            bibliotecas = json.loads(r.read().decode("utf-8") or "[]")
        ids = [b["ItemId"] for b in bibliotecas
               if any(ruta_jellyfin == l.rstrip("/") or ruta_jellyfin.startswith(l.rstrip("/") + "/")
                      for l in b.get("Locations", []))]
        if not ids:
            return False
        with abrir(_peticion(f"{base}/Items/{ids[0]}/Refresh?Recursive=true"
                                f"&MetadataRefreshMode=Default&ImageRefreshMode=Default", clave, "POST"),
                   timeout=15):
            return True
    except (OSError, ValueError, KeyError):
        return False
