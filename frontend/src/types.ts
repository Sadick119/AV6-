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
