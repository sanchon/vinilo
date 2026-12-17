# vinilo-grabar por canciones — diseño

Revisión del grabador de vinilos (issue #7) tras la primera escucha real (The Köln Concert, 2026-11-29). Sustituye la unidad «cara» por la unidad «canción».

## Intención

Que escuchar un vinilo deje en Jellyfin un **álbum con una pista por canción**, bien reconocida y bien cortada, como un CD ripeado. Hugo, 2026-11-29: «el resultado final de un vinilo debe ser generar un álbum en Jellyfin con las canciones correctamente reconocidas y separadas».

Por qué el diseño actual (un FLAC por cara) no basta:

- Depende de las anticipaciones del reconocedor. Las acertadas no quedan escritas como confirmadas en `vinilo-tema.json`, y una cara normal salía incompleta (con el Köln salió «Cara III» en vez de «Caras C y D»).
- El resultado depende de la velocidad a la que se da la vuelta al disco (en menos de 45 s, dos caras en un fichero).
- Una pista por cara no es como se escucha un álbum en Jellyfin.

## Objetivos

1. Una pista por canción: `NN Título.flac`, con las etiquetas de MusicBrainz y la portada.
2. Se basa solo en lo que **Shazam ha reconocido de verdad**. Las anticipaciones no cuentan para nada.
3. **Ninguna consulta nueva a Shazam** (Hugo: «no quiero saturar shazam»). Se aprovecha lo que ya consulta el reconocedor.
4. Da igual si se da la vuelta rápido o despacio.
5. El álbum se va llenando con lo escuchado. Si se escucha una cara, aparecen sus canciones, y otro día se añaden las de la otra (Hugo: «que se vean las canciones escuchadas»).

## No objetivos

- IA generativa (pi) para cortar. Hugo eligió el algoritmo propio (enfoque A). La nota de confianza de cada corte deja abierta la puerta a añadir pi más adelante, solo para los cortes dudosos (enfoque C).
- Cambiar cómo reconoce, anticipa o deduce el disco el reconocedor. Su cambio es solo añadir un registro.
- Cortar en canciones los discos que MusicBrainz no conoce o que no tienen edición en vinilo con lista de pistas: se guardan enteros (ver §5).

## Antiobjetivos (fallar aunque funcione)

- Una pista a medias en el álbum (aguja levantada a mitad, pausa).
- Una canción con el título de otra.
- La misma canción dos veces en el álbum.
- Afectar al directo: el grabador sigue siendo un oyente más de Icecast.

## Restricciones

Siguen las de la issue #7 y del plan `2026-11-28-vinilo-grabar.md`: oyente de `/vinilo.flac` (audio original, 48 kHz/16 bit), desconexión al cerrar para que el capturador vuelva al reposo, MusicBrainz con User-Agent propio, ≥1,5 s entre peticiones, reintentos y caché, uid 1000 sin socket de Docker, todo lo que lee Hugo en castellano y despliegues con su ok.

Nuevas:

- El reconocedor solo **añade** un registro. Se despliega con el plato parado: al reiniciarse olvida la sesión del disco.
- El grabador no puede leer `docker logs` (no tiene socket de Docker): la información le llega por fichero.

## Enfoques considerados

| | Qué es | A favor | En contra |
|---|---|---|---|
| **A (elegido)** | Algoritmo propio: anclas de Shazam + duraciones de MusicBrainz + silencios | Determinista, se prueba con tests, inmediato, gratis | Casos raros (pista oculta, edición con otra duración) mal cortados |
| B | pi decide los cortes | Se adapta a casos raros | No determinista, difícil de probar, lento, cuesta por disco, falla en detalles, dependencia de un proveedor |
| C | A, y pi solo para los cortes de poca confianza | Lo mejor de los dos | Dos sistemas que mantener |

Hugo eligió **A** el 2026-11-29.

Para el origen de los reconocimientos también se descartó que el grabador pasara su propia grabación por Shazam (unas 25 consultas por cara), porque Hugo no quiere saturar Shazam.

## Diseño

### 1. Registro de reconocimientos (`vinilo-reconocer`)

Fichero nuevo `/estado/vinilo-reconocidas.jsonl` (en el host, `/opt/dockerapps/homepage-status/`). Lleva una línea JSON por cada respuesta de Shazam que reconoce una canción, sea cual sea el camino del código: canción nueva, confirmación de una anticipada, anticipación fallida o la misma canción otra vez.

```json
{"captura": "2026-11-29T10:32:17+0100", "offset": 98.4, "cancion": "Köln, January 24, 1975, Part II c",
 "artista": "Keith Jarrett", "musicbrainz": "516d4629-…", "album": "The Köln Concert", "ano": "1975",
 "portada": "https://…"}
```

- `captura` es la hora de pared en que se empezó a recibir el trozo (el `t0` de `capturar_clip`, pasado a hora de pared).
- `offset` es el segundo de la canción en que empieza el trozo (`offset_de`), o `null`.
- `musicbrainz`, `album`, `ano` y `portada` son el disco que el reconocedor tiene deducido después de procesar esa respuesta (vacíos si no lo sabe).
- Las respuestas sin coincidencia y las anticipaciones **no** se escriben.
- Escritura con append y una línea por llamada. Al arrancar se recorta a lo de los últimos 7 días, para que no crezca sin fin.

Inicio estimado de la canción: `captura − offset`, en hora de pared.

### 2. Tomas (`vinilo-grabar`)

Lo que hoy es una «cara» pasa a ser una **toma**: lo grabado desde que empieza la música hasta el «plato parado» (45 s por debajo de −42 dB) o hasta que se corta el stream. Se conserva el cortador actual (umbrales, 2 s previos y 2 s de cola, desconexión al cerrar, reconexión con un «Sonando» nuevo y desconexión tras 4 min sin música). Una toma puede contener media cara, una cara o varias. Da igual.

Mientras graba, el cortador apunta los **silencios** de la toma: tramos de ventanas por debajo de −42 dB, con inicio y fin en segundos desde el principio de la toma. Se guardan junto a la toma.

La toma se escribe en FLAC en `/srv/vinilos/.tomas/<epoch>.flac`, con un `.json` al lado (hora de inicio, silencios, motivo de cierre). Se **conserva 7 días** para poder volver a cortarla si cambia el algoritmo, y después se borra (Hugo, 2026-11-29: «con una semana es suficiente»). Jellyfin no la ve, porque la carpeta empieza por punto.

### 3. Qué disco es (al cerrar la toma)

1. Se leen las líneas del registro con `captura` entre el inicio de la toma (menos 5 s) y su fin.
2. El disco es el `musicbrainz` de la **última** línea que lo tenga (de cada tramo, ver el punto 4) (el último que publicó el reconocedor; Hugo, 2026-11-29: «es suficiente»).
3. Las canciones oídas son las líneas del registro, en orden y sin repeticiones seguidas. Varias líneas de la misma canción dan varias anclas.
4. **Cambio de disco dentro de una toma** (se cambia de disco sin 45 s de silencio): las líneas se agrupan en tramos seguidos con el mismo `musicbrainz`, y cada tramo se trata como un disco aparte, con su parte de la toma. Una línea suelta de otro disco en medio de un tramo (falso positivo de Shazam) no parte el tramo. *Decisión del diseño, no de Hugo.*
5. Se eligen la edición y las caras con `caras.identificar` (ya existe, con caras consecutivas, falsos positivos, orden y romanos → letras) sobre las ediciones de ese disco. Si el álbum ya existe en `/srv/vinilos` con una edición (`release_id` en su estado) que contiene las canciones oídas, se usa esa: así la numeración no cambia de una escucha a otra.

### 4. Dónde se corta (algoritmo A)

Entrada: la lista de pistas de las caras tocadas (con duraciones de MusicBrainz), las anclas (inicio estimado de cada canción reconocida, pasado a segundos de la toma) y los silencios.

1. **Desfase entre streams.** El reconocedor escucha el MP3 y el grabador el FLAC, y cada conexión a Icecast llega con su retardo. Se estima un desfase constante para toda la toma: la mediana de (fin del silencio más cercano − ancla) en las anclas con un silencio a ±5 s. Si no hay ninguna, el desfase es 0: sin silencios tampoco hay corte que ajustar (§4.3).
2. **Inicio previsto de cada pista.** Con ancla, la mediana de sus anclas corregidas. Sin ancla, se propaga desde la pista con ancla más cercana sumando o restando duraciones de MusicBrainz.
3. **Solo se corta en silencio** (Hugo, 2026-11-29: «prefiero que un disco sin pausas no separe las canciones»). Cada frontera entre pistas busca un silencio a ±8 s de su inicio previsto. Si lo hay, se corta en el centro del silencio (confianza **alta** a ±3 s y **media** a ±8 s). Si no lo hay, **no se corta**: las pistas a ambos lados van en el mismo fichero. Un silencio de vuelta de disco (largo) entre la última pista de una cara y la primera de la siguiente se trata igual.
4. **Bordes de la toma.** El inicio de la primera pista no puede ser anterior al de la toma, ni el final de la última posterior al cierre.

### 5. Qué pistas se guardan

- La unidad que se guarda es un **grupo**: una pista sola, o varias seguidas sin silencio entre ellas (§4.3). Su duración de referencia es la suma de las de MusicBrainz.
- Un grupo se guarda si su duración cortada está dentro de ±max(5 s, 3 %) de la de referencia. Si es más corta, es una canción a medias (aguja levantada, pausa, toma empezada a mitad) y se descarta. Si es más larga, se guarda con confianza baja y se dice en el log.
- Una pista sin ancla **entre dos con ancla** cuya duración cuadra se guarda con su título de MusicBrainz (Hugo, 2026-11-29). Antes de la primera ancla o después de la última, solo si su frontera exterior es un borde limpio: un silencio largo o el principio de la toma con la primera pista de una cara.
- Si la canción ya está en el álbum, se queda la primera grabación buena, salvo que el disco esté marcado para volver a grabar (bandera actual del panel): entonces se sustituye. La bandera se quita cuando todas las canciones del disco que había se han vuelto a grabar, o a las 24 h.
- **Disco no reconocido** (sin disco, o sin edición en vinilo con lista de pistas): la toma entera se guarda tal cual, sin cortar, en `Vinilo desconocido/Vinilo desconocido (AAAA-MM-DD HH_MM)/Vinilo desconocido (AAAA-MM-DD HH_MM).flac`, una carpeta por toma y sin deduplicar (Hugo, 2026-11-29: «se guarda como "Vinilo desconocido" y no hace falta cortarlo ni nada»). Una toma cortada a media canción también se guarda: no hay forma de saber dónde acaba nada.

### 6. Ficheros y etiquetas

`/srv/vinilos/<Artista>/<Álbum (año)>/NN Título.flac` + `cover.jpg`, con `NN` el número de pista en el álbum entero (1…n sobre todas las caras) de la primera pista del grupo. Si la edición tiene varios discos: `D-NN Título.flac`, como en `cd-bandeja`.

Título de cada fichero:

- Una pista: su título («03 Sentinel»).
- Una cara entera sin pausas: «Cara A» («01 Cara A», como *Tubular Bells II*). Varias caras enteras seguidas sin silencio: «Caras A y B».
- Un trozo de cara encadenado: los títulos unidos con « / » («You Never Give Me Your Money / Sun King / … / The End» en la cara B de *Abbey Road*). En el nombre del fichero se recorta a 120 caracteres (como en `nombres.py`); la etiqueta `TITLE` va entera.

En un grupo de varias pistas, `COMMENT` lleva la lista con posiciones y duraciones (como hoy), y `MUSICBRAINZ_TRACKID` la de la primera.

Etiquetas: `TITLE`, `ARTIST` (crédito de la pista), `ALBUM`, `ALBUMARTIST`, `DATE`, `TRACKNUMBER`, `TRACKTOTAL`, `DISCNUMBER`, `DISCTOTAL`, `MUSICBRAINZ_TRACKID` (grabación), `MUSICBRAINZ_RELEASETRACKID`, `MUSICBRAINZ_ALBUMID`, `MUSICBRAINZ_RELEASEGROUPID`, `MUSICBRAINZ_ARTISTID`, `MUSICBRAINZ_ALBUMARTISTID` y la portada incrustada. En `COMMENT`, la posición en el vinilo («A3»).

Estado del álbum en `.vinilo-grabar.json`: `{"rgid", "release_id", "pistas": {"A3": {"fichero", "grabada", "duracion", "confianza", "toma"}}}`. Las pistas de un grupo comparten fichero. Una pista ya grabada en un grupo cuenta como grabada: si en otra escucha sale suelta (con silencio), no se vuelve a guardar salvo con «volver a grabar».

### 7. Panel y log

- Panel: «● Grabando: probablemente Artista — Álbum» durante la toma. Al cerrar, «Última escucha: 5 canciones guardadas de Álbum (21:05)», o «nada guardado» con el motivo. El botón «Volver a grabar este disco» sigue igual.
- Log, una línea por pista: «A3 Find a Way to My Heart: 6:10, corte de confianza alta → guardada» / «→ a medias (4:02 de 6:10), la descarto» / «→ ya grabada». Y una por toma con el resumen.

### 7b. Aviso de dar la vuelta

Hugo, 2026-11-29: «quiero que cuando acabe una cara de un disco se me avise al móvil y a las teles», «solo para darle la vuelta». Los 45 s del plato parado no importan para esto.

- **Cuándo.** Mientras la toma sigue abierta, con 10 s seguidos de silencio (por debajo de −42 dB). Se avisa si ese silencio empieza a 20 s o menos del fin previsto de la cara. El fin previsto es el inicio de la última canción reconocida (ancla del registro) más lo que le queda a la cara según MusicBrainz, contando esa canción y las siguientes de la cara. Así vale aunque Shazam no reconociera la última canción. Una sola vez por cara.
- **Sin aviso** si el silencio cae a media cara (aguja levantada, pausa, hueco largo entre canciones). Con un **disco no reconocido**, sin fin de cara que calcular, el aviso llega a los 45 s, al cerrar la toma: «El disco se ha parado».
- **Texto.** «Se ha acabado la cara A de …But Seriously: dale la vuelta». Si era la última cara de la edición, «Se ha acabado …But Seriously (cara D)», sin «dale la vuelta».
- **Cómo llega.** El grabador hace un POST a un webhook de Home Assistant (solo LAN, identificador en `secrets.yaml` de HA y en `.env`, nunca en git) con `{"titulo", "mensaje"}`. Un package nuevo, `vinilo_avisos.yaml`, manda el push al iPhone (`notify.mobile_app_movil`) y lanza `script.aviso_teles` con `script.turn_on` (solo teles encendidas, como los electrodomésticos), con `aparato: vinilo` (imagen nueva `image.aviso_vinilo`, generada con `www/avisos/generar.py`) y `tipo: fin`.
- Si el webhook falla, se dice en el log y la grabación sigue.

### 8. Lo ya grabado

`The Köln Concert (1975)/Caras C y D.flac` se rehace con un script de un solo uso: se vuelve a cortar con el algoritmo usando sus silencios (se recalculan del FLAC) y las duraciones de MusicBrainz. No hay registro de reconocidas de esa mañana, así que las anclas se ponen a mano desde los logs de `vinilo-reconocer`. Se queda `03 Part II b.flac` y `04 Part II c.flac`, y se borra el fichero por caras.

### 9. Tests

- Registro: una línea por respuesta reconocida en cada camino (nueva, confirmada, fallida, la misma otra vez). Ninguna para anticipaciones ni respuestas vacías.
- Algoritmo de cortes, con tomas sintéticas: huecos normales; desfase constante de +2 s; cara sin silencios (un solo fichero «Cara A»); trozo encadenado en medio de una cara (fichero con los títulos unidos); directo de una pieza por cara (Köln); vuelta rápida y lenta (mismo resultado); aguja levantada a mitad (la última se descarta); pista no reconocida entre dos reconocidas (se guarda); toma que empieza a mitad de una canción (se descarta).
- Grabador entero, con el `Guion` de los tests actuales más un registro simulado.
- Mutaciones: quitar la corrección del desfase, el ajuste a silencio o la regla de «a medias», y comprobar que fallan sus tests.

## Decisiones de Hugo (2026-11-29)

- Algoritmo propio (A), sin pi.
- Nada de consultas nuevas a Shazam: se usa lo que reconoce el reconocedor, con un registro nuevo.
- Las anticipaciones no cuentan.
- El álbum muestra las canciones escuchadas y se va llenando.
- Disco no reconocido: «Vinilo desconocido», entero, sin cortar.
- Tomas conservadas una semana.
- Aviso al iPhone y a las teles encendidas al acabar cada cara, solo para darle la vuelta (§7b).
- Solo se corta en silencio: lo encadenado va junto, como «Cara A» si es la cara entera o con los títulos unidos si es un trozo.

## Lo que queda al constructor

Umbrales exactos (±3/±8 s, ±5 s/3 %), formato interno de los silencios, dónde exactamente se escribe la línea del registro en `reconocer.py` (siempre después de procesar la respuesta), cómo se pasa de `t0` monotónico a hora de pared y cómo se parte el código entre módulos (`cortes.py` nuevo, `biblioteca.py` por pistas).
