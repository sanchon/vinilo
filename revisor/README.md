# vinilo-revisor — pi revisa cada toma antes de guardarla

Cuando `vinilo-grabar` cierra una toma con canciones reconocidas, no guarda enseguida: deja un **encargo** en `.revision/<toma>/encargo.json` de la biblioteca con su propuesta (disco, edición, grupos y cortes). Este servicio lo ve, lanza **pi** (modelo `deepseek/deepseek-v4-pro:max`: proveedor `deepseek` de pi, la API de DeepSeek, con razonamiento `max`) con unas herramientas de solo lectura, y escribe la decisión. El grabador la valida (`vinilo/grabar/grabar/revision.py`) y guarda; si no llega en 15 min o no es válida, guarda su propia propuesta. Diseño: [`docs/diseno-revisor.md`](../docs/diseno-revisor.md). Grabador: [`../grabar/README.md`](../grabar/README.md).

## Piezas

| Pieza | Qué hace |
|---|---|
| `revisor.py` | Bucle del servicio (solo biblioteca estándar, `python3 -I` del host). Cada 5 s busca el encargo pendiente más antiguo y lo revisa; uno a la vez |
| `extension.ts` | Herramientas de pi: `leer_encargo` y una por orden de `python -m grabar.herramientas` (`niveles`, `silencios`, `coleccion`, `discogs`, `musicbrainz`, `shazam`), cada una en un `docker run` de la imagen del grabador. Ninguna escribe |
| `prompt.md` | El trabajo de pi, las reglas que comprueba el grabador, qué hacer ante la duda y el formato de `decision.json` |
| `vinilo-revisor.service` | Unidad systemd de usuario (hugo tiene linger) |

## Cómo revisa

- **Pendiente** = carpeta con `encargo.json` y sin `decision.json`, `error.txt` ni `guardado`. Se atienden por orden de toma (su nombre es la hora en ms). Mientras dura, la carpeta lleva `en-curso` (pid y hora).
- Lanza `pi -p --mode json --no-session --no-builtin-tools --no-extensions --no-mcp --no-context-files --no-skills --no-prompt-templates --no-approve -e extension.ts --model $VINILO_REVISOR_MODELO --append-system-prompt prompt.md <carpeta>`, con `VINILO_REVISOR_ENCARGO=<carpeta>` en el entorno. Sin bash, sin escribir ficheros y sin MCP: solo las herramientas de la extensión. Sin contexto de ningún repo: pi buscaría `CLAUDE.md`/`AGENTS.md` subiendo desde el cwd y cargaría instrucciones ajenas (un «confirmar antes de actuar» contra «decide solo»), además de skills, prompt templates y `.pi/`. Las herramientas se niegan a usar otra carpeta que no sea una subcarpeta directa de `VINILO_REVISOR_RAIZ` con su `encargo.json`.
- **Plazo**: el grabador espera 900 s desde que cierra la toma (`inicio` + `duracion` del encargo). pi dura como mucho **840 s** o, si es menos, lo que quede de esa espera menos 30 s; con menos de 60 s no se lanza (`error.txt` «sin tiempo: el grabador ya no espera esta revisión»). Pasa con dos tomas seguidas cuya primera revisión es larga.
- pi y sus `docker run` van en su propio grupo de procesos: al vencer el plazo se matan juntos, y también si el grabador ya ha guardado la toma (`guardado`). Cada contenedor de herramienta se llama `vinilo-herr-<toma>-<pid>-<n>`: la extensión lo quita (`docker rm -f`) si la llamada se corta, y el revisor quita los que queden de esa toma al matar a pi.
- Al acabar escribe `revision.md` (lo que pensó y dijo pi, cada llamada a herramienta con su resultado, la duración y el coste en dólares) y después `decision.json`: el **último objeto JSON con la clave `discos`** del texto final de pi (vale con texto alrededor o entre ```` ```json ````). Los dos se escriben de golpe (temporal + `os.replace`), así el grabador nunca lee uno a medias.
- Si pi llamó a herramientas de la imagen y **todas** dieron `ERROR:`, «herramientas rotas: …» en `error.txt` aunque pi haya devuelto una decisión (habría decidido a ciegas).
- Sin decisión, `error.txt` con el motivo en una línea: «pi no devolvió una decisión» (con el error del proveedor si lo hubo), «pi salió con código N: …» (últimas líneas de su stderr), «pi no terminó en 14 min» (o «a tiempo», con el plazo recortado) o «no pude lanzar pi: …». El grabador guarda entonces su propuesta y lo anota como «sin revisar».
- **Al arrancar** crea la caché y comprueba las herramientas: que hay `DISCOGS_TOKEN` y que `docker run --rm --network none $VINILO_REVISOR_IMAGEN python -m grabar.herramientas --help` sale con 0 (la `vinilo-grabar-local` de antes del revisor no trae `grabar.herramientas`). Si falla: sin latido (lo nota el monitor), cada encargo que llega sale con `error.txt` «herramientas rotas: …» (el grabador guarda su propuesta sin esperar los 15 min) y lo vuelve a comprobar cada 5 min: tras reconstruir la imagen se recupera solo.
- **Latido** cada 30 s en `VINILO_REVISOR_LATIDO` (época en segundos), desde un hilo; deja de latir si el bucle lleva más de 840 + 120 s sin dar una vuelta o si las herramientas están rotas.

## Secretos

`DISCOGS_TOKEN` lo lee `revisor.py` al arrancar (y en cada comprobación, si faltaba) del fichero `VINILO_REVISOR_ENV`, **solo esa línea**, y lo deja en el entorno de pi; la extensión lo pasa a docker con `-e DISCOGS_TOKEN` (sin el valor en la línea de órdenes). Su valor se borra de `revision.md` y `error.txt`, y de `error.txt` también lo que parezca una clave tras «token», «api_key» o «Bearer». pi usa sus credenciales de `~/.pi/agent/`.

## Variables

| Variable | Por defecto |
|---|---|
| `VINILO_REVISOR_MODELO` | `deepseek/deepseek-v4-pro:max` (también en la unidad; `:max` fija el razonamiento, que si no saldría de `~/.pi/agent/settings.json`, compartido con la pasarela) |
| `VINILO_REVISOR_RAIZ` | `/srv/vinilos/.revision` |
| `VINILO_REVISOR_LATIDO` | `/opt/dockerapps/vinilo-grabar/revisor-latido` |
| `VINILO_REVISOR_IMAGEN` | `vinilo-grabar-local` (la imagen con `grabar.herramientas`) |
| `VINILO_REVISOR_CACHE` | `/opt/dockerapps/vinilo-grabar/cache` (Discogs; la lee también el grabador en `/datos/cache`). La crea el revisor para que no la cree docker como root |
| `VINILO_REVISOR_ENV` | `~/microserver/.env` |

## Probar

Tests (en la imagen de tests del grabador, que trae pytest), con un pi de mentira (`tests/pi_falso.py`), desde la raíz del repo:

```
docker run --rm --user 1000:1000 -e PYTHONDONTWRITEBYTECODE=1 -v "$PWD/revisor:/r" -w /r vinilo-grabar-test python -m pytest -q -p no:cacheprovider tests
```

Prueba de humo de la extensión con un encargo de prueba en `<raíz>/<toma>/encargo.json` (cuesta una llamada a pi, menos de un céntimo):

```
VINILO_REVISOR_RAIZ=<raíz> VINILO_REVISOR_ENCARGO=<raíz>/<toma> VINILO_REVISOR_IMAGEN=vinilo-grabar-test \
  pi -p --no-session --no-builtin-tools --no-extensions --no-mcp -e revisor/extension.ts \
  --model deepseek/deepseek-v4-pro "Llama a la herramienta silencios con umbral -42 y dime cuántos silencios hay"
```

Con la toma de *The Immaculate Collection* (`.pruebas/2026-12-08-immaculate-collection/` de la biblioteca) responde 40.

## Prueba real: *The Immaculate Collection*

`probar-madonna.sh [--antigua]` lanza **pi de verdad** (unos 0,2–0,3 $ y 4–7 min) sobre la toma de prueba de `.pruebas/2026-12-08-immaculate-collection/` de la biblioteca y sale con 0 solo si la decisión **pasa la validación del grabador** (`Grabador._validar`, con los niveles del FLAC) **y** sus cortes cuadran con `esperado.json` (17 pistas, los dos bordes a ≤ 1 s, nada más; `comparar.py`). Arma el encargo en `/tmp/claude-1000/vinilo-madonna.*` con la propuesta de `Grabador._proponer` y una raíz de biblioteca vacía (ningún álbum guardado), o con `--antigua` la de `propuesta-antigua.json`: la del código de `c2964fd^` (11 grupos guardables, la cara A perdida y un «Into the Groove» de 11:42), para medir a pi y no al algoritmo. La mitad «grabador» (`prueba_madonna.py`) corre en `vinilo-grabar-test` con el código del repo; las herramientas, en `VINILO_REVISOR_IMAGEN` (por defecto `vinilo-grabar-test`). `VINILO_REVISOR_MODELO` admite `:medium` para el razonamiento.

Intentos (2026-12-08; modelo `deepseek/deepseek-v4-pro`, razonamiento por defecto de pi, `max` en `~/.pi/agent/settings.json`):

| # | Propuesta | Prompt | Resultado | Coste |
|---|---|---|---|---|
| 1 | antigua | el de la Tarea 6 | validada; 17/17 posiciones bien, pero solo 2 con los bordes a ≤ 1 s: cortaba en el borde del silencio (fin = principio del silencio, inicio = su final), C1 y B4 en otro silencio y D5 10 s dentro del silencio final | 0,31 $ |
| 2 | antigua | + paso 6 «Dónde va el corte dentro del silencio» (la costumbre de `cortes.py`: silencios a ≤ 2 s juntados, a + 2 y b − 2) | **validada, 17/17 a 0,0 s** | 0,18 $ |
| 3 | actual | el del intento 2 | **validada, 17/17 a 0,0 s** (guarda Borderline e Into the Groove, que el algoritmo descartaba por las duraciones del CD) | 0,12 $ |
| 4 | antigua | el del intento 2 (repetición) | **validada, 17/17 a 0,0 s** | 0,10 $ |
| 5 | antigua | el del intento 2; revisor con `deepseek/deepseek-v4-pro:max` y `--no-context-files --no-skills --no-prompt-templates --no-approve` (revisión final) | **validada, 17/17 a 0,0 s** (284 s; Material Girl, Crazy for You e Into the Groove confirmadas con `shazam`) | 0,21 $ |

Configuración que pasa: `deepseek/deepseek-v4-pro` con razonamiento `max` (en los intentos 1–4 venía de `~/.pi/agent/settings.json`; desde el 5, fijado por el revisor con `:max`), sin contexto de ningún repo, `prompt.md` con el paso 6. No hizo falta `:medium` ni otro modelo. pi resolvió en todos los intentos lo difícil (la cara A atribuida a otros discos, B1–B3 sin reconocer, que confirmó con `shazam`, y las duraciones de Discogs frente a las del CD); lo único que hubo que enseñarle fue dónde poner el corte dentro del silencio.

## Instalar

`deploy.sh` (sin sudo; el usuario necesita linger): enlaza `vinilo-revisor.service` en `~/.config/systemd/user/`, lo habilita, lo arranca y espera al primer latido. Antes tiene que existir la imagen `VINILO_REVISOR_IMAGEN` con `grabar.herramientas`; sin ella el revisor arranca pero no late.
