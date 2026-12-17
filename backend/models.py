from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class ProductExtractionAI(BaseModel):
    """Structured extraction schema returned by Gemini for a healthcare product image."""

    product_name: str = Field(
        description=(
            "Full product name visible on the item/packaging in ALL CAPS, including strength/size/volume "
            "and brand/variant in parentheses when helpful (e.g., "
            "'VASELINE INTENSIVE CARE 400ML (ALOE SOOTHE WITH PURE ALOE)', "
            "'CYCLOPHOSPHAMIDE TABLETS IP 50 MG (PHOSMIRA)', "
            "'PARACETAMOL 500MG (ACETAMINOPHEN U.S.P)'). "
            "Leave empty string if unreadable."
        )
    )
    packaging_type: str = Field(
        description=(
            "Outer package container (Packing Type) in ALL CAPS. Prefer exact values from: "
            "BOX, BOTTLE, CONTAINER, POUCH, ROLL, STRIP, CAN, JAR, SACHET, PACK, TUBE, VIAL, CARTON. "
            "Use 'UNKNOWN' if cannot be determined."
        )
    )
    conversion_setup: str = Field(
        description=(
            "Individual unit inside the package (Conversion setup) in ALL CAPS. "
            "For boxes/packs of pills, use TABLET or CAPSULE. "
            "For a single bottle/can/tube/jar/container of liquid, lotion, cream, or ointment, "
            "use the unit container itself (BOTTLE, CAN, TUBE, JAR, or CONTAINER) — NOT mL or g. "
            "Other valid values: VIAL, AMPOULE, SACHET, POUCH, STRIP, ROLL, PIECE, PAIR, SWAB, SYRINGE."
        )
    )
    product_manufacturer: str = Field(
        description=(
            "Manufacturer company name (or primary brand company if no separate manufacturer is printed) "
            "written on the item in ALL CAPS (e.g., 'PFIZER', 'VASELINE', 'NIVEA', 'LUPIN', 'ERNEST CHEMISTS LIMITED'). "
            "Use 'UNKNOWN' if not visible or unreadable."
        )
    )
    manufacturer_confident: bool = Field(
        description=(
            "True ONLY if the manufacturer/company name is clearly printed and unambiguously readable. "
            "False if blurry, cut off, partially visible, inferred from an ambiguous logo, or missing."
        )
    )
    manufacturer_confidence_note: str = Field(
        description=(
            "Brief explanation for manufacturer confidence, e.g., "
            "'Clearly printed on front label' or 'Not confident: company name partially obscured / blurry'."
        )
    )
    product_quantity: str = Field(
        description=(
            "Packing Each Qty: numeric count of Conversion setup units inside 1 Packing Type. "
            "For a single bottle/tube/can/jar/container (e.g., 1 bottle of 400ml lotion), return '1'. "
            "For a box/pack containing multiple items (e.g., 100 tablets, 10x10=100, 10 vials), return the total integer count like '100' or '10'. "
            "Return '' only if impossible to determine."
        )
    )
    extra_details: str = Field(
        description=(
            "Other helpful printed label details if visible (e.g., REF/catalog number, NDC, sterile/non-sterile, latex-free)."
        )
    )
    overall_confidence: Literal["high", "medium", "low"] = Field(
        description="Overall confidence across all extracted fields."
    )


class ProductRecord(BaseModel):
    """Full database & API representation of an extracted product record."""

    id: int
    photo_id: str
    original_filename: str
    image_url: str
    batch_name: str = ""
    product_name: str = ""
    packaging_type: str = ""
    purchase_unit: str = ""
    conversion_setup: str = ""
    product_manufacturer: str = ""
    manufacturer_confident: bool = False
    manufacturer_confidence_note: str = ""
    product_quantity: str = ""
    staff_data: str = ""
    staff_status: Literal["pending", "verified", "needs_reshoot"] = "pending"
    extra_details: str = ""
    overall_confidence: Literal["high", "medium", "low"] = "low"
    extraction_status: Literal["extracting", "extracted", "failed", "manual"] = "extracted"
    extraction_error: Optional[str] = None
    model_used: str = ""
    created_at: str
    updated_at: str


class ProductRecordUpdate(BaseModel):
    """Editable fields when staff updates a record in the web UI."""

    photo_id: Optional[str] = None
    batch_name: Optional[str] = None
    product_name: Optional[str] = None
    packaging_type: Optional[str] = None
    purchase_unit: Optional[str] = None
    sync_purchase_unit: bool = True
    conversion_setup: Optional[str] = None
    product_manufacturer: Optional[str] = None
    manufacturer_confident: Optional[bool] = None
    manufacturer_confidence_note: Optional[str] = None
    product_quantity: Optional[str] = None
    staff_data: Optional[str] = None
    staff_status: Optional[Literal["pending", "verified", "needs_reshoot"]] = None
    extra_details: Optional[str] = None
    overall_confidence: Optional[Literal["high", "medium", "low"]] = None


class ApiKeySettingsRequest(BaseModel):
    api_key: Optional[str] = None
    default_model: Optional[str] = None


class BulkStaffUpdateRequest(BaseModel):
    staff_data: str
    only_empty: bool = True


class ExcelAuditRowResult(BaseModel):
    row_number: int
    product_name: str
    original_manufacturer: str = ""
    corrected_manufacturer: str = ""
    manufacturer_action: Literal["changed", "confirmed", "unsure"] = "unsure"
    original_packing_type: str = ""
    corrected_packing_type: str = ""
    original_purchase_unit: str = ""
    corrected_purchase_unit: str = ""
    original_conversion_setup: str = ""
    corrected_conversion_setup: str = ""
    original_quantity: str = ""
    corrected_quantity: str = ""
    changed_fields: list[str] = Field(default_factory=list)
    audit_status: Literal["changed", "confirmed", "unsure"] = "unsure"
    reason: str = ""


class ExcelAuditJob(BaseModel):
    job_id: str
    filename: str
    sheet_name: str
    status: Literal["running", "completed", "failed"] = "running"
    total_rows: int = 0
    processed_rows: int = 0
    changed_count: int = 0
    confirmed_count: int = 0
    unsure_count: int = 0
    error: Optional[str] = None
    rows: list[ExcelAuditRowResult] = Field(default_factory=list)
