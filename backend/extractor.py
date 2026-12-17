from __future__ import annotations

import base64
from io import BytesIO
import html
import json
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

import httpx
from google import genai
from google.genai import types
from PIL import Image, ImageOps

from backend.models import ProductExtractionAI

ALLOWED_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-carbon",
)

DEFAULT_MODEL = "gemini-3.5-flash-lite"
MODEL_FALLBACK_ORDER = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
)

_CLIENT_CACHE: dict[str, genai.Client] = {}
_MFG_VERIFY_CACHE: dict[tuple[str, str], tuple[str, bool, str]] = {}
_RATE_LIMITED_UNTIL: dict[str, float] = {}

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
- "product_manufacturer": STRICT RULE — ONLY enter a company name here if "Manufactured by", "Mfg. by", "Made by", "Fabricant", or an explicit company name (with LTD/LIMITED/INC/GMBH/PVT/PHARMA/LABORATORIES) is literally printed on the item. Do NOT guess and do NOT copy a front-label product brand name (such as YAZZ, SOFTCARE, CAREFREE, XPEL, ALWAYS, TAMPAX, BIODERMA) unless the label explicitly names it as manufacturer. If not explicitly printed, return "UNKNOWN".
- "manufacturer_confident": boolean (true ONLY when an explicit manufacturer company name is clearly printed and readable on the packaging; false if only a brand name is visible, blurry, or missing).
- "manufacturer_confidence_note": Short note stating whether a manufacturer company was literally printed or not.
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
            http_options=types.HttpOptions(
                timeout=25000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        _CLIENT_CACHE[api_key] = client
    return client


def _is_retryable_model_error(exc: Exception) -> bool:
    msg = str(exc).upper()
    return any(
        token in msg
        for token in (
            "429",
            "RESOURCE_EXHAUSTED",
            "TOO_MANY_REQUESTS",
            "RATE LIMIT",
            "503",
            "SERVICE_UNAVAILABLE",
            "404",
            "NOT_FOUND",
            "NO LONGER AVAILABLE",
        )
    )


def _generation_config_for_model(model_name: str, base_config: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(base_config)
    if "3.1" in model_name:
        cfg.pop("thinking_level", None)
    return cfg


def _create_interaction_with_fallback(
    client: genai.Client,
    *,
    preferred_model: str,
    input_payload: Any,
    generation_config: dict[str, Any],
) -> tuple[Any, str]:
    now = time.monotonic()
    candidates = [preferred_model] + [m for m in MODEL_FALLBACK_ORDER if m != preferred_model]
    active = [m for m in candidates if _RATE_LIMITED_UNTIL.get(m, 0.0) <= now]
    if not active:
        active = candidates

    last_exc: Optional[Exception] = None
    for model_name in active:
        cfg = _generation_config_for_model(model_name, generation_config)
        try:
            resp = client.interactions.create(
                model=model_name,
                input=input_payload,
                generation_config=cfg,
                store=False,
            )
            return resp, model_name
        except Exception as exc:
            if "THINKING_LEVEL" in str(exc).upper() and "thinking_level" in cfg:
                cfg_no_think = dict(cfg)
                cfg_no_think.pop("thinking_level", None)
                try:
                    resp = client.interactions.create(
                        model=model_name,
                        input=input_payload,
                        generation_config=cfg_no_think,
                        store=False,
                    )
                    return resp, model_name
                except Exception as inner_exc:
                    exc = inner_exc
            last_exc = exc
            if _is_retryable_model_error(exc):
                _RATE_LIMITED_UNTIL[model_name] = time.monotonic() + 60.0
                continue
            raise

    assert last_exc is not None
    raise RuntimeError(
        f"Gemini quota/availability limit reached across models ({', '.join(active)}): {last_exc}"
    ) from last_exc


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
    mfg = re.sub(r"\s+", " ", (parsed.product_manufacturer or "UNKNOWN").strip().upper()) or "UNKNOWN"
    confident = bool(parsed.manufacturer_confident) and mfg not in ("UNKNOWN", "N/A", "NONE", "")
    if not confident and mfg in ("", "N/A", "NONE"):
        mfg = "UNKNOWN"
    return ProductExtractionAI(
        product_name=re.sub(r"\s+", " ", parsed.product_name.strip().upper()),
        packaging_type=pack,
        conversion_setup=conv,
        product_manufacturer=mfg,
        manufacturer_confident=confident,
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


def _strip_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _parse_json_output(raw_text: str) -> ProductExtractionAI:
    data: dict[str, Any] = json.loads(_strip_fences(raw_text))
    if "product_quantity" in data and data["product_quantity"] is not None:
        data["product_quantity"] = str(data["product_quantity"])
    else:
        data["product_quantity"] = ""
    if "extra_details" not in data or data["extra_details"] is None:
        data["extra_details"] = ""
    if "manufacturer_confidence_note" not in data or data["manufacturer_confidence_note"] is None:
        data["manufacturer_confidence_note"] = ""
    if "product_manufacturer" not in data or not data["product_manufacturer"]:
        data["product_manufacturer"] = "UNKNOWN"
    if "overall_confidence" not in data or data["overall_confidence"] not in ("high", "medium", "low"):
        data["overall_confidence"] = "medium"
    return ProductExtractionAI.model_validate(data)


def search_web_snippets(query: str, *, max_results: int = 5) -> list[str]:
    """Query DuckDuckGo HTML (and Wikipedia fallback) for manufacturer verification snippets."""
    results: list[str] = []
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    try:
        resp = httpx.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers=headers,
            timeout=8.0,
            follow_redirects=True,
        )
        if resp.status_code == 200:
            titles = re.findall(r"result__a[^>]*>(.*?)</a>", resp.text, re.S)
            snippets = re.findall(r"result__snippet[^>]*>(.*?)</a>", resp.text, re.S)
            for i in range(min(max_results, max(len(titles), len(snippets)))):
                t = html.unescape(re.sub(r"<[^>]+>", "", titles[i])).strip() if i < len(titles) else ""
                s = html.unescape(re.sub(r"<[^>]+>", "", snippets[i])).strip() if i < len(snippets) else ""
                if t or s:
                    results.append(f"{t} - {s}".strip(" -"))
    except Exception:
        pass

    if not results:
        try:
            wiki = httpx.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "format": "json",
                    "srlimit": 3,
                },
                headers=headers,
                timeout=6.0,
            )
            if wiki.status_code == 200:
                for item in wiki.json().get("query", {}).get("search", []):
                    title = str(item.get("title", "")).strip()
                    snip = html.unescape(re.sub(r"<[^>]+>", "", str(item.get("snippet", "")))).strip()
                    if title or snip:
                        results.append(f"{title} - {snip}".strip(" -"))
        except Exception:
            pass

    return results


def _clean_search_query(product_name: str) -> str:
    # Remove parenthetical descriptions and dosage noise for cleaner search hits
    short = re.sub(r"\([^)]*\)", "", product_name or "").strip()
    short = re.sub(r"\b\d+(?:\.\d+)?\s*(?:ML|MG|G|KG|LITRE|L|FL\.?\s*OZ|OZ|PCS|S|BINDEN|MM)\b", "", short, flags=re.IGNORECASE)
    short = re.sub(r"\s+", " ", short).strip()
    words = short.split()[:6]
    return " ".join(words) or product_name.strip()


def verify_manufacturer_with_search(
    *,
    product_name: str,
    printed_manufacturer: str,
    printed_confident: bool,
    printed_note: str,
    extra_details: str = "",
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    client: Optional[genai.Client] = None,
) -> tuple[str, bool, str]:
    """Verify the true legal manufacturer via live web search; never guess if unknown."""
    norm_product = re.sub(r"\s+", " ", (product_name or "").strip().upper())
    norm_printed = re.sub(r"\s+", " ", (printed_manufacturer or "").strip().upper()) or "UNKNOWN"

    if not norm_product:
        return "UNKNOWN", False, "Product name unreadable — cannot search or verify manufacturer."

    cache_key = (norm_product, norm_printed)
    if cache_key in _MFG_VERIFY_CACHE:
        return _MFG_VERIFY_CACHE[cache_key]

    search_base = _clean_search_query(norm_product)
    snippets = search_web_snippets(f"{search_base} manufacturer company")
    brand_lead = " ".join(search_base.split()[:2])
    if brand_lead and len(snippets) < 4:
        for extra in search_web_snippets(f'"{brand_lead}" "manufactured by" OR "owned by" OR "manufacturer"', max_results=3):
            if extra not in snippets:
                snippets.append(extra)
    if not snippets and search_base != norm_product:
        snippets = search_web_snippets(f"{norm_product} manufacturer")

    if not snippets:
        if printed_confident and norm_printed != "UNKNOWN":
            res = (
                norm_printed,
                True,
                f"Printed on label (web search unavailable): {printed_note}".strip(": "),
            )
        else:
            res = (
                "UNKNOWN",
                False,
                "Manufacturer unknown — not clearly printed on label and web search returned no results.",
            )
        _MFG_VERIFY_CACHE[cache_key] = res
        return res

    # Fast deterministic match: if the label clearly printed a manufacturer and search snippets confirm it,
    # skip an extra Gemini call to save quota and time.
    if printed_confident and norm_printed not in ("UNKNOWN", "N/A", "NONE"):
        joined_upper = " ".join(snippets).upper()
        key_token = norm_printed.split()[0]
        if len(key_token) >= 3 and (norm_printed in joined_upper or key_token in joined_upper):
            res = (
                norm_printed,
                True,
                f"Confirmed on label and in search results: {printed_note}".strip(": "),
            )
            _MFG_VERIFY_CACHE[cache_key] = res
            return res

    if client is None:
        resolved_key = (api_key or get_gemini_api_key()).strip()
        if not resolved_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        client = _get_client(resolved_key)

    chosen_model = (model or get_default_model()).strip() or DEFAULT_MODEL
    verify_prompt = (
        f"Product: {norm_product}\n"
        f"Printed on label (if any): {norm_printed}\n"
        f"Extra label details: {extra_details or 'None'}\n"
        "Web search results:\n"
        + "\n".join(f"- {s}" for s in snippets)
        + "\n\nSTRICT RULES:\n"
        "1. Using ONLY the web search results above (and explicit label text if not contradicted), determine the TRUE manufacturer company in ALL CAPS "
        "(for example, LEXTA GHANA LIMITED for Yazz, NAOS for Bioderma, KENVUE for Carefree, PROCTER & GAMBLE for Always/Tampax, SUNDA INTERNATIONAL for Softcare, etc.).\n"
        "2. NEVER guess, invent, or copy a product brand name unless the search results explicitly confirm that company manufactures it.\n"
        "3. If the search results do NOT clearly identify the manufacturer company, you MUST return verified=false and manufacturer='UNKNOWN'.\n"
        'Return ONLY raw JSON (no markdown): {"verified": boolean, "manufacturer": "COMPANY NAME OR UNKNOWN", "note": "short reason citing search"}'
    )

    try:
        interaction, _ = _create_interaction_with_fallback(
            client,
            preferred_model=chosen_model,
            input_payload=verify_prompt,
            generation_config={"thinking_level": "minimal", "max_output_tokens": 160},
        )
        data = json.loads(_strip_fences(interaction.output_text or "{}"))
        verified = bool(data.get("verified"))
        cand_mfg = re.sub(r"\s+", " ", str(data.get("manufacturer") or "").strip().upper())
        note = str(data.get("note") or "").strip()

        if verified and cand_mfg and cand_mfg not in ("UNKNOWN", "N/A", "NONE"):
            res = (cand_mfg, True, f"Verified via search: {note}" if note else "Verified via web search")
        elif printed_confident and norm_printed not in ("UNKNOWN", "N/A", "NONE"):
            res = (
                norm_printed,
                True,
                f"Printed on label (search inconclusive): {printed_note}".strip(": "),
            )
        else:
            res = (
                "UNKNOWN",
                False,
                note or "Manufacturer unknown — could not verify from label or web search.",
            )
    except Exception:
        if printed_confident and norm_printed != "UNKNOWN":
            res = (norm_printed, True, f"Printed on label: {printed_note}")
        else:
            res = (
                "UNKNOWN",
                False,
                "Manufacturer unknown — verification check failed and not printed on label.",
            )

    _MFG_VERIFY_CACHE[cache_key] = res
    return res


def extract_product_from_image(
    image_path: Path,
    *,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    client: Optional[genai.Client] = None,
    high_detail: bool = False,
    verify_search: bool = True,
) -> tuple[ProductExtractionAI, str]:
    """Run fast Gemini multimodal extraction + web-search manufacturer verification."""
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

    interaction, used_model = _create_interaction_with_fallback(
        client,
        preferred_model=chosen_model,
        input_payload=[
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
    )

    if not interaction.output_text:
        raise RuntimeError("Gemini returned an empty response for this image.")

    parsed = normalize_extraction_result(_parse_json_output(interaction.output_text))

    if verify_search and parsed.product_name:
        verified_mfg, confident, note = verify_manufacturer_with_search(
            product_name=parsed.product_name,
            printed_manufacturer=parsed.product_manufacturer,
            printed_confident=parsed.manufacturer_confident,
            printed_note=parsed.manufacturer_confidence_note,
            extra_details=parsed.extra_details,
            model=used_model,
            api_key=api_key,
            client=client,
        )
        parsed = parsed.model_copy(
            update={
                "product_manufacturer": verified_mfg,
                "manufacturer_confident": confident,
                "manufacturer_confidence_note": note,
            }
        )

    return parsed, used_model
