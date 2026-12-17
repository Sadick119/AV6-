from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

from backend import extractor
from backend.main import app
from backend.models import ProductExtractionAI


def _make_test_image_bytes(color: tuple[int, int, int] = (20, 120, 180)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (120, 90), color=color)
    img.save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as test_client:
        yield test_client


def test_health_endpoint(client: TestClient) -> None:
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert "gemini-3.8-flash" in body["available_models"]


def test_normalization_matches_excel_rules() -> None:
    bottle_raw = ProductExtractionAI(
        product_name="Vaseline Intensive Care 400ml (Aloe Soothe)",
        packaging_type="Bottle",
        conversion_setup="mL",
        product_manufacturer="Vaseline",
        manufacturer_confident=True,
        manufacturer_confidence_note="Clearly printed",
        product_quantity="400 ml",
        extra_details="",
        overall_confidence="high",
    )
    norm = extractor.normalize_extraction_result(bottle_raw)
    assert norm.product_name == "VASELINE INTENSIVE CARE 400ML (ALOE SOOTHE)"
    assert norm.packaging_type == "BOTTLE"
    assert norm.conversion_setup == "BOTTLE"
    assert norm.product_manufacturer == "VASELINE"
    assert norm.product_quantity == "1"

    box_raw = ProductExtractionAI(
        product_name="Cyclophosphamide Tablets IP 50 mg (Phosmira)",
        packaging_type="Boxes",
        conversion_setup="Tablets",
        product_manufacturer="Phosmira",
        manufacturer_confident=True,
        manufacturer_confidence_note="Clearly printed",
        product_quantity="10 x 10",
        extra_details="",
        overall_confidence="high",
    )
    box_norm = extractor.normalize_extraction_result(box_raw)
    assert box_norm.packaging_type == "BOX"
    assert box_norm.conversion_setup == "TABLET"
    assert box_norm.product_quantity == "100"


def test_upload_edit_filter_export_and_delete(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    responses = [
        ProductExtractionAI(
            product_name="AMOXICILLIN 500MG (AMOXIL)",
            packaging_type="BOX",
            conversion_setup="CAPSULE",
            product_manufacturer="PFIZER",
            manufacturer_confident=True,
            manufacturer_confidence_note="Clearly printed on front box",
            product_quantity="100",
            extra_details="Rx Only",
            overall_confidence="high",
        ),
        ProductExtractionAI(
            product_name="HYDROCORTISONE CREAM 1%",
            packaging_type="TUBE",
            conversion_setup="TUBE",
            product_manufacturer="UNKNOWN",
            manufacturer_confident=False,
            manufacturer_confidence_note="Manufacturer text blurred on back fold",
            product_quantity="1",
            extra_details="Topical",
            overall_confidence="medium",
        ),
    ]
    idx = {"count": 0}

    def fake_extract(
        image_path: Path, *, model=None, api_key=None, client=None, high_detail=False
    ):
        result = responses[idx["count"]]
        idx["count"] += 1
        return result, model or "gemini-3.5-flash-lite"

    monkeypatch.setattr(extractor, "extract_product_from_image", fake_extract)

    upload_res = client.post(
        "/api/records/upload",
        files=[
            ("files", ("IMG_20261202_133951_959.jpg", _make_test_image_bytes(), "image/jpeg")),
            ("files", ("IMG_20261202_135732_276.jpg", _make_test_image_bytes((200, 60, 60)), "image/jpeg")),
        ],
        data={
            "batch_name": "Accra Team",
            "default_staff_name": "eric sadick",
            "auto_extract": "true",
            "background": "false",
        },
    )
    assert upload_res.status_code == 200
    created = upload_res.json()
    assert len(created) == 2

    first, second = created
    assert first["photo_id"] == "IMG_20261202_133951_959"
    assert first["packaging_type"] == "BOX"
    assert first["purchase_unit"] == "BOX"
    assert first["conversion_setup"] == "CAPSULE"
    assert first["staff_data"] == "ERIC SADICK"
    assert first["manufacturer_confident"] is True

    assert second["photo_id"] == "IMG_20261202_135732_276"
    assert second["manufacturer_confident"] is False

    # Edit packaging_type and verify purchase_unit stays synced
    patch_res = client.patch(
        f"/api/records/{second['id']}",
        json={
            "packaging_type": "CONTAINER",
            "product_manufacturer": "PERRIGO",
            "manufacturer_confident": True,
            "staff_status": "verified",
        },
    )
    assert patch_res.status_code == 200
    patched = patch_res.json()
    assert patched["packaging_type"] == "CONTAINER"
    assert patched["purchase_unit"] == "CONTAINER"
    assert patched["staff_status"] == "verified"

    # Bulk update empty staff rows
    bulk_res = client.post(
        "/api/records/bulk-staff",
        json={"staff_data": "ERIC SADICK", "only_empty": False},
    )
    assert bulk_res.status_code == 200
    assert bulk_res.json()["updated"] == 2

    # Export CSV
    csv_res = client.get("/api/export/csv")
    assert csv_res.status_code == 200
    csv_text = csv_res.content.decode("utf-8-sig")
    assert "Sr No,Product Name,Reference Photo (click to open),Packing Type,Purchase Unit,Conversion setup,Product Manufacturer,Packing Each Qty,Data Fill by Staff" in csv_text
    assert "AMOXICILLIN 500MG (AMOXIL)" in csv_text
    assert "ERIC SADICK" in csv_text

    # Export XLSX matching Product Master layout
    xlsx_res = client.get("/api/export/xlsx", params={"batch_name": "Accra Team"})
    assert xlsx_res.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_res.content))
    assert wb.sheetnames == ["Accra Team", "Confidence & Audit"]
    ws = wb["Accra Team"]
    assert ws["B1"].value == "CAP"
    assert ws["C2"].value == "Team will Enter"
    assert ws["H2"].value == "Pharmacy Team"
    assert ws["I2"].value == "Team will work on this"
    headers = [ws.cell(row=3, column=i).value for i in range(1, 10)]
    assert headers == [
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
    assert ws["A4"].value == 1
    assert ws["B4"].value == "AMOXICILLIN 500MG (AMOXIL)"
    assert ws["C4"].value == "IMG_20261202_133951_959"
    assert ws["H4"].value == 100
    assert ws["I4"].value == "ERIC SADICK"
    assert ws["N3"].value == "Packing Type"
    assert ws["O3"].value == "Purchase Unit"

    # Delete single record
    del_res = client.delete(f"/api/records/{first['id']}")
    assert del_res.status_code == 200
    assert del_res.json() == {"deleted": True}
    assert len(client.get("/api/records").json()) == 1

    # Clear remaining past items
    clear_res = client.delete("/api/records")
    assert clear_res.status_code == 200
    assert clear_res.json() == {"deleted": 1}
    assert client.get("/api/records").json() == []


def test_duplicate_images_keep_only_one(client: TestClient) -> None:
    same_img = _make_test_image_bytes((40, 90, 140))
    other_img = _make_test_image_bytes((180, 70, 50))

    # Upload 2 identical images + 1 unique image in same batch -> keeps 2, skips 1
    res = client.post(
        "/api/records/upload",
        files=[
            ("files", ("IMG_001.jpg", same_img, "image/jpeg")),
            ("files", ("IMG_001_copy.jpg", same_img, "image/jpeg")),
            ("files", ("IMG_002.jpg", other_img, "image/jpeg")),
        ],
        data={"auto_extract": "false"},
    )
    assert res.status_code == 200
    assert res.headers.get("X-Duplicates-Skipped") == "1"
    assert len(res.json()) == 2

    # Uploading the same image again later also skips it
    res2 = client.post(
        "/api/records/upload",
        files=[("files", ("IMG_001_again.jpg", same_img, "image/jpeg"))],
        data={"auto_extract": "false"},
    )
    assert res2.status_code == 200
    assert res2.headers.get("X-Duplicates-Skipped") == "1"
    assert res2.json() == []
    assert len(client.get("/api/records").json()) == 2


def test_extractor_interactions_payload(tmp_path: Path) -> None:
    img_path = tmp_path / "sample.jpg"
    img_path.write_bytes(_make_test_image_bytes())

    captured: dict = {}

    class FakeInteraction:
        output_text = ProductExtractionAI(
            product_name="Paracetamol 500mg",
            packaging_type="Box",
            conversion_setup="Tablets",
            product_manufacturer="GSK",
            manufacturer_confident=True,
            manufacturer_confidence_note="Clearly printed GSK logo and name",
            product_quantity="24",
            extra_details="Blister pack",
            overall_confidence="high",
        ).model_dump_json()

    class FakeInteractions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return FakeInteraction()

    class FakeClient:
        interactions = FakeInteractions()

    result, used_model = extractor.extract_product_from_image(
        img_path, model="gemini-3.5-flash-lite", client=FakeClient(), verify_search=False
    )
    assert used_model == "gemini-3.5-flash-lite"
    assert result.product_name == "PARACETAMOL 500MG"
    assert result.packaging_type == "BOX"
    assert result.conversion_setup == "TABLET"
    assert result.product_manufacturer == "GSK"
    assert result.manufacturer_confident is True
    assert captured["model"] == "gemini-3.5-flash-lite"
    assert captured["generation_config"]["thinking_level"] == "minimal"
    assert captured["input"][1]["type"] == "image"
    assert captured["input"][1]["resolution"] == "medium"


def test_manufacturer_search_verification_never_guesses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor._MFG_VERIFY_CACHE.clear()
    monkeypatch.setattr(
        extractor,
        "search_web_snippets",
        lambda q, max_results=5: [
            "Lexta Ghana Limited, manufacturers of Yazz sanitary pads..."
        ],
    )

    class FakeResp:
        def __init__(self, text: str) -> None:
            self.output_text = text

    class FakeClientVerified:
        class interactions:
            @staticmethod
            def create(**kwargs):
                return FakeResp(
                    '{"verified": true, "manufacturer": "LEXTA GHANA LIMITED", "note": "Confirmed Lexta Ghana Limited"}'
                )

    mfg, conf, note = extractor.verify_manufacturer_with_search(
        product_name="YAZZ HEAVY FLOW SANITARY PAD 12S",
        printed_manufacturer="UNKNOWN",
        printed_confident=False,
        printed_note="",
        client=FakeClientVerified(),
    )
    assert mfg == "LEXTA GHANA LIMITED"
    assert conf is True
    assert "Lexta Ghana Limited" in note

    # When search cannot verify and label didn't print manufacturer, must return UNKNOWN
    extractor._MFG_VERIFY_CACHE.clear()

    class FakeClientUnverified:
        class interactions:
            @staticmethod
            def create(**kwargs):
                return FakeResp(
                    '{"verified": false, "manufacturer": "UNKNOWN", "note": "No clear manufacturer in search results"}'
                )

    mfg2, conf2, note2 = extractor.verify_manufacturer_with_search(
        product_name="OBSCURE BRAND CREAM 50G",
        printed_manufacturer="UNKNOWN",
        printed_confident=False,
        printed_note="",
        client=FakeClientUnverified(),
    )
    assert mfg2 == "UNKNOWN"
    assert conf2 is False
    assert "No clear manufacturer" in note2


def test_model_fallback_on_rate_limit(tmp_path: Path) -> None:
    extractor._RATE_LIMITED_UNTIL.clear()
    img_path = tmp_path / "sample_fallback.jpg"
    img_path.write_bytes(_make_test_image_bytes())
    called_models: list[str] = []

    class FakeResp:
        output_text = ProductExtractionAI(
            product_name="AMOXICILLIN 500MG",
            packaging_type="BOX",
            conversion_setup="CAPSULE",
            product_manufacturer="PFIZER",
            manufacturer_confident=True,
            manufacturer_confidence_note="Clearly printed on front",
            product_quantity="100",
            extra_details="",
            overall_confidence="high",
        ).model_dump_json()

    class FakeInteractions:
        @staticmethod
        def create(**kwargs):
            called_models.append(kwargs["model"])
            if kwargs["model"] == "gemini-3.5-flash-lite":
                raise RuntimeError("429 RESOURCE_EXHAUSTED: Rate limit exceeded")
            return FakeResp()

    class FakeClient:
        interactions = FakeInteractions()

    res, used_model = extractor.extract_product_from_image(
        img_path,
        model="gemini-3.5-flash-lite",
        client=FakeClient(),
        verify_search=False,
    )
    assert called_models == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert used_model == "gemini-3.1-flash-lite"
    assert res.product_name == "AMOXICILLIN 500MG"
    extractor._RATE_LIMITED_UNTIL.clear()


def test_lifespan_resumes_stuck_extracting_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    from backend import db

    db.init_db()
    uploads = db.get_uploads_dir()
    img_file = uploads / "stuck.jpg"
    img_file.write_bytes(_make_test_image_bytes())
    rec = db.create_record(
        photo_id="STUCK-001",
        original_filename="stuck.jpg",
        stored_filename="stuck.jpg",
        extraction_status="extracting",
        model_used="gemini-3.5-flash-lite",
    )

    def fake_extract(
        image_path: Path, *, model=None, api_key=None, client=None, high_detail=False
    ):
        return (
            ProductExtractionAI(
                product_name="RESUMED ITEM 500MG",
                packaging_type="BOX",
                conversion_setup="TABLET",
                product_manufacturer="PFIZER",
                manufacturer_confident=True,
                manufacturer_confidence_note="Verified",
                product_quantity="10",
                extra_details="",
                overall_confidence="high",
            ),
            "gemini-3.5-flash-lite",
        )

    monkeypatch.setattr(extractor, "extract_product_from_image", fake_extract)
    with TestClient(app) as test_client:
        import time

        for _ in range(20):
            rows = test_client.get("/api/records").json()
            if rows[0]["extraction_status"] == "extracted":
                break
            time.sleep(0.05)
        rows = test_client.get("/api/records").json()
        assert rows[0]["id"] == rec.id
        assert rows[0]["extraction_status"] == "extracted"
        assert rows[0]["product_name"] == "RESUMED ITEM 500MG"


def test_excel_audit_corrects_sure_errors_and_keeps_unsure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Accra Team"
    ws["B1"] = "CAP"
    ws.append([])  # row 2
    headers = [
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
    for c_idx, h in enumerate(headers, start=1):
        ws.cell(row=3, column=c_idx, value=h)

    rows_in = [
        [1, "YAZZ HEAVY FLOW SANITARY PAD 12S", "IMG_1", "PACK", "PACK", "PIECE", "YAZZ", 12, "ERIC"],
        [2, "OBSCURE LOTION 200ML", "IMG_2", "BOTTLE", "BOTTLE", "BOTTLE", "ACME CARE", 1, "ERIC"],
        [3, "PANADOL EXTRA 500MG TABLETS", "IMG_3", "BOX", "PACK", "TABLET", "GSK", 24, "ERIC"],
    ]
    for r_idx, vals in enumerate(rows_in, start=4):
        for c_idx, v in enumerate(vals, start=1):
            ws.cell(row=r_idx, column=c_idx, value=v)

    buf = io.BytesIO()
    wb.save(buf)

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(
        extractor,
        "search_web_snippets",
        lambda q, max_results=5: ["Search snippet result"],
    )

    class FakeResp:
        def __init__(self, text: str) -> None:
            self.output_text = text

    class FakeInteractions:
        @staticmethod
        def create(**kwargs):
            prompt = kwargs["input"]
            if "YAZZ HEAVY FLOW" in prompt:
                return FakeResp(
                    '{"status": "changed", "corrected_manufacturer": "LEXTA GHANA LIMITED", "corrected_conversion_setup": null, "reason": "Yazz is manufactured by Lexta Ghana Limited"}'
                )
            if "OBSCURE LOTION" in prompt:
                return FakeResp(
                    '{"status": "unsure", "corrected_manufacturer": null, "corrected_conversion_setup": null, "reason": "No clear manufacturer in search results"}'
                )
            return FakeResp(
                '{"status": "confirmed", "corrected_manufacturer": null, "corrected_conversion_setup": null, "reason": "GSK confirmed as Panadol manufacturer"}'
            )

    class FakeClient:
        interactions = FakeInteractions()

    monkeypatch.setattr(extractor, "_get_client", lambda key: FakeClient())

    start_res = client.post(
        "/api/excel-audit",
        files={
            "file": (
                "Product_Master.xlsx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"background": "false"},
    )
    assert start_res.status_code == 200
    job = start_res.json()
    assert job["status"] == "completed"
    assert job["total_rows"] == 3
    assert job["changed_count"] == 2  # row 4 (mfg) + row 6 (purchase unit)
    assert job["unsure_count"] == 1  # row 5 kept as-is

    dl_res = client.get(f"/api/excel-audit/{job['job_id']}/download")
    assert dl_res.status_code == 200
    out_wb = load_workbook(io.BytesIO(dl_res.content))
    assert "AI Change Log" in out_wb.sheetnames
    out_ws = out_wb["Accra Team"]
    # Row 4: YAZZ corrected to LEXTA GHANA LIMITED
    assert out_ws.cell(row=4, column=7).value == "LEXTA GHANA LIMITED"
    assert "CHANGED" in str(out_ws.cell(row=4, column=10).value)
    # Row 5: Unsure -> ACME CARE kept untouched!
    assert out_ws.cell(row=5, column=7).value == "ACME CARE"
    assert "UNSURE" in str(out_ws.cell(row=5, column=10).value)
    # Row 6: GSK confirmed, Purchase Unit corrected from PACK to BOX
    assert out_ws.cell(row=6, column=7).value == "GSK"
    assert out_ws.cell(row=6, column=5).value == "BOX"
