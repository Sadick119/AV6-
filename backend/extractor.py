from __future__ import annotations

import base64
import mimetypes
import os
import re
from pathlib import Path
from typing import Optional

from google import genai
from PIL import Image, ImageOps

from backend.models import ProductExtractionAI

ALLOWED_MODELS = (
    "gemini-3.8-flash",
    "gemini-4-argon",
    "gemini-3.5-flash-lite",
)

DEFAULT_MODEL = "gemini-3.8-flash"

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

EXTRACTION_SYSTEM_PROMPT = """You are an expert healthcare supply & pharmacy catalog data extractor.
Extract structured inventory onboarding fields matching this exact company Product Master Excel format:

1. product_name (ALL CAPS):
   - Extract the exact product name visible in the image, including strength/dosage/volume/weight and brand/variant in parentheses where helpful.
   - Examples:
     * "VASELINE INTENSIVE CARE 400ML (ALOE SOOTHE WITH PURE ALOE)"
     * "NIVEA BODY MILK 400ML (RICH NOURISHING)"
     * "CYCLOPHOSPHAMIDE TABLETS IP 50 MG (PHOSMIRA)"
     * "KEFROX ORAL SUSPENSION 125MG (CEFUROXIME AXETIL FOR ORAL SUSPENSION)"
     * "PARACETAMOL 500MG (ACETAMINOPHEN U.S.P)"
   - Do not invent words that are not visible on the label.

2. packaging_type (Packing Type, ALL CAPS):
   - Identify the outer container the product is in using this standard vocabulary:
     BOX, BOTTLE, CONTAINER, POUCH, ROLL, STRIP, CAN, JAR, SACHET, PACK, TUBE, VIAL.
   - Purchase Unit is automatically the same as Packing Type.

3. conversion_setup (Conversion setup, ALL CAPS):
   - Identify what the unit INSIDE the package is:
     * If a BOX contains tablets -> conversion_setup = "TABLET"
     * If a BOX contains capsules -> conversion_setup = "CAPSULE"
     * If a BOX contains a bottle (e.g. oral suspension bottle in a carton box) -> conversion_setup = "BOTTLE"
     * If a single BOTTLE of lotion/syrup/oil is photographed -> packing_type = "BOTTLE", conversion_setup = "BOTTLE" (NOT "mL"!)
     * If a CONTAINER/TUB of cream/ointment is photographed -> packing_type = "CONTAINER", conversion_setup = "CAN" or "CONTAINER" (NOT "g"!)
     * If a TUBE of cream/ointment is photographed -> packing_type = "TUBE", conversion_setup = "TUBE"
     * Other values: VIAL, AMPOULE, SACHET, POUCH, STRIP, ROLL, PIECE, PAIR, SWAB, SYRINGE, SUPPOSITORY.

4. product_manufacturer (Product Manufacturer, ALL CAPS):
   - Extract the manufacturer company name written on the item (e.g., "PFIZER", "LUPIN", "ERNEST CHEMISTS LIMITED", "AYRTON DRUG").
   - For retail/skincare/OTC items where only the brand/company name appears on the label (e.g., "VASELINE", "NIVEA", "JOHNSON'S BABY", "AVEENO"), use that printed company/brand name.
   - Set manufacturer_confident = true ONLY when the company/manufacturer name is clearly printed and unambiguously readable.
   - Set manufacturer_confident = false if missing, blurry, cut off, or inferred from an unclear logo. Explain why in manufacturer_confidence_note.

5. product_quantity (Packing Each Qty):
   - Return the numeric count of Conversion setup units inside 1 Packing Type!
   - IMPORTANT: For a single bottle, tube, jar, can, or container (e.g., a 400ml bottle of lotion or 40g ointment), return "1" — put "400ML" or "40G" in product_name, NOT in product_quantity.
   - For a box/pack of tablets/capsules/sachets/vials (e.g., "100 Tablets", "10 x 10 Capsules", "20 x 100 Tablets"), return the total integer count ("100", "100", "2000").
   - Return "" only if no quantity can be determined.

6. extra_details:
   - Briefly note helpful secondary label details (REF/NDC, sterile, latex-free, batch notes) or "" if none.
"""


def get_gemini_api_key() -> str:
    return (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()


def get_default_model() -> str:
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL).strip()
    return model or DEFAULT_MODEL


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
    # Single liquid/cream container like BOTTLE->BOTTLE or CONTAINER->CAN has Packing Each Qty = 1
    if packing_type in SINGLE_CONTAINER_TYPES and conversion_setup in SINGLE_CONTAINER_TYPES:
        if not raw or re.search(r"\b(ml|g|mg|l|oz|kg)\b", raw, re.IGNORECASE):
            return "1"
    # Extract integer if written like "100 Tablets" or "10 x 10"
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
    """Fix EXIF orientation and convert unsupported image formats to JPEG.

    Returns (normalized_bytes, extension_with_dot, mime_type).
    """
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
        from io import BytesIO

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


def extract_product_from_image(
    image_path: Path,
    *,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    client: Optional[genai.Client] = None,
) -> tuple[ProductExtractionAI, str]:
    """Run Gemini multimodal structured extraction on a local product photo."""
    chosen_model = (model or get_default_model()).strip() or DEFAULT_MODEL
    if client is None:
        resolved_key = (api_key or get_gemini_api_key()).strip()
        if not resolved_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. Add it in Settings or in the .env file."
            )
        client = genai.Client(api_key=resolved_key)

    image_bytes = image_path.read_bytes()
    mime_type = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
    encoded = base64.b64encode(image_bytes).decode("utf-8")

    interaction = client.interactions.create(
        model=chosen_model,
        system_instruction=EXTRACTION_SYSTEM_PROMPT,
        input=[
            {
                "type": "text",
                "text": (
                    "Inspect this healthcare/retail product photo and extract the fields in ALL CAPS "
                    "matching the Product Master Excel format: Product Name (include strength/volume), "
                    "Packing Type, Conversion setup (unit inside the package — BOTTLE/TUBE/CAN/CONTAINER "
                    "for single liquid/cream containers, TABLET/CAPSULE for pill boxes), Product Manufacturer "
                    "(with explicit confidence flag), and Packing Each Qty (numeric count per package, '1' for single bottle/tube/can)."
                ),
            },
            {
                "type": "image",
                "data": encoded,
                "mime_type": mime_type,
                "resolution": "high",
            },
        ],
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": ProductExtractionAI.model_json_schema(),
        },
        store=False,
    )

    if not interaction.output_text:
        raise RuntimeError("Gemini returned an empty response for this image.")

    parsed = ProductExtractionAI.model_validate_json(interaction.output_text)
    return normalize_extraction_result(parsed), chosen_model
