"""Deterministic AP rules. Every finding carries evidence so the decision can be explained."""
import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher

from . import store
from .config import load_master, load_pos

MASTER = load_master()
POS = load_pos()
POLICY = MASTER["policy"]
PO_BY_NUM = {p["po_number"]: p for p in POS["purchase_orders"]}
VENDOR_BY_ID = {v["id"]: v for v in MASTER["vendors"]}

FREIGHT_WORDS = re.compile(r"freight|shipping|handling|delivery|carriage|fuel|surcharge|courier", re.I)

# What each code means operationally: (status, owner, title, next action)
CODES = {
    "AUTO_APPROVED": ("APPROVED", None, "Auto-approved (touchless)", "Schedule for payment run."),
    "UNREADABLE": ("INFO_NEEDED", "Vendor", "Unreadable document", "Ask the vendor for a text-based PDF, or key manually."),
    "MISSING_FIELDS": ("INFO_NEEDED", "Vendor", "Required fields missing", "Request the missing fields from the vendor. Do not guess."),
    "UNRECOGNIZED_VENDOR": ("HOLD", "Vendor Onboarding", "HOLD: unrecognized vendor (needs onboarding)", "Do not pay. Route to vendor onboarding for verification."),
    "BANK_DETAIL_CHANGE": ("HOLD", "AP Lead", "HOLD: bank details differ from vendor master", "Do not pay until the new bank details are verified by a call-back to a known vendor contact."),
    "VENDOR_IDENTITY_MISMATCH": ("HOLD", "AP Lead", "HOLD: vendor identity mismatch", "Verify the vendor identity before any payment."),
    "DUPLICATE_INVOICE": ("HOLD", "AP Lead", "HOLD: probable duplicate invoice", "Do not pay. Confirm against the original and reject if duplicate."),
    "PO_VENDOR_MISMATCH": ("HOLD", "AP Lead", "HOLD: PO belongs to a different vendor", "Verify why this vendor is billing against another vendor's PO."),
    "MISSING_RECEIPT": ("EXCEPTION", "Receiving", "Exception: invoice beat the receipt", "Receiving to confirm delivery and post the goods receipt; the invoice then re-matches."),
    "QUANTITY_MISMATCH": ("EXCEPTION", "Vendor", "Exception: quantity mismatch", "Resolve the quantity difference, then re-match."),
    "PRICE_VARIANCE": ("EXCEPTION", "Procurement", "Exception: price variance vs PO", "Procurement to confirm contract price; request credit note if overbilled."),
    "UOM_MISMATCH": ("EXCEPTION", "Procurement", "Exception: unit-of-measure mismatch", "Confirm the pack-size conversion with the vendor and update the PO or invoice."),
    "UNLISTED_CHARGE": ("EXCEPTION", "Procurement", "Exception: unlisted tax / freight / surcharge", "Procurement to approve the extra charge or have the vendor re-issue."),
    "NO_PO": ("EXCEPTION", "Procurement", "Exception: no matching PO", "Requester to raise a PO (or confirm it is a valid non-PO spend) before payment."),
    "TOTAL_MISMATCH": ("EXCEPTION", "Vendor", "Exception: invoice arithmetic does not add up", "Ask the vendor to re-issue a corrected invoice."),
    "PERIOD_END_REVIEW": ("EXCEPTION", "AP Lead", "Exception: period-end high-value invoice", "Second review before release (month/quarter-end pressure pattern)."),
}
HOLD_PRIORITY = ["BANK_DETAIL_CHANGE", "DUPLICATE_INVOICE", "VENDOR_IDENTITY_MISMATCH", "PO_VENDOR_MISMATCH", "UNRECOGNIZED_VENDOR"]


def finding(code, detail, variance=0.0, line=None, evidence=None, severity=None, owner=None):
    status, def_owner, title, _ = CODES[code]
    return {"code": code, "severity": severity or status.lower(), "owner": owner or def_owner, "title": title,
            "detail": detail, "variance": round(float(variance or 0), 2), "line": line, "evidence": evidence or {}}


def money(x) -> str:
    return f"-${abs(x):,.2f}" if x < 0 else f"${x:,.2f}"


def norm_alnum(s: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


# ---------------------------------------------------------------- stage 3: completeness
def check_completeness(ex: dict) -> tuple[list[dict], list[str], list[str]]:
    findings, missing, warnings = [], [], []
    if not ex.get("vendor_name"):
        missing.append("vendor name")
    if not ex.get("invoice_number"):
        missing.append("invoice number")
    if not ex.get("invoice_date"):
        missing.append("invoice date")
    if ex.get("total") is None:
        missing.append("invoice total")
    if not ex.get("lines"):
        missing.append("line items")
    conf = ex.get("confidence") or {}
    for k, v in conf.items():
        try:
            if v is not None and 0 < float(v) < 0.7:
                warnings.append(f"Low extraction confidence on {k.replace('_', ' ')} ({float(v):.0%}).")
        except (TypeError, ValueError):
            pass
    if missing:
        findings.append(finding("MISSING_FIELDS", "Missing: " + ", ".join(missing) + ".", evidence={"missing": missing}))
    # arithmetic: lines + charges + tax = total
    if ex.get("total") is not None and ex.get("lines"):
        goods = sum((l.get("line_total") or 0) for l in ex["lines"])
        chg = sum((c.get("amount") or 0) for c in ex["charges"])
        calc = round(goods + chg + (ex.get("tax_amount") or 0), 2)
        if abs(calc - ex["total"]) > POLICY["total_arithmetic_tolerance_usd"]:
            findings.append(finding(
                "TOTAL_MISMATCH",
                f"Lines + charges + tax = {money(calc)} but the invoice states {money(ex['total'])}.",
                variance=abs(calc - ex["total"]), evidence={"computed": calc, "stated": ex["total"]}))
        for i, l in enumerate(ex["lines"], 1):
            if l.get("quantity") is not None and l.get("unit_price") is not None and l.get("line_total") is not None:
                if abs(l["quantity"] * l["unit_price"] - l["line_total"]) > 0.05:
                    findings.append(finding(
                        "TOTAL_MISMATCH", f"Line {i}: {l['quantity']:g} x {money(l['unit_price'])} is not {money(l['line_total'])}.",
                        variance=abs(l["quantity"] * l["unit_price"] - l["line_total"]), line=i))
    return findings, missing, warnings


# ---------------------------------------------------------------- stage 4: vendor
def match_vendor(ex: dict) -> tuple[dict | None, float, str]:
    name = (ex.get("vendor_name") or "").strip()
    if not name:
        return None, 0.0, "no vendor name"
    best, best_s = None, 0.0
    n = name.lower()
    for v in MASTER["vendors"]:
        for cand in [v["name"], *v.get("aliases", [])]:
            s = SequenceMatcher(None, n, cand.lower()).ratio()
            if s > best_s:
                best, best_s = v, s
    tid = (ex.get("vendor_tax_id") or "").strip().upper()
    if tid:
        for v in MASTER["vendors"]:
            if v["tax_id"].upper() == tid:
                return v, 1.0, "tax ID match"
    if best_s >= 0.86:
        return best, best_s, f"name similarity {best_s:.0%}"
    return None, best_s, f"closest master name '{best['name']}' only {best_s:.0%} similar" if best else "no master data"


def check_vendor(ex: dict) -> tuple[dict | None, list[dict], list[str]]:
    findings, notes = [], []
    v, score, how = match_vendor(ex)
    if not v:
        findings.append(finding(
            "UNRECOGNIZED_VENDOR",
            f"'{ex.get('vendor_name') or 'unknown'}' is not in the approved vendor master ({how}).",
            evidence={"claimed_name": ex.get("vendor_name"), "claimed_tax_id": ex.get("vendor_tax_id"), "match": how}))
        return None, findings, notes
    notes.append(f"Matched to {v['name']} ({v['id']}) via {how}.")
    tid = (ex.get("vendor_tax_id") or "").strip().upper()
    if tid and tid != v["tax_id"].upper():
        findings.append(finding(
            "VENDOR_IDENTITY_MISMATCH",
            f"Tax ID on invoice ({tid}) differs from master ({v['tax_id']}) for {v['name']}.",
            evidence={"invoice_tax_id": tid, "master_tax_id": v["tax_id"]}))
    acct = (ex.get("bank") or {}).get("account_number")
    master_acct = v["bank"]["account_number"]
    if acct and acct != master_acct:
        masked = lambda a: "****" + a[-4:]  # noqa: E731
        extra = " The invoice also announces new payment details." if ex.get("bank_change_notice") else ""
        findings.append(finding(
            "BANK_DETAIL_CHANGE",
            f"Invoice pays account {masked(acct)}; vendor master has {masked(master_acct)}.{extra} "
            "Verify the change with a known vendor contact (call-back) before paying.",
            evidence={"invoice_account": masked(acct), "master_account": masked(master_acct),
                      "change_notice_on_document": ex.get("bank_change_notice"),
                      "routing_differs": bool((ex.get("bank") or {}).get("routing") and ex["bank"]["routing"] != v["bank"]["routing"])}))
    elif not acct and ex.get("bank_change_notice"):
        findings.append(finding("BANK_DETAIL_CHANGE", "Document announces new bank details without stating an account.",
                                evidence={"change_notice_on_document": True}))
    elif acct:
        notes.append("Bank account matches vendor master.")
    return v, findings, notes


# ---------------------------------------------------------------- stage 5: PO
def _line_match_score(inv_lines: list[dict], po: dict) -> float:
    if not inv_lines:
        return 0.0
    hit = 0
    for l in inv_lines:
        if _find_po_line(l, po, set()):
            hit += 1
    return hit / len(inv_lines)


def find_po(ex: dict, vendor: dict | None) -> tuple[dict | None, list[dict], list[str]]:
    findings, notes = [], []
    ref = ex.get("po_reference")
    if ref:
        po = PO_BY_NUM.get(ref)
        if not po:
            near = sorted(PO_BY_NUM, key=lambda k: -SequenceMatcher(None, ref, k).ratio())[:1]
            findings.append(finding("NO_PO", f"Referenced {ref} does not exist in the PO system"
                                    + (f" (closest: {near[0]})." if near else "."), evidence={"po_reference": ref}))
            return None, findings, notes
        notes.append(f"Explicit PO reference {ref} found.")
        if vendor and po["vendor_id"] != vendor["id"]:
            findings.append(finding(
                "PO_VENDOR_MISMATCH",
                f"{ref} was issued to {VENDOR_BY_ID[po['vendor_id']]['name']}, not {vendor['name']}.",
                evidence={"po_vendor": po["vendor_id"], "invoice_vendor": vendor["id"]}))
        elif not vendor:
            notes.append(f"{ref} belongs to {VENDOR_BY_ID[po['vendor_id']]['name']}: possible impersonation of a real vendor.")
        return po, findings, notes
    if vendor:
        cands = [(p, _line_match_score(ex.get("lines", []), p)) for p in POS["purchase_orders"] if p["vendor_id"] == vendor["id"]]
        cands = [c for c in cands if c[1] >= 0.99]
        if len(cands) == 1:
            notes.append(f"No PO number on invoice. Inferred {cands[0][0]['po_number']}: every line matches that PO's items.")
            return cands[0][0], findings, notes
        if len(cands) > 1:
            notes.append("No PO number and several POs fit; refusing to guess.")
    findings.append(finding("NO_PO", "No PO reference on the invoice and no open PO for this vendor fits the lines. "
                                      "This is non-PO spend: it needs a requester and a PO (or an approved non-PO category).",
                            variance=sum((l.get("line_total") or 0) for l in ex.get("lines", []))))
    return None, findings, notes


# ---------------------------------------------------------------- stage 6: three-way match
def _find_po_line(l: dict, po: dict, used: set) -> dict | None:
    code = (l.get("item_code") or "").strip().upper()
    for pl in po["lines"]:
        if pl["line"] in used:
            continue
        if code and pl["item_code"].upper() == code:
            return pl
    best, best_s = None, 0.0
    for pl in po["lines"]:
        if pl["line"] in used:
            continue
        s = SequenceMatcher(None, (l.get("description") or "").lower(), pl["description"].lower()).ratio()
        if s > best_s:
            best, best_s = pl, s
    return best if best_s >= 0.62 and not code else None


def three_way_match(ex: dict, po: dict, vendor: dict | None) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Returns (findings, line_results, auto_cleared, posted_lines)."""
    findings, results, cleared, posted = [], [], [], []
    tol = (vendor or {}).get("tolerance", {"price_pct": 1.0, "price_abs_usd": 25.0})
    used: set = set()
    receipts = POS["receipts"].get(po["po_number"], {})
    goods_total = 0.0
    for i, l in enumerate(ex.get("lines", []), 1):
        qty, price, lt = l.get("quantity") or 0, l.get("unit_price") or 0, l.get("line_total") or 0
        pl = _find_po_line(l, po, used)
        res = {"inv_line": i, "description": l.get("description"), "item_code": l.get("item_code"),
               "inv_qty": qty, "inv_uom": l.get("uom"), "inv_price": price, "inv_total": lt, "checks": []}
        if not pl:
            res["po_line"] = None
            if FREIGHT_WORDS.search(l.get("description") or ""):
                ex.setdefault("charges", []).append({"description": l["description"], "amount": lt, "kind": "freight"})
                res["checks"].append({"name": "charge", "ok": True, "note": "Treated as freight/surcharge; checked below."})
            else:
                findings.append(finding("UNLISTED_CHARGE", f"Line {i} '{l.get('description')}' is not on {po['po_number']}.",
                                        variance=lt, line=i, evidence={"item_code": l.get("item_code")}))
                res["checks"].append({"name": "po_line", "ok": False, "note": "Not on PO."})
            results.append(res)
            goods_total += 0 if FREIGHT_WORDS.search(l.get("description") or "") else lt
            continue
        used.add(pl["line"])
        goods_total += lt
        res.update({"po_line": pl["line"], "po_qty": pl["qty"], "po_uom": pl["uom"], "po_price": pl["unit_price"]})
        inv_uom, po_uom = (l.get("uom") or pl["uom"]).upper(), pl["uom"].upper()
        po_qty_i, po_price = pl["qty"], pl["unit_price"]
        # --- unit of measure
        if inv_uom != po_uom:
            conv = MASTER["uom_conversions"].get(pl["item_code"], {})
            if inv_uom in conv and po_uom in conv:
                nq = qty * conv[inv_uom] / conv[po_uom]
                nprice = lt / nq if nq else 0
                note = (f"Invoice bills {qty:g} {inv_uom} @ {money(price)}; PO is in {po_uom}. Converted: {nq:g} {po_uom} @ "
                        f"{money(nprice)} vs PO {money(po_price)}. Values "
                        + ("reconcile after conversion." if abs(nq * po_price - lt) <= max(0.5, 0.005 * lt) else "do NOT reconcile even after conversion."))
                var = abs(lt - nq * po_price)
                evid = {"invoice_uom": inv_uom, "po_uom": po_uom, "converted_qty": nq, "converted_price": round(nprice, 4)}
            else:
                note = f"Invoice unit {inv_uom} differs from PO unit {po_uom} and no conversion is on file."
                var, evid = lt, {"invoice_uom": inv_uom, "po_uom": po_uom}
            findings.append(finding("UOM_MISMATCH", f"Line {i} ({l.get('description')}): {note}", variance=var, line=i, evidence=evid))
            res["checks"].append({"name": "uom", "ok": False, "note": note})
            results.append(res)
            continue
        # --- quantity vs ordered / received (cumulative across split invoices)
        billed = store.billed_qty(po["po_number"], pl["line"])
        received = float(receipts.get(str(pl["line"]), 0))
        remaining_order = po_qty_i - billed
        unbilled_recv = max(received - billed, 0)
        res.update({"billed_before": billed, "received": received, "remaining_on_po": remaining_order})
        qty_ok = True
        if qty > remaining_order + 1e-9:
            qty_ok = False
            note = (f"Invoiced {qty:g} but only {remaining_order:g} remain on the PO "
                    f"(ordered {po_qty_i:g}, already billed {billed:g}).")
            findings.append(finding("QUANTITY_MISMATCH", f"Line {i}: {note}", variance=(qty - remaining_order) * po_price,
                                    line=i, evidence={"ordered": po_qty_i, "billed_before": billed, "invoiced": qty}, owner="Vendor"))
            res["checks"].append({"name": "quantity", "ok": False, "note": note})
        elif qty > unbilled_recv + 1e-9:
            qty_ok = False
            if unbilled_recv <= 0:
                note = (f"{qty:g} invoiced, but no unbilled goods receipt is posted "
                        f"(received {received:g}, billed {billed:g}). The goods may have arrived and not yet been receipted.")
                findings.append(finding("MISSING_RECEIPT", f"Line {i}: {note}", variance=qty * po_price, line=i,
                                        evidence={"received": received, "billed_before": billed, "invoiced": qty}))
            else:
                note = f"Invoiced {qty:g} but only {unbilled_recv:g} received and unbilled (received {received:g}, billed {billed:g})."
                findings.append(finding("QUANTITY_MISMATCH", f"Line {i}: {note}", variance=(qty - unbilled_recv) * po_price, line=i,
                                        evidence={"received": received, "billed_before": billed, "invoiced": qty}, owner="Receiving"))
            res["checks"].append({"name": "quantity", "ok": False, "note": note})
        else:
            res["checks"].append({"name": "quantity", "ok": True,
                                  "note": f"{qty:g} invoiced <= {unbilled_recv:g} received & unbilled (PO balance after: {remaining_order - qty:g})."})
        # --- price
        diff = price - po_price
        if abs(diff) > 1e-9:
            pct, var = abs(diff) / po_price * 100, diff * qty
            within = pct <= tol["price_pct"] and abs(var) <= tol["price_abs_usd"]
            if within and abs(var) <= POLICY["auto_clear_max_usd"] and qty_ok:
                msg = (f"Line {i}: {money(price)} vs PO {money(po_price)} ({pct:.2f}%, {money(abs(var))} total). Auto-cleared: "
                       f"(1) low value <= {money(POLICY['auto_clear_max_usd'])}, (2) clear evidence: exact item + PO + receipt, "
                       f"(3) defined policy: within {tol['price_pct']}% / {money(tol['price_abs_usd'])} tolerance for {vendor['name'] if vendor else 'vendor'}.")
                cleared.append({"line": i, "variance": round(var, 2), "message": msg})
                res["checks"].append({"name": "price", "ok": True, "note": msg})
            elif within:
                res["checks"].append({"name": "price", "ok": True,
                                      "note": f"{money(price)} vs PO {money(po_price)}: {pct:.2f}% / {money(abs(var))}, inside vendor tolerance."})
            else:
                direction = "above" if diff > 0 else "below"
                note = (f"{money(price)} is {pct:.1f}% {direction} PO price {money(po_price)} "
                        f"(variance {money(var)} on {qty:g} units; vendor tolerance {tol['price_pct']}% / {money(tol['price_abs_usd'])}).")
                findings.append(finding("PRICE_VARIANCE", f"Line {i} ({l.get('description')}): {note}", variance=abs(var), line=i,
                                        evidence={"invoice_price": price, "po_price": po_price, "signed_variance": round(var, 2)}))
                res["checks"].append({"name": "price", "ok": False, "note": note})
        else:
            res["checks"].append({"name": "price", "ok": True, "note": f"{money(price)} equals PO price."})
        if qty_ok:
            posted.append({"po_line": pl["line"], "qty": qty})
        results.append(res)

    # offsetting price variances: total can look right while lines are wrong
    pv = [f for f in findings if f["code"] == "PRICE_VARIANCE"]
    if len(pv) >= 1:
        net = sum(f["evidence"]["signed_variance"] for f in pv)
        if abs(net) < max(1.0, 0.001 * (ex.get("total") or 0)) and len(pv) >= 2:
            for f in pv:
                f["detail"] += f" Line variances offset (net {money(net)}), so the invoice TOTAL looks fine; only line-level matching exposes this."

    # tax
    po_rate = po.get("tax_rate", 0.0)
    exp_tax = round(goods_total * po_rate, 2)
    inv_tax = ex.get("tax_amount") or 0.0
    if abs(inv_tax - exp_tax) > POLICY["tax_tolerance_usd"]:
        findings.append(finding("UNLISTED_CHARGE", f"Tax {money(inv_tax)} vs expected {money(exp_tax)} ({po_rate:.0%} of goods {money(goods_total)}).",
                                variance=abs(inv_tax - exp_tax), evidence={"expected_tax": exp_tax, "invoice_tax": inv_tax, "kind": "tax"}))
    # freight & surcharges
    for c in ex.get("charges", []):
        amt = c.get("amount") or 0
        if amt <= 0:
            continue
        if po.get("freight_allowed"):
            results.append({"inv_line": None, "description": c["description"], "inv_total": amt,
                            "checks": [{"name": "charge", "ok": True, "note": "Freight permitted on this PO."}]})
        elif amt <= POLICY["auto_clear_max_usd"]:
            cleared.append({"line": None, "variance": amt, "message": f"{c['description']} {money(amt)} not on PO but within the {money(POLICY['auto_clear_max_usd'])} auto-clear policy."})
        else:
            findings.append(finding("UNLISTED_CHARGE", f"'{c['description']}' {money(amt)} is billed but {po['po_number']} allows no freight/surcharges; core PO lines may match perfectly.",
                                    variance=amt, evidence={"kind": c.get("kind"), "amount": amt}))
    return findings, results, cleared, posted


# ---------------------------------------------------------------- stage 7: duplicates + timing
def norm_inv(n: str | None) -> str:
    return norm_alnum(n)


def check_duplicates(ex: dict, vendor: dict | None, po_number: str | None) -> tuple[list[dict], list[str]]:
    findings, notes = [], []
    if not vendor or not ex.get("invoice_number"):
        return findings, ["Duplicate screen skipped: vendor or invoice number unavailable."]
    mine = norm_inv(ex["invoice_number"])
    total = ex.get("total") or 0
    tol = POLICY["duplicate_amount_tolerance_pct"] / 100
    for e in store.ledger_all(vendor["id"]):
        other = norm_inv(e["invoice_number"])
        amt_close = total and abs((e["total"] or 0) - total) <= tol * total
        if mine == other:
            findings.append(finding("DUPLICATE_INVOICE",
                                    f"Invoice number {ex['invoice_number']} was already processed for {vendor['name']} (total {money(e['total'])}, {e['invoice_date']}).",
                                    evidence={"type": "exact", "original": e["invoice_number"]}))
        elif amt_close and (SequenceMatcher(None, mine, other).ratio() >= 0.85 or mine.startswith(other) or other.startswith(mine)):
            findings.append(finding("DUPLICATE_INVOICE",
                                    f"{ex['invoice_number']} is near-identical to already-processed {e['invoice_number']} (same vendor, "
                                    f"amount {money(total)} vs {money(e['total'])}). A suffix/prefix change is a classic way to evade exact-match checks.",
                                    evidence={"type": "fuzzy-number", "original": e["invoice_number"]}))
        elif amt_close and po_number and e["po_number"] == po_number and ex.get("invoice_date") and e["invoice_date"]:
            try:
                gap = abs((datetime.fromisoformat(ex["invoice_date"]) - datetime.fromisoformat(e["invoice_date"])).days)
            except ValueError:
                gap = 999
            if gap <= 45:
                findings.append(finding("DUPLICATE_INVOICE",
                                        f"Same vendor, same PO ({po_number}) and same amount as {e['invoice_number']} within {gap} days under a different number.",
                                        evidence={"type": "same-amount-po", "original": e["invoice_number"]}))
    if not findings:
        notes.append(f"No duplicate among {len(store.ledger_all(vendor['id']))} processed invoices for this vendor (exact, fuzzy-number, same amount+PO).")
    return findings, notes


def timing_flags(ex: dict) -> list[str]:
    flags = []
    try:
        d = date.fromisoformat(ex["invoice_date"])
    except (KeyError, TypeError, ValueError):
        return flags
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    days_left = (nxt - d).days - 1
    if days_left <= 2:
        kind = "year-end" if d.month == 12 else "quarter-end" if d.month in (3, 6, 9) else "month-end"
        flags.append(f"Invoice dated {days_left} day(s) before {kind} close.")
    for h in POLICY["holidays"]:
        hd = date.fromisoformat(h)
        if 0 <= (hd - d).days <= 3:
            flags.append(f"Invoice dated just before a holiday ({h}).")
    return flags


# ---------------------------------------------------------------- stage 8: decision
def decide(ex: dict | None, findings: list[dict], cleared: list[dict], timing: list[str]) -> dict:
    risk = 0
    weights = {"BANK_DETAIL_CHANGE": 70, "DUPLICATE_INVOICE": 55, "UNRECOGNIZED_VENDOR": 50, "VENDOR_IDENTITY_MISMATCH": 60,
               "PO_VENDOR_MISMATCH": 45}
    for f in findings:
        risk += weights.get(f["code"], 8 if f["severity"] == "exception" else 4)
    if ex and ex.get("urgency_language"):
        risk += 10
    if ex and ex.get("bank_change_notice"):
        risk += 10
    risk += 8 * len(timing)
    risk = min(100, risk)

    codes = [f["code"] for f in findings]
    total = (ex or {}).get("total") or 0
    period_flag = bool(timing) and total >= POLICY["period_end_review_min_usd"]
    if "UNREADABLE" in codes:
        code = "UNREADABLE"
    else:
        holds = [c for c in HOLD_PRIORITY if c in codes]
        if holds:
            code = holds[0]
        elif "MISSING_FIELDS" in codes:
            code = "MISSING_FIELDS"
        else:
            exc = [f for f in findings if f["severity"] == "exception"]
            if exc:
                code = max(exc, key=lambda f: f["variance"])["code"]  # tag by the largest variance
            elif period_flag:
                code = "PERIOD_END_REVIEW"
            else:
                code = "AUTO_APPROVED"
    status, owner, title, nxt = CODES[code]
    primary = next((f for f in findings if f["code"] == code), None)
    if code == "PERIOD_END_REVIEW":
        primary = finding("PERIOD_END_REVIEW", f"Invoice of {money(total)} is otherwise clean but " + " ".join(timing), evidence={"timing": timing})
        findings.append(primary)
    if primary and primary.get("owner"):
        owner = primary["owner"]
    others = [f for f in findings if f['code'] != code] if status != 'INFO_NEEDED' else []
    if code == "AUTO_APPROVED":
        summary = "All checks passed: vendor verified, bank matches master, PO matched line by line, receipts cover the quantities, no duplicate."
        if cleared:
            summary += f" {len(cleared)} minor variance(s) auto-cleared under policy."
    else:
        summary = primary["detail"] if primary else title
        if others:
            summary += f" Also found: " + "; ".join(sorted({o['code'].replace('_', ' ').lower() for o in others})) + "."
    return {"status": status, "code": code, "title": title, "owner": owner, "summary": summary, "next_action": nxt,
            "risk": risk, "primary_variance": primary["variance"] if primary else 0,
            "findings_count": len(findings), "auto_cleared": len(cleared)}

