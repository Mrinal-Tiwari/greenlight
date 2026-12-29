"""Invoice field extraction.

Order of preference:
  1. on-disk cache keyed by file hash (so a demo never depends on the network twice)
  2. Gemini (reads the PDF natively, so scanned images work too)
  3. rule-based parser over the PDF text layer (no network, digital PDFs only)
"""
import base64
import io
import json
import re
from datetime import datetime

import httpx
from pypdf import PdfReader

from . import config

SCHEMA_HINT = """Return ONLY a JSON object with exactly these keys (use null when a value is not present on the document, never guess):
{
 "vendor_name": string|null, "vendor_address": string|null, "vendor_tax_id": string|null,
 "invoice_number": string|null, "invoice_date": "YYYY-MM-DD"|null, "due_date": "YYYY-MM-DD"|null,
 "po_reference": string|null, "currency": string|null,
 "lines": [{"item_code": string|null, "description": string, "quantity": number, "uom": string|null, "unit_price": number, "line_total": number}],
 "charges": [{"description": string, "amount": number, "kind": "freight"|"surcharge"|"tax"|"discount"|"other"}],
 "subtotal": number|null, "tax_amount": number|null, "total": number|null,
 "bank": {"bank_name": string|null, "account_number": string|null, "routing": string|null},
 "bank_change_notice": boolean, "urgency_language": boolean,
 "confidence": {"vendor_name": 0-1, "invoice_number": 0-1, "invoice_date": 0-1, "po_reference": 0-1, "total": 0-1, "lines": 0-1, "bank": 0-1}
}
Rules: goods/services rows go in "lines"; freight, shipping, handling, fuel surcharge rows go in "charges" (kind freight or surcharge); sales tax/VAT goes in "tax_amount" and also in "charges" with kind "tax" is NOT needed.
"bank_change_notice" is true if the document says bank/payment details have changed or a new account is effective. "urgency_language" is true for pressure phrases like "pay immediately", "urgent", "final notice".
Account numbers: digits only, no spaces or dashes. Dates must be ISO. Do not compute or correct any number; copy what is printed."""


# ------------------------------------------------------------------ helpers
def pdf_text(pdf: bytes) -> tuple[str, int]:
    r = PdfReader(io.BytesIO(pdf))
    def page_text(p):
        try:
            t = p.extract_text(extraction_mode="layout") or ""
        except Exception:  # noqa: BLE001
            t = ""
        return t if t.strip() else (p.extract_text() or "")

    raw = "\n".join(page_text(p) for p in r.pages)
    text = "\n".join(re.sub(r"[ \t]{2,}", " ", l).strip() for l in raw.splitlines() if l.strip())
    return text, len(r.pages)


def _money(s: str | None) -> float | None:
    if s is None:
        return None
    s = re.sub(r"[^\d.\-]", "", s)
    try:
        return round(float(s), 4)
    except ValueError:
        return None


def _date(s: str) -> str | None:
    s = s.strip().rstrip(".,")
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%m/%d/%Y", "%d/%m/%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ rule-based fallback
LINE_CODE = re.compile(
    r"^(?:\d+\s+)?(?P<code>[A-Z]{2,4}-[A-Z0-9\-]+)\s+(?P<desc>.+?)\s+(?P<qty>\d[\d,]*(?:\.\d+)?)\s+"
    r"(?P<uom>[A-Za-z]{1,4})\s+\$?(?P<price>[\d,]+\.\d{2,4})\s+\$?(?P<total>[\d,]+\.\d{2})$")
LINE_NOCODE = re.compile(
    r"^(?:\d+\s+)?(?P<desc>[A-Za-z].+?)\s+(?P<qty>\d[\d,]*(?:\.\d+)?)\s+"
    r"(?P<uom>[A-Za-z]{1,4})\s+\$?(?P<price>[\d,]+\.\d{2,4})\s+\$?(?P<total>[\d,]+\.\d{2})$")
CHARGE = re.compile(r"^(?P<desc>(?:freight|shipping|handling|delivery|fuel|surcharge|carriage)[^\d$]*?)\s*\$?(?P<amt>[\d,]+\.\d{2})$", re.I)


def rule_based(text: str) -> dict:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    blob = "\n".join(lines)
    out = {"vendor_name": None, "vendor_address": None, "vendor_tax_id": None, "invoice_number": None,
           "invoice_date": None, "due_date": None, "po_reference": None, "currency": "USD", "lines": [],
           "charges": [], "subtotal": None, "tax_amount": None, "total": None,
           "bank": {"bank_name": None, "account_number": None, "routing": None},
           "bank_change_notice": False, "urgency_language": False}
    for l in lines:
        if not re.match(r"^(tax\s+)?invoice\b|^page\b|^bill to|^remit", l, re.I):
            out["vendor_name"] = l
            break
    m = re.search(r"invoice\s*(?:no\.?|number|#)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/]{2,})", blob, re.I)
    if m:
        out["invoice_number"] = m.group(1)
    m = re.search(r"(?:invoice\s*date|date\s*of\s*issue|issued)\s*[:]?\s*([0-9A-Za-z,/\- ]{6,20}?)(?:\n|$|\s{2,}|due)", blob, re.I)
    if m:
        out["invoice_date"] = _date(m.group(1))
    m = re.search(r"due\s*(?:date)?\s*[:]?\s*(\d{4}-\d{2}-\d{2})", blob, re.I)
    if m:
        out["due_date"] = m.group(1)
    m = re.search(r"\b(PO-\d{3,})\b", blob, re.I)
    if m:
        out["po_reference"] = m.group(1).upper()
    m = re.search(r"tax\s*id\s*[:#]?\s*([A-Z0-9][A-Z0-9\-]{5,})", blob, re.I)
    if m:
        out["vendor_tax_id"] = m.group(1)
    m = re.search(r"account\s*(?:no\.?|number|#)?\s*[:#]?\s*([\d][\d\- ]{5,})", blob, re.I)
    if m:
        out["bank"]["account_number"] = re.sub(r"\D", "", m.group(1))
    m = re.search(r"(?:routing|aba)\s*(?:no\.?|number|#)?\s*[:#]?\s*(\d{9})", blob, re.I)
    if m:
        out["bank"]["routing"] = m.group(1)
    m = re.search(r"bank\s*(?:name)?\s*[:]\s*(.+)", blob, re.I)
    if m:
        out["bank"]["bank_name"] = m.group(1).strip()
    out["bank_change_notice"] = bool(re.search(
        r"(new|changed|updated|revised)\s+(bank|banking|account|payment)|bank(ing)?\s+details\s+(have\s+)?changed|account\s+goes\s+live", blob, re.I))
    out["urgency_language"] = bool(re.search(r"pay\s+(immediately|today|asap)|urgent|final\s+notice|due\s+immediately", blob, re.I))

    in_bank = False
    for l in lines:
        mc = CHARGE.match(l)
        if mc:
            kind = "freight" if re.search(r"freight|shipping|handling|delivery|carriage", mc["desc"], re.I) else "surcharge"
            out["charges"].append({"description": mc["desc"].strip(" :-"), "amount": _money(mc["amt"]), "kind": kind})
            continue
        ml = LINE_CODE.match(l)
        if ml:
            out["lines"].append({"item_code": ml["code"], "description": ml["desc"].strip(), "quantity": _money(ml["qty"]),
                                 "uom": ml["uom"].upper(), "unit_price": _money(ml["price"]), "line_total": _money(ml["total"])})
            continue
        ml = LINE_NOCODE.match(l)
        if ml and not re.match(r"^(subtotal|total|tax|sales tax|vat|balance|amount)", l, re.I):
            out["lines"].append({"item_code": None, "description": ml["desc"].strip(), "quantity": _money(ml["qty"]),
                                 "uom": ml["uom"].upper(), "unit_price": _money(ml["price"]), "line_total": _money(ml["total"])})
            continue
        mt = re.match(r"^sub\s*-?total\b.*?\$?([\d,]+\.\d{2})$", l, re.I)
        if mt:
            out["subtotal"] = _money(mt.group(1))
            continue
        mt = re.match(r"^(?:sales\s+)?(?:tax|vat|gst)\b(?!\s*id).*?\$?([\d,]+\.\d{2})$", l, re.I)
        if mt:
            out["tax_amount"] = _money(mt.group(1))
            continue
        mt = re.match(r"^(?:grand\s+total|total\s+due|amount\s+due|balance\s+due|total)\b.*?\$?([\d,]+\.\d{2})$", l, re.I)
        if mt:
            out["total"] = _money(mt.group(1))
    out["confidence"] = {
        "vendor_name": 0.9 if out["vendor_name"] else 0, "invoice_number": 0.9 if out["invoice_number"] else 0,
        "invoice_date": 0.9 if out["invoice_date"] else 0, "po_reference": 0.9 if out["po_reference"] else 0,
        "total": 0.9 if out["total"] is not None else 0, "lines": 0.85 if out["lines"] else 0,
        "bank": 0.9 if out["bank"]["account_number"] else 0}
    return out


# ------------------------------------------------------------------ Gemini
def _gemini_call(pdf: bytes, model: str, thinking: bool) -> dict:
    body = {
        "contents": [{"parts": [
            {"inline_data": {"mime_type": "application/pdf", "data": base64.b64encode(pdf).decode()}},
            {"text": "You are an accounts-payable data-entry system. Extract the invoice in this PDF.\n" + SCHEMA_HINT}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    if not thinking:
        body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
    r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                   headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body, timeout=config.GEMINI_TIMEOUT)
    if r.status_code == 400 and not thinking:
        return _gemini_call(pdf, model, True)
    r.raise_for_status()
    parts = r.json()["candidates"][0]["content"]["parts"]
    txt = "".join(p.get("text", "") for p in parts if "text" in p)
    txt = re.sub(r"^```(?:json)?|```$", "", txt.strip(), flags=re.M).strip()
    return json.loads(txt)


def gemini_extract(pdf: bytes) -> tuple[dict, str]:
    last = None
    for model in config.GEMINI_MODELS:
        try:
            return _gemini_call(pdf, model, True), model
        except Exception as e:  # noqa: BLE001 - any failure falls through to the next option
            last = f"{model}: {type(e).__name__}: {str(e)[:120]}"
    raise RuntimeError(last or "no model configured")


def normalize(d: dict) -> dict:
    """Coerce an extraction (from either path) to the canonical shape the rules rely on."""
    d = dict(d)
    d.setdefault("lines", [])
    d.setdefault("charges", [])
    d["lines"] = [l for l in (d["lines"] or []) if isinstance(l, dict)]
    d["charges"] = [c for c in (d["charges"] or []) if isinstance(c, dict) and c.get("kind") != "tax"
                    and not re.match(r"\s*(sales\s+)?(tax|vat|gst)\b", str(c.get("description") or ""), re.I)]
    for l in d["lines"]:
        for k in ("quantity", "unit_price", "line_total"):
            l[k] = _money(str(l[k])) if l.get(k) is not None else None
        l["uom"] = (l.get("uom") or "").upper() or None
    for c in d["charges"]:
        c["amount"] = _money(str(c["amount"])) if c.get("amount") is not None else 0.0
    for k in ("subtotal", "tax_amount", "total"):
        d[k] = _money(str(d[k])) if d.get(k) is not None else None
    b = d.get("bank") or {}
    acct = b.get("account_number")
    b["account_number"] = re.sub(r"\D", "", str(acct)) if acct else None
    d["bank"] = {"bank_name": b.get("bank_name"), "account_number": b["account_number"], "routing": b.get("routing")}
    if d.get("po_reference"):
        d["po_reference"] = str(d["po_reference"]).strip().upper()
    d["bank_change_notice"] = bool(d.get("bank_change_notice"))
    d["urgency_language"] = bool(d.get("urgency_language"))
    d.setdefault("confidence", {})
    return d


def ground(d: dict, text: str) -> list[str]:
    """Guardrail against LLM invention: a key figure/ID must literally appear in the PDF's own text layer.
    Anything the model 'computed' or 'inferred' is blanked so the completeness check can ask for it."""
    removed: list[str] = []
    if len(text.strip()) < 40:  # scanned: nothing to ground against
        return removed
    flat = re.sub(r"\s+", " ", text)
    nodigits = flat.replace(",", "")

    def has_amount(v):
        return v is not None and (f"{v:,.2f}" in flat or f"{v:.2f}" in nodigits)

    def has_amount_in(v, s):
        return f"{v:,.2f}" in s or f"{v:.2f}" in s.replace(",", "")

    def has_labelled_total(v):
        for ln in text.splitlines():
            if re.search(r"total|amount due|balance due|grand|pay this", ln, re.I) and not re.search(r"sub\s*-?\s*total", ln, re.I):
                if has_amount_in(v, ln):
                    return True
        return False

    for k in ("total", "subtotal", "tax_amount"):
        if d.get(k) is not None and not (has_labelled_total(d[k]) if k == "total" else has_amount(d[k])):
            removed.append(f"{k.replace('_', ' ')} {d[k]}")
            d[k] = None
    for k in ("invoice_number", "po_reference"):
        if d.get(k) and norm_alnum(d[k]) not in norm_alnum(flat):
            removed.append(f"{k.replace('_', ' ')} {d[k]}")
            d[k] = None
    if d.get("invoice_date"):
        try:
            dt = datetime.strptime(d["invoice_date"], "%Y-%m-%d")
            forms = {dt.strftime(f) for f in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%m/%d/%Y", "%d/%m/%Y", "%d-%b-%Y")}
            forms |= {dt.strftime("%d %b %Y").lstrip("0"), dt.strftime("%b %d, %Y").replace(" 0", " ")}
            if not any(f in flat for f in forms):
                removed.append(f"invoice date {d['invoice_date']}")
                d["invoice_date"] = None
        except ValueError:
            removed.append(f"invoice date {d['invoice_date']}")
            d["invoice_date"] = None
    return removed


def _gnote(removed: list[str]) -> str:
    return ("Grounding check blanked values that are not printed on the document: " + "; ".join(removed) + ".") if removed else ""


def norm_alnum(s) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())

def extract(pdf: bytes, sha256: str, text: str) -> dict:
    """Returns {data, source, note}. data is None when nothing could be read."""
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = config.CACHE_DIR / f"{sha256}.json"
    note = ""
    if cache.exists():
        try:
            c = json.loads(cache.read_text(encoding="utf-8"))
            data = normalize(c["data"])
            gr = ground(data, text)
            return {"data": data, "source": f"{c['source']} (cached)", "note": _gnote(gr)}
        except Exception:  # noqa: BLE001
            pass
    if config.USE_LLM:
        try:
            data, model = gemini_extract(pdf)
            cache.write_text(json.dumps({"data": data, "source": f"Gemini {model}"}), encoding="utf-8")
            data = normalize(data)
            gr = ground(data, text)
            return {"data": data, "source": f"Gemini {model}", "note": _gnote(gr)}
        except Exception as e:  # noqa: BLE001
            note = f"LLM unavailable ({str(e)[:140]}); fell back to rule-based parser."
    else:
        note = "LLM disabled or no API key; using rule-based parser."
    if len(text.strip()) < 40:
        return {"data": None, "source": "none", "note": note + " No text layer found (scanned image) and no OCR available."}
    return {"data": normalize(rule_based(text)), "source": "Rule-based parser", "note": note}



