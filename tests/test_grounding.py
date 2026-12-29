from app import extract  # noqa: E402

TEXT = "Helix Office Solutions LLC\nINVOICE\nPO Number: PO-1002\nToner cartridge 2 EA $74.99 $149.98\nSubtotal $149.98\n" + "x" * 20


def test_total_must_sit_on_a_total_line_not_just_a_line_amount():
    d = extract.normalize({"total": 149.98, "subtotal": 149.98, "lines": [], "charges": []})
    extract.ground(d, TEXT)
    assert d["total"] is None and d["subtotal"] == 149.98


def test_invented_total_invoice_number_and_date_are_blanked():
    d = extract.normalize({"vendor_name": "Helix", "invoice_number": "INV-777", "invoice_date": "2026-05-01", "po_reference": "PO-1002",
                           "total": 164.98, "subtotal": 149.98, "tax_amount": None, "lines": [], "charges": []})
    removed = extract.ground(d, TEXT)
    assert d["total"] is None and d["invoice_number"] is None and d["invoice_date"] is None
    assert d["subtotal"] == 149.98 and d["po_reference"] == "PO-1002"
    assert len(removed) == 3


def test_present_values_survive_and_date_formats_match():
    d = extract.normalize({"invoice_number": "NW-3355", "invoice_date": "2026-05-15", "total": 1845.0, "lines": [], "charges": []})
    assert extract.ground(d, "Invoice # NW-3355\nDate of issue: 15 May 2026\nTotal Due $1,845.00 padding padding") == []


def test_scanned_documents_are_not_grounded():
    d = extract.normalize({"total": 5.0, "lines": [], "charges": []})
    assert extract.ground(d, "") == [] and d["total"] == 5.0


def test_tax_rows_are_not_treated_as_charges():
    d = extract.normalize({"lines": [], "charges": [{"description": "Sales Tax (8%)", "amount": 9.0, "kind": "other"}, {"description": "Freight", "amount": 5.0, "kind": "freight"}]})
    assert [c["description"] for c in d["charges"]] == ["Freight"]
