"""Save the main pipeline's ID reads (MRZ, printed zone, final light) so combine.py can test the
local model as a second reader next to them. Runs in the project's own environment (needs Tesseract):

    .venv/bin/python -m local_llm.pipeline_reads          # 40 demo investors, ~10 min
"""

import json
from pathlib import Path

from config import DEMO
from run_pipeline import process_investor
from validate.checks import mrz_date

OUT = Path("local_llm/results/pipeline_reads_demo.json")


def main():
    labels = json.loads((DEMO / "labels.json").read_text())
    reads = {}
    for truth in labels:
        _, records, raw = process_investor(DEMO / truth["investor_id"], truth)
        mrz = dict((raw.get("id") or {}).get("mrz") or {})
        # MRZ dates are YYMMDD; convert so they compare with the model's YYYY-MM-DD
        if mrz.get("date_of_birth"):
            mrz["date_of_birth"] = mrz_date(mrz["date_of_birth"], False)
        if mrz.get("expiry_date"):
            mrz["expiry_date"] = mrz_date(mrz["expiry_date"], True)
        printed = (raw.get("id") or {}).get("printed") or {}
        lights = {r["field"]: r["light"] for r in records if r["document"] != "subscription"}
        reads[truth["investor_id"]] = {"mrz": mrz, "printed_found": {k: v is not None for k, v in printed.items()},
                                       "checks": (raw.get("id") or {}).get("mrz_checks") or {}, "lights": lights}
        print(truth["investor_id"], flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(reads, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
