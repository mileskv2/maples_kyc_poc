"""Would the local model work as a second reader for ID fields?

Today an ID field is green when the MRZ and the printed zone agree. The combined approach adds a rule:
also green when the MRZ and the model agree. This scores that rule on the 40 demo investors: how many
more fields turn green, and whether any wrong value turns green with them (the one thing we can't allow).

    local_llm/.venv/bin/python -m local_llm.combine qwen3-vl-8b        # add "crop" for the cropped run
"""

import json
import sys
from pathlib import Path

from validate.checks import same

RESULTS = Path("local_llm/results")


def main(model_name, suffix=""):
    pipeline = json.loads((RESULTS / "pipeline_reads_demo.json").read_text())
    model = json.loads((RESULTS / f"{model_name}_demo{suffix}.json").read_text())

    rows = []
    for r in model["fields"]:
        if r["document"] != "id" or r["investor_id"] not in pipeline:
            continue
        p = pipeline[r["investor_id"]]
        mrz = p["mrz"].get(r["field"])
        now_green = p["lights"].get(r["field"]) == "green"
        model_agrees = same(r["value"], mrz)
        # The model reads the same MRZ characters and can repeat the OCR's slip (O/0 in a document
        # number). Same rule as the printed zone: the model's agreement can't overrule a failed check digit.
        checks = p.get("checks", {})
        safe_agrees = model_agrees and (r["field"] not in checks or checks[r["field"]])
        rows.append({"investor_id": r["investor_id"], "field": r["field"], "expected": r["expected"],
                     "mrz": mrz, "model": r["value"], "now_green": now_green,
                     "new_green": now_green or model_agrees,
                     "safe_green": now_green or safe_agrees,
                     "mrz_correct": same(mrz, r["expected"])})

    def report(label, key):
        greens = [x for x in rows if x[key]]
        wrong = [x for x in greens if not x["mrz_correct"]]
        print(f"{label:34} {len(greens)}/{len(rows)} ID fields green "
              f"({100 * len(greens) / len(rows):.0f}%), wrong greens: {len(wrong)}")
        return wrong

    print(f"Model: {model_name}{suffix}, 40 demo investors, ID fields only")
    report("Today (MRZ + printed zone)", "now_green")
    wrong = report("With the model (MRZ + model too)", "new_green")
    for x in wrong:
        print(f"  WRONG GREEN {x['investor_id']} {x['field']}: MRZ and model both said {x['mrz']!r}, "
              f"answer key {x['expected']!r}")
    report("Safer: check digit must pass too", "safe_green")
    print("\nGreen ID fields per field, today -> safer rule:")
    for field in ("surname", "given_names", "date_of_birth", "nationality", "document_number", "expiry_date"):
        part = [x for x in rows if x["field"] == field]
        print(f"  {field:16} {sum(x['now_green'] for x in part):2}/{len(part)} -> {sum(x['safe_green'] for x in part):2}/{len(part)}")
    (RESULTS / f"combine_{model_name}{suffix}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], "_crop" if "crop" in sys.argv[2:] else "")
