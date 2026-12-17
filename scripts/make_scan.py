"""Rasterize a fictional invoice so the example contains no embedded text."""

from io import BytesIO
from pathlib import Path

import pdfplumber
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

DEST = Path(__file__).resolve().parents[1] / "examples" / "scanned-invoice.pdf"


def make_scan(path: Path = DEST) -> None:
    """Create a one-page, image-only PDF with a ruled line-item table."""
    temp = BytesIO()
    pdf = Canvas(temp, pagesize=(612, 792), invariant=1)
    pdf.setFont("Helvetica-Bold", 24)
    pdf.drawString(54, 725, "Orchard Farm Supplies")
    pdf.setFont("Helvetica", 15)
    pdf.drawString(54, 680, "Invoice number: 48217")
    pdf.drawString(54, 650, "Payment due: 2026-05-31")
    pdf.drawString(54, 620, "Deliver to the Riverside warehouse.")
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(54, 565, "Produce orders")
    pdf.grid([54, 245, 390, 550], [545, 500, 455, 410, 365])
    pdf.setFont("Helvetica", 15)
    for i, values in enumerate(
        [["Product", "Units", "Price"], ["Apples", "12", "3.50"], ["Pears", "8", "4.00"], ["Plums", "6", "5.25"]]
    ):
        for x, value in zip((65, 259, 404), values, strict=True):
            pdf.drawString(x, 515 - i * 45, value)
    pdf.drawString(54, 314, "Amount due: $105.50")
    pdf.save()
    with pdfplumber.open(temp) as doc:
        image = doc.pages[0].to_image(resolution=216, antialias=True).original.convert("L")
    scan = Canvas(str(path), pagesize=(612, 792), invariant=1)
    scan.setTitle("Fictional invoice for OCR testing")
    scan.drawImage(ImageReader(image), 0, 0, 612, 792)
    scan.save()


if __name__ == "__main__":
    make_scan()
