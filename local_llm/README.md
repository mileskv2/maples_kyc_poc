# Local open-source models as a document reader (experiment)

Question: can an open-source vision model, running on a laptop with no data leaving it, read our KYC
documents well enough to be the "LLM reads" step of the combined approach?

Each uploaded file goes to the model as an image with one instruction: say what the document is and
copy out the KYC fields as JSON. Answers are scored against the same answer key (`labels.json`) and the
same comparison (`validate.checks.same`) as the main pipeline, so the numbers sit next to the OCR results.

This folder doesn't touch the main pipeline. It has its own virtual environment because `mlx-vlm`
(Apple's runner for vision models on M-series Macs) isn't something the main pipeline should depend on.

## Models

| Name here | Model | Size on disk | Licence |
|---|---|---|---|
| `gemma3-4b` | Google Gemma 3 4B, 4-bit (`mlx-community/gemma-3-4b-it-4bit`) | ~3 GB | Gemma terms of use |
| `qwen3-vl-8b` | Alibaba Qwen3-VL 8B, 4-bit (`mlx-community/Qwen3-VL-8B-Instruct-4bit`) | ~6 GB | Apache 2.0 |

Both fit a 16 GB M-series Mac. Bigger models (Qwen3-VL 32B, Gemma 3 27B) would need a 32 GB+ machine
or a server GPU.

## Run it

```bash
python3 -m venv local_llm/.venv
local_llm/.venv/bin/python -m pip install mlx-vlm pymupdf pillow
local_llm/.venv/bin/python -m local_llm.run_local_llm gemma3-4b            # 6 samples, ~5 min
local_llm/.venv/bin/python -m local_llm.run_local_llm qwen3-vl-8b demo     # 40 investors
```

The first run downloads the model from Hugging Face. Results go to `local_llm/results/`: a summary
per run, and a JSON file with every model reply and every scored field (useful for reading the errors).

## Results

See `results/*_summary.txt`. Written up in [RESULTS.md](RESULTS.md).

## Caveats

- Synthetic documents only (DocXPand IDs, filled SEC forms). Real submissions will differ.
- Dates are converted to YYYY-MM-DD before scoring (day-first on IDs, month-first on the US forms),
  the same allowance the pipeline gets for MRZ dates.
- Speed is on one Apple M3 with 16 GB. A server GPU would be several times faster.
