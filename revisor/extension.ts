/**
 * Herramientas de pi para revisar una toma del tocadiscos (vinilo-revisor).
 *
 * Solo leen: `leer_encargo` y una herramienta por orden de la CLI
 * `python -m grabar.herramientas` (niveles, silencios, coleccion, discogs,
 * musicbrainz, shazam), que corre en un `docker run` de la imagen del grabador.
 * No hay herramienta para escribir: la decisión la escribe revisor.py con el
 * texto final de pi.
 *
 * La carpeta del encargo llega en VINILO_REVISOR_ENCARGO y tiene que ser una
 * subcarpeta directa de VINILO_REVISOR_RAIZ (por defecto
 * /srv/vinilos/.revision) con su encargo.json; ninguna herramienta recibe
 * rutas del modelo. DISCOGS_TOKEN pasa a docker por entorno (`-e
 * DISCOGS_TOKEN`), nunca en la línea de órdenes.
 */

import * as fs from "node:fs";
import * as path from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const IMAGEN = process.env.VINILO_REVISOR_IMAGEN || "vinilo-grabar-local";
const CACHE = process.env.VINILO_REVISOR_CACHE || "/opt/dockerapps/vinilo-grabar/cache";
const BIBLIOTECA = "/srv/vinilos";
const SALIDA_MAX = 20000;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** La carpeta del encargo, comprobada; lanza un error si no vale. */
function carpeta(): string {
	const pedida = process.env.VINILO_REVISOR_ENCARGO || "";
	if (!pedida || !path.isAbsolute(pedida)) throw new Error("VINILO_REVISOR_ENCARGO no es una ruta absoluta");
	const RAIZ = process.env.VINILO_REVISOR_RAIZ || "/srv/vinilos/.revision";
	let real: string;
	let raiz: string;
	try {
		raiz = fs.realpathSync(RAIZ);
	} catch {
		throw new Error(`no existe la carpeta de encargos ${RAIZ}`);
	}
	try {
		real = fs.realpathSync(pedida);
	} catch {
		throw new Error(`la carpeta del encargo no existe: ${pedida}`);
	}
	if (path.dirname(real) !== raiz || !/^[\w.-]+$/.test(path.basename(real))) {
		throw new Error(`carpeta fuera de ${RAIZ}: me niego a usarla`);
	}
	if (!fs.statSync(path.join(real, "encargo.json"), { throwIfNoEntry: false })?.isFile()) {
		throw new Error(`no hay encargo.json en ${real}`);
	}
	return real;
}

function texto(t: string) {
	return { content: [{ type: "text" as const, text: t }], details: {} };
}

function mmss(s: unknown): string {
	if (typeof s !== "number" || !Number.isFinite(s)) return "?";
	const n = Math.round(s);
	return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
}

function seg(s: unknown): string {
	return typeof s === "number" && Number.isFinite(s) ? `${s.toFixed(1)} s (${mmss(s)})` : "?";
}

function tramo(a: unknown, b: unknown): string {
	if (typeof a !== "number" || typeof b !== "number") return `${a}–${b}`;
	return `${a.toFixed(1)}–${b.toFixed(1)} s (${mmss(a)}–${mmss(b)}, dura ${(b - a).toFixed(1)} s = ${mmss(b - a)})`;
}

/** El encargo.json en texto para leer. */
export function renderizar(e: any): string {
	const l: string[] = [];
	l.push(`Toma ${e.toma}: empezó ${e.inicio}, dura ${seg(e.duracion)}, cerrada por «${e.motivo}».`);
	l.push(`FLAC: ${e.flac}`);
	l.push("");
	const albumes = Object.entries(e.albumes || {});
	l.push(`Álbumes ya guardados (${albumes.length}):`);
	for (const [rgid, a] of albumes as [string, any][]) {
		l.push(`  rgid ${rgid}: edición ${a?.release_id ?? "?"}; ya grabadas: ${(a?.grabadas || []).join(", ") || "ninguna"}; volver a grabar: ${a?.regrabar ? "sí" : "no"}`);
	}
	if (!albumes.length) l.push("  (ninguno)");
	l.push("");
	const prop = e.propuesta || [];
	l.push(`Propuesta del algoritmo (${prop.length} disco${prop.length === 1 ? "" : "s"}):`);
	prop.forEach((d: any, i: number) => {
		l.push(`  Disco ${i + 1}: rgid ${d.rgid}, edición ${d.release_id}, tramo ${tramo(d.inicio, d.fin)}`);
		for (const g of d.grupos || []) {
			l.push(`    ${(g.posiciones || []).join("+")}: ${tramo(g.inicio, g.fin)}; confianza ${g.confianza}; ` +
				`${g.guardar ? "se guarda" : "NO se guarda"} (${g.motivo})`);
		}
	});
	if (!prop.length) l.push("  (vacía: el algoritmo no encontró el disco en MusicBrainz)");
	l.push("");
	const rec = e.reconocidas || [];
	l.push(
		`Lo que oyó el reconocedor (${rec.length} líneas; t = segundo de la toma; offset = segundo de la canción en ese momento; ` +
			"álbum y rgid = el disco que el reconocedor dedujo, que puede ser otro con la misma canción, p. ej. un recopilatorio anterior):",
	);
	for (const r of rec) {
		const off = typeof r.offset === "number" ? `, offset ${r.offset.toFixed(1)} s` : "";
		l.push(`  ${seg(r.t)}: ${r.artista ?? "?"} — ${r.cancion ?? "?"} [álbum: ${r.album ?? "?"}${r.musicbrainz ? `, rgid ${r.musicbrainz}` : ""}]${off}`);
	}
	l.push("");
	const sil = e.silencios || [];
	l.push(`Silencios de la toma (${sil.length}, los del grabador: nivel bajo el umbral ≥ 1 s):`);
	for (const s of sil) l.push(`  ${tramo(s[0], s[1])}`);
	return l.join("\n");
}

export default function (pi: ExtensionAPI) {
	let llamadas = 0;

	async function herramienta(args: string[], signal?: AbortSignal) {
		let dir: string;
		try {
			dir = carpeta();
		} catch (e: any) {
			return texto(`ERROR: ${e.message}`);
		}
		try {
			fs.mkdirSync(CACHE, { recursive: true }); // si la crea docker, sería de root
		} catch {
			/* docker dará el error si no hay caché */
		}
		// Nombre por llamada: si se corta (plazo o pi muerto), se quita con docker rm -f.
		// revisor.py quita los que queden con el prefijo vinilo-herr-<toma>-.
		const nombre = `vinilo-herr-${path.basename(dir)}-${process.pid}-${++llamadas}`;
		const docker = [
			"run", "--rm", "--name", nombre, "--user", "1000:1000", "--network", "microserver_default",
			"-e", "DISCOGS_TOKEN", "-e", `VINILO_GRABAR_RAIZ_HOST=${BIBLIOTECA}`,
			"-v", `${BIBLIOTECA}:/vinilos:ro`, "-v", `${dir}:${dir}`, "-v", `${CACHE}:/cache`,
			IMAGEN, "python", "-m", "grabar.herramientas", args[0], "--encargo", dir, ...args.slice(1),
		];
		const r = await pi.exec("docker", docker, { signal, timeout: 180_000 });
		if (r.killed || signal?.aborted) await pi.exec("docker", ["rm", "-f", nombre], { timeout: 30_000 }).catch(() => {});
		let salida = (r.stdout || "").trim();
		if (!salida) {
			const err = (r.stderr || "").trim().split("\n").slice(-3).join(" | ");
			salida = r.killed ? "ERROR: la herramienta tardó demasiado" : `ERROR: falló (código ${r.code}): ${err}`;
		}
		if (salida.length > SALIDA_MAX) salida = `${salida.slice(0, SALIDA_MAX)}\n… (cortado: acota más)`;
		return texto(salida);
	}

	const num = (d: string) => Type.Number({ description: d });

	pi.registerTool({
		name: "leer_encargo",
		label: "Leer encargo",
		description:
			"Lee el encargo de la toma: duración, silencios, lo que oyó el reconocedor, la propuesta del algoritmo " +
			"grupo a grupo y los álbumes ya guardados. Tiempos en segundos de la toma y en m:ss.",
		parameters: Type.Object({}),
		async execute() {
			try {
				const dir = carpeta();
				return texto(renderizar(JSON.parse(fs.readFileSync(path.join(dir, "encargo.json"), "utf-8"))));
			} catch (e: any) {
				return texto(`ERROR: ${e.message}`);
			}
		},
	});

	pi.registerTool({
		name: "niveles",
		label: "Niveles",
		description:
			"Nivel medio en dB por ventanas entre dos segundos de la toma (máximo 600 ventanas). Sirve para ver " +
			"dónde baja la música (entradas y finales suaves, pausas cortas) y para confirmar un corte en t que no cae en " +
			"un silencio del encargo: desde t-1, hasta t+1, ventana 0.1, y algún valor tiene que ser ≤ -42 dB.",
		parameters: Type.Object({
			desde: num("segundo de la toma donde empieza"),
			hasta: num("segundo de la toma donde acaba"),
			ventana: Type.Optional(num("tamaño de la ventana en segundos (0.5 por defecto; 0.1 para afinar un corte)")),
		}),
		async execute(_id, p: any, signal) {
			const a = ["niveles", String(p.desde), String(p.hasta)];
			if (p.ventana !== undefined) a.push("--ventana", String(p.ventana));
			return herramienta(a, signal);
		},
	});

	pi.registerTool({
		name: "silencios",
		label: "Silencios",
		description:
			"Tramos de al menos 1 s con el nivel por debajo de un umbral en dB, en toda la toma o entre dos segundos. " +
			"Con un umbral distinto de -42 solo sirve para encontrar candidatos: un corte vale si cae dentro de un " +
			"silencio del encargo o si `niveles` de t-1 a t+1 con ventana 0.1 da algún valor ≤ -42 dB.",
		parameters: Type.Object({
			umbral: num("umbral en dB, negativo (p. ej. -42)"),
			desde: Type.Optional(num("segundo de la toma donde empezar")),
			hasta: Type.Optional(num("segundo de la toma donde acabar")),
		}),
		async execute(_id, p: any, signal) {
			const a = ["silencios", String(p.umbral)];
			if (p.desde !== undefined) a.push("--desde", String(p.desde));
			if (p.hasta !== undefined) a.push("--hasta", String(p.hasta));
			return herramienta(a, signal);
		},
	});

	pi.registerTool({
		name: "coleccion",
		label: "Colección de Discogs",
		description: "Los vinilos de la colección de Discogs de Hugo: id de la edición | artista — título (año).",
		parameters: Type.Object({}),
		async execute(_id, _p, signal) {
			return herramienta(["coleccion"], signal);
		},
	});

	pi.registerTool({
		name: "discogs",
		label: "Edición de Discogs",
		description: "Lista de pistas de una edición de Discogs: posición, título y duración (si la trae).",
		parameters: Type.Object({ release_id: Type.Integer({ description: "id de la edición de Discogs", minimum: 1 }) }),
		async execute(_id, p: any, signal) {
			if (!Number.isInteger(p.release_id) || p.release_id < 1) return texto("ERROR: release_id no válido");
			return herramienta(["discogs", String(p.release_id)], signal);
		},
	});

	pi.registerTool({
		name: "musicbrainz",
		label: "Ediciones de MusicBrainz",
		description:
			"Ediciones en vinilo de un release group de MusicBrainz (rgid), cada una con su release_id y sus " +
			"pistas (posición, título, duración; ojo: a veces son las del CD).",
		parameters: Type.Object({ rgid: Type.String({ description: "id del release group (UUID)" }) }),
		async execute(_id, p: any, signal) {
			if (typeof p.rgid !== "string" || !UUID.test(p.rgid)) return texto("ERROR: rgid no es un UUID");
			return herramienta(["musicbrainz", p.rgid], signal);
		},
	});

	pi.registerTool({
		name: "shazam",
		label: "Shazam",
		description:
			"Reconoce con Shazam 12 s de la toma a partir de un segundo. Espera sola ≥ 10 s entre consultas; " +
			"si Shazam limita (RateLimited) ya no responde más en esta revisión.",
		parameters: Type.Object({ segundo: num("segundo de la toma") }),
		async execute(_id, p: any, signal) {
			return herramienta(["shazam", String(p.segundo)], signal);
		},
	});
}
