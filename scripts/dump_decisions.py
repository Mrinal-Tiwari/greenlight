"""Run every sample through the pipeline and print the decisions (debug aid)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config, pipeline, store  # noqa: E402

store.reset()
for s in json.loads((config.SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8")):
    pdf = (config.SAMPLES_DIR / s["file"]).read_bytes()
    rid = store.create_run(s["file"], pipeline.sha256(pdf), pdf)
    pipeline.run_pipeline(rid, 0)
    d = store.get_run(rid)["decision"]
    print(f"{s['file'][:36]:36} {d['status']:11} {d['code']:20} owner={d['owner']} risk={d['risk']}\n    {d['summary'][:400]}")
