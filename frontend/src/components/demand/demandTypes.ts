export interface DemandSkuRow {
  sku_id: string;
  sku_name: string;
  category: string;
  main_line: string;
  unit: string;
  status: string;
  demand_class: string;
  selected_model: string;
  hist_12w: number;
  baseline_12w: number;
  factor_12w: number;
  event_12w: number;
  current_12w: number;
  wape_baseline: number | null;
  wape_with_events: number | null;
  fva: number | null;
  pending_events: number;
  adopted_events: number;
  risk_level: string;
  risk_reason: string;
}

export interface DemandOverview {
  version: string;
  kpis: {
    baseline_wape: number;
    adjusted_wape: number | null;
    fva: number | null;
    fva_negative_skus: number;
    forecast_12w_total: number;
    event_impact_total: number;
    adopted_events: number;
    pending_events: number;
    intercepted_events: number;
  };
  skus: DemandSkuRow[];
}

export interface ScopeNode {
  id: string;
  label: string;
  sub_label?: string;
  level: string;
  wape: number | null;
  demand_class: string;
  qty: number;
  unit_price: number;
  pending_events: number;
  children: ScopeNode[];
}

export interface SeasonAnchor {
  tag: string;
  short: string;
  tone: 'peak' | 'trough';
  reason: string;
}

export interface ScopeData {
  version: string;
  tree: ScopeNode;
  nodes: Record<string, ScopeNode>;
  classes: Record<string, number>;
  flat_forecast: {
    week_start: string;
    sku_id: string;
    category: string;
    baseline_qty: number;
    factor_qty?: number;
    event_qty?: number;
    current_qty: number;
    ci_lower: number;
    ci_upper: number;
    yoy_qty?: number | null;
  }[];
  flat_history: { week_start: string; sku_id: string; category: string; actual_qty: number; restored_qty: number; stockout_days: number }[];
  season_anchors?: Record<string, SeasonAnchor>;
  yoy_shift_notes?: Record<string, string>;
  summary: {
    scope_label: string;
    forecast_8w_total: number;
    avg_price: number;
    wape_4w: number;
    bias_4w: number;
    bias_state: string;
    fva: number | null;
    pending_events: number;
    sku_count: number;
    anchor_week?: string;
    horizon_weeks?: number;
  };
  range_meta?: {
    start_date: string | null;
    end_date: string | null;
    active?: boolean;
    is_custom?: boolean;
    hist_weeks: string[];
    forecast_weeks: string[];
  };
}

export interface Activity {
  event_id: string;
  event_type: string;
  title?: string;
  sku_id: string;
  sku_name: string;
  start_week: string;
  end_week: string;
  total_impact: number;
  status: string;
  owner: string;
  reason: string;
  source: string;
  week_delta: number;
  delta_qty: number;
  included: boolean;
  ignored: boolean;
  weeks?: { week_start: string; week_end?: string; delta_qty: number }[];
}

export interface ConsensusPreview {
  version: string;
  week_start: string;
  auto_qty: number;
  baseline_qty: number;
  seasonal_qty: number;
  activity_qty: number;
  pullforward_qty: number;
  current_consensus_qty: number;
  proposed_consensus_qty: number;
  manual_adj_qty: number;
  delta_qty: number;
  delta_pct_vs_auto: number;
  frozen: boolean;
  freeze_weeks: string[];
  threshold_exceeded: boolean;
  warnings: string[];
}

export interface ConsensusLog {
  log_id: string;
  week_start: string;
  sku_id: string;
  before_mode: string;
  before_qty: number | null;
  auto_qty: number;
  after_qty: number;
  reason_code: string;
  reason_text: string;
  actor: string;
  created_at: string;
  reverted: boolean;
}

export interface Block {
  week_start: string;
  week_label: string;
  base_qty: number;
  seasonal_qty: number;
  activity_qty: number;
  manual_adj_qty?: number;
  pullforward_qty: number;
  consensus_qty: number;
  formula: string;
  formula_closed: boolean;
  activities: Activity[];
}

export interface MatrixRow {
  week_start: string;
  week_label: string;
  yoy_qty: number | null;
  baseline_qty: number;
  seasonal_qty?: number;
  activity_qty: number;
  manual_adj_qty?: number;
  pullforward_qty?: number;
  sales_target_qty: number;
  consensus_qty: number;
  aps_scheduled_qty?: number;
  supply_demand_gap?: number;
  fulfillment_rate_pct?: number;
  diff_qty: number;
  edited: boolean;
  closed: boolean;
}

export interface AnomalyFilterEntry {
  week_start: string;
  sku_id?: string;
  sku_name?: string;
  channel?: string;
  raw_qty: number;
  actual_qty: number;
  clean_adj: number;
  stockout_days: number;
  is_duplicate: boolean;
  quality_flag: string;
  anomaly_note: string;
}

export interface PromoSimResult {
  version: string;
  weeks: string[];
  lift_pct: number;
  extra_qty_per_sku: number;
  discount_rate: number;
  promo_cost_yuan: number;
  summary: {
    sku_count: number;
    base_qty: number;
    incremental_qty: number;
    after_qty: number;
    incremental_sales_revenue_yuan?: number;
    revenue_delta_yuan: number;
    gross_profit_delta_yuan: number;
    net_profit_delta_yuan: number;
    promo_roi: number;
    safety_stock_breach_count: number;
  };
  sku_impacts: {
    sku_id: string;
    sku_name: string;
    category: string;
    main_line: string;
    unit_price?: number;
    base_qty: number;
    delta_qty: number;
    after_qty: number;
    on_hand: number;
    safety_stock: number;
    projected_on_hand_after: number;
    dos_before: number;
    dos_after: number;
    breaches_safety_stock: boolean;
    sales_revenue_delta_yuan?: number;
    revenue_delta_yuan?: number;
    gp_delta_yuan: number;
  }[];
}

export interface Board {
  version: string;
  previous_version: string;
  weeks: string[];
  matrix: MatrixRow[];
  blocks: Block[];
  activities: Activity[];
  formula_closed: boolean;
  locked: boolean;
  reconciliation_summary?: {
    total_consensus_qty: number;
    total_baseline_qty?: number;
    total_seasonal_qty?: number;
    total_activity_qty?: number;
    total_manual_adj_qty?: number;
    total_aps_scheduled_qty: number;
    total_supply_gap: number;
    capacity_gap_units?: number;
    net_gap_after_prebuild?: number;
    prebuild_resolved_units?: number;
    fulfillment_rate_pct: number;
  };
  compare_version?: string;
  anomaly_filters?: AnomalyFilterEntry[];
  aps_feedback_by_sku?: Record<string, Record<string, number>>;
  aps_feedback_by_cat?: Record<string, Record<string, number>>;
  atp_feedback_by_sku?: Record<string, {
    sku_id?: string;
    sku_name?: string;
    latest_atp_date?: string;
    latest_finish_date?: string;
    earliest_due_date?: string;
    scheduled_mo_count?: number;
    late_mo_count?: number;
    blocked_mo_count?: number;
    atp_status?: string;
    on_time?: boolean;
  }>;
}

export interface SemiFinishedOrder {
  sfg_code?: string;
  semi_mo_id?: string;
  parent_sku_id: string;
  parent_sku_name: string;
  stage_name: string;
  planned_qty?: number;
  qty?: number;
  unit?: string;
  qc_hold_hours: number;
  due_date: string;
  line_code?: string;
  main_line?: string;
  kitting_status?: string;
}

export interface NetReqItem {
  sku_id: string;
  sku_name: string;
  category: string;
  main_line: string;
  source_week: string;
  gross_qty: number;
  available_inv: number;
  excluded_near_expiry_qty?: number;
  wip_and_transit_qty?: number;
  safety_stock_qty: number;
  ss_source?: 'model' | 'manual' | 'dynamic' | 'static';
  qms_blocked?: boolean;
  net_qty: number;
  planned_order_qty?: number;
  order_tier?: string;
  drp_transfer_hint?: string;
  kitting_status?: string;
  shortage_detail?: string;
  customer_due_date: string;
  latest_finish_date: string;
}

export interface NetReqSummary {
  version: string;
  safety_stock_days: number;
  transit_lead_days: number;
  total_net_qty: number;
  total_planned_order_qty?: number;
  total_excluded_near_expiry_qty?: number;
  formal_mo_count?: number;
  planned_order_count?: number;
  pending_order_count: number;
  items: NetReqItem[];
  pending_pool: NetReqItem[];
  semi_finished_orders?: SemiFinishedOrder[];
}

export interface SkuDetail {
  sku: { sku_id: string; sku_name: string; category: string; main_line: string; unit: string; status: string; demand_class?: string };
  history: { week_start: string; actual_qty: number | null; restored_qty: number | null; stockout_days: number }[];
  forecast: {
    week_start: string;
    baseline_qty: number;
    factor_qty: number;
    event_qty: number;
    current_qty: number;
    ci_lower: number;
    ci_upper: number;
  }[];
  model_selection: {
    selected_model: string;
    wape_baseline: number | null;
    wape_with_events: number | null;
    fva: number | null;
    selection_reason?: string;
  } | null;
  anomaly_filter_log?: AnomalyFilterEntry[];
}

export interface ChartPoint {
  key: string;
  label: string;
  phase: 'history' | 'forecast';
  actual: number | null;
  restored: number | null;
  baseline: number | null;
  consensus: number | null;
  band: [number, number] | null;
  upliftBand: [number, number] | null;
  dragBand: [number, number] | null;
  yoy: number | null;
  seasonAnchor: SeasonAnchor | null;
  yoyShiftNote: string;
  eventDelta: number;
  activityCount: number;
  activities: Activity[];
  bucketWeeks?: number;
  isPartial?: boolean;
}

export interface ForecastConfigData {
  total_skus_modeled: number;
  model_distribution: {
    model_name: string;
    sku_count: number;
    share_pct: number;
    avg_wape_pct: number;
    description: string;
    sample_skus: string[];
  }[];
  selection_method: string;
  active_factors: string[];
  preprocessing: {
    stockout_restore: boolean;
    outlier_3sigma: boolean;
    pullforward_ratio: number;
    ci_level: number;
    forced_model: string;
  };
  available_models: { value: string; label: string }[];
  cleaning_stats: {
    stockout_restored_records: number;
    duplicate_filtered_records: number;
    outlier_smoothed_records: number;
  };
}

export interface ActivityFormState {
  event_type: string;
  sku_id: string;
  start_week: string;
  end_week: string;
  pct: number;
  reason: string;
  auto_adopt: boolean;
}

export type Metric = 'qty' | 'amount';
export type TreeFilter = 'all' | 'exception' | 'highbias';
export type RollingWindow = 4 | 8 | 13 | 26 | 52;
