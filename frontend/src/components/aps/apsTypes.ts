import type {
  ApsJob,
  AvailableSkuItem,
  DailyCalendarCell,
  DayLabel,
  LineLoad,
  SkuLineRateEntry,
  SkuLineRowMeta,
  TimelineBlock,
  UndoStackItem,
} from '../ApsInterventionModals';

export interface LineCapacityItem {
  line_code: string;
  line_name: string;
  factory_code: string;
  category: string;
  hours_per_day: number;
  workdays_per_wk: number;
  net_rate: number;
  daily_capacity_cases: number;
}

export interface DonorCandidate {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_name: string;
  due_date: string;
  plan_qty: number;
}

export interface TrafficMeta {
  check_status: 'green' | 'red' | 'yellow_override';
  check_issues: string[];
  replenish_warning: string;
  override_reason: string;
  donor_candidates: DonorCandidate[];
}

export interface AiRecommendation {
  id: string;
  tag: string;
  level: string;
  title: string;
  impact: string;
  scenario_prompt: string;
  line_code?: string;
  line_name?: string;
  target_mo_ids?: string[];
  before_after?: { label: string; before: string; after: string }[];
  ops?: { op_type: string; payload: Record<string, unknown> }[];
}

export interface BomEtaEntry {
  material_id: string;
  material_name: string;
  in_transit: number;
  eta_date: string;
  unit: string;
  status: string;
}

export interface ApsPlan {
  plan_id: string;
  items: ApsJob[];
  line_summary: LineLoad[];
  cleaning_blocks?: TimelineBlock[];
  maint_blocks?: TimelineBlock[];
  otd_pct: number;
  total_jobs: number;
  late_jobs: number;
  shortage_jobs?: number;
  overflow_jobs?: number;
  load_pct: number;
  setup_hours: number;
  cip_hours?: number;
  overtime_cost?: number;
  daily_shift_extra_cost?: number;
  overloaded_days_count?: number;
  enterprise_constraints?: {
    load_profile?: { mode?: string };
  };
}

export interface ApsPolicyUi {
  aps_edit_mode: 'strict_sandbox' | 'protected_with_override' | 'direct_edit';
  freeze_mode?: 'fixed_days' | 'order_status' | 'hybrid';
  allow_freeze_gap_insert?: boolean;
  sandbox_auto_navigate_aps: boolean;
  default_regenerate_mode: 'keep_locked' | 'clear_manual' | 'sync_demand_full';
  enable_ss_borrow_pool: boolean;
  changeover_mode: 'allergen_cip' | 'color_scent_clean' | 'mold_tooling' | 'none';
  hold_stage_label: string;
  primary_unit: string;
  template_name: string;
}

export interface RegeneratePreview {
  factory: string;
  horizon_days: number;
  total_jobs: number;
  frozen_count: number;
  locked_count: number;
  pinned_manual_count: number;
  shortage_wo_count: number;
  active_downtime_count: number;
  pending_net_demand_cases: number;
  pending_sku_count: number;
  line_selection_strategy: string;
  line_selection_label: string;
  total_available_hours: number;
  current_otd_pct: number;
  current_load_pct: number;
  current_overtime_cost: number;
}

export interface MaterialAlternateOption {
  material_id: string;
  alt_material_id: string;
  alt_material_name: string;
  priority?: number;
  conversion_ratio?: number;
  note?: string;
  alt_on_hand?: number;
}

export interface ApsOverviewV3 {
  plan_week: string;
  start_date: string;
  end_date?: string;
  horizon_days: number;
  material_alternates?: MaterialAlternateOption[];
  freeze_days: number;
  shadow_mode: boolean;
  policy_ui?: ApsPolicyUi;
  selected_plan_id: string;
  day_labels: DayLabel[];
  active_plan: ApsPlan;
  ai_recommendations: AiRecommendation[];
  effective_constraints?: {
    shift?: { hours_per_day?: number; start_hhmm?: string; end_hhmm?: string };
  };
  bottleneck_line?: { line_code: string; line_name: string; load_pct: number; risk_jobs: number } | null;
  kpi_whitebox?: {
    otd: { total_jobs: number; on_time: number; late: number; overflow: number; shortage: number; other?: number; formula: string; on_time_mo_ids?: string[]; late_mo_ids: string[]; overflow_mo_ids: string[]; shortage_mo_ids: string[]; other_mo_ids?: string[] };
    bottleneck: { line_code: string; line_name: string; load_pct: number; scheduled_hours: number; available_hours: number; risk_jobs: number; risk_mo_ids: string[]; selection_rule: string; lines: { line_code: string; line_name: string; load_pct: number; risk_jobs: number }[] };
    cost: { setup_hours: number; cip_hours: number; setup_cip_loss_yuan: number; changeover_cost_rate_yuan?: number; overtime_hours: number; overtime_cost_base_yuan: number; shift_extra_cost_yuan: number; overtime_cost_total_yuan: number };
    risk: { late: number; overflow: number; shortage: number; overloaded_days: number; total_risk: number };
  };
  cost_breakdown?: { setup_hours: number; cip_hours: number; setup_cip_loss_yuan: number; changeover_cost_rate_yuan?: number; overtime_hours: number; overtime_cost_base_yuan: number; shift_extra_cost_yuan: number; overtime_cost_total_yuan: number };
  line_risk_summary?: { line_code: string; line_name: string; load_pct: number; risk_jobs: number; late_jobs: number; overflow_jobs: number; shortage_jobs: number }[];
  bom_eta_map: Record<string, BomEtaEntry[]>;
  traffic_meta?: Record<string, TrafficMeta>;
  line_capacities?: LineCapacityItem[];
  sku_line_rates?: Record<string, SkuLineRateEntry>;
  sku_rows_by_line?: Record<string, SkuLineRowMeta[]>;
  daily_calendar_matrix?: Record<string, DailyCalendarCell[]>;
  undo_stack?: UndoStackItem[];
  available_skus?: AvailableSkuItem[];
  regenerate_summary?: {
    mode: string;
    mode_label: string;
    cleared_manual_pins: number;
    synced_new_orders: number;
    otd_before: number;
    otd_after: number;
    load_before: number;
    load_after: number;
    snapshot_id?: string;
  };
  sequence_summary?: {
    changeover_mode: string;
    mode_label: string;
    setup_before_hours: number;
    setup_after_hours: number;
    saved_hours: number;
    est_extra_cases: number;
    reordered_jobs: number;
    otd_before: number;
    otd_after: number;
    snapshot_id?: string;
  };
}

export interface MesSyncResult {
  mode: 'shadow' | 'live';
  synced: boolean;
  batch_no: string;
  frozen_count: number;
  message: string;
}

export interface ImpactNotice {
  title: string;
  items: { mo_id: string; sku_name: string; line_code?: string; detail: string; became_late?: boolean }[];
}

export type JobTone = 'locked' | 'normal' | 'late' | 'overflow' | 'shortage' | 'sim';

export interface PlacedBlock {
  key: string;
  kind: 'maint' | 'cip' | 'job';
  leftPct: number;
  widthPct: number;
  subLane: number;
  maint?: TimelineBlock;
  cip?: TimelineBlock;
  job?: ApsJob;
}

export interface LaneLayoutResult {
  blocks: PlacedBlock[];
  subLaneCount: number;
  trackHeight: number;
}

export interface RescueOption {
  option_id: string;
  title: string;
  feasible: boolean;
  hidden_for_shortage?: boolean;
  extra_cost_yuan: number;
  saved_hours: number;
  rescues_delay: boolean;
  summary: string;
  action_params: Record<string, unknown>;
}

export interface PeggingTraceData {
  found?: boolean;
  demand_pegging?: Record<string, unknown>;
  constraint_causes?: Array<{ category: string; severity: string; title: string; detail: string }>;
  rescue_options?: RescueOption[];
}
