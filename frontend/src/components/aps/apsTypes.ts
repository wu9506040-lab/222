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
  fjsp_network?: FjspRoutingNetwork;
  undo_stack?: UndoStackItem[];
  available_skus?: AvailableSkuItem[];
  smart_batching_summary?: SmartBatchingSummary;
  policy_targets?: {
    overtime_cost_per_hour?: number;
    night_shift_premium_ratio?: number;
    otd_target_pct?: number;
    bottleneck_load_warn_pct?: number;
  };
  regenerate_summary?: {
    mode: string;
    mode_label: string;
    cleared_manual_pins: number;
    synced_new_orders: number;
    otd_before: number;
    otd_after: number;
    load_before: number;
    load_after: number;
    before_kpi?: { otd_pct: number; load_pct: number; setup_cip_hours: number; bottleneck_line: string; bottleneck_load_pct: number; late_jobs: number; risk_jobs: number };
    after_kpi?: { otd_pct: number; load_pct: number; setup_cip_hours: number; bottleneck_line: string; bottleneck_load_pct: number; late_jobs: number; risk_jobs: number };
    changed_count?: number;
    no_change?: boolean;
    moved_mo_ids?: string[];
    frozen_preserved_count?: number;
    manual_preserved_mos?: string[];
    manual_adjusted_mos?: string[];
    version_tag?: string;
    headline?: string;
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

export interface ProofCheckItem {
  code: string;
  label: string;
  passed: boolean;
  severity: 'pass' | 'warn' | 'fail';
  detail: string;
}

export interface ProofInsertedMo {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  plan_qty: number;
  start_date: string;
  end_date: string;
  due_date: string;
  on_time: boolean;
  kitting_status: string;
}

export interface ProofMovedMo {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  from_line: string;
  to_line: string;
  from_start: string;
  to_start: string;
  from_end: string;
  to_end: string;
  due_date: string;
  became_late: boolean;
  reason: string;
}

export interface ProofCounterfactual {
  option_id: string;
  label: string;
  selected: boolean;
  cost_impact_yuan: number;
  affected_orders: number;
  due_impact: string;
  conclusion: string;
}

export interface ProofShadowPrice {
  bottleneck_line: string;
  bottleneck_line_name: string;
  gap_hours: number;
  overtime_yuan_per_hour: number;
  est_overtime_cost_yuan: number;
  explanation: string;
}

export interface ProofKpiDelta {
  otd_before: number;
  otd_after: number;
  otd_delta: number;
  load_before: number;
  load_after: number;
  load_delta: number;
  setup_before: number;
  setup_after: number;
  setup_delta: number;
  late_jobs_before: number;
  late_jobs_after: number;
  total_jobs_before: number;
  total_jobs_after: number;
}

export interface ScheduleProofPack {
  mode: 'simulate' | 'commit';
  verdict: 'feasible_verified' | 'feasible_with_risk' | 'infeasible_blocked';
  verdict_label: string;
  summary: string;
  input_snapshot: {
    sku_id: string;
    sku_name: string;
    qty: number;
    due_date: string;
    line_code: string;
    line_name: string;
    net_rate: number;
    need_hours: number;
    free_hours: number;
    gap_hours: number;
    compatible_alt_lines: Array<{
      line_code: string;
      line_name: string;
      factory_code: string;
      effective_rate: number;
      est_hours: number;
    }>;
    active_downtimes: Array<{
      id: number;
      line_code: string;
      down_type: string;
      start_date: string;
      end_date: string;
      impact_h: number;
      reason: string;
    }>;
    kitting_status: string;
    shortage_detail: string;
  };
  before_after_diff: {
    kpi_delta: ProofKpiDelta;
    inserted_mos: ProofInsertedMo[];
    moved_mos: ProofMovedMo[];
    unchanged_frozen_count: number;
  };
  feasibility_certificate: ProofCheckItem[];
  counterfactuals: ProofCounterfactual[];
  shadow_price: ProofShadowPrice;
}

export interface ImpactNotice {
  title: string;
  items: { mo_id: string; sku_name: string; line_code?: string; detail: string; became_late?: boolean }[];
  proofPack?: ScheduleProofPack;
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

export interface VisualSegment {
  leftPct: number;
  widthPct: number;
}

export interface ElasticCipPreview {
  leftPct: number;
  widthPct: number;
  hours: number;
  label: string;
  kind: 'zero' | 'light' | 'cip';
}

export interface RippledJobPreview {
  moId: string;
  leftPct: number;
  widthPct: number;
  startHour: number;
  deltaHours: number;
  segments: VisualSegment[];
}

export interface LiveRippleResult {
  lineCode: string;
  date: string;
  dayIdx: number;
  startHour: number;
  clockStart: string;
  clockEnd: string;
  gapHours: number | null;
  leftPct: number;
  widthPct: number;
  dragSegments: VisualSegment[];
  elasticCip: ElasticCipPreview;
  isForbidden: boolean;
  forbiddenReason: string;
  rippledJobs: Record<string, RippledJobPreview>;
  rippleCount: number;
}

export interface SmartBatchingAbsorption {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  original_qty: number;
  scheduled_qty: number;
  absorbed_qty: number;
  ddmrp_zone: string;
  reason: string;
}

export interface SmartBatchingSplit {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  original_qty: number;
  primary_qty: number;
  split_qty: number;
  min_split_guard: number;
  merge_into_next_campaign?: boolean;
  reason: string;
}

export interface SmartBatchingCampaign {
  campaign_id: string;
  process_code: string;
  process_name: string;
  target_line_code: string;
  target_line_name: string;
  mo_ids: string[];
  sku_names: string[];
  combined_qty: number;
  line_daily_cap: number;
  saved_setup_hours: number;
  net_gain_hours: number;
  summary: string;
}

export interface SmartBatchingSummary {
  enabled_flags?: {
    enable_dynamic_lot_split: boolean;
    enable_green_buffer_absorption: boolean;
    enable_cross_line_campaign: boolean;
    min_split_qty_cases: number;
  };
  buffer_absorptions: SmartBatchingAbsorption[];
  lot_splits: SmartBatchingSplit[];
  cross_line_campaigns: SmartBatchingCampaign[];
  counts: {
    absorbed_count: number;
    absorbed_qty_total: number;
    split_count: number;
    campaign_count: number;
    saved_setup_hours: number;
  };
}

export interface AltBomUnlockOption {
  mo_id: string;
  sku_id?: string;
  sku_name: string;
  plan_qty?: number;
  primary_material_id: string;
  primary_material_name: string;
  alt_material_id: string;
  alt_material_name: string;
  unit_cost_delta_yuan?: number;
  total_cost_delta_yuan: number;
  unlock_status: string;
  quality_note?: string;
}

export interface AltBomAppliedApproval {
  mo_id: string;
  sku_name: string;
  primary_material_name: string;
  alt_material_name: string;
  extra_cost_yuan: number;
  actor: string;
  applied_at: string;
}

export interface FoodEconData {
  alt_bom?: {
    unlockable_count?: number;
    total_extra_cost_yuan?: number;
    options?: AltBomUnlockOption[];
    applied_approvals?: AltBomAppliedApproval[];
  };
  tou_energy?: {
    tariff_yuan_per_kwh?: { valley: number; flat: number; peak: number };
    high_energy_lines?: string[];
    valley_shifted_jobs?: number;
    high_energy_total_kwh?: number;
    valley_shifted_kwh?: number;
    estimated_weekly_saving_yuan?: number;
    summary_note?: string;
  };
}

export interface FjspAltLine {
  line_code: string;
  line_name: string;
  eff_factor: number;
  net_rate: number;
  is_primary: boolean;
}

export interface FjspWorkCenterLine {
  line_code: string;
  line_name: string;
  priority: number;
  is_primary: boolean;
  eff_factor: number;
  scheduled_hours: number;
  available_hours: number;
  load_pct: number;
  job_count: number;
}

export interface FjspSharedSku {
  sku_id: string;
  sku_name: string;
  mo_count: number;
  total_qty: number;
  total_hours: number;
  lines_used: string[];
}

export interface FjspWorkCenter {
  process_code: string;
  process_name: string;
  category: string;
  lines: FjspWorkCenterLine[];
  shared_skus: FjspSharedSku[];
  line_count: number;
  sku_count: number;
  total_jobs: number;
  total_hours: number;
  total_available_hours: number;
  avg_load_pct: number;
  is_bottleneck: boolean;
}

export interface FjspOperationBar {
  op_seq: number;
  op_name: string;
  process_code: string;
  process_name: string;
  line_code: string;
  line_name: string;
  alt_lines: FjspAltLine[];
  duration_hours: number;
  wait_after_hours: number;
  max_wait_hours: number;
  axis_start_hour: number;
  axis_end_hour: number;
  start_clock: string;
  end_clock: string;
  transfer_batch_ratio: number;
  transfer_overlap_hours: number;
  precedence_type: string;
}

export interface FjspMoChain {
  mo_id: string;
  line_code: string;
  line_name: string;
  plan_qty: number;
  plan_hours: number;
  setup_hours: number;
  start_date: string;
  end_date: string;
  due_date: string;
  on_time: boolean;
  status: string;
  is_frozen: boolean;
  overlap_ratio: number;
  axis_start_hour: number;
  axis_end_hour: number;
  operations: FjspOperationBar[];
}

export interface FjspBomUpstreamMo {
  mo_id: string;
  line_code: string;
  line_name: string;
  start_date: string;
  end_date: string;
  axis_start_hour: number;
  axis_end_hour: number;
  duration_hours: number;
  plan_qty: number;
  status: string;
}

export interface FjspBomUpstream {
  semi_sku_id: string;
  semi_sku_name: string;
  min_lag_hours: number;
  max_lag_hours: number;
  transfer_batch_ratio: number;
  stage_note: string;
  upstream_mos: FjspBomUpstreamMo[];
}

export interface FjspBomMaterial {
  material_id: string;
  material_name: string;
  unit: string;
  usage_per_unit: number;
  total_need: number;
  on_hand: number;
  in_transit: number;
  gap_qty: number;
  stage_name: string;
  eta_date: string;
}

export interface FjspOrderNetwork {
  sku_id: string;
  sku_name: string;
  category: string;
  total_qty: number;
  total_hours: number;
  mo_count: number;
  lines_used: string[];
  processes_used: string[];
  has_multi_op: boolean;
  has_multi_level_bom: boolean;
  demand_source: string;
  real_order_qty: number;
  forecast_qty: number;
  envelope_start_hour: number;
  envelope_end_hour: number;
  bom_upstream: FjspBomUpstream[];
  bom_materials: FjspBomMaterial[];
  mo_chains: FjspMoChain[];
}

export interface FjspSkuProcessEntry {
  process_code: string;
  process_name: string;
  op_seq: number;
  op_name: string;
  primary_line: string;
  alt_lines: FjspAltLine[];
}

export interface FjspSkuProcessMatrixRow {
  sku_id: string;
  sku_name: string;
  category: string;
  main_line: string;
  processes: FjspSkuProcessEntry[];
  process_count: number;
  compatible_line_count: number;
  has_multi_level_bom: boolean;
}

export interface FjspPeggingLink {
  id: string;
  from_mo_id: string;
  from_sku_id: string;
  from_line: string;
  from_end_hour: number;
  to_mo_id: string;
  to_sku_id: string;
  to_line: string;
  to_start_hour: number;
  link_type: string;
  min_lag_hours: number;
  transfer_batch_ratio: number;
  label: string;
}

export interface FjspDivergentBranch {
  sku_id: string;
  sku_name: string;
  category: string;
  main_line: string;
  lines_used: string[];
  min_lag_hours: number;
  max_lag_hours: number;
  transfer_batch_ratio: number;
  stage_note: string;
  mo_ids: string[];
  mo_count: number;
}

export interface FjspDivergentGroup {
  semi_sku_id: string;
  semi_sku_name: string;
  category: string;
  upstream_line_code: string;
  upstream_mo_ids: string[];
  branch_count: number;
  downstream_branches: FjspDivergentBranch[];
}

export interface FjspConvergentInput {
  semi_sku_id: string;
  semi_sku_name: string;
  main_line: string;
  min_lag_hours: number;
  max_lag_hours: number;
  transfer_batch_ratio: number;
  stage_note: string;
  mo_ids: string[];
  mo_count: number;
  is_critical_path: boolean;
}

export interface FjspConvergentGroup {
  fg_sku_id: string;
  fg_sku_name: string;
  category: string;
  downstream_line_code: string;
  downstream_mo_ids: string[];
  downstream_mo_count: number;
  upstream_count: number;
  upstream_inputs: FjspConvergentInput[];
}

export interface FjspRoutingNetwork {
  summary: {
    work_center_count: number;
    multi_op_sku_count: number;
    multi_level_bom_sku_count: number;
    shared_process_sku_count: number;
    divergent_group_count?: number;
    convergent_group_count?: number;
    total_pegging_links: number;
    total_op_bars: number;
    horizon_days: number;
    hours_per_day: number;
  };
  divergent_groups?: FjspDivergentGroup[];
  convergent_groups?: FjspConvergentGroup[];
  work_centers: FjspWorkCenter[];
  sku_process_matrix: FjspSkuProcessMatrixRow[];
  order_networks: FjspOrderNetwork[];
  pegging_links: FjspPeggingLink[];
  mo_network_map: Record<string, string[]>;
}
