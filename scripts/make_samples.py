"""Generate realistic sample invoice PDFs + manifest. Run: python scripts/make_samples.py"""
import io
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

OUT = Path(__file__).resolve().parent.parent / "samples"
OUT.mkdir(exist_ok=True)
ss = getSampleStyleSheet()


def m(x):
    return f"${x:,.2f}"


V = {
    "acme": dict(name="Acme Industrial Supplies Inc.", addr="1200 Foundry Road, Pittsburgh, PA 15201", tax="US-47-1234567",
                 bank=("First National Bank", "4021889112", "021000021"), style="A"),
    "northwind": dict(name="Northwind Packaging Co.", addr="88 Harbor Way, Baltimore, MD 21201", tax="US-82-7766554",
                      bank=("Commerce Trust", "7710224550", "011401533"), style="B"),
    "helix": dict(name="Helix Office Solutions LLC", addr="400 Lakeview Ave, Chicago, IL 60601", tax="US-33-9081726",
                  bank=("Lakeside Savings", "3305517742", "071000013"), style="A"),
    "kestrel": dict(name="Kestrel Chemical Corp.", addr="9 Refinery Park, Houston, TX 77002", tax="US-59-4410087",
                    bank=("Summit Bank", "6120933081", "031100649"), style="B"),
}


def build_pdf(path, inv, vendor, *, show_code=True, notice=None, hide_number=False, hide_date=False, hide_total=False):
    v = vendor
    doc = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=0.7 * inch, rightMargin=0.7 * inch,
                            topMargin=0.7 * inch, bottomMargin=0.7 * inch, title="Invoice")
    st = []
    st.append(Paragraph(f"<b>{v['name']}</b>", ParagraphStyle("h", fontSize=18, leading=22)))
    st.append(Paragraph(v["addr"], ss["Normal"]))
    if v.get("tax") and inv.get("show_tax", True):
        st.append(Paragraph(f"Tax ID: {v['tax']}", ss["Normal"]))
    st.append(Spacer(1, 10))
    st.append(Paragraph("<b>TAX INVOICE</b>" if v["style"] == "B" else "<b>INVOICE</b>", ParagraphStyle("t", fontSize=14, leading=18)))
    if v["style"] == "A":
        meta = []
        if not hide_number:
            meta.append(f"Invoice No: {inv['number']}")
        if not hide_date:
            meta.append(f"Invoice Date: {inv['date']}")
        if inv.get("po"):
            meta.append(f"PO Number: {inv['po']}")
        meta.append("Terms: Net 30")
    else:
        meta = []
        if not hide_number:
            meta.append(f"Invoice # {inv['number']}")
        if not hide_date:
            meta.append(f"Date of issue: {inv['date_long']}")
        if inv.get("po"):
            meta.append(f"Your PO ref: {inv['po']}")
        meta.append("Payment terms: 30 days")
    for line in meta:
        st.append(Paragraph(line, ss["Normal"]))
    st.append(Spacer(1, 6))
    st.append(Paragraph("Bill to: Buyer Co., Accounts Payable, 500 Market St, Boston, MA 02110", ss["Normal"]))
    st.append(Spacer(1, 10))

    if v["style"] == "A":
        head = ["Item Code", "Description", "Qty", "UoM", "Unit Price", "Amount"] if show_code else ["Description", "Qty", "UoM", "Unit Price", "Amount"]
    else:
        head = ["SKU", "Description", "Qty", "Unit", "Rate", "Total"] if show_code else ["Description", "Qty", "Unit", "Rate", "Total"]
    rows = [head]
    for l in inv["lines"]:
        code, desc, qty, uom, price = l
        row = [code, desc] if show_code else [desc]
        row += [f"{qty:g}", uom, m(price), m(round(qty * price, 2))]
        rows.append(row)
    ncol = len(head)
    widths = ([1.0, 2.6, 0.6, 0.6, 0.9, 1.0] if show_code else [3.4, 0.7, 0.7, 1.0, 1.1])
    t = Table(rows, colWidths=[w * inch for w in widths], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8ecf4")), ("FONTSIZE", (0, 0), (-1, -1), 9),
                           ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("ALIGN", (ncol - 4, 1), (-1, -1), "RIGHT")]))
    st.append(t)
    st.append(Spacer(1, 10))
    goods = round(sum(round(q * p, 2) for _, _, q, _, p in inv["lines"]), 2)
    tot = [["", f"Subtotal  {m(goods)}"]]
    charges = 0.0
    for d, a in inv.get("charges", []):
        tot.append(["", f"{d}  {m(a)}"])
        charges += a
    tax = inv.get("tax", 0.0)
    if tax or inv.get("show_zero_tax"):
        tot.append(["", f"Sales Tax ({inv.get('tax_label', '')})  {m(tax)}" if inv.get("tax_label") else f"Sales Tax  {m(tax)}"])
    total = round(goods + charges + tax, 2)
    if not hide_total:
        tot.append(["", f"Total Due  {m(total)}"])
    tt = Table(tot, colWidths=[3.8 * inch, 3.0 * inch])
    tt.setStyle(TableStyle([("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTSIZE", (0, 0), (-1, -1), 10), ("FONTNAME", (1, -1), (1, -1), "Helvetica-Bold")]))
    st.append(tt)
    st.append(Spacer(1, 16))
    bank = inv.get("bank", v["bank"])
    if inv.get("show_bank", True):
        st.append(Paragraph("<b>Remit to</b>", ss["Normal"]))
        st.append(Paragraph(f"Bank: {bank[0]}", ss["Normal"]))
        st.append(Paragraph(f"Account No: {bank[1]}", ss["Normal"]))
        st.append(Paragraph(f"Routing: {bank[2]}", ss["Normal"]))
    if notice:
        st.append(Spacer(1, 14))
        st.append(Paragraph(f"<b>{notice}</b>", ParagraphStyle("n", textColor=colors.HexColor("#b00020"), fontSize=10, leading=13)))
    if inv.get("footer"):
        st.append(Spacer(1, 12))
        st.append(Paragraph(inv["footer"], ss["Normal"]))
    doc.build(st)
    return total


def scanned_pdf(path, inv, vendor):
    """Render the invoice as a skewed, noisy image and wrap it in an image-only PDF (no text layer)."""
    W, H = 1275, 1650
    img = Image.new("L", (W, H), 245)
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("C:/Windows/Fonts/cour.ttf", 30)
        fb = ImageFont.truetype("C:/Windows/Fonts/courbd.ttf", 40)
    except OSError:
        f = fb = ImageFont.load_default()
    y = 90
    d.text((90, y), vendor["name"], font=fb, fill=30); y += 60
    d.text((90, y), vendor["addr"], font=f, fill=40); y += 70
    d.text((90, y), "TAX INVOICE", font=fb, fill=30); y += 70
    for t in (f"Invoice # {inv['number']}", f"Date of issue: {inv['date_long']}", f"Your PO ref: {inv['po']}", f"Tax ID: {vendor['tax']}"):
        d.text((90, y), t, font=f, fill=40); y += 44
    y += 30
    d.text((90, y), "SKU        Description                Qty Unit  Rate     Total", font=f, fill=30); y += 40
    d.line((90, y, 1180, y), fill=60, width=2); y += 20
    goods = 0.0
    for code, desc, qty, uom, price in inv["lines"]:
        amt = round(qty * price, 2); goods += amt
        d.text((90, y), f"{code:<10} {desc[:26]:<26} {qty:g} {uom:<4} {price:>7.2f} {amt:>9.2f}", font=f, fill=40); y += 44
    y += 30
    d.text((600, y), f"Subtotal    {goods:>10,.2f}", font=f, fill=40); y += 44
    d.text((600, y), f"Total Due   {goods:>10,.2f}", font=fb, fill=20); y += 90
    b = vendor["bank"]
    for t in ("Remit to", f"Bank: {b[0]}", f"Account No: {b[1]}", f"Routing: {b[2]}"):
        d.text((90, y), t, font=f, fill=40); y += 44
    rnd = random.Random(7)
    px = img.load()
    for _ in range(40000):
        x, yy = rnd.randrange(W), rnd.randrange(H)
        px[x, yy] = max(0, min(255, px[x, yy] + rnd.randint(-45, 25)))
    img = img.rotate(1.4, resample=Image.BICUBIC, fillcolor=240).filter(ImageFilter.GaussianBlur(0.7))
    buf = io.BytesIO()
    img.convert("L").save(buf, "JPEG", quality=70)
    buf.seek(0)
    c = canvas.Canvas(str(path), pagesize=letter)
    from reportlab.lib.utils import ImageReader
    c.drawImage(ImageReader(buf), 0, 0, width=letter[0], height=letter[1])
    c.save()


def long_date(iso):
    import datetime
    return datetime.date.fromisoformat(iso).strftime("%d %b %Y")


SAMPLES = []


def add(file, title, group, desc, expected, vendor, inv, featured=False, **kw):
    inv["date_long"] = long_date(inv["date"]) if inv.get("date") else ""
    path = OUT / file
    if kw.pop("scanned", False):
        scanned_pdf(path, inv, V[vendor])
    else:
        build_pdf(path, inv, V[vendor], **kw)
    SAMPLES.append({"file": file, "title": title, "group": group, "description": desc, "expected": expected, "featured": featured})


# ---- happy paths
add("01_happy_path_acme.pdf", "Clean invoice, perfect match", "Happy path",
    "Digital PDF, explicit PO, all 3 lines match price, quantity and receipts. Should run touchless.", "AUTO_APPROVED", "acme",
    dict(number="INV-A-2088", date="2026-05-14", po="PO-1001", tax=116.00, tax_label="8%",
         lines=[("AC-BLT-M8", "Hex bolts M8 (box of 100)", 50, "BOX", 12.00), ("AC-WSH-10", "Steel washers 10mm (pack)", 40, "PK", 8.50),
                ("AC-GLV-L", "Safety gloves size L (pair)", 120, "PR", 4.25)]), featured=True)
add("02_rounding_variance_helix.pdf", "Tiny price rounding (auto-clear)", "Happy path",
    "Toner billed at $75.00 vs PO $74.99 ($0.06 total). The 3-part test (low value, clear evidence, defined policy) clears it without a human.",
    "AUTO_APPROVED", "helix",
    dict(number="INV-HX-5521", date="2026-05-12", po="PO-1002", tax=84.60, tax_label="6%",
         lines=[("HX-PPR-A4", "A4 copy paper (ream)", 200, "RM", 4.80), ("HX-TNR-55", "Toner cartridge 55A black", 6, "EA", 75.00)]))
add("03_split_po_partial_northwind.pdf", "Split PO: partial billing (invoice 2 of 3)", "Happy path",
    "Vendor bills part of a large PO. A prior invoice already billed 2,000 cartons. Matching uses cumulative received-and-unbilled balances.",
    "AUTO_APPROVED", "northwind",
    dict(number="NW-3355", date="2026-05-15", po="PO-2001", charges=[("Freight", 45.00)],
         lines=[("NW-BOX-M", "Corrugated carton, medium", 1500, "EA", 0.80), ("NW-TAP-48", "Packing tape 48mm roll", 400, "RL", 1.50)]), featured=True)

# ---- edge cases
add("04_split_po_overbilled_northwind.pdf", "Split PO: over-billing the remainder", "Edge case",
    "Vendor invoices 2,000 more cartons after earlier invoices; the cumulative balance and receipts do not support it.",
    "QUANTITY_MISMATCH", "northwind",
    dict(number="NW-3371", date="2026-05-22", po="PO-2001",
         lines=[("NW-BOX-M", "Corrugated carton, medium", 2000, "EA", 0.80), ("NW-BUB-RL", "Bubble wrap roll 50m", 40, "RL", 24.00)]), featured=True)
add("05_invoice_beat_receipt_acme.pdf", "Invoice beat the goods receipt", "Edge case",
    "Valid invoice, but the warehouse has not posted the receipt. Routes to Receiving, not back to the vendor.",
    "MISSING_RECEIPT", "acme",
    dict(number="INV-A-2120", date="2026-05-20", po="PO-3001", tax=99.20, tax_label="8%",
         lines=[("AC-PMP-2", "Hydraulic pump 2HP", 4, "EA", 310.00)]), featured=True)
add("06_uom_mismatch_kestrel.pdf", "Unit of measure mismatch (cases vs bottles)", "Edge case",
    "PO is 240 bottles at $6.25; invoice bills 10 cases at $150.00. The agent converts (24/case) and shows the values reconcile, but routes the unit change for confirmation.",
    "UOM_MISMATCH", "kestrel",
    dict(number="KC-2207", date="2026-05-16", po="PO-1004", lines=[("KC-SOL-5", "Cleaning solvent 5L", 10, "CS", 150.00)]))
add("07_line_swap_same_total_helix.pdf", "Inflated line hidden by a correct total", "Edge case",
    "Chair price +$15 (x10) offset by a desk price -$30 (x5). The invoice total equals the PO exactly, so only line-level matching catches it.",
    "PRICE_VARIANCE", "helix",
    dict(number="INV-HX-5530", date="2026-05-18", po="PO-1005", tax=266.40, tax_label="6%",
         lines=[("HX-CHR-E", "Ergonomic office chair", 10, "EA", 204.00), ("HX-DSK-S", "Standing desk 140cm", 5, "EA", 390.00),
                ("HX-MON-A", "Monitor arm, dual", 10, "EA", 45.00)]), featured=True)
add("08_unlisted_freight_acme.pdf", "Unlisted freight and fuel surcharge", "Edge case",
    "Core PO line matches perfectly, but $85 freight and a $12.50 surcharge appear that the PO does not allow.",
    "UNLISTED_CHARGE", "acme",
    dict(number="INV-A-2133", date="2026-05-21", po="PO-1006", tax=74.40, tax_label="8%",
         charges=[("Freight & handling", 85.00), ("Fuel surcharge", 12.50)],
         lines=[("AC-CBL-12", "Cable ties 12 inch (bag of 100)", 300, "BG", 3.10)]))
add("09_no_po_helix.pdf", "Non-PO invoice (catering)", "Edge case",
    "Known vendor, no PO number, nothing on the vendor's POs matches. Routed to Procurement; never guessed onto a PO.",
    "NO_PO", "helix",
    dict(number="INV-HX-5544", date="2026-05-19", po=None,
         lines=[("", "Team lunch catering (35 guests)", 1, "EA", 840.00), ("", "Venue decoration", 1, "EA", 150.00)]), show_code=False)
V["zenith"] = dict(name="Zenith Trading LLC", addr="77 Dock Street, Newark, NJ 07102", tax="US-12-0000042",
                   bank=("Harbor Trust", "9981221033", "044000037"), style="A")
add("10_unrecognized_vendor.pdf", "Unrecognized vendor", "Edge case",
    "'Zenith Trading LLC' is not in the vendor master but quotes a real Acme PO. Goes to HOLD for onboarding, never to payment.",
    "UNRECOGNIZED_VENDOR", "zenith",
    dict(number="INV-ZT-0042", date="2026-05-20", po="PO-1001", tax=116.00, tax_label="8%", bank=("Harbor Trust", "9981221033", "044000037"),
         lines=[("AC-BLT-M8", "Hex bolts M8 (box of 100)", 50, "BOX", 12.00), ("AC-WSH-10", "Steel washers 10mm (pack)", 40, "PK", 8.50),
                ("AC-GLV-L", "Safety gloves size L (pair)", 120, "PR", 4.25)]), featured=True)
add("11_duplicate_altered_number_acme.pdf", "Duplicate with an altered invoice number", "Edge case",
    "INV-A-2041A resubmits the already-paid INV-A-2041 (same amount, same PO). Exact-match duplicate checks would miss it.",
    "DUPLICATE_INVOICE", "acme",
    dict(number="INV-A-2041A", date="2026-05-21", po="PO-1007", tax=158.40, tax_label="8%",
         lines=[("AC-FLT-H", "Hydraulic filter element", 30, "EA", 66.00)]), featured=True)
add("12_bank_detail_hijack_acme.pdf", "Forged invoice with swapped bank account", "Edge case",
    "Identical in every detail to a genuine Acme invoice except the bank account, plus 'our new account goes live today' and quarter-end timing.",
    "BANK_DETAIL_CHANGE", "acme",
    dict(number="INV-A-2102", date="2026-06-30", po="PO-1008", tax=86.40, tax_label="8%", bank=("Meridian Credit Union", "5530778122", "026009593"),
         lines=[("AC-GSK-R", "Gasket repair kit", 20, "EA", 54.00)]),
    notice="IMPORTANT: Our banking details have changed. Our new account goes live today. Please pay immediately to the account above.", featured=True)
add("13_missing_fields_helix.pdf", "Missing invoice number, date and total", "Edge case",
    "Messy vendor PDF with no invoice number, no date and no stated total. The agent asks for the missing fields instead of guessing.",
    "MISSING_FIELDS", "helix",
    dict(number="", date="", po="PO-1002", lines=[("HX-TNR-55", "Toner cartridge 55A black", 2, "EA", 74.99)]),
    hide_number=True, hide_date=True, hide_total=True, featured=True)
add("14_scanned_invoice_kestrel.pdf", "Scanned, skewed image invoice", "Edge case",
    "An image-only PDF with noise and a slight rotation (no text layer). Needs the vision model; without it the agent says it cannot read it.",
    "AUTO_APPROVED", "kestrel",
    dict(number="KC-2231", date="2026-05-14", po="PO-1009", lines=[("KC-DEG-20", "Industrial degreaser 20L drum", 8, "DR", 96.50)]),
    scanned=True, featured=True)

(OUT / "manifest.json").write_text(json.dumps(SAMPLES, indent=2), encoding="utf-8")
print(f"wrote {len(SAMPLES)} samples to {OUT}")

