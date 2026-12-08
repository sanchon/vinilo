"""pi de mentira para los tests del revisor.

Lee un guion JSON (ruta en ``PI_FALSO_GUION``) y escribe a stdout, como
``pi -p --mode json``, un evento ``message_end`` del asistente por mensaje:

    {"mensajes": ["texto", {"texto": "…", "pensando": "…", "error": "…", "coste": 0.01,
                           "herramientas": [{"name": …, "arguments": {…}}],
                           "resultados": [{"name": …, "texto": "…"}]}],
     "stderr": "…", "codigo": 0, "colgar": false, "pausa": 0, "registro": "/ruta"}

En ``registro`` añade una línea JSON con sus argumentos, el entorno que le
importa al revisor y las horas de inicio y fin.
"""

import json
import os
import sys
import time


def main() -> int:
    guion = json.loads(open(os.environ["PI_FALSO_GUION"], encoding="utf-8").read())
    inicio = time.time()

    def registrar(**campos):
        if guion.get("registro"):
            with open(guion["registro"], "a", encoding="utf-8") as f:
                f.write(json.dumps({"argv": sys.argv[1:], "inicio": inicio,
                                    "encargo": os.environ.get("VINILO_REVISOR_ENCARGO"),
                                    "token": os.environ.get("DISCOGS_TOKEN"), **campos}) + "\n")

    registrar(fase="inicio")
    print("no soy JSON", flush=True)
    print(json.dumps({"type": "session", "id": "x"}), flush=True)
    for m in guion.get("mensajes", []):
        if isinstance(m, str):
            m = {"texto": m}
        contenido = []
        if m.get("pensando"):
            contenido.append({"type": "thinking", "thinking": m["pensando"]})
        if m.get("texto") is not None:
            contenido.append({"type": "text", "text": m["texto"]})
        for h in m.get("herramientas", []):
            contenido.append({"type": "toolCall", "id": "t1", "name": h["name"],
                              "arguments": h.get("arguments", {})})
        mensaje = {"role": "assistant", "content": contenido,
                   "usage": {"cost": {"total": m.get("coste", 0.001)}}}
        if m.get("error"):
            mensaje.update(stopReason="error", errorMessage=m["error"])
        print(json.dumps({"type": "message_end", "message": mensaje}), flush=True)
        for r in m.get("resultados", []):
            print(json.dumps({"type": "message_end", "message": {
                "role": "toolResult", "toolName": r.get("name", "?"),
                "content": [{"type": "text", "text": r["texto"]}]}}), flush=True)
    if guion.get("pausa"):
        time.sleep(guion["pausa"])
    if guion.get("colgar"):
        time.sleep(3600)
    if guion.get("stderr"):
        sys.stderr.write(guion["stderr"])
    registrar(fase="fin", fin=time.time())
    return guion.get("codigo", 0)


if __name__ == "__main__":
    sys.exit(main())
