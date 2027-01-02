import { apiGet } from '../api/client';

export interface V2PlanningWindow {
  snapshot_date: string;
  plan_start: string;
  plan_end: string;
  history_start?: string;
  history_end?: string;
}

export interface V2DictionaryTerm {
  term_code: string;
  display_name_zh: string;
  term_category?: string;
  plain_explanation_zh?: string;
  formula_expression?: string | null;
  formula_inputs_json?: Record<string, unknown> | null;
  preview_30d_impact_json?: Record<string, unknown> | null;
  version_no?: number;
  effective_from?: string;
  status?: string;
  updated_by?: string;
  updated_at?: string;
}

export interface V2ExperienceRule {
  rule_code: string;
  title_zh: string;
  raw_nl_text?: string;
  constraint_strength: string;
  priority_weight: number;
  scope_json?: Record<string, unknown>;
  compiled_dsl_json?: Record<string, unknown>;
  conflict_check_status: string;
  conflict_detail_json?: Record<string, unknown> | null;
  status: string;
  hit_count?: number;
  approved_by?: string | null;
  effective_status?: string;
  created_by?: string;
  created_at?: string;
  updated_at?: string;
}

export interface V2PlanKpis {
  otif_rate: number;
  inventory_dos_total?: number;
  inventory_dos_days_total?: number;
  changeover_count: number;
  changeover_minutes: number;
  overtime_hours: number;
  changed_work_orders: number;
  shortage_qty: number;
  ending_fg_inventory: number;
  profit_amount_nullable: null;
  capacity_violation_days?: number;
  moq_violations?: number;
  conservation_max_error?: number;
  total_gross_requirement?: number;
  total_due_qty?: number;
  deferred_orders?: string[];
  rejected_batch_allocs?: number;
  hard_constraints?: string;
}

export interface V2Financials {
  profit_mode: string;
  /** 控制面是否配置了任一作业成本单价（加班/换型/缺货违约）；false 时禁止把 0 元当成真实成本。 */
  cost_rates_configured?: boolean;
  estimated_net_profit: number | null;
  profit_delta: number | null;
  operational_cost_delta: number;
  operational_cost?: number;
  overtime_cost?: number;
  changeover_cost?: number;
  shortage_penalty_cost?: number;
  gross_margin_total?: number | null;
  missing_margin_items?: string[];
  params?: {
    overtime_cost_per_hour: number;
    changeover_cost_per_event: number;
    shortage_penalty_per_unit: number;
  };
}

export interface V2AppliedRule {
  rule_code: string;
  constraint_strength: string;
  priority_weight: number;
  dsl_type?: string;
  hit?: boolean;
  penalty?: number;
  effect?: string;
  category_switch_count?: number;
  deferred_qty?: number;
  affected_orders?: string[];
}

export interface V2FiveMOneE {
  人_labor?: {
    available_hours?: number | null;
    on_duty_headcount?: number | null;
    max_overtime_hours?: number | null;
    planned_overtime_hours?: number;
    overtime_exceeded?: boolean;
  };
  机_machine?: {
    derating_factor_default?: number;
    derating_factor_by_line?: Record<string, number>;
    derated_lines?: Record<string, number>;
    capacity_violation_days?: number;
  };
  料_material?: {
    bom_levels?: number;
    expired_blocked_qty?: number;
    shortage_kg?: number;
    fefo_enabled?: boolean;
  };
  法_method?: {
    moq_violations?: number;
    changeover_standard_source?: string;
  };
  环_environment?: {
    env_windows?: V2EnvWindow[];
    reserved_slot?: boolean;
  };
  warnings?: string[];
}

export interface V2EnvWindow {
  line_code?: string;
  line?: string;
  start_date?: string;
  end_date?: string;
  date?: string;
  start?: string;
  end?: string;
  deduct_hours?: number;
  deduct?: number;
}

export interface V2DeratingImpact {
  capacity_ratio: number;
  derated_dates: string[];
  available_hours_by_date: Record<string, number>;
  net_available_hours_by_date: Record<string, number>;
  deferred_orders: string[];
}

export interface V2MaterialAllocation {
  wo_no: string;
  item_code: string;
  source_type: string;
  source_id: string;
  allocated_qty: number;
}

export interface V2WorkOrder {
  wo_no: string;
  line_code?: string;
  calendar_date?: string;
  shift_code?: string;
  item_code?: string;
  item_name?: string;
  base_uom?: string;
  qty?: number;
  rate_per_hour?: number;
  run_hours?: number | null;
  changeover_minutes?: number | null;
  changeover_hours?: number | null;
  total_hours?: number | null;
  linked_orders?: string[];
  linked_qty?: Record<string, number>;
  material_allocations?: V2MaterialAllocation[];
}

export interface V2WorkOrderPackage {
  schema_version?: string;
  package_id?: string;
  tenant_id?: string;
  factory_code?: string;
  plan_start?: string;
  plan_end?: string;
  plan_label?: string;
  standard_executable?: boolean;
  external_write_performed?: boolean;
  profit_amount_nullable?: null;
  profit_calculation_performed?: boolean;
  work_order_count: number;
  work_orders: V2WorkOrder[];
  kpis?: V2PlanKpis;
  financials?: V2Financials | null;
  applied_rules?: V2AppliedRule[];
  five_m_one_e_warnings?: string[];
  snapshot_id?: string;
  locked_at?: string;
  confirmed_by?: string;
  plan_type?: string;
  selected_plan_label?: string;
  source_snapshot_export?: boolean;
  exported_by?: string;
  event_type?: string | null;
  recommended_plan?: string | null;
  brief?: V2Brief;
  outage_window?: V2OutageWindow;
  status?: string;
}

export interface V2Brief {
  changed: string;
  before_after: string;
  impact: string;
  why: string;
}

export interface V2PlanData {
  label: 'A' | 'B' | 'C';
  name: string;
  hard_constraints: string;
  kpis: V2PlanKpis;
  brief: V2Brief;
  deferred_orders: string[];
  work_order_package: V2WorkOrderPackage;
  financials?: V2Financials;
  estimated_net_profit?: number | null;
  profit_delta?: number | null;
  operational_cost_delta?: number;
  profit_mode?: string;
  applied_rules?: V2AppliedRule[];
  soft_penalty_score?: number;
  soft_rule_hits?: string[];
  five_m_one_e?: V2FiveMOneE;
  five_m_one_e_warnings?: string[];
  unscheduled_qty?: number;
  capacity_shortage?: number;
  capacity_shortage_hours?: number;
  scheduling_suggestions?: string[];
  partial_fulfillment?: boolean;
  disruption_mode?: string | null;
  capacity_ratio?: number | null;
  outage_output_qty?: number | null;
  outage_window_load?: number | null;
  derating_impact?: V2DeratingImpact | null;
  no_affected_work_orders?: boolean | null;
  status?: string | null;
}

export interface V2ParsedEvent {
  event_type?: string;
  item_code?: string | null;
  line_code?: string | null;
  batch_or_order_no?: string | null;
  affected_qty?: number | null;
  due_date?: string | null;
  priority_level?: number | null;
  disruption_mode?: string | null;
  capacity_ratio?: number | null;
  raw_description?: string;
}

export interface V2OutageWindow {
  line_code: string;
  dates: string[];
  net_available_hours: number;
  overtime_cap_hours: number;
  disruption_mode?: string;
  capacity_ratio?: number;
}

export interface V2RejectedBatchDetail {
  qc_status: string;
  allocated_qty: number;
}

export interface V2InventoryEffect {
  usable_available_qty: number;
  qc_blocked_qty: number;
  total_on_hand_qty: number;
  expired_blocked_qty?: number;
}

export interface V2PreReplanBlocked {
  count: number;
  blocked_work_orders: string[];
  shortage_kg: number;
  allocation_assumption: string;
}

export interface V2InventorySurplusItem {
  item_code: string;
  required_qty: number;
  usable_available_qty: number;
  in_transit_qty: number;
  remaining_surplus_qty: number;
}

export interface V2ExceptionResult {
  event_type: string;
  parsed_event: V2ParsedEvent;
  window: V2PlanningWindow;
  plans: Record<'A' | 'B' | 'C', V2PlanData>;
  recommended_plan: 'A' | 'B' | 'C';
  all_plans_hard_constraints_ok: boolean;
  briefs_four_parts_complete: boolean;
  triggered_by: string;
  plan_window?: { plan_start: string; plan_end: string };
  outage_window?: V2OutageWindow;
  outage_window_output_and_load?: number;
  disruption_mode?: string;
  capacity_ratio?: number;
  no_affected_work_orders?: boolean;
  derating_impact?: V2DeratingImpact | null;
  rejected_batch?: Record<string, V2RejectedBatchDetail>;
  inventory_effect?: Record<string, V2InventoryEffect>;
  pre_replan_blocked?: V2PreReplanBlocked;
  status?: string;
  message?: string;
  inventory_surplus_report?: V2InventorySurplusItem[];
}

export interface V2SnapshotConfirmResult {
  snapshot_id: string;
  tenant_id: string;
  factory_code: string;
  plan_type: 'BASELINE' | 'EXCEPTION';
  plan_label: string;
  kpis: V2PlanKpis;
  work_order_count: number;
  work_order_package: V2WorkOrderPackage;
  confirmed_by: string;
  confirmed_at: string;
  locked: boolean;
  window?: V2PlanningWindow;
}

export interface V2StageDemandDeductionRow {
  date: string;
  forecast_qty: number;
  sales_order_qty: number;
  order_excess_over_forecast?: number;
  forecast_absorbed_by_orders?: number;
  effective_gross_requirement: number;
}

export interface V2StageSalesOrder {
  order_no: string;
  customer_code: string;
  due_date: string;
  open_qty: number;
  priority_level: number;
  is_rush_order: number;
  due_in_plan_window: boolean;
}

export interface V2StageDemandItem {
  item_code: string;
  item_name: string;
  base_uom: string;
  plan_mode: string;
  forecast_weight: number;
  forecast_daily: Record<string, number>;
  forecast_total: number;
  sales_orders: V2StageSalesOrder[];
  sales_order_daily: Record<string, number>;
  sales_order_open_total: number;
  effective_gross_daily: Record<string, number>;
  effective_gross_total: number;
  deduction_rule: string;
  daily_deduction: V2StageDemandDeductionRow[];
}

export interface V2Stage1DemandSources {
  rule_summary: string;
  by_item: Record<string, V2StageDemandItem>;
  summary: {
    forecast_total: number;
    sales_order_open_total: number;
    effective_gross_total: number;
    mts_items: string[];
    mto_items: string[];
  };
}

export interface V2StageNetRequirementRow {
  date: string;
  opening_available: number;
  safety_stock: number;
  in_transit_eta_arrivals: number;
  gross_requirement: number;
  net_requirement: number;
  planned_production: number;
  projected_ending_inventory: number;
  base_uom: string;
}

export interface V2StageNetRequirementItem {
  item_code: string;
  base_uom: string;
  safety_stock: number;
  total_gross_requirement: number;
  total_net_requirement: number;
  by_date: Record<string, V2StageNetRequirementRow>;
}

export interface V2Stage2NetRequirements {
  formula_ref: string;
  explanation: string;
  by_item: Record<string, V2StageNetRequirementItem>;
  raw_net_requirements: Record<string, number>;
}

export interface V2StageMpsRow {
  date: string;
  gross_requirement: number;
  planned_production: number;
  projected_ending_inventory: number;
  safety_stock: number;
  below_safety_stock: boolean;
}

export interface V2StageMpsItem {
  item_code: string;
  base_uom: string;
  daily_balance: Record<string, V2StageMpsRow>;
  total_planned_production: number;
  total_gross_requirement: number;
}

export interface V2StageMpsWeekly {
  week_start: string;
  planned_production_total: number;
  gross_requirement_total: number;
  ending_inventory_by_item: Record<string, number>;
}

export interface V2Stage3Mps {
  by_item: Record<string, V2StageMpsItem>;
  weekly_summary: V2StageMpsWeekly[];
  balance_equation: string;
}

export interface V2StageApsShift {
  shift_code: string;
  shift_hours: number;
  overtime_cap_hours: number;
}

export interface V2StageApsDay {
  line_code: string;
  calendar_date: string;
  shifts: V2StageApsShift[];
  work_orders: V2WorkOrder[];
  output_qty: number;
  load_hours: number;
  run_hours: number;
  net_available_hours: number;
  overtime_cap_hours: number;
  overtime_hours: number;
  capacity_utilization_rate: number;
  capacity_utilization_with_overtime: number;
  changeover_minutes: number;
  changeover_count: number;
  capacity_violation: boolean;
  derating_factor: number;
  env_deduct_hours: number;
}

export interface V2StageApsLine {
  line_code: string;
  line_name: string;
  by_date: Record<string, V2StageApsDay>;
  total_output_qty: number;
  total_load_hours: number;
  total_overtime_hours: number;
  capacity_violation_days: number;
}

export interface V2StageRoutingDetail {
  primary_line: string;
  alternate_lines: string[];
  std_rate_per_hour: number;
  std_changeover_minutes: number;
  min_order_qty: number;
  base_uom: string;
}

export interface V2StageRawKitting {
  allocations: V2MaterialAllocation[];
  shortage_by_item: Record<string, number>;
  total_shortage_kg: number;
  expired_blocked_qty: number;
  expired_skipped_allocations: Record<string, string | number>[];
  rejected_batch_allocs: number;
  kitting_shortage_by_item: Record<string, number>;
  bom_explosion: {
    levels?: Array<{
      level: number;
      parent_item: string;
      child_item: string;
      item_type: string;
      bom_path: string;
      gross_requirement: number;
      source_wo_count: number;
    }>;
    raw_net_requirements?: Record<string, number>;
    kitting_shortage_by_item?: Record<string, number>;
    kitting_shortage_total?: number;
    warnings?: string[];
  };
}

export interface V2Stage4Aps {
  by_line: Record<string, V2StageApsLine>;
  routing_and_method: Record<string, V2StageRoutingDetail>;
  raw_material_kitting: V2StageRawKitting;
  five_m_one_e: V2FiveMOneE;
  five_m_one_e_warnings: string[];
}

export interface V2PlanningStagesData {
  tenant_id: string;
  factory_code: string;
  window: V2PlanningWindow;
  plan_type: string;
  stages: {
    stage1_demand_sources: V2Stage1DemandSources;
    stage2_net_requirements: V2Stage2NetRequirements;
    stage3_mps: V2Stage3Mps;
    stage4_aps: V2Stage4Aps;
  };
  stage1_demand_sources: V2Stage1DemandSources;
  stage2_net_requirements: V2Stage2NetRequirements;
  stage3_mps: V2Stage3Mps;
  stage4_aps: V2Stage4Aps;
  five_m_one_e: V2FiveMOneE;
  five_m_one_e_warnings: string[];
  traceability: {
    generated_from: string;
    llm_used_for_numbers: boolean;
    plan_type: string;
    tenant_id: string;
    factory_code: string;
    window: V2PlanningWindow;
    work_order_count: number;
    kpi: V2PlanKpis;
    financials?: V2Financials | null;
    applied_rules: V2AppliedRule[];
    soft_penalty_score: number;
    out_of_window_orders: Array<{ order_no: string; due_date: string; open_qty: number; reason: string }>;
    ss_violations_count: number;
    hard_constraints?: string;
  };
  message?: string;
}

export interface V2AiExceptionDraft {
  event_type: 'RUSH_ORDER' | 'LINE_OUTAGE' | 'RM_QC_REJECT';
  line_code?: string | null;
  item_code?: string | null;
  batch_no?: string | null;
  order_no?: string | null;
  affected_qty?: number | null;
  due_date?: string | null;
  customer_code?: string | null;
  customer_tier?: string | null;
  priority_level?: number | null;
  outage_start_time?: string | null;
  outage_end_time?: string | null;
  raw_description?: string;
}

export interface V2AiParseResult {
  degraded: boolean;
  reason?: string;
  message?: string;
  model?: string;
  reference_date?: string;
  draft?: V2AiExceptionDraft | null;
  missing_fields?: string[];
  ready?: boolean;
  persisted?: boolean;
  requires_confirmation?: boolean;
  requested_by?: string;
  constraint_note?: string;
}

export interface V2AiRuleDraft {
  rule_code?: string;
  title_zh?: string;
  raw_nl_text?: string;
  constraint_strength?: string;
  priority_weight?: number;
  scope_json?: Record<string, unknown>;
  compiled_dsl_json?: Record<string, unknown>;
  status?: string;
  conflict_check_status?: string;
  conflict_detail_json?: Record<string, unknown> | null;
}

export interface V2AiRuleCompileResult {
  degraded: boolean;
  reason?: string;
  message?: string;
  model?: string;
  draft?: V2AiRuleDraft | null;
  conflict_check?: { status?: string; detail?: Record<string, unknown> } | null;
  guardrail_notes?: string[];
  persisted?: boolean;
  requires_confirmation?: boolean;
  status?: string;
  requested_by?: string;
}

export interface V2ControlPlaneVersion {
  id?: number;
  tenant_id: string;
  config_domain: string;
  version_no: number;
  status: string;
  effective_from: string;
  payload_json: Record<string, unknown>;
  change_summary?: string;
  created_by?: string;
  approved_by?: string | null;
  created_at?: string;
  activated_at?: string | null;
}

export interface V2ContextItem {
  item_code: string;
  item_name: string;
  category_code?: string;
  safety_stock_qty: number;
  min_order_qty: number;
  base_uom?: string;
  plan_mode?: string;
}

export interface V2ContextRawItem {
  item_code: string;
  item_name: string;
  shelf_life_days?: number;
  base_uom?: string;
}

export interface V2ContextRawBatch {
  batch_no: string;
  item_code: string;
  on_hand_qty: number;
  qc_status: string;
  expiry_date?: string;
}

export interface V2ContextData {
  tenant_id: string;
  factory_code: string;
  window: V2PlanningWindow;
  data_available?: boolean;
  message?: string;
  baseline_work_order_count: number;
  baseline_kpi: V2PlanKpis | null;
  baseline_financials?: V2Financials | null;
  items: V2ContextItem[];
  raw_items: V2ContextRawItem[];
  raw_batches: V2ContextRawBatch[];
  lines: string[];
  planning_modes: Record<string, { plan_mode?: string; forecast_weight?: number; version_no?: number | null }>;
  exception_templates: { event_type: string; label: string; hint: string }[];
  dictionary: V2DictionaryTerm[];
  rules: V2ExperienceRule[];
  control_plane_versions: V2ControlPlaneVersion[];
}

export interface V2Scope {
  tenantId: string;
  factoryCode: string;
}

export interface V2ScopeOption {
  tenant_id: string;
  factory_code: string;
  label?: string;
}

export interface V2PlannableItem {
  item_code: string;
  item_name: string;
  base_uom?: string;
}

/** 仅读取显式选择（URL query 或 localStorage），不提供任何写死的演示租户/工厂回退。 */
export function getExplicitV2Scope(): V2Scope {
  let queryTenant = '';
  let queryFactory = '';
  try {
    const params = new URLSearchParams(window.location.search);
    queryTenant = (params.get('tenant') || '').trim();
    queryFactory = (params.get('factory') || '').trim();
  } catch {
    // ignore
  }
  let lsTenant = '';
  let lsFactory = '';
  try {
    lsTenant = (window.localStorage.getItem('v2_tenant_id') || '').trim();
    lsFactory = (window.localStorage.getItem('v2_factory_code') || '').trim();
  } catch {
    // ignore
  }
  return {
    tenantId: queryTenant || lsTenant || '',
    factoryCode: queryFactory || lsFactory || '',
  };
}

/** 从后端可用范围中动态选中当前租户/工厂：显式选择优先，其次第一项，绝不在前端硬填演示值。 */
export function pickV2Scope(options: V2ScopeOption[], explicit?: V2Scope): V2Scope | null {
  const usable = (options || []).filter((o) => String(o.tenant_id || '').trim() && String(o.factory_code || '').trim());
  if (!usable.length) return null;
  const t = String(explicit?.tenantId || '').trim();
  const f = String(explicit?.factoryCode || '').trim();
  if (t && f) {
    const hit = usable.find((o) => o.tenant_id === t && o.factory_code === f);
    if (hit) return { tenantId: hit.tenant_id, factoryCode: hit.factory_code };
  }
  if (t) {
    const hit = usable.find((o) => o.tenant_id === t);
    if (hit) return { tenantId: hit.tenant_id, factoryCode: hit.factory_code };
  }
  if (f) {
    const hit = usable.find((o) => o.factory_code === f);
    if (hit) return { tenantId: hit.tenant_id, factoryCode: hit.factory_code };
  }
  const first = usable[0];
  return { tenantId: first.tenant_id, factoryCode: first.factory_code };
}

export function rememberV2Scope(scope: V2Scope): void {
  try {
    window.localStorage.setItem('v2_tenant_id', scope.tenantId);
    window.localStorage.setItem('v2_factory_code', scope.factoryCode);
  } catch {
    // ignore storage failures
  }
}

/** 调用后端可用租户/工厂范围接口（动态数据，不写死任何演示账套）。 */
export async function fetchV2Scopes(signal?: AbortSignal): Promise<V2ScopeOption[]> {
  // 可用账套/工厂范围必须实时读取：不走 apiGet 120s 缓存，确保空态/错误态“重新检查/重试”按钮真实发出请求
  const data = await apiGet<{ scopes?: V2ScopeOption[]; count?: number }>('/v2/planning/scopes', undefined, { noCache: true, signal });
  return Array.isArray(data?.scopes) ? data.scopes : [];
}

export function fmtNum(value: unknown, digits = 2): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return n.toFixed(digits);
}

export function fmtPct(value: unknown): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return `${(n * 100).toFixed(2)}%`;
}

export function fmtInt(value: unknown): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return String(Math.round(n));
}

export function fmtSigned(value: unknown, digits = 2): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  const fixed = n.toFixed(digits);
  return n > 0 ? `+${fixed}` : fixed;
}

export function addDays(isoDate: string, days: number): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(isoDate || '').trim());
  if (!m) return isoDate;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + Number(days)));
  if (Number.isNaN(d.getTime())) return isoDate;
  return d.toISOString().slice(0, 10);
}

export async function fetchV2Stages(
  tenantId: string,
  factoryCode: string,
  signal?: AbortSignal,
): Promise<V2PlanningStagesData> {
  return apiGet<V2PlanningStagesData>(
    '/v2/planning/stages',
    { tenant_id: tenantId, factory_code: factoryCode },
    { signal, noCache: true },
  );
}
