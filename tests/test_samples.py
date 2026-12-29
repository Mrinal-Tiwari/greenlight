"""End-to-end: every sample PDF through the real pipeline (rule-based path, no network)."""
import json
import tempfile

import pytest  # noqa: E402

from app import actions, config, extract, pipeline, store  # noqa: E402

config.CACHE_DIR = __import__("pathlib").Path(tempfile.mkdtemp())  # no cached LLM results in tests
MANIFEST = json.loads((config.SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))
OFFLINE_EXPECT = {"14_scanned_invoice_kestrel.pdf": "UNREADABLE"}


def run_sample(name):
    pdf = (config.SAMPLES_DIR / name).read_bytes()
    rid = store.create_run(name, pipeline.sha256(pdf), pdf)
    pipeline.run_pipeline(rid, pace_ms=0)
    return store.get_run(rid)


def approve(run, who="alice", note=""):
    """What the Approve button does: apply_action, then save the run (as the API does)."""
    out = actions.apply_action(run, "approve", who, note)
    store.save_run(run)
    return out


def ledger_rows(run):
    return [e for e in store.ledger_all() if e["run_id"] == run["id"]]


@pytest.fixture(autouse=True)
def fresh():
    store.reset()


@pytest.mark.parametrize("s", MANIFEST, ids=[s["file"] for s in MANIFEST])
def test_each_sample_in_isolation(s):
    r = run_sample(s["file"])
    assert r["done"]
    assert r["decision"]["code"] == OFFLINE_EXPECT.get(s["file"], s["expected"]), r["decision"]["summary"]
    assert len(r["events"]) >= 8


def test_split_po_chain_then_overbill():
    ok = run_sample("03_split_po_partial_northwind.pdf")
    assert ok["decision"]["code"] == "AUTO_APPROVED"
    approve(ok)  # only an approved (posted) invoice counts against the PO balance
    bad = run_sample("04_split_po_overbilled_northwind.pdf")
    assert bad["decision"]["code"] == "QUANTITY_MISMATCH"
    assert bad["decision"]["owner"] == "Vendor"  # remaining PO balance exceeded -> vendor, not receiving


def test_unapproved_invoice_is_not_a_duplicate_until_a_reviewer_approves_it():
    first = run_sample("01_happy_path_acme.pdf")
    assert first["decision"]["code"] == "AUTO_APPROVED"
    # nothing was posted, so an identical resubmission is not (yet) a duplicate
    assert run_sample("01_happy_path_acme.pdf")["decision"]["code"] == "AUTO_APPROVED"
    approve(first)
    assert run_sample("01_happy_path_acme.pdf")["decision"]["code"] == "DUPLICATE_INVOICE"


def test_ready_to_pay_is_not_approved_or_posted_by_the_pipeline():
    r = run_sample("01_happy_path_acme.pdf")
    assert r["status"] == "APPROVED" and r["decision"]["code"] == "AUTO_APPROVED"      # shown as Ready to Pay
    assert r["resolution"]["state"] == "none" and r["resolution"]["history"] == []     # still waiting for a human
    assert ledger_rows(r) == []
    assert store.billed_qty("PO-1001", 1) == 0


def test_approving_ready_to_pay_posts_to_the_ledger_exactly_once():
    r = run_sample("01_happy_path_acme.pdf")
    before = len(store.ledger_all())
    out = approve(r)
    assert out["state"] == "approved" and out["posted"] is True
    rows = ledger_rows(r)
    assert len(rows) == 1 and (rows[0]["invoice_number"], rows[0]["po_number"], rows[0]["source"]) == ("INV-A-2088", "PO-1001", "run")
    assert len(store.ledger_all()) == before + 1
    assert store.billed_qty("PO-1001", 1) == 50 and store.billed_qty("PO-1001", 3) == 120
    with pytest.raises(ValueError):                       # a second click cannot post it again
        actions.apply_action(r, "approve", "alice", "")
    assert len(store.ledger_all()) == before + 1


def test_master_sheet_api_shows_the_new_ledger_row_and_billed_quantities():
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app)
    r = run_sample("01_happy_path_acme.pdf")
    ref = client.get("/api/reference").json()
    assert not any(x["invoice_number"] == "INV-A-2088" for x in ref["ledger"])         # nothing yet
    # the real endpoint, no note and none of the old dual-control fields (a stale client may still send one)
    resp = client.post(f"/api/runs/{r['id']}/action", json={"action": "approve", "reviewer": "alice", "oob_verified": True})
    assert resp.status_code == 200 and resp.json()["state"] == "approved" and resp.json()["posted"] is True
    ref = client.get("/api/reference").json()
    row = next(x for x in ref["ledger"] if x["invoice_number"] == "INV-A-2088")
    assert row["source"] == "run" and row["po_number"] == "PO-1001" and row["total"] == 1566.0
    line1 = next(p for p in ref["pos"] if p["po_number"] == "PO-1001")["lines"][0]
    assert (line1["billed"], line1["left_on_po"], line1["billable_now"]) == (50, 0, 0)


def test_line_swap_has_offsetting_note_and_equal_total():
    r = run_sample("07_line_swap_same_total_helix.pdf")
    assert any("offset" in f["detail"] for f in r["findings"])
    assert r["extracted"]["total"] == 4706.40


def test_missing_receipt_routes_to_receiving_not_vendor():
    r = run_sample("05_invoice_beat_receipt_acme.pdf")
    assert r["decision"]["owner"] == "Receiving"


def test_fraud_risk_invoice_is_approved_by_a_single_reviewer_in_one_click():
    r = run_sample("12_bank_detail_hijack_acme.pdf")
    assert r["status"] == "HOLD" and r["decision"]["risk"] >= 70
    out = actions.apply_action(r, "approve", "alice", "")      # no second approver, no out-of-band flag, no note
    assert out["state"] == "approved" and r["status"] == "APPROVED"
    assert [h["by"] for h in r["resolution"]["history"]] == ["alice"]


def test_unrecognized_vendor_can_be_actioned_and_approving_it_posts_nothing():
    r = run_sample("10_unrecognized_vendor.pdf")
    assert r["decision"]["title"].startswith("HOLD: unrecognized vendor")
    out = actions.apply_action(r, "request_info", "alice")
    assert out["draft"]["to"] and "Onboarding" in out["draft"]["to_label"]
    before = len(store.ledger_all())
    out = actions.apply_action(r, "approve", "alice")          # still pending after request_info
    assert out["state"] == "approved" and out["posted"] is False   # no vendor id, so there is nothing to post
    assert len(store.ledger_all()) == before


@pytest.mark.parametrize("sample", ["01_happy_path_acme.pdf", "05_invoice_beat_receipt_acme.pdf",
                                    "13_missing_fields_helix.pdf", "12_bank_detail_hijack_acme.pdf"],
                         ids=["ready-to-pay", "needs-review", "information-missing", "fraud-risk"])
@pytest.mark.parametrize("action,state", [("approve", "approved"), ("reject", "rejected"), ("request_info", "info_requested")])
def test_every_action_works_on_every_status_with_a_blank_note(sample, action, state):
    r = run_sample(sample)
    assert actions.apply_action(r, action, "alice", "")["state"] == state
    assert r["resolution"]["history"][-1]["note"] == ""


def test_request_info_email_for_missing_fields_goes_to_vendor_and_lists_gaps():
    r = run_sample("13_missing_fields_helix.pdf")
    assert r["decision"]["code"] == "MISSING_FIELDS"
    out = actions.apply_action(r, "request_info", "alice")
    assert "invoice number" in out["draft"]["body"] and out["draft"]["to"].endswith("helixoffice.example")


def test_period_end_rule():
    from app import rules
    assert rules.timing_flags({"invoice_date": "2026-06-30"})
    assert not rules.timing_flags({"invoice_date": "2026-05-14"})


def test_non_pdf_rejected_by_parser():
    assert extract.rule_based("") ["lines"] == []
