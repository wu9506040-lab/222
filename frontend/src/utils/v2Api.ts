import { apiGet } from '../api/client';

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

export interface V2ContextData {
  tenant_id: string;
  factory_code: string;
  window: V2PlanningWindow;
  data_available?: boolean;
  message?: string;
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

export interface V2ScopeOption {
  tenant_id: string;
  factory_code: string;
  label?: string;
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
export async function fetchV2Scopes(): Promise<V2ScopeOption[]> {
  // 可用账套/工厂范围必须实时读取：不走 apiGet 120s 缓存，确保空态/错误态“重新检查/重试”按钮真实发出请求
  const data = await apiGet<{ scopes?: V2ScopeOption[]; count?: number }>('/v2/planning/scopes', undefined, { noCache: true });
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

export function addDays(isoDate: string, days: number): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(isoDate || '').trim());
  if (!m) return isoDate;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + Number(days)));
  if (Number.isNaN(d.getTime())) return isoDate;
  return d.toISOString().slice(0, 10);
}
