from __future__ import annotations

import csv
import io
from typing import Iterable

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from backend.models import ProductRecord

MAIN_HEADERS = [
    "Sr No",
    "Product Name",
    "Reference Photo (click to open)",
    "Packing Type",
    "Purchase Unit",
    "Conversion setup",
    "Product Manufacturer",
    "Packing Each Qty",
    "Data Fill by Staff",
]

CSV_HEADERS = [
    *MAIN_HEADERS,
    "Manufacturer Confidence",
    "Confidence Note",
    "Review Status",
]

PACKING_LOOKUP_ROWS = [
    ("Box", "Box"),
    ("Bottle", "Bottle"),
    ("Pouch", "Pouch"),
    ("Roll", "Roll"),
    ("Strip", "Strip"),
    ("Can", "Can"),
    ("Jar", "Jar"),
    ("Sachet", "Sachet"),
    ("Pack", "Pack"),
    ("Tube", "Tube"),
    ("Container", "Container"),
]


def _parse_qty_cell(raw_qty: str) -> int | str:
    cleaned = (raw_qty or "").strip()
    if cleaned.isdigit():
        return int(cleaned)
    return cleaned


def _confidence_label(record: ProductRecord) -> str:
    if record.manufacturer_confident:
        return "CONFIDENT"
    return "NOT CONFIDENT"


def build_csv_bytes(records: Iterable[ProductRecord]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_HEADERS)
    for sr_no, rec in enumerate(records, start=1):
        writer.writerow(
            [
                sr_no,
                rec.product_name.upper(),
                rec.photo_id,
                rec.packaging_type.upper(),
                rec.purchase_unit.upper(),
                rec.conversion_setup.upper(),
                rec.product_manufacturer.upper(),
                rec.product_quantity,
                rec.staff_data.upper() if rec.staff_data else "",
                _confidence_label(rec),
                rec.manufacturer_confidence_note,
                rec.staff_status.upper(),
            ]
        )
    return buf.getvalue().encode("utf-8-sig")


def build_xlsx_bytes(records: Iterable[ProductRecord], *, sheet_title: str = "Accra Team") -> bytes:
    record_list = list(records)
    wb = Workbook()
    ws = wb.active
    ws.title = (sheet_title or "Accra Team")[:31]

    thin_side = Side(style="thin", color="D1D5DB")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    green_fill = PatternFill(start_color="38761D", end_color="38761D", fill_type="solid")
    gold_fill = PatternFill(start_color="B45F06", end_color="B45F06", fill_type="solid")
    warn_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    header_font = Font(name="Calibri", color="FFFFFF", bold=True, size=11)
    top_note_font = Font(name="Calibri", color="111827", size=10)
    body_font = Font(name="Calibri", color="111827", size=10)

    # Row 1: CAP marker across B1:I1
    for col_idx in range(2, 10):
        cell = ws.cell(row=1, column=col_idx, value="CAP")
        cell.font = top_note_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    # Row 2: Team workflow notes matching template
    row2_notes = {
        3: "Team will Enter",
        4: "Team will Enter",
        5: "Team will Enter",
        6: "Team will Enter",
        7: "Team will Enter",
        8: "Pharmacy Team",
        9: "Team will work on this",
    }
    for col_idx, label in row2_notes.items():
        cell = ws.cell(row=2, column=col_idx, value=label)
        cell.font = top_note_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    # Row 3: Main green & gold header row
    for col_idx, title in enumerate(MAIN_HEADERS, start=1):
        cell = ws.cell(row=3, column=col_idx, value=title)
        cell.fill = gold_fill if col_idx >= 8 else green_fill
        cell.font = header_font
        cell.border = cell_border
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    ws.row_dimensions[3].height = 24
    ws.freeze_panes = "A4"

    # Rows 4+: Product rows
    for sr_no, rec in enumerate(record_list, start=1):
        row_idx = sr_no + 3
        values = [
            sr_no,
            rec.product_name.upper(),
            rec.photo_id,
            rec.packaging_type.upper(),
            rec.purchase_unit.upper(),
            rec.conversion_setup.upper(),
            rec.product_manufacturer.upper(),
            _parse_qty_cell(rec.product_quantity),
            rec.staff_data.upper() if rec.staff_data else "",
        ]
        for col_idx, val in enumerate(values, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.font = body_font
            cell.border = cell_border
            if col_idx in (1, 8):
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")

        if not rec.manufacturer_confident:
            mfg_cell = ws.cell(row=row_idx, column=7)
            mfg_cell.fill = warn_fill
            note_text = rec.manufacturer_confidence_note or "Verify manufacturer name on photo"
            mfg_cell.comment = Comment(f"Not Confident: {note_text}", "MedCatalog AI")

    # Columns N & O: Packing Type / Purchase Unit reference table (matching template)
    for idx, heading in enumerate(["Packing Type", "Purchase Unit"], start=14):
        c = ws.cell(row=3, column=idx, value=heading)
        c.fill = green_fill
        c.font = header_font
        c.border = cell_border
        c.alignment = Alignment(horizontal="center", vertical="center")

    for offset, (pack, unit) in enumerate(PACKING_LOOKUP_ROWS, start=4):
        c1 = ws.cell(row=offset, column=14, value=pack)
        c2 = ws.cell(row=offset, column=15, value=unit)
        c1.font = body_font
        c2.font = body_font
        c1.border = cell_border
        c2.border = cell_border

    col_widths = {
        "A": 7,
        "B": 54,
        "C": 29,
        "D": 15,
        "E": 15,
        "F": 18,
        "G": 28,
        "H": 17,
        "I": 22,
        "N": 16,
        "O": 16,
    }
    for letter, width in col_widths.items():
        ws.column_dimensions[letter].width = width

    # Second sheet: AI Confidence & Staff Audit trail
    audit_ws = wb.create_sheet(title="Confidence & Audit")
    audit_headers = [
        "Sr No",
        "Reference Photo (Photo ID)",
        "Product Name",
        "Product Manufacturer",
        "Manufacturer Confidence",
        "Confidence Note",
        "Review Status",
        "Extra Label Info",
        "Batch / Facility",
        "Original Filename",
    ]
    audit_ws.append(audit_headers)
    for col_idx in range(1, len(audit_headers) + 1):
        c = audit_ws.cell(row=1, column=col_idx)
        c.fill = green_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="left", vertical="center")
    audit_ws.freeze_panes = "A2"

    for sr_no, rec in enumerate(record_list, start=1):
        audit_ws.append(
            [
                sr_no,
                rec.photo_id,
                rec.product_name.upper(),
                rec.product_manufacturer.upper(),
                _confidence_label(rec),
                rec.manufacturer_confidence_note,
                rec.staff_status.upper(),
                rec.extra_details,
                rec.batch_name,
                rec.original_filename,
            ]
        )
        if not rec.manufacturer_confident:
            audit_ws.cell(row=sr_no + 1, column=5).fill = warn_fill

    for idx, width in enumerate([8, 28, 46, 26, 22, 36, 16, 30, 22, 26], start=1):
        col_letter = audit_ws.cell(row=1, column=idx).column_letter
        audit_ws.column_dimensions[col_letter].width = width

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
