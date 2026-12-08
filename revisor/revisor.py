"""vinilo-revisor: revisa con pi las tomas que cierra el grabador.

Servicio de usuario en srv3 (``vinilo-revisor.service``). Cada 5 s busca en
``/srv/vinilos/.revision/`` un encargo pendiente (``encargo.json`` sin
``decision.json``, ``error.txt`` ni ``guardado``), el más antiguo primero, y
lanza pi con las herramientas de ``extension.ts`` y el prompt de
``prompt.md``. Del texto final de pi saca la decisión y la escribe de golpe
en ``decision.json``, más ``revision.md`` con todo lo que hizo; si no hay
decisión, ``error.txt`` con el motivo en una línea. Una revisión a la vez.

Solo biblioteca estándar: corre con el ``python3 -I`` del host.
"""

from __future__ import annotations

import collections
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

DIR = Path(__file__).resolve().parent
PI_MAX_S = 840.0          # el grabador espera 900 s; pi muere antes
ESPERA_GRABADOR_S = 900.0  # lo que espera el grabador desde que cierra la toma
MARGEN_S = 30.0           # para escribir la decisión antes de que se canse
MINIMO_S = 60.0           # con menos, no merece la pena lanzar pi
SIN_TIEMPO = "sin tiempo: el grabador ya no espera esta revisión"
ESPERA_S = 5.0            # cada cuánto se buscan encargos
LATIDO_S = 30.0
PASO_S = 0.5              # cada cuánto se mira si pi sigue vivo
ATASCO_S = PI_MAX_S + 120  # sin una vuelta del bucle en este tiempo, no hay latido
RESULTADO_MAX = 3000      # caracteres de cada resultado de herramienta en revision.md
MARCAS = ("decision.json", "error.txt", "guardado")
MODELO = "deepseek/deepseek-v4-pro:max"   # razonamiento fijo: el de la prueba real (17/17)
COMPROBAR_S = 300.0       # con las herramientas rotas, cada cuánto se vuelven a mirar
# Las herramientas de extension.ts que corren en la imagen del grabador.
HERRAMIENTAS_IMAGEN = {"niveles", "silencios", "coleccion", "discogs", "musicbrainz", "shazam"}

_ultima_vuelta = time.monotonic()
_salud: dict = {"averia": None, "cuando": 0.0}   # averia: motivo si las herramientas no sirven


def log(texto: str) -> None:
    print(f"{datetime.now().isoformat(timespec='seconds')} {texto}", flush=True)


# --- Secretos ---------------------------------------------------------------

def cargar_token(env: Path) -> str | None:
    """Lee del `.env` solo la línea de ``DISCOGS_TOKEN`` y la pone en el
    entorno (la extensión se la pasa a ``docker run`` con ``-e``)."""
    try:
        lineas = Path(env).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for linea in lineas:
        linea = linea.strip()
        if linea.startswith("export "):
            linea = linea[len("export "):].lstrip()
        if not linea.startswith("DISCOGS_TOKEN="):
            continue
        valor = linea.split("=", 1)[1].strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "'\"":
            valor = valor[1:-1]
        if valor:
            os.environ["DISCOGS_TOKEN"] = valor
            return valor
    return None


_GENERICOS = re.compile(r"(?i)\b(api[_-]?key|token|secret|password|authorization|bearer)"
                        r"(\s*[:=]\s*|\s+)([^\s,;\"')]{8,})")


def sin_secretos(texto: str, genericos: bool = False) -> str:
    """Quita el valor de DISCOGS_TOKEN (y, con *genericos*, lo que parezca una
    clave tras «token», «api_key», «Bearer»…)."""
    token = os.environ.get("DISCOGS_TOKEN", "")
    if len(token) >= 4:
        texto = texto.replace(token, "***")
    if genericos:
        texto = _GENERICOS.sub(lambda m: m.group(1) + m.group(2) + "***", texto)
    return texto


# --- Ficheros ---------------------------------------------------------------

def escribir(carpeta: Path, nombre: str, texto: str) -> None:
    """Escribe `carpeta/nombre` de golpe: temporal en la misma carpeta y
    `os.replace`, así el grabador nunca lee un fichero a medias."""
    fd, tmp = tempfile.mkstemp(dir=carpeta, prefix=f".{nombre}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(texto)
        os.chmod(tmp, 0o644)
        os.replace(tmp, Path(carpeta) / nombre)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _error(carpeta: Path, motivo: str) -> None:
    motivo = " ".join(sin_secretos(motivo, genericos=True).split())
    escribir(carpeta, "error.txt", motivo + "\n")
    log(f"toma {carpeta.name}: sin decisión ({motivo})")


# --- La decisión en el texto de pi -----------------------------------------

def extraer_decision(texto: str) -> dict | None:
    """El último objeto JSON válido del texto con la clave ``discos`` (vale
    entre ```json … ``` o con texto alrededor)."""
    dec = json.JSONDecoder()
    elegido = None
    for i, c in enumerate(texto):
        if c != "{":
            continue
        try:
            obj, _ = dec.raw_decode(texto, i)
        except ValueError:
            continue
        if isinstance(obj, dict) and "discos" in obj:
            elegido = obj
    return elegido


# --- Una revisión -----------------------------------------------------------

def _modelo() -> str:
    return os.environ.get("VINILO_REVISOR_MODELO") or MODELO


def _orden(carpeta: Path) -> list[str]:
    # Sin CLAUDE.md/AGENTS.md (pi los busca subiendo desde el cwd y daría con
    # el del homelab: «confirmar con Hugo» contradice «decide solo»), sin
    # skills, prompt templates ni ficheros .pi/ del proyecto.
    return ["pi", "-p", "--mode", "json", "--no-session", "--no-builtin-tools",
            "--no-extensions", "--no-mcp", "--no-context-files", "--no-skills",
            "--no-prompt-templates", "--no-approve", "-e", str(DIR / "extension.ts"),
            "--model", _modelo(),
            "--append-system-prompt", str(DIR / "prompt.md"), str(carpeta)]


def _limpiar_contenedores(prefijo: str) -> None:
    """Quita los contenedores de herramientas que pudieran seguir vivos (la
    extensión los llama ``vinilo-herr-<toma>-<pid>-<n>``)."""
    try:
        ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"name=^{prefijo}"],
                             capture_output=True, text=True, timeout=20).stdout.split()
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"no pude quitar los contenedores {prefijo}*: {e!r}")


def _limite(carpeta: Path, ahora=time.time) -> float:
    """Segundos que puede durar pi: PI_MAX_S, o menos si el grabador deja de
    esperar antes (cierre de la toma = ``inicio`` + ``duracion`` del encargo,
    más ESPERA_GRABADOR_S, menos MARGEN_S)."""
    try:
        enc = json.loads((Path(carpeta) / "encargo.json").read_text(encoding="utf-8"))
        cierre = datetime.fromisoformat(enc["inicio"]).timestamp() + float(enc["duracion"])
    except (OSError, ValueError, KeyError, TypeError):
        return PI_MAX_S
    return min(PI_MAX_S, cierre + ESPERA_GRABADOR_S - ahora() - MARGEN_S)


def _matar(proc) -> None:
    """pi y sus hijos (los `docker run` de las herramientas) van en su propio
    grupo de procesos: se matan juntos."""
    for sig, espera in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        try:
            proc.wait(timeout=espera)
            return
        except subprocess.TimeoutExpired:
            continue


def _interesa(linea: str) -> bool:
    """Del stdout de pi solo hacen falta los `message_end`: los
    `message_update` repiten el mensaje entero a cada trozo y, en una revisión
    larga, ocuparían cientos de MB."""
    if "message_end" not in linea:
        return False
    try:
        ev = json.loads(linea)
    except ValueError:
        return False
    return isinstance(ev, dict) and ev.get("type") == "message_end"


def _leer(flujo, destino, filtro=None) -> None:
    try:
        for linea in flujo:
            if filtro is None or filtro(linea):
                destino.append(linea)
    except (OSError, ValueError):
        pass


def _args(arg) -> str:
    try:
        return json.dumps(arg, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(arg)


def _texto_contenido(contenido) -> str:
    if isinstance(contenido, str):
        return contenido
    partes = []
    for c in contenido or []:
        if isinstance(c, dict) and c.get("type") == "text":
            partes.append(str(c.get("text", "")))
    return "\n".join(partes)


def _cita(texto: str, maximo: int | None = RESULTADO_MAX) -> str:
    if maximo is not None and len(texto) > maximo:
        texto = texto[:maximo] + f"\n… ({len(texto) - maximo} caracteres más)"
    return "\n".join("> " + l for l in texto.splitlines()) or "> (vacío)"


def _eventos(lineas: list[str]) -> tuple[list[str], str | None, str | None, float,
                                          list[tuple[str, str]]]:
    """Del stream JSON de pi: las secciones de `revision.md`, el texto final
    (el del último mensaje del asistente con texto), el último error del
    proveedor, el coste en dólares y los resultados de las herramientas de la
    imagen (nombre, texto)."""
    md, final, error, coste, herramientas = [], None, None, 0.0, []
    for linea in lineas:
        try:
            ev = json.loads(linea)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "message_end":
            continue
        msg = ev.get("message") or {}
        rol = msg.get("role")
        if rol == "assistant":
            textos = []
            try:
                coste += float(((msg.get("usage") or {}).get("cost") or {}).get("total") or 0)
            except (TypeError, ValueError, AttributeError):
                pass
            if msg.get("errorMessage"):
                error = str(msg["errorMessage"])
                md.append(f"**Error de pi:** {error}")
            for c in msg.get("content") or []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "thinking" and str(c.get("thinking") or "").strip():
                    md.append("_Pensando:_\n\n" + _cita(str(c["thinking"]).strip(), None))
                elif c.get("type") == "text" and str(c.get("text", "")).strip():
                    textos.append(c["text"])
                    md.append(c["text"].strip())
                elif c.get("type") == "toolCall":
                    md.append(f"**→ {c.get('name', '?')}** `{_args(c.get('arguments'))}`")
            if textos:
                final = "\n\n".join(textos)
        elif rol == "toolResult":
            texto = _texto_contenido(msg.get("content"))
            md.append(_cita(texto))
            if msg.get("toolName") in HERRAMIENTAS_IMAGEN:
                herramientas.append((str(msg["toolName"]), texto))
    return md, final, error, coste, herramientas


def _rotas(herramientas: list[tuple[str, str]]) -> str | None:
    """Si pi llamó a herramientas de la imagen y todas dieron error, el motivo
    (pi habrá decidido a ciegas: imagen sin `grabar.herramientas`, sin token…)."""
    if not herramientas or not all(t.lstrip().startswith("ERROR:") for _, t in herramientas):
        return None
    distintos = dict.fromkeys(f"{n}: {(t.strip().splitlines() or [''])[0][:150]}"
                              for n, t in herramientas)
    return (f"herramientas rotas: las {len(herramientas)} llamadas a las herramientas de la "
            "imagen dieron error (" + "; ".join(list(distintos)[:3]) + ")")


def revisar(carpeta: Path, ejecutar=subprocess.Popen, reloj=time.monotonic,
            ahora=time.time) -> None:
    """Revisa el encargo de *carpeta* con pi y deja `revision.md` y
    `decision.json` (o `error.txt`). pi dura como mucho `_limite`."""
    carpeta = Path(carpeta)
    limite = _limite(carpeta, ahora)
    if limite < MINIMO_S:
        _error(carpeta, SIN_TIEMPO)
        return
    entorno = dict(os.environ, VINILO_REVISOR_ENCARGO=str(carpeta))
    inicio = datetime.now()
    log(f"toma {carpeta.name}: revisión con pi")
    try:
        proc = ejecutar(_orden(carpeta), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                        env=entorno, cwd=str(DIR), start_new_session=True)
    except OSError as e:
        _error(carpeta, f"no pude lanzar pi: {e}")
        return
    salida: list[str] = []
    err: collections.deque = collections.deque(maxlen=200)
    hilos = [threading.Thread(target=_leer, args=(proc.stdout, salida, _interesa), daemon=True),
             threading.Thread(target=_leer, args=(proc.stderr, err), daemon=True)]
    for h in hilos:
        h.start()
    t0 = reloj()
    corte = None
    while True:
        try:
            proc.wait(timeout=PASO_S)
            break
        except subprocess.TimeoutExpired:
            pass
        if reloj() - t0 >= limite:
            corte = (f"pi no terminó en {int(PI_MAX_S // 60)} min" if limite >= PI_MAX_S else
                     f"pi no terminó a tiempo ({limite:.0f} s, lo que quedaba de la espera "
                     "del grabador)")
        elif (carpeta / "guardado").exists():
            corte = "el grabador ya guardó la toma (se cansó de esperar): corto la revisión"
        if corte:
            _matar(proc)
            _limpiar_contenedores(f"vinilo-herr-{carpeta.name}-")
            break
    for h in hilos:
        h.join(timeout=10)

    md, final, error_pi, coste, herramientas = _eventos(list(salida))
    rotas = _rotas(herramientas)
    decision = extraer_decision(final) if final and not corte and proc.returncode == 0 else None
    if corte:
        resultado = corte
    elif proc.returncode != 0:
        cola = [l.strip() for l in err if l.strip()][-5:]
        resultado = f"pi salió con código {proc.returncode}: " + " | ".join(cola)
    elif rotas:
        resultado = rotas
    elif decision is None:
        resultado = "pi no devolvió una decisión" + (f" ({error_pi})" if error_pi else "")
    else:
        resultado = "ok"
    segundos = (datetime.now() - inicio).total_seconds()
    cabecera = [f"# Revisión de la toma {carpeta.name}", "",
                f"- Modelo: {_modelo()}",
                f"- Empezó: {inicio.isoformat(timespec='seconds')} · duró {segundos:.0f} s"
                f" · coste {coste:.4f} $",
                f"- Resultado: {resultado}", ""]
    escribir(carpeta, "revision.md", sin_secretos("\n\n".join(cabecera + md) + "\n"))
    if resultado != "ok":
        _error(carpeta, resultado)
        return
    escribir(carpeta, "decision.json", json.dumps(decision, ensure_ascii=False, indent=1) + "\n")
    log(f"toma {carpeta.name}: decisión escrita en {segundos:.0f} s ({coste:.3f} $) — "
        f"{sin_secretos(str(decision.get('resumen', '')))[:300]}")


# --- La cola ----------------------------------------------------------------

def pendientes(raiz: Path) -> list[Path]:
    """Encargos sin decisión, error ni guardado, el más antiguo primero (el
    nombre de la toma es su hora en ms)."""
    try:
        carpetas = [c for c in Path(raiz).iterdir() if c.is_dir()]
    except OSError:
        return []
    return sorted((c for c in carpetas if (c / "encargo.json").is_file()
                   and not any((c / m).exists() for m in MARCAS)),
                  key=lambda c: (len(c.name), c.name))


def atender(raiz: Path, revisar_fn=revisar) -> Path | None:
    """Revisa el encargo pendiente más antiguo, si lo hay. Mientras dura, la
    carpeta lleva `en-curso` (pid y hora)."""
    lista = pendientes(raiz)
    if not lista:
        return None
    carpeta = lista[0]
    en_curso = carpeta / "en-curso"
    try:
        en_curso.write_text(f"pid {os.getpid()} desde {datetime.now().isoformat(timespec='seconds')}\n")
        revisar_fn(carpeta)
    except Exception as e:  # noqa: BLE001 - un encargo roto no para la cola
        try:
            _error(carpeta, f"el revisor falló: {type(e).__name__}: {e}")
        except OSError as e2:
            log(f"toma {carpeta.name}: no puedo escribir error.txt: {e2!r}")
    finally:
        try:
            en_curso.unlink()
        except OSError:
            pass
    if not any((carpeta / m).exists() for m in MARCAS):
        try:
            _error(carpeta, "el revisor no dejó ni decisión ni error")
        except OSError:
            pass
    return carpeta


def latir(ruta: Path) -> None:
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_name(ruta.name + ".tmp")
    tmp.write_text(f"{time.time():.0f}\n")
    os.replace(tmp, ruta)


def _debe_latir() -> bool:
    """Late si el bucle da vueltas (una revisión dura como mucho PI_MAX_S) y
    las herramientas sirven: si no, Monit avisa."""
    return _salud["averia"] is None and time.monotonic() - _ultima_vuelta < ATASCO_S


def _latidos(ruta: Path) -> None:
    """Late cada 30 s mientras `_debe_latir`."""
    while True:
        if _debe_latir():
            try:
                latir(ruta)
            except OSError as e:
                log(f"no puedo escribir el latido: {e!r}")
        time.sleep(LATIDO_S)


def comprobar(env: Path, ejecutar=subprocess.run) -> str | None:
    """None si las herramientas pueden funcionar; si no, el motivo: sin
    DISCOGS_TOKEN (lo intenta leer de *env*) o una imagen que no importa
    `grabar.herramientas` (la de antes del revisor, o docker caído)."""
    if not os.environ.get("DISCOGS_TOKEN") and cargar_token(env) is None:
        return f"sin DISCOGS_TOKEN en {env}"
    imagen = os.environ.get("VINILO_REVISOR_IMAGEN", "vinilo-grabar-local")
    orden = ["docker", "run", "--rm", "--network", "none", imagen,
             "python", "-m", "grabar.herramientas", "--help"]
    try:
        r = ejecutar(orden, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return f"no pude comprobar la imagen {imagen}: {e}"
    if r.returncode != 0:
        cola = [l.strip() for l in (r.stderr or "").splitlines() if l.strip()][-2:]
        return (f"la imagen {imagen} no sirve: python -m grabar.herramientas salió con "
                f"código {r.returncode}: " + " | ".join(cola))
    return None


def _revisar_salud(env: Path, comprobar_fn=comprobar, reloj=time.monotonic) -> None:
    antes = _salud["averia"]
    _salud["averia"], _salud["cuando"] = comprobar_fn(env), reloj()
    if _salud["averia"] and _salud["averia"] != antes:
        log(f"herramientas rotas: {_salud['averia']}. Sin latido (avisa Monit); los encargos "
            f"van con error.txt; lo vuelvo a mirar cada {COMPROBAR_S / 60:.0f} min")
    elif antes and not _salud["averia"]:
        log("herramientas arregladas: vuelvo a revisar")


def vuelta(raiz: Path, env: Path, comprobar_fn=comprobar, atender_fn=atender,
           reloj=time.monotonic) -> Path | None:
    """Una vuelta del bucle. Con las herramientas rotas, cada encargo que
    llega sale con `error.txt` (el grabador guarda su propuesta sin esperar
    los 15 min) y se vuelven a comprobar cada COMPROBAR_S."""
    if _salud["averia"] is not None and reloj() - _salud["cuando"] >= COMPROBAR_S:
        _revisar_salud(env, comprobar_fn, reloj)
    if _salud["averia"] is not None:
        for carpeta in pendientes(raiz):
            _error(carpeta, f"herramientas rotas: {_salud['averia']}")
        return None
    return atender_fn(raiz)


def arrancar(comprobar_fn=comprobar, reloj=time.monotonic) -> tuple[Path, Path, Path]:
    """Lo de antes del bucle: la caché (antes de cualquier docker run: si la
    crea docker, sería de root) y la comprobación de las herramientas."""
    env = Path(os.environ.get("VINILO_REVISOR_ENV", str(Path.home() / "microserver" / ".env")))
    raiz = Path(os.environ.get("VINILO_REVISOR_RAIZ", "/srv/vinilos/.revision"))
    latido = Path(os.environ.get("VINILO_REVISOR_LATIDO",
                                 "/opt/dockerapps/vinilo-grabar/revisor-latido"))
    cache = Path(os.environ.setdefault("VINILO_REVISOR_CACHE", "/opt/dockerapps/vinilo-grabar/cache"))
    try:
        cache.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log(f"aviso: no puedo crear la caché {cache}: {e!r}")
    _revisar_salud(env, comprobar_fn, reloj)
    log(f"vinilo-revisor en marcha: encargos en {raiz}, modelo {_modelo()}")
    return env, raiz, latido


def main() -> int:
    global _ultima_vuelta
    env, raiz, latido = arrancar()
    threading.Thread(target=_latidos, args=(latido,), daemon=True).start()
    while True:
        _ultima_vuelta = time.monotonic()
        try:
            hecho = vuelta(raiz, env)
        except Exception as e:  # noqa: BLE001 - el bucle no se para
            log(f"error en el bucle: {e!r}")
            hecho = None
        if hecho is None:
            time.sleep(ESPERA_S)


if __name__ == "__main__":
    sys.exit(main())
