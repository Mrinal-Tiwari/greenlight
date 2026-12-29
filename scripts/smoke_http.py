"""Smoke test against a running server: python scripts/smoke_http.py [base_url]"""
import json
import sys
import time

import httpx

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
c = httpx.Client(base_url=base, timeout=60)
print("health", c.get("/api/health").json())
c.post("/api/reset")


def stream(rid):
    n = 0
    with c.stream("GET", f"/api/runs/{rid}/stream") as r:
        for line in r.iter_lines():
            if line.startswith("event:"):
                ev = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and ev == "stage":
                d = json.loads(line[5:])
                if d["status"] != "running":
                    n += 1
                    print(f"  [{d['t']:>5}s] {d['stage']:9} {d['status']:5} {d['summary'][:90]}")
            elif line.startswith("data:") and ev == "done":
                return n


for name in ("12_bank_detail_hijack_acme.pdf",):
    rid = c.post(f"/api/samples/{name}/run").json()["id"]
    t = time.time()
    n = stream(rid)
    print("stages streamed:", n, "in", round(time.time() - t, 1), "s")
    run = c.get(f"/api/runs/{rid}").json()
    print("decision:", run["decision"]["code"], run["status"])
    r = c.post(f"/api/runs/{rid}/action", json={"action": "request_info", "reviewer": "alice", "note": "call vendor"})
    print("request_info ->", r.status_code, r.json()["message"])
    print("draft source:", r.json()["draft"]["source"], "| to:", r.json()["draft"]["to"])
    print(r.json()["draft"]["body"][:600])
    r = c.post(f"/api/runs/{rid}/action", json={"action": "approve", "reviewer": "alice", "note": "x", "oob_verified": False})
    print("approve w/o OOB ->", r.status_code, r.json())
print("stats", {k: v for k, v in c.get("/api/stats").json().items() if k in ("total", "touchless_rate", "needs_review")})
r = c.post("/api/runs", files={"file": ("notes.txt", b"hello", "text/plain")})
print("non-pdf upload ->", r.status_code, r.json())
r = c.post("/api/run-all-samples")
print("batch", r.json())
while c.get("/api/stats").json()["batch"]["running"]:
    time.sleep(1)
s = c.get("/api/stats").json()
print("after batch:", s["total"], s["by_status"], "touchless", s["touchless_rate"], "needs_review", s["needs_review"])
