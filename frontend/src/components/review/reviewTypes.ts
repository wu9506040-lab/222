export interface PeriodicDeviationRow {
  sku_id: string;
  sku_name: string;
  category: string;
  plan_qty: number;
  actual_qty: number;
  variance_qty: number;
  variance_pct: number | null;
}

export interface PeriodicReviewPayload {
  period_type: 'week' | 'month';
  period_key: string;
  periods: string[];
  factory: string;
  forecast_version: string;
  summary: {
    plan_total: number;
    actual_total: number;
    variance_qty: number;
    attainment_pct: number | null;
    wape_pct: number | null;
    bias_pct: number | null;
    sku_count: number;
  };
  deviations: PeriodicDeviationRow[];
  corrective_actions: Array<{ logged_at: string; actor: string; action_type: string; target_obj: string; after_val: string }>;
}

export interface KpiBreakdownPayload {
  kpi_key: string;
  label: string;
  unit: string;
  headline_value: number | null;
  target_value: number;
  numerator: number;
  denominator: number;
  formula_note: string;
  constituents: Array<{
    id: string;
    name: string;
    group: string;
    plan_or_due: string;
    actual_or_end: string;
    qty: number;
    passed: boolean;
    status: string;
  }>;
  constituent_count: number;
  history: Array<{ period: string; value: number; target: number; source: string }>;
}

export interface ActualsFeedItem {
  key: string;
  label: string;
  table_name: string;
  row_count: number;
  latest_date: string;
  last_sync_at: string;
  last_job_id: string;
  quarantine_count: number;
  template_url: string;
}

export interface ActualsStatusPayload {
  as_of_date: string;
  total_quarantine: number;
  feeds: ActualsFeedItem[];
}

export interface IngestionCatalogItem {
  table_name: string;
  label: string;
  required_fields: string[];
  optional_fields: string[];
  sample_headers: string[];
  template_url: string;
}

export interface CsvValidationResult {
  valid: boolean;
  target_table: string;
  headers: string[];
  total_rows: number;
  valid_rows: number;
  error_rows: number;
  errors: Array<{ row_no: number; column: string; reason: string; raw_value: string }>;
}

export interface ExecutiveSlide {
  slide_no: number;
  title: string;
  subtitle: string;
  type: string;
  kpis?: Array<{ key: string; label: string; value: string; target: string }>;
  items?: Array<{ label: string; value: string; detail: string }>;
}

export interface ExecutiveReportPack {
  generated_at: string;
  as_of_date: string;
  enterprise_name: string;
  factory: string;
  period_key: string;
  kpis: Array<{ key: string; label: string; value: string; target: string }>;
  bottleneck_lines: Array<{ line_code: string; line_name: string; load_pct: number; scheduled_hours: number; available_hours: number }>;
  top_deviations: PeriodicDeviationRow[];
  slides: ExecutiveSlide[];
}
