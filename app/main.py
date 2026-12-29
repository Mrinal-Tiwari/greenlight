import asyncio
import json
import threading
from collections import Counter
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import actions, config, pipeline, rules, store

app = FastAPI(title="Greenlight")
STATIC = Path(__file__).resolve().parent.parent / "static"
store.init()

MAX_BYTES = 10 * 1024 * 1024
batch_state = {"running": False, "done": 0, "total": 0}


def _manifest() -> list[dict]:
    p = config.SAMPLES_DIR / "manifest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def _start(filename: str, pdf: bytes, pace_ms: int | None = None, wait: bool = False) -> str:
    if not pdf.startswith(b"%PDF"):
        raise HTTPException(400, "That file is not a PDF.")
    if len(pdf) > MAX_BYTES:
        raise HTTPException(400, "PDF is larger than 10 MB.")
    run_id = store.create_run(filename[:120], pipeline.sha256(pdf), pdf)
    t = threading.Thread(target=pipeline.run_pipeline, args=(run_id, pace_ms), daemon=True)
    t.start()
    if wait:
        t.join()
    return run_id


@app.get("/api/health")
def health():
    return {"ok": True, "llm": config.USE_LLM, "model": config.GEMINI_MODELS[0] if config.USE_LLM else None}


@app.get("/api/samples")
def samples():
    return _manifest()


@app.post("/api/samples/{name}/run")
def run_sample(name: str):
    item = next((s for s in _manifest() if s["file"] == name), None)
    if not item:
        raise HTTPException(404, "Unknown sample")
    return {"id": _start(item["file"], (config.SAMPLES_DIR / item["file"]).read_bytes())}


@app.post("/api/runs")
async def upload(file: UploadFile = File(...)):
    data = await file.read()
    return {"id": _start(file.filename or "upload.pdf", data)}


@app.get("/api/runs")
def runs():
    return store.list_runs()


@app.get("/api/stats")
def stats():
    rs = [r for r in store.list_runs() if r["done"]]
    n = len(rs)
    by_status = Counter(r["status"] for r in rs)
    by_code = Counter(r["code"] for r in rs if r["code"] not in ("AUTO_APPROVED", None))
    approved_amt = sum(r["total"] or 0 for r in rs if r["status"] == "APPROVED")
    blocked_amt = sum(r["total"] or 0 for r in rs if r["status"] in ("HOLD", "EXCEPTION", "INFO_NEEDED"))
    risky_blocked = sum(r["total"] or 0 for r in rs if r["status"] == "HOLD" and r["code"] in
                        ("BANK_DETAIL_CHANGE", "DUPLICATE_INVOICE", "UNRECOGNIZED_VENDOR", "VENDOR_IDENTITY_MISMATCH", "PO_VENDOR_MISMATCH"))
    durs = [r["duration"] for r in rs if r["duration"]]
    return {"total": n, "by_status": by_status, "by_code": by_code,
            "touchless_rate": round(100 * sum(1 for r in rs if r["touchless"]) / n, 1) if n else 0,
            "exception_rate": round(100 * sum(1 for r in rs if r["status"] in ("EXCEPTION", "HOLD", "INFO_NEEDED")) / n, 1) if n else 0,
            "approved_amount": round(approved_amt, 2), "blocked_amount": round(blocked_amt, 2),
            "fraud_risk_blocked": round(risky_blocked, 2),
            # Ready to Pay (status APPROVED) still needs the reviewer's Approve click until its resolution leaves "none"
            "needs_review": sum(1 for r in rs if r["status"] in ("HOLD", "EXCEPTION", "INFO_NEEDED", "APPROVED") and r["resolution"] in ("none", "info_requested")),
            "avg_seconds": round(sum(durs) / len(durs), 1) if durs else 0,
            "batch": batch_state}


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str):
    r = store.get_run(run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    return r


@app.get("/api/runs/{run_id}/pdf")
def run_pdf(run_id: str):
    b = store.get_pdf(run_id)
    if b is None:
        raise HTTPException(404, "Not found")
    return Response(b, media_type="application/pdf", headers={"Content-Disposition": "inline"})


@app.get("/api/runs/{run_id}/stream")
async def stream(run_id: str):
    if not store.get_run(run_id):
        raise HTTPException(404, "Run not found")

    async def gen():
        sent = 0
        idle = 0
        while True:
            r = await asyncio.to_thread(store.get_run, run_id)
            evs = r["events"]
            while sent < len(evs):
                yield f"event: stage\ndata: {json.dumps(evs[sent])}\n\n"
                sent += 1
                idle = 0
            if r["done"]:
                yield f"event: done\ndata: {json.dumps({'id': run_id})}\n\n"
                return
            idle += 1
            if idle > 600:  # 2+ minutes with no progress
                yield "event: done\ndata: {}\n\n"
                return
            await asyncio.sleep(0.2)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class ActionBody(BaseModel):
    action: str
    reviewer: str = ""
    note: str = ""


_act_lock = threading.Lock()


@app.post("/api/runs/{run_id}/action")
def act(run_id: str, body: ActionBody):
    with _act_lock:   # one action at a time, so duplicate clicks cannot overwrite each other
        r = store.get_run(run_id)
        if not r:
            raise HTTPException(404, "Run not found")
        try:
            result = actions.apply_action(r, body.action, body.reviewer, body.note[:1000])
        except ValueError as e:
            raise HTTPException(400, str(e))
        store.save_run(r)
        return result


@app.post("/api/reset")
def reset():
    if batch_state["running"]:
        raise HTTPException(409, "A batch is running.")
    store.reset()
    return {"ok": True}


def _batch():
    items = _manifest()
    store.reset()
    batch_state.update(running=True, done=0, total=len(items))
    try:
        for s in items:
            _start(s["file"], (config.SAMPLES_DIR / s["file"]).read_bytes(), pace_ms=0, wait=True)
            batch_state["done"] += 1
    finally:
        batch_state["running"] = False


@app.post("/api/run-all-samples")
def run_all():
    if batch_state["running"]:
        raise HTTPException(409, "A batch is already running.")
    threading.Thread(target=_batch, daemon=True).start()
    return {"started": True}


@app.get("/api/reference")
def reference():
    """Read-only reference data for the Master Sheet: vendor master, POs with receipts and live billed
    quantities, and the processed-invoice ledger. Bank account numbers are masked to the last 4 digits."""
    ledger = store.ledger_all()
    billed: dict[tuple[str, int], float] = {}
    for e in ledger:                                   # cumulative billed qty per PO line, from the live ledger
        for ln in e["lines"]:
            k = (e["po_number"], int(ln["po_line"]))
            billed[k] = billed.get(k, 0.0) + float(ln["qty"])
    vname = {v["id"]: v["name"] for v in rules.MASTER["vendors"]}

    vendors = [{"id": v["id"], "name": v["name"], "tax_id": v["tax_id"], "email": v.get("email"),
                "bank_name": v["bank"]["bank_name"], "bank_last4": v["bank"]["account_number"][-4:],
                "price_pct": v["tolerance"]["price_pct"], "price_abs_usd": v["tolerance"]["price_abs_usd"]}
               for v in rules.MASTER["vendors"]]

    pos = []
    for p in rules.POS["purchase_orders"]:
        recv = rules.POS["receipts"].get(p["po_number"], {})
        lines = []
        for ln in p["lines"]:
            got, bil = float(recv.get(str(ln["line"]), 0)), billed.get((p["po_number"], int(ln["line"])), 0.0)
            lines.append({"line": ln["line"], "item_code": ln["item_code"], "description": ln["description"], "uom": ln["uom"],
                          "ordered": ln["qty"], "unit_price": ln["unit_price"], "received": got, "billed": bil,
                          "left_on_po": max(ln["qty"] - bil, 0), "billable_now": max(got - bil, 0)})
        pos.append({"po_number": p["po_number"], "vendor_id": p["vendor_id"], "vendor_name": vname.get(p["vendor_id"]),
                    "date": p["date"], "tax_rate": p.get("tax_rate", 0), "freight_allowed": bool(p.get("freight_allowed")),
                    "lines": lines})

    rows = [{"id": e["id"], "vendor_id": e["vendor_id"], "vendor_name": vname.get(e["vendor_id"]),
             "invoice_number": e["invoice_number"], "invoice_date": e["invoice_date"], "po_number": e["po_number"],
             "total": e["total"], "source": e["source"], "run_id": e.get("run_id"),
             "bank_last4": (e.get("bank_account") or "")[-4:] or None}
            for e in sorted(ledger, key=lambda r: r["id"], reverse=True)]
    return {"policy": rules.POLICY, "vendors": vendors, "pos": pos, "ledger": rows}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
