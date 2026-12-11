---
description: Decide con bob-router si una tarea la hace Claude, Bob Shell o Bob IDE
argument-hint: <petición>
---

Ejecuta el router sobre esta petición, sin lanzar nada:

```bash
bob-router "$ARGUMENTS" --repo "$(git rev-parse --show-toplevel 2>/dev/null || pwd)" --dry-run --no-log
```

Si el directorio actual no es un repo Git, quita `--repo`.

Responde en pocas líneas:
- el destino;
- el modo y sus grupos;
- la regla que decidió y el motivo;
- el riesgo y los avisos.

Si el destino es `bob`, di qué topes llevaría el encargo y pregunta si quiere generarlo y lanzarlo. No lances nada sin su sí.
