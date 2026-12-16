from __future__ import annotations

import base64
from io import BytesIO
import json
import mimetypes
import os
import re
from pathlib import Path
from typing import Any, Optional

from google import genai
from google.genai import types
from PIL import Image, ImageOps

from backend.models import ProductExtractionAI

ALLOWED_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-argon",
)

DEFAULT_MODEL = "gemini-3.5-flash-lite"

_CLIENT_CACHE: dict[str, genai.Client] = {}

PACKING_TYPE_ALIASES = {
    "BX": "BOX",
    "BOXES": "BOX",
    "CARTON": "BOX",
    "BTL": "BOTTLE",
    "BOTTLES": "BOTTLE",
    "TUBES": "TUBE",
    "JARS": "JAR",
    "CANS": "CAN",
    "TIN": "CAN",
    "POUCHES": "POUCH",
    "ROLLS": "ROLL",
    "STRIPS": "STRIP",
    "SACHETS": "SACHET",
    "PACKS": "PACK",
    "PK": "PACK",
    "CONTAINERS": "CONTAINER",
    "TUB": "CONTAINER",
}

CONVERSION_ALIASES = {
    "TAB": "TABLET",
    "TABS": "TABLET",
    "TABLETS": "TABLET",
    "CAP": "CAPSULE",
    "CAPS": "CAPSULE",
    "CAPSULES": "CAPSULE",
    "BTL": "BOTTLE",
    "BOTTLES": "BOTTLE",
    "TUBES": "TUBE",
    "CANS": "CAN",
    "JARS": "JAR",
    "VIALS": "VIAL",
    "AMPOULES": "AMPOULE",
    "SACHETS": "SACHET",
    "POUCHES": "POUCH",
    "STRIPS": "STRIP",
    "ROLLS": "ROLL",
    "CONTAINERS": "CONTAINER",
    "PIECES": "PIECE",
    "PC": "PIECE",
    "PCS": "PIECE",
    "EA": "PIECE",
    "EACH": "PIECE",
    "PAIRS": "PAIR",
    "SWABS": "SWAB",
    "SYRINGES": "SYRINGE",
}

SINGLE_CONTAINER_TYPES = {"BOTTLE", "TUBE", "CAN", "JAR", "CONTAINER"}

EXTRACTION_PROMPT = """Inspect this healthcare/retail product photo and return ONLY a raw JSON object (no markdown fences) with these exact keys:
- "product_name": ALL CAPS exact product name visible on label, including strength/volume/weight and variant/brand in parentheses (e.g. "VASELINE INTENSIVE CARE 400ML (ALOE SOOTHE)"). Empty string if unreadable.
- "packaging_type": Outer container in ALL CAPS. Prefer: BOX, BOTTLE, CONTAINER, POUCH, ROLL, STRIP, CAN, JAR, SACHET, PACK, TUBE, VIAL.
- "conversion_setup": Unit INSIDE the package in ALL CAPS. Use TABLET or CAPSULE for boxes of pills; for a single bottle/can/tube/jar/container use the container itself (BOTTLE, CAN, TUBE, JAR, CONTAINER — NEVER mL or g).
- "product_manufacturer": Manufacturer or primary brand company printed on the item in ALL CAPS (e.g. "PFIZER", "VASELINE", "NIVEA", "MEDISOFT"). Use "UNKNOWN" if unreadable.
- "manufacturer_confident": boolean (true ONLY if manufacturer/company name is clearly printed and readable; false if missing, blurry, cut off, or guessed).
- "manufacturer_confidence_note": Short note explaining why manufacturer is confident or not confident.
- "product_quantity": String numeric count per package ("1" for single bottle/tube/can/jar/container; total integer count like "100" for box of 100 tablets; "" if unknown).
- "extra_details": Short secondary label details (REF/NDC, sterile, etc.) or "".
- "overall_confidence": "high", "medium", or "low".
"""


def get_gemini_api_key() -> str:
    return (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()


def get_default_model() -> str:
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL).strip()
    return model or DEFAULT_MODEL


def _get_client(api_key: str) -> genai.Client:
    client = _CLIENT_CACHE.get(api_key)
    if client is None:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=30000),
        )
        _CLIENT_CACHE[api_key] = client
    return client


def normalize_packing_type(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", (value or "").strip().upper())
    return PACKING_TYPE_ALIASES.get(cleaned, cleaned)


def normalize_conversion_setup(value: str, packing_type: str) -> str:
    cleaned = re.sub(r"\s+", " ", (value or "").strip().upper())
    if cleaned in {"ML", "G", "MG", "L", "KG", "OZ"} and packing_type in SINGLE_CONTAINER_TYPES:
        return packing_type
    return CONVERSION_ALIASES.get(cleaned, cleaned)


def normalize_packing_each_qty(
    value: str,
    packing_type: str,
    conversion_setup: str,
) -> str:
    raw = (value or "").strip()
    if packing_type in SINGLE_CONTAINER_TYPES and conversion_setup in SINGLE_CONTAINER_TYPES:
        if not raw or re.search(r"\b(ml|g|mg|l|oz|kg)\b", raw, re.IGNORECASE):
            return "1"
    mult_match = re.fullmatch(r"\s*(\d+)\s*[xX×]\s*(\d+)\s*", raw)
    if mult_match:
        return str(int(mult_match.group(1)) * int(mult_match.group(2)))
    num_match = re.match(r"^\s*(\d+)\b", raw)
    if num_match and not re.search(r"\b(ml|g|mg|l|oz|kg)\b", raw, re.IGNORECASE):
        return num_match.group(1)
    return raw


def normalize_extraction_result(parsed: ProductExtractionAI) -> ProductExtractionAI:
    pack = normalize_packing_type(parsed.packaging_type)
    conv = normalize_conversion_setup(parsed.conversion_setup, pack)
    qty = normalize_packing_each_qty(parsed.product_quantity, pack, conv)
    return ProductExtractionAI(
        product_name=re.sub(r"\s+", " ", parsed.product_name.strip().upper()),
        packaging_type=pack,
        conversion_setup=conv,
        product_manufacturer=re.sub(r"\s+", " ", parsed.product_manufacturer.strip().upper()),
        manufacturer_confident=parsed.manufacturer_confident,
        manufacturer_confidence_note=parsed.manufacturer_confidence_note.strip(),
        product_quantity=qty,
        extra_details=parsed.extra_details.strip(),
        overall_confidence=parsed.overall_confidence,
    )


def normalize_uploaded_image(raw_bytes: bytes, suffix: str) -> tuple[bytes, str, str]:
    """Fix EXIF orientation and convert unsupported image formats to JPEG."""
    ext = suffix.lower() if suffix else ".jpg"
    mime_map = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".heic": "image/heic",
        ".heif": "image/heif",
    }

    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            img_transposed = ImageOps.exif_transpose(img)
            has_exif_orientation = False
            try:
                exif = img.getexif()
                has_exif_orientation = bool(exif and exif.get(274, 1) != 1)
            except Exception:
                has_exif_orientation = False

            if ext not in mime_map or has_exif_orientation:
                out = BytesIO()
                rgb = (
                    img_transposed.convert("RGB")
                    if img_transposed.mode not in ("RGB", "L")
                    else img_transposed
                )
                rgb.save(out, format="JPEG", quality=92)
                return out.getvalue(), ".jpg", "image/jpeg"
    except Exception:
        pass

    resolved_mime = mime_map.get(ext) or mimetypes.guess_type(f"file{ext}")[0] or "image/jpeg"
    return raw_bytes, ext if ext in mime_map else ".jpg", resolved_mime


def _prepare_ai_image(image_path: Path, *, max_dim: int = 1024) -> tuple[str, str]:
    """Resize image in memory for fast AI upload while keeping disk original untouched."""
    raw = image_path.read_bytes()
    try:
        with Image.open(BytesIO(raw)) as img:
            if max(img.size) > max_dim or img.format not in ("JPEG", "PNG", "WEBP"):
                copy = img.copy()
                copy.thumbnail((max_dim, max_dim))
                out = BytesIO()
                rgb = copy.convert("RGB") if copy.mode not in ("RGB", "L") else copy
                rgb.save(out, format="JPEG", quality=82)
                return base64.b64encode(out.getvalue()).decode("utf-8"), "image/jpeg"
    except Exception:
        pass
    mime_type = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
    return base64.b64encode(raw).decode("utf-8"), mime_type


def _parse_json_output(raw_text: str) -> ProductExtractionAI:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    data: dict[str, Any] = json.loads(cleaned)
    if "product_quantity" in data and data["product_quantity"] is not None:
        data["product_quantity"] = str(data["product_quantity"])
    else:
        data["product_quantity"] = ""
    if "extra_details" not in data or data["extra_details"] is None:
        data["extra_details"] = ""
    if "manufacturer_confidence_note" not in data or data["manufacturer_confidence_note"] is None:
        data["manufacturer_confidence_note"] = ""
    if "overall_confidence" not in data or data["overall_confidence"] not in ("high", "medium", "low"):
        data["overall_confidence"] = "medium"
    return ProductExtractionAI.model_validate(data)


def extract_product_from_image(
    image_path: Path,
    *,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    client: Optional[genai.Client] = None,
    high_detail: bool = False,
) -> tuple[ProductExtractionAI, str]:
    """Run fast Gemini multimodal extraction on a local product photo."""
    chosen_model = (model or get_default_model()).strip() or DEFAULT_MODEL
    if client is None:
        resolved_key = (api_key or get_gemini_api_key()).strip()
        if not resolved_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. Add it in Settings or in the .env file."
            )
        client = _get_client(resolved_key)

    max_dim = 1600 if high_detail else 1024
    resolution = "high" if high_detail else "medium"
    encoded, mime_type = _prepare_ai_image(image_path, max_dim=max_dim)

    interaction = client.interactions.create(
        model=chosen_model,
        input=[
            {"type": "text", "text": EXTRACTION_PROMPT},
            {
                "type": "image",
                "data": encoded,
                "mime_type": mime_type,
                "resolution": resolution,
            },
        ],
        generation_config={
            "thinking_level": "low" if high_detail else "minimal",
            "max_output_tokens": 320,
        },
        store=False,
    )

    if not interaction.output_text:
        raise RuntimeError("Gemini returned an empty response for this image.")

    parsed = _parse_json_output(interaction.output_text)
    return normalize_extraction_result(parsed), chosen_model
