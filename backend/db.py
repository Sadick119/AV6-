from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from backend.models import ProductRecord, ProductRecordUpdate


def get_data_dir() -> Path:
    base = Path(os.environ.get("APP_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_uploads_dir() -> Path:
    uploads = get_data_dir() / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    return uploads


def get_db_path() -> Path:
    return get_data_dir() / "inventory.db"


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(get_db_path(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS product_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                photo_id TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                stored_filename TEXT NOT NULL,
                batch_name TEXT NOT NULL DEFAULT '',
                product_name TEXT NOT NULL DEFAULT '',
                packaging_type TEXT NOT NULL DEFAULT '',
                purchase_unit TEXT NOT NULL DEFAULT '',
                conversion_setup TEXT NOT NULL DEFAULT '',
                product_manufacturer TEXT NOT NULL DEFAULT '',
                manufacturer_confident INTEGER NOT NULL DEFAULT 0,
                manufacturer_confidence_note TEXT NOT NULL DEFAULT '',
                product_quantity TEXT NOT NULL DEFAULT '',
                staff_data TEXT NOT NULL DEFAULT '',
                staff_status TEXT NOT NULL DEFAULT 'pending',
                extra_details TEXT NOT NULL DEFAULT '',
                overall_confidence TEXT NOT NULL DEFAULT 'low',
                extraction_status TEXT NOT NULL DEFAULT 'extracted',
                extraction_error TEXT,
                model_used TEXT NOT NULL DEFAULT '',
                image_hash TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(product_records)").fetchall()
        }
        if "image_hash" not in cols:
            conn.execute(
                "ALTER TABLE product_records ADD COLUMN image_hash TEXT NOT NULL DEFAULT ''"
            )

        # Backfill hashes for any existing rows whose uploaded file is on disk
        missing = conn.execute(
            "SELECT id, stored_filename FROM product_records WHERE image_hash = ''"
        ).fetchall()
        uploads_dir = get_uploads_dir()
        for row in missing:
            file_path = uploads_dir / str(row["stored_filename"])
            if file_path.is_file():
                digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
                conn.execute(
                    "UPDATE product_records SET image_hash = ? WHERE id = ?",
                    (digest, row["id"]),
                )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_record(row: sqlite3.Row) -> ProductRecord:
    return ProductRecord(
        id=row["id"],
        photo_id=row["photo_id"],
        original_filename=row["original_filename"],
        image_url=f"/uploads/{row['stored_filename']}",
        batch_name=row["batch_name"],
        product_name=row["product_name"],
        packaging_type=row["packaging_type"],
        purchase_unit=row["purchase_unit"],
        conversion_setup=row["conversion_setup"],
        product_manufacturer=row["product_manufacturer"],
        manufacturer_confident=bool(row["manufacturer_confident"]),
        manufacturer_confidence_note=row["manufacturer_confidence_note"],
        product_quantity=row["product_quantity"],
        staff_data=row["staff_data"],
        staff_status=row["staff_status"],
        extra_details=row["extra_details"],
        overall_confidence=row["overall_confidence"],
        extraction_status=row["extraction_status"],
        extraction_error=row["extraction_error"],
        model_used=row["model_used"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def get_next_sequence_number() -> int:
    with get_conn() as conn:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM product_records").fetchone()
        return int(row["max_id"]) + 1


def create_record(
    *,
    photo_id: str,
    original_filename: str,
    stored_filename: str,
    batch_name: str = "",
    product_name: str = "",
    packaging_type: str = "",
    purchase_unit: Optional[str] = None,
    conversion_setup: str = "",
    product_manufacturer: str = "",
    manufacturer_confident: bool = False,
    manufacturer_confidence_note: str = "",
    product_quantity: str = "",
    staff_data: str = "",
    staff_status: str = "pending",
    extra_details: str = "",
    overall_confidence: str = "low",
    extraction_status: str = "extracted",
    extraction_error: Optional[str] = None,
    model_used: str = "",
    image_hash: str = "",
) -> ProductRecord:
    now = _now_iso()
    resolved_purchase_unit = purchase_unit if purchase_unit is not None else packaging_type
    with get_conn() as conn:
        cursor = conn.execute(
            """
            INSERT INTO product_records (
                photo_id, original_filename, stored_filename, batch_name,
                product_name, packaging_type, purchase_unit, conversion_setup,
                product_manufacturer, manufacturer_confident, manufacturer_confidence_note,
                product_quantity, staff_data, staff_status, extra_details,
                overall_confidence, extraction_status, extraction_error, model_used,
                image_hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                photo_id,
                original_filename,
                stored_filename,
                batch_name,
                product_name,
                packaging_type,
                resolved_purchase_unit,
                conversion_setup,
                product_manufacturer,
                1 if manufacturer_confident else 0,
                manufacturer_confidence_note,
                product_quantity,
                staff_data,
                staff_status,
                extra_details,
                overall_confidence,
                extraction_status,
                extraction_error,
                model_used,
                image_hash,
                now,
                now,
            ),
        )
        new_id = cursor.lastrowid
        row = conn.execute("SELECT * FROM product_records WHERE id = ?", (new_id,)).fetchone()
        assert row is not None
        return _row_to_record(row)


def list_records(
    *,
    search: Optional[str] = None,
    batch_name: Optional[str] = None,
    staff_status: Optional[str] = None,
    unconfident_only: bool = False,
    ascending: bool = False,
) -> list[ProductRecord]:
    clauses: list[str] = []
    params: list[object] = []

    if search:
        like = f"%{search.strip()}%"
        clauses.append(
            "(photo_id LIKE ? OR product_name LIKE ? OR product_manufacturer LIKE ? "
            "OR packaging_type LIKE ? OR conversion_setup LIKE ? OR staff_data LIKE ?)"
        )
        params.extend([like, like, like, like, like, like])
    if batch_name:
        clauses.append("batch_name = ?")
        params.append(batch_name)
    if staff_status:
        clauses.append("staff_status = ?")
        params.append(staff_status)
    if unconfident_only:
        clauses.append("manufacturer_confident = 0")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_dir = "ASC" if ascending else "DESC"
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM product_records {where_sql} ORDER BY id {order_dir}",
            params,
        ).fetchall()
        return [_row_to_record(r) for r in rows]


def bulk_update_staff_data(staff_data: str, *, only_empty: bool = True) -> int:
    now = _now_iso()
    cleaned = staff_data.strip()
    with get_conn() as conn:
        if only_empty:
            cur = conn.execute(
                "UPDATE product_records SET staff_data = ?, updated_at = ? WHERE TRIM(staff_data) = ''",
                (cleaned, now),
            )
        else:
            cur = conn.execute(
                "UPDATE product_records SET staff_data = ?, updated_at = ?",
                (cleaned, now),
            )
        return cur.rowcount


def get_record_with_filename(record_id: int) -> Optional[tuple[ProductRecord, str]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM product_records WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            return None
        return _row_to_record(row), str(row["stored_filename"])


def update_record(record_id: int, patch: ProductRecordUpdate) -> Optional[ProductRecord]:
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM product_records WHERE id = ?", (record_id,)).fetchone()
        if existing is None:
            return None

        data = patch.model_dump(exclude_unset=True, exclude={"sync_purchase_unit"})
        if "manufacturer_confident" in data and data["manufacturer_confident"] is not None:
            data["manufacturer_confident"] = 1 if data["manufacturer_confident"] else 0

        if patch.sync_purchase_unit and "packaging_type" in data and "purchase_unit" not in data:
            data["purchase_unit"] = data["packaging_type"]

        if not data:
            return _row_to_record(existing)

        data["updated_at"] = _now_iso()
        assignments = ", ".join(f"{col} = ?" for col in data.keys())
        values = [*data.values(), record_id]
        conn.execute(f"UPDATE product_records SET {assignments} WHERE id = ?", values)
        updated = conn.execute("SELECT * FROM product_records WHERE id = ?", (record_id,)).fetchone()
        assert updated is not None
        return _row_to_record(updated)


def apply_extraction_result(
    record_id: int,
    *,
    product_name: str,
    packaging_type: str,
    conversion_setup: str,
    product_manufacturer: str,
    manufacturer_confident: bool,
    manufacturer_confidence_note: str,
    product_quantity: str,
    extra_details: str,
    overall_confidence: str,
    extraction_status: str,
    extraction_error: Optional[str],
    model_used: str,
) -> Optional[ProductRecord]:
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE product_records
            SET product_name = ?,
                packaging_type = ?,
                purchase_unit = ?,
                conversion_setup = ?,
                product_manufacturer = ?,
                manufacturer_confident = ?,
                manufacturer_confidence_note = ?,
                product_quantity = ?,
                extra_details = ?,
                overall_confidence = ?,
                extraction_status = ?,
                extraction_error = ?,
                model_used = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                product_name,
                packaging_type,
                packaging_type,
                conversion_setup,
                product_manufacturer,
                1 if manufacturer_confident else 0,
                manufacturer_confidence_note,
                product_quantity,
                extra_details,
                overall_confidence,
                extraction_status,
                extraction_error,
                model_used,
                now,
                record_id,
            ),
        )
        row = conn.execute("SELECT * FROM product_records WHERE id = ?", (record_id,)).fetchone()
        return _row_to_record(row) if row is not None else None


def delete_record(record_id: int) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute("SELECT stored_filename FROM product_records WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            return None
        stored_filename = str(row["stored_filename"])
        conn.execute("DELETE FROM product_records WHERE id = ?", (record_id,))
        return stored_filename


def clear_records(
    *,
    batch_name: Optional[str] = None,
    staff_status: Optional[str] = None,
) -> list[str]:
    clauses: list[str] = []
    params: list[object] = []
    if batch_name:
        clauses.append("batch_name = ?")
        params.append(batch_name)
    if staff_status:
        clauses.append("staff_status = ?")
        params.append(staff_status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT stored_filename FROM product_records {where_sql}",
            params,
        ).fetchall()
        filenames = [str(r["stored_filename"]) for r in rows]
        conn.execute(f"DELETE FROM product_records {where_sql}", params)
        return filenames


def get_existing_image_hashes() -> set[str]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT image_hash FROM product_records WHERE image_hash != ''"
        ).fetchall()
        return {str(r["image_hash"]) for r in rows}


def deduplicate_records() -> list[str]:
    """Keep one record per duplicate image_hash (or identical photo_id when unhashed) and return removed filenames."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, photo_id, stored_filename, staff_status, extraction_status, image_hash "
            "FROM product_records ORDER BY id ASC"
        ).fetchall()

        def score(r: sqlite3.Row) -> tuple[int, int, int]:
            staff_rank = 2 if r["staff_status"] == "verified" else 1 if r["staff_status"] == "pending" else 0
            ext_rank = 2 if r["extraction_status"] == "extracted" else 1 if r["extraction_status"] == "manual" else 0
            return (staff_rank, ext_rank, -int(r["id"]))

        groups: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            key = f"hash:{row['image_hash']}" if row["image_hash"] else f"pid:{row['photo_id']}"
            groups.setdefault(key, []).append(row)

        remove_ids: list[int] = []
        remove_files: list[str] = []
        for items in groups.values():
            if len(items) <= 1:
                continue
            keeper = max(items, key=score)
            for item in items:
                if item["id"] != keeper["id"]:
                    remove_ids.append(int(item["id"]))
                    remove_files.append(str(item["stored_filename"]))

        if remove_ids:
            placeholders = ",".join("?" for _ in remove_ids)
            conn.execute(f"DELETE FROM product_records WHERE id IN ({placeholders})", remove_ids)
        return remove_files
