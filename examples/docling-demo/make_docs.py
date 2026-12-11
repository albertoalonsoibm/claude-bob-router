"""Genera los documentos sintéticos de la demo docling y su verdad de referencia.

Todo el contenido es inventado (empresa ficticia «Lumen Ferrovial Demo»); no hay
datos personales. Uso:  python3 make_docs.py <carpeta_destino>
Escribe <destino>/docs/{informe-trimestral.pdf, inventario-almacen.docx, kickoff-proyecto.pptx}
y ground_truth.json junto a este script.
"""
import json
import subprocess
import sys
from pathlib import Path

from docx import Document
from pptx import Presentation
from pptx.util import Inches

HERE = Path(__file__).resolve().parent

INFORME = {
    "title": "Informe trimestral Q3 2026 — Lumen Ferrovial Demo",
    "paragraphs": [
        "Este informe resume la actividad del tercer trimestre de una empresa ficticia creada para pruebas de extracción de documentos.",
        "Los ingresos crecieron un 12 % respecto al trimestre anterior, impulsados por la línea de mantenimiento predictivo.",
        "El margen operativo se mantuvo estable gracias a la renegociación de contratos de energía.",
    ],
    "table": [["Línea de negocio", "Q2 2026 (k€)", "Q3 2026 (k€)", "Variación"],
              ["Mantenimiento predictivo", "1.240", "1.515", "+22,2 %"],
              ["Señalización", "860", "874", "+1,6 %"],
              ["Consultoría", "410", "392", "-4,4 %"],
              ["Total", "2.510", "2.781", "+10,8 %"]],
    "closing": "Próximos pasos: ampliar el piloto de sensores a dos depósitos adicionales antes de fin de año.",
}

INVENTARIO = {
    "title": "Inventario de almacén — Depósito Norte",
    "paragraphs": ["Recuento físico realizado el 30 de septiembre de 2026. Unidades en existencias y punto de pedido."],
    "table": [["Código", "Descripción", "Unidades", "Punto de pedido", "Ubicación"],
              ["SEN-001", "Sensor de vibración triaxial", "148", "50", "A-01"],
              ["SEN-014", "Sensor de temperatura de rodamiento", "73", "40", "A-03"],
              ["CAB-220", "Cable apantallado 4x0,5 mm (rollo 100 m)", "12", "10", "B-07"],
              ["GW-003", "Pasarela LoRaWAN exterior", "9", "6", "C-02"],
              ["BAT-090", "Batería de litio 3,6 V", "410", "200", "A-05"]],
    "closing": "Las referencias GW-003 y CAB-220 están cerca del punto de pedido.",
}

KICKOFF = {
    "slides": [
        {"title": "Kick-off: piloto de mantenimiento predictivo",
         "bullets": ["Cliente interno: Operaciones Norte", "Duración: 12 semanas", "Patrocinador: Dirección de Ingeniería"]},
        {"title": "Objetivos",
         "bullets": ["Reducir averías no planificadas un 15 %", "Validar la telemetría en 40 bogies", "Definir el modelo de alertas"]},
        {"title": "Calendario",
         "table": [["Fase", "Semanas", "Entregable"],
                   ["Instalación", "1-3", "Sensores montados"],
                   ["Recogida de datos", "4-9", "Dataset etiquetado"],
                   ["Evaluación", "10-12", "Informe de resultados"]]},
    ]
}


def make_docx(spec, path):
    doc = Document()
    doc.add_heading(spec["title"], level=1)
    for p in spec["paragraphs"]:
        doc.add_paragraph(p)
    rows = spec["table"]
    t = doc.add_table(rows=len(rows), cols=len(rows[0]))
    t.style = "Table Grid"
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            t.cell(i, j).text = cell
    doc.add_paragraph(spec["closing"])
    doc.save(path)


def make_pptx(spec, path):
    prs = Presentation()
    for s in spec["slides"]:
        if "bullets" in s:
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = s["title"]
            body = slide.placeholders[1].text_frame
            body.text = s["bullets"][0]
            for b in s["bullets"][1:]:
                body.add_paragraph().text = b
        else:
            slide = prs.slides.add_slide(prs.slide_layouts[5])
            slide.shapes.title.text = s["title"]
            rows = s["table"]
            shape = slide.shapes.add_table(len(rows), len(rows[0]), Inches(0.8), Inches(1.8),
                                           Inches(8.4), Inches(2.4))
            for i, row in enumerate(rows):
                for j, cell in enumerate(row):
                    shape.table.cell(i, j).text = cell
    prs.save(path)


def main(dest):
    docs = Path(dest) / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    tmp = HERE / "_build"
    tmp.mkdir(exist_ok=True)
    make_docx(INFORME, tmp / "informe-trimestral.docx")
    subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(docs),
                    str(tmp / "informe-trimestral.docx")], check=True, capture_output=True)
    make_docx(INVENTARIO, docs / "inventario-almacen.docx")
    make_pptx(KICKOFF, docs / "kickoff-proyecto.pptx")
    truth = {
        "informe-trimestral.pdf": {"texts": [INFORME["title"], *INFORME["paragraphs"], INFORME["closing"]],
                                   "tables": [INFORME["table"]]},
        "inventario-almacen.docx": {"texts": [INVENTARIO["title"], *INVENTARIO["paragraphs"], INVENTARIO["closing"]],
                                    "tables": [INVENTARIO["table"]]},
        "kickoff-proyecto.pptx": {"texts": [x for s in KICKOFF["slides"] for x in [s["title"], *s.get("bullets", [])]],
                                  "tables": [s["table"] for s in KICKOFF["slides"] if "table" in s]},
    }
    (HERE / "ground_truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main(sys.argv[1])
