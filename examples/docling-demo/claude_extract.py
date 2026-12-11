"""Extracción directa (lado Claude) con la misma especificación que el encargo de Bob.

Uso: python3 claude_extract.py <carpeta_docs> <carpeta_salida>
Escribe <nombre>.md, <nombre>.tables.json y SUMMARY.md.
"""
import json
import sys
import time
from pathlib import Path

from docling.document_converter import DocumentConverter


def main(src, out):
    src, out = Path(src), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    conv = DocumentConverter()
    summary = ["# Resumen de extracción (Claude directo)", ""]
    for f in sorted(src.iterdir()):
        if f.name.startswith("."):
            continue
        t0 = time.perf_counter()
        doc = conv.convert(f).document
        (out / f"{f.name}.md").write_text(doc.export_to_markdown())
        tables = []
        for t in doc.tables:
            df = t.export_to_dataframe(doc=doc)
            tables.append([list(map(str, df.columns))] + df.astype(str).values.tolist())
        if tables:
            (out / f"{f.name}.tables.json").write_text(json.dumps(tables, ensure_ascii=False, indent=2))
        pages = len(doc.pages) if doc.pages else "n/d"
        summary.append(f"- {f.name}: páginas/diapositivas {pages}, tablas {len(tables)}, "
                       f"{time.perf_counter() - t0:.1f} s")
    (out / "SUMMARY.md").write_text("\n".join(summary) + "\n")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
