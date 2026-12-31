export interface LocalUser {
  user_id: string;
  username: string;
  display_name: string;
  role: string;
  allowed_routes?: string[];
}

export interface MetaContextData {
  enterprise: {
    enterprise_name: string;
    industry_tpl: string;
    planning_mode: string;
    as_of_date: string;
    active_batch_id: string;
    active_version: string;
    active_sop_scene: string;
    active_aps_plan: string;
  };
  factories: { factory_code: string; factory_name: string }[];
  versions: { version: string; batch_id: string; status: string; published_at: string }[];
  badges: { pending_reviews: number; pending_events: number; unseen_profiles: number };
  policy_ui?: {
    aps_edit_mode: 'strict_sandbox' | 'protected_with_override' | 'direct_edit';
    freeze_mode?: 'fixed_days' | 'order_status' | 'hybrid';
    allow_freeze_gap_insert?: boolean;
    sandbox_auto_navigate_aps: boolean;
    default_regenerate_mode: 'keep_locked' | 'clear_manual' | 'sync_demand_full';
    enable_ss_borrow_pool: boolean;
    enable_shelf_life_control: boolean;
    changeover_mode: 'allergen_cip' | 'color_scent_clean' | 'mold_tooling' | 'none';
    hold_stage_label: string;
    primary_unit: string;
    warehouse_mode: string;
    template_code: string;
    template_name: string;
  };
  llm_configured: boolean;
  llm_model: string;
}

export interface PlatformCapabilityCatalogItem {
  key: string;
  label: string;
  category: string;
  description: string;
}

export interface IndustryPackSummary {
  pack_id: string;
  name: string;
  short_name: string;
  description: string;
  badge?: string;
}

export interface PlatformCapabilitiesData {
  active_pack_id: string;
  active_pack: IndustryPackSummary;
  available_packs: IndustryPackSummary[];
  base_unit?: string;
  radar_title?: string;
  radar_subtitle?: string;
  capabilities: Record<string, boolean>;
  capability_catalog: PlatformCapabilityCatalogItem[];
  uom: {
    base_uom: string;
    base_unit?: string;
    alt_uom?: string;
    rate_uom: string;
    currency_symbol: string;
    currency_unit?: string;
  };
  terminology: Record<string, string>;
  ai_starter_prompts?: Record<string, string[]> | string[];
  intel_queries?: string[];
}

export interface ToastItem {
  id: string;
  kind: 'ok' | 'err' | 'info' | 'warn';
  text: string;
  action?: { label: string; onClick: () => void };
}

export interface SimParams {
  event_type: 'insert' | 'factory' | 'market' | 'material';
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  material_code: string;
  material_name: string;
  qty: number;
  pct: number;
  hours: number;
  delay_days: number;
  target_date: string;
  note: string;
}

export interface SimStrategies {
  enable_transfer: boolean;
  transfer_qty: number;
  use_alternate_material: boolean;
  overtime_hours: 0 | 4 | 8;
}

export interface SimApsOverride {
  mo_id: string;
  line_code: string;
  start_date: string;
  due_date: string;
}

export interface SimCompareRow {
  metric: string;
  unit: string;
  before: number;
  after: number;
  delta: number;
  good: boolean;
}

export interface SimStep {
  step_no: number;
  key: 'parse' | 'inventory' | 'schedule' | 'finance';
  title: string;
  status: 'ok' | 'warn';
  summary: string;
  details?: string[];
  comparison?: SimCompareRow[];
}

export interface SimChangeItem {
  id: string;
  domain: 'demand' | 'inventory' | 'aps';
  title: string;
  detail: string;
  selected: boolean;
}

export interface SimOptionsMeta {
  skus: { sku_id: string; sku_name: string; main_line: string }[];
  lines: { line_code: string; line_name: string }[];
  materials: { material_code: string; material_name: string }[];
}

/** 一次模拟推演的后端返回：事件类型、4步白盒流水、可编辑参数、策略组合与改前改后差值。 */
export interface SimResult {
  event_type: 'factory' | 'insert' | 'market' | 'material' | 'mixed' | 'clarify';
  needs_clarification?: boolean;
  clarification_message?: string;
  examples?: { id: string; label: string; text: string }[];
  scope_rule: string;
  summary: string;
  parsed_params?: SimParams | null;
  strategies?: SimStrategies;
  steps?: SimStep[];
  change_items?: SimChangeItem[];
  options_meta?: SimOptionsMeta;
  diff: {
    old_forecast_sum: number;
    new_forecast_sum: number;
    old_late_count: number;
    new_late_count: number;
    old_otd: number;
    new_otd: number;
    old_inventory_qty?: number;
    new_inventory_qty?: number;
    old_kitting_pct?: number;
    new_kitting_pct?: number;
    net_profit_delta_wan?: number;
    line_code?: string;
    old_line_load?: number;
    new_line_load?: number;
    transfer_trucks?: number;
    freight_cost_yuan?: number;
    src_remain_dos?: number;
    overtime_cost_yuan?: number;
  };
  demand_draft: Record<string, unknown> | null;
  inventory_draft: Record<string, unknown> | null;
  aps_draft: Record<string, unknown> | null;
  maint_blocks: Record<string, unknown>[];
  computed_at: string;
  parsed_by: string;
  actor: string;
}

export interface SimState {
  active: boolean;
  composerOpen: boolean;
  running: boolean;
  events: string[];
  result: SimResult | null;
  /** 三侧影响范围：由后端 event_type 自动点亮，也允许人工改只看某几侧。 */
  affected: { demand: boolean; inventory: boolean; aps: boolean };
  /** 计划员在甘特草稿上手工挪过的工单，发布时一并落库。 */
  apsDraftEdited: Record<string, unknown> | null;
  /** 计划员在甘特图沙箱中的手调覆盖清单（供 recompute 回算与 publish 落库）。 */
  apsOverrides: SimApsOverride[];
  publishedVersion: string;
  /** 发布后由治理中心统一签发的变更单号（CR-YYYYMMDD-NN）。 */
  publishedCr: string;
}

export interface SandboxKpis {
  otd_pct: number;
  late_jobs: number;
  overflow_jobs: number;
  total_jobs: number;
  avg_load_pct: number;
  max_line_load_pct: number;
  bottleneck_line: string;
  overloaded_days_count: number;
  overtime_cost_yuan: number;
  demand_total_qty: number;
  scheduled_total_qty: number;
  gap_cases: number;
  fulfillment_rate_pct: number;
  net_profit_wan?: number;
  kitting_rate_pct?: number;
  setup_and_cip_hours?: number;
}

export interface SandboxComparison {
  formal: SandboxKpis;
  sandbox: SandboxKpis;
  delta: {
    otd_pct: number;
    gap_cases: number;
    max_line_load_pct: number;
    avg_load_pct: number;
    extra_cost_yuan: number;
    fulfillment_rate_pct: number;
    late_jobs: number;
    net_profit_delta_wan?: number;
    kitting_rate_delta?: number;
    kitting_delta_pct?: number;
    setup_hours_delta?: number;
    setup_and_cip_delta_h?: number;
    demand_total_qty_delta?: number;
    demand_total_pct?: number;
    scheduled_total_qty_delta?: number;
    shortage_jobs?: number;
  };
}

export interface BasketParams {
  factor_type?: string;
  pct?: number;
  cost_shock_pct?: number;
  categories?: string[];
  scope_type?: string;
  weeks_count?: number;
  start_offset?: number;
  line_code?: string;
  hours?: number;
  start_date?: string;
  material_id?: string;
  material_name?: string;
  delay_days?: number;
  location?: string;
  data_kind?: string;
  sku_ids?: string[];
  [key: string]: unknown;
}

export interface BasketParsed {
  factor_type: string;
  factor_label: string;
  summary?: string;
  params: BasketParams;
  interpretation_basis?: string;
  confidence?: number;
  warnings?: string[];
  actionable?: boolean;
  parse_mode?: string;
  needs_manual_confirm?: boolean;
  compound_clauses?: string[];
}

export interface BasketItem {
  id: string;
  source_type: 'manual' | 'intel' | 'weather' | string;
  source_label?: string;
  raw_input: string;
  source_ref?: Record<string, unknown>;
  enabled: boolean;
  parsed: BasketParsed;
  created_at?: string;
}

export interface BasketAttribution {
  item_id: string;
  source_type: string;
  source_label?: string;
  raw_input?: string;
  factor_type: string;
  factor_label: string;
  direct_demand_delta_qty?: number;
  effect_summary?: string;
  gross_margin_delta_pt?: number;
  [key: string]: unknown;
}

export interface BasketItemInput {
  raw_input?: string;
  source_type?: 'manual' | 'intel' | 'weather' | string;
  source_ref?: Record<string, unknown>;
  preset?: Record<string, unknown>;
  intel_id?: string;
  location?: string;
  start_date?: string;
  end_date?: string;
}

export interface BasketItemPatch {
  raw_input?: string;
  enabled?: boolean;
  params_patch?: Record<string, unknown>;
}

export interface SandboxOpRecord {
  id: string;
  op_type: string;
  label: string;
  at: string;
  origin?: string;
  source_item?: string;
}

export interface SandboxWoDiffItem {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  plan_qty: number;
  start_date?: string;
  due_date?: string;
  status?: string;
  changes?: Record<string, { formal: unknown; sandbox: unknown }>;
  change_summary?: string;
  before_on_time?: boolean;
  after_on_time?: boolean;
}

export interface SandboxWoDiff {
  added: SandboxWoDiffItem[];
  removed: SandboxWoDiffItem[];
  modified: SandboxWoDiffItem[];
  added_count?: number;
  removed_count?: number;
  modified_count?: number;
  summary_text?: string;
}

export interface SandboxConflictAlert {
  level: 'error' | 'warn' | 'risk' | string;
  code?: string;
  target?: string;
  message: string;
  mo_id?: string;
  line_code?: string;
}

export interface SandboxCandidate {
  candidate_id: string;
  title: string;
  subtitle: string;
  strategy_tag: string;
  recommended?: boolean;
  ops_count: number;
  comparison: SandboxComparison;
  wo_diff: SandboxWoDiff;
  conflict_alerts: SandboxConflictAlert[];
}

export interface SandboxEventMeta {
  event_text?: string;
  event_type?: string;
  summary?: string;
  parsed_params?: Record<string, unknown>;
  basket_mode?: string;
  basket_dirty?: boolean;
  basket_evaluated?: boolean;
  evaluated_at?: string;
  evaluation_summary?: string;
  [key: string]: unknown;
}

export interface SandboxPayload {
  session_id: string;
  factory: string;
  actor: string;
  created_at: string;
  expires_at?: string;
  storage_mode?: string;
  ops_count: number;
  ops: SandboxOpRecord[];
  comparison: SandboxComparison;
  aps_overview: Record<string, unknown>;
  demand_board: Record<string, unknown>;
  event_meta?: SandboxEventMeta | null;
  candidates?: SandboxCandidate[];
  active_candidate_id?: string;
  wo_diff?: SandboxWoDiff;
  conflict_alerts?: SandboxConflictAlert[];
  basket?: BasketItem[];
  basket_dirty?: boolean;
  basket_evaluated?: boolean;
  attribution?: BasketAttribution[];
  main_drivers?: string[];
  evaluation_summary?: string;
  added_ids?: string[];
  lightweight?: boolean;
  last_op_summary?: {
    squeezed_orders?: Record<string, unknown>[];
    pushed_orders?: Record<string, unknown>[];
    conflict_warnings?: string[];
  };
}

export interface SandboxAlertResolution {
  alert_id: string;
  playbook_type: string;
  title: string;
  resolved_at: string;
  receipt_text: string;
  before?: Record<string, number | string | null>;
  after?: Record<string, number | string | null>;
}

export interface SandboxCommitReceipt {
  applied_ops_count: number;
  rollback_snapshot_id: string;
  change_request_id?: string;
  note?: string;
  committed_at: string;
  alert_resolution?: SandboxAlertResolution | null;
}

export interface SandboxState {
  active: boolean;
  sessionId: string;
  running: boolean;
  composerOpen: boolean;
  data: SandboxPayload | null;
  lastCommitReceipt: SandboxCommitReceipt | null;
}

export const EMPTY_SANDBOX: SandboxState = {
  active: false,
  sessionId: '',
  running: false,
  composerOpen: false,
  data: null,
  lastCommitReceipt: null,
};

export const EMPTY_SIM: SimState = {
  active: false,
  composerOpen: false,
  running: false,
  events: [],
  result: null,
  affected: { demand: false, inventory: false, aps: false },
  apsDraftEdited: null,
  apsOverrides: [],
  publishedVersion: '',
  publishedCr: '',
};

export interface ActiveEntity {
  type: 'mo' | 'sku' | 'line' | 'po';
  id: string;
  label?: string;
}

export interface AppContextValue {
  activeEntity: ActiveEntity | null;
  setActiveEntity: (entity: ActiveEntity | null) => void;
  meta: MetaContextData | null;
  platformCaps: PlatformCapabilitiesData | null;
  switchIndustryPack: (packId: string) => Promise<PlatformCapabilitiesData | null>;
  updatePlatformCaps: (patch: { capabilities?: Record<string, boolean>; uom?: Record<string, unknown>; custom_intel_keywords?: string[] }) => Promise<PlatformCapabilitiesData | null>;
  factory: string;
  setFactory: (f: string) => void;
  mode: 'base' | 'adj';
  setMode: (m: 'base' | 'adj') => void;
  version: string;
  setVersion: (v: string) => void;
  selectedSku: string;
  setSelectedSku: (sku: string) => void;
  aiOpen: boolean;
  setAiOpen: (open: boolean) => void;
  pendingPrompt: string | null;
  askAiWith: (prompt: string) => void;
  consumePendingPrompt: () => void;
  toasts: ToastItem[];
  pushToast: (kind: ToastItem['kind'], text: string, action?: ToastItem['action']) => void;
  dismissToast: (id: string) => void;
  refreshTick: number;
  refreshAll: () => void;
  currentUser: LocalUser;
  isAuthenticated: boolean;
  sessionChecked: boolean;
  loginUser: (username: string, password: string) => Promise<void>;
  logout: () => void;
  canAct: (allowedRoles: string[]) => boolean;
  roleDenyReason: (allowedRoles: string[]) => string;
  simState: SimState;
  openGlobalSim: () => void;
  exitGlobalSim: () => void;
  resetGlobalSim: () => void;
  runGlobalSimEvent: (text: string, files?: File[]) => Promise<SimResult | null>;
  recomputeGlobalSim: (
    params: SimParams,
    strategies: SimStrategies,
    apsOverrides?: SimApsOverride[],
  ) => Promise<SimResult | null>;
  applySimApsOverride: (override: SimApsOverride) => Promise<SimResult | null>;
  updateSimStrategies: (patch: Partial<SimStrategies>) => Promise<SimResult | null>;
  setSimAffected: (next: { demand: boolean; inventory: boolean; aps: boolean }) => void;
  setApsDraftEdited: (draft: Record<string, unknown> | null) => void;
  publishGlobalSim: (opts?: {
    demandVersionName?: string;
    apsVersionName?: string;
    note?: string;
    selectedChangeIds?: string[];
  }) => Promise<void>;
  sandbox: SandboxState;
  startSandbox: (openComposer?: boolean) => Promise<SandboxPayload | null>;
  startEventSandbox: (eventText: string, params?: Record<string, unknown>) => Promise<SandboxPayload | null>;
  selectSandboxCandidate: (candidateId: string) => Promise<SandboxPayload | null>;
  setSandboxComposerOpen: (open: boolean) => void;
  runSandboxOp: (opType: string, payload: Record<string, unknown>) => Promise<SandboxPayload | null>;
  undoSandboxOp: () => Promise<SandboxPayload | null>;
  commitSandbox: (note?: string) => Promise<boolean>;
  rollbackLastCommit: () => Promise<boolean>;
  dismissCommitReceipt: () => void;
  discardSandbox: () => Promise<void>;
  addBasketItem: (payload: BasketItemInput) => Promise<SandboxPayload | null>;
  uploadBasketFile: (file: File, hintText?: string) => Promise<SandboxPayload | null>;
  importBasketItems: (items: BasketItemInput[], openWorkspace?: boolean) => Promise<SandboxPayload | null>;
  updateBasketItem: (itemId: string, patch: BasketItemPatch) => Promise<SandboxPayload | null>;
  removeBasketItem: (itemId: string) => Promise<SandboxPayload | null>;
  clearBasket: () => Promise<SandboxPayload | null>;
  evaluateBasket: () => Promise<SandboxPayload | null>;
}
