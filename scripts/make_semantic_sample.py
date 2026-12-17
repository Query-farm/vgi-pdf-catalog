"""Create an annual report with known page boundaries, forms, totals and units."""

from pathlib import Path

from reportlab.pdfgen.canvas import Canvas

DEST = Path(__file__).resolve().parents[1] / "examples" / "annual.pdf"


def make_report(path: Path = DEST) -> None:
    """Write a reproducible fictional report for SQL examples and regression tests."""
    pdf = Canvas(str(path), pagesize=(612, 792), invariant=1)
    pdf.setTitle("Orchard cooperative annual report (fictional)")

    def table(title: str, values: list[list[str]], y: int = 630) -> None:
        pdf.setFont("Helvetica-Bold", 15)
        pdf.drawString(60, y + 44, title)
        pdf.setFont("Helvetica", 11)
        pdf.drawString(60, y + 19, "Amounts in thousands of US dollars")
        pdf.grid([60, 280, 410, 550], [y - 32 * i for i in range(len(values) + 1)])
        for i, row in enumerate(values):
            for x, cell in zip((68, 288, 418), row, strict=True):
                pdf.drawString(x, y - 20 - i * 32, cell)

    pdf.bookmarkPage("employment")
    pdf.addOutlineEntry("Employment", "employment")
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawString(60, 740, "Employment")
    pdf.setFont("Helvetica", 11)
    pdf.drawString(60, 717, "The cooperative paid staff in three departments. The bonus rate is a share of wages.")
    head = ["Department", "Wages*", "Bonus rate"]
    table("Employee Compensation", [head, ["Warehouse", "$1,200", "10%"], ["Subtotal", "$1,200", "10%"]])
    pdf.drawString(60, 505, "* Wages include overtime but exclude bonuses.")
    pdf.drawString(60, 484, "Source: Payroll register, December 2025.")
    pdf.drawString(60, 440, "Report ID: 00017")
    pdf.drawString(60, 420, "Filed: 2026-01-31")
    pdf.drawString(60, 400, "Office: North")
    pdf.drawString(60, 355, "Prepared by")
    pdf.acroForm.textfield(name="Author", value="Sam Green", x=150, y=348, width=130, height=22)
    pdf.showPage()
    table(
        "Employee Compensation (continued)",
        [head, ["Retail", "$350", "8%"], ["Operations", "", ""], head, ["Subtotal", "$350", "8%"]],
    )
    pdf.drawString(60, 380, "Office: South")
    pdf.showPage()
    table("Employee Compensation (continued)", [["Delivery", "$450", "6%"], ["Grand total", "$2,000", "9%"]])
    pdf.showPage()
    pdf.bookmarkPage("financial")
    pdf.addOutlineEntry("Financial statements", "financial")
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawString(60, 740, "Financial statements")
    table("Income Statement", [["Item", "2025", "2024"], ["Revenue", "2,650", "2,400"], ["Net income", "150", "(20)"]])
    table(
        "Balance Sheet",
        [["Period", "Total assets", "Total liabilities"], ["2025", "1,500", "900"], ["2024", "1,200", "800"]],
        380,
    )
    pdf.showPage()
    table(
        "Statement of Cash Flows",
        [["Item", "2025", "2024"], ["Operating cash flow", "300", "230"], ["Investing cash flow", "(45)", "(25)"]],
    )
    table(
        "Shareholders' Equity",
        [["Item", "2025", "2024"], ["Retained earnings", "120", "110"], ["Common stock", "480", "290"]],
        380,
    )
    pdf.drawString(60, 210, "Figure 1. Changes in equity")
    pdf.rect(60, 180, 100, 10, fill=1)
    pdf.rect(60, 160, 150, 10, fill=1)
    pdf.showPage()
    pdf.save()


if __name__ == "__main__":
    make_report()
