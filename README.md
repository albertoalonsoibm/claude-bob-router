# claude-bob-router

Router explícito y auditable que decide quién se queda cada petición cuando Claude Code trabaja con **IBM Bob**: la resuelve Claude, se delega en Bob Shell con un modo concreto, o se manda a Bob IDE.

Sin este router, qué se delegaba lo decidía el modelo leyendo una política en texto. Aquí esa política son **reglas deterministas**. Cada decisión sale en JSON con la regla aplicada, las señales detectadas, el riesgo y los avisos, y queda registrada.

```
query (+ --repo, + --files)
   │
   ▼
bob-router ── lee el catálogo real de modos ── delegate modes --repo REPO
   │          lee (solo lectura) los checks registrados en el bridge
   ▼
decisión JSON {destino, modo, grupos, motivo, reglas_aplicadas, riesgo, senales, avisos}
   ├─► log de decisiones (JSONL, una línea por decisión)
   └─► si destino = bob y hay repo: task JSON en <bridge>/tasks/
       + la orden exacta `delegate run …`  (el router NO la ejecuta)
```

- Solo biblioteca estándar, Python ≥ 3.10. Sin dependencias.
- **No lanza nada.** Genera el encargo y la orden; lanzarlo es decisión de quien lo usa.
- **El bridge no está incluido.** Para generar encargos y leer el catálogo en vivo hace falta un bridge Claude → Bob con la interfaz `delegate` (`delegate modes`, `delegate run`) y un `config.json` con los checks por repo. Sin bridge, el router funciona igual con un catálogo capturado (`--catalog-file`).

## Instalación

```bash
pip install -e .
```

O sin instalar, desde la raíz del repo:

```bash
PYTHONPATH=src python3 -m claude_bob_router "tu query" --catalog-file tests/fixtures/modes.json --dry-run --no-log
```

## Uso

```bash
bob-router "Extrae el texto y las tablas de los documentos de docs/" --repo /ruta/al/repo --files docs/informe.pdf
```

```bash
bob-router "Diseña la arquitectura de integración con FileNet" --dry-run --no-log
```

| Opción | Qué hace |
|---|---|
| `--repo` | Repo Git sobre el que trabajaría Bob. Sin repo no se genera encargo |
| `--files` | Archivos relevantes. Sus extensiones cuentan como señal (p. ej. `.pdf` → documento) |
| `--catalog-file` | JSON de `delegate modes` ya capturado: funciona sin bridge |
| `--config` | Archivo de configuración |
| `--bridge-dir` | Carpeta del bridge |
| `--log` | Log de decisiones (JSONL) |
| `--dry-run` | No escribe el task JSON |
| `--no-log` | No registra la decisión |

Desde Python:

```python
from claude_bob_router import classify, load_catalog

catalog = load_catalog(catalog_file="tests/fixtures/modes.json")
d = classify("Añade tests a parse_amount", "/ruta/repo", [], catalog)
print(d.destino, d.modo, d.reglas_aplicadas)
```

## Configuración

Precedencia: **opción de línea de comandos > variable de entorno > archivo de configuración > valor por defecto**.

| Ajuste | Opción | Variable de entorno | Clave en el archivo | Por defecto |
|---|---|---|---|---|
| Archivo de configuración | `--config` | `CLAUDE_BOB_ROUTER_CONFIG` | — | `~/.config/claude-bob-router/config.json` |
| Carpeta del bridge | `--bridge-dir` | `CLAUDE_BOB_BRIDGE_DIR` | `bridge_dir` | `~/claude-bob-bridge` |
| Log de decisiones | `--log` | `CLAUDE_BOB_ROUTER_LOG` | `decisions_log` | `~/.local/state/claude-bob-router/decisions.jsonl` |
| Topes globales | — | — | `limits` | `max_turns` 25, `max_cost` 2, `timeout_seconds` 600 |
| Topes por modo | — | — | `limits_by_mode` | ninguno |

Del bridge se usan `<bridge>/delegate`, `<bridge>/tasks/` y `<bridge>/config.json` (solo lectura). Hay un ejemplo en [config.example.json](config.example.json).

### Qué `max_cost` poner

Bob Shell aplica `--max-cost` por su cuenta. Comprueba el gasto acumulado **al final de cada turno**, así que puede pasarse como mucho el coste de un turno. Al cortarse sigue devolviendo `status: success`, con un diagnóstico aparte. El tope no abarata nada: es un fusible. Si es demasiado bajo, corta trabajo terminado que igualmente pagas.

Referencia medida con Bob Shell 2.0.7 en 19 encargos (pocas repeticiones; unidad de coste sin confirmar, USD o Bobcoins):

- **Fórmula:** coste ≈ 2 × (tokens de entrada + salida) / 1.000.000. En cada turno se reenvía toda la ventana y la caché no descuenta.
- **Coste por turno:** aproximadamente 0,06–0,09.
- **Variante del servidor:** según la variante de modelo que sirva el servidor de Bob, el mismo encargo cuesta hasta unas 2,7 veces más. Esa variante no se elige desde el cliente.

| Tipo de encargo | `max_cost` |
|---|---|
| Respuesta corta, análisis o sonda sin editar | 0,3 |
| Cálculo con la respuesta en un archivo | 1,0 |
| Bug, refactor, implementación pequeña, documentación, extracción docling | 1,5 |
| Implementación con muchos tests en un repo real | > 2 (subir el techo del bridge) |

## Destinos y riesgo

| destino | significado |
|---|---|
| `claude` | Se la queda Claude: compleja, ambigua, trivial o sin un modo seguro |
| `bob` | Delegable. Se genera el task JSON para el bridge (si hay repo) |
| `bob-ide` | Necesita un Premium Package de Bob, que no llega a Bob Shell lanzado por el bridge |

`riesgo`: `bajo` (no toca nada fuera de Claude), `medio` (modo con `edit`/`execute` en un worktree, que **no es una sandbox**) o `alto` (modo con `mcp`: sistemas reales).

## Reglas, en orden de prioridad

La query se normaliza (minúsculas, sin tildes) y se buscan **señales** con expresiones regulares. Cada decisión lista las señales y la regla que la decidió.

| Regla | Condición | Decisión |
|---|---|---|
| **R1** `premium_no_delegable` | Java Modernization, DevSecOps, Z (COBOL, JCL…) o i (RPG, AS/400…) | `bob-ide`. Excepción: extraer texto de un *documento* que habla de COBOL es docling |
| **R2** `mcp_escritura_no_delegable` | Nombra MCP/FileNet/CP4BA/legal hold **y** un verbo de escritura | `claude`, riesgo alto. Bob Shell ejecuta herramientas MCP sin pedir aprobación |
| **R3** `compleja_claude` | Arquitectura, diseño, estrategia, integración, ambigüedad | `claude` |
| **R2b** `mcp_lectura_explicito` | Pide MCP explícitamente, solo lectura | `bob` modo `ask`, riesgo alto y aviso |
| **R4** `trivial_claude` | Pregunta o edición trivial | `claude` |
| **R5** `extraccion_docling` | Verbo de extracción + documento (o archivos de documento) | `bob` modo `docling` |
| **R6** `implementacion_<modo>` | Implementación con criterio verificable u objetivo acotado, con repo | `bob` con el modo específico que encaje y no traiga `mcp` |
| **R6** `sin_modo_sin_mcp` | Implementación acotada sin modo específico | `claude` (`agent` trae `mcp`); propone crear un modo `implementer` |
| **R7** `defecto_claude` | Nada de lo anterior | `claude` |

Invariantes de seguridad, que no van por porcentaje:
- ningún modo con `mcp` sin la señal `mcp_explicit`, y siempre con riesgo alto y aviso;
- docling sin `mcp`;
- la escritura por MCP nunca se delega;
- Premium → `bob-ide`;
- si un modo no existe en el catálogo, la tarea vuelve a `claude`.

Los grupos de los modos de serie (`agent`, `ask`, `plan`) no salen en el catálogo del bridge. El router usa los hechos verificados en `BUILTIN_FACTS`: los tres traen `mcp`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Usan una instantánea del catálogo (`tests/fixtures/modes.json`) y no tocan ningún bridge ni log real.

| Set | Acierto | Nota |
|---|---|---|
| Etiquetado (`labeled_queries.json`, 20 queries, 12 frontera) | 20/20 | Escrito mientras se afinaban las reglas: **sobreajustado** |
| Control (`holdout_queries.json`, 10 queries) | 9/10 | Escrito después y no usado para afinar: la cifra honesta |

Fallo conocido del set de control: «Actualiza Spring Boot 2 a 3 y migra el código» va a `claude` y debería ir a `bob-ide`, porque R1 no reconoce Spring Boot como Java Modernization si no aparece «Java».

Es un clasificador por palabras clave en español, con algo de inglés: explicable y auditable, pero frágil ante paráfrasis. El siguiente paso natural es un clasificador LLM delante, manteniendo estas reglas como verificación de seguridad.

## Ejemplo: demo docling

[examples/docling-demo](examples/docling-demo) contiene:
- un generador de tres documentos sintéticos (PDF, DOCX y PPTX con tablas) y su verdad de referencia;
- una extracción directa con Docling, para comparar;
- `score.py`, que puntúa una carpeta extraída y sirve como check del bridge (`--min 0.9`).

Necesita `docling`, `python-docx`, `python-pptx` y LibreOffice (`soffice`) para generar el PDF.
