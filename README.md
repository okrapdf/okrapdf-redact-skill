# OkraPDF Redact Skill

Open-source Codex skill for detecting visible PII in PDFs, emitting normalized bbox JSON, and producing a redacted PDF copy.

This repo packages the standalone skill that was developed in the OkraPDF monorepo and tested against real government-form PDFs.

## What it does

- uploads a local PDF with `okra upload`
- fetches or locally renders page images
- runs an OpenRouter vision model to detect visible PII boxes
- writes:
  - `<name>.redacted.vlm.pdf`
  - `<name>.redactions.json`
  - `<name>.redaction-preview/`

Default model:

- `google/gemini-3.1-flash-lite-preview`

Fallback option:

- `qwen/qwen3-vl-235b-a22b-instruct`

## Requirements

- Python 3.10+
- `okra` CLI installed and authenticated, or `OKRA_API_KEY` in env
- `OPENROUTER_API_KEY` in env or a nearby `.env` / `.env.local`

Install Python deps:

```bash
python3 -m pip install -r requirements.txt
```

## Run

```bash
python3 scripts/redact_pdf.py /path/to/file.pdf
```

With explicit model:

```bash
python3 scripts/redact_pdf.py /path/to/file.pdf \
  --model google/gemini-3.1-flash-lite-preview \
  --out-dir ./output
```

## Skill files

- `SKILL.md`
- `agents/openai.yaml`
- `scripts/redact_pdf.py`
- `references/coordinate-contract.md`

## License

MIT
