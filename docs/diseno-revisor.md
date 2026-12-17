# vinilo-revisor: un agente revisa cada toma antes de guardarla — diseño

Revisión del grabador de vinilos (issue #7) tras la tercera escucha real (*The Immaculate Collection*, 2026-12-08). Sustituye la parte de «el algoritmo decide» del diseño [`2026-11-29-vinilo-grabar-canciones-design.md`](2026-11-29-vinilo-grabar-canciones-design.md). El resto de ese diseño (tomas, registro del reconocedor, ficheros, etiquetas, aviso de dar la vuelta) sigue igual salvo donde se dice aquí.

## Intención

Lo que se busca sigue siendo lo mismo: que escuchar un vinilo deje en Jellyfin un álbum con **una pista por canción, bien reconocida y bien cortada, sin que Hugo tenga que tocar nada**.

Por qué no basta con el algoritmo. Cada disco real ha destapado un caso nuevo que se ha parcheado después:

| Disco | Qué falló |
|---|---|
| *…But Seriously* (29-nov) | Shazam dio el inicio de B1 44 s tarde: A5 y B1 en un fichero |
| *The Köln Concert* (29-nov) | Un trozo empezó en la vuelta (offset −1): Part I y II a juntas. Los chasquidos partían el silencio de la vuelta. Se recortó a mano |
| *The Immaculate Collection* (8-dic) | La cara A se atribuyó a otros dos discos de Madonna y se perdió. Shazam estuvo 13 min sin reconocer (`RateLimited`) y un corte cayó en la vuelta: un «Into the Groove» de 11:42 con tres canciones, **guardado con confianza media**. MusicBrainz trae las duraciones del CD (Borderline 5:22, en el vinilo 3:57) y descartó canciones bien grabadas |

Los fallos vienen de cuatro sitios: qué disco es (el álbum que cree Shazam), dónde empieza cada canción (los offsets de Shazam y sus huecos), los silencios (chasquidos, canciones encadenadas, entradas y finales suaves) y las duraciones de referencia (MusicBrainz). Ninguna regla fija los cubre todos, y el algoritmo no sabe cuándo se equivoca. El 8-dic lo arregló a mano Claude en la terminal mirando la toma, la colección de Discogs y los logs. Eso es lo que hará el agente, solo, después de cada toma.

## Objetivos

1. Después de cada toma, un agente (pi) **revisa siempre** la propuesta del algoritmo con la toma delante y decide los cortes, los títulos y qué se guarda.
2. **Decide solo y deja anotado** el porqué de cada decisión (Hugo, 2026-12-08). Nunca pregunta a Hugo.
3. El disco se identifica dando prioridad a **la colección de Discogs de Hugo**: entre sus discos, gana el que contiene las canciones oídas. La edición y las duraciones de referencia salen de ahí cuando las tiene (11 de sus 15 vinilos), y de MusicBrainz si no.
4. Si el agente falla, tarda demasiado o devuelve algo sin sentido, se guarda lo del algoritmo, como hoy, y se anota.

## No objetivos

- Preguntar a Hugo o esperar a que confirme algo.
- Cambiar el reconocedor (`vinilo-reconocer`) o el directo.
- Cortar fuera de un silencio. Sigue vigente «solo se corta en silencio» (Hugo, 2026-11-29). El agente puede encontrar silencios más finos que el cortador, por ejemplo con otro umbral, pero no corta en plena música.
- Rehacer lo ya grabado (los tres discos están bien a día de hoy).

## Antiobjetivos (fallar aunque funcione)

Los del diseño anterior: una pista a medias en el álbum, una canción con el título de otra, la misma canción dos veces y afectar al directo. Y además:

- Que el agente escriba en la biblioteca o toque algo fuera de su encargo: solo **propone**, y el grabador valida y guarda.
- Que una toma se quede sin guardar porque el agente no responde.
- Que el grabador deje de leer el stream mientras espera al agente.
- Tumbar al reconocedor del directo por consultar a Shazam desde el revisor (comparten IP; el 8-dic ya hubo un `RateLimited`).
- Un secreto en el encargo, en el prompt o en las notas.

## Restricciones

- Las del diseño anterior siguen: oyente de Icecast, uid 1000 sin socket de Docker en el contenedor, MusicBrainz espaciado ≥1,5 s, tomas 7 días, despliegues con el ok de Hugo.
- El agente es **pi** (Hugo, 2026-12-08), que ya funciona en srv3 (`~/.npm-global/bin/pi`, credenciales en `~/.pi/agent/`; se actualiza en el eslabón `cli_tools_update`). El revisor usa el modelo `deepseek/deepseek-v4-pro:max`: proveedor `deepseek` de pi (la API de DeepSeek, no DeepInfra) y razonamiento `max` fijado por el revisor, la configuración de la prueba real (§8). Se paga por uso al proveedor, no gasta del plan de Claude.
- pi **no es fiable en los detalles**: en los análisis de incidentes se ha inventado una IP y una causa (memoria `pi-incidente-deepseek`). Por eso la validación del grabador (§5) no se fía de nada que el grabador pueda comprobar por su cuenta, y la prueba real (§8) es la que dice si pi sirve.
- Discogs: token en `.env` (`DISCOGS_TOKEN`), 60 peticiones/min, colección privada `usuario-discogs` (ver `docs/vinilo/discogs.md` del repo microserver). De sus 15 vinilos, 4 no traen duraciones (*Money for Nothing*, Notting Hillbillies, *Autobiografía*, el Chopin de Horowitz).
- Nada de cron: el revisor es un servicio que espera encargos, como la pasarela, no una tarea programada.

## Enfoques considerados

| | Qué es | A favor | En contra |
|---|---|---|---|
| **A (elegido)** | Servicio de usuario `vinilo-revisor` en srv3 (systemd, como la pasarela) que recoge encargos del grabador y lanza el agente (`pi -p`) con herramientas limitadas | Reutiliza el agente, sus credenciales y su actualización nocturna, como la pasarela | Una pieza fuera de Docker |
| B | El agente dentro del contenedor `vinilo-grabar` | Todo en una pieza | Node y el agente en la imagen, credenciales copiadas a otro sitio, la imagen es local y WUD no la vigila: el CLI se queda viejo |
| — | El agente lo hace todo, sin algoritmo | Más simple | Sin propuesta de partida ni respaldo si falla |
| — | El agente solo para los casos dudosos | Menos gasto | El 8-dic el algoritmo guardó un corte malo convencido de que estaba bien |

Hugo eligió **A** el 2026-12-08, con el grabador esperando al revisor antes de guardar, y **pi** como agente (propuse Claude por la fiabilidad en los detalles; Hugo prefiere pi). El 2026-11-29 había descartado que una IA decidiera los cortes (no determinista, difícil de probar). Tras el 8-dic propuso él mismo el agente revisor.

## Diseño

### 1. Flujo

1. Al cerrar la toma, el grabador calcula **su propuesta** con el algoritmo actual (`_procesar` sin guardar: disco, edición, grupos, cortes, confianzas y descartes) y escribe un **encargo** en `/srv/vinilos/.revision/<toma>/encargo.json`.
2. El grabador **no se bloquea**: sigue leyendo el stream y puede empezar otra toma. La espera va en segundo plano, como MusicBrainz hoy.
3. `vinilo-revisor` ve el encargo, lanza el agente (pi) y escribe `decision.json` en la misma carpeta, más `revision.md` con el razonamiento completo.
4. El grabador lee la decisión, la **valida** (§5) y guarda. Si no llega en **15 min**, o no es válida, guarda su propia propuesta y lo anota como «sin revisar» con el motivo.

### 2. El encargo

`encargo.json`, sin secretos:

- La toma: ruta del FLAC (solo lectura para el revisor), hora de inicio, duración, silencios, motivo de cierre.
- El registro del reconocedor de esa toma (las líneas de `vinilo-reconocidas.jsonl`, con `_t` en segundos de la toma).
- La propuesta del algoritmo: disco, edición (`release_id`), grupos con posiciones, inicio, fin, confianza, y motivo de cada descarte.
- El estado del álbum si ya existe (`.vinilo-grabar.json`): qué canciones hay ya y de qué edición, para no cambiar la numeración, y si está la bandera «volver a grabar».

### 3. El agente

`pi -p --no-builtin-tools --no-extensions --no-mcp -e <extensión del revisor>`, con un prompt fijo, versionado en el repo, que explica el trabajo, las reglas («solo se corta en silencio», antiobjetivos, qué hacer ante la duda) y el formato de salida. Las herramientas son **solo** las que registra la extensión del revisor (en `vinilo/revisor/`): leer los ficheros de su encargo y las de la tabla. Sin bash, sin escribir ficheros, sin red directa y sin acceso a `.env`. La extensión llama a un programa propio (`vinilo-herramientas`), que también se puede usar a mano y en los tests.

Lo que hace `vinilo-herramientas`:

| Orden | Qué da |
|---|---|
| `niveles <desde> <hasta> [ventana]` | Nivel medio por ventanas en un tramo de la toma (ffmpeg), para ver entradas y finales suaves o pausas cortas |
| `silencios <umbral_dB> [desde hasta]` | Silencios con otro umbral |
| `coleccion` | Los discos de la colección de Discogs de Hugo (artista, título, id), cacheada |
| `discogs <release_id>` | Lista de pistas de una edición de Discogs (posición, título, duración si la hay) |
| `musicbrainz <rgid>` | Ediciones en vinilo de un *release group* (la caché del grabador) |
| `shazam <segundo>` | Reconoce 12 s de la toma a partir de ese segundo. El agente pregunta lo que necesite (Hugo, 2026-12-08: «si necesita preguntar, que pregunte»), con dos frenos de seguridad para no tumbar al reconocedor del directo, que comparte IP: ≥10 s entre consultas, y si Shazam responde `RateLimited`, la herramienta lo dice y no consulta más en esa revisión |

Los tokens de Discogs los pone `vinilo-herramientas`, no el agente.

### 4. Qué decide el agente (`decision.json`)

**Qué fuente manda para cada cosa** (decisión del diseño):

- **Carpeta, numeración, títulos y etiquetas: MusicBrainz**, como hoy (`release_id`, `NN`/`D-NN`, IDs de MusicBrainz). Discogs solo sirve para saber qué disco es y para las duraciones de referencia. Sus pistas se emparejan con las de MusicBrainz por título (`clave`), nunca por posición.
- **Si el álbum ya existe**, su edición no cambia (regla actual de no renumerar). El agente puede usar otras duraciones de referencia, pero las posiciones son las de la edición guardada.
- **Disco en la colección de Discogs sin edición en vinilo en MusicBrainz**: se guarda con la lista de pistas de Discogs (posiciones, títulos y artista de Discogs, sin IDs de MusicBrainz), en vez de ir entero a «Vinilo desconocido». Etiqueta `DISCOGS_RELEASE_ID`.
- **Varios discos en una toma** (cambio de disco sin 45 s de silencio): la decisión es una lista de discos, cada uno con su tramo de la toma y sus grupos, como los segmentos de hoy.

Por cada disco:

- El disco: el `rgid` de MusicBrainz (o el id de Discogs en el caso de arriba) y la edición de Discogs si la ha usado como referencia.
- La lista de **grupos** a guardar, cada uno con: posiciones («A3» o varias), inicio y fin en segundos de la toma, confianza y una **nota** corta en castellano («duración de Discogs 3:57; MusicBrainz trae la del CD»).
- Los **descartes**, con su nota («aguja levantada a 1:20: Shazam no la oyó después de ahí»).
- Un resumen de una o dos líneas para el panel y el log.

Ante la duda decide solo, con este orden de preferencia: mejor dos canciones en un fichero con los dos títulos que un corte en plena música; mejor guardar una canción que parece completa que tirarla; nunca un título que no esté justificado por lo oído o por el orden de la edición.

### 5. Validación en el grabador

El grabador solo guarda la decisión si:

- Todos los grupos están dentro de la toma, no se solapan y van en orden.
- Las posiciones existen en la edición que manda (§4: la guardada, si el álbum ya existe) y no se repiten.
- Cada corte cae en un silencio de la toma o a menos de 1 s de un tramo por debajo de −42 dB medido con ventana fina (lo comprueba el grabador midiendo, sin fiarse del agente).
- Ningún grupo dura menos de 30 s.

Si falla algo, se guarda la propuesta del algoritmo y la nota dice por qué se rechazó la decisión. El resto de reglas de guardado siguen igual («ya grabada», «volver a grabar», «Vinilo desconocido» si ni el agente sabe qué disco es).

### 6. Lo anotado

- `.vinilo-grabar.json` del álbum: cada pista gana `nota` y `revision` (`pi`, `algoritmo` o `algoritmo: revisor caído`).
- `/srv/vinilos/.revision/<toma>/` se conserva lo mismo que la toma (7 días): encargo, decisión y `revision.md`.
- Log del grabador: la línea de cada pista lleva al final la nota («A3 Borderline: 3:54 → guardada (Discogs: 3:57)»), y la de la toma, el resumen.
- Panel: «Última escucha: 17 canciones de The Immaculate Collection (revisado)», o «(sin revisar: …)».

### 7. Servicio y vigilancia

- `vinilo-revisor.service`, de usuario (hugo tiene linger), en `vinilo/revisor/`; pi usa sus credenciales de `~/.pi/agent/`. Una revisión a la vez; los encargos se atienden en orden.
- Latido como el del grabador (`/opt/dockerapps/vinilo-grabar/revisor-latido`) y check de Monit. Una revisión caída no para nada: el grabador guarda lo suyo.
- Si las credenciales de pi fallan o el proveedor no responde, el revisor falla, el grabador guarda lo suyo y lo anota.
- **Fallo sistemático** (instalar ≠ funcionar, `CLAUDE.md`): el latido solo dice que el servicio vive. Un segundo check de Monit avisa por correo si **las 2 últimas tomas** con disco reconocido se guardaron «sin revisar». Lo lee del estado del grabador (`estado.json`, que gana `revisadas_seguidas_fallidas`).
- Encargos pendientes al reiniciarse el grabador o el revisor: se retoman. Si una toma ya lleva más de 15 min, el grabador guarda lo suyo.

### 8. Pruebas

- **Tomas reales como banco de pruebas.** Copiada ya (2026-12-08, con el ok de Hugo) la de *The Immaculate Collection* a `/srv/vinilos/.pruebas/2026-12-08-immaculate-collection/`: el FLAC, su `.json` (silencios), `reconocidas.jsonl` (sus 36 líneas del registro) y `esperado.json` (los 17 cortes buenos, en segundos de la toma). A partir de ahora, cada disco nuevo que salga bien revisado se puede añadir con un comando.
- Revisor con un agente simulado (decisiones fijas): validación (cortes fuera de silencio, solapes, posiciones inexistentes → algoritmo), espera de 15 min → algoritmo, revisor caído → algoritmo, el stream no se bloquea.
- `vinilo-herramientas`: cada orden con la toma de prueba; tope de Shazam.
- Una prueba **real, manual**, con pi sobre la toma de Madonna, contra `esperado.json`. No es determinista: se aceptan diferencias de menos de 1 s en los cortes. Para que la prueba mida al agente y no al algoritmo, se repite **con la propuesta del algoritmo de antes del arreglo** (commit `c2964fd^`: 11 pistas, el «Into the Groove» de 11:42). El agente tiene que llegar igualmente a las 17.
- Mutaciones como siempre: quitar cada regla de validación y comprobar que su test falla.

## Decisiones de Hugo (2026-12-08)

- Seguir guardando por canciones (descartada la idea de un fichero por sesión).
- Un agente revisa lo grabado y decide cómo queda.
- Decide solo y lo deja anotado: no pregunta.
- Enfoque A (servicio en srv3 como la pasarela), y el grabador espera al revisor antes de guardar.
- La colección de Discogs tiene prioridad para saber qué disco es.
- El agente es pi, no Claude.
- El agente puede consultar a Shazam lo que necesite.
- La toma de Madonna se guarda como prueba permanente (~540 MB).

## Decisiones del diseño (de Claude, a revisar por Hugo)

- Revisión siempre, no solo con dudas.
- Espera máxima de 15 min.
- Frenos de Shazam: ≥10 s entre consultas y parar en esa revisión tras un `RateLimited`.
- Si pi no llega a las 17 de Madonna, se prueba otro modelo del mismo proveedor antes de dar el enfoque por malo.
- Validación con cortes solo en silencio medido por el grabador, y grupos de al menos 30 s.

## Lo que queda al constructor

El modelo concreto de pi (de partida, el que tiene por defecto), el texto del prompt, el formato exacto de `encargo.json` y `decision.json`, cómo se lanza Shazam desde `vinilo-herramientas` (por ejemplo, con la imagen `vinilo-reconocer-local`), cómo se escribe la extensión de pi, cómo ve el grabador la decisión (sondeo de la carpeta) y cómo se reparte el código entre `grabador.py` y los módulos nuevos.
