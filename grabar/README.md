# vinilo-grabar — grabar los vinilos que suenan

Cada escucha de vinilo deja en Jellyfin, en la biblioteca **«Vinilos»**, un álbum con **una pista por canción**, como un CD ripeado. Se basa solo en lo que Shazam reconoció de verdad (las anticipaciones del reconocedor no cuentan), y da igual si se da la vuelta al disco rápido o despacio. Diseño: [`docs/superpowers/specs/2026-11-29-vinilo-grabar-canciones-design.md`](../../docs/superpowers/specs/2026-11-29-vinilo-grabar-canciones-design.md) (issue [#7](https://github.com/sanchon/microserver/issues/7)). Plan: [`docs/superpowers/plans/2026-11-29-vinilo-grabar-canciones.md`](../../docs/superpowers/plans/2026-11-29-vinilo-grabar-canciones.md).

## Piezas

| Pieza | Qué hace |
|---|---|
| `grabar/grabador.py` | Bucle del servicio: se conecta a `http://icecast:8000/vinilo.flac` cuando el capturador emite (`vinilo.json`), graba **tomas** en FLAC y, al cerrar cada una, la corta y guarda sus canciones |
| `grabar/cortador.py` | Corta las tomas por nivel, en ventanas de 0,5 s (las medidas de `capturar.sh`), y apunta sus silencios |
| `grabar/caras.py` + `grabar/musicbrainz.py` | Qué edición en vinilo y qué caras han sonado, con las ediciones del disco y las canciones reconocidas |
| `grabar/cortes.py` | Dónde empieza y acaba cada canción: anclas de Shazam, duraciones de MusicBrainz y silencios |
| `grabar/biblioteca.py` | Nombres, etiquetas, portada y estado de cada álbum |
| `grabar/revision.py` | El encargo para el revisor y la validación estricta de su decisión: solo cortes en silencio, orden por cara, una edición por disco, duraciones creíbles, alguna canción oída en el tramo de cada disco |
| `grabar/discogs.py` + `grabar/herramientas.py` | La colección de Discogs de Hugo y sus ediciones (caché en `/opt/dockerapps/vinilo-grabar/cache`), y las herramientas de solo lectura que usa pi (`python -m grabar.herramientas`: niveles, silencios, colección, Discogs, MusicBrainz, Shazam) |
| `../revisor/` | **Revisor** (servicio de usuario `vinilo-revisor` en srv3): revisa cada toma con pi y decide los cortes. Detalle: [`../revisor/README.md`](../revisor/README.md) |
| `grabar/jellyfin.py` | Refresco de la biblioteca tras cada canción guardada (copia del de `cd-bandeja`) |
| Registro del reconocedor | `/opt/dockerapps/homepage-status/vinilo-reconocidas.jsonl`: una línea por cada canción que Shazam reconoce, con la hora y el segundo de la canción en que cayó el trozo ([`../README.md`](../README.md), «Reconocimiento») |
| Monit `vinilo_grabar_latido` | Avisa si el grabador deja de latir (`/opt/dockerapps/vinilo-grabar/latido`, cada 30 s desde un hilo propio). El latido **se para a propósito** si algo falla que no es la red (disco lleno, permisos, ffmpeg), para que el fallo llegue por correo |

Si el contenedor se cae, el directo sigue igual: solo es un oyente de Icecast.

## Dónde queda cada cosa

- `/srv/vinilos/<Artista>/<Álbum (año)>/NN Título.flac` + `cover.jpg` (Jellyfin: `/media/vinilos`). `NN` es el número de pista en el álbum entero; con varios discos, `D-NN` (`2-03`).
- Los discos no reconocidos van enteros, sin cortar: `Vinilo desconocido/Vinilo desconocido (AAAA-MM-DD HH_MM)/Vinilo desconocido (AAAA-MM-DD HH_MM).flac`, uno por toma.
- `.vinilo-grabar.json` en cada álbum: el disco, la edición (y `discogs_release` si no la hay en vinilo en MusicBrainz) y, por posición («A3»), el fichero, la fecha, la duración, la confianza del corte, la toma, quién decidió (`revision`: «pi» o «algoritmo») y la nota del revisor.
- `/srv/vinilos/.revision/<toma>/`: el encargo para el revisor y su respuesta (`decision.json` y `revision.md` con el razonamiento, o `error.txt`); `guardado` cuando el grabador ya guardó. Se borran a los 7 días.
- `/srv/vinilos/.tomas/`: cada toma entera en FLAC con un `.json` al lado (inicio, duración, silencios y motivo de cierre), para poder volver a cortarla. Se borran a los 7 días.
- `/srv/vinilos/.trabajo/`: trozos a medias. Se vacía al arrancar.
- `/opt/dockerapps/vinilo-grabar/estado/estado.json`: lo que se graba ahora, el último disco y la última toma (lo enseña el panel).

Jellyfin no ve `.tomas`, `.trabajo` ni `.revision`: empiezan por punto.

## Comportamiento

- **Una toma** empieza con la primera ventana por encima de −38 dB (con los 2 s anteriores) y se cierra con 45 s seguidos por debajo de −42 dB («plato parado») o si se corta el stream. Puede ser media cara, una o varias: da igual.
- **Al cerrar** se leen las líneas del registro de esa toma. El disco es el último que dijo el reconocedor. Si cambias de disco sin 45 s de silencio, cada disco se trata por separado; una línea suelta de otro disco en medio (falso positivo de Shazam) no cuenta. Si la aguja vuelve atrás (una canción anterior, o la misma que vuelve a empezar), esa parte se trata aparte y no duplica nada.
- **La edición** se elige con todas las canciones oídas (`caras.identificar`: caras consecutivas, orden, falsos positivos y caras en romanos). Si el álbum ya existe, se usa su edición si encaja, para que la numeración no cambie.
- **Cortes** (`cortes.py`): cada línea del registro da un ancla, el segundo en que empezó esa canción (`captura − offset`). Se corrige el desfase entre lo que oye el reconocedor (MP3) y lo que graba el grabador (FLAC) con los silencios. Las pistas sin ancla se colocan con las duraciones de MusicBrainz.
- **Solo se corta en silencio** (Hugo): una frontera sin silencio a ±8 s no se corta y esas canciones van juntas. Una cara entera encadenada sale como «01 Cara A» (*Tubular Bells II*); un trozo, con los títulos unidos («You Never Give Me Your Money / Sun King / …»). En una vuelta de disco, cada lado se queda con 2 s de surco.
- **A medias**: una canción (o un grupo) más corta que su duración de MusicBrainz menos max(5 s, 3 %) se descarta: aguja levantada, pausa, toma empezada a mitad.
- **Revisión con pi** (desde 2026-12-08, [diseño](../../docs/superpowers/specs/2026-12-08-vinilo-revisor-design.md)): con alguna canción reconocida, el grabador no guarda enseguida su propuesta: deja un encargo en `.revision/` y espera hasta 15 min la decisión del revisor, sin dejar de escuchar. La valida y guarda lo que decidió pi; si no llega, falla o no pasa la validación, guarda su propia propuesta («sin revisar», con el motivo en el log y en el panel). Guarda solo con el stream soltado, así que un guardado largo puede retrasar un poco la reconexión para la cara siguiente. Discos sin edición en vinilo en MusicBrainz: se guardan con la edición de la colección de Discogs; si su ficha no trae pistas con posición (pasa en clásica: solo «Sinfonía nº 40 / Sinfonía nº 35»), con las posiciones y títulos que da pi en `pistas`, y lo oído tiene que compartir un número o una palabra larga con el título de la edición (2026-12-12, Mozart de Zafiro).
- **El álbum se va llenando**: escuchas una cara y salen sus canciones; otro día la otra, y se añaden. Una canción ya grabada no se vuelve a grabar («ya grabada» en el log).
- **Volver a grabar**: el panel deja el disco en `/opt/dockerapps/vinilo/control/regrabar`. Con esa bandera (menos de 24 h), las canciones de ese disco sustituyen a las que había. Se quita sola cuando todas las grabadas se han vuelto a grabar, o a las 24 h.
- **Aviso para darle la vuelta** (`aviso.py`): con la toma abierta y 10 s de silencio, si el silencio empezó a 20 s o menos de donde debería acabar la cara (inicio de la última canción reconocida más lo que le queda según MusicBrainz), POST al webhook de HA (`VINILO_GRABAR_AVISO_URL`), que avisa al iPhone y a las teles encendidas (`apps-config/homeassistant/packages/vinilo_avisos.yaml`). Una vez por cara: «Se ha acabado la cara A de …: dale la vuelta», o «Se ha acabado … (cara D)» si era la última. Con un disco no reconocido, al cerrar la toma: «El disco se ha parado». Si el webhook falla, se dice en el log y la grabación sigue.
- **Se desconecta al cerrar la toma**, para que el capturador vuelva al reposo (cuenta oyentes), y no vuelve hasta ver un «En silencio» y después «Sonando» (en el surco final, `capturar.sh` dice «Sonando» porque su umbral es −50 dB). También se suelta tras 4 min conectado sin toma.

## Operación

```bash
docker logs -f vinilo-grabar    # «A3 Find a Way to My Heart: 6:10, corte alta → guardada», «toma cerrada: 5 guardadas…»
cat /opt/dockerapps/vinilo-grabar/estado/estado.json
tail -3 /opt/dockerapps/homepage-status/vinilo-reconocidas.jsonl
# Tests (sin red):
docker build -q --target test -t vinilo-grabar-test -f vinilo/grabar/Dockerfile vinilo && docker run --rm vinilo-grabar-test
# Reconstruir (WUD no la vigila: imagen local):
docker compose build vinilo-grabar && docker compose up -d vinilo-grabar
```

Biblioteca «Vinilos» en Jellyfin (fuera del repo; si se vuelve a crear): tipo `music`, `/media/vinilos`, opciones copiadas de «CD en la bandeja», y después «Escanear todas las bibliotecas» **cuando ya haya algo grabado**: creada vacía, Jellyfin marcó `/media/vinilos` como «inaccessible or empty» y no hizo caso del refresco de la biblioteca hasta otro escaneo completo con el primer FLAC dentro (2026-11-29). Ni `hugo` ni `otro-usuario` tienen «todas las bibliotecas»: hay que activársela a cada uno (2026-11-29).

uid 1000, sin socket de Docker. Clave de Jellyfin en `.env`, `VINILO_GRABAR_JELLYFIN_KEY` (fila `vinilo-grabar` de ApiKeys). MusicBrainz: User-Agent propio, ≥1,5 s entre peticiones, reintentos ante 503 (3, 6 y 9 s), caché por *release group*.
