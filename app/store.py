"""SQLite persistence: runs (full JSON document per run) and the posted-invoice ledger."""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

from .config import DB_PATH, load_pos

_lock = threading.RLock()


@contextmanager
def _db():
    with _lock:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB_PATH, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()


def init(reset: bool = False) -> None:
    with _db() as con:
        if reset:
            con.executescript("DROP TABLE IF EXISTS runs; DROP TABLE IF EXISTS ledger;")
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, created_at REAL, filename TEXT, sha256 TEXT,
                status TEXT, code TEXT, vendor TEXT, invoice_number TEXT, total REAL,
                risk INTEGER, owner TEXT, resolution TEXT, done INTEGER DEFAULT 0,
                data TEXT, pdf BLOB);
            CREATE TABLE IF NOT EXISTS ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id TEXT, invoice_number TEXT,
                invoice_date TEXT, total REAL, po_number TEXT, bank_account TEXT,
                lines TEXT, source TEXT, run_id TEXT);
            """
        )
        if con.execute("SELECT COUNT(*) FROM ledger").fetchone()[0] == 0:
            for e in load_pos()["ledger_seed"]:
                con.execute(
                    "INSERT INTO ledger(vendor_id,invoice_number,invoice_date,total,po_number,bank_account,lines,source,run_id)"
                    " VALUES(?,?,?,?,?,?,?,?,NULL)",
                    (e["vendor_id"], e["invoice_number"], e["invoice_date"], e["total"], e["po_number"],
                     e["bank_account"], json.dumps(e["lines"]), e["source"]),
                )


def reset() -> None:
    init(reset=True)


# ---------------------------------------------------------------- runs
def create_run(filename: str, sha256: str, pdf: bytes) -> str:
    run_id = uuid.uuid4().hex[:10]
    data = {"events": [], "extracted": None, "findings": [], "decision": None,
            "resolution": {"state": "none", "history": []}, "drafts": [], "ingest": None}
    with _db() as con:
        con.execute(
            "INSERT INTO runs(id,created_at,filename,sha256,status,data,pdf,done) VALUES(?,?,?,?,?,?,?,0)",
            (run_id, time.time(), filename, sha256, "RUNNING", json.dumps(data), pdf),
        )
    return run_id


def get_run(run_id: str) -> dict | None:
    with _db() as con:
        r = con.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not r:
        return None
    d = json.loads(r["data"])
    d.update({"id": r["id"], "created_at": r["created_at"], "filename": r["filename"], "sha256": r["sha256"],
              "status": r["status"], "code": r["code"], "done": bool(r["done"]), "total": r["total"],
              "risk": r["risk"], "owner": r["owner"], "vendor": r["vendor"], "invoice_number": r["invoice_number"],
              "resolution_state": r["resolution"]})
    return d


def get_pdf(run_id: str) -> bytes | None:
    with _db() as con:
        r = con.execute("SELECT pdf FROM runs WHERE id=?", (run_id,)).fetchone()
    return r["pdf"] if r else None


def save_run(run: dict) -> None:
    """Persist a run document (as returned by get_run, mutated)."""
    dec = run.get("decision") or {}
    ex = run.get("extracted") or {}
    doc = {k: run[k] for k in ("events", "extracted", "findings", "decision", "resolution", "drafts", "ingest")}
    with _db() as con:
        con.execute(
            "UPDATE runs SET status=?, code=?, vendor=?, invoice_number=?, total=?, risk=?, owner=?, resolution=?,"
            " done=?, data=? WHERE id=?",
            (run.get("status"), dec.get("code"), ex.get("vendor_name"), ex.get("invoice_number"),
             ex.get("total"), dec.get("risk"), dec.get("owner"), run["resolution"]["state"],
             1 if run.get("done") else 0, json.dumps(doc), run["id"]),
        )


def list_runs() -> list[dict]:
    with _db() as con:
        rows = con.execute(
            "SELECT id,created_at,filename,status,code,vendor,invoice_number,total,risk,owner,resolution,done,data"
            " FROM runs ORDER BY created_at DESC").fetchall()
    out = []
    for r in rows:
        d = json.loads(r["data"])
        dec = d.get("decision") or {}
        evs = d.get("events") or []
        dur = None
        if r["done"] and evs:
            dur = round(evs[-1]["t"], 1)
        out.append({"id": r["id"], "created_at": r["created_at"], "filename": r["filename"], "status": r["status"],
                    "code": r["code"], "vendor": r["vendor"], "invoice_number": r["invoice_number"],
                    "total": r["total"], "risk": r["risk"], "owner": r["owner"], "resolution": r["resolution"],
                    "done": bool(r["done"]), "title": dec.get("title"), "duration": dur,
                    "touchless": dec.get("code") == "AUTO_APPROVED"})
    return out


def find_runs_by_hash(sha256: str, exclude: str) -> list[str]:
    with _db() as con:
        rows = con.execute("SELECT id FROM runs WHERE sha256=? AND id<>? AND done=1", (sha256, exclude)).fetchall()
    return [r["id"] for r in rows]


# ---------------------------------------------------------------- ledger
def ledger_all(vendor_id: str | None = None) -> list[dict]:
    with _db() as con:
        if vendor_id:
            rows = con.execute("SELECT * FROM ledger WHERE vendor_id=?", (vendor_id,)).fetchall()
        else:
            rows = con.execute("SELECT * FROM ledger").fetchall()
    return [dict(r, lines=json.loads(r["lines"])) for r in rows]


def billed_qty(po_number: str, po_line: int) -> float:
    total = 0.0
    with _db() as con:
        rows = con.execute("SELECT lines FROM ledger WHERE po_number=?", (po_number,)).fetchall()
    for r in rows:
        for ln in json.loads(r["lines"]):
            if int(ln["po_line"]) == int(po_line):
                total += float(ln["qty"])
    return total


def post_to_ledger(run_id: str, vendor_id: str, extracted: dict, po_number: str, lines: list[dict]) -> None:
    with _db() as con:
        if con.execute("SELECT 1 FROM ledger WHERE run_id=?", (run_id,)).fetchone():
            return
        con.execute(
            "INSERT INTO ledger(vendor_id,invoice_number,invoice_date,total,po_number,bank_account,lines,source,run_id)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (vendor_id, extracted.get("invoice_number"), extracted.get("invoice_date"), extracted.get("total"),
             po_number, ((extracted.get("bank") or {}).get("account_number")), json.dumps(lines), "run", run_id),
        )
