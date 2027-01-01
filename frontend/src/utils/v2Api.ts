export interface V2PlanningWindow {
  snapshot_date: string;
  plan_start: string;
  plan_end: string;
  history_start: string;
  history_end: string;
}

export interface V2DictionaryTerm {
  term_code: string;
  display_name_zh: string;
  term_category?: string;
  plain_explanation_zh?: string;
  formula_expression?: string | null;
  version_no?: number;
  effective_from?: string;
  status?: string;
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
  conflict_detail_json?: Record<string, unknown>;
  status: string;
  hit_count?: number;
  approved_by?: string | null;
  effective_status?: string;
}

export interface V2PlanData {
  label: 'A' | 'B' | 'C';
  name: string;
  hard_constraints: string;
  kpis: Record<string, any>;
  brief: { changed: string; before_after: string; impact: string; why: string };
  deferred_orders: string[];
  work_order_package: Record<string, any>;
}

export interface V2ExceptionResult {
  event_type: string;
  parsed_event: Record<string, any>;
  window: V2PlanningWindow;
  plans: Record<'A' | 'B' | 'C', V2PlanData>;
  recommended_plan: 'A' | 'B' | 'C';
  all_plans_hard_constraints_ok: boolean;
  briefs_four_parts_complete: boolean;
  triggered_by: string;
  outage_window_output_and_load?: number;
  rejected_batch?: Record<string, any>;
  inventory_effect?: Record<string, any>;
  pre_replan_blocked?: Record<string, any>;
}

export interface V2ContextData {
  tenant_id: string;
  factory_code: string;
  window: V2PlanningWindow;
  baseline_work_order_count: number;
  baseline_kpi: Record<string, any> | null;
  items: { item_code: string; item_name: string; category_code?: string; safety_stock_qty: number; min_order_qty: number; plan_mode?: string }[];
  raw_items: { item_code: string; item_name: string; shelf_life_days?: number }[];
  raw_batches: { batch_no: string; item_code: string; on_hand_qty: number; qc_status: string }[];
  lines: string[];
  planning_modes: Record<string, { plan_mode?: string; forecast_weight?: number; version_no?: number | null }>;
  exception_templates: { event_type: string; label: string; hint: string }[];
  dictionary: V2DictionaryTerm[];
  rules: V2ExperienceRule[];
  control_plane_versions: Record<string, any>[];
}

export interface V2Scope {
  tenantId: string;
  factoryCode: string;
}

/** v2 演示/执行面上下文：允许 URL query 或 localStorage 覆盖，便于多租户/多工厂切换。 */
export function getV2Scope(): V2Scope {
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
    tenantId: queryTenant || lsTenant || 'T_GD01',
    factoryCode: queryFactory || lsFactory || 'FAC01',
  };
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

export function addDays(isoDate: string, days: number): string {
  const d = new Date(`${isoDate}T00:00:00`);
  if (Number.isNaN(d.getTime())) return isoDate;
  d.setDate(d.getDate() + days);
  return d.toISOString().slice(0, 10);
}
