# vinilo-grabar — grabar cada cara del vinilo

Cada cara de vinilo que suena en el plato queda grabada en FLAC, sin tocar nada, como una pista por cara de la biblioteca **«Vinilos»** de Jellyfin. Se conserva la primera grabación completa de cada cara. Diseño: issue [#7](https://github.com/sanchon/microserver/issues/7). Plan: [`docs/superpowers/plans/2026-11-28-vinilo-grabar.md`](../../docs/superpowers/plans/2026-11-28-vinilo-grabar.md).

## Piezas

| Pieza | Qué hace |
|---|---|
| `grabar/grabador.py` | Bucle del servicio: se conecta a `http://icecast:8000/vinilo.flac` cuando el capturador emite (`vinilo.json`), pasa el PCM al cortador, codifica la cara a FLAC con ffmpeg y, al cerrarla, decide si se guarda |
| `grabar/cortador.py` | Corta las caras por nivel, en ventanas de 0,5 s (las medidas de `capturar.sh`) |
| `grabar/caras.py` + `grabar/musicbrainz.py` | Qué cara es y si está completa, con las ediciones en vinilo del *release group* y los títulos que Shazam confirmó |
| `grabar/biblioteca.py` | Carpeta, nombre, etiquetas, portada y estado de cada álbum |
| `grabar/jellyfin.py` | Refresco de la biblioteca tras cada cara guardada (copia del de `cd-bandeja`) |
| Monit `vinilo_grabar_latido` | Avisa si el grabador deja de latir (`/opt/dockerapps/vinilo-grabar/latido`, cada 30 s desde un hilo propio). El latido **se para a propósito** si una cara falla por algo que no es la red (disco lleno, permisos), para que el fallo llegue por correo |

Si el contenedor se cae, el directo sigue igual: solo es un oyente de Icecast.

## Dónde queda cada cosa

- `/srv/vinilos/<Artista>/<Álbum (año)>/Cara A.flac` + `cover.jpg` (Jellyfin: `/media/vinilos`). Los discos sin reconocer van en `Vinilo desconocido/Vinilo desconocido (AAAA-MM-DD HH_MM)/Cara 1.flac`, una carpeta por sesión, sin deduplicar.
- `.vinilo-grabar.json` en cada álbum: qué caras hay, cuándo se grabaron y cuánto duran.
- `/srv/vinilos/.trabajo/`: la cara que se está grabando. Jellyfin no lo ve (empieza por punto). Se vacía al arrancar.
- `/opt/dockerapps/vinilo-grabar/estado/estado.json`: lo que se graba ahora, el último disco y la última cara (lo enseña el panel).

## Comportamiento

- **Una cara empieza** con la primera ventana por encima de −38 dB y lleva los 2 s anteriores. **Se cierra solo** con 45 s seguidos por debajo de −42 dB («Plato parado») o si se corta el stream. No hay corte por silencio corto: si se da la vuelta en menos de 45 s, las dos caras van en una grabación («Caras A y B»), y vale (Hugo, 2026-11-28). Al final quedan 2 s de cola.
- **Qué cara es:** con el disco que dice `vinilo-tema.json` (`musicbrainz`, el último de la cara, para que valga una corrección a medias), se buscan sus ediciones en vinilo y la que contiene las canciones confirmadas por Shazam (`shazam` no vacío: las anticipadas no cuentan) con caras consecutivas. Gana la que más contiene; luego, la que las tiene en el orden en que sonaron; luego, la primera de MusicBrainz. Un falso positivo de Shazam a media cara se ignora si quedan al menos 2 que sí están. Los títulos se comparan con la normalización de `reconocer.py` (coletillas, apóstrofos, tildes). Las caras numeradas en romanos («III», como en la edición original de ECM de *The Köln Concert*) se llaman con letras («Cara C», pista 3).
- **Completa:** la primera canción oída es la primera de la cara y la última, la última. Sin posiciones (disco desconocido, sin edición en vinilo o MusicBrainz caído), es completa si dura al menos 10 min.
- **Pausa o corte del stream:** a media canción (o en un hueco de menos de 5 s), la cara se descarta. Si llega con 5 s o más de silencio tras la última canción (se acabó la cara y se pausó antes de los 45 s), se juzga como cerrada: se guarda si las posiciones dicen que está completa («cara cerrada (pausa tras el final)» en el log). Sin posiciones, un corte nunca se da por completo.
- **Solo cuenta lo publicado durante la cara:** el tema que queda de la cara anterior no es una oída de la siguiente.
- **Se guarda** la primera grabación completa de cada cara. Una incompleta nunca se guarda; una ya grabada se descarta («ya grabada» en el log).
- **Volver a grabar:** el panel deja el *release group* del último disco en `/opt/dockerapps/vinilo/control/regrabar`. Con esa bandera (menos de 24 h), las caras completas de ese disco sustituyen a las que había; una incompleta conserva la vieja. La bandera se quita sola cuando todas las caras guardadas del disco se han vuelto a grabar, o a las 24 h.
- **Se desconecta al cerrar la cara**, para que el capturador vuelva al reposo (cuenta oyentes), y no vuelve hasta ver un «En silencio» y después «Sonando» (la aguja levantada y bajada otra vez: en el surco final, `capturar.sh` dice «Sonando» porque su umbral es −50 dB). También se suelta tras 4 min conectado sin cara (canal abierto sin disco).
- **Sesión:** mientras la emisión no se pare. Numera las caras sin letra («Cara 1», «Cara 2») y agrupa las de un disco desconocido en una carpeta.

## Operación

```bash
docker logs -f vinilo-grabar         # «grabando: …», «cara cerrada (silencio): Cara A, completa, 22:41 → guardada»
cat /opt/dockerapps/vinilo-grabar/estado/estado.json
# Tests (sin red):
docker build -q --target test -t vinilo-grabar-test -f vinilo/grabar/Dockerfile vinilo && docker run --rm vinilo-grabar-test
# Reconstruir (WUD no la vigila: imagen local):
docker compose build vinilo-grabar && docker compose up -d vinilo-grabar
```

Biblioteca «Vinilos» en Jellyfin (fuera del repo; si se vuelve a crear): tipo `music`, `/media/vinilos`, opciones copiadas de «CD en la bandeja», y después «Escanear todas las bibliotecas» **cuando ya haya al menos una cara grabada**: creada vacía, Jellyfin marcó `/media/vinilos` como «inaccessible or empty» y no hizo caso del refresco de la biblioteca (ni del del grabador) hasta otro escaneo completo con el primer FLAC dentro (2026-11-29). Ni `hugo` ni `otro-usuario` tienen «todas las bibliotecas»: hay que activársela a cada uno (2026-11-29).

uid 1000, sin socket de Docker. Clave de Jellyfin en `.env`, `VINILO_GRABAR_JELLYFIN_KEY` (fila `vinilo-grabar` de ApiKeys). MusicBrainz: User-Agent propio, ≥1,5 s entre peticiones, reintentos ante 503 (3, 6 y 9 s), caché por *release group*.
