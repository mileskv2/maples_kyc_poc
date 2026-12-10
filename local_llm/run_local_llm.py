"""Test open-source vision models, run locally, as a reader for the KYC documents.

    local_llm/.venv/bin/python -m local_llm.run_local_llm gemma3-4b            # the 6 samples
    local_llm/.venv/bin/python -m local_llm.run_local_llm qwen3-vl-8b demo     # all 40 investors
    local_llm/.venv/bin/python -m local_llm.run_local_llm qwen3-vl-8b demo 10  # first 10 only
    local_llm/.venv/bin/python -m local_llm.run_local_llm qwen3-vl-8b demo crop  # IDs cropped first

For every uploaded file the model gets the page image(s) and one instruction: say what the document
is, and copy out the KYC fields as JSON. Nothing leaves the machine. Answers are scored against the
same answer key (labels.json) and the same comparison (validate.checks.same) as the main pipeline,
so the numbers sit next to the OCR results without any conversion.
"""

import json
import re
import sys
import tempfile
import time
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps
from mlx_vlm import generate, load
from mlx_vlm.prompt_utils import apply_chat_template
from mlx_vlm.utils import load_config

from classify import classify
from config import DEMO, SAMPLES
from extract.id_document import document_crop
from prepare.sec_forms import FILL_SPOTS
from validate.checks import same, us_date

# 4-bit builds small enough for a 16 GB laptop. Two families, so one model's quirks don't decide.
MODELS = {
    "gemma3-4b": "mlx-community/gemma-3-4b-it-4bit",
    "qwen3-vl-8b": "mlx-community/Qwen3-VL-8B-Instruct-4bit",
}
MAX_SIDE = 1280      # long side in pixels: big enough to read an MRZ, small enough to stay fast
RESULTS = Path("local_llm/results")

ID_FIELDS = ["surname", "given_names", "date_of_birth", "nationality", "document_number", "expiry_date"]
SUB_FIELDS = ["full_name", "date_of_birth", "citizenship", "street", "city", "ssn", "phone", "email"]

# One instruction for every file: the model has to work out the document type itself, like classify.py.
# "Copy exactly" matters: the deck's chat test caught models 'correcting' unusual names.
PROMPT = """You are reading one page of an investor's KYC file. Reply with JSON only, no other text.

{
  "document_type": "passport" | "id_card" | "subscription" | "other",
  "surname": ..., "given_names": ..., "date_of_birth": "YYYY-MM-DD", "nationality": "3-letter code",
  "document_number": ..., "expiry_date": "YYYY-MM-DD",
  "full_name": ..., "citizenship": ..., "street": ..., "city": ..., "ssn": ..., "phone": ..., "email": ...
}

Document types:
- passport: a passport data page (photo, two lines of <<< characters at the bottom).
- id_card: either side of a national identity card (the back has three lines of <<< characters).
- subscription: a fund subscription agreement or investor form (subscriber name, address, SSN...).

Rules:
- given_names: all given names, including middle names.
- passport / id_card fields: surname, given_names, date_of_birth, nationality, document_number, expiry_date.
- subscription agreement fields (the investor's own entries, not the joint owner's): full_name,
  date_of_birth, citizenship, street (street line only), city, ssn, phone, email.
- Copy values exactly as printed. Do not correct spelling, do not guess.
- Use null for any field that is not on this page or that you cannot read."""


def page_images(path, crop=False):
    """Page images at a working size. PDFs are rendered, photos are turned upright.
    crop: IDs go through the pipeline's document_crop first, so the card fills the frame."""
    if crop and path.suffix.lower() != ".pdf" and classify(path)[0] in ("passport", "id_card"):
        images = [document_crop(path)]
    elif path.suffix.lower() == ".pdf":
        images = []
        for page in pymupdf.open(path):
            pix = page.get_pixmap(dpi=150)
            images.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    else:
        images = [ImageOps.exif_transpose(Image.open(path)).convert("RGB")]
    for img in images:
        img.thumbnail((MAX_SIDE, MAX_SIDE))
    return images


def parse_json(text):
    """Pull the first {...} block out of the reply; small models sometimes wrap it in prose or ```."""
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return {}
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}


def read_page(model, processor, config, image, tmp):
    """One model call on one page image. Returns (fields, seconds, raw reply)."""
    path = Path(tmp) / "page.png"
    image.save(path)
    prompt = apply_chat_template(processor, config, PROMPT, num_images=1)
    start = time.time()
    out = generate(model, processor, prompt, image=[str(path)], max_tokens=400, temperature=0.0, verbose=False)
    reply = getattr(out, "text", out)
    return parse_json(reply), time.time() - start, reply


def read_file(model, processor, config, path, tmp, crop=False):
    """Every page of a file, merged: the first page that gives a value for a field wins."""
    merged, seconds, replies = {}, 0.0, []
    for image in page_images(path, crop):
        fields, took, reply = read_page(model, processor, config, image, tmp)
        seconds += took
        replies.append(reply)
        for k, v in fields.items():
            if v not in (None, "", "null") and merged.get(k) in (None, "", "null"):
                merged[k] = v
    return merged, seconds, replies


def to_iso(value, us_order):
    """Models often copy a date as printed (01.10.1947) instead of the asked YYYY-MM-DD. Convert before
    scoring, as the pipeline does for MRZ dates: IDs print day first, the US SEC forms month first."""
    if not isinstance(value, str):
        return value
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        return value.strip()
    match = (re.fullmatch(r"(\d{1,2})[./ -](\d{1,2})[./ -](\d{4})", value.strip())
             or re.fullmatch(r"(\d{2})(\d{2})(\d{4})", value.strip()))  # 01101946: no separators
    if not match:
        return value
    a, b, year = match.groups()
    month, day = (a, b) if us_order else (b, a)
    return f"{year}-{int(month):02d}-{int(day):02d}"


def truth_values(truth):
    """The answer key in the same shape as the model's reply."""
    sub = dict(truth["subscription"])
    sub["date_of_birth"] = us_date(sub["date_of_birth"])
    # labels.json stores phone, email and citizenship for everyone, but some layouts have no box for
    # them (CWS has no phone or email). Only score what the form actually prints.
    printed = set(FILL_SPOTS[truth["form"]]) - {"style"}
    return ({f: truth["id"][f] for f in ID_FIELDS},
            {f: sub.get(f) for f in SUB_FIELDS if sub.get(f) and f in printed})


def score_investor(truth, files):
    """One row per (document, field): what the model said, what the key says, whether they match."""
    id_truth, sub_truth = truth_values(truth)
    id_reads = [f["fields"] for f in files if truth["files"][f["name"]] in ("passport", "id_card")]
    sub_reads = [f["fields"] for f in files if truth["files"][f["name"]] == "subscription"]
    rows = []
    for document, key, reads in (("id", id_truth, id_reads), ("subscription", sub_truth, sub_reads)):
        for field, expected in key.items():
            # An ID card's front and back each hold some fields: take the first side that has it
            value = next((r[field] for r in reads if r.get(field) not in (None, "", "null")), None)
            if field in ("date_of_birth", "expiry_date"):
                value = to_iso(value, us_order=document == "subscription")
            rows.append({"investor_id": truth["investor_id"], "id_kind": truth["id_kind"],
                         "condition": truth["condition"], "document": document, "field": field,
                         "expected": expected, "value": value, "correct": same(value, expected)})
    return rows


def summarise(model_name, files, rows):
    """The handful of numbers worth reporting."""
    def pct(items):
        return f"{sum(items)}/{len(items)} ({100 * sum(items) / max(len(items), 1):.0f}%)"

    lines = [f"Model: {model_name} ({MODELS[model_name]})",
             f"Files classified correctly: {pct([f['predicted'] == f['actual'] for f in files])}",
             f"ID fields correct:           {pct([r['correct'] for r in rows if r['document'] == 'id'])}"]
    for kind in ("passport", "id_card"):
        part = [r["correct"] for r in rows if r["document"] == "id" and r["id_kind"] == kind]
        if part:
            lines.append(f"  {kind:26} {pct(part)}")
    lines.append(f"Subscription fields correct: {pct([r['correct'] for r in rows if r['document'] == 'subscription'])}")
    for cond in ("digital", "scanned", "photo"):
        part = [r["correct"] for r in rows if r["document"] == "subscription" and r["condition"] == cond]
        if part:
            lines.append(f"  {cond:26} {pct(part)}")
    seconds = [f["seconds"] for f in files]
    lines.append(f"Seconds per file:            {sum(seconds) / len(seconds):.1f} average, {max(seconds):.1f} max")
    wrong = [r for r in rows if not r["correct"] and r["value"]]
    missing = [r for r in rows if not r["value"]]
    lines.append(f"Wrong values (read but incorrect): {len(wrong)}   Not found: {len(missing)}")
    return "\n".join(lines)


def main(model_name, folder=SAMPLES, limit=None, crop=False):
    labels = json.loads((folder / "labels.json").read_text())[:limit]
    model, processor = load(MODELS[model_name])
    config = load_config(MODELS[model_name])

    files, rows = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for truth in labels:
            investor_files = []
            for path in sorted(p for p in (folder / truth["investor_id"]).iterdir() if p.is_file()):
                fields, seconds, replies = read_file(model, processor, config, path, tmp, crop)
                investor_files.append({"investor_id": truth["investor_id"], "name": path.name,
                                       "actual": truth["files"][path.name],
                                       "predicted": fields.get("document_type"), "fields": fields,
                                       "seconds": round(seconds, 1), "replies": replies})
            files += investor_files
            rows += score_investor(truth, investor_files)
            done = [r for r in rows if r["investor_id"] == truth["investor_id"]]
            print(f"{truth['investor_id']}  {sum(r['correct'] for r in done)}/{len(done)} fields  "
                  f"{sum(f['seconds'] for f in investor_files):.0f}s", flush=True)

    summary = summarise(model_name, files, rows)
    print("\n" + summary)
    RESULTS.mkdir(parents=True, exist_ok=True)
    stem = f"{model_name}_{folder.name}" + ("_crop" if crop else "")
    (RESULTS / f"{stem}.json").write_text(json.dumps({"files": files, "fields": rows}, indent=1, ensure_ascii=False))
    (RESULTS / f"{stem}_summary.txt").write_text(summary + "\n")


def rescore(model_name, folder, suffix=""):
    """Score a saved run again (after a scoring fix) without calling the model."""
    stem = f"{model_name}_{folder.name}{suffix}"
    saved = json.loads((RESULTS / f"{stem}.json").read_text())
    labels = {t["investor_id"]: t for t in json.loads((folder / "labels.json").read_text())}
    rows = []
    for investor_id in dict.fromkeys(f["investor_id"] for f in saved["files"]):
        rows += score_investor(labels[investor_id], [f for f in saved["files"] if f["investor_id"] == investor_id])
    summary = summarise(model_name, saved["files"], rows)
    print(summary)
    (RESULTS / f"{stem}.json").write_text(json.dumps({"files": saved["files"], "fields": rows},
                                                     indent=1, ensure_ascii=False))
    (RESULTS / f"{stem}_summary.txt").write_text(summary + "\n")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "crop"]
    crop = "crop" in sys.argv
    if args[0] == "rescore":  # rescore <model> [demo] [crop]
        rescore(args[1], DEMO if "demo" in args else SAMPLES, "_crop" if crop else "")
        sys.exit()
    data = DEMO if "demo" in args else SAMPLES
    numbers = [int(a) for a in args if a.isdigit()]
    main(args[0], data, numbers[0] if numbers else None, crop)
