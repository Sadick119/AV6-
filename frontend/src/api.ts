import type {
  ExcelAuditJob,
  HealthInfo,
  ProductRecord,
  ProductRecordUpdate,
} from "./types";

async function handleJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const text = await res.text();
    let msg = `Request failed (${res.status})`;
    try {
      const parsed = JSON.parse(text);
      if (parsed?.detail) msg = String(parsed.detail);
    } catch {
      if (text) msg = text;
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export async function fetchHealth(): Promise<HealthInfo> {
  const res = await fetch("/api/health");
  return handleJson<HealthInfo>(res);
}

export async function saveSettings(payload: {
  api_key?: string;
  default_model?: string;
}): Promise<{ gemini_configured: boolean; default_model: string }> {
  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleJson(res);
}

export async function fetchRecords(params: {
  search?: string;
  batch_name?: string;
  staff_status?: string;
  unconfident_only?: boolean;
}): Promise<ProductRecord[]> {
  const qs = new URLSearchParams();
  if (params.search) qs.set("search", params.search);
  if (params.batch_name) qs.set("batch_name", params.batch_name);
  if (params.staff_status) qs.set("staff_status", params.staff_status);
  if (params.unconfident_only) qs.set("unconfident_only", "true");
  const query = qs.toString();
  const res = await fetch(`/api/records${query ? `?${query}` : ""}`);
  return handleJson<ProductRecord[]>(res);
}

export async function uploadPhotos(options: {
  files: File[];
  photoIds: string[];
  photoIdPrefix: string;
  batchName: string;
  defaultStaffName: string;
  model: string;
  autoExtract: boolean;
}): Promise<{ records: ProductRecord[]; duplicatesSkipped: number }> {
  const form = new FormData();
  for (const file of options.files) {
    form.append("files", file);
  }
  form.append("photo_ids_json", JSON.stringify(options.photoIds));
  form.append("photo_id_prefix", options.photoIdPrefix);
  form.append("batch_name", options.batchName);
  form.append("default_staff_name", options.defaultStaffName);
  form.append("model", options.model);
  form.append("auto_extract", String(options.autoExtract));

  const res = await fetch("/api/records/upload", {
    method: "POST",
    body: form,
  });
  const skippedHeader = res.headers.get("X-Duplicates-Skipped");
  const records = await handleJson<ProductRecord[]>(res);
  return {
    records,
    duplicatesSkipped: skippedHeader ? Number.parseInt(skippedHeader, 10) || 0 : 0,
  };
}

export async function deduplicateRecords(): Promise<{ removed: number }> {
  const res = await fetch("/api/records/deduplicate", { method: "POST" });
  return handleJson<{ removed: number }>(res);
}

export async function bulkUpdateStaff(
  staffData: string,
  onlyEmpty: boolean = true
): Promise<{ updated: number }> {
  const res = await fetch("/api/records/bulk-staff", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ staff_data: staffData, only_empty: onlyEmpty }),
  });
  return handleJson<{ updated: number }>(res);
}

export async function updateRecord(
  id: number,
  patch: ProductRecordUpdate
): Promise<ProductRecord> {
  const res = await fetch(`/api/records/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  return handleJson<ProductRecord>(res);
}

export async function reextractRecord(
  id: number,
  model?: string
): Promise<ProductRecord> {
  const qs = model ? `?model=${encodeURIComponent(model)}` : "";
  const res = await fetch(`/api/records/${id}/reextract${qs}`, {
    method: "POST",
  });
  return handleJson<ProductRecord>(res);
}

export async function retryFailedRecords(model?: string): Promise<{ started: number }> {
  const qs = model ? `?model=${encodeURIComponent(model)}` : "";
  const res = await fetch(`/api/records/retry-failed${qs}`, {
    method: "POST",
  });
  return handleJson<{ started: number }>(res);
}

export async function verifyManufacturers(
  model?: string,
  onlyUnverified = false
): Promise<{ started: number }> {
  const qs = new URLSearchParams();
  if (model) qs.set("model", model);
  if (onlyUnverified) qs.set("only_unverified", "true");
  const query = qs.toString();
  const res = await fetch(`/api/records/verify-manufacturers${query ? `?${query}` : ""}`, {
    method: "POST",
  });
  return handleJson<{ started: number }>(res);
}

export async function deleteRecord(id: number): Promise<void> {
  const res = await fetch(`/api/records/${id}`, { method: "DELETE" });
  await handleJson<{ deleted: boolean }>(res);
}

export async function clearRecords(params?: {
  batch_name?: string;
  staff_status?: string;
}): Promise<{ deleted: number }> {
  const qs = new URLSearchParams();
  if (params?.batch_name) qs.set("batch_name", params.batch_name);
  if (params?.staff_status) qs.set("staff_status", params.staff_status);
  const query = qs.toString();
  const res = await fetch(`/api/records${query ? `?${query}` : ""}`, {
    method: "DELETE",
  });
  return handleJson<{ deleted: number }>(res);
}

export function getExportUrl(
  format: "csv" | "xlsx",
  params: {
    search?: string;
    batch_name?: string;
    staff_status?: string;
    unconfident_only?: boolean;
  }
): string {
  const qs = new URLSearchParams();
  if (params.search) qs.set("search", params.search);
  if (params.batch_name) qs.set("batch_name", params.batch_name);
  if (params.staff_status) qs.set("staff_status", params.staff_status);
  if (params.unconfident_only) qs.set("unconfident_only", "true");
  const query = qs.toString();
  return `/api/export/${format}${query ? `?${query}` : ""}`;
}

export async function startExcelAudit(
  file: File,
  model?: string
): Promise<ExcelAuditJob> {
  const form = new FormData();
  form.append("file", file);
  if (model) form.append("model", model);
  const res = await fetch("/api/excel-audit", {
    method: "POST",
    body: form,
  });
  return handleJson<ExcelAuditJob>(res);
}

export async function fetchExcelAudit(jobId: string): Promise<ExcelAuditJob> {
  const res = await fetch(`/api/excel-audit/${encodeURIComponent(jobId)}`);
  return handleJson<ExcelAuditJob>(res);
}

export function getCorrectedExcelDownloadUrl(jobId: string): string {
  return `/api/excel-audit/${encodeURIComponent(jobId)}/download`;
}
