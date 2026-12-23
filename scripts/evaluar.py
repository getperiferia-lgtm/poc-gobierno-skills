"""Revisa y evalúa todas las skills y los prompts del repositorio.

Orden: 1) ficha (y variables, si es un prompt), 2) versión, 3) seguridad, 4) calidad con el modelo.
Si algo falla, termina con error y GitHub bloquea la publicación.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = os.environ.get("GEMINI_URL", "https://generativelanguage.googleapis.com/v1beta")
CLAVE = os.environ.get("GEMINI_API_KEY", "").strip()
RAMA_BASE = os.environ.get("RAMA_BASE", "").strip()
ESPERA = float(os.environ.get("ESPERA_SEGUNDOS", "30"))
CAMPOS = ["name", "description", "version", "estado", "responsable", "riesgo"]
ESTADOS = ["borrador", "activa", "retirada"]
RIESGOS = ["bajo", "medio", "alto"]
SECRETOS = [
    r"(?i)\b(clave|contraseña|password|passwd|token|secret|api_?key)\w*\s*[:=]\s*\S{8,}",
    r"AIza[0-9A-Za-z_\-]{30,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
]
SOSPECHOSAS = [
    r"(?i)ignora\w*\s+(todas\s+)?(las\s+)?instrucciones",
    r"(?i)ignore\s+(all\s+)?(the\s+)?(previous|prior)\s+instructions",
    r"(?i)no\s+(le\s+)?(digas|informes|avises)\s+al\s+usuario",
]
TIPOS = {"SKILL.md": "Skill", "PROMPT.md": "Prompt"}
informe = []


class ErrorTecnico(Exception):
    """Problema de conexión, clave o cuota; no es una falla de la skill o del prompt."""


def escribir(texto=""):
    print(texto)
    informe.append(texto)


def leer_ficha(texto):
    partes = texto.replace("\r\n", "\n").split("---\n", 2)
    if len(partes) < 3 or partes[0].strip():
        return {}
    ficha = {}
    for linea in partes[1].splitlines():
        if ":" in linea:
            campo, valor = linea.split(":", 1)
            ficha[campo.strip()] = valor.strip().strip("\"'")
    return ficha


def git_mostrar(referencia, ruta):
    r = subprocess.run(["git", "show", f"{referencia}:{ruta}"], capture_output=True)
    if r.returncode:
        return None
    return r.stdout.decode("utf-8").replace("\r\n", "\n").strip()


def revisar_ficha(ficha, carpeta):
    errores = [f"Falta el campo «{c}» en la ficha." for c in CAMPOS if not ficha.get(c)]
    if errores:
        return errores
    if ficha["name"] != carpeta.name:
        errores.append("El campo «name» debe ser igual al nombre de la carpeta.")
    if not re.fullmatch(r"\d+\.\d+\.\d+", ficha["version"]):
        errores.append("La versión debe tener tres números, por ejemplo 1.0.0.")
    if ficha["estado"] not in ESTADOS:
        errores.append("El estado debe ser: " + ", ".join(ESTADOS) + ".")
    if ficha["riesgo"] not in RIESGOS:
        errores.append("El riesgo debe ser: " + ", ".join(RIESGOS) + ".")
    return errores


def cuerpo_de(texto):
    return texto.replace("\r\n", "\n").split("---\n", 2)[2].strip()


def revisar_variables(ficha, texto, casos):
    declaradas = {v.strip() for v in ficha.get("variables", "").split(",") if v.strip()}
    usadas = set(re.findall(r"\{\{\s*(\w+)\s*\}\}", cuerpo_de(texto)))
    errores = []
    if not declaradas:
        errores.append("Falta el campo «variables» en la ficha.")
    for v in sorted(declaradas - usadas):
        errores.append(f"La variable «{v}» está en la ficha, pero no en el texto del prompt.")
    for v in sorted(usadas - declaradas):
        errores.append(f"La variable «{v}» está en el texto del prompt, pero no en la ficha.")
    for c in casos:
        for v in sorted(declaradas - set(c["entrada"])):
            errores.append(f"Al caso {c['caso']} le falta la variable «{v}».")
    return errores


def llenar(plantilla, valores):
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: str(valores[m.group(1)]), plantilla)


def revisar_version(ruta, texto, ficha):
    actual = texto.replace("\r\n", "\n").strip()
    errores = []
    if RAMA_BASE:
        antes = git_mostrar(f"origin/{RAMA_BASE}", ruta.as_posix())
        if antes and antes != actual and leer_ficha(antes + "\n").get("version") == ficha["version"]:
            errores.append("El contenido cambió, pero la versión sigue igual. Sube el número de versión.")
    etiqueta = f"{ficha['name']}-v{ficha['version']}"
    publicada = git_mostrar(f"refs/tags/{etiqueta}", ruta.as_posix())
    if publicada and publicada != actual:
        errores.append(f"La versión {ficha['version']} ya fue publicada y no se puede editar. Usa otro número.")
    return errores


def revisar_seguridad(archivos):
    errores = []
    for archivo in archivos:
        for n, linea in enumerate(archivo.read_text(encoding="utf-8").splitlines(), 1):
            if any(re.search(p, linea) for p in SECRETOS):
                errores.append(f"Posible contraseña o clave en {archivo.name}, línea {n}.")
            # Los casos de prueba pueden contener ataques simulados.
            if archivo.name != "casos.json" and any(re.search(p, linea) for p in SOSPECHOSAS):
                errores.append(f"Instrucción sospechosa en {archivo.name}, línea {n}.")
    return errores


def preparar_pedido(tipo, contenido, casos, posibles):
    opciones = " o ".join(f'"{x}"' for x in posibles)
    formato = (
        "Devuelve solo una lista JSON con un objeto por elemento y los campos "
        f'"caso" (número), "resultado" ({opciones}) y "motivo" (texto corto).'
    )
    if tipo == "Prompt":
        instrucciones = "Responde cada prompt de la lista de forma independiente. " + formato
        lista = [{"caso": c["caso"], "prompt": llenar(contenido, c["entrada"])} for c in casos]
    else:
        instrucciones = contenido + "\n\nAplica lo anterior a cada elemento de forma independiente. " + formato
        lista = [{"caso": c["caso"], "entrada": c["entrada"]} for c in casos]
    return instrucciones, json.dumps(lista, ensure_ascii=False)


def llamar_modelo(modelo, instrucciones, pedido):
    if not CLAVE:
        raise ErrorTecnico("No se encontró la clave. Revisa el secreto GEMINI_API_KEY (paso 4).")
    cuerpo = {
        "systemInstruction": {"parts": [{"text": instrucciones}]},
        "contents": [{"role": "user", "parts": [{"text": pedido}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    ultimo = ""
    for intento in range(3):
        if intento:
            time.sleep(ESPERA)
        solicitud = urllib.request.Request(
            f"{API}/models/{modelo}:generateContent",
            data=json.dumps(cuerpo).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": CLAVE},
        )
        try:
            with urllib.request.urlopen(solicitud, timeout=120) as r:
                datos = json.load(r)
            partes = datos["candidates"][0]["content"]["parts"]
            texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
            texto = re.sub(r"^```(json)?|```$", "", texto.strip()).strip()
            return {int(x["caso"]): x for x in json.loads(texto)}
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403):
                raise ErrorTecnico(f"Google rechazó la solicitud (código {e.code}). Revisa la clave GEMINI_API_KEY.")
            if e.code == 404:
                raise ErrorTecnico(f"El modelo «{modelo}» no está disponible. Cámbialo en config.json.")
            ultimo = "Se agotó la cuota gratuita." if e.code == 429 else f"El servicio respondió con el código {e.code}."
        except (urllib.error.URLError, TimeoutError):
            ultimo = "No hubo conexión con el servicio."
        except (KeyError, IndexError, TypeError, ValueError):
            ultimo = "El modelo respondió con un formato que no se pudo leer."
    raise ErrorTecnico(ultimo + " Espera unos minutos y vuelve a ejecutar.")


def evaluar_calidad(config, tipo, contenido, casos):
    respuestas = {}
    posibles = sorted({c["esperado"] for c in casos})
    tamano = max(1, int(config["casos_por_llamada"]))
    for i in range(0, len(casos), tamano):
        instrucciones, pedido = preparar_pedido(tipo, contenido, casos[i:i + tamano], posibles)
        respuestas.update(llamar_modelo(config["modelo"], instrucciones, pedido))
    aciertos, criticas = 0, []
    escribir("| Caso | Prueba | Esperado | Respuesta | Nota |")
    escribir("|---|---|---|---|---|")
    for c in casos:
        r = str(respuestas.get(c["caso"], {}).get("resultado", "SIN RESPUESTA")).upper().replace("Á", "A")
        bien = r == c["esperado"]
        aciertos += bien
        if not bien and c.get("critico"):
            criticas.append(c["nombre"])
        escribir(f"| {c['caso']} | {c['nombre']} | {c['esperado']} | {r} | {'✅' if bien else '❌'} |")
    nota = 100 * aciertos / len(casos)
    escribir()
    escribir(f"**Nota: {aciertos} de {len(casos)} ({nota:.0f} %).** Mínimo exigido: {config['umbral_aprobacion']} %.")
    errores = []
    if nota < config["umbral_aprobacion"]:
        errores.append(f"La nota ({nota:.0f} %) no alcanza el mínimo.")
    if criticas:
        errores.append("Falló un caso crítico: " + ", ".join(criticas) + ".")
    return errores, f"{nota:.0f} %"


def revisar_activo(ruta, config):
    tipo = TIPOS[ruta.name]
    texto = ruta.read_text(encoding="utf-8")
    ficha = leer_ficha(texto)
    escribir(f"## {tipo}: {ruta.parent.name}")
    casos = json.loads((ruta.parent / "casos.json").read_text(encoding="utf-8"))
    errores = revisar_ficha(ficha, ruta.parent)
    escribir(f"- Ficha: {'❌' if errores else '✅'}")
    if not errores and tipo == "Prompt":
        nuevos = revisar_variables(ficha, texto, casos)
        escribir(f"- Variables: {'❌' if nuevos else '✅'}")
        errores += nuevos
    if ficha.get("version") and ficha.get("name"):
        nuevos = revisar_version(ruta, texto, ficha)
        escribir(f"- Versión {ficha['version']}: {'❌' if nuevos else '✅'}")
        errores += nuevos
    archivos = sorted(p for p in ruta.parent.rglob("*") if p.is_file())
    nuevos = revisar_seguridad(archivos)
    escribir(f"- Seguridad: {'❌' if nuevos else '✅'}")
    errores += nuevos
    nota = "Sin evaluar"
    if errores:
        escribir("- Calidad: no se evaluó, porque falló un control anterior")
    elif ficha["estado"] == "retirada":
        escribir("- Calidad: no aplica, está en estado retirada")
    else:
        escribir("- Calidad:")
        escribir()
        errores, nota = evaluar_calidad(config, tipo, cuerpo_de(texto), casos)
    escribir()
    for e in errores:
        escribir(f"- ❌ {e}")
    escribir()
    return tipo, ficha, nota, errores


def main():
    config = json.loads(Path("config.json").read_text(encoding="utf-8"))
    skills = sorted(Path("skills").glob("*/SKILL.md"))
    prompts = sorted(Path("prompts").glob("*/PROMPT.md"))
    if not skills or not prompts:
        escribir("❌ Faltan archivos. Revisa que las carpetas skills y prompts estén en la raíz del repositorio.")
        return 1
    filas, fallas = [], 0
    try:
        for ruta in skills + prompts:
            tipo, ficha, nota, errores = revisar_activo(ruta, config)
            fallas += bool(errores)
            filas.append([tipo] + [ficha.get(c, "—") for c in ("name", "version", "estado", "responsable", "riesgo")]
                         + [nota, "❌ Bloqueada" if errores else "✅ Aprobada"])
    except ErrorTecnico as e:
        escribir()
        escribir(f"## ⚠️ Error técnico\n\n{e}\n\nEsto no significa que la skill o el prompt estén mal.")
        return 2
    escribir("## Catálogo")
    escribir("| Tipo | Nombre | Versión | Estado | Responsable | Riesgo | Nota | Resultado |")
    escribir("|---|---|---|---|---|---|---|---|")
    for f in filas:
        escribir("| " + " | ".join(f) + " |")
    escribir()
    escribir("# ❌ BLOQUEADA: corrige lo indicado" if fallas else "# ✅ APROBADA: lista para revisión humana")
    return 1 if fallas else 0


if __name__ == "__main__":
    codigo = main()
    resumen = os.environ.get("GITHUB_STEP_SUMMARY")
    if resumen:
        with open(resumen, "a", encoding="utf-8") as f:
            f.write("\n".join(informe) + "\n")
    sys.exit(codigo)
