import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  Eye,
  FileSpreadsheet,
  Link2,
  Package,
  RefreshCw,
  RotateCw,
  Search,
  Settings,
  Sparkles,
  Trash2,
  Upload,
  UserCheck,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  bulkUpdateStaff,
  clearRecords,
  deduplicateRecords,
  deleteRecord,
  fetchExcelAudit,
  fetchHealth,
  fetchRecords,
  getCorrectedExcelDownloadUrl,
  getExportUrl,
  reextractRecord,
  retryFailedRecords,
  saveSettings,
  startExcelAudit,
  updateRecord,
  uploadPhotos,
  verifyManufacturers,
} from "./api";
import type {
  AuditStatus,
  ExcelAuditJob,
  HealthInfo,
  ProductRecord,
  ProductRecordUpdate,
  StaffStatus,
} from "./types";

interface QueuedFile {
  file: File;
  previewUrl: string;
  photoId: string;
  hash: string;
}

async function computeFileHash(file: File): Promise<string> {
  if (typeof crypto !== "undefined" && crypto.subtle) {
    const buf = await file.arrayBuffer();
    const digest = await crypto.subtle.digest("SHA-256", buf);
    return Array.from(new Uint8Array(digest))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  }
  return `${file.name}:${file.size}:${file.lastModified}`;
}

const PACKING_TYPE_OPTIONS = [
  "BOX",
  "BOTTLE",
  "CONTAINER",
  "POUCH",
  "ROLL",
  "STRIP",
  "CAN",
  "JAR",
  "SACHET",
  "PACK",
  "TUBE",
  "VIAL",
];

const CONVERSION_SETUP_OPTIONS = [
  "TABLET",
  "CAPSULE",
  "BOTTLE",
  "CAN",
  "CONTAINER",
  "TUBE",
  "JAR",
  "VIAL",
  "AMPOULE",
  "SACHET",
  "POUCH",
  "STRIP",
  "ROLL",
  "PIECE",
  "PAIR",
  "SWAB",
  "SYRINGE",
  "SUPPOSITORY",
];

function defaultPhotoIdFromName(name: string): string {
  const stem = name.replace(/\.[^.]+$/, "").trim();
  return stem.replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "") || "IMG";
}

export function App() {
  const [activeTab, setActiveTab] = useState<"photos" | "excel_audit">("photos");
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [records, setRecords] = useState<ProductRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [infoBanner, setInfoBanner] = useState<string | null>(null);

  // Filters
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<"" | StaffStatus>("");
  const [batchFilter, setBatchFilter] = useState("");
  const [unconfidentOnly, setUnconfidentOnly] = useState(false);

  // Upload queue state
  const [showUpload, setShowUpload] = useState(true);
  const [dragActive, setDragActive] = useState(false);
  const [queued, setQueued] = useState<QueuedFile[]>([]);
  const [batchName, setBatchName] = useState("");
  const [defaultStaffName, setDefaultStaffName] = useState("");
  const [photoIdPrefix, setPhotoIdPrefix] = useState("");
  const [selectedModel, setSelectedModel] = useState("gemini-3.5-flash-lite");
  const [autoExtract, setAutoExtract] = useState(true);
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Inspector & bulk actions
  const [inspectedId, setInspectedId] = useState<number | null>(null);
  const [reextractingId, setReextractingId] = useState<number | null>(null);
  const [reextractingAll, setReextractingAll] = useState(false);

  // Settings modal
  const [showSettings, setShowSettings] = useState(false);

  const loadAll = useCallback(async (silent = false) => {
    try {
      if (!silent) setLoading(true);
      const [h, recs] = await Promise.all([
        fetchHealth(),
        fetchRecords({
          search: search.trim() || undefined,
          batch_name: batchFilter || undefined,
          staff_status: statusFilter || undefined,
          unconfident_only: unconfidentOnly,
        }),
      ]);
      setHealth(h);
      setSelectedModel((prev) => prev || h.default_model);
      setRecords(recs);
      setErrorBanner(null);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to load data.");
    } finally {
      if (!silent) setLoading(false);
    }
  }, [search, batchFilter, statusFilter, unconfidentOnly]);

  useEffect(() => {
    void loadAll(false);
  }, [loadAll]);

  const extractingCount = useMemo(
    () => records.filter((r) => r.extraction_status === "extracting").length,
    [records]
  );

  useEffect(() => {
    if (extractingCount === 0) return;
    const timer = window.setInterval(() => {
      void loadAll(true);
    }, 1200);
    return () => window.clearInterval(timer);
  }, [extractingCount, loadAll]);

  useEffect(() => {
    return () => {
      queued.forEach((q) => URL.revokeObjectURL(q.previewUrl));
    };
  }, [queued]);

  const batches = useMemo(() => {
    const set = new Set<string>();
    records.forEach((r) => {
      if (r.batch_name) set.add(r.batch_name);
    });
    return Array.from(set).sort();
  }, [records]);

  const stats = useMemo(() => {
    const total = records.length;
    const verified = records.filter((r) => r.staff_status === "verified").length;
    const unconfidentMfg = records.filter((r) => !r.manufacturer_confident).length;
    const failed = records.filter((r) => r.extraction_status === "failed").length;
    return { total, verified, unconfidentMfg, failed };
  }, [records]);

  const inspectedRecord = useMemo(
    () => records.find((r) => r.id === inspectedId) ?? null,
    [records, inspectedId]
  );

  const addFilesToQueue = async (fileList: FileList | File[]) => {
    const imageFiles = Array.from(fileList).filter(
      (f) =>
        f.type.startsWith("image/") ||
        /\.(jpg|jpeg|png|webp|heic|heif|gif|bmp|tif|tiff)$/i.test(f.name)
    );
    if (imageFiles.length === 0) return;

    const existingHashes = new Set(queued.map((q) => q.hash));
    const additions: QueuedFile[] = [];
    let skipped = 0;

    for (const file of imageFiles) {
      const hash = await computeFileHash(file);
      if (existingHashes.has(hash)) {
        skipped += 1;
        continue;
      }
      existingHashes.add(hash);
      additions.push({
        file,
        previewUrl: URL.createObjectURL(file),
        photoId: defaultPhotoIdFromName(file.name),
        hash,
      });
    }

    if (additions.length > 0) {
      setQueued((prev) => [...prev, ...additions]);
      setShowUpload(true);
    }
    if (skipped > 0) {
      setInfoBanner(`Removed ${skipped} duplicate image(s) from queue (kept 1 copy each).`);
    }
  };

  const removeQueuedItem = (index: number) => {
    setQueued((prev) => {
      const target = prev[index];
      if (target) URL.revokeObjectURL(target.previewUrl);
      return prev.filter((_, i) => i !== index);
    });
  };

  const handleUploadSubmit = async () => {
    if (queued.length === 0) return;
    setUploading(true);
    setErrorBanner(null);
    setInfoBanner(null);
    try {
      const { records: created, duplicatesSkipped } = await uploadPhotos({
        files: queued.map((q) => q.file),
        photoIds: photoIdPrefix.trim() ? [] : queued.map((q) => q.photoId),
        photoIdPrefix: photoIdPrefix.trim(),
        batchName: batchName.trim(),
        defaultStaffName: defaultStaffName.trim(),
        model: selectedModel,
        autoExtract,
      });
      queued.forEach((q) => URL.revokeObjectURL(q.previewUrl));
      setQueued([]);
      await loadAll(true);
      if (duplicatesSkipped > 0) {
        setInfoBanner(
          `Skipped ${duplicatesSkipped} duplicate image(s) and kept 1 copy.`
        );
      }
      if (created.length > 0 && !autoExtract) {
        setInspectedId(created[0].id);
      }
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      setUploading(false);
    }
  };

  const handleInlinePatch = async (id: number, patch: ProductRecordUpdate) => {
    try {
      const updated = await updateRecord(id, patch);
      setRecords((prev) => prev.map((r) => (r.id === id ? updated : r)));
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to save change.");
    }
  };

  const handleReextract = async (id: number, modelOverride?: string) => {
    setReextractingId(id);
    setErrorBanner(null);
    try {
      const updated = await reextractRecord(id, modelOverride ?? selectedModel);
      setRecords((prev) => prev.map((r) => (r.id === id ? updated : r)));
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Re-extraction failed.");
    } finally {
      setReextractingId(null);
    }
  };

  const handleReextractFailed = async () => {
    setReextractingAll(true);
    setErrorBanner(null);
    try {
      await retryFailedRecords(selectedModel);
      await loadAll(true);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Batch re-extraction failed.");
    } finally {
      setReextractingAll(false);
    }
  };

  const handleApplyStaffToEmpty = async () => {
    const name = defaultStaffName.trim().toUpperCase();
    if (!name) return;
    try {
      await bulkUpdateStaff(name, true);
      await loadAll();
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to apply staff name.");
    }
  };

  const handleDelete = async (id: number) => {
    if (!window.confirm("Delete this product record and uploaded image?")) return;
    try {
      await deleteRecord(id);
      if (inspectedId === id) setInspectedId(null);
      setRecords((prev) => prev.filter((r) => r.id !== id));
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Delete failed.");
    }
  };

  const handleClearVerified = async () => {
    if (
      !window.confirm(
        `Clear all ${stats.verified} verified past item(s)${batchFilter ? ` in "${batchFilter}"` : ""}? Make sure you have exported to Excel first.`
      )
    ) {
      return;
    }
    try {
      await clearRecords({
        batch_name: batchFilter || undefined,
        staff_status: "verified",
      });
      setInspectedId(null);
      await loadAll(true);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to clear verified items.");
    }
  };

  const handleClearAll = async () => {
    const scopeLabel = batchFilter ? `in "${batchFilter}"` : "across all batches";
    if (
      !window.confirm(
        `Permanently clear ${records.length} past item(s) ${scopeLabel} and delete their uploaded photos? Export to Excel first if you need to keep them.`
      )
    ) {
      return;
    }
    try {
      await clearRecords({
        batch_name: batchFilter || undefined,
      });
      setInspectedId(null);
      await loadAll(true);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to clear items.");
    }
  };

  const handleDeduplicateExisting = async () => {
    try {
      const { removed } = await deduplicateRecords();
      await loadAll(true);
      setInfoBanner(
        removed > 0
          ? `Removed ${removed} duplicate past item(s) (kept 1 copy of each image).`
          : "No duplicate images found."
      );
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to remove duplicates.");
    }
  };

  const handleVerifyManufacturers = async () => {
    try {
      const { started } = await verifyManufacturers(selectedModel, false);
      await loadAll(true);
      if (started > 0) {
        setInfoBanner(
          `Running web search verification for ${started} item(s). Any unknown manufacturer will be marked UNKNOWN.`
        );
      }
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to start manufacturer verification.");
    }
  };

  const exportFilterParams = {
    search: search.trim() || undefined,
    batch_name: batchFilter || undefined,
    staff_status: statusFilter || undefined,
    unconfident_only: unconfidentOnly,
  };

  return (
    <div className="app-shell">
      <datalist id="packing-type-list">
        {PACKING_TYPE_OPTIONS.map((opt) => (
          <option key={opt} value={opt} />
        ))}
      </datalist>
      <datalist id="conversion-setup-list">
        {CONVERSION_SETUP_OPTIONS.map((opt) => (
          <option key={opt} value={opt} />
        ))}
      </datalist>

      <header className="topbar">
        <div className="brand">
          <div className="brand-icon">
            <Package size={20} />
          </div>
          <div>
            <h1>MedCatalog AI</h1>
            <p>Product Master Photo Extraction &amp; Staff Review</p>
          </div>
        </div>

        <div className="topbar-actions">
          {health && (
            <span className={`status-pill ${health.gemini_configured ? "ok" : "warn"}`}>
              {health.gemini_configured ? (
                <>
                  <CheckCircle2 size={14} /> Gemini Ready ({health.default_model})
                </>
              ) : (
                <>
                  <AlertTriangle size={14} /> API Key Needed
                </>
              )}
            </span>
          )}

          <button
            className={`btn ${activeTab === "photos" ? "btn-primary" : "btn-dark"}`}
            onClick={() => setActiveTab("photos")}
          >
            <Upload size={15} /> Photo Extractor
          </button>

          <button
            className={`btn ${activeTab === "excel_audit" ? "btn-primary" : "btn-dark"}`}
            onClick={() => setActiveTab("excel_audit")}
          >
            <FileSpreadsheet size={15} /> Audit Excel Sheet
          </button>

          {activeTab === "photos" && (
            <>
              <button className="btn btn-dark" onClick={() => setShowUpload((v) => !v)}>
                <Upload size={15} /> {showUpload ? "Hide Uploader" : "Upload Photos"}
              </button>

              <a className="btn btn-dark" href={getExportUrl("csv", exportFilterParams)}>
                <Download size={15} /> Export CSV
              </a>

              <a className="btn btn-dark" href={getExportUrl("xlsx", exportFilterParams)}>
                <FileSpreadsheet size={15} /> Export Product Master (.xlsx)
              </a>
            </>
          )}

          <button className="btn btn-dark" onClick={() => setShowSettings(true)}>
            <Settings size={15} /> Settings
          </button>
        </div>
      </header>

      <main className="main-content">
        {health && !health.gemini_configured && (
          <div className="alert-banner">
            <div>
              <strong>Gemini API key is not configured yet.</strong> Add your key in Settings to
              enable automatic extraction from product photos.
            </div>
            <button className="btn btn-sm" onClick={() => setShowSettings(true)}>
              Configure API Key
            </button>
          </div>
        )}

        {errorBanner && (
          <div className="error-banner">
            <span>{errorBanner}</span>
            <button className="btn btn-sm" onClick={() => setErrorBanner(null)}>
              Dismiss
            </button>
          </div>
        )}

        {infoBanner && (
          <div
            style={{
              padding: "10px 16px",
              borderRadius: 10,
              background: "#eff6ff",
              border: "1px solid #bfdbfe",
              color: "#1e40af",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
              fontWeight: 600,
              fontSize: 13,
            }}
          >
            <span>{infoBanner}</span>
            <button className="btn btn-sm" onClick={() => setInfoBanner(null)}>
              Dismiss
            </button>
          </div>
        )}

        {activeTab === "excel_audit" ? (
          <ExcelAuditPanel
            defaultModel={selectedModel}
            models={
              health?.available_models ?? [
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3.8-flash",
                "gemini-4-carbon",
              ]
            }
          />
        ) : (
          <>
            <section className="stats-grid">
          <div className="stat-card">
            <div className="stat-label">Total Products</div>
            <div className="stat-value">{stats.total}</div>
          </div>
          <div className="stat-card">
            <div className="stat-label">Staff Verified</div>
            <div className="stat-value" style={{ color: "#15803d" }}>
              {stats.verified}
            </div>
          </div>
          <div className={`stat-card ${stats.unconfidentMfg > 0 ? "warn" : ""}`}>
            <div className="stat-label">Unconfident Manufacturer</div>
            <div
              className="stat-value"
              style={{ color: stats.unconfidentMfg > 0 ? "#b45309" : "#0f172a" }}
            >
              {stats.unconfidentMfg}
            </div>
          </div>
          <div className="stat-card">
            <div className="stat-label">Failed Extractions</div>
            <div
              className="stat-value"
              style={{
                color: stats.failed > 0 ? "#b91c1c" : "#0f172a",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
              }}
            >
              <span>{stats.failed}</span>
              {stats.failed > 0 && (
                <button
                  className="btn btn-sm"
                  disabled={reextractingAll}
                  onClick={() => void handleReextractFailed()}
                >
                  <RefreshCw size={12} /> {reextractingAll ? "Retrying..." : "Retry Failed"}
                </button>
              )}
            </div>
          </div>
        </section>

        {showUpload && (
          <section className="card">
            <div className="card-header">
              <h2 className="card-title">
                <Sparkles size={17} color="#0f766e" /> Batch Upload Product Photos
              </h2>
              {queued.length > 0 && (
                <button
                  className="btn btn-sm"
                  onClick={() => {
                    queued.forEach((q) => URL.revokeObjectURL(q.previewUrl));
                    setQueued([]);
                  }}
                >
                  Clear Queue ({queued.length})
                </button>
              )}
            </div>

            <div className="upload-body">
              <div
                className={`dropzone ${dragActive ? "active" : ""}`}
                onClick={() => fileInputRef.current?.click()}
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragActive(true);
                }}
                onDragLeave={() => setDragActive(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setDragActive(false);
                  if (e.dataTransfer.files?.length) addFilesToQueue(e.dataTransfer.files);
                }}
              >
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  accept="image/*"
                  style={{ display: "none" }}
                  onChange={(e) => {
                    if (e.target.files?.length) addFilesToQueue(e.target.files);
                    e.target.value = "";
                  }}
                />
                <Upload size={28} color="#0f766e" />
                <div className="dropzone-title">
                  Drop facility product photos here, or click to browse
                </div>
                <p className="dropzone-sub">
                  Photo filenames (e.g. <code>IMG_20261202_135732_276</code>) are automatically used
                  as the Reference Photo ID.
                </p>
              </div>

              <div className="upload-options">
                <div className="field">
                  <label>Facility / Team Sheet Name (optional)</label>
                  <input
                    className="input"
                    placeholder="e.g. Accra Team"
                    value={batchName}
                    onChange={(e) => setBatchName(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>Data Fill by Staff (Default Staff Name)</label>
                  <div style={{ display: "flex", gap: 6 }}>
                    <input
                      className="input"
                      placeholder="e.g. ERIC SADICK"
                      value={defaultStaffName}
                      onChange={(e) => setDefaultStaffName(e.target.value.toUpperCase())}
                    />
                    {defaultStaffName.trim() && records.length > 0 && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        title="Fill empty Data Fill by Staff cells in table"
                        onClick={() => void handleApplyStaffToEmpty()}
                      >
                        <UserCheck size={13} /> Fill Empty
                      </button>
                    )}
                  </div>
                </div>
                <div className="field">
                  <label>Auto Photo ID Prefix (blank uses image filename)</label>
                  <input
                    className="input"
                    placeholder="Leave blank to keep IMG_..."
                    value={photoIdPrefix}
                    onChange={(e) => setPhotoIdPrefix(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>Gemini Vision Model</label>
                  <select
                    className="select"
                    value={selectedModel}
                    onChange={(e) => setSelectedModel(e.target.value)}
                  >
                    {(health?.available_models ?? [
                      "gemini-3.5-flash-lite",
                      "gemini-3.1-flash-lite",
                      "gemini-3.8-flash",
                      "gemini-4-carbon",
                    ]).map((m) => (
                      <option key={m} value={m}>
                        {m}
                        {m === "gemini-3.5-flash-lite"
                          ? " (Fastest - Recommended)"
                          : m === "gemini-3.1-flash-lite"
                          ? " (Fast Fallback)"
                          : m === "gemini-3.8-flash"
                          ? " (Balanced)"
                          : " (Hard / Blurry Labels)"}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field" style={{ justifyContent: "flex-end" }}>
                  <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={autoExtract}
                      onChange={(e) => setAutoExtract(e.target.checked)}
                    />
                    Run AI extraction on upload
                  </label>
                  <button
                    className="btn btn-primary"
                    disabled={queued.length === 0 || uploading}
                    onClick={handleUploadSubmit}
                  >
                    <Sparkles size={15} />
                    {uploading
                      ? `Uploading ${queued.length} photo(s)...`
                      : `Upload & Extract (${queued.length})`}
                  </button>
                </div>
              </div>

              {queued.length > 0 && (
                <div className="queue-list">
                  {queued.map((item, idx) => (
                    <div key={`${item.file.name}-${idx}`} className="queue-item">
                      <img src={item.previewUrl} alt={item.file.name} className="queue-thumb" />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div
                          style={{
                            fontSize: 12,
                            color: "#64748b",
                            whiteSpace: "nowrap",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                          }}
                        >
                          {item.file.name}
                        </div>
                        <input
                          className="input"
                          style={{ padding: "4px 6px", fontSize: 12, marginTop: 4 }}
                          disabled={Boolean(photoIdPrefix.trim())}
                          value={
                            photoIdPrefix.trim()
                              ? `${photoIdPrefix.trim()}-####`
                              : item.photoId
                          }
                          onChange={(e) => {
                            const val = e.target.value;
                            setQueued((prev) =>
                              prev.map((q, i) => (i === idx ? { ...q, photoId: val } : q))
                            );
                          }}
                          title="Reference Photo ID"
                        />
                      </div>
                      <button
                        className="btn btn-sm"
                        onClick={() => removeQueuedItem(idx)}
                        title="Remove from queue"
                      >
                        <X size={13} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>
        )}

        <section className="card">
          <div className="toolbar">
            <div className="toolbar-left">
              <div className="search-box">
                <Search size={15} />
                <input
                  className="input"
                  placeholder="Search product, Photo ID, manufacturer, staff..."
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>

              <div className="filter-pills">
                <button
                  className={`pill-btn ${!statusFilter && !unconfidentOnly ? "active" : ""}`}
                  onClick={() => {
                    setStatusFilter("");
                    setUnconfidentOnly(false);
                  }}
                >
                  All
                </button>
                <button
                  className={`pill-btn ${unconfidentOnly ? "active" : ""}`}
                  onClick={() => setUnconfidentOnly((v) => !v)}
                >
                  Unconfident Manufacturer
                </button>
                <button
                  className={`pill-btn ${statusFilter === "pending" ? "active" : ""}`}
                  onClick={() => setStatusFilter((s) => (s === "pending" ? "" : "pending"))}
                >
                  Pending
                </button>
                <button
                  className={`pill-btn ${statusFilter === "verified" ? "active" : ""}`}
                  onClick={() => setStatusFilter((s) => (s === "verified" ? "" : "verified"))}
                >
                  Verified
                </button>
                <button
                  className={`pill-btn ${statusFilter === "needs_reshoot" ? "active" : ""}`}
                  onClick={() =>
                    setStatusFilter((s) => (s === "needs_reshoot" ? "" : "needs_reshoot"))
                  }
                >
                  Needs Re-shoot
                </button>
              </div>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              {batches.length > 0 && (
                <select
                  className="select"
                  style={{ width: 200 }}
                  value={batchFilter}
                  onChange={(e) => setBatchFilter(e.target.value)}
                >
                  <option value="">All Teams / Batches</option>
                  {batches.map((b) => (
                    <option key={b} value={b}>
                      {b}
                    </option>
                  ))}
                </select>
              )}

              {records.length > 0 && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => void handleVerifyManufacturers()}
                  title="Search online to verify every product's manufacturer (marks unknown if unverified)"
                >
                  <Sparkles size={13} /> Verify Manufacturers
                </button>
              )}

              {records.length > 1 && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => void handleDeduplicateExisting()}
                  title="Remove duplicate photos and keep one copy each"
                >
                  Remove Duplicates
                </button>
              )}

              {stats.verified > 0 && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => void handleClearVerified()}
                  title="Remove all verified past items"
                >
                  <Trash2 size={13} /> Clear Verified ({stats.verified})
                </button>
              )}

              {records.length > 0 && (
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  onClick={() => void handleClearAll()}
                  title="Clear past items and uploaded photos"
                >
                  <Trash2 size={13} /> {batchFilter ? "Clear Batch" : "Clear All Items"}
                </button>
              )}
            </div>
          </div>

          <div className="table-wrap">
            {extractingCount > 0 && (
              <div
                style={{
                  padding: "10px 16px",
                  background: "#f0fdfa",
                  borderBottom: "1px solid #99f6e4",
                  color: "#0f766e",
                  fontWeight: 600,
                  fontSize: 13,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 12,
                  flexWrap: "wrap",
                }}
              >
                <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <Sparkles size={15} />
                  Extracting {extractingCount} photo(s) in parallel — rows populate automatically
                  as each finishes...
                </span>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={reextractingAll}
                  onClick={() => void handleReextractFailed()}
                >
                  <RefreshCw size={12} /> {reextractingAll ? "Resuming..." : "Resume Stuck"}
                </button>
              </div>
            )}
            {loading ? (
              <div className="empty-state">Loading product records...</div>
            ) : records.length === 0 ? (
              <div className="empty-state">
                <strong>No product records yet.</strong>
                <p>Upload facility product photos above to extract product data automatically.</p>
              </div>
            ) : (
              <table className="product-table excel-theme">
                <thead>
                  <tr>
                    <th className="th-green">Sr No</th>
                    <th className="th-green">Product Name</th>
                    <th className="th-green">Reference Photo (click to open)</th>
                    <th className="th-green">Packing Type</th>
                    <th className="th-green">Purchase Unit</th>
                    <th className="th-green">Conversion setup</th>
                    <th className="th-green">Product Manufacturer</th>
                    <th className="th-gold">Packing Each Qty</th>
                    <th className="th-gold">Data Fill by Staff</th>
                    <th>Review &amp; Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {records.map((rec, index) => (
                    <ProductRow
                      key={rec.id}
                      srNo={index + 1}
                      record={rec}
                      selected={rec.id === inspectedId}
                      reextracting={reextractingId === rec.id}
                      onInspect={() => setInspectedId(rec.id)}
                      onPatch={(patch) => handleInlinePatch(rec.id, patch)}
                      onReextract={() => handleReextract(rec.id)}
                      onDelete={() => handleDelete(rec.id)}
                    />
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>
          </>
        )}
      </main>

      {inspectedRecord && (
        <InspectorDrawer
          record={inspectedRecord}
          models={
            health?.available_models ?? [
              "gemini-3.5-flash-lite",
              "gemini-3.1-flash-lite",
              "gemini-3.8-flash",
              "gemini-4-carbon",
            ]
          }
          reextracting={reextractingId === inspectedRecord.id}
          onClose={() => setInspectedId(null)}
          onSave={async (patch, goNext) => {
            await handleInlinePatch(inspectedRecord.id, patch);
            if (goNext) {
              const pending = records.find(
                (r) => r.id !== inspectedRecord.id && r.staff_status === "pending"
              );
              setInspectedId(pending ? pending.id : null);
            }
          }}
          onReextract={(model) => handleReextract(inspectedRecord.id, model)}
        />
      )}

      {showSettings && (
        <SettingsModal
          health={health}
          onClose={() => setShowSettings(false)}
          onSaved={async () => {
            setShowSettings(false);
            await loadAll();
          }}
        />
      )}
    </div>
  );
}

interface ProductRowProps {
  srNo: number;
  record: ProductRecord;
  selected: boolean;
  reextracting: boolean;
  onInspect: () => void;
  onPatch: (patch: ProductRecordUpdate) => Promise<void>;
  onReextract: () => Promise<void>;
  onDelete: () => Promise<void>;
}

function ProductRow({
  srNo,
  record,
  selected,
  reextracting,
  onInspect,
  onPatch,
  onReextract,
  onDelete,
}: ProductRowProps) {
  const [draftName, setDraftName] = useState(record.product_name);
  const [draftPack, setDraftPack] = useState(record.packaging_type);
  const [draftConv, setDraftConv] = useState(record.conversion_setup);
  const [draftMfg, setDraftMfg] = useState(record.product_manufacturer);
  const [draftQty, setDraftQty] = useState(record.product_quantity);
  const [draftStaff, setDraftStaff] = useState(record.staff_data);

  useEffect(() => {
    setDraftName(record.product_name);
    setDraftPack(record.packaging_type);
    setDraftConv(record.conversion_setup);
    setDraftMfg(record.product_manufacturer);
    setDraftQty(record.product_quantity);
    setDraftStaff(record.staff_data);
  }, [record]);

  const commitIfChanged = (
    field: keyof ProductRecordUpdate,
    nextVal: string,
    prevVal: string,
    uppercase = true
  ) => {
    const formatted = uppercase ? nextVal.toUpperCase() : nextVal;
    if (formatted !== prevVal) {
      void onPatch({ [field]: formatted });
    }
  };

  return (
    <tr className={selected ? "selected-row" : undefined}>
      <td style={{ textAlign: "center", fontWeight: 700, color: "#475569" }}>{srNo}</td>

      <td>
        <input
          className="inline-input"
          style={{ minWidth: 230, fontWeight: 600, textTransform: "uppercase" }}
          value={draftName}
          placeholder="PRODUCT NAME..."
          onChange={(e) => setDraftName(e.target.value)}
          onBlur={() => commitIfChanged("product_name", draftName, record.product_name)}
        />
        {record.extraction_status === "extracting" && (
          <div style={{ marginTop: 4 }}>
            <span className="badge badge-blue">Extracting with AI...</span>
          </div>
        )}
        {record.extraction_status === "failed" && (
          <div className="sub-meta" style={{ color: "#b91c1c" }}>
            Extraction failed: {record.extraction_error || "Check settings"}
          </div>
        )}
      </td>

      <td>
        <div className="photo-cell">
          <img
            src={record.image_url}
            alt={record.photo_id}
            className="table-thumb"
            onClick={onInspect}
            title="Click to open & zoom photo"
          />
          <div>
            <button
              type="button"
              onClick={onInspect}
              className="photo-link-btn"
              title="Click to open photo"
            >
              {record.photo_id}
            </button>
            <div className="sub-meta">{record.original_filename}</div>
          </div>
        </div>
      </td>

      <td>
        <input
          list="packing-type-list"
          className="inline-input"
          style={{ minWidth: 105, textTransform: "uppercase" }}
          value={draftPack}
          placeholder="BOX, BOTTLE..."
          onChange={(e) => setDraftPack(e.target.value)}
          onBlur={() => commitIfChanged("packaging_type", draftPack, record.packaging_type)}
        />
      </td>

      <td>
        <div style={{ display: "flex", alignItems: "center", gap: 5, paddingTop: 5 }}>
          <Link2 size={13} color="#38761d" />
          <span style={{ fontWeight: 600 }}>{record.purchase_unit.toUpperCase() || "—"}</span>
        </div>
      </td>

      <td>
        <input
          list="conversion-setup-list"
          className="inline-input"
          style={{ minWidth: 110, textTransform: "uppercase" }}
          value={draftConv}
          placeholder="TABLET, BOTTLE..."
          onChange={(e) => setDraftConv(e.target.value)}
          onBlur={() => commitIfChanged("conversion_setup", draftConv, record.conversion_setup)}
        />
      </td>

      <td>
        <input
          className="inline-input"
          style={{
            minWidth: 150,
            textTransform: "uppercase",
            background:
              !record.manufacturer_confident || record.product_manufacturer === "UNKNOWN"
                ? "#fffbeb"
                : undefined,
            fontWeight:
              record.product_manufacturer === "UNKNOWN" ? 700 : undefined,
            color:
              record.product_manufacturer === "UNKNOWN" ? "#92400e" : undefined,
          }}
          value={draftMfg}
          placeholder="UNKNOWN"
          onChange={(e) => setDraftMfg(e.target.value)}
          onBlur={() => commitIfChanged("product_manufacturer", draftMfg, record.product_manufacturer)}
        />
        <div style={{ marginTop: 4 }}>
          {record.manufacturer_confident && record.product_manufacturer !== "UNKNOWN" ? (
            <span className="badge badge-green" title={record.manufacturer_confidence_note}>
              Verified
            </span>
          ) : (
            <span
              className="badge badge-amber"
              title={record.manufacturer_confidence_note || "Unknown / unverified manufacturer"}
            >
              <AlertTriangle size={11} />{" "}
              {record.product_manufacturer === "UNKNOWN" ? "UNKNOWN — Verify" : "Not Confident"}
            </span>
          )}
        </div>
        {!record.manufacturer_confident && record.manufacturer_confidence_note && (
          <div className="sub-meta" style={{ color: "#92400e", maxWidth: 200 }}>
            {record.manufacturer_confidence_note}
          </div>
        )}
      </td>

      <td>
        <input
          className="inline-input"
          style={{ minWidth: 85, textAlign: "right", fontWeight: 600 }}
          value={draftQty}
          placeholder="1, 100..."
          onChange={(e) => setDraftQty(e.target.value)}
          onBlur={() => commitIfChanged("product_quantity", draftQty, record.product_quantity, false)}
        />
      </td>

      <td>
        <input
          className="inline-input staff-input"
          style={{ textTransform: "uppercase" }}
          value={draftStaff}
          placeholder="STAFF NAME / FILL..."
          onChange={(e) => setDraftStaff(e.target.value)}
          onBlur={() => commitIfChanged("staff_data", draftStaff, record.staff_data)}
        />
      </td>

      <td>
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <select
            className="select"
            style={{ padding: "4px 6px", fontSize: 12 }}
            value={record.staff_status}
            onChange={(e) => void onPatch({ staff_status: e.target.value as StaffStatus })}
          >
            <option value="pending">Pending Review</option>
            <option value="verified">Verified</option>
            <option value="needs_reshoot">Needs Re-shoot</option>
          </select>

          <div style={{ display: "flex", gap: 4 }}>
            <button className="btn btn-sm" onClick={onInspect} title="Inspect photo & edit">
              <Eye size={13} /> Inspect
            </button>
            <button
              className="btn btn-sm"
              onClick={onReextract}
              disabled={reextracting}
              title="Re-run AI extraction"
            >
              <RefreshCw size={13} />
            </button>
            <button className="btn btn-sm btn-danger" onClick={onDelete} title="Delete record">
              <Trash2 size={13} />
            </button>
          </div>
        </div>
      </td>
    </tr>
  );
}

interface InspectorDrawerProps {
  record: ProductRecord;
  models: string[];
  reextracting: boolean;
  onClose: () => void;
  onSave: (patch: ProductRecordUpdate, goNext: boolean) => Promise<void>;
  onReextract: (model: string) => Promise<void>;
}

function InspectorDrawer({
  record,
  models,
  reextracting,
  onClose,
  onSave,
  onReextract,
}: InspectorDrawerProps) {
  const [zoom, setZoom] = useState(1);
  const [rotation, setRotation] = useState(0);
  const [reModel, setReModel] = useState(record.model_used || models[0] || "gemini-3.8-flash");

  const [photoId, setPhotoId] = useState(record.photo_id);
  const [productName, setProductName] = useState(record.product_name);
  const [packagingType, setPackagingType] = useState(record.packaging_type);
  const [syncPurchase, setSyncPurchase] = useState(record.purchase_unit === record.packaging_type);
  const [purchaseUnit, setPurchaseUnit] = useState(record.purchase_unit);
  const [conversionSetup, setConversionSetup] = useState(record.conversion_setup);
  const [manufacturer, setManufacturer] = useState(record.product_manufacturer);
  const [mfgConfident, setMfgConfident] = useState(record.manufacturer_confident);
  const [mfgNote, setMfgNote] = useState(record.manufacturer_confidence_note);
  const [quantity, setQuantity] = useState(record.product_quantity);
  const [staffData, setStaffData] = useState(record.staff_data);
  const [staffStatus, setStaffStatus] = useState<StaffStatus>(record.staff_status);
  const [extraDetails, setExtraDetails] = useState(record.extra_details);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setZoom(1);
    setRotation(0);
    setPhotoId(record.photo_id);
    setProductName(record.product_name);
    setPackagingType(record.packaging_type);
    setSyncPurchase(record.purchase_unit === record.packaging_type);
    setPurchaseUnit(record.purchase_unit);
    setConversionSetup(record.conversion_setup);
    setManufacturer(record.product_manufacturer);
    setMfgConfident(record.manufacturer_confident);
    setMfgNote(record.manufacturer_confidence_note);
    setQuantity(record.product_quantity);
    setStaffData(record.staff_data);
    setStaffStatus(record.staff_status);
    setExtraDetails(record.extra_details);
  }, [record]);

  const effectivePurchaseUnit = (syncPurchase ? packagingType : purchaseUnit).toUpperCase();

  const buildPayload = (statusOverride?: StaffStatus): ProductRecordUpdate => ({
    photo_id: photoId,
    product_name: productName.toUpperCase(),
    packaging_type: packagingType.toUpperCase(),
    purchase_unit: effectivePurchaseUnit,
    sync_purchase_unit: syncPurchase,
    conversion_setup: conversionSetup.toUpperCase(),
    product_manufacturer: manufacturer.toUpperCase(),
    manufacturer_confident: mfgConfident,
    manufacturer_confidence_note: mfgNote,
    product_quantity: quantity,
    staff_data: staffData.toUpperCase(),
    staff_status: statusOverride ?? staffStatus,
    extra_details: extraDetails,
  });

  const submit = async (goNext: boolean, statusOverride?: StaffStatus) => {
    setSaving(true);
    try {
      await onSave(buildPayload(statusOverride), goNext);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <div>
            <strong>Inspect Product Photo</strong>{" "}
            <span className="photo-id-badge">({record.photo_id})</span>
            <div className="sub-meta">Original file: {record.original_filename}</div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <select
              className="select"
              style={{ width: 170 }}
              value={reModel}
              onChange={(e) => setReModel(e.target.value)}
            >
              {models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
            <button
              className="btn btn-sm"
              disabled={reextracting}
              onClick={() => void onReextract(reModel)}
            >
              <RefreshCw size={13} /> {reextracting ? "Extracting..." : "Re-extract"}
            </button>
            <button className="btn btn-sm" onClick={onClose}>
              <X size={15} />
            </button>
          </div>
        </div>

        <div className="drawer-body">
          <div className="image-pane">
            <div className="image-controls">
              <span style={{ fontSize: 12 }}>Zoom: {Math.round(zoom * 100)}%</span>
              <div style={{ display: "flex", gap: 6 }}>
                <button
                  className="btn btn-sm btn-dark"
                  onClick={() => setZoom((z) => Math.max(0.5, z - 0.25))}
                >
                  <ZoomOut size={13} />
                </button>
                <button
                  className="btn btn-sm btn-dark"
                  onClick={() => setZoom((z) => Math.min(4, z + 0.25))}
                >
                  <ZoomIn size={13} />
                </button>
                <button
                  className="btn btn-sm btn-dark"
                  onClick={() => setRotation((r) => (r + 90) % 360)}
                >
                  <RotateCw size={13} /> Rotate
                </button>
                <button
                  className="btn btn-sm btn-dark"
                  onClick={() => {
                    setZoom(1);
                    setRotation(0);
                  }}
                >
                  Reset
                </button>
              </div>
            </div>

            <div className="image-viewport">
              <img
                src={record.image_url}
                alt={record.photo_id}
                style={{
                  transform: `scale(${zoom}) rotate(${rotation}deg)`,
                }}
              />
            </div>
          </div>

          <div className="form-pane">
            {!mfgConfident && (
              <div className="alert-banner" style={{ padding: "10px 12px", fontSize: 12 }}>
                <div>
                  <strong>Manufacturer Not Confident:</strong>{" "}
                  {mfgNote || "Please verify the printed manufacturer company name on the label."}
                </div>
              </div>
            )}

            <div className="form-grid-2">
              <div className="field">
                <label>Reference Photo (click to open)</label>
                <input
                  className="input"
                  value={photoId}
                  onChange={(e) => setPhotoId(e.target.value)}
                />
              </div>
              <div className="field">
                <label>Review Status</label>
                <select
                  className="select"
                  value={staffStatus}
                  onChange={(e) => setStaffStatus(e.target.value as StaffStatus)}
                >
                  <option value="pending">Pending Review</option>
                  <option value="verified">Verified</option>
                  <option value="needs_reshoot">Needs Re-shoot</option>
                </select>
              </div>
            </div>

            <div className="field">
              <label>Product Name</label>
              <input
                className="input"
                style={{ textTransform: "uppercase" }}
                value={productName}
                onChange={(e) => setProductName(e.target.value)}
              />
            </div>

            <div className="form-grid-2">
              <div className="field">
                <label>Packing Type</label>
                <input
                  list="packing-type-list"
                  className="input"
                  style={{ textTransform: "uppercase" }}
                  placeholder="BOX, BOTTLE, TUBE..."
                  value={packagingType}
                  onChange={(e) => setPackagingType(e.target.value)}
                />
              </div>
              <div className="field">
                <label style={{ display: "flex", justifyContent: "space-between" }}>
                  <span>Purchase Unit</span>
                  <span style={{ fontWeight: 500, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={syncPurchase}
                      onChange={(e) => setSyncPurchase(e.target.checked)}
                    />{" "}
                    Same as package
                  </span>
                </label>
                <input
                  list="packing-type-list"
                  className="input"
                  style={{ textTransform: "uppercase" }}
                  disabled={syncPurchase}
                  value={effectivePurchaseUnit}
                  onChange={(e) => setPurchaseUnit(e.target.value)}
                />
              </div>
            </div>

            <div className="form-grid-2">
              <div className="field">
                <label>Conversion setup</label>
                <input
                  list="conversion-setup-list"
                  className="input"
                  style={{ textTransform: "uppercase" }}
                  placeholder="TABLET, BOTTLE, CAN..."
                  value={conversionSetup}
                  onChange={(e) => setConversionSetup(e.target.value)}
                />
              </div>
              <div className="field">
                <label>Packing Each Qty</label>
                <input
                  className="input"
                  placeholder="1, 100, 1000..."
                  value={quantity}
                  onChange={(e) => setQuantity(e.target.value)}
                />
              </div>
            </div>

            <div className="field">
              <label style={{ display: "flex", justifyContent: "space-between" }}>
                <span>Product Manufacturer</span>
                <span style={{ fontWeight: 500, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={mfgConfident}
                    onChange={(e) => setMfgConfident(e.target.checked)}
                  />{" "}
                  Manufacturer Confident
                </span>
              </label>
              <input
                className="input"
                style={{ textTransform: "uppercase" }}
                value={manufacturer}
                onChange={(e) => setManufacturer(e.target.value)}
              />
              <input
                className="input"
                style={{ marginTop: 6, fontSize: 12 }}
                placeholder="Confidence note..."
                value={mfgNote}
                onChange={(e) => setMfgNote(e.target.value)}
              />
            </div>

            <div className="field">
              <label>Data Fill by Staff</label>
              <input
                className="input"
                style={{ textTransform: "uppercase" }}
                placeholder="e.g. ERIC SADICK"
                value={staffData}
                onChange={(e) => setStaffData(e.target.value)}
              />
            </div>

            <div className="field">
              <label>Extra Label Info (AI Reference)</label>
              <input
                className="input"
                value={extraDetails}
                onChange={(e) => setExtraDetails(e.target.value)}
              />
            </div>

            <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", paddingTop: 6 }}>
              <button className="btn" disabled={saving} onClick={() => void submit(false)}>
                Save Changes
              </button>
              <button
                className="btn btn-primary"
                disabled={saving}
                onClick={() => {
                  setStaffStatus("verified");
                  void submit(true, "verified");
                }}
              >
                <CheckCircle2 size={15} /> Verify &amp; Next Pending
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

interface SettingsModalProps {
  health: HealthInfo | null;
  onClose: () => void;
  onSaved: () => Promise<void>;
}

function SettingsModal({ health, onClose, onSaved }: SettingsModalProps) {
  const [apiKey, setApiKey] = useState("");
  const [model, setModel] = useState(health?.default_model ?? "gemini-3.8-flash");
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setErr(null);
    try {
      await saveSettings({
        api_key: apiKey.trim() ? apiKey.trim() : undefined,
        default_model: model,
      });
      await onSaved();
    } catch (error) {
      setErr(error instanceof Error ? error.message : "Failed to save settings.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form
        className="modal-card"
        onClick={(e) => e.stopPropagation()}
        onSubmit={handleSave}
      >
        <div className="card-header">
          <h3 className="card-title">
            <Settings size={16} /> Gemini Vision Settings
          </h3>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <div className="upload-body">
          {err && <div className="error-banner">{err}</div>}

          <div className="field">
            <label>
              Gemini API Key{" "}
              {health?.gemini_configured
                ? "(currently configured — leave blank to keep existing)"
                : "(required for AI extraction)"}
            </label>
            <input
              type="password"
              className="input"
              placeholder="AIza..."
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
          </div>

          <div className="field">
            <label>Default Vision Model</label>
            <select
              className="select"
              value={model}
              onChange={(e) => setModel(e.target.value)}
            >
              {(health?.available_models ?? [
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3.8-flash",
                "gemini-4-carbon",
              ]).map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </div>

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button type="button" className="btn" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={saving}>
              {saving ? "Saving..." : "Save Settings"}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}

interface ExcelAuditPanelProps {
  defaultModel: string;
  models: string[];
}

function ExcelAuditPanel({ defaultModel, models }: ExcelAuditPanelProps) {
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [auditModel, setAuditModel] = useState(defaultModel);
  const [job, setJob] = useState<ExcelAuditJob | null>(null);
  const [uploading, setUploading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [filterStatus, setFilterStatus] = useState<"" | AuditStatus>("");
  const [dragActive, setDragActive] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    setAuditModel(defaultModel);
  }, [defaultModel]);

  useEffect(() => {
    if (!job || job.status !== "running") return;
    const timer = window.setInterval(async () => {
      try {
        const latest = await fetchExcelAudit(job.job_id);
        setJob(latest);
      } catch (e) {
        setErr(e instanceof Error ? e.message : "Failed to check audit status.");
      }
    }, 1200);
    return () => window.clearInterval(timer);
  }, [job]);

  const handleStartAudit = async () => {
    if (!selectedFile) return;
    setUploading(true);
    setErr(null);
    setFilterStatus("");
    try {
      const started = await startExcelAudit(selectedFile, auditModel);
      setJob(started);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to start Excel audit.");
    } finally {
      setUploading(false);
    }
  };

  const filteredRows = useMemo(() => {
    if (!job) return [];
    const rows = job.rows;
    if (!filterStatus) return rows;
    return rows.filter((r) => r.audit_status === filterStatus);
  }, [job, filterStatus]);

  return (
    <>
      <section className="card">
        <div className="card-header">
          <h2 className="card-title">
            <FileSpreadsheet size={18} color="#0f766e" /> Audit &amp; Correct Excel Sheet
          </h2>
          {job && job.status === "completed" && (
            <a className="btn btn-primary" href={getCorrectedExcelDownloadUrl(job.job_id)}>
              <Download size={15} /> Download Corrected Excel (.xlsx)
            </a>
          )}
        </div>

        <div className="upload-body">
          <div
            style={{
              padding: "10px 14px",
              borderRadius: 10,
              background: "#f0fdfa",
              border: "1px solid #99f6e4",
              color: "#115e59",
              fontSize: 13,
            }}
          >
            <strong>How it works:</strong> Upload your Excel sheet (<code>.xlsx</code>). Using each
            row&apos;s <strong>Product Name</strong> and live web search, the app checks{" "}
            <strong>Product Manufacturer</strong> and packaging units.{" "}
            <strong>If sure an entry is wrong</strong>, it corrects it in a separate downloadable
            Excel sheet and highlights what changed. <strong>If unsure</strong>, it leaves your
            original value untouched.
          </div>

          {err && <div className="error-banner">{err}</div>}

          <div
            className={`dropzone ${dragActive ? "active" : ""}`}
            onClick={() => inputRef.current?.click()}
            onDragOver={(e) => {
              e.preventDefault();
              setDragActive(true);
            }}
            onDragLeave={() => setDragActive(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragActive(false);
              const f = e.dataTransfer.files?.[0];
              if (f) setSelectedFile(f);
            }}
          >
            <input
              ref={inputRef}
              type="file"
              accept=".xlsx,.xlsm"
              style={{ display: "none" }}
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) setSelectedFile(f);
                e.target.value = "";
              }}
            />
            <FileSpreadsheet size={28} color="#0f766e" />
            <div className="dropzone-title">
              {selectedFile
                ? `Selected: ${selectedFile.name}`
                : "Drop your Product Master .xlsx file here, or click to choose"}
            </div>
            <p className="dropzone-sub">
              Works with your Product Master template (Row 3 headers) or standard Row 1 Excel
              sheets.
            </p>
          </div>

          <div className="upload-options" style={{ gridTemplateColumns: "1fr auto" }}>
            <div className="field">
              <label>Verification AI Model</label>
              <select
                className="select"
                value={auditModel}
                onChange={(e) => setAuditModel(e.target.value)}
              >
                {models.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>
            <div className="field" style={{ justifyContent: "flex-end" }}>
              <button
                type="button"
                className="btn btn-primary"
                disabled={!selectedFile || uploading || job?.status === "running"}
                onClick={() => void handleStartAudit()}
              >
                <Sparkles size={15} />
                {uploading
                  ? "Starting Audit..."
                  : job?.status === "running"
                  ? `Auditing (${job.processed_rows}/${job.total_rows})...`
                  : "Verify & Correct Excel"}
              </button>
            </div>
          </div>
        </div>
      </section>

      {job && (
        <>
          <section className="stats-grid">
            <div className="stat-card">
              <div className="stat-label">Rows Checked</div>
              <div className="stat-value">
                {job.processed_rows} / {job.total_rows}
              </div>
            </div>
            <div className="stat-card">
              <div className="stat-label">Changed (Corrected)</div>
              <div className="stat-value" style={{ color: "#15803d" }}>
                {job.changed_count}
              </div>
            </div>
            <div className="stat-card">
              <div className="stat-label">Confirmed Correct</div>
              <div className="stat-value" style={{ color: "#0f766e" }}>
                {job.confirmed_count}
              </div>
            </div>
            <div className="stat-card warn">
              <div className="stat-label">Unsure (Kept As-Is)</div>
              <div className="stat-value" style={{ color: "#b45309" }}>
                {job.unsure_count}
              </div>
            </div>
          </section>

          <section className="card">
            <div className="toolbar">
              <div className="toolbar-left">
                <div className="filter-pills">
                  <button
                    className={`pill-btn ${filterStatus === "" ? "active" : ""}`}
                    onClick={() => setFilterStatus("")}
                  >
                    All ({job.rows.length})
                  </button>
                  <button
                    className={`pill-btn ${filterStatus === "changed" ? "active" : ""}`}
                    onClick={() =>
                      setFilterStatus((s) => (s === "changed" ? "" : "changed"))
                    }
                  >
                    Changed ({job.changed_count})
                  </button>
                  <button
                    className={`pill-btn ${filterStatus === "unsure" ? "active" : ""}`}
                    onClick={() =>
                      setFilterStatus((s) => (s === "unsure" ? "" : "unsure"))
                    }
                  >
                    Unsure — Kept As-Is ({job.unsure_count})
                  </button>
                  <button
                    className={`pill-btn ${filterStatus === "confirmed" ? "active" : ""}`}
                    onClick={() =>
                      setFilterStatus((s) => (s === "confirmed" ? "" : "confirmed"))
                    }
                  >
                    Confirmed ({job.confirmed_count})
                  </button>
                </div>
              </div>

              {job.status === "completed" && (
                <a className="btn btn-primary" href={getCorrectedExcelDownloadUrl(job.job_id)}>
                  <Download size={15} /> Download Corrected Excel (.xlsx)
                </a>
              )}
            </div>

            {job.status === "failed" && (
              <div className="error-banner" style={{ margin: 14 }}>
                Excel audit failed: {job.error || "Unknown error"}
              </div>
            )}

            <div className="table-wrap">
              <table className="product-table">
                <thead>
                  <tr>
                    <th className="th-green">Excel Row</th>
                    <th className="th-green">Product Name</th>
                    <th className="th-green">Original Manufacturer</th>
                    <th className="th-gold">Corrected Manufacturer</th>
                    <th className="th-green">Unit / Conversion Check</th>
                    <th className="th-gold">Status</th>
                    <th>Change Details / Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredRows.map((row) => (
                    <tr key={row.row_number}>
                      <td style={{ fontWeight: 700, textAlign: "center" }}>{row.row_number}</td>
                      <td style={{ fontWeight: 600 }}>{row.product_name}</td>
                      <td>{row.original_manufacturer || "—"}</td>
                      <td
                        style={{
                          fontWeight: 700,
                          background:
                            row.manufacturer_action === "changed" ? "#dcfce7" : undefined,
                          color: row.manufacturer_action === "changed" ? "#166534" : undefined,
                        }}
                      >
                        {row.corrected_manufacturer || "—"}
                      </td>
                      <td style={{ fontSize: 12 }}>
                        {row.corrected_purchase_unit !== row.original_purchase_unit && (
                          <div>
                            Purchase Unit: <s>{row.original_purchase_unit || "EMPTY"}</s> →{" "}
                            <strong>{row.corrected_purchase_unit}</strong>
                          </div>
                        )}
                        {row.corrected_conversion_setup !== row.original_conversion_setup && (
                          <div>
                            Conversion: <s>{row.original_conversion_setup || "EMPTY"}</s> →{" "}
                            <strong>{row.corrected_conversion_setup}</strong>
                          </div>
                        )}
                        {row.corrected_purchase_unit === row.original_purchase_unit &&
                          row.corrected_conversion_setup === row.original_conversion_setup && (
                            <span style={{ color: "#64748b" }}>No unit changes</span>
                          )}
                      </td>
                      <td>
                        {row.audit_status === "changed" ? (
                          <span className="badge badge-green">
                            CHANGED ({row.changed_fields.join(", ")})
                          </span>
                        ) : row.audit_status === "confirmed" ? (
                          <span className="badge badge-blue">CONFIRMED</span>
                        ) : (
                          <span className="badge badge-amber">UNSURE — KEPT AS IS</span>
                        )}
                      </td>
                      <td style={{ fontSize: 12, color: "#334155", maxWidth: 360 }}>
                        {row.reason}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </>
  );
}

export default App;
