# Greenlight: from PDF to decision (PS-1)

Takes a vendor invoice PDF (digital or scanned), extracts it, checks vendor, bank account, PO, goods receipts and duplicates **line by line**, then returns a reasoned decision: Ready to Pay (verified clean), Needs Review (a routed exception), Fraud Risk (a hold), or Information Missing. Nothing is approved or posted automatically: a reviewer approves, and approving posts the invoice to the ledger. Every stage streams live to the UI. A dashboard shows history, status and outputs. Reviewers can Approve / Reject / Request info, with a drafted follow-up email.

## Run it locally

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
copy .env.example .env        # then put your Gemini key in .env
.\.venv\Scripts\python -m uvicorn app.main:app --port 8000
```
Open http://127.0.0.1:8000. Click **Run all 14 samples** for a populated dashboard.

Without a key (or with `USE_LLM=0`) the app still runs on the rule-based parser. Extractions for the 14 samples are cached in `data/extract_cache/`, so the demo does not depend on the network.

Tests: `.\.venv\Scripts\python -m pytest -q` (all 14 samples end-to-end, grounding guard, reviewer approval and ledger posting).

## Deploy on Render (free)
1. Push this folder to a GitHub repo (`.env` is git-ignored; do **not** commit keys).
2. Render dashboard: **New + > Blueprint**, pick the repo. `render.yaml` is picked up automatically.
3. When prompted, set `GEMINI_API_KEY`. Deploy.
4. Free instances sleep after ~15 min idle (first request takes ~30-60 s). Open the URL a minute before an interview. Data lives in SQLite on ephemeral disk; it re-seeds on every start, and **Run all samples** rebuilds the dashboard in seconds.

## How it works

| # | Stage | What it does |
|---|-------|--------------|
| 1 | Ingest | Detects digital vs scanned PDF, hashes the file |
| 2 | Extract | Gemini reads the PDF (vision, so scans work). Falls back to a rule-based parser. Result cache by file hash |
| 3 | Validate | Required fields present? Do lines + charges + tax equal the stated total? |
| 4 | Vendor and bank | Vendor in master (name + tax ID)? Bank account equals master? "We changed banks" notice? |
| 5 | PO | Explicit PO, or inferred only if every line fits exactly one open PO. Never guesses |
| 6 | 3-way match | Per line: UoM, quantity vs ordered, received and already billed (cumulative across split invoices), price vs vendor-specific tolerance, tax, freight |
| 7 | Duplicate and fraud | Exact / fuzzy invoice number, same amount + PO, month/quarter-end and pre-holiday timing, urgency language |
| 8 | Decision | Largest-variance line tags the category; hold reasons outrank exceptions; risk score; owner |

**LLM guardrail (grounding check).** In testing, Gemini once *computed* a missing invoice total. Any total, invoice number, PO or date that is not literally printed in the PDF's text layer (total must be on a "total" line) is blanked, so the completeness check asks the vendor instead of trusting an invented number.

**Auto-clear policy (3-part test).** A variance is cleared without a human only if it is (1) low value (<= $25), (2) backed by clear evidence (exact item, PO and receipt), and (3) inside a defined per-vendor tolerance.

### Decisions and owners
| Code | Status | Routes to |
|------|--------|-----------|
| AUTO_APPROVED | Ready to Pay | the reviewer approves it (that posts it to the ledger) |
| MISSING_RECEIPT | Exception | Receiving (not the vendor) |
| QUANTITY_MISMATCH | Exception | Vendor (over PO balance) / Receiving (short receipt) |
| PRICE_VARIANCE, UOM_MISMATCH, UNLISTED_CHARGE, NO_PO | Exception | Procurement |
| UNRECOGNIZED_VENDOR | **HOLD** | Vendor Onboarding |
| BANK_DETAIL_CHANGE, DUPLICATE_INVOICE | **HOLD** | AP Lead / fraud review |
| MISSING_FIELDS, UNREADABLE | Info needed | Vendor |

## The edge cases (demo script)
1. **Bank-detail hijack** (`12_...`): a forged Acme invoice identical to a real one except the account, "new account goes live today", quarter-end date. HOLD, risk 100. A single reviewer can approve, reject or request info in one click; the note is optional.
2. **Duplicate with altered number** (`11_...`): `INV-A-2041A` vs paid `INV-A-2041`. Exact-match checks miss it; fuzzy number + same amount + same PO catches it.
3. **Split PO and invoice-beat-receipt** (`03`, `04`, `05`): partial billing is checked against cumulative received-and-unbilled balances. Over-billing goes to the vendor. A missing goods receipt goes to **Receiving**.
4. **Messy input** (`13`, `14`): missing invoice number/date/total gets a request for info, never a guess; a skewed, noisy scan is read by the vision model.

Also built: inflated line hidden by a correct total (`07`), unit-of-measure mismatch (`06`), unlisted freight/surcharge (`08`), non-PO invoice (`09`), **unrecognized vendor -> HOLD, needs onboarding** (`10`), rounding auto-clear (`02`).

Suggested order for a 5-minute video: 01 (happy) -> 12 (bank hijack, live reviewer approval) -> 07 (line swap) -> 05 (routing to Receiving) -> dashboard.

## Assumptions (state these in the interview)
- Master data (vendors, POs, receipts, tolerances) is mock data in `data/*.json`; production would read from the ERP.
- Receipts and PO balances are cumulative per PO line, so processing order matters (use **Reset data** between demo takes).
- The ledger of "processed invoices" starts with 2 seeded invoices and grows only when a reviewer clicks **Approve** (the pipeline never posts on its own). Re-uploading an approved invoice is then flagged as a duplicate, and the Master Sheet ledger and billed quantities update immediately.
- Period-end rule: invoices >= $5,000 dated in the last 2 days of a month are sent to AP Lead for a second look even if otherwise clean.
- Emails are drafts only; nothing is sent.

## Known limits / what's next
- No OCR without the LLM: scanned PDFs need Gemini (or the cache).
- Tolerances are per vendor; per-item and per-subsidiary scoping would extend the same table.
- Real email/ERP integrations, auth, and a persistent database.

## Security note
Keys live only in `.env` / the Render dashboard. If a key has ever been pasted into chat or a screenshot, rotate it.
