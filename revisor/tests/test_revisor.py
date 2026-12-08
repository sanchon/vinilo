"""Tests del revisor con un pi de mentira (``pi_falso.py``)."""

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import revisor  # noqa: E402

PI_FALSO = Path(__file__).resolve().parent / "pi_falso.py"
TOKEN = "tok-secreto-1234567890"
DECISION = {"resumen": "2 canciones", "discos": [{"rgid": "r1", "release_id": "e1", "inicio": 0.0,
                                                  "fin": 400.0, "grupos": [], "descartes": []}]}


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    monkeypatch.setenv("DISCOGS_TOKEN", TOKEN)
    monkeypatch.setenv("VINILO_REVISOR_MODELO", "deepseek/deepseek-v4-pro")


def encargo(raiz: Path, nombre: str = "1796724190898", **campos) -> Path:
    carpeta = raiz / nombre
    carpeta.mkdir(parents=True)
    (carpeta / "encargo.json").write_text(json.dumps({"version": 1, "toma": nombre, **campos}))
    return carpeta


def guion(tmp_path: Path, **datos) -> None:
    datos.setdefault("registro", str(tmp_path / "registro.jsonl"))
    (tmp_path / "guion.json").write_text(json.dumps(datos))
    os.environ["PI_FALSO_GUION"] = str(tmp_path / "guion.json")


def ejecutar_falso(cmd, **kw):
    assert cmd[0] == "pi"
    return subprocess.Popen([sys.executable, str(PI_FALSO), *cmd[1:]], **kw)


def registro(tmp_path: Path) -> list[dict]:
    ruta = tmp_path / "registro.jsonl"
    return [json.loads(l) for l in ruta.read_text().splitlines()] if ruta.exists() else []


def decision(carpeta: Path):
    return json.loads((carpeta / "decision.json").read_text())


# --- La decisión del texto de pi -------------------------------------------

def test_json_limpio(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[json.dumps(DECISION)])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    assert decision(c) == DECISION
    assert not (c / "error.txt").exists()


def test_json_entre_marcas_con_texto_alrededor(tmp_path):
    c = encargo(tmp_path / "rev")
    texto = ("He revisado la toma. Queda así:\n\n```json\n" + json.dumps(DECISION, indent=2)
             + "\n```\n\nSi algo no cuadra, es por la aguja.")
    guion(tmp_path, mensajes=["Voy a leer el encargo.", texto])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    assert decision(c) == DECISION


def test_vale_el_ultimo_objeto_con_discos(tmp_path):
    c = encargo(tmp_path / "rev")
    primero = {"resumen": "borrador", "discos": []}
    texto = (f"Borrador: {json.dumps(primero)}\nDefinitivo: {json.dumps(DECISION)}\n"
             'Nota aparte: {"otra": 1}')
    guion(tmp_path, mensajes=[texto])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    assert decision(c) == DECISION


def test_la_decision_sale_del_texto_final(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[json.dumps(DECISION), "Perdona, aún no he terminado."])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    assert not (c / "decision.json").exists()
    assert (c / "error.txt").read_text().strip() == "pi no devolvió una decisión"


def test_sin_json_error(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=["No sé qué disco es, lo siento."])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    assert not (c / "decision.json").exists()
    assert (c / "error.txt").read_text().strip() == "pi no devolvió una decisión"
    assert "No sé qué disco es" in (c / "revision.md").read_text()


def test_pi_sale_con_codigo_1(tmp_path):
    c = encargo(tmp_path / "rev")
    stderr = "".join(f"línea {i}\n" for i in range(50)) + \
        f"Error: 401 Unauthorized (token {TOKEN})\nadiós\n"
    guion(tmp_path, mensajes=[], stderr=stderr, codigo=1)
    revisor.revisar(c, ejecutar=ejecutar_falso)
    error = (c / "error.txt").read_text()
    assert "pi salió con código 1" in error
    assert "401 Unauthorized" in error and "adiós" in error
    assert "línea 0\n" not in error
    assert TOKEN not in error
    assert "\n" not in error.strip()           # un motivo en una línea
    assert not (c / "decision.json").exists()


def test_pi_con_codigo_1_y_json_no_decide(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[json.dumps(DECISION)], stderr="se cortó\n", codigo=1)
    revisor.revisar(c, ejecutar=ejecutar_falso)
    assert not (c / "decision.json").exists()
    assert "pi salió con código 1" in (c / "error.txt").read_text()


def test_pi_colgado_se_mata_a_los_840_s(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=["Pensando…"], colgar=True)
    marcas = iter([0.0] + [100.0 * i for i in range(1, 100)])
    t0 = time.monotonic()
    revisor.revisar(c, ejecutar=ejecutar_falso, reloj=lambda: next(marcas))
    assert time.monotonic() - t0 < 30
    assert (c / "error.txt").read_text().strip() == "pi no terminó en 14 min"
    assert not (c / "decision.json").exists()
    assert "Pensando…" in (c / "revision.md").read_text()
    assert [r["fase"] for r in registro(tmp_path)] == ["inicio"]       # muerto, no terminó


def test_no_se_mata_antes_de_840_s(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[json.dumps(DECISION)], pausa=1.5)
    marcas = iter([0.0] + [839.0] * 1000)
    revisor.revisar(c, ejecutar=ejecutar_falso, reloj=lambda: next(marcas))
    assert decision(c) == DECISION


def test_si_el_grabador_ya_guardo_se_corta(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[], colgar=True)
    (c / "guardado").touch()
    t0 = time.monotonic()
    revisor.revisar(c, ejecutar=ejecutar_falso)
    assert time.monotonic() - t0 < 30
    assert not (c / "decision.json").exists()


def test_pi_que_no_arranca(tmp_path):
    c = encargo(tmp_path / "rev")

    def no_hay_pi(cmd, **kw):
        raise FileNotFoundError(2, "No such file or directory", "pi")
    revisor.revisar(c, ejecutar=no_hay_pi)
    assert (c / "error.txt").read_text().startswith("no pude lanzar pi")


# --- Línea de órdenes, entorno y secretos ----------------------------------

def test_linea_de_ordenes_y_entorno(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[json.dumps(DECISION)])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    r = registro(tmp_path)[0]
    argv = r["argv"]
    for bandera in ("-p", "--no-builtin-tools", "--no-extensions", "--no-mcp"):
        assert bandera in argv
    assert argv[argv.index("--mode") + 1] == "json"
    assert argv[argv.index("-e") + 1] == str(revisor.DIR / "extension.ts")
    assert argv[argv.index("--model") + 1] == "deepseek/deepseek-v4-pro"
    assert argv[argv.index("--append-system-prompt") + 1] == str(revisor.DIR / "prompt.md")
    assert argv[-1] == str(c)
    assert r["encargo"] == str(c)
    assert r["token"] == TOKEN                  # la extensión lo pasa a docker con -e
    assert not any(TOKEN in a for a in argv)


def test_token_fuera_de_revision_md(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[{"texto": f"El token es {TOKEN}",
                               "herramientas": [{"name": "discogs",
                                                 "arguments": {"release_id": 12854953}}],
                               "resultados": [{"name": "discogs", "texto": f"A1 Holiday {TOKEN}"}]},
                              json.dumps(DECISION)])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    md = (c / "revision.md").read_text()
    assert TOKEN not in md
    assert "discogs" in md and "12854953" in md and "A1 Holiday" in md
    assert decision(c) == DECISION


def test_cargar_token_solo_esa_linea(tmp_path, monkeypatch):
    monkeypatch.delenv("DISCOGS_TOKEN")
    env = tmp_path / ".env"
    env.write_text("OTRA=1\n# DISCOGS_TOKEN=comentado\nDISCOGS_TOKEN='abc def'\nMAS=2\n")
    assert revisor.cargar_token(env) == "abc def"
    assert os.environ["DISCOGS_TOKEN"] == "abc def"
    assert "OTRA" not in os.environ and "MAS" not in os.environ


def test_cargar_token_sin_fichero(tmp_path, monkeypatch):
    monkeypatch.delenv("DISCOGS_TOKEN")
    assert revisor.cargar_token(tmp_path / "no-existe") is None


# --- Escritura atómica (Review Focus 2) ------------------------------------

def test_decision_se_escribe_atomicamente(tmp_path, monkeypatch):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[json.dumps(DECISION)])
    reemplazos = []
    real = os.replace

    def replace(src, dst):
        src, dst = Path(src), Path(dst)
        if dst.name == "decision.json":
            assert not dst.exists()                       # nadie la ve a medias
            assert src.parent == dst.parent and src != dst
            assert json.loads(src.read_text()) == DECISION  # el temporal ya está completo
        reemplazos.append(dst.name)
        real(src, dst)
    monkeypatch.setattr(revisor.os, "replace", replace)
    revisor.revisar(c, ejecutar=ejecutar_falso)
    assert "decision.json" in reemplazos
    assert reemplazos.index("revision.md") < reemplazos.index("decision.json")
    assert sorted(p.name for p in c.iterdir()) == ["decision.json", "encargo.json", "revision.md"]


# --- La cola de encargos (Review Focus 4) ----------------------------------

def test_pendientes_en_orden_y_filtrados(tmp_path):
    raiz = tmp_path / "rev"
    b = encargo(raiz, "1796724290898")
    a = encargo(raiz, "1796724190898")
    corto = encargo(raiz, "999999999999")           # más antiguo (menos cifras)
    hecha = encargo(raiz, "1796724000000")
    (hecha / "guardado").touch()
    decidida = encargo(raiz, "1796724000001")
    (decidida / "decision.json").write_text("{}")
    fallida = encargo(raiz, "1796724000002")
    (fallida / "error.txt").write_text("x")
    (raiz / "1796724000003").mkdir()                # sin encargo.json todavía
    (raiz / "suelto.txt").write_text("")
    assert revisor.pendientes(raiz) == [corto, a, b]
    assert revisor.pendientes(tmp_path / "no-existe") == []


def test_dos_encargos_en_orden_uno_a_la_vez(tmp_path):
    raiz = tmp_path / "rev"
    segunda = encargo(raiz, "1796724290898")
    primera = encargo(raiz, "1796724190898")
    guion(tmp_path, mensajes=[json.dumps(DECISION)], pausa=0.3)
    vistos = []

    def revisar(carpeta):
        en_curso = sorted(p.parent.name for p in raiz.glob("*/en-curso"))
        vistos.append((carpeta.name, en_curso, (carpeta / "en-curso").read_text()))
        revisor.revisar(carpeta, ejecutar=ejecutar_falso)

    assert revisor.atender(raiz, revisar) == primera
    assert revisor.atender(raiz, revisar) == segunda
    assert revisor.atender(raiz, revisar) is None
    assert [v[0] for v in vistos] == [primera.name, segunda.name]
    assert [v[1] for v in vistos] == [[primera.name], [segunda.name]]
    assert f"pid {os.getpid()}" in vistos[0][2]
    r = [x for x in registro(tmp_path) if x["fase"] == "fin"]
    assert [x["encargo"] for x in r] == [str(primera), str(segunda)]
    assert r[0]["fin"] <= r[1]["inicio"]
    for c in (primera, segunda):
        assert decision(c) == DECISION
        assert not (c / "en-curso").exists()


def test_en_curso_se_borra_aunque_falle(tmp_path):
    raiz = tmp_path / "rev"
    c = encargo(raiz)

    def revisar(carpeta):
        raise RuntimeError("se rompió")

    assert revisor.atender(raiz, revisar) == c
    assert not (c / "en-curso").exists()
    assert "se rompió" in (c / "error.txt").read_text()
    assert revisor.pendientes(raiz) == []


def test_encargo_con_guardado_o_decision_no_se_revisa(tmp_path):
    raiz = tmp_path / "rev"
    for nombre, marca in (("1796724190898", "guardado"), ("1796724290898", "decision.json")):
        (encargo(raiz, nombre) / marca).write_text("{}")
    llamadas = []
    assert revisor.atender(raiz, llamadas.append) is None
    assert llamadas == []


def test_latido(tmp_path):
    ruta = tmp_path / "datos" / "revisor-latido"
    revisor.latir(ruta)
    assert ruta.exists()
    float(ruta.read_text())


def test_revision_md_con_pensamiento_y_coste(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[{"pensando": "Miro primero el encargo", "texto": None,
                               "herramientas": [{"name": "leer_encargo"}], "coste": 0.25},
                              {"texto": json.dumps(DECISION), "coste": 0.5}])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    md = (c / "revision.md").read_text()
    assert "Miro primero el encargo" in md
    assert "0.75" in md
    assert decision(c) == DECISION


def test_error_del_proveedor_en_el_motivo(tmp_path):
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[{"texto": None, "error": "402 Payment Required: sin saldo"}])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    error = (c / "error.txt").read_text()
    assert error.startswith("pi no devolvió una decisión")
    assert "402 Payment Required" in error


def test_del_stdout_solo_se_guardan_los_message_end():
    assert revisor._interesa('{"type":"message_end","message":{"role":"assistant"}}\n')
    assert revisor._interesa('{"type": "message_end", "message": {}}\n')
    assert not revisor._interesa('{"type":"message_update","usage":{}, "x": "message_end"}\n')
    assert not revisor._interesa("no soy JSON\n")
    assert revisor._interesa('{"message": {"role": "assistant"}, "type": "message_end"}\n')
    assert not revisor._interesa('{"message": {"text": "message_end"}, "type": "message_update"}\n')
    assert not revisor._interesa('{"type": "message_end", roto\n')


# --- El plazo del grabador -------------------------------------------------

# Toma de 11:00:00 a 11:10:00 (+01:00): el grabador espera hasta las 11:25:00.
INICIO = "2026-12-08T11:00:00+01:00"
CIERRE = datetime.fromisoformat(INICIO).timestamp() + 600.0


def test_limite_lo_que_queda_del_plazo(tmp_path, monkeypatch):
    monkeypatch.setattr(revisor, "_limpiar_contenedores", lambda nombre: None)
    c = encargo(tmp_path / "rev", inicio=INICIO, duracion=600.0)
    guion(tmp_path, mensajes=["Pensando…"], colgar=True)
    marcas = iter([0.0, 100.0, 200.0, 300.0, 369.0, 371.0] + [400.0] * 100)
    # Cerrada hace 500 s: quedan 900 − 500 − 30 = 370 s para pi.
    revisor.revisar(c, ejecutar=ejecutar_falso, reloj=lambda: next(marcas),
                    ahora=lambda: CIERRE + 500)
    error = (c / "error.txt").read_text()
    assert error.startswith("pi no terminó a tiempo") and "370 s" in error
    assert revisor._limite(c, lambda: CIERRE + 500) == pytest.approx(370.0)


def test_limite_840_si_hay_tiempo_de_sobra(tmp_path):
    c = encargo(tmp_path / "rev", inicio=INICIO, duracion=600.0)
    assert revisor._limite(c, lambda: CIERRE + 5) == revisor.PI_MAX_S
    assert revisor._limite(encargo(tmp_path / "rev", "1796724190899"), time.time) == revisor.PI_MAX_S


def test_no_se_mata_antes_del_limite(tmp_path):
    c = encargo(tmp_path / "rev", inicio=INICIO, duracion=600.0)
    guion(tmp_path, mensajes=[json.dumps(DECISION)], pausa=1.5)
    marcas = iter([0.0] + [369.0] * 1000)
    revisor.revisar(c, ejecutar=ejecutar_falso, reloj=lambda: next(marcas),
                    ahora=lambda: CIERRE + 500)
    assert decision(c) == DECISION


def test_sin_tiempo_no_se_lanza_pi(tmp_path):
    c = encargo(tmp_path / "rev", inicio=INICIO, duracion=600.0)
    lanzados = []
    # Cerrada hace 815 s: quedan 900 − 815 − 30 = 55 s (< 60).
    revisor.revisar(c, ejecutar=lambda *a, **k: lanzados.append(a),
                    ahora=lambda: CIERRE + 815)
    assert lanzados == []
    assert (c / "error.txt").read_text().strip() == \
        "sin tiempo: el grabador ya no espera esta revisión"


def test_al_matar_a_pi_se_quitan_sus_contenedores(tmp_path, monkeypatch):
    quitados = []
    monkeypatch.setattr(revisor, "_limpiar_contenedores", quitados.append)
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[], colgar=True)
    marcas = iter([0.0] + [1000.0] * 100)
    revisor.revisar(c, ejecutar=ejecutar_falso, reloj=lambda: next(marcas))
    assert quitados == [f"vinilo-herr-{c.name}-"]


# --- Revisión final: configuración fija de pi (hallazgos 3 y 4) ------------

def test_pi_sin_contexto_del_homelab(tmp_path):
    # Ni CLAUDE.md/AGENTS.md (pi sube desde el cwd y encontraría el del
    # homelab), ni skills, ni prompt templates, ni ficheros del proyecto.
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[json.dumps(DECISION)])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    argv = registro(tmp_path)[0]["argv"]
    for bandera in ("--no-context-files", "--no-skills", "--no-prompt-templates", "--no-approve"):
        assert bandera in argv


def test_razonamiento_max_por_defecto(tmp_path, monkeypatch):
    # El 17/17 de probar-madonna usó «max» de ~/.pi/agent/settings.json, que
    # comparte la pasarela: el revisor lo fija.
    monkeypatch.delenv("VINILO_REVISOR_MODELO")
    c = encargo(tmp_path / "rev")
    guion(tmp_path, mensajes=[json.dumps(DECISION)])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    argv = registro(tmp_path)[0]["argv"]
    assert argv[argv.index("--model") + 1] == "deepseek/deepseek-v4-pro:max"
    assert "deepseek/deepseek-v4-pro:max" in (c / "revision.md").read_text()


def test_la_unidad_fija_el_modelo_con_razonamiento():
    unidad = (revisor.DIR / "vinilo-revisor.service").read_text()
    assert "Environment=VINILO_REVISOR_MODELO=deepseek/deepseek-v4-pro:max\n" in unidad


# --- Revisión final: herramientas rotas (hallazgo 2) -----------------------

@pytest.fixture(autouse=True)
def salud_limpia(monkeypatch):
    monkeypatch.setattr(revisor, "_salud", {"averia": None, "cuando": 0.0})


class Docker:
    """`subprocess.run` de mentira para la comprobación de la imagen."""

    def __init__(self, codigo=0, stderr=""):
        self.codigo, self.stderr, self.ordenes = codigo, stderr, []

    def __call__(self, orden, **kw):
        self.ordenes.append(orden)
        return subprocess.CompletedProcess(orden, self.codigo, "uso: grabar.herramientas", self.stderr)


def test_comprobar_imagen_buena(tmp_path, monkeypatch):
    monkeypatch.setenv("VINILO_REVISOR_IMAGEN", "imagen-x")
    docker = Docker()
    assert revisor.comprobar(tmp_path / ".env", docker) is None
    orden = docker.ordenes[0]
    assert orden[:2] == ["docker", "run"] and "imagen-x" in orden
    assert orden[orden.index("imagen-x") + 1:] == ["python", "-m", "grabar.herramientas", "--help"]
    assert not any(TOKEN in a for a in orden)


def test_comprobar_imagen_sin_herramientas(tmp_path):
    docker = Docker(1, "Traceback…\n/usr/local/bin/python: No module named grabar.herramientas\n")
    motivo = revisor.comprobar(tmp_path / ".env", docker)
    assert motivo and "No module named grabar.herramientas" in motivo


def test_comprobar_sin_token(tmp_path, monkeypatch):
    monkeypatch.delenv("DISCOGS_TOKEN")
    docker = Docker()
    motivo = revisor.comprobar(tmp_path / "no-existe", docker)
    assert motivo and "DISCOGS_TOKEN" in motivo


def test_comprobar_lee_el_token_del_env(tmp_path, monkeypatch):
    monkeypatch.delenv("DISCOGS_TOKEN")
    env = tmp_path / ".env"
    env.write_text(f"DISCOGS_TOKEN={TOKEN}\n")
    assert revisor.comprobar(env, Docker()) is None
    assert os.environ["DISCOGS_TOKEN"] == TOKEN


def test_con_herramientas_rotas_no_hay_latido_y_los_encargos_fallan(tmp_path):
    raiz = tmp_path / "rev"
    c = encargo(raiz)
    reloj = [1000.0]
    motivos = ["la imagen vinilo-grabar-local no tiene las herramientas"]
    revisor._revisar_salud(tmp_path / ".env", lambda env: motivos[0], lambda: reloj[0])
    assert not revisor._debe_latir()
    llamadas = []
    assert revisor.vuelta(raiz, tmp_path / ".env", lambda env: motivos[0], llamadas.append,
                          lambda: reloj[0]) is None
    assert llamadas == []
    assert (c / "error.txt").read_text().startswith("herramientas rotas: la imagen")
    # Se vuelve a mirar cada COMPROBAR_S: tras reconstruir la imagen, se recupera solo.
    motivos[0] = None
    c2 = encargo(raiz, "1796724290898")
    reloj[0] += revisor.COMPROBAR_S - 1
    revisor.vuelta(raiz, tmp_path / ".env", lambda env: motivos[0], llamadas.append, lambda: reloj[0])
    assert (c2 / "error.txt").exists() and llamadas == []
    c3 = encargo(raiz, "1796724390898")
    reloj[0] += 2
    revisor.vuelta(raiz, tmp_path / ".env", lambda env: motivos[0], llamadas.append, lambda: reloj[0])
    assert llamadas == [raiz] and revisor._debe_latir()
    assert not (c3 / "error.txt").exists()


def test_arrancar_crea_la_cache_antes_de_comprobar(tmp_path, monkeypatch):
    cache = tmp_path / "datos" / "cache"
    monkeypatch.setenv("VINILO_REVISOR_CACHE", str(cache))
    monkeypatch.setenv("VINILO_REVISOR_ENV", str(tmp_path / ".env"))
    vista = []

    def comprobar(env):
        vista.append(cache.is_dir())
        return None
    revisor.arrancar(comprobar)
    assert vista == [True] and revisor._debe_latir()


def _con_herramientas(tmp_path, resultados):
    c = encargo(tmp_path / "rev")
    llamadas = [{"name": n, "arguments": {}} for n, _ in resultados]
    guion(tmp_path, mensajes=[{"texto": "Miro", "herramientas": [{"name": "leer_encargo"}] + llamadas,
                               "resultados": [{"name": "leer_encargo", "texto": "Toma …"}]
                               + [{"name": n, "texto": t} for n, t in resultados]},
                              json.dumps(DECISION)])
    revisor.revisar(c, ejecutar=ejecutar_falso)
    return c


def test_todas_las_herramientas_de_la_imagen_con_error(tmp_path):
    c = _con_herramientas(tmp_path, [
        ("silencios", "ERROR: falló (código 1): No module named grabar.herramientas"),
        ("discogs", f"ERROR: Discogs sin token {TOKEN}")])
    assert not (c / "decision.json").exists()
    error = (c / "error.txt").read_text()
    assert error.startswith("herramientas rotas:") and "No module named" in error
    assert TOKEN not in error


def test_alguna_herramienta_bien_vale_la_decision(tmp_path):
    c = _con_herramientas(tmp_path, [("silencios", "ERROR: la herramienta tardó demasiado"),
                                     ("niveles", "718.0 -60.1")])
    assert decision(c) == DECISION and not (c / "error.txt").exists()
