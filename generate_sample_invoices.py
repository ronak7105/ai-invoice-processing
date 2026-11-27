from pathlib import Path
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = Path(__file__).parent / "sample_invoices"; OUT.mkdir(exist_ok=True)
fixtures = {
    "happy_path.pdf": ["Vendor: Acme Office Supplies", "Invoice Number: INV-1001", "Invoice Date: 2026-11-20", "Due Date: 2026-12-20", "PO Number: PO-1001", "Currency: INR", "Subtotal: 42372.88", "Tax: 7627.12", "Total: INR 50,000"],
    "duplicate_invoice.pdf": ["Vendor: Acme Office Supplies", "Invoice Number: INV-1001", "Invoice Date: 2026-11-20", "PO Number: PO-1001", "Currency: INR", "Total: INR 50,000"],
    "amount_mismatch.pdf": ["Vendor: Acme Office Supplies", "Invoice Number: INV-1002", "Invoice Date: 2026-11-21", "PO Number: PO-1001", "Currency: INR", "Total: INR 60,000"],
    "missing_information.pdf": ["Vendor: Metro Facilities", "Invoice Date: 2026-11-22", "Currency: INR", "Total: INR 75,000"],
    "unapproved_vendor.pdf": ["Vendor: Unapproved Vendor Ltd", "Invoice Number: INV-1004", "Invoice Date: 2026-11-23", "PO Number: PO-1011", "Currency: INR", "Total: INR 25,000"],
}
for name, lines in fixtures.items():
    c = canvas.Canvas(str(OUT / name), pagesize=A4); c.setFont("Helvetica-Bold", 18); c.drawString(72, 780, "INVOICE")
    c.setFont("Helvetica", 12)
    for i, line in enumerate(lines): c.drawString(72, 740 - i * 28, line)
    c.drawString(72, 500, "Thank you for your business."); c.save()
