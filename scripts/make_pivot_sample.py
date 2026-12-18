"""Generate a deterministic fictional pivot table with genuinely merged PDF cells."""

from pathlib import Path

from reportlab.pdfgen.canvas import Canvas


def main() -> None:
    """Group quarterly sales by year and region, with totals on both axes."""
    path = Path(__file__).resolve().parents[1] / "examples/pivot.pdf"
    pdf = Canvas(str(path), pagesize=(660, 460), invariant=1)
    pdf.setTitle("Quarterly shipments")
    pdf.setAuthor("Query Farm")
    pdf.setFont("Helvetica-Bold", 21)
    pdf.drawString(36, 410, "Quarterly shipments")
    pdf.setFont("Helvetica", 11)
    pdf.drawString(36, 388, "Cases shipped in the first half of each year, by sales region and product")
    x = [36, 119, 205, 280, 355, 430, 505, 624]
    y = [362 - 32 * i for i in range(10)]
    pdf.setFillColorRGB(0.89, 0.94, 0.96)
    for i in (0, 1, 4, 7, 8):
        pdf.rect(x[0], y[i + 1], x[-1] - x[0], 32, fill=1, stroke=0)
    pdf.setStrokeColorRGB(0.28, 0.39, 0.45)
    pdf.setFillColorRGB(0.08, 0.18, 0.24)
    for i, left in enumerate(x):
        pdf.line(left, y[1 if i in (3, 5) else 0], left, y[-1])
    for i, top in enumerate(y):
        if i == 1:
            pdf.line(x[2], top, x[6], top)
        else:
            pdf.line(x[1 if i in (3, 6) else 0], top, x[-1], top)
    pdf.setFont("Helvetica-Bold", 11)
    for i, label in [(0, "Region"), (1, "Product"), (6, "Grand total")]:
        pdf.drawString(x[i] + 10, y[1] - 4, label)
    for i, year in [(2, "2024"), (4, "2025")]:
        pdf.drawCentredString(x[i + 1], y[0] - 20, year)
        for j, quarter in enumerate(("Q1", "Q2")):
            pdf.drawRightString(x[i + j + 1] - 10, y[1] - 20, quarter)
    rows = [
        ("North", "Apples", 10, 12, 14, 16, 52),
        ("", "Pears", 5, 6, 7, 8, 26),
        ("North total", "", 15, 18, 21, 24, 78),
        ("South", "Apples", 20, 22, 24, 26, 92),
        ("", "Pears", 8, 9, 10, 11, 38),
        ("South total", "", 28, 31, 34, 37, 130),
        ("Grand total", "", 43, 49, 55, 61, 208),
    ]
    for i, (region, product, *amounts) in enumerate(rows, 2):
        pdf.setFont("Helvetica" if product else "Helvetica-Bold", 11)
        pdf.drawString(x[0] + 10, y[i] - (36 if region and product else 20), region)
        pdf.drawString(x[1] + 10, y[i] - 20, product)
        for j, amount in enumerate(amounts, 3):
            pdf.drawRightString(x[j] - 10, y[i] - 20, str(amount))
    pdf.setFont("Helvetica", 10)
    pdf.drawString(36, 40, "Fictional sales figures for the Query Farm PDF catalog example.")
    pdf.showPage()
    pdf.save()


if __name__ == "__main__":
    main()
