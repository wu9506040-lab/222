export interface DayLabel {
  label: string;
  date: string;
  is_weekend: boolean;
}

export interface StageSegment {
  step_no: number;
  stage_name: string;
  tone: 'prep' | 'qc' | 'pack' | string;
  hours: number;
  start_pct: number;
  width_pct: number;
}

export interface ApsJob {
  family_id?: string;
  family_name?: string;
  family_color?: string;
  allergen_tag?: string;
  bom_version_locked?: string;
  fefo_blocked_qty?: number;
  cip_queue_wait_h?: number;
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  factory_code?: string;
  plan_qty: number;
  plan_hours: number;
  setup_hours: number;
  setup_type?: string;
  net_rate?: number;
  is_frozen: boolean;
  freeze_broken_by_downtime?: boolean;
  locked?: boolean;
  is_locked?: boolean;
  pinned_start_hour?: number | null;
  stage_label?: string;
  process_code?: string;
  process_name?: string;
  op_name?: string;
  item_type?: 'finished' | 'semi_finished' | string;
  upstream_sfg_name?: string;
  order_level?: string;
  order_type?: string;
  station_slot?: number;
  overlap_ratio?: number;
  stage_segments?: StageSegment[];
  ss_borrow_qty?: number;
  ss_replenish_date?: string;
  partial_deliver_qty?: number;
  backorder_qty?: number;
  manual_override_note?: string;
  conflict_reasons?: string[];
  start_day: number | null;
  end_day?: number | null;
  start_hour: number;
  axis_hours_per_day?: number;
  axis_start_hour: number | null;
  axis_end_hour?: number | null;
  duration_hours: number;
  start_date: string;
  end_date?: string;
  due_date: string;
  due_hour: number;
  due_margin_hours?: number | null;
  kitting_status: string;
  shortage_detail: string;
  on_time: boolean;
  status: string;
  allowed_lines: string[];
  changeover_rule?: string;
  reason?: string;
  is_sandbox_new?: boolean;
  is_sandbox_modified?: boolean;
  sandbox_note?: string;
  check_status?: 'green' | 'red' | 'yellow_override';
  check_issues?: string[];
  replenish_warning?: string;
  override_reason?: string;
  overtime_hours_added?: number;
  root_cause_type?: string;
  root_cause_detail?: string;
  clock_start?: string;
  clock_end?: string;
  prev_mo_id?: string;
  prev_sku_name?: string;
  next_mo_id?: string;
  next_sku_name?: string;
  continuation_from_prev_day?: boolean;
  sellout_days_est?: number;
  overproduction_expiry_risk?: boolean;
  route_operations?: { op_seq: number; op_name: string; duration_hours: number; wait_after_hours: number; is_hard_wait: boolean; resource: string; start_offset_h?: number }[];
  route_source?: string;
  cooling_hold_hours?: number;
  qa_hold_hours?: number;
  hard_wait_hours?: number;
  staff_count?: number;
  mold_count?: number;
  equipment?: string;
  shift_plan?: string;
  bom_losses?: { material_id: string; material_name: string; unit: string; usage_per_unit: number; scrap_rate_pct: number; standard_need: number; need_with_loss: number; on_hand: number; in_transit: number; gap_qty: number; eta_date: string; supplier: string }[];
  bom_loss_total_qty?: number;
  pegging?: {
    demand_source: string;
    orders: { order_id: string; customer: string; channel: string; qty: number; due_date: string; priority: string; order_type: string }[];
    order_qty_sum: number;
    forecast_fill_qty: number;
    forecast_ratio_pct: number;
    downstream: string;
    semi_finished: { upstream_mo_id: string; upstream_sku: string; upstream_line: string; upstream_end: string; link_type: string } | null;
  };
}

export interface LineLoad {
  oee_pct?: number;
  oee_availability?: number;
  oee_performance?: number;
  oee_quality?: number;
  oee_effective_hours?: number;
  load_denominator_label?: string;
  cip_queue_hours?: number;
  line_code: string;
  line_name: string;
  factory_code?: string;
  category?: string;
  primary_process_code?: string;
  primary_process_name?: string;
  supported_processes?: string[];
  continuous_ops?: boolean;
  rest_weekday?: number;
  parallel_stations?: number;
  load_pct: number;
  scheduled_hours: number;
  available_hours: number;
  job_count: number;
  overflow_count?: number;
  shortage_count?: number;
}

export interface TimelineBlock {
  confirm_stage?: string;
  id?: number;
  line_code: string;
  start_date?: string;
  end_date?: string;
  start_hour: number;
  hours: number;
  impact_h?: number;
  type: string;
  event_category?: 'PM' | 'BD' | 'PdM';
  status?: 'active' | 'recovered' | 'degraded' | 'converted';
  degraded_speed_pct?: number;
  source?: string;
  label: string;
  rule?: string;
  mo_id?: string;
  sku_name?: string;
  down_type?: string;
}

export interface DailyTimeSlice {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  kind: 'run' | 'setup' | 'cip' | 'downtime';
  start_hour: number;
  end_hour: number;
  start_clock: string;
  end_clock: string;
  hours: number;
  qty: number;
  station_slot: number;
  setup_type?: string;
}

export interface DailyCalendarCell {
  day_idx: number;
  plan_date: string;
  shift_mode: string;
  is_custom: boolean;
  is_off: boolean;
  base_hours: number;
  overtime_hours: number;
  downtime_hours: number;
  cap_hours: number;
  used_hours: number;
  used_qty: number;
  sku_count: number;
  load_pct: number;
  is_overloaded: boolean;
  slices?: DailyTimeSlice[];
}

export interface SkuLineRowMeta {
  sku_id: string;
  sku_name: string;
  line_code: string;
  net_rate: number;
  eff_factor: number;
  is_primary: boolean;
  job_count: number;
  total_qty: number;
  total_hours: number;
}

export interface SkuLineRateEntry {
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  net_rate: number;
  eff_factor: number;
  is_primary: boolean;
  daily_capacity_cases: number;
  is_custom: boolean;
}

export interface UndoStackItem {
  snapshot_id: string;
  action_label: string;
  target_ref: string;
  actor: string;
  created_at: string;
}

export interface AvailableSkuItem {
  sku_id: string;
  sku_name: string;
  main_line: string;
  category: string;
  unit: string;
}

export interface DailyPlanRow {
  plan_date: string;
  day_label: string;
  workshop_name: string;
  line_code: string;
  line_name: string;
  shift_label: string;
  day_cap_hours: number;
  day_load_pct: number;
  mo_id: string;
  sku_id: string;
  sku_name: string;
  daily_qty: number;
  daily_hours: number;
  net_rate: number;
  setup_note: string;
  due_date: string;
  is_frozen: boolean;
  check_status: string;
}

export interface DispatchRow {
  mo_id: string;
  factory_code: string;
  workshop_name: string;
  line_code: string;
  line_name: string;
  start_date: string;
  due_date: string;
  sku_id: string;
  sku_name: string;
  plan_qty: number;
  plan_hours: number;
  is_frozen: boolean;
  check_status: string;
}

export interface PickingRow {
  mo_id: string;
  line_name: string;
  start_date: string;
  sku_id: string;
  sku_name: string;
  stage_name?: string;
  material_id: string;
  material_name: string;
  required_qty: number;
  unit: string;
  on_hand: number;
  status: string;
}

export interface ExpediteAlternateRow {
  mo_id?: string;
  sku_id?: string;
  sku_name?: string;
  line_name?: string;
  due_date?: string;
  supplier?: string;
  material_id: string;
  material_name: string;
  required_qty?: number;
  on_hand?: number;
  in_transit?: number;
  shortage_gap?: number;
  shortage_qty?: number;
  unit: string;
  current_eta?: string;
  eta_date?: string;
  impacted_mos?: string[];
  has_alternate?: boolean;
  alt_material_id?: string;
  alt_material_name?: string;
  alt_enabled?: boolean;
  recommended_action?: string;
  action_suggestion?: string;
}

export interface DispatchSheetData {
  factory: string;
  target_date: string;
  line_code?: string;
  available_dates: string[];
  available_lines?: { line_code: string; line_name: string }[];
  summary: {
    total_orders: number;
    total_daily_rows?: number;
    total_qty: number;
    total_hours: number;
    total_materials: number;
    expedite_count?: number;
  };
  daily_plan_rows?: DailyPlanRow[];
  dispatch_rows: DispatchRow[];
  picking_rows: PickingRow[];
  expedite_and_alternate_rows?: ExpediteAlternateRow[];
  abnormal_items?: {
    mo_id: string;
    sku_id: string;
    sku_name: string;
    line_code: string;
    due_date: string;
    status: string;
    root_cause_type: string;
    root_cause_detail: string;
  }[];
}

export interface ShortageChannelRow {
  channel_name: string;
  priority_rank: number;
  share_pct: number;
  demand_qty: number;
  allocated_qty: number;
  shortage_qty: number;
  fill_rate_pct: number;
  status: string;
}

export interface ShortageSkuItem {
  sku_id: string;
  sku_name: string;
  category: string;
  main_line: string;
  demand_qty: number;
  supply_qty: number;
  shortage_qty: number;
  fill_rate_pct: number;
  channels: ShortageChannelRow[];
}

export interface ShortageAllocationBoard {
  factory: string;
  weeks: string[];
  shortage_sku_count: number;
  total_shortage_qty: number;
  items: ShortageSkuItem[];
}

export const SHIFT_PRESETS: { value: string; label: string; base: number; ot: number; off: boolean }[] = [
  { value: 'day_only', label: '仅白班 · 停晚班（08:00–20:00 · 12h）', base: 12, ot: 0, off: false },
  { value: 'two_shift', label: '白+晚两班倒（12h+12h · 24h）', base: 24, ot: 0, off: false },
  { value: 'day_plus_half_night', label: '白班 + 半晚班（08:00–02:00 · 18h）', base: 18, ot: 0, off: false },
  { value: 'shutdown', label: '全天停线 / 轮休（0h）', base: 0, ot: 0, off: true },
];

export const REST_WD_OPTIONS: { value: number; label: string }[] = [
  { value: -1, label: '人休机不停（四班三倒 · 7天连轴无休）' },
  { value: 6, label: '单线周日公休（6天/周）' },
  { value: 2, label: '单线周三错峰轮休（周日照常开班）' },
  { value: 1, label: '单线周二错峰轮休（周日照常开班）' },
  { value: 5, label: '单线周六错峰轮休（周日照常开班）' },
];

export interface SafetyStockBalanceCandidate {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  line_load_pct: number;
  start_date: string;
  due_date: string;
  on_time: boolean;
  plan_qty: number;
  net_rate: number;
  on_hand_qty: number;
  daily_demand: number;
  safety_stock_qty: number;
  redline_qty: number;
  max_borrowable_qty: number;
  suggested_borrow_qty: number;
  current_ss_borrow_qty: number;
  suggested_replenish_date: string;
  is_tight: boolean;
}

export interface SafetyStockBorrowRecord {
  borrow_id: string;
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  plan_date: string;
  demand_qty: number;
  scheduled_prod_qty: number;
  borrowed_ss_qty: number;
  remaining_ss_qty: number;
  remaining_dos_days: number;
  replenish_date: string;
  replenish_mo_id: string;
  actor: string;
  reason: string;
  status: string;
  created_at: string;
}

export interface SafetyStockBalanceBoard {
  safety_stock_days: number;
  available_replenish_dates: string[];
  candidates: SafetyStockBalanceCandidate[];
  active_borrows: SafetyStockBorrowRecord[];
}
