from __future__ import annotations

import io
import json
import re
from typing import Any, Optional

from google import genai
from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill

from backend import extractor
from backend.models import ExcelAuditRowResult

HEADER_ALIASES = {
    "product_name": {"product name", "item name", "product", "description", "drug name"},
    "product_manufacturer": {
        "product manufacturer",
        "manufacturer",
        "mfg",
        "company",
        "brand/manufacturer",
    },
    "packaging_type": {"packing type", "packaging type", "package type", "pack type"},
    "purchase_unit": {"purchase unit", "order unit", "unit"},
    "conversion_setup": {"conversion setup", "conversion", "dispensing unit", "inner unit"},
    "product_quantity": {"packing each qty", "product quantity", "quantity", "qty", "each qty"},
}


def _norm_header(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val).strip().lower())


def _norm_val(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val).strip())


def detect_sheet_and_columns(
    xlsx_bytes: bytes,
) -> tuple[str, int, dict[str, int], list[dict[str, Any]]]:
    """Find the active data sheet, header row, column indices (1-based), and parsed rows."""
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=True)

    best_sheet = wb.active.title
    best_header_row = 1
    best_col_map: dict[str, int] = {}

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        max_scan_row = min(ws.max_row, 15)
        max_scan_col = min(ws.max_column, 25)
        for r in range(1, max_scan_row + 1):
            col_map: dict[str, int] = {}
            for c in range(1, max_scan_col + 1):
                h = _norm_header(ws.cell(row=r, column=c).value)
                if not h:
                    continue
                for canonical, aliases in HEADER_ALIASES.items():
                    if h in aliases and canonical not in col_map:
                        col_map[canonical] = c
            if "product_name" in col_map and len(col_map) >= 2:
                if len(col_map) > len(best_col_map):
                    best_sheet = sheet_name
                    best_header_row = r
                    best_col_map = col_map
                break
        if "product_name" in best_col_map and "product_manufacturer" in best_col_map:
            break

    if "product_name" not in best_col_map:
        raise ValueError(
            "Could not find a 'Product Name' column in the uploaded Excel file. "
            "Make sure your sheet has a header row with 'Product Name' and 'Product Manufacturer'."
        )

    ws = wb[best_sheet]
    parsed_rows: list[dict[str, Any]] = []
    prod_col = best_col_map["product_name"]

    for r in range(best_header_row + 1, ws.max_row + 1):
        product_name = _norm_val(ws.cell(row=r, column=prod_col).value)
        if not product_name:
            continue
        row_data: dict[str, Any] = {
            "row_number": r,
            "product_name": product_name,
            "product_manufacturer": _norm_val(
                ws.cell(row=r, column=best_col_map["product_manufacturer"]).value
            )
            if "product_manufacturer" in best_col_map
            else "",
            "packaging_type": _norm_val(
                ws.cell(row=r, column=best_col_map["packaging_type"]).value
            )
            if "packaging_type" in best_col_map
            else "",
            "purchase_unit": _norm_val(
                ws.cell(row=r, column=best_col_map["purchase_unit"]).value
            )
            if "purchase_unit" in best_col_map
            else "",
            "conversion_setup": _norm_val(
                ws.cell(row=r, column=best_col_map["conversion_setup"]).value
            )
            if "conversion_setup" in best_col_map
            else "",
            "product_quantity": _norm_val(
                ws.cell(row=r, column=best_col_map["product_quantity"]).value
            )
            if "product_quantity" in best_col_map
            else "",
        }
        parsed_rows.append(row_data)

    if not parsed_rows:
        raise ValueError("No product rows with a Product Name were found under the header row.")

    return best_sheet, best_header_row, best_col_map, parsed_rows


def _same_manufacturer(existing: str, candidate: str) -> bool:
    """Compare manufacturer strings ignoring punctuation/corporate suffixes."""
    def strip_corp(val: str) -> str:
        s = re.sub(r"[^A-Z0-9\s]", " ", val.upper())
        s = re.sub(
            r"\b(LIMITED|LTD|INC|INCORPORATED|LLC|PLC|GMBH|CO|CORP|CORPORATION|PVT|PRIVATE|PHARMACEUTICALS|PHARMA|LABORATORIES|LABS)\b",
            "",
            s,
        )
        return re.sub(r"\s+", " ", s).strip()

    a = re.sub(r"\s+", " ", existing.strip().upper())
    b = re.sub(r"\s+", " ", candidate.strip().upper())
    if not a or not b:
        return False
    if a == b:
        return True
    sa, sb = strip_corp(a), strip_corp(b)
    if sa and sb and (sa == sb or sa in sb or sb in sa):
        return True
    return False


def audit_excel_row(
    row_data: dict[str, Any],
    *,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    client: Optional[genai.Client] = None,
) -> ExcelAuditRowResult:
    """Verify manufacturer and related packaging fields using Product Name + live web search.

    Only changes a value when certain it is wrong; leaves it untouched when unsure.
    """
    row_num = int(row_data["row_number"])
    product_name = str(row_data["product_name"])
    orig_mfg = str(row_data.get("product_manufacturer", ""))
    orig_pack = str(row_data.get("packaging_type", ""))
    orig_unit = str(row_data.get("purchase_unit", ""))
    orig_conv = str(row_data.get("conversion_setup", ""))
    orig_qty = str(row_data.get("product_quantity", ""))

    if client is None:
        resolved_key = (api_key or extractor.get_gemini_api_key()).strip()
        if not resolved_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        client = extractor._get_client(resolved_key)

    chosen_model = (model or extractor.get_default_model()).strip() or extractor.DEFAULT_MODEL

    search_base = extractor._clean_search_query(product_name.upper())
    snippets = extractor.search_web_snippets(f"{search_base} manufacturer company")
    brand_lead = " ".join(search_base.split()[:2])
    if brand_lead and len(snippets) < 4:
        for extra in extractor.search_web_snippets(
            f'"{brand_lead}" "manufactured by" OR "owned by" OR "manufacturer"',
            max_results=3,
        ):
            if extra not in snippets:
                snippets.append(extra)

    new_mfg = orig_mfg
    mfg_action: str = "unsure"
    reasons: list[str] = []
    changed_fields: list[str] = []

    if snippets:
        prompt = (
            f"Product Name: {product_name}\n"
            f"Current Excel Manufacturer: {orig_mfg or '(EMPTY)'}\n"
            f"Current Excel Packing Type: {orig_pack or '(EMPTY)'}\n"
            f"Current Excel Conversion setup: {orig_conv or '(EMPTY)'}\n"
            "Web search results:\n"
            + "\n".join(f"- {s}" for s in snippets)
            + "\n\nTASK: Audit ONLY using the Product Name and Web Search Results above.\n"
            "1. Manufacturer check:\n"
            "   - Set status='confirmed' if the Current Excel Manufacturer is confirmed correct by the search results (or is an acceptable brand/short name for that exact manufacturer).\n"
            "   - Set status='changed' ONLY if you are 100% SURE the Current Excel Manufacturer is WRONG (or empty/UNKNOWN) AND the search results clearly prove the true manufacturer company.\n"
            "   - Set status='unsure' if the search results are ambiguous, incomplete, or do not clearly prove the manufacturer — in that case, DO NOT change it.\n"
            "2. Dosage-form check (from Product Name ONLY when 100% obvious):\n"
            "   - e.g., if Product Name explicitly says TABLETS/CAPSULES and Current Conversion setup is blatantly wrong (like BOTTLE), suggest corrected_conversion_setup ('TABLET' or 'CAPSULE'). Otherwise keep null.\n"
            'Return ONLY raw JSON (no markdown): {"status": "confirmed"|"changed"|"unsure", "corrected_manufacturer": "ALL CAPS COMPANY OR NULL", "corrected_conversion_setup": "TABLET/CAPSULE/ETC OR NULL", "reason": "short explanation"}'
        )

        try:
            interaction, _ = extractor._create_interaction_with_fallback(
                client,
                preferred_model=chosen_model,
                input_payload=prompt,
                generation_config={"thinking_level": "minimal", "max_output_tokens": 200},
            )
            data = json.loads(extractor._strip_fences(interaction.output_text or "{}"))
            status = str(data.get("status") or "unsure").strip().lower()
            cand_mfg = re.sub(
                r"\s+", " ", str(data.get("corrected_manufacturer") or "").strip().upper()
            )
            cand_conv = re.sub(
                r"\s+", " ", str(data.get("corrected_conversion_setup") or "").strip().upper()
            )
            ai_reason = str(data.get("reason") or "").strip()

            if (
                status == "changed"
                and cand_mfg
                and cand_mfg not in ("UNKNOWN", "NULL", "NONE", "N/A")
                and not _same_manufacturer(orig_mfg, cand_mfg)
            ):
                new_mfg = cand_mfg
                mfg_action = "changed"
                changed_fields.append("Product Manufacturer")
                reasons.append(
                    f"Manufacturer changed from '{orig_mfg or 'EMPTY'}' to '{new_mfg}' ({ai_reason or 'verified via search'})"
                )
            elif status == "confirmed" and orig_mfg and orig_mfg.upper() != "UNKNOWN":
                mfg_action = "confirmed"
                if ai_reason:
                    reasons.append(ai_reason)
            else:
                mfg_action = "unsure"
                reasons.append(
                    ai_reason or "Unsure from web search — kept existing manufacturer as-is."
                )

            if cand_conv and cand_conv not in ("NULL", "NONE", "UNKNOWN", ""):
                norm_conv = extractor.normalize_conversion_setup(cand_conv, orig_pack.upper())
                if orig_conv and norm_conv != orig_conv.upper():
                    changed_fields.append("Conversion setup")
                    reasons.append(
                        f"Conversion setup changed from '{orig_conv}' to '{norm_conv}'"
                    )
                    orig_conv_corrected = norm_conv
                else:
                    orig_conv_corrected = orig_conv
            else:
                orig_conv_corrected = orig_conv
        except Exception as exc:
            mfg_action = "unsure"
            orig_conv_corrected = orig_conv
            reasons.append(f"Search verification skipped ({exc}) — kept existing values as-is.")
    else:
        orig_conv_corrected = orig_conv
        reasons.append("No web search results found — kept existing manufacturer as-is.")

    # Deterministic check: Purchase Unit should match Packing Type when Packing Type is present
    new_pack = orig_pack
    new_unit = orig_unit
    if orig_pack and (
        not orig_unit or orig_unit.strip().upper() != orig_pack.strip().upper()
    ):
        new_unit = orig_pack.strip().upper() if orig_pack.isupper() else orig_pack
        changed_fields.append("Purchase Unit")
        reasons.append(
            f"Purchase Unit synced to Packing Type ('{orig_unit or 'EMPTY'}' -> '{new_unit}')"
        )

    new_qty = orig_qty
    overall_status: str = (
        "changed"
        if changed_fields
        else ("confirmed" if mfg_action == "confirmed" else "unsure")
    )

    return ExcelAuditRowResult(
        row_number=row_num,
        product_name=product_name,
        original_manufacturer=orig_mfg,
        corrected_manufacturer=new_mfg,
        manufacturer_action=mfg_action,  # type: ignore[arg-type]
        original_packing_type=orig_pack,
        corrected_packing_type=new_pack,
        original_purchase_unit=orig_unit,
        corrected_purchase_unit=new_unit,
        original_conversion_setup=orig_conv,
        corrected_conversion_setup=orig_conv_corrected,
        original_quantity=orig_qty,
        corrected_quantity=new_qty,
        changed_fields=changed_fields,
        audit_status=overall_status,  # type: ignore[arg-type]
        reason=" | ".join(r for r in reasons if r),
    )


def build_corrected_excel(
    original_xlsx_bytes: bytes,
    sheet_name: str,
    header_row: int,
    col_map: dict[str, int],
    audited_rows: list[ExcelAuditRowResult],
) -> bytes:
    """Create a corrected copy of the uploaded Excel sheet, highlighting & logging all changes."""
    wb = load_workbook(io.BytesIO(original_xlsx_bytes))
    ws = wb[sheet_name]

    changed_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    unsure_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(name="Calibri", color="FFFFFF", bold=True, size=11)

    # Append audit status columns right after the used data table (avoid overwriting columns N/O if used)
    last_used_col = max(col_map.values())
    audit_status_col = last_used_col + 1
    audit_note_col = last_used_col + 2
    while ws.cell(row=header_row, column=audit_status_col).value is not None:
        audit_status_col += 1
        audit_note_col = audit_status_col + 1

    for col_i, title in [
        (audit_status_col, "AI Audit Status"),
        (audit_note_col, "AI Change Details"),
    ]:
        hcell = ws.cell(row=header_row, column=col_i, value=title)
        hcell.fill = header_fill
        hcell.font = header_font
        hcell.alignment = Alignment(horizontal="center", vertical="center")

    for item in audited_rows:
        r = item.row_number
        if "product_manufacturer" in col_map and item.corrected_manufacturer != item.original_manufacturer:
            c = ws.cell(row=r, column=col_map["product_manufacturer"])
            c.value = item.corrected_manufacturer
            c.fill = changed_fill
            c.comment = Comment(
                f"Changed from '{item.original_manufacturer or 'EMPTY'}' to '{item.corrected_manufacturer}'. {item.reason}",
                "MedCatalog AI",
            )
        elif "product_manufacturer" in col_map and item.manufacturer_action == "unsure":
            c = ws.cell(row=r, column=col_map["product_manufacturer"])
            c.fill = unsure_fill

        if "purchase_unit" in col_map and item.corrected_purchase_unit != item.original_purchase_unit:
            c = ws.cell(row=r, column=col_map["purchase_unit"])
            c.value = item.corrected_purchase_unit
            c.fill = changed_fill
            c.comment = Comment(
                f"Changed from '{item.original_purchase_unit or 'EMPTY'}' to '{item.corrected_purchase_unit}'.",
                "MedCatalog AI",
            )

        if (
            "conversion_setup" in col_map
            and item.corrected_conversion_setup != item.original_conversion_setup
        ):
            c = ws.cell(row=r, column=col_map["conversion_setup"])
            c.value = item.corrected_conversion_setup
            c.fill = changed_fill
            c.comment = Comment(
                f"Changed from '{item.original_conversion_setup or 'EMPTY'}' to '{item.corrected_conversion_setup}'.",
                "MedCatalog AI",
            )

        status_label = (
            f"CHANGED ({', '.join(item.changed_fields)})"
            if item.audit_status == "changed"
            else ("CONFIRMED" if item.audit_status == "confirmed" else "UNSURE (KEPT AS IS)")
        )
        scell = ws.cell(row=r, column=audit_status_col, value=status_label)
        ncell = ws.cell(row=r, column=audit_note_col, value=item.reason)
        if item.audit_status == "changed":
            scell.fill = changed_fill
        elif item.audit_status == "unsure":
            scell.fill = unsure_fill

    ws.column_dimensions[ws.cell(row=header_row, column=audit_status_col).column_letter].width = 28
    ws.column_dimensions[ws.cell(row=header_row, column=audit_note_col).column_letter].width = 52

    # Dedicated Change Log sheet for quick review
    log_title = "AI Change Log"
    if log_title in wb.sheetnames:
        del wb[log_title]
    log_ws = wb.create_sheet(title=log_title)
    log_headers = [
        "Excel Row",
        "Product Name",
        "Audit Status",
        "Changed Fields",
        "Original Manufacturer",
        "Corrected Manufacturer",
        "Original Purchase Unit",
        "Corrected Purchase Unit",
        "Original Conversion Setup",
        "Corrected Conversion Setup",
        "Reason / Search Evidence",
    ]
    log_ws.append(log_headers)
    for col_idx in range(1, len(log_headers) + 1):
        c = log_ws.cell(row=1, column=col_idx)
        c.fill = header_fill
        c.font = header_font
    log_ws.freeze_panes = "A2"

    for idx, item in enumerate(audited_rows, start=2):
        log_ws.append(
            [
                item.row_number,
                item.product_name,
                item.audit_status.upper(),
                ", ".join(item.changed_fields) if item.changed_fields else "None",
                item.original_manufacturer,
                item.corrected_manufacturer,
                item.original_purchase_unit,
                item.corrected_purchase_unit,
                item.original_conversion_setup,
                item.corrected_conversion_setup,
                item.reason,
            ]
        )
        if item.audit_status == "changed":
            log_ws.cell(row=idx, column=3).fill = changed_fill
            log_ws.cell(row=idx, column=6).fill = changed_fill
        elif item.audit_status == "unsure":
            log_ws.cell(row=idx, column=3).fill = unsure_fill

    for col_idx, width in enumerate([10, 48, 16, 24, 24, 24, 20, 20, 22, 22, 52], start=1):
        letter = log_ws.cell(row=1, column=col_idx).column_letter
        log_ws.column_dimensions[letter].width = width

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
