export type Dict = Record<string, unknown>;
export type TabKey = 'overview' | 'v2_control' | 'v2_dictionary' | 'v2_rules' | 'modeling' | 'lines' | 'calendar' | 'changeover' | 'rules' | 'features' | 'customer' | 'data' | 'rollout' | 'audit' | 'ai';

export interface RuleField {
  key: string;
  label: string;
  type: string;
  unit?: string;
  min?: number;
  max?: number;
  help?: string;
  options?: { value: string; label: string }[];
}

export interface RuleGroup {
  group_key: string;
  title: string;
  subtitle?: string;
  fields: RuleField[];
}

export interface Bootstrap {
  as_of: string;
  enterprise: Dict;
  rules: {
    policy: Dict;
    groups: RuleGroup[];
    active_template: string;
    preset: Dict;
    updated_by: string;
    updated_at: string;
    single_source: string;
  };
  master: {
    factories: Dict[];
    lines: Dict[];
    shifts: Dict[];
    downtime: Dict[];
    changeover: Dict[];
    asymmetric_changeover: Dict[];
  };
  units: {
    sku_id: string;
    sku_name: string;
    category: string;
    base_unit: string;
    conversions: Dict[];
  }[];
  routes: { sku_id: string; operations: Dict[] }[];
  processes?: Dict[];
  process_line_compat?: Dict[];
  line_rates?: Dict[];
  line_rates_summary?: Dict;
  boms: { sku_id: string; items: Dict[] }[];
  analog_map: Dict[];
  customer_rules: Dict[];
  skus: Dict[];
  materials: Dict[];
  warehouses: Dict[];
  quarantine: { items: Dict[]; pending_count: number; pending_rows: number; resolved_count: number };
  change_requests: { items: Dict[]; pending_count: number };
  snapshots: { items: Dict[]; rollbackable: number };
  reconciliation: {
    today: Dict;
    history: Dict[];
    threshold_pct: number;
    breach_days: number;
    source_note: string;
  };
  data_sources: Dict[];
  io_configs: Dict[];
  models: Dict[];
  audit_logs: Dict[];
}

export interface TraceFeedback {
  rating: 'up' | 'down';
  comment: string;
  actor?: string;
  updated_at?: string;
}

export interface TraceSummary {
  trace_id: string;
  plan_id: string;
  module: string;
  module_label: string;
  title: string;
  status: string;
  span_count: number;
  total_ms: number;
  started_at: string;
  model?: string;
  mode?: string;
  tokens: { in: number; out: number; total?: number };
  estimated_cost_yuan?: number;
  estimated_cost_usd?: number;
  feedback?: TraceFeedback | null;
  error_summary: string;
}

export interface TraceEvidence extends TraceSummary {
  question: string;
  context: unknown;
  model: string;
  mode: string;
  final_answer: string;
  citations: Dict[];
  rules: Dict[];
  error: string;
  error_stack: string;
  steps: {
    step_index: number;
    span_kind: string;
    name: string;
    status: string;
    elapsed_ms: number;
    duration_pct?: number;
    started_at: string;
    input: unknown;
    output: unknown;
    data_recalled: unknown;
    citations: Dict[];
    rules: Dict[];
    error: string;
    error_stack: string;
    attributes: Dict;
  }[];
}

export interface LlmConfig {
  provider_preset: string;
  base_url: string;
  model: string;
  temperature: number;
  enabled: boolean;
  configured?: boolean;
  source?: string;
  has_api_key: boolean;
  api_key_masked: string;
  last_test_status: string;
  last_test_at: string;
  presets?: { id?: string; preset?: string; code?: string; name?: string; base_url?: string; default_model?: string; models?: string[] }[];
}

export interface ConnectorRow extends Dict {
  connector_id: string;
  name: string;
  system_type: string;
  direction: string;
  is_enabled: boolean;
  last_status: string;
  last_sync_at: string;
  schedule_cron: string;
}

export interface QuarantineFixState {
  item: Dict;
  fields: Record<string, string>;
}

export interface LlmDraftState {
  provider_preset: string;
  base_url: string;
  model: string;
  api_key: string;
  temperature: string;
  enabled: boolean;
}

export const MODULE_OPTIONS = [
  { value: 'all', label: '全部模块' },
  { value: 'ai_chat', label: 'AI 问答与决策' },
  { value: 'data_import', label: '表格导入与校验' },
  { value: 'ai_cleaning', label: '智能清洗诊断' },
  { value: 'aps_diag', label: '排产诊断' },
  { value: 'other', label: '其他执行' },
];

export function txt(v: unknown, fallback = ''): string {
  if (v === null || v === undefined) return fallback;
  return String(v);
}

export function num(v: unknown, fallback = 0): number {
  const x = Number(v);
  return Number.isFinite(x) ? x : fallback;
}

export function pretty(v: unknown, maxLen = 4000): string {
  try {
    const s = typeof v === 'string' ? v : JSON.stringify(v, null, 2);
    return s.length > maxLen ? `${s.slice(0, maxLen)}\n…（已截断，共 ${s.length} 字符）` : s;
  } catch {
    return String(v);
  }
}
