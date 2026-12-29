"""Call Gemini once per sample and store the result in data/extract_cache (keyed by file hash)."""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config, extract, pipeline  # noqa: E402


def one(s):
    pdf = (config.SAMPLES_DIR / s["file"]).read_bytes()
    sha = pipeline.sha256(pdf)
    text, _ = extract.pdf_text(pdf)
    t = time.time()
    res = extract.extract(pdf, sha, text)
    return s["file"], res["source"], round(time.time() - t, 1), res["note"]


if __name__ == "__main__":
    items = json.loads((config.SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))
    print("LLM enabled:", config.USE_LLM, config.GEMINI_MODELS)
    with ThreadPoolExecutor(4) as ex:
        for r in ex.map(one, items):
            print(r)
