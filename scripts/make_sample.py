"""Generate the packaged two-page report, using only fictional sales figures."""

from pathlib import Path

from reportlab.pdfgen.canvas import Canvas


def main() -> None:
    """Regenerate the sample deterministically with the locked reportlab version."""
    dest = Path(__file__).resolve().parents[1] / "src/pdf_catalog_worker/sales.pdf"
    pdf = Canvas(str(dest), pagesize=(612, 792), invariant=1)
    pdf.setTitle("Orchard quarterly sales")
    pdf.setAuthor("Query Farm")
    for quarter, counts in [("Q1", [12, 8, 5]), ("Q2", [17, 9, 6])]:
        pdf.setFont("Helvetica-Bold", 21)
        pdf.drawString(60, 704, f"Orchard sales / {quarter}")
        pdf.setFont("Helvetica", 12)
        pdf.drawString(60, 660, "Wholesale orders for the farm shop. All prices are in US dollars.")
        pdf.grid([60, 245, 350, 514], [616, 580, 544, 508, 472])
        for i, row in enumerate(
            [
                ("Product", "Units", "Unit price"),
                ("Apples", str(counts[0]), "3.50"),
                ("Pears", str(counts[1]), "4.00"),
                ("Plums", str(counts[2]), "5.25"),
            ]
        ):
            pdf.setFont("Helvetica" if i else "Helvetica-Bold", 12)
            for x, value in zip([72, 257, 362], row, strict=True):
                pdf.drawString(x, 593 - 36 * i, value)
        pdf.drawString(60, 420, "Returns are excluded from these quantities.")
        pdf.drawString(60, 70, "Report type: Fictional sales example")
        pdf.showPage()
    pdf.save()


if __name__ == "__main__":
    main()
