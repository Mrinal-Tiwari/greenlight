"""The 8-stage invoice pipeline. Each stage appends an event to the run so the UI can stream it live."""
import hashlib
import time
import traceback

from . import config, extract, rules, store

STAGES = [
    ("ingest", "Ingest document"),
    ("extract", "Extract fields"),
    ("validate", "Validate completeness"),
    ("vendor", "Verify vendor & bank"),
    ("po", "Find purchase order"),
    ("match", "3-way line match"),
    ("fraud", "Duplicate & fraud screen"),
    ("decision", "Decision"),
]


class Runner:
    def __init__(self, run_id: str, pace_ms: int | None = None):
        self.pace_ms = config.PACE_MS if pace_ms is None else pace_ms
        self.run = store.get_run(run_id)
        self.t0 = time.time()

    def emit(self, stage: str, status: str, summary: str, detail: dict | None = None, pace: bool = True):
        title = dict(STAGES)[stage]
        self.run["events"].append({"stage": stage, "status": status, "title": title, "summary": summary,
                                   "detail": detail or {}, "t": round(time.time() - self.t0, 2)})
        store.save_run(self.run)
        if pace and status != "running":
            time.sleep(self.pace_ms / 1000)


def run_pipeline(run_id: str, pace_ms: int | None = None) -> None:
    r = Runner(run_id, pace_ms)
    try:
        _run(r)
    except Exception as e:  # noqa: BLE001 - never leave a run hanging
        traceback.print_exc()
        r.run["status"] = "ERROR"
        r.run["decision"] = {"status": "ERROR", "code": "ERROR", "title": "Processing error", "owner": "AP Lead",
                             "summary": f"Unexpected error: {type(e).__name__}: {e}", "next_action": "Process manually.", "risk": 0}
        r.run["done"] = True
        store.save_run(r.run)


def _run(r: Runner):
    run = r.run
    pdf = store.get_pdf(run["id"])
    findings: list[dict] = []
    cleared: list[dict] = []
    posted: list[dict] = []
    timing: list[str] = []
    vendor = po = None
    results: list[dict] = []

    # 1 ingest
    r.emit("ingest", "running", "Reading PDFâ€¦", pace=False)
    text, pages = extract.pdf_text(pdf)
    digital = len(text.strip()) >= 40
    same = store.find_runs_by_hash(run["sha256"], run["id"])
    run["ingest"] = {"pages": pages, "chars": len(text.strip()), "kind": "digital (text layer)" if digital else "scanned image (no text layer)",
                     "bytes": len(pdf), "sha256": run["sha256"][:16], "seen_before": same}
    r.emit("ingest", "ok" if digital else "warn",
           f"{pages} page(s), {'machine-readable text' if digital else 'scanned image, needs vision/OCR'}"
           + (f". Identical file seen in earlier run {same[0]}." if same else ""), run["ingest"])

    # 2 extract
    r.emit("extract", "running", "Extracting invoice fieldsâ€¦", pace=False)
    res = extract.extract(pdf, run["sha256"], text)
    ex = res["data"]
    run["extracted"] = ex
    run["extraction"] = None
    if ex is None:
        findings.append(rules.finding("UNREADABLE", "Could not read the document: " + res["note"]))
        r.emit("extract", "fail", res["note"], {"source": res["source"]})
    else:
        r.emit("extract", "ok" if not res["note"] else "warn",
               f"Extracted via {res['source']}: {len(ex['lines'])} line(s), total {ex['total'] if ex['total'] is not None else 'n/a'}."
               + (f" {res['note']}" if res["note"] else ""), {"source": res["source"], "note": res["note"]})
    run["findings"] = findings

    if ex is not None:
        # 3 validate
        f, missing, warns = rules.check_completeness(ex)
        findings += f
        r.emit("validate", "fail" if missing else ("warn" if warns or f else "ok"),
               ("Missing: " + ", ".join(missing) + ". ") if missing else "All required fields present. "
               + ("; ".join(warns) if warns else ("Arithmetic issue found." if f else "Arithmetic checks out.")),
               {"missing": missing, "warnings": warns, "findings": [x["detail"] for x in f]})

        # 4 vendor
        vendor, f, notes = rules.check_vendor(ex)
        findings += f
        r.emit("vendor", "fail" if f else "ok", " ".join(notes[:1] + [x["detail"] for x in f]) if f else " ".join(notes),
               {"vendor": vendor["name"] if vendor else None, "notes": notes, "findings": [x["detail"] for x in f]})

        # 5 PO
        po, f, notes = rules.find_po(ex, vendor)
        findings += f
        r.emit("po", "fail" if f else "ok", (f"{po['po_number']} " if po else "") + (" ".join(notes) if notes else "") + (" " + f[0]["detail"] if f else ""),
               {"po": po["po_number"] if po else None, "notes": notes, "findings": [x["detail"] for x in f]})

        # 6 match
        if po:
            f, results, cleared, posted = rules.three_way_match(ex, po, vendor)
            findings += f
            bad = [x for x in f]
            r.emit("match", "fail" if bad else "ok",
                   (f"{len(bad)} line-level issue(s)." if bad else "All lines match PO price, quantity and receipts.")
                   + (f" {len(cleared)} variance(s) auto-cleared." if cleared else ""),
                   {"lines": results, "cleared": cleared, "po_number": po["po_number"]})
        else:
            r.emit("match", "skip", "Skipped: no PO to match against.", {"lines": []})

        # 7 fraud / duplicates
        f, notes = rules.check_duplicates(ex, vendor, po["po_number"] if po else None)
        findings += f
        timing = rules.timing_flags(ex)
        signals = list(notes)
        if ex.get("bank_change_notice"):
            signals.append("Document contains a 'change of bank details' notice.")
        if ex.get("urgency_language"):
            signals.append("Urgency / pressure language detected.")
        signals += timing
        r.emit("fraud", "fail" if f or any("bank" in s.lower() and "notice" in s.lower() for s in signals) else ("warn" if timing or ex.get("urgency_language") else "ok"),
               (f[0]["detail"] if f else (" ".join(signals) or "No duplicate or fraud signals.")),
               {"signals": signals, "findings": [x["detail"] for x in f]})
    else:
        for sid in ("validate", "vendor", "po", "match", "fraud"):
            r.emit(sid, "skip", "Skipped: nothing extracted.", pace=False)

    # 8 decision
    run["findings"] = findings
    d = rules.decide(ex, findings, cleared, timing)
    d.update({"vendor_id": vendor["id"] if vendor else None, "po_number": po["po_number"] if po else None,
              "posted_lines": posted, "override_lines": [{"po_line": x["po_line"], "qty": x["inv_qty"]} for x in results if x.get("po_line")], "auto_cleared_items": cleared, "timing": timing})
    run["decision"] = d
    # status "APPROVED" means verified clean (shown as Ready to Pay). Nothing is approved or posted to the
    # ledger here: only a reviewer's explicit Approve (app/actions.py) does that.
    run["status"] = d["status"]
    r.emit("decision", "ok" if d["status"] == "APPROVED" else "warn" if d["status"] in ("EXCEPTION", "INFO_NEEDED") else "fail",
           f"{d['title']}. {d['summary']}", {"code": d["code"], "owner": d["owner"], "risk": d["risk"]}, pace=False)
    run["done"] = True
    store.save_run(run)


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


