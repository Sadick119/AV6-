export type StaffStatus = "pending" | "verified" | "needs_reshoot";
export type ConfidenceLevel = "high" | "medium" | "low";

export interface ProductRecord {
  id: number;
  photo_id: string;
  original_filename: string;
  image_url: string;
  batch_name: string;
  product_name: string;
  packaging_type: string;
  purchase_unit: string;
  conversion_setup: string;
  product_manufacturer: string;
  manufacturer_confident: boolean;
  manufacturer_confidence_note: string;
  product_quantity: string;
  staff_data: string;
  staff_status: StaffStatus;
  extra_details: string;
  overall_confidence: ConfidenceLevel;
  extraction_status: "extracting" | "extracted" | "failed" | "manual";
  extraction_error: string | null;
  model_used: string;
  created_at: string;
  updated_at: string;
}

export interface HealthInfo {
  status: string;
  gemini_configured: boolean;
  default_model: string;
  available_models: string[];
}

export interface ProductRecordUpdate {
  photo_id?: string;
  batch_name?: string;
  product_name?: string;
  packaging_type?: string;
  purchase_unit?: string;
  sync_purchase_unit?: boolean;
  conversion_setup?: string;
  product_manufacturer?: string;
  manufacturer_confident?: boolean;
  manufacturer_confidence_note?: string;
  product_quantity?: string;
  staff_data?: string;
  staff_status?: StaffStatus;
  extra_details?: string;
}

export type AuditStatus = "changed" | "confirmed" | "unsure";

export interface ExcelAuditRowResult {
  row_number: number;
  product_name: string;
  original_manufacturer: string;
  corrected_manufacturer: string;
  manufacturer_action: AuditStatus;
  original_packing_type: string;
  corrected_packing_type: string;
  original_purchase_unit: string;
  corrected_purchase_unit: string;
  original_conversion_setup: string;
  corrected_conversion_setup: string;
  original_quantity: string;
  corrected_quantity: string;
  changed_fields: string[];
  audit_status: AuditStatus;
  reason: string;
}

export interface ExcelAuditJob {
  job_id: string;
  filename: string;
  sheet_name: string;
  status: "running" | "completed" | "failed";
  total_rows: number;
  processed_rows: number;
  changed_count: number;
  confirmed_count: number;
  unsure_count: number;
  error: string | null;
  rows: ExcelAuditRowResult[];
}
