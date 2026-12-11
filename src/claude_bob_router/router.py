#!/usr/bin/env python3
"""Router explícito Claude -> IBM Bob.

Convierte la política de delegación (texto en ~/.claude/CLAUDE.md, que hasta
ahora aplicaba el modelo leyendo) en reglas deterministas y auditables:

    query (+ repo, + archivos)  ->  decisión JSON  ->  [task JSON para el bridge]
                                         |
                                         +-> decisions.jsonl (una línea por decisión)

No lanza nada: si el destino es Bob, escribe el task JSON en la carpeta `tasks/`
del bridge y devuelve la orden exacta para lanzarlo. El catálogo de modos se lee
con `delegate modes --repo REPO`, o de un JSON ya capturado (`--catalog-file`).

La ubicación del bridge, del log y los topes salen de la configuración
(ver `Settings` y README): opción de línea de comandos > variable de entorno >
archivo de configuración > valor por defecto.

Solo biblioteca estándar. Python >= 3.10.

Uso:
    bob-router "extrae las tablas de los PDF" --repo /ruta/repo --files a.pdf b.docx
    bob-router "..." --dry-run        # no escribe task JSON
    bob-router "..." --no-log         # no escribe en el log de decisiones
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import unicodedata
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path

# Topes de partida de la política (medidos en Bob Shell 2.0.5). Se pueden
# sobrescribir en la configuración, globalmente (`limits`) o por modo
# (`limits_by_mode`).
DEFAULT_LIMITS = {"max_turns": 25, "max_cost": 2, "timeout_seconds": 600}

ENV_BRIDGE_DIR = "CLAUDE_BOB_BRIDGE_DIR"
ENV_CONFIG = "CLAUDE_BOB_ROUTER_CONFIG"
ENV_LOG = "CLAUDE_BOB_ROUTER_LOG"
DEFAULT_CONFIG = Path("~/.config/claude-bob-router/config.json")
DEFAULT_BRIDGE_DIR = Path("~/claude-bob-bridge")
DEFAULT_LOG = Path("~/.local/state/claude-bob-router/decisions.jsonl")


@dataclass
class Settings:
    """Dónde está el bridge, dónde se registra cada decisión y qué topes se usan."""
    bridge_dir: Path
    log_path: Path | None
    limits: dict = field(default_factory=lambda: dict(DEFAULT_LIMITS))
    limits_by_mode: dict = field(default_factory=dict)
    # Qué modo de Bob usa cada regla. Por defecto, los slugs del catálogo de referencia.
    docling_mode: str = "docling"
    mcp_read_mode: str = "ask"
    # Modos de implementación (R6): [(slug, [regex sobre la query normalizada])], en orden de prioridad.
    specific_modes: list = field(default_factory=lambda: [(s, list(k)) for s, k in DEFAULT_SPECIFIC_MODES])
    # Nombres de sistemas externos con MCP, además de los de serie (FileNet, CP4BA, legal hold, w3).
    mcp_systems: list = field(default_factory=list)

    @property
    def delegate(self) -> Path:
        return self.bridge_dir / "delegate"

    @property
    def tasks_dir(self) -> Path:
        return self.bridge_dir / "tasks"

    @property
    def bridge_config(self) -> Path:
        # Solo lectura: nombres de los checks registrados por repo.
        return self.bridge_dir / "config.json"

    def limits_for(self, mode: str | None) -> dict:
        out = dict(self.limits)
        out.update(self.limits_by_mode.get(mode or "", {}))
        return out

    def specific_patterns(self) -> list[tuple[str, re.Pattern]]:
        return [(slug, rx(*kw)) for slug, kw in self.specific_modes]

    def mcp_pattern(self) -> re.Pattern | None:
        terms = sorted({norm(x).strip() for x in self.mcp_systems if str(x).strip()})
        if not terms:
            return None
        return re.compile("|".join(rf"\b{re.escape(x)}\b" for x in terms))

    def as_dict(self) -> dict:
        return {"bridge_dir": str(self.bridge_dir),
                "decisions_log": str(self.log_path) if self.log_path else None,
                "limits": self.limits, "limits_by_mode": self.limits_by_mode,
                "modes": {"docling": self.docling_mode, "mcp_read": self.mcp_read_mode,
                          "specific": [{"slug": s, "keywords": k} for s, k in self.specific_modes]},
                "mcp_systems": self.mcp_systems}


def mcp_server_names(mcp_config: str | Path) -> list[str]:
    """Nombres de los servidores de un mcp.json de Bob (u otro cliente MCP).

    Solo lee las claves de `mcpServers`: nunca comandos, URLs, variables de entorno
    ni credenciales. Quita sufijos habituales (-mcp-server, -mcp) para quedarse con
    el nombre del sistema; los servidores desactivados se ignoran."""
    data = json.loads(Path(mcp_config).expanduser().read_text())
    servers = data.get("mcpServers", data) if isinstance(data, dict) else {}
    names = []
    for name, spec in servers.items():
        if isinstance(spec, dict) and spec.get("disabled"):
            continue
        base = re.sub(r"(?i)([-_ ]?mcp([-_ ]?server)?)$", "", name)
        base = re.sub(r"(?i)^mcp[-_ ]", "", base)
        for cand in {name, base, base.replace("-", " ").replace("_", " ")}:
            if cand and len(cand) >= 3:
                names.append(cand)
    return sorted(set(names))


def load_settings(config_path: str | Path | None = None, bridge_dir: str | Path | None = None,
                  log_path: str | Path | None = None,
                  bob_mcp_config: str | Path | None = None) -> Settings:
    """Precedencia: argumento > variable de entorno > archivo de configuración > defecto."""
    cfg_file = Path(config_path or os.environ.get(ENV_CONFIG) or DEFAULT_CONFIG).expanduser()
    cfg: dict = {}
    if cfg_file.is_file():
        cfg = json.loads(cfg_file.read_text())
    elif config_path:
        raise FileNotFoundError(f"No existe el archivo de configuración: {cfg_file}")
    bdir = bridge_dir or os.environ.get(ENV_BRIDGE_DIR) or cfg.get("bridge_dir") or DEFAULT_BRIDGE_DIR
    log = log_path or os.environ.get(ENV_LOG) or cfg.get("decisions_log") or DEFAULT_LOG
    limits = dict(DEFAULT_LIMITS)
    limits.update(cfg.get("limits", {}))
    s = Settings(Path(bdir).expanduser(), Path(log).expanduser() if log else None,
                 limits, cfg.get("limits_by_mode", {}))
    modes = cfg.get("modes", {})
    s.docling_mode = modes.get("docling", s.docling_mode)
    s.mcp_read_mode = modes.get("mcp_read", s.mcp_read_mode)
    if "specific" in modes:
        s.specific_modes = [(m["slug"], list(m["keywords"])) for m in modes["specific"]]
        for _, kw in s.specific_modes:   # falla pronto si una expresión no compila
            rx(*kw)
    s.mcp_systems = list(cfg.get("mcp_systems", []))
    mcp_file = bob_mcp_config or cfg.get("bob_mcp_config")
    if mcp_file:
        s.mcp_systems = sorted(set(s.mcp_systems) | set(mcp_server_names(mcp_file)))
    return s

# El catálogo del bridge no lista los grupos de los modos de serie. Lo único que
# el router necesita saber de ellos está verificado (CLAUDE.md): los tres traen
# `mcp`, con herramientas que escriben en FileNet/CP4BA real; `ask` no edita.
BUILTIN_FACTS = {
    "agent": {"groups": ["read", "edit", "execute", "browser", "mcp"]},
    "ask": {"groups": ["read", "browser", "mcp"]},
    "plan": {"groups": ["read", "edit", "browser", "mcp"]},
}

DOC_EXT = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".html",
           ".htm", ".odt", ".rtf", ".epub", ".png", ".jpg", ".jpeg", ".tiff",
           ".tif", ".asciidoc", ".adoc"}


def norm(text: str) -> str:
    """Minúsculas y sin tildes, para que las reglas no dependan de la ortografía."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def rx(*patterns: str) -> re.Pattern:
    return re.compile("|".join(f"(?:{p})" for p in patterns))


# --- Señales -----------------------------------------------------------------
# Cada señal es una expresión sobre la query normalizada. Las reglas combinan
# señales; así cada decisión puede explicar qué la disparó.

SIG = {
    # Premium Packages de Bob: no llegan a Bob Shell vía bridge (verificado 1-dic-2026).
    "premium_java": rx(r"\b(moderniz\w*|migr\w*)\b.*\b(java|j2ee|jee|websphere|weblogic|jboss|liberty|spring)\b",
                       r"\b(java|websphere|weblogic|jboss)\b.*\b(moderniz\w*|migr\w*)\b",
                       r"java modernization", r"start-java-mod"),
    "premium_devsecops": rx(r"devsecops", r"attack[- ]surface", r"supply[- ]chain",
                            r"file-sweep", r"\b(sbom|sast|dast)\b",
                            r"escane\w* de (vulnerabilidades|seguridad)"),
    "premium_z": rx(r"\bcobol\b", r"\bjcl\b", r"\bz/?os\b", r"mainframe", r"\bcics\b",
                    r"\bpl/?1\b", r"z architect", r"z code"),
    "premium_i": rx(r"\bibm i\b", r"\bas/?400\b", r"\biseries\b", r"\brpg(le)?\b", r"\bclle?\b"),

    # MCP / sistemas externos reales.
    "mcp_explicit": rx(r"\bmcp\b", r"filenet", r"cp4ba", r"legal hold", r"\bw3\b",
                       r"content (platform|manager|cortex)"),
    "external_write": rx(r"\b(borr\w*|elimin\w*|delete|remove|crea\w*|modific\w*|actualiz\w*|sube|subir|upload|mueve|mover)\b"),

    # Complejidad: arquitectura, integración, ambigüedad, decisiones.
    "architecture": rx(r"arquitectur\w*", r"\bdisen\w*", r"\bdesign\b", r"\bplanific\w*",
                       r"estrategi\w*", r"\bcontrato\b", r"trade-?offs?",
                       r"(elige|elegir|decid\w*|compar\w*|evalu\w*) (entre|que|cual|la mejor|el mejor)",
                       r"migracion de (plataforma|arquitectura)"),
    "integration": rx(r"integr\w*", r"orquest\w*", r"end[- ]to[- ]end", r"extremo a extremo",
                      r"varios (sistemas|servicios|repos\w*)", r"multi-?(agente|repo)"),
    "ambiguous": rx(r"\bmejora\w*\b(?! (el|la) (rendimiento|test|cobertura))", r"\bopti?miza (todo|esto)\b",
                    r"lo que (veas|creas|consideres)", r"\bhaz que funcione\b",
                    r"\bno se (que|como|por que)\b", r"\bideas?\b", r"\bpropon\w*\b", r"\bque opinas\b"),

    # Extracción de documentos -> docling.
    "extract_verb": rx(r"\bextra\w*", r"\bconvier\w*", r"\bconvert\w*", r"\bparse\w*", r"\bpars\w*",
                       r"\bocr\b", r"\bpasa\w* a (markdown|texto|json|csv)", r"\bvolcar\b",
                       r"\bsaca\w* (el|los|la|las) (texto|tabla)", r"\bchunk\w*", r"\bdigitaliz\w*"),
    "doc_noun": rx(r"\bpdfs?\b", r"\bdocx?\b", r"\bpptx?\b", r"\bxlsx?\b", r"\bdocumentos?\b",
                   r"\bfacturas?\b", r"\bescanead\w*", r"\bdiapositivas?\b", r"\bpresentacion\w*",
                   r"\bcontratos? (en|de) pdf", r"\binformes? (en )?pdf"),
    "extract_target": rx(r"\btext\w*", r"\btablas?\b", r"\bmarkdown\b", r"\bcsv\b", r"\bjson\b",
                         r"\bcontenido\b", r"\bestructura\b"),

    # Implementación acotada y verificable.
    "impl_verb": rx(r"\bimplement\w*", r"\banad\w*", r"\bcorrig\w*", r"\barregl\w*", r"\bfix\w*",
                    r"\brefactoriz\w*", r"\bescrib\w* (un|una|los|las) (test|funcion|endpoint|script)",
                    r"\bcrea\w* (un|una) (funcion|endpoint|clase|test|dockerfile|script)",
                    r"\bgenera\w* (un|el) dockerfile", r"\bdocumenta\w*\b"),
    "verifiable": rx(r"\btests?\b", r"\bunittest\b", r"\bpytest\b", r"\bque pase\w*\b",
                     r"\bcriterio\w* de aceptacion\b", r"\bchecks?\b", r"\bcobertura\b",
                     r"\bdebe (devolver|lanzar|retornar)\b", r"\breproduc\w*"),
    "scoped_target": rx(r"[\w/.-]+\.(py|js|ts|java|go|rb|md|ya?ml|json|toml|sh)\b",
                        r"\bfuncion\b", r"\bendpoint\b", r"\bclase\b", r"\bmodulo\b",
                        r"\bdockerfile\b", r"\breadme\b"),

    # Dudas y ediciones triviales: se resuelven sin delegar.
    "question": rx(r"^\s*(que|como|por que|cual|cuando|donde|explica\w*|que significa)\b", r"\?\s*$"),
    "trivial": rx(r"\btypo\b", r"\berrata\b", r"\brenombra\w* (una|la|el) variable\b",
                  r"\bcambia (el|la) (texto|titulo|mensaje)\b", r"\buna linea\b"),
}

# Modo específico por tipo de implementación. Orden = prioridad. Cada modo debe
# existir en el catálogo y no traer `mcp`; si no, se descarta en tiempo de ejecución.
DEFAULT_SPECIFIC_MODES = [
    ("dockerfile-generator", [r"dockerfile", r"contenedor", r"code engine", r"openshift"]),
    ("test-engineer", [r"\btests?\b", r"unittest", r"pytest", r"cobertura"]),
    ("debugger", [r"\bbug\w*", r"\berror\w*", r"\bfall\w*", r"traceback", r"excepcion",
                  r"\bcorrig\w*", r"\barregl\w*", r"\bfix\w*"]),
    ("documentation-writer", [r"\bdocumenta\w*", r"\breadme\b", r"\bdocstrings?\b"]),
    ("api-designer", [r"\bapi\b", r"openapi", r"\bendpoint\w*"]),
    ("performance-optimizer", [r"rendimiento", r"performance", r"latencia", r"\blent\w*"]),
]


@dataclass
class Decision:
    destino: str                      # claude | bob | bob-ide
    modo: str | None
    grupos: list[str]
    motivo: str
    reglas_aplicadas: list[str]
    riesgo: str                       # bajo | medio | alto
    senales: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    task_path: str | None = None
    lanzar: str | None = None


# --- Catálogo -----------------------------------------------------------------

def load_catalog(repo: str | None = None, catalog_file: str | None = None,
                 settings: Settings | None = None) -> list[dict]:
    """Catálogo de modos tal como lo da el bridge (`delegate modes`)."""
    if catalog_file:
        data = json.loads(Path(catalog_file).read_text())
    else:
        settings = settings or load_settings()
        if not settings.delegate.exists():
            raise RuntimeError(f"No encuentro {settings.delegate}. Indica el bridge con --bridge-dir "
                               f"o {ENV_BRIDGE_DIR}, o pasa un catálogo con --catalog-file.")
        cmd = [str(settings.delegate), "modes"] + (["--repo", repo] if repo else [])
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise RuntimeError(f"delegate modes falló: {out.stdout[-300:]} {out.stderr[-300:]}")
        data = json.loads(out.stdout)
    return data["modes"]


def mode_entry(catalog: list[dict], slug: str) -> dict | None:
    """Entrada de un modo; si hay varias (sombra), la global gana a la de workspace."""
    found = [m for m in catalog if m.get("slug") == slug]
    if not found:
        return None
    found.sort(key=lambda m: m.get("scope", "").startswith("workspace"))
    return found[0]


def groups_of(entry: dict) -> list[str]:
    if entry.get("scope") == "builtin":
        return list(BUILTIN_FACTS.get(entry["slug"], {}).get("groups", []))
    return list(entry.get("groups") or [])


def registered_checks(repo: str | None, settings: Settings | None = None) -> list[str]:
    """Nombres de checks registrados para el repo en el config.json del bridge (solo lectura)."""
    if not repo:
        return []
    settings = settings or load_settings()
    try:
        cfg = json.loads(settings.bridge_config.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    checks = cfg.get("checks", {})
    return sorted((checks.get(str(Path(repo).resolve())) or checks.get(repo) or {}).keys())


# --- Clasificador ---------------------------------------------------------------

def signals(query: str, files: list[str]) -> set[str]:
    q = norm(query)
    hit = {name for name, pat in SIG.items() if pat.search(q)}
    if any(Path(f).suffix.lower() in DOC_EXT for f in files):
        hit.add("doc_files")
    return hit


def classify(query: str, repo: str | None, files: list[str], catalog: list[dict],
             settings: Settings | None = None) -> Decision:
    settings = settings or load_settings()
    s = signals(query, files)
    q = norm(query)
    extra_mcp = settings.mcp_pattern()
    if extra_mcp and extra_mcp.search(q):
        s.add("mcp_explicit")
    reglas: list[str] = []
    is_extraction = ("extract_verb" in s and ({"doc_noun", "doc_files"} & s)) or \
                    ("doc_files" in s and "extract_target" in s)
    premium = sorted(x for x in s if x.startswith("premium_"))

    def claude(motivo, regla, riesgo="bajo", avisos=None):
        reglas.append(regla)
        return Decision("claude", None, [], motivo, reglas, riesgo, sorted(s), avisos or [])

    # R1 Premium Packages: no delegables. Excepción: extraer texto de un documento
    # que *habla* de COBOL/Java no es modernización, es docling.
    if premium and not (is_extraction and "doc_files" in s):
        reglas.append("R1_premium_no_delegable")
        pk = {"premium_java": "Java Modernization", "premium_devsecops": "DevSecOps",
              "premium_z": "Z", "premium_i": "i"}
        nombres = ", ".join(pk[p] for p in premium)
        return Decision("bob-ide", None, [],
                        f"Requiere Premium Package ({nombres}). Verificado el 1-dic-2026: los "
                        "Premium Packages no llegan a Bob Shell lanzado por el bridge. Hacer en Bob IDE.",
                        reglas, "bajo", sorted(s))

    # R2 MCP explícito: sistemas reales. Escritura -> se queda Claude y pide aprobación.
    if "mcp_explicit" in s and "external_write" in s:
        return claude("La query pide modificar un sistema externo real vía MCP (FileNet/CP4BA/legal hold). "
                      "Bob Shell ejecuta herramientas MCP sin pedir aprobación: no se delega; Claude lo "
                      "propone y el usuario aprueba cada acción.", "R2_mcp_escritura_no_delegable", "alto")

    # R3 Complejo / arquitectura / integración / ambiguo -> Claude. Va antes de la
    # lectura MCP: nombrar FileNet en una query de diseño no es "exigir MCP".
    complex_hits = sorted({"architecture", "integration", "ambiguous"} & s)
    if complex_hits:
        return claude(f"Query compleja ({', '.join(complex_hits)}): requiere criterio, contexto de la "
                      "conversación o definir el contrato antes de delegar.", "R3_compleja_claude")

    # R2b MCP de solo lectura exigido explícitamente -> Bob `ask`, riesgo alto y marcado.
    if "mcp_explicit" in s:
        if not repo:
            return claude("Consulta MCP sin repo: el bridge exige un repo Git limpio.", "R2_mcp_sin_repo")
        read_mode = settings.mcp_read_mode
        entry = mode_entry(catalog, read_mode)
        reglas.append("R2_mcp_lectura_explicito")
        if not entry:
            return claude(f"Consulta MCP de lectura, pero el modo `{read_mode}` no está en el catálogo.",
                          "R2_modo_lectura_ausente")
        return Decision("bob", read_mode, groups_of(entry),
                        "La query exige MCP explícitamente (lectura). Modo `ask`: sin edit, pero con "
                        "`mcp`, que incluye herramientas que borran en sistemas reales. Objetivo limitado "
                        "a lecturas.", reglas, "alto", sorted(s),
                        ["MODO CON MCP: anunciarlo y revisar qué herramientas MCP usó Bob."])

    # R4 Duda o edición trivial -> Claude (delegar cuesta más que hacerlo).
    if ("question" in s and "impl_verb" not in s and not is_extraction) or "trivial" in s:
        return claude("Duda o edición trivial: se resuelve directamente.", "R4_trivial_claude")

    # R5 Extracción de documentos -> Bob docling.
    if is_extraction:
        doc_mode = settings.docling_mode
        entry = mode_entry(catalog, doc_mode)
        if not entry:
            return claude(f"Extracción de documentos, pero el modo `{doc_mode}` no está en el catálogo.",
                          "R5_docling_ausente")
        g = groups_of(entry)
        reglas.append("R5_extraccion_docling")
        avisos = []
        if "mcp" in g:
            avisos.append("El modo docling trae `mcp` en este catálogo: revisar antes de delegar.")
        if entry.get("warning"):
            avisos.append(f"docling definido en el repo: {entry['warning']}")
        if not repo:
            avisos.append("Falta --repo: no se genera task JSON (el bridge exige un repo Git).")
        elif not registered_checks(repo, settings):
            avisos.append("Repo sin checks registrados: el encargo quedará completed_unverified.")
        return Decision("bob", doc_mode, g,
                        "Extraer texto/tablas de documentos: el modo `docling` empaqueta el know-how de "
                        "Docling y no trae `mcp`, así que no toca sistemas externos.",
                        reglas, "medio" if "execute" in g else "bajo", sorted(s), avisos)

    # R6 Implementación acotada y verificable -> modo específico sin mcp.
    if "impl_verb" in s and ("verifiable" in s or "scoped_target" in s):
        if not repo:
            return claude("Implementación acotada, pero sin repo: el bridge necesita un repo Git limpio.",
                          "R6_sin_repo")
        for slug, pat in settings.specific_patterns():
            if not pat.search(q):
                continue
            entry = mode_entry(catalog, slug)
            if not entry:
                continue
            g = groups_of(entry)
            if "mcp" in g or "edit" not in g:
                continue
            reglas.append(f"R6_implementacion_{slug}")
            avisos = []
            if entry.get("unknown_groups"):
                avisos.append(f"Grupos desconocidos {entry['unknown_groups']}: Bob los ignora.")
            if entry.get("warning"):
                avisos.append(entry["warning"])
            if not registered_checks(repo, settings):
                avisos.append("Repo sin checks registrados: el encargo quedará completed_unverified.")
            return Decision("bob", slug, g,
                            f"Implementación acotada con criterio verificable; `{slug}` es el modo "
                            "específico que encaja y no trae `mcp`.", reglas, "medio", sorted(s), avisos)
        # Ningún modo específico encaja. `agent` trae mcp: la regla lo prohíbe.
        return claude("Implementación acotada, pero ningún modo específico sin `mcp` encaja y `agent` trae "
                      "`mcp`. Propuesta al usuario: crear un modo `implementer` con grupos "
                      "[read, edit, execute].", "R6_sin_modo_sin_mcp", "bajo",
                      ["Propuesta de modo nuevo: slug implementer, groups [read, edit, execute]."])

    # R7 Por defecto: Claude.
    return claude("Sin señales suficientes de una tarea delimitada y verificable: se la queda Claude.",
                  "R7_defecto_claude")


# --- Task JSON ----------------------------------------------------------------

def build_task(decision: Decision, query: str, repo: str, files: list[str],
               settings: Settings | None = None) -> dict:
    settings = settings or load_settings()
    checks = registered_checks(repo, settings)
    task = {"repo": str(Path(repo).resolve()), "mode": decision.modo,
            **settings.limits_for(decision.modo), "checks": checks}
    rel = [str(Path(f)) for f in files]
    if decision.modo == settings.docling_mode and "R5_extraccion_docling" in decision.reglas_aplicadas:
        task["objective"] = (
            f"{query.strip()}\n\nDocumentos de entrada: {', '.join(rel) if rel else 'los del repositorio'}. "
            "Usa Docling (ya instalado: comando `docling` y paquete Python). Para cada documento "
            "escribe `extracted/<nombre>.md` con el texto en Markdown y, si tiene tablas, "
            "`extracted/<nombre>.tables.json` con cada tabla como lista de filas. "
            "Escribe también `extracted/SUMMARY.md` con, por documento: número de páginas o "
            "diapositivas, número de tablas y cualquier incidencia.")
        task["acceptance"] = (
            "Existe un .md por documento de entrada con todo su texto, y un .tables.json por cada "
            "documento con tablas, con las mismas filas y columnas que el original. No modifiques ni "
            "borres los documentos de entrada. No instales paquetes. No uses red. Solo escribe dentro de extracted/.")
        task["context"] = ("Encargo generado por el router Claude->Bob (regla R5_extraccion_docling). "
                           "Claude revisará el patch y comparará el resultado con su propia extracción.")
    else:
        task["objective"] = query.strip()
        task["acceptance"] = ("Cambio mínimo y acotado al objetivo; tests que lo cubran; no toques "
                              "archivos ajenos al objetivo. Resume qué cambiaste y cómo verificarlo.")
        task["context"] = (f"Encargo generado por el router Claude->Bob ({', '.join(decision.reglas_aplicadas)}). "
                           + (f"Archivos relevantes: {', '.join(rel)}." if rel else ""))
    if "R2_mcp_lectura_explicito" in decision.reglas_aplicadas:
        task["acceptance"] = "Solo lecturas. No crees, modifiques ni borres nada en ningún sistema."
    return task


_UNSET = object()


def route(query: str, repo: str | None = None, files: list[str] | None = None, *,
          catalog: list[dict] | None = None, catalog_file: str | None = None,
          write_task: bool = True, log_path=_UNSET, tasks_dir: Path | None = None,
          settings: Settings | None = None) -> Decision:
    """Clasifica, escribe el task JSON si procede y registra la decisión.

    `log_path=None` desactiva el log; sin indicarlo se usa el de la configuración."""
    settings = settings or load_settings()
    files = files or []
    if log_path is _UNSET:
        log_path = settings.log_path
    tasks_dir = Path(tasks_dir) if tasks_dir else settings.tasks_dir
    if catalog is None:
        catalog = load_catalog(repo, catalog_file, settings)
    d = classify(query, repo, files, catalog, settings)
    if d.destino == "bob" and repo and write_task:
        task = build_task(d, query, repo, files, settings)
        tasks_dir.mkdir(parents=True, exist_ok=True)
        name = f"router-{d.modo}-{dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}.json"
        path = tasks_dir / name
        path.write_text(json.dumps(task, ensure_ascii=False, indent=2) + "\n")
        d.task_path = str(path)
        d.lanzar = f"{settings.delegate} run {path}"
    if log_path:
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                 "query": query, "repo": repo, "files": files, **asdict(d)}
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return d


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bob-router", description="Router explícito Claude -> IBM Bob")
    p.add_argument("query", nargs="?", help="Petición a clasificar")
    p.add_argument("--repo", help="Repositorio Git sobre el que trabajaría Bob")
    p.add_argument("--files", nargs="*", default=[], help="Archivos relevantes para la query")
    p.add_argument("--catalog-file", help="JSON de `delegate modes` ya capturado (sin bridge)")
    p.add_argument("--config", help=f"Archivo de configuración (por defecto {DEFAULT_CONFIG})")
    p.add_argument("--bridge-dir", help=f"Carpeta del bridge (o {ENV_BRIDGE_DIR})")
    p.add_argument("--log", help=f"Log de decisiones JSONL (o {ENV_LOG})")
    p.add_argument("--bob-mcp-config", help="mcp.json de Bob: añade los nombres de sus servidores "
                   "como sistemas MCP (solo nombres, nunca credenciales)")
    p.add_argument("--show-config", action="store_true",
                   help="Muestra la configuración efectiva (modos, sistemas MCP, topes) y sale")
    p.add_argument("--dry-run", action="store_true", help="No escribe el task JSON")
    p.add_argument("--no-log", action="store_true", help="No registra la decisión")
    a = p.parse_args(argv)
    settings = load_settings(a.config, a.bridge_dir, a.log, a.bob_mcp_config)
    if a.show_config:
        print(json.dumps(settings.as_dict(), ensure_ascii=False, indent=2))
        return 0
    if not a.query:
        p.error("falta la petición (o usa --show-config)")
    d = route(a.query, a.repo, a.files, catalog_file=a.catalog_file, settings=settings,
              write_task=not a.dry_run, log_path=None if a.no_log else settings.log_path)
    print(json.dumps(asdict(d), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
