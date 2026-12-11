# Demo docling

Tres documentos sintéticos de una empresa ficticia, sin datos reales, para probar la rama de extracción del router (regla R5).

```bash
python3 make_docs.py /ruta/al/repo-demo
```

Escribe `docs/informe-trimestral.pdf`, `docs/inventario-almacen.docx` y `docs/kickoff-proyecto.pptx` en la carpeta indicada, y `ground_truth.json` junto al script. Necesita `python-docx`, `python-pptx` y `soffice` (LibreOffice). `ground_truth.json` ya viene incluido.

```bash
python3 claude_extract.py /ruta/al/repo-demo/docs out
```

Extracción directa con Docling, con la misma especificación que el encargo del router: `.md`, `.tables.json` y `SUMMARY.md`.

```bash
python3 score.py out --min 0.9
```

Puntúa contra `ground_truth.json`:
- texto: fracción de frases presentes;
- tablas: fracción de celdas en su fila y columna.

Con `--min` sale con código 1 si algún documento baja del umbral, así que sirve como check registrado en el bridge.
