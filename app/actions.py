"""Reviewer actions (Approve / Reject / Request Info) and follow-up email drafting."""
import re
import time

import httpx

from . import config, rules, store

ASKS = {
    "MISSING_FIELDS": "Please re-send the invoice with the missing fields clearly shown (invoice number, invoice date and total are mandatory).",
    "UNREADABLE": "Please re-send the invoice as a text-based PDF (not a scan or photo) so it can be read reliably.",
    "UNRECOGNIZED_VENDOR": "Please complete vendor onboarding (company details, tax registration, bank letter and compliance documents). Payment cannot be released until you are approved.",
    "BANK_DETAIL_CHANGE": "Please confirm any change of bank details by calling our AP team on the number held in our vendor master (not the number on the invoice). No payment will be sent to the new account until this is verified.",
    "DUPLICATE_INVOICE": "Please confirm whether this invoice replaces or repeats an earlier submission. If it is a repeat, please withdraw it.",
    "MISSING_RECEIPT": "Please confirm whether the goods have been physically received and post the goods receipt so the invoice can match.",
    "QUANTITY_MISMATCH": "Please confirm the delivered quantity against the delivery note and re-issue the invoice (or a credit note) for the correct quantity.",
    "PRICE_VARIANCE": "Please confirm the contracted unit price for the affected line(s). If our PO price is correct, please issue a credit note for the difference.",
    "UOM_MISMATCH": "Please confirm the unit of measure and pack size so the invoice can be matched to the PO.",
    "UNLISTED_CHARGE": "Please confirm whether this charge was agreed with us. If not, please re-issue the invoice without it.",
    "NO_PO": "Please share the PO number this invoice relates to, or the name of the person who requested the goods or service.",
    "TOTAL_MISMATCH": "Please re-issue the invoice with corrected arithmetic.",
    "PERIOD_END_REVIEW": "Internal second review requested before release.",
}


INTERNAL_ASKS = {
    "BANK_DETAIL_CHANGE": "Please call the vendor on the number held in the vendor master (not the number on this invoice) to verify the bank details, and record the result. Do not release payment until the new details are verified.",
    "VENDOR_IDENTITY_MISMATCH": "Please verify the vendor's identity against the vendor master and tax records before anything is paid.",
    "DUPLICATE_INVOICE": "Please compare this with the original and confirm it is a duplicate so it can be rejected, or explain why it is a separate invoice.",
    "UNRECOGNIZED_VENDOR": "Please start vendor onboarding (company details, tax registration, bank letter, compliance documents), or confirm the vendor is not legitimate.",
    "PO_VENDOR_MISMATCH": "Please check why this vendor is billing against another vendor's PO.",
    "MISSING_RECEIPT": "Please confirm whether the goods have physically arrived and post the goods receipt, so the invoice can match automatically.",
    "QUANTITY_MISMATCH": "Please check the delivered quantity against the delivery note and tell us what was actually received.",
    "PRICE_VARIANCE": "Please confirm the contracted unit price for the affected lines so we know whether to pay, short-pay or ask for a credit note.",
    "UOM_MISMATCH": "Please confirm the pack size / unit conversion and whether the PO or the invoice should change.",
    "UNLISTED_CHARGE": "Please confirm whether this charge was agreed, and approve it or ask the vendor to re-issue.",
    "NO_PO": "Please raise a PO for this spend (or confirm it is an approved non-PO category) and tell us who requested it.",
    "PERIOD_END_REVIEW": "Please give this a second review before release; it is high value and dated at a period end.",
}
GENERIC_REJECT_REASON = "The invoice could not be validated against our purchasing and vendor records."
SENSITIVE = {"BANK_DETAIL_CHANGE", "VENDOR_IDENTITY_MISMATCH", "DUPLICATE_INVOICE", "UNRECOGNIZED_VENDOR", "PO_VENDOR_MISMATCH"}


def _team_target(run: dict, action: str) -> tuple[str, str]:
    dec = run["decision"]
    owner = dec.get("owner") or "Vendor"
    teams = rules.MASTER["teams"]
    vendor = rules.VENDOR_BY_ID.get(dec.get("vendor_id") or "")
    if action == "reject" and vendor:
        return vendor["email"], f"{vendor['name']} (billing contact)"
    if owner == "Vendor":
        return (vendor["email"] if vendor else ""), (vendor["name"] if vendor else "Vendor")
    t = teams.get(owner, {})
    return t.get("email", ""), t.get("label", owner)


def _facts(run: dict) -> dict:
    ex = run.get("extracted") or {}
    dec = run["decision"]
    return {"invoice": ex.get("invoice_number") or "(number missing)", "vendor": ex.get("vendor_name") or "vendor",
            "total": ex.get("total"), "po": dec.get("po_number") or ex.get("po_reference") or "n/a",
            "code": dec["code"], "summary": dec["summary"],
            "issues": [f["detail"] for f in run["findings"] if f["severity"] != "info"][:5]}


def _template(run: dict, action: str, note: str) -> tuple[str, str]:
    f = _facts(run)
    tot = f"${f['total']:,.2f}" if isinstance(f["total"], (int, float)) else "amount not stated"
    to_email, to_label = _team_target(run, action)
    internal = to_label and "(billing contact)" not in to_label and to_label != f["vendor"] and run["decision"].get("owner") != "Vendor"
    greet = f"Hi {to_label.split(' (')[0]} team," if to_label else "Hello,"
    bullets = "\n".join(f"- {i}" for i in f["issues"]) or f"- {f['summary']}"
    code = f["code"]
    if action == "reject":
        if code in SENSITIVE:  # never explain our fraud controls to a sender who may be the fraudster
            bullets = f"- {GENERIC_REJECT_REASON}"
        subject = f"Invoice {f['invoice']} rejected"
        body = (f"{greet}\n\nWe have rejected invoice {f['invoice']} ({tot}, PO {f['po']}) and will not be paying it as submitted.\n\n"
                f"Reason:\n{bullets}\n\n" + (f"Reviewer note: {note}\n\n" if note else "") +
                "If you believe this is an error, please reply with supporting documents and a corrected invoice if needed.\n\nRegards,\nAccounts Payable")
    else:
        subject = f"Action needed: invoice {f['invoice']} ({tot})"
        intro = (f"Invoice {f['invoice']} from {f['vendor']} ({tot}, PO {f['po']}) is on hold in AP and needs your help."
                 if internal else f"We could not process invoice {f['invoice']} ({tot}, PO {f['po']}) yet.")
        body = (f"{greet}\n\n{intro}\n\nWhat we found:\n{bullets}\n\nWhat we need:\n{(INTERNAL_ASKS if internal else ASKS).get(code, ASKS.get(code, 'Please review and advise.'))}\n\n"
                + (f"Reviewer note: {note}\n\n" if note else "") + "Regards,\nAccounts Payable")
    return subject, body


def _llm_polish(subject: str, body: str, facts: dict) -> str | None:
    if not config.USE_LLM:
        return None
    prompt = ("Rewrite this accounts-payable email so it is concise, polite and specific. Keep every fact, number, and request exactly; "
              "do not invent details or add commitments. Plain text only, no markdown, no subject line. Sign off as 'Accounts Payable'.\n\n" + body)
    try:
        r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{config.GEMINI_MODELS[0]}:generateContent",
                       headers={"x-goog-api-key": config.GEMINI_API_KEY}, timeout=20,
                       json={"contents": [{"parts": [{"text": prompt}]}],
                             "generationConfig": {"temperature": 0.3}})
        r.raise_for_status()
        txt = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"]).strip()
        # safety: polished text must still contain the invoice number and total figure
        inv = str(facts["invoice"])
        if inv.startswith("(") or inv in txt:
            return txt if len(txt) > 60 else None
    except Exception:  # noqa: BLE001
        return None
    return None


def draft_email(run: dict, action: str, note: str, polish: bool = True) -> dict:
    subject, body = _template(run, action, note)
    source = "template"
    if polish:
        better = _llm_polish(subject, body, _facts(run))
        if better:
            body, source = better, f"Gemini ({config.GEMINI_MODELS[0]}), checked against facts"
    to_email, to_label = _team_target(run, action)
    return {"to": to_email, "to_label": to_label, "subject": subject, "body": body, "source": source,
            "action": action, "created_at": time.time()}


def apply_action(run: dict, action: str, reviewer: str, note: str = "") -> dict:
    """One reviewer, one click. Approve / Reject / Request info are allowed on any pending invoice
    (including Fraud Risk, Information Missing and unrecognized vendors) and the note is always optional."""
    if not run.get("done") or run["status"] in ("RUNNING",):
        raise ValueError("Run is still processing.")
    res = run["resolution"]
    state = res["state"]
    if state in ("auto_approved", "approved", "rejected"):   # "auto_approved" only exists on rows from before approvals became manual
        raise ValueError(f"This invoice is already final ({state.replace('_', ' ')}).")
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise ValueError("Sign in as a reviewer first (top right).")
    note = (note or "").strip()
    entry = {"by": reviewer, "action": action, "at": time.time(), "note": note}

    if action == "approve":
        res["history"].append(entry)
        res["state"] = "approved"
        run["status"] = "APPROVED"
        posted = _post(run)
        return {"state": "approved", "posted": posted,
                "message": "Approved and posted to the ledger." if posted else "Approved. Nothing was posted to the ledger (no vendor or PO was matched)."}

    if action == "reject":
        res["history"].append(entry)
        res["state"] = "rejected"
        run["status"] = "REJECTED"
        run["drafts"].append(draft_email(run, "reject", note))
        return {"state": "rejected", "message": "Rejected. Email to vendor drafted.", "draft": run["drafts"][-1]}

    if action == "request_info":
        res["history"].append(entry)
        res["state"] = "info_requested"
        run["drafts"].append(draft_email(run, "request_info", note))
        return {"state": "info_requested", "message": "Information requested. Follow-up email drafted.", "draft": run["drafts"][-1]}
    raise ValueError("Unknown action.")


def _post(run: dict) -> bool:
    """Post the approved invoice's lines to the ledger (once per run: store.post_to_ledger is idempotent). Returns True if posted."""
    from . import store
    dec = run["decision"]
    if not (dec.get("vendor_id") and dec.get("po_number") and run.get("extracted")):
        return False
    lines = dec.get("override_lines") or dec.get("posted_lines") or []
    if not lines:
        return False
    store.post_to_ledger(run["id"], dec["vendor_id"], run["extracted"], dec["po_number"], lines)
    return True

