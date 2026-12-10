# Results: local open-source vision models (Nov 15–16, 2026)

Two open-source vision-language models, run on a 16 GB M3 MacBook with nothing leaving the machine, read
the same 40 synthetic investors (96 files) as the pipeline. Scored with the pipeline's own answer key
(`data/demo/labels.json`) and comparison (`validate.checks.same`).

## Headline

| Reader | ID fields | Subscription fields | Files classified | Time per file |
|---|---|---|---|---|
| Pipeline OCR, one method (MRZ / text layer / OCR) | 57–69% | 80–95% | 93/96 | ~6 s |
| **Qwen3-VL 8B, 4-bit, IDs cropped** | **223/240 (93%)** | **268/283 (95%)** | **95/96** | ~39 s |
| Qwen3-VL 8B, 4-bit, full photo | 207/240 (86%) | 268/283 (95%) | 95/96 | ~48 s |
| Gemma 3 4B, 4-bit, IDs cropped | 159/240 (66%) | 148/283 (52%) | 82/96 | ~17 s |
| Gemma 3 4B, 4-bit, full photo | 102/240 (42%) | 148/283 (52%) | 78/96 | ~24 s |

Cropping only changes the ID photos, so the subscription columns are the same with and without it.

Qwen3-VL 8B by ID field, full photo: nationality 98%, date of birth 92%, expiry 92%, surname 85%, given names 85%,
document number 65%. Passports 81%, ID cards 92%.

Subscription: 13 of Qwen's 15 misses are a city written without its ZIP code where the answer key stores
"17656 Lebreton". Counting those, 281/283 (99%). The other two are real (a name typo, one city not found).

## Second reader: does model + MRZ give trustworthy greens?

The combined approach turns an ID field green when two sources agree. Today the sources are the MRZ
(with its check digit) and the printed zone. `combine.py` adds the model as a second source.

| Rule | ID fields green | Wrong greens |
|---|---|---|
| Today: MRZ + printed zone | 116/240 (48%) | 0 |
| MRZ + Qwen agree (IDs cropped) | 159/240 (66%) | **5** |
| MRZ + Qwen agree, and the MRZ check digit passes (IDs cropped) | **154/240 (64%)** | **0** |
| Same rule, full photo | 151/240 (63%) | 0 |

All 5 wrong greens are O vs 0 in document numbers (`MA4O0PC73` read as `MA400PC73` by both). The model
reads the same characters the OCR does and makes the same slip, so the two aren't independent there. The
check digit catches every one. Rule for the pipeline: **the model can confirm a field, never overrule a
failed check digit** (the mirror image of the G/6 finding). Gains are mostly dates: date of birth 15 → 30
green, expiry 18 → 32 (cropped).

With Gemma as the second reader the same rule gives 144/240 green (60%) cropped, 137/240 (57%) full photo, also 0 wrong.

## Why Gemma 3 4B fails

Checked by looking at exactly what it was given: the images are legible. Gemma's vision encoder resizes
every image to 896 × 896, so a full-page passport scan becomes small print; and at 4B it fills gaps with
nearby text (a form label, the country name, the "name at birth" field) instead of saying it can't read.
On cropped IDs (the samples) it scores 72%, against 42% on full scans.

## Cropping IDs before the model reads them

`document_crop()` (below) cuts each ID photo down to the document before the model sees it.

| Model | ID fields, full photo | ID fields, cropped | Passports | ID cards |
|---|---|---|---|---|
| Gemma 3 4B | 102/240 (42%) | **159/240 (66%)** | 35% → 61% | 56% → 74% |
| Qwen3-VL 8B | 207/240 (86%) | **223/240 (93%)** | 81% → 93% | 92% → 93% |

Cropping helps both models, mostly on passports, where the document is a small part of a full-page photo.
Qwen also gets faster (39 s vs 48 s per file: fewer image tokens). Gemma is still well behind Qwen.
When no document box is found (5 files, the same ones the classifier misses), the model gets the original
photo, so a failed crop can't make a read worse.

## What the test changed in the pipeline

- `extract/id_document.py` gains `document_crop()`: turns an ID photo upright and crops it to the
  document, from the image alone (MRZ position plus ICAO proportions; text box for card fronts). Used by
  the model reader. The pipeline's own results are unchanged (samples: 15/15 classified, 45/45 greens correct).

## Caveats

- Synthetic data only (DocXPand IDs, 4 SEC layouts). Real submissions will differ.
- One run per model, temperature 0. Prompt revised once (document types explained) before the runs
  reported here; the first-prompt run is kept as `results/first_prompt_*`.
- Dates are normalised to YYYY-MM-DD before scoring (day-first on IDs, month-first on US forms), the same
  allowance the pipeline gets for MRZ dates.
- The answer key lists phone, email and citizenship for every investor, though some layouts have no box
  for them; only fields the layout prints are scored.

## Reproduce

```bash
local_llm/.venv/bin/python -m local_llm.run_local_llm qwen3-vl-8b demo crop   # ~65 min on an M3
.venv/bin/python -m local_llm.pipeline_reads                             # ~10 min, needs Tesseract
.venv/bin/python -m local_llm.combine qwen3-vl-8b crop
```
