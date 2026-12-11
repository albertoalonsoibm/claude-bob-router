"""Puntúa una carpeta de extracción contra ground_truth.json.

Texto: fracción de frases de referencia presentes en el .md (espacios normalizados).
Tablas: fracción de celdas de referencia que aparecen en la misma fila y columna de
alguna tabla extraída del documento (tolerante a que la cabecera vaya o no aparte).

Uso: python3 score.py <carpeta_extraida> [--json]
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def n(s):
    # Docling normaliza rayas tipográficas a guion: no es pérdida de contenido.
    s = str(s).replace("\u2014", "-").replace("\u2013", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def find_file(folder, docname, suffix):
    stem = Path(docname).stem
    for cand in (f"{docname}{suffix}", f"{stem}{suffix}"):
        if (folder / cand).exists():
            return folder / cand
    return None


def as_tables(data):
    """Acepta lista de tablas, una tabla suelta o {'tables': [...]}/{nombre: tabla}."""
    if isinstance(data, dict):
        data = data.get("tables", list(data.values()))
    if data and isinstance(data[0], list) and data[0] and not isinstance(data[0][0], list):
        data = [data]
    out = []
    for t in data:
        if isinstance(t, dict):
            t = t.get("rows") or t.get("data") or []
            if t and isinstance(t[0], dict):
                t = [list(t[0].keys())] + [list(r.values()) for r in t]
        out.append([[n(c) for c in row] for row in t])
    return out


def table_score(truth, got):
    best = 0.0
    for g in got:
        for offset in (0, 1, -1):   # cabecera incluida o no
            hits = total = 0
            for i, row in enumerate(truth):
                for j, cell in enumerate(row):
                    total += 1
                    gi = i + offset
                    if 0 <= gi < len(g) and j < len(g[gi]) and g[gi][j] == n(cell):
                        hits += 1
            best = max(best, hits / total)
    return best


def score(folder):
    folder = Path(folder)
    truth = json.loads((HERE / "ground_truth.json").read_text())
    res = {}
    for doc, t in truth.items():
        md = find_file(folder, doc, ".md")
        text = n(md.read_text()) if md else ""
        txt = sum(n(s) in text for s in t["texts"]) / len(t["texts"])
        tj = find_file(folder, doc, ".tables.json")
        got = as_tables(json.loads(tj.read_text())) if tj else []
        tab = sum(table_score(tt, got) for tt in t["tables"]) / len(t["tables"])
        res[doc] = {"md": bool(md), "tables_json": bool(tj), "texto": round(txt, 3),
                    "tablas": round(tab, 3)}
    return res


if __name__ == "__main__":
    r = score(sys.argv[1])
    if "--min" in sys.argv:   # modo check: exit 1 si algún documento queda por debajo
        m = float(sys.argv[sys.argv.index("--min") + 1])
        bad = [d for d, v in r.items() if v["texto"] < m or v["tablas"] < m]
        print(json.dumps(r, ensure_ascii=False))
        sys.exit(1 if bad else 0)
    if "--json" in sys.argv:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        for d, v in r.items():
            print(f"{d:28} md={v['md']!s:5} tablas.json={v['tables_json']!s:5} texto={v['texto']:.0%} tablas={v['tablas']:.0%}")
