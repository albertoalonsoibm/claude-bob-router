---
name: bob-router
description: Decide con reglas explícitas si una tarea la resuelve Claude, se delega en IBM Bob (Bob Shell, con un modo concreto) o hay que hacerla en Bob IDE, y prepara el encargo para el bridge. Úsala antes de delegar cualquier tarea en Bob, cuando el usuario pregunte si algo se puede o conviene delegar en Bob, o cuando pida extraer texto o tablas de documentos con Docling.
---

# bob-router

`bob-router` es un clasificador por reglas (R1–R7). Para una petición devuelve un JSON con:
- `destino`: `claude`, `bob` o `bob-ide`;
- `modo` de Bob y sus `grupos`;
- `riesgo` y `avisos`;
- `reglas_aplicadas`, `senales` y `motivo`;
- si el destino es Bob y hay repo, `task_path` (el encargo generado) y `lanzar` (la orden para ejecutarlo).

El router **no ejecuta nada**.

## Pasos

1. Comprueba que está instalado: `bob-router --help`. Si no, dile al usuario cómo instalarlo (README del repo `claude-bob-router`) y para.
2. Ejecuta el router con la petición del usuario tal cual, el repo de trabajo y los archivos relevantes:

   ```bash
   bob-router "<petición del usuario>" --repo "$(git rev-parse --show-toplevel)" --files <archivos>
   ```

   - Usa `--dry-run` si solo quieres la decisión, sin escribir el encargo.
   - Sin repo Git, omite `--repo`: el router decide igual, pero no genera encargo.
3. Lee el JSON y actúa según `destino`:
   - **`claude`:** resuelve tú la tarea. Cuenta en una línea qué regla decidió y por qué.
   - **`bob-ide`:** necesita un Premium Package de Bob, que no llega a Bob Shell. Díselo al usuario para que la haga en Bob IDE.
   - **`bob`:** antes de lanzar nada, anuncia en una línea qué delegas, en qué modo, con qué grupos, sobre qué repo y con qué topes (`max_turns`, `max_cost`). Lee de `task_path` el objetivo y la aceptación y resúmelos. **Pide confirmación al usuario**, porque lanzar el encargo gasta su presupuesto de Bob. Solo con su sí, ejecuta la orden de `lanzar`.
4. Si `riesgo` es `alto` o hay `avisos`, muéstralos tal cual antes de pedir confirmación. Un modo con `mcp` puede actuar sobre sistemas reales sin pedir aprobación.
5. Al terminar un encargo, informa del estado, del coste (`bob_cost`), de los archivos del patch y del resultado de los checks. Un `status: success` de Bob no basta: revisa el patch.

## Reglas que no se saltan

- **No toques la API key de Bob:** no la leas, no la imprimas y no la pongas en un comando. La carga el bridge (Llavero de macOS o su `.env`). Si falta o está caducada, `delegate doctor` lo dice; renovarla lo hace el usuario.
- **No lances un encargo sin la confirmación del usuario**, y no reintentes uno fallido por tu cuenta.
- **No edites la configuración del bridge** para sortear topes o checks.
- **Escribir en sistemas externos por MCP nunca se delega:** el router ya lo manda a `claude`.
