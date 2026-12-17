from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv, set_key
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from backend import db, excel_auditor, exporter, extractor
from backend.models import (
    ApiKeySettingsRequest,
    BulkStaffUpdateRequest,
    ExcelAuditJob,
    ExcelAuditRowResult,
    ProductRecord,
    ProductRecordUpdate,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT_DIR / ".env"
FRONTEND_DIST = ROOT_DIR / "frontend" / "dist"

load_dotenv(ENV_PATH)

@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    db.get_uploads_dir()
    # Resume any rows left in 'extracting' state from an interrupted run
    if extractor.get_gemini_api_key():
        pending_rows = [r for r in db.list_records() if r.extraction_status == "extracting"]
        for rec in pending_rows:
            found = db.get_record_with_filename(rec.id)
            if not found:
                continue
            _, stored_filename = found
            image_path = db.get_uploads_dir() / stored_filename
            if image_path.exists():
                _track_background_task(
                    _run_background_extraction(
                        rec.id,
                        image_path,
                        rec.model_used or extractor.get_default_model(),
                        high_detail=False,
                    )
                )
    yield


app = FastAPI(
    title="MedCatalog AI — Healthcare Product Photo Extractor",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


uploads_dir = db.get_uploads_dir()
app.mount("/uploads", StaticFiles(directory=str(uploads_dir)), name="uploads")


def _safe_photo_id(raw: Optional[str], fallback_filename: str, seq: int) -> str:
    if raw and raw.strip():
        return raw.strip()
    stem = Path(fallback_filename).stem.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-")
    return cleaned or f"IMG-{seq:04d}"


@app.get("/api/health")
def health() -> dict[str, object]:
    key_set = bool(extractor.get_gemini_api_key())
    return {
        "status": "ok",
        "gemini_configured": key_set,
        "default_model": extractor.get_default_model(),
        "available_models": list(extractor.ALLOWED_MODELS),
    }


@app.post("/api/settings")
def update_settings(payload: ApiKeySettingsRequest) -> dict[str, object]:
    if not ENV_PATH.exists():
        ENV_PATH.write_text("", encoding="utf-8")

    if payload.api_key is not None:
        cleaned_key = payload.api_key.strip()
        if cleaned_key:
            os.environ["GEMINI_API_KEY"] = cleaned_key
            set_key(str(ENV_PATH), "GEMINI_API_KEY", cleaned_key)
        else:
            os.environ.pop("GEMINI_API_KEY", None)
            set_key(str(ENV_PATH), "GEMINI_API_KEY", "")

    if payload.default_model is not None:
        chosen_model = payload.default_model.strip() or extractor.DEFAULT_MODEL
        os.environ["GEMINI_MODEL"] = chosen_model
        set_key(str(ENV_PATH), "GEMINI_MODEL", chosen_model)

    return {
        "gemini_configured": bool(extractor.get_gemini_api_key()),
        "default_model": extractor.get_default_model(),
    }


@app.get("/api/records", response_model=list[ProductRecord])
def list_records(
    search: Optional[str] = Query(default=None),
    batch_name: Optional[str] = Query(default=None),
    staff_status: Optional[str] = Query(default=None),
    unconfident_only: bool = Query(default=False),
) -> list[ProductRecord]:
    return db.list_records(
        search=search,
        batch_name=batch_name,
        staff_status=staff_status,
        unconfident_only=unconfident_only,
    )


_background_tasks: set[asyncio.Task[None]] = set()
_active_record_ids: set[int] = set()
_EXTRACTION_SEMAPHORE = asyncio.Semaphore(3)


def _track_background_task(coro) -> None:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _run_background_extraction(
    record_id: int,
    image_path: Path,
    model: Optional[str],
    high_detail: bool = False,
) -> None:
    if record_id in _active_record_ids:
        return
    _active_record_ids.add(record_id)
    try:
        async with _EXTRACTION_SEMAPHORE:
            try:
                extracted, used_model = await asyncio.to_thread(
                    extractor.extract_product_from_image,
                    image_path,
                    model=model,
                    high_detail=high_detail,
                )
                db.apply_extraction_result(
                    record_id,
                    product_name=extracted.product_name,
                    packaging_type=extracted.packaging_type,
                    conversion_setup=extracted.conversion_setup,
                    product_manufacturer=extracted.product_manufacturer,
                    manufacturer_confident=extracted.manufacturer_confident,
                    manufacturer_confidence_note=extracted.manufacturer_confidence_note,
                    product_quantity=extracted.product_quantity,
                    extra_details=extracted.extra_details,
                    overall_confidence=extracted.overall_confidence,
                    extraction_status="extracted",
                    extraction_error=None,
                    model_used=used_model,
                )
            except Exception as exc:
                db.apply_extraction_result(
                    record_id,
                    product_name="",
                    packaging_type="",
                    conversion_setup="",
                    product_manufacturer="",
                    manufacturer_confident=False,
                    manufacturer_confidence_note="Extraction failed — verify manually or retry",
                    product_quantity="",
                    extra_details="",
                    overall_confidence="low",
                    extraction_status="failed",
                    extraction_error=str(exc),
                    model_used=(model or extractor.get_default_model()),
                )
    finally:
        _active_record_ids.discard(record_id)


@app.post("/api/records/upload", response_model=list[ProductRecord])
async def upload_and_extract(
    response: Response,
    files: list[UploadFile] = File(...),
    photo_ids_json: Optional[str] = Form(default=None),
    photo_id_prefix: str = Form(default=""),
    batch_name: str = Form(default=""),
    default_staff_name: str = Form(default=""),
    model: Optional[str] = Form(default=None),
    auto_extract: bool = Form(default=True),
    background: bool = Form(default=True),
) -> list[ProductRecord]:
    if not files:
        raise HTTPException(status_code=400, detail="No image files uploaded.")

    provided_ids: list[str] = []
    if photo_ids_json:
        try:
            parsed_ids = json.loads(photo_ids_json)
            if isinstance(parsed_ids, list):
                provided_ids = [str(x) for x in parsed_ids]
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="Invalid photo_ids_json format.") from exc

    start_seq = db.get_next_sequence_number()
    uploads_path = db.get_uploads_dir()
    staff_prefill = default_staff_name.strip().upper()
    chosen_model = (model or extractor.get_default_model()).strip()

    seen_hashes = db.get_existing_image_hashes()
    skipped_duplicates = 0
    created_records: list[ProductRecord] = []
    queued_jobs: list[tuple[int, Path]] = []

    for idx, upload in enumerate(files):
        orig_name = upload.filename or f"photo_{idx + 1}.jpg"
        raw_bytes = await upload.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail=f"Uploaded file '{orig_name}' is empty.")

        norm_bytes, ext, _ = extractor.normalize_uploaded_image(raw_bytes, Path(orig_name).suffix)
        image_hash = hashlib.sha256(norm_bytes).hexdigest()
        if image_hash in seen_hashes:
            skipped_duplicates += 1
            continue
        seen_hashes.add(image_hash)

        stored_filename = f"{uuid.uuid4().hex}{ext}"
        dest_path = uploads_path / stored_filename
        dest_path.write_bytes(norm_bytes)

        custom_id = provided_ids[idx] if idx < len(provided_ids) else None
        seq_num = start_seq + len(created_records)
        if not custom_id and photo_id_prefix.strip():
            custom_id = f"{photo_id_prefix.strip()}-{seq_num:04d}"
        photo_id = _safe_photo_id(custom_id, orig_name, seq_num)

        if not auto_extract:
            rec = db.create_record(
                photo_id=photo_id,
                original_filename=orig_name,
                stored_filename=stored_filename,
                batch_name=batch_name.strip(),
                staff_data=staff_prefill,
                extraction_status="manual",
                model_used="",
                image_hash=image_hash,
            )
            created_records.append(rec)
        else:
            rec = db.create_record(
                photo_id=photo_id,
                original_filename=orig_name,
                stored_filename=stored_filename,
                batch_name=batch_name.strip(),
                staff_data=staff_prefill,
                extraction_status="extracting",
                model_used=chosen_model,
                image_hash=image_hash,
            )
            created_records.append(rec)
            queued_jobs.append((rec.id, dest_path))

    if auto_extract and queued_jobs:
        if background:
            for rec_id, dest_path in queued_jobs:
                _track_background_task(
                    _run_background_extraction(rec_id, dest_path, chosen_model, high_detail=False)
                )
        else:
            await asyncio.gather(
                *(
                    _run_background_extraction(rec_id, dest_path, chosen_model, high_detail=False)
                    for rec_id, dest_path in queued_jobs
                )
            )
            refreshed = [db.get_record_with_filename(r.id) for r in created_records]
            response.headers["X-Duplicates-Skipped"] = str(skipped_duplicates)
            return [pair[0] for pair in refreshed if pair is not None]

    response.headers["X-Duplicates-Skipped"] = str(skipped_duplicates)
    return created_records


@app.post("/api/records/deduplicate")
def deduplicate_existing_records() -> dict[str, int]:
    removed_files = db.deduplicate_records()
    uploads_dir_path = db.get_uploads_dir()
    for name in removed_files:
        image_path = uploads_dir_path / name
        if image_path.exists():
            image_path.unlink(missing_ok=True)
    return {"removed": len(removed_files)}


@app.post("/api/records/retry-failed")
async def retry_failed_records(model: Optional[str] = Query(default=None)) -> dict[str, int]:
    targets = [
        r
        for r in db.list_records()
        if r.extraction_status == "failed"
        or (r.extraction_status == "extracting" and r.id not in _active_record_ids)
    ]
    chosen_model = (model or extractor.get_default_model()).strip()
    started = 0
    for rec in targets:
        found = db.get_record_with_filename(rec.id)
        if not found:
            continue
        _, stored_filename = found
        image_path = db.get_uploads_dir() / stored_filename
        if not image_path.exists():
            continue
        db.apply_extraction_result(
            rec.id,
            product_name=rec.product_name,
            packaging_type=rec.packaging_type,
            conversion_setup=rec.conversion_setup,
            product_manufacturer=rec.product_manufacturer,
            manufacturer_confident=rec.manufacturer_confident,
            manufacturer_confidence_note=rec.manufacturer_confidence_note,
            product_quantity=rec.product_quantity,
            extra_details=rec.extra_details,
            overall_confidence=rec.overall_confidence,
            extraction_status="extracting",
            extraction_error=None,
            model_used=chosen_model,
        )
        _track_background_task(
            _run_background_extraction(rec.id, image_path, chosen_model, high_detail=False)
        )
        started += 1
    return {"started": started}


async def _run_manufacturer_verification(
    record: ProductRecord,
    model: Optional[str],
) -> None:
    async with _EXTRACTION_SEMAPHORE:
        try:
            verified_mfg, confident, note = await asyncio.to_thread(
                extractor.verify_manufacturer_with_search,
                product_name=record.product_name,
                printed_manufacturer=record.product_manufacturer,
                printed_confident=False,
                printed_note=record.manufacturer_confidence_note,
                extra_details=record.extra_details,
                model=model,
            )
            db.apply_extraction_result(
                record.id,
                product_name=record.product_name,
                packaging_type=record.packaging_type,
                conversion_setup=record.conversion_setup,
                product_manufacturer=verified_mfg,
                manufacturer_confident=confident,
                manufacturer_confidence_note=note,
                product_quantity=record.product_quantity,
                extra_details=record.extra_details,
                overall_confidence=record.overall_confidence,
                extraction_status="extracted",
                extraction_error=None,
                model_used=(model or record.model_used or extractor.get_default_model()),
            )
        except Exception as exc:
            db.apply_extraction_result(
                record.id,
                product_name=record.product_name,
                packaging_type=record.packaging_type,
                conversion_setup=record.conversion_setup,
                product_manufacturer="UNKNOWN",
                manufacturer_confident=False,
                manufacturer_confidence_note=f"Verification failed: {exc}",
                product_quantity=record.product_quantity,
                extra_details=record.extra_details,
                overall_confidence=record.overall_confidence,
                extraction_status="extracted",
                extraction_error=None,
                model_used=(model or record.model_used or extractor.get_default_model()),
            )


@app.post("/api/records/verify-manufacturers")
async def verify_all_manufacturers(
    model: Optional[str] = Query(default=None),
    only_unverified: bool = Query(default=False),
) -> dict[str, int]:
    chosen_model = (model or extractor.get_default_model()).strip()
    targets = [
        r
        for r in db.list_records()
        if r.product_name.strip()
        and (not only_unverified or not r.manufacturer_confident or r.product_manufacturer in ("", "UNKNOWN"))
    ]
    for rec in targets:
        db.apply_extraction_result(
            rec.id,
            product_name=rec.product_name,
            packaging_type=rec.packaging_type,
            conversion_setup=rec.conversion_setup,
            product_manufacturer=rec.product_manufacturer,
            manufacturer_confident=rec.manufacturer_confident,
            manufacturer_confidence_note="Verifying manufacturer via web search...",
            product_quantity=rec.product_quantity,
            extra_details=rec.extra_details,
            overall_confidence=rec.overall_confidence,
            extraction_status="extracting",
            extraction_error=None,
            model_used=chosen_model,
        )
        _track_background_task(_run_manufacturer_verification(rec, chosen_model))
    return {"started": len(targets)}


@app.post("/api/records/bulk-staff")
def bulk_update_staff(payload: BulkStaffUpdateRequest) -> dict[str, int]:
    updated = db.bulk_update_staff_data(payload.staff_data.upper(), only_empty=payload.only_empty)
    return {"updated": updated}


@app.post("/api/records/{record_id}/reextract", response_model=ProductRecord)
async def reextract_record(
    record_id: int,
    model: Optional[str] = Query(default=None),
) -> ProductRecord:
    found = db.get_record_with_filename(record_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    _, stored_filename = found
    image_path = db.get_uploads_dir() / stored_filename
    if not image_path.exists():
        raise HTTPException(status_code=404, detail="Uploaded photo file is missing on disk.")

    try:
        extracted, used_model = await asyncio.to_thread(
            extractor.extract_product_from_image,
            image_path,
            model=model,
            high_detail=True,
        )
        updated = db.apply_extraction_result(
            record_id,
            product_name=extracted.product_name,
            packaging_type=extracted.packaging_type,
            conversion_setup=extracted.conversion_setup,
            product_manufacturer=extracted.product_manufacturer,
            manufacturer_confident=extracted.manufacturer_confident,
            manufacturer_confidence_note=extracted.manufacturer_confidence_note,
            product_quantity=extracted.product_quantity,
            extra_details=extracted.extra_details,
            overall_confidence=extracted.overall_confidence,
            extraction_status="extracted",
            extraction_error=None,
            model_used=used_model,
        )
    except Exception as exc:
        updated = db.apply_extraction_result(
            record_id,
            product_name="",
            packaging_type="",
            conversion_setup="",
            product_manufacturer="",
            manufacturer_confident=False,
            manufacturer_confidence_note="Extraction failed — verify manually or retry",
            product_quantity="",
            extra_details="",
            overall_confidence="low",
            extraction_status="failed",
            extraction_error=str(exc),
            model_used=(model or extractor.get_default_model()),
        )

    assert updated is not None
    return updated


@app.patch("/api/records/{record_id}", response_model=ProductRecord)
def patch_record(record_id: int, patch: ProductRecordUpdate) -> ProductRecord:
    updated = db.update_record(record_id, patch)
    if updated is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    return updated


@app.delete("/api/records/{record_id}")
def delete_record(record_id: int) -> dict[str, bool]:
    stored_filename = db.delete_record(record_id)
    if stored_filename is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    image_path = db.get_uploads_dir() / stored_filename
    if image_path.exists():
        image_path.unlink(missing_ok=True)
    return {"deleted": True}


@app.delete("/api/records")
def clear_all_records(
    batch_name: Optional[str] = Query(default=None),
    staff_status: Optional[str] = Query(default=None),
) -> dict[str, int]:
    filenames = db.clear_records(batch_name=batch_name, staff_status=staff_status)
    uploads_dir_path = db.get_uploads_dir()
    for name in filenames:
        image_path = uploads_dir_path / name
        if image_path.exists():
            image_path.unlink(missing_ok=True)
    return {"deleted": len(filenames)}


@app.get("/api/export/csv")
def export_csv(
    search: Optional[str] = Query(default=None),
    batch_name: Optional[str] = Query(default=None),
    staff_status: Optional[str] = Query(default=None),
    unconfident_only: bool = Query(default=False),
) -> Response:
    records = db.list_records(
        search=search,
        batch_name=batch_name,
        staff_status=staff_status,
        unconfident_only=unconfident_only,
        ascending=True,
    )
    payload = exporter.build_csv_bytes(records)
    return Response(
        content=payload,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="Product_Master.csv"'},
    )


@app.get("/api/export/xlsx")
def export_xlsx(
    search: Optional[str] = Query(default=None),
    batch_name: Optional[str] = Query(default=None),
    staff_status: Optional[str] = Query(default=None),
    unconfident_only: bool = Query(default=False),
    sheet_name: str = Query(default="Accra Team"),
) -> Response:
    records = db.list_records(
        search=search,
        batch_name=batch_name,
        staff_status=staff_status,
        unconfident_only=unconfident_only,
        ascending=True,
    )
    chosen_sheet = batch_name or sheet_name
    payload = exporter.build_xlsx_bytes(records, sheet_title=chosen_sheet)
    return Response(
        content=payload,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="Product_Master.xlsx"'},
    )


_excel_audit_jobs: dict[str, ExcelAuditJob] = {}
_excel_audit_files: dict[str, Path] = {}


def _get_audits_dir() -> Path:
    d = db.get_data_dir() / "audits"
    d.mkdir(parents=True, exist_ok=True)
    return d


async def _run_excel_audit_job(
    job_id: str,
    raw_bytes: bytes,
    sheet_name: str,
    header_row: int,
    col_map: dict[str, int],
    parsed_rows: list[dict[str, object]],
    model: Optional[str],
) -> None:
    job = _excel_audit_jobs[job_id]
    results_by_index: list[Optional[ExcelAuditRowResult]] = [None] * len(parsed_rows)
    sem = asyncio.Semaphore(3)

    async def process_row(idx: int, row_data: dict[str, object]) -> None:
        async with sem:
            res = await asyncio.to_thread(
                excel_auditor.audit_excel_row,
                row_data,
                model=model,
            )
            results_by_index[idx] = res
            job.processed_rows += 1
            if res.audit_status == "changed":
                job.changed_count += 1
            elif res.audit_status == "confirmed":
                job.confirmed_count += 1
            else:
                job.unsure_count += 1
            job.rows = [r for r in results_by_index if r is not None]

    try:
        await asyncio.gather(*(process_row(i, r) for i, r in enumerate(parsed_rows)))
        final_rows = [r for r in results_by_index if r is not None]
        corrected_bytes = await asyncio.to_thread(
            excel_auditor.build_corrected_excel,
            raw_bytes,
            sheet_name,
            header_row,
            col_map,
            final_rows,
        )
        out_path = _get_audits_dir() / f"{job_id}_corrected.xlsx"
        out_path.write_bytes(corrected_bytes)
        _excel_audit_files[job_id] = out_path
        job.rows = final_rows
        job.status = "completed"
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)


@app.post("/api/excel-audit", response_model=ExcelAuditJob)
async def start_excel_audit(
    file: UploadFile = File(...),
    model: Optional[str] = Form(default=None),
    background: bool = Form(default=True),
) -> ExcelAuditJob:
    orig_name = file.filename or "Product_Master.xlsx"
    if not orig_name.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(
            status_code=400,
            detail="Please upload a valid .xlsx Excel file.",
        )

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded Excel file is empty.")

    try:
        sheet_name, header_row, col_map, parsed_rows = excel_auditor.detect_sheet_and_columns(
            raw_bytes
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job_id = uuid.uuid4().hex
    job = ExcelAuditJob(
        job_id=job_id,
        filename=orig_name,
        sheet_name=sheet_name,
        status="running",
        total_rows=len(parsed_rows),
    )
    _excel_audit_jobs[job_id] = job
    chosen_model = (model or extractor.get_default_model()).strip()

    if background:
        _track_background_task(
            _run_excel_audit_job(
                job_id, raw_bytes, sheet_name, header_row, col_map, parsed_rows, chosen_model
            )
        )
    else:
        await _run_excel_audit_job(
            job_id, raw_bytes, sheet_name, header_row, col_map, parsed_rows, chosen_model
        )

    return job


@app.get("/api/excel-audit/{job_id}", response_model=ExcelAuditJob)
def get_excel_audit_status(job_id: str) -> ExcelAuditJob:
    job = _excel_audit_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Excel audit job not found.")
    return job


@app.get("/api/excel-audit/{job_id}/download")
def download_corrected_excel(job_id: str) -> Response:
    job = _excel_audit_jobs.get(job_id)
    out_path = _excel_audit_files.get(job_id)
    if job is None or out_path is None or not out_path.exists():
        raise HTTPException(status_code=404, detail="Corrected Excel file is not ready yet.")
    stem = Path(job.filename).stem
    download_name = f"{stem}_corrected.xlsx"
    return Response(
        content=out_path.read_bytes(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{download_name}"'},
    )


if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str) -> FileResponse:
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
