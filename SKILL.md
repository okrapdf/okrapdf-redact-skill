---
name: okrapdf-redact
description: Detect sensitive fields in PDFs and produce redacted copies with normalized bbox JSON using OkraPDF page images plus OpenRouter vision models. Default to Gemini Lite for tighter value boxes; switch to Qwen when Gemini overfits or misses the target.
---

# Okrapdf Redact

Redact visible sensitive values from a PDF by using OkraPDF for page rendering and an OpenRouter vision model for coordinate detection, then burn black-box redactions back into a local PDF.

Code location in this repo:
- Skill script: `scripts/redact_pdf.py`

## Workflow

1. Run the script on the source PDF.
```bash
python3 scripts/redact_pdf.py /path/to/file.pdf
```

2. Inspect the outputs.
- `<name>.redacted.vlm.pdf` — redacted PDF
- `<name>.redactions.json` — page + normalized bbox sidecar
- `<name>.redaction-preview/` — preview PNGs with redaction annotations

3. Open the preview PNGs before trusting the PDF.
- Treat preview images as the source of truth for whether boxes landed on the intended fields.
- If a field is missed or a false positive appears, adjust `--field-types` or switch `--model`.

## Default Path

Use the script as-is when all of these are true:
- The input is a local PDF.
- Visible sensitive values exist on the page image.
- `OKRA_API_KEY` is available via env or `~/.okra/config.json`.
- `OPENROUTER_API_KEY` is available in the environment or a nearby `.env` / `.env.local`.

The script:
1. uploads the PDF to OkraPDF,
2. waits for processing,
3. downloads Okra-rendered page PNGs,
4. asks Gemini Lite by default for sensitive fields and tight value boxes,
5. falls back to a local page render if the Okra page image path returns no detections,
6. converts detections to normalized `0..1` bbox JSON,
7. writes a redacted PDF locally with PyMuPDF.

## Command Options

```bash
python3 scripts/redact_pdf.py file.pdf \
  --model google/gemini-3.1-flash-lite-preview \
  --field-types name,receipt_number,id_number,passport_number,date_of_birth \
  --out-dir ./redacted-output
```

- `--model`: vision model name for image analysis. Default is `google/gemini-3.1-flash-lite-preview`.
- `--field-types`: comma-separated subset of field types to redact.
- `--out-dir`: output directory. Default is the source PDF directory.
- `--base-url`: override Okra API base URL. Default is `https://api.okrapdf.com`.

Recommended model order:
- `google/gemini-3.1-flash-lite-preview` for tighter value-only boxes on forms like immigration permits.
- `qwen/qwen3-vl-235b-a22b-instruct` when Gemini produces header false positives or you want behavior closer to the repo’s Qwen-heavy OCR stack.

Default post-filtering:
- keeps only one best box per field type per page
- drops obvious Gemini receipt-number duplicates in the top barcode/header strip

## Failure Modes

- Okra upload succeeds but extraction is `textlayer` only:
  - This is acceptable. The script uses the rendered page image, not block bboxes.
- Okra page PNG yields no detections:
  - Let the local-render fallback run.
  - This usually means the uploaded page image path lagged the document phase or the local raster gave the model a cleaner page image.
- Gemini finds values but coordinates look wrong:
  - Watch for false positives in barcode/header areas.
  - Keep the preview image open and switch to Qwen if Gemini keeps selecting duplicate header strings.
- Qwen finds values but coordinates look wrong:
  - Open the preview PNGs.
  - Keep the same model and inspect the local-fallback output before changing prompts.
- VLM transcription is slightly off but the box lands correctly:
  - Keep the redaction if the preview is visually correct.
  - The box placement matters more than perfect text transcription.
- The target PDF is a different layout than the source:
  - Re-run detection on the target PDF.
  - Do not reuse normalized boxes across different layouts.

## Coordinate Contract

Read `references/coordinate-contract.md` only when you need to patch or extend the detection/redaction pipeline.
