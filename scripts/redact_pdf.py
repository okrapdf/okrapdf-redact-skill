#!/usr/bin/env python3
"""
Redact visible sensitive values from a local PDF.

Flow:
1. Upload PDF to OkraPDF
2. Wait for processing
3. Fetch Okra-rendered page images
4. Use Gemini Lite or Qwen VL to detect sensitive fields with model-specific box coordinates
5. Burn black-box redactions into a local PDF
6. Write normalized bbox JSON sidecar + preview PNGs

Requirements:
- OKRA_API_KEY in env or ~/.okra/config.json
- OPENROUTER_API_KEY in env or a nearby .env/.env.local
- PyMuPDF (`fitz`)
- requests
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

import fitz
import requests


DEFAULT_BASE_URL = "https://api.okrapdf.com"
DEFAULT_MODEL = "google/gemini-3.1-flash-lite-preview"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_FIELD_TYPES = [
    "name",
    "receipt_number",
    "passport_number",
    "id_number",
    "date_of_birth",
]

FIELD_TYPE_DESCRIPTIONS = {
    "name": "person name",
    "receipt_number": "receipt or application number",
    "passport_number": "passport number",
    "id_number": "national ID number",
    "date_of_birth": "date of birth",
}


def load_okra_api_key() -> str:
    if os.environ.get("OKRA_API_KEY"):
        return os.environ["OKRA_API_KEY"]
    config_path = Path.home() / ".okra" / "config.json"
    if not config_path.exists():
        raise SystemExit("OKRA_API_KEY not set and ~/.okra/config.json not found")
    data = json.loads(config_path.read_text(encoding="utf-8"))
    api_key = data.get("apiKey")
    if not api_key:
        raise SystemExit("No apiKey found in ~/.okra/config.json")
    return api_key


def read_env_value(env_path: Path, key: str) -> str | None:
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            value = line.split("=", 1)[1].strip()
            if value.startswith('"') and value.endswith('"'):
                return value[1:-1].replace('\\"', '"')
            if value.startswith("'") and value.endswith("'"):
                return value[1:-1]
            return value
    return None


def find_repo_root(start: Path) -> Path | None:
    for path in [start, *start.parents]:
        if (path / "apps" / "web" / ".env.local").exists():
            return path
    return None


def load_env_key_from_parents(start: Path, key: str) -> str | None:
    candidates = [".env.local", ".env"]
    for path in [start, *start.parents]:
        for name in candidates:
            value = read_env_value(path / name, key)
            if value:
                return value
    return None


def load_openrouter_api_key() -> str:
    if os.environ.get("OPENROUTER_API_KEY"):
        return os.environ["OPENROUTER_API_KEY"]
    local_value = load_env_key_from_parents(Path.cwd(), "OPENROUTER_API_KEY")
    if local_value:
        return local_value
    repo_root = find_repo_root(Path(__file__).resolve())
    if repo_root:
        api_key = read_env_value(repo_root / "apps" / "web" / ".env.local", "OPENROUTER_API_KEY")
        if api_key:
            return api_key
    raise SystemExit("OPENROUTER_API_KEY not set and no nearby .env/.env.local provided it")


def upload_with_okra_cli(pdf_path: Path) -> tuple[str, dict[str, Any]]:
    cmd = ["okra", "upload", str(pdf_path), "--json", "-q"]
    env = os.environ.copy()
    env["OKRA_API_KEY"] = load_okra_api_key()
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True, env=env)
    data = json.loads(proc.stdout)
    doc_id = data.get("id")
    if not doc_id:
        raise SystemExit(f"okra upload did not return a document id: {proc.stdout}")
    return doc_id, data


def page_png(doc_id: str, page_num: int, api_key: str, base_url: str) -> bytes:
    url = f"{base_url}/v1/documents/{quote(doc_id)}/d_shimmer/pg_{page_num}.png"
    proc = subprocess.run(
        ["curl", "-fsSL", "-H", f"Authorization: Bearer {api_key}", url],
        check=True,
        capture_output=True,
    )
    return proc.stdout


def render_page_png_local(pdf_path: Path, page_num: int) -> bytes:
    doc = fitz.open(pdf_path)
    try:
        page = doc[page_num - 1]
        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
        return pix.tobytes("png")
    finally:
        doc.close()


def parse_json_response(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if not cleaned:
        return {}
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.S)
        if not match:
            raise
        payload = json.loads(match.group(0))
    if isinstance(payload, list):
        return {"items": payload}
    return payload


def clamp_box(box: list[Any]) -> list[int] | None:
    if not isinstance(box, list) or len(box) != 4:
        return None
    vals: list[int] = []
    for item in box:
        try:
            value = int(round(float(item)))
        except Exception:
            return None
        vals.append(min(1000, max(0, value)))
    x1, y1, x2, y2 = vals
    if y2 <= y1 or x2 <= x1:
        return None
    return [x1, y1, x2, y2]


def is_gemini_model(model_name: str) -> bool:
    return model_name.startswith("google/")


def extract_vendor_box(item: dict[str, Any], model_name: str) -> list[int] | None:
    if is_gemini_model(model_name):
        raw = item.get("box_2d")
        if not isinstance(raw, list) or len(raw) != 4:
            return None
        try:
            ymin, xmin, ymax, xmax = [int(round(float(v))) for v in raw]
        except Exception:
            return None
        return clamp_box([xmin, ymin, xmax, ymax])
    return clamp_box(item.get("box_2d"))


def postprocess_detections(
    detections: list[dict[str, Any]],
    *,
    model_name: str,
) -> list[dict[str, Any]]:
    # Gemini can over-match the receipt number in the barcode/header strip.
    filtered = [
        item for item in detections
        if not (
            is_gemini_model(model_name)
            and item.get("type") == "receipt_number"
            and item.get("box_2d", [0, 1001, 0, 0])[1] < 90
        )
    ]

    best_by_key: dict[tuple[int, str], dict[str, Any]] = {}
    for item in filtered:
        key = (int(item["page"]), str(item["type"]))
        prev = best_by_key.get(key)
        if prev is None:
            best_by_key[key] = item
            continue
        prev_conf = float(prev.get("confidence", 0.0) or 0.0)
        curr_conf = float(item.get("confidence", 0.0) or 0.0)
        prev_area = max(1, (prev["box_2d"][2] - prev["box_2d"][0]) * (prev["box_2d"][3] - prev["box_2d"][1]))
        curr_area = max(1, (item["box_2d"][2] - item["box_2d"][0]) * (item["box_2d"][3] - item["box_2d"][1]))
        if curr_conf > prev_conf or (curr_conf == prev_conf and curr_area < prev_area):
            best_by_key[key] = item
    return list(best_by_key.values())


def detect_page_items(
    image_bytes: bytes,
    *,
    openrouter_api_key: str,
    model_name: str,
    field_types: list[str],
) -> list[dict[str, Any]]:
    target_labels = [FIELD_TYPE_DESCRIPTIONS.get(field_type, field_type.replace("_", " ")) for field_type in field_types]
    box_field = "box_2d" if is_gemini_model(model_name) else "box_2d"
    box_format = "[ymin, xmin, ymax, xmax]" if is_gemini_model(model_name) else "[x1, y1, x2, y2]"
    prompt = f"""Find visible PII values on this document page.

Only return these field types if present:
- {chr(10).join(f"- {field_type}: {label}" for field_type, label in zip(field_types, target_labels))}

Return one item per visible value.
Box the value text only.
Do not include the field label, colon, nearby text, watermark, logo, or extra whitespace.
Use tight {box_field} coordinates in 0..1000 as {box_format}.
Return exact visible text.
Return valid JSON only.

{{
  "items": [
    {{
      "type": "{'|'.join(field_types)}",
      "text": "exact visible text",
      "{box_field}": [0, 0, 0, 0],
      "confidence": 0.0
    }}
  ]
}}
"""
    raw_items: list[dict[str, Any]] = []
    image_b64 = base64.b64encode(image_bytes).decode("utf-8")

    headers = {
        "Authorization": f"Bearer {openrouter_api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://okrapdf.com",
        "X-Title": "OkraPDF Redact",
    }

    payload = {
        "model": model_name,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        "max_tokens": 2500,
        "temperature": 0.0,
        "provider": {
            "zdr": True,
            "data_collection": "deny",
            "sort": "throughput",
            "order": ["Fireworks", "DeepInfra"],
            "ignore": ["AtlasCloud", "NovitaAI", "SiliconFlow", "Parasail"],
            "allow_fallbacks": True,
        },
    }
    try:
        response = requests.post(OPENROUTER_URL, headers=headers, json=payload, timeout=240)
        response.raise_for_status()
    except requests.RequestException:
        return []
    content = (response.json().get("choices", [{}])[0].get("message", {}) or {}).get("content", "") or ""
    try:
        parsed = parse_json_response(content)
    except json.JSONDecodeError:
        parsed = {}
    if parsed.get("items"):
        raw_items = parsed["items"]

    items: list[dict[str, Any]] = []
    for item in raw_items:
        box = extract_vendor_box(item, model_name)
        if not box:
            continue
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        confidence = item.get("confidence", 0.0)
        try:
            confidence = float(confidence)
        except Exception:
            confidence = 0.0
        items.append(
            {
                "type": str(item.get("type", "other")),
                "text": text,
                "box_2d": box,
                "confidence": max(0.0, min(1.0, confidence)),
            }
        )
    return items


def apply_redactions(
    pdf_path: Path,
    detections: list[dict[str, Any]],
    out_pdf: Path,
    preview_dir: Path,
) -> list[dict[str, Any]]:
    doc = fitz.open(pdf_path)
    normalized_items: list[dict[str, Any]] = []

    preview_dir.mkdir(parents=True, exist_ok=True)

    by_page: dict[int, list[dict[str, Any]]] = {}
    for item in detections:
        by_page.setdefault(item["page"], []).append(item)

    for page_num, items in by_page.items():
        page = doc[page_num - 1]
        page_rect = page.rect
        page_w = page_rect.width
        page_h = page_rect.height

        for item in items:
            x1, y1, x2, y2 = item["box_2d"]
            x0 = page_w * (x1 / 1000.0)
            y0 = page_h * (y1 / 1000.0)
            x1p = page_w * (x2 / 1000.0)
            y1p = page_h * (y2 / 1000.0)
            pad_x = max(2.0, (x1p - x0) * 0.04)
            pad_y = max(2.0, (y1p - y0) * 0.10)
            rect = fitz.Rect(x0 - pad_x, y0 - pad_y, x1p + pad_x, y1p + pad_y)
            page.add_redact_annot(rect, fill=(0, 0, 0))
            normalized_items.append(
                {
                    **item,
                    "bbox_normalized": {
                        "x": round(rect.x0 / page_w, 6),
                        "y": round(rect.y0 / page_h, 6),
                        "w": round(rect.width / page_w, 6),
                        "h": round(rect.height / page_h, 6),
                    },
                }
            )

        preview_path = preview_dir / f"page-{page_num}.png"
        page.get_pixmap(matrix=fitz.Matrix(2, 2), annots=True).save(preview_path)

    for page in doc:
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)

    doc.save(out_pdf)
    doc.close()
    return normalized_items


def main() -> None:
    parser = argparse.ArgumentParser(description="Redact visible sensitive values from a PDF using Okra page images + OpenRouter vision models.")
    parser.add_argument("pdf", help="Local PDF path")
    parser.add_argument("--out-dir", help="Output directory. Default: same directory as input PDF")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Vision model name. Default: {DEFAULT_MODEL}")
    parser.add_argument(
        "--field-types",
        default=",".join(DEFAULT_FIELD_TYPES),
        help="Comma-separated field types to redact",
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"Okra API base URL. Default: {DEFAULT_BASE_URL}")
    args = parser.parse_args()

    pdf_path = Path(args.pdf).expanduser().resolve()
    if not pdf_path.exists():
        raise SystemExit(f"PDF not found: {pdf_path}")

    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else pdf_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    preview_dir = out_dir / f"{pdf_path.stem}.redaction-preview"
    out_pdf = out_dir / f"{pdf_path.stem}.redacted.vlm.pdf"
    out_json = out_dir / f"{pdf_path.stem}.redactions.json"

    okra_api_key = load_okra_api_key()
    openrouter_api_key = load_openrouter_api_key()
    field_types = [part.strip() for part in args.field_types.split(",") if part.strip()]

    doc_id, status = upload_with_okra_cli(pdf_path)
    total_pages = int(status.get("pagesTotal") or status.get("pages") or 0)
    if total_pages <= 0:
        try:
            pdf_doc = fitz.open(pdf_path)
            total_pages = pdf_doc.page_count
            pdf_doc.close()
        except Exception:
            total_pages = 1

    detections: list[dict[str, Any]] = []
    for page_num in range(1, total_pages + 1):
        image_bytes = page_png(doc_id, page_num, okra_api_key, args.base_url)
        page_items = detect_page_items(
            image_bytes,
            openrouter_api_key=openrouter_api_key,
            model_name=args.model,
            field_types=field_types,
        )
        source = "okra"
        if not page_items:
            page_items = detect_page_items(
                render_page_png_local(pdf_path, page_num),
                openrouter_api_key=openrouter_api_key,
                model_name=args.model,
                field_types=field_types,
            )
            source = "local-fallback"
        for item in page_items:
            detections.append({**item, "page": page_num, "source": source})

    detections = postprocess_detections(detections, model_name=args.model)
    normalized_items = apply_redactions(pdf_path, detections, out_pdf, preview_dir)
    payload = {
        "source_pdf": str(pdf_path),
        "doc_id": doc_id,
        "model": args.model,
        "items": normalized_items,
        "output_pdf": str(out_pdf),
        "preview_dir": str(preview_dir),
    }
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
