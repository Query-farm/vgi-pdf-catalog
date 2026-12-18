"""Generate fictional, reproducible PDFs for the record extraction walkthrough."""

from pathlib import Path

from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[1] / "examples"


def directory(path: Path) -> None:
    """Create three labeled employee blocks, one continuing across a page break."""
    pdf = Canvas(str(path), pagesize=(612, 792), invariant=1)
    pdf.setTitle("Employee directory")
    pdf.setAuthor("Query Farm")
    for page, blocks in enumerate(
        [
            [
                ["Employee ID: 00102", "Name: Alice Johnson", "Department: Engineering", "Annual salary: $125,000"],
                ["Employee ID: 00103", "Name: Robert Smith"],
            ],
            [
                ["Department: Finance", "Annual salary: $118,000"],
                ["Employee ID: 00104", "Name: Sam Green", "Department: Engineering", "Annual salary: $131,000"],
            ],
        ],
        1,
    ):
        heading(pdf, "Employee directory", page)
        for top, lines in zip((650, 410), blocks, strict=True):
            for i, line in enumerate(lines):
                pdf.drawString(55, top - 29 * i, line)
        pdf.showPage()
    pdf.save()


def heading(pdf: Canvas, title: str, page: int) -> None:
    """Use the same running header and footer without additional field labels."""
    pdf.setFillColorRGB(0.06, 0.18, 0.27)
    pdf.setFont("Helvetica-Bold", 21)
    pdf.drawString(54, 728, title)
    pdf.setStrokeColorRGB(0.16, 0.43, 0.47)
    pdf.line(54, 706, 558, 706)
    pdf.setFont("Helvetica", 10)
    pdf.drawString(54, 36, "Fictional example   /   Query Farm")
    pdf.drawRightString(558, 36, str(page))
    pdf.setFont("Helvetica", 13)


def invoices(path: Path, *, bad_total: bool = False) -> None:
    """Create same-page and multi-page invoices with a repeated table header."""
    pdf = Canvas(str(path), pagesize=(612, 792), invariant=1)
    pdf.setTitle("Produce invoices")
    pdf.setAuthor("Query Farm")

    def block(y: int, number: str, supplier: str, items: list[tuple[str, str, str]], total: str) -> None:
        if number:
            pdf.drawString(54, y, "Invoice number: " + number)
            pdf.drawString(54, y - 24, "Supplier: " + supplier)
        else:
            pdf.drawString(54, y, "Line items continued")
        lines = [("Description", "Quantity", "Unit price"), *items]
        pdf.grid([54, 298, 410, 558], [y - 48 - 28 * i for i in range(len(lines) + 1)])
        for i, line in enumerate(lines):
            for x, value in zip((64, 308, 420), line, strict=True):
                pdf.drawString(x, y - 67 - 28 * i, value)
        if total:
            pdf.drawString(54, y - 83 - 28 * len(lines), "Invoice total: " + total)

    heading(pdf, "Produce invoices", 1)
    block(665, "00072", "Hill Farm", [("Apples", "3", "$4.50"), ("Pears", "2", "$5.00")], "$23.50")
    block(385, "00073", "River Orchard", [("Peaches", "4", "$2.25")], "$9.00")
    pdf.showPage()
    heading(pdf, "Produce invoices", 2)
    block(665, "00074", "Hill Farm", [("Apples", "6", "$4.50")], "")
    pdf.showPage()
    heading(pdf, "Produce invoices", 3)
    block(665, "", "", [("Plums", "3", "$3.00")], "$36.01" if bad_total else "$36.00")
    pdf.showPage()
    pdf.save()


def shipments(path: Path) -> None:
    """Repeat a local package identifier under two distinct shipments."""
    pdf = Canvas(str(path), pagesize=(612, 792), invariant=1)
    pdf.setTitle("Shipment manifest")
    pdf.setAuthor("Query Farm")
    heading(pdf, "Shipment manifest", 1)
    for top, shipment, destination, weights in [(660, "S-1", "West", [2, 3]), (410, "S-2", "East", [4])]:
        pdf.drawString(54, top, "Shipment ID: " + shipment)
        pdf.drawString(54, top - 24, "Destination: " + destination)
        for i, kg in enumerate(weights):
            pdf.drawString(90, top - 64 - 68 * i, f"Package ID: P{i + 1}")
            pdf.drawString(90, top - 88 - 68 * i, f"Weight kg: {kg}")
    pdf.showPage()
    pdf.save()


if __name__ == "__main__":
    directory(ROOT / "directory.pdf")
    invoices(ROOT / "invoices.pdf")
    shipments(ROOT / "shipments.pdf")
