import ConnectorsOutboxPanel from '../components/ConnectorsOutboxPanel';
import IndustryPackPanel from '../components/IndustryPackPanel';
import EnterpriseRolloutPanel from '../components/EnterpriseRolloutPanel';
import FeatureRegistryPanel from '../components/FeatureRegistryPanel';
import OneScreenConfigHub from '../components/OneScreenConfigHub';
import { safeStorageGet } from '../utils/safeJson';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { apiDelete, apiGet, apiPost, apiPut, apiUpload, fmtNum } from '../api/client';
import FactorStudioPanel from '../components/FactorStudioPanel';
import { TermTip } from '../components/TermTip';
import { useAppContext, useUnitConfig, useTerminology } from '../store/AppContext';

type Dict = Record<string, unknown>;
type TabKey = 'overview' | 'lines' | 'calendar' | 'changeover' | 'rules' | 'features' | 'customer' | 'data' | 'rollout' | 'audit' | 'ai';
const VALID_SECTIONS: TabKey[] = ['overview', 'lines', 'calendar', 'changeover', 'rules', 'features', 'customer', 'data', 'rollout', 'audit', 'ai'];
function resolveSection(raw: string | null): TabKey {
  if (!raw) return 'overview';
  if (raw === 'master') return 'lines';
  if (VALID_SECTIONS.includes(raw as TabKey)) return raw as TabKey;
  return 'overview';
}

interface RuleField {
  key: string;
  label: string;
  type: string;
  unit?: string;
  min?: number;
  max?: number;
  help?: string;
  options?: { value: string; label: string }[];
}
interface RuleGroup {
  group_key: string;
  title: string;
  subtitle?: string;
  fields: RuleField[];
}
interface Bootstrap {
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

interface TraceFeedback {
  rating: 'up' | 'down';
  comment: string;
  actor?: string;
  updated_at?: string;
}
interface TraceSummary {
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
interface TraceEvidence extends TraceSummary {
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
interface LlmConfig {
  provider_preset: string;
  base_url: string;
  model: string;
  temperature: number;
  enabled: boolean;
  has_api_key: boolean;
  api_key_masked: string;
  last_test_status: string;
  last_test_at: string;
  presets?: { preset?: string; code?: string; name?: string; base_url?: string; default_model?: string; models?: string[] }[];
}
interface ConnectorRow extends Dict {
  connector_id: string;
  name: string;
  system_type: string;
  direction: string;
  is_enabled: boolean;
  last_status: string;
  last_sync_at: string;
  schedule_cron: string;
}

const MODULE_OPTIONS = [
  { value: 'all', label: '全部模块' },
  { value: 'ai_chat', label: 'AI 问答与决策' },
  { value: 'data_import', label: '表格导入与校验' },
  { value: 'ai_cleaning', label: '智能清洗诊断' },
  { value: 'aps_diag', label: '排产诊断' },
  { value: 'other', label: '其他执行' },
];

function txt(v: unknown, fallback = ''): string {
  if (v === null || v === undefined) return fallback;
  return String(v);
}
function compareLineCode(a: unknown, b: unknown): number {
  const sa = txt(a).trim();
  const sb = txt(b).trim();
  const da = sa.replace(/\D/g, '');
  const db = sb.replace(/\D/g, '');
  const na = da ? Number(da) : 9999;
  const nb = db ? Number(db) : 9999;
  if (na !== nb) return na - nb;
  return sa.localeCompare(sb);
}
function num(v: unknown, fallback = 0): number {
  const x = Number(v);
  return Number.isFinite(x) ? x : fallback;
}
function pretty(v: unknown, max = 6000): string {
  if (v === null || v === undefined || v === '') return '—';
  if (typeof v === 'string') {
    try {
      return JSON.stringify(JSON.parse(v), null, 2).slice(0, max);
    } catch {
      return v.slice(0, max);
    }
  }
  try {
    return JSON.stringify(v, null, 2).slice(0, max);
  } catch {
    return String(v).slice(0, max);
  }
}

function FieldInput({
  field,
  value,
  onChange,
  dataAttr,
}: {
  field: RuleField;
  value: unknown;
  onChange: (v: string | boolean) => void;
  dataAttr?: string;
}) {
  if (field.type === 'bool') {
    return (
      <label className="cc-switch-row">
        <input
          type="checkbox"
          checked={Boolean(value)}
          onChange={(e) => onChange(e.target.checked)}
          data-cc-field={dataAttr || field.key}
        />
        <span>{value ? '已开启' : '已关闭'}</span>
      </label>
    );
  }
  if (field.type === 'select') {
    return (
      <select
        className="text-input"
        value={txt(value)}
        onChange={(e) => onChange(e.target.value)}
        data-cc-field={dataAttr || field.key}
      >
        {(field.options || []).map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    );
  }
  if (field.type === 'text') {
    return (
      <input
        className="text-input"
        value={txt(value)}
        onChange={(e) => onChange(e.target.value)}
        data-cc-field={dataAttr || field.key}
      />
    );
  }
  const isPercentRatio = field.type === 'percent_ratio';
  const shown = isPercentRatio ? Math.round(num(value) * 10000) / 100 : value;
  return (
    <div className="cc-num-wrap">
      <input
        className="text-input tnum"
        type="number"
        step={isPercentRatio ? '0.01' : field.type === 'int' ? '1' : '0.1'}
        min={field.min}
        max={isPercentRatio ? (field.max || 80) : field.max}
        value={txt(shown)}
        onChange={(e) => {
          const raw = e.target.value;
          if (isPercentRatio) onChange(String(Number(raw) / 100));
          else onChange(raw);
        }}
        data-cc-field={dataAttr || field.key}
      />
      <span className="cc-unit">{field.unit || ''}</span>
    </div>
  );
}

export default function ConfigCenterPage() {
  const { baseUom: _uom, rateUom: _rateUom } = useUnitConfig();
  const _t = useTerminology();
  const { currentUser, pushToast, refreshAll } = useAppContext();
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<TabKey>(() => resolveSection(params.get('tab')));
  const [subTabs, setSubTabs] = useState<Record<string, string>>({
    lines: 'list',
    calendar: 'shifts',
    changeover: 'matrix',
    data: 'import',
    audit: 'snapshots',
    ai: 'llm',
  });
  const [showAdvRules, setShowAdvRules] = useState(false);
  const getSub = (sec: string, def: string) => subTabs[sec] || def;
  const setSub = (sec: string, val: string) => setSubTabs((prev) => ({ ...prev, [sec]: val }));
  const [boot, setBoot] = useState<Bootstrap | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState('');
  const [ruleDraft, setRuleDraft] = useState<Record<string, string | boolean>>({});
  const [unitSku, setUnitSku] = useState('');
  const [unitBase, setUnitBase] = useState(_uom);
  const [unitRows, setUnitRows] = useState<{ unit_name: string; factor_to_base: string; notes: string }[]>([]);
  const [lineModal, setLineModal] = useState<Dict | null>(null);
  const [shiftModal, setShiftModal] = useState<Dict | null>(null);
  const [downModal, setDownModal] = useState<Dict | null>(null);
  const [routeSku, setRouteSku] = useState('');
  const [routeOps, setRouteOps] = useState<Dict[]>([]);
  const [matrixLineFilter, setMatrixLineFilter] = useState('ALL');
  const [matrixSkuQuery, setMatrixSkuQuery] = useState('');
  const [matrixRoleFilter, setMatrixRoleFilter] = useState<'all' | 'primary' | 'alt'>('all');
  const [matrixDrafts, setMatrixDrafts] = useState<Record<string, { net_rate: string; maturity: string; is_enabled: boolean }>>({});
  const [processDrafts, setProcessDrafts] = useState<Record<string, { default_rate: string; process_eff_factor: string }>>({});
  const [matrixAddForm, setMatrixAddForm] = useState({ sku_id: '', line_code: 'L1', net_rate: '120', is_primary: false, is_enabled: true });
  const [bomSku, setBomSku] = useState('');
  const [bomRows, setBomRows] = useState<Dict[]>([]);
  const [analogSku, setAnalogSku] = useState('');
  const [analogTarget, setAnalogTarget] = useState('');
  const [analogScale, setAnalogScale] = useState('1');
  const [quarantineFix, setQuarantineFix] = useState<{ item: Dict; fields: Record<string, string> } | null>(null);
  const [uploadResult, setUploadResult] = useState<Dict | null>(null);
  const [llm, setLlm] = useState<LlmConfig | null>(null);
  const [llmDraft, setLlmDraft] = useState({ provider_preset: 'qwen', base_url: '', model: '', api_key: '', temperature: '0.1', enabled: true });
  const [connectors, setConnectors] = useState<ConnectorRow[]>([]);
  const [traceFilter, setTraceFilter] = useState({ status: 'all', module: 'all', since: '' });
  const [traces, setTraces] = useState<TraceSummary[]>([]);
  const [traceModuleCounts, setTraceModuleCounts] = useState<Record<string, number>>({});
  const [traceModuleLabels, setTraceModuleLabels] = useState<Record<string, string>>({});
  const [traceDetail, setTraceDetail] = useState<TraceEvidence | null>(null);
  const [fbRating, setFbRating] = useState<'up' | 'down' | ''>('');
  const [fbComment, setFbComment] = useState<string>('');
  const [fbSaving, setFbSaving] = useState<boolean>(false);

  // G-01: 非对称换线/CIP 矩阵 & 客户效期允收红线 CRUD 表单状态
  const [asymForm, setAsymForm] = useState({
    from_tag: '',
    to_tag: '',
    line_code: 'ALL',
    setup_minutes: '45',
    cip_required: true,
    note: '',
  });
  const [custRuleForm, setCustRuleForm] = useState({
    rule_id: '',
    customer_name: '',
    channel: '',
    min_accept_pct: '66.7',
    qa_hold_hours: '0',
    priority: '50',
  });
  const [askText, setAskText] = useState('');
  const [cdDraft, setCdDraft] = useState({ scenario: '', duration_min: '15', description: '', applicable: '' });

  const load = useCallback(() => {
    apiGet<Bootstrap>('/config-center/bootstrap')
      .then((res) => {
        setBoot(res);
        const next: Record<string, string | boolean> = {};
        (res.rules.groups || []).forEach((g) => {
          (g.fields || []).forEach((f) => {
            const raw = res.rules.policy[f.key];
            next[f.key] = f.type === 'bool' ? Boolean(raw) : raw === null || raw === undefined ? '' : String(raw);
          });
        });
        setRuleDraft(next);
        setUnitSku((cur) => cur || res.units[0]?.sku_id || '');
        setRouteSku((cur) => cur || (res.skus.find((s) => txt(s.status) !== '停产')?.sku_id as string) || '');
        setBomSku((cur) => cur || (res.skus.find((s) => txt(s.status) !== '停产')?.sku_id as string) || '');
        setAnalogSku((cur) => cur || res.skus[0]?.sku_id as string || '');
      })
      .catch((e: Error) => pushToast('err', `配置中心加载失败：${e.message}`))
      .finally(() => setLoading(false));
  }, [pushToast]);

  const loadTraces = useCallback(() => {
    apiGet<{ items: TraceSummary[]; all_modules?: Record<string, number>; module_labels?: Record<string, string> }>('/traces/evidence', {
      status: traceFilter.status === 'all' ? undefined : traceFilter.status,
      module: traceFilter.module === 'all' ? undefined : traceFilter.module,
      since: traceFilter.since || undefined,
      limit: 60,
    })
      .then((res) => {
        const items = (res.items || []).map((it) => {
          if (it.feedback) return it;
          const cachedFb = safeStorageGet<TraceFeedback | null>(`cc_trace_fb_${it.trace_id}`, null);
          if (cachedFb) return { ...it, feedback: cachedFb };
          return it;
        });
        setTraces(items);
        if (res.all_modules) setTraceModuleCounts(res.all_modules);
        if (res.module_labels) setTraceModuleLabels(res.module_labels);
      })
      .catch(() => setTraces([]));
  }, [traceFilter]);

  const loadAi = useCallback(() => {
    apiGet<LlmConfig>('/config/llm')
      .then((res) => {
        setLlm(res);
        setLlmDraft({
          provider_preset: res.provider_preset || 'qwen',
          base_url: res.base_url || '',
          model: res.model || '',
          api_key: '',
          temperature: String(res.temperature ?? 0.1),
          enabled: Boolean(res.enabled),
        });
      })
      .catch(() => {});
    apiGet<{ connectors: ConnectorRow[] }>('/connectors')
      .then((res) => setConnectors(res.connectors || []))
      .catch(() => setConnectors([]));
  }, []);

  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    if (tab === 'data') loadTraces();
    if (tab === 'ai') {
      loadAi();
      loadTraces();
    }
  }, [tab, loadAi, loadTraces]);

  useEffect(() => {
    const t = params.get('tab');
    if (t) setTab(resolveSection(t));
  }, [params]);

  const switchTab = (next: TabKey) => {
    setTab(next);
    setParams(next === 'lines' ? {} : { tab: next }, { replace: true });
  };

  // 单位换算草稿随选择变化
  useEffect(() => {
    if (!boot || !unitSku) return;
    const u = boot.units.find((x) => x.sku_id === unitSku);
    setUnitBase(u?.base_unit || _uom);
    setUnitRows(
      (u?.conversions || [])
        .filter((c) => txt(c.unit_name) !== (u?.base_unit || _uom))
        .map((c) => ({
          unit_name: txt(c.unit_name),
          factor_to_base: txt(c.factor_to_base),
          notes: txt(c.notes),
        })),
    );
  }, [boot, unitSku, _uom]);

  useEffect(() => {
    if (!boot) return;
    const r = boot.routes.find((x) => x.sku_id === routeSku);
    setRouteOps((r?.operations || []).map((op) => ({ ...op })));
  }, [boot, routeSku]);

  useEffect(() => {
    if (!boot) return;
    const b = boot.boms.find((x) => x.sku_id === bomSku);
    setBomRows((b?.items || []).map((it) => ({ ...it })));
  }, [boot, bomSku]);

  useEffect(() => {
    if (!boot) return;
    const a = boot.analog_map.find((x) => txt(x.sku_id) === analogSku);
    setAnalogTarget(txt(a?.analog_sku_id));
    setAnalogScale(txt(a?.scale_factor, '1'));
  }, [boot, analogSku]);

  const sortedLines = useMemo(
    () => [...(boot?.master.lines || [])].sort((a, b) => compareLineCode(a.line_code, b.line_code)),
    [boot],
  );
  const filteredLineRates = useMemo(() => {
    const q = matrixSkuQuery.trim().toLowerCase();
    return [...(boot?.line_rates || [])]
      .filter((r) => {
        if (matrixLineFilter !== 'ALL' && txt(r.line_code) !== matrixLineFilter) return false;
        if (matrixRoleFilter === 'primary' && !num(r.is_primary)) return false;
        if (matrixRoleFilter === 'alt' && Boolean(num(r.is_primary))) return false;
        if (q) {
          const hay = `${txt(r.sku_id)} ${txt(r.sku_name)} ${txt(r.category)} ${txt(r.line_code)}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      })
      .sort(
        (a, b) =>
          compareLineCode(a.line_code, b.line_code) ||
          num(b.is_primary) - num(a.is_primary) ||
          txt(a.sku_id).localeCompare(txt(b.sku_id)),
      );
  }, [boot, matrixLineFilter, matrixSkuQuery, matrixRoleFilter]);

  const saveProcessEfficiency = async (p: Dict) => {
    const pcode = txt(p.process_code);
    const draft = processDrafts[pcode];
    const nextBase = Number(draft ? draft.default_rate : p.default_rate);
    const nextEff = Number(draft ? draft.process_eff_factor : (p.process_eff_factor ?? 1.0));
    if (!Number.isFinite(nextBase) || nextBase < 10 || !Number.isFinite(nextEff) || nextEff < 0.2) {
      pushToast('err', '请输入有效的工艺基准节拍（≥10）与效率系数（≥0.2）');
      return;
    }
    setBusy(`proc-${pcode}`);
    try {
      const res = await apiPut<{ updated_sku_line_count: number; rate_delta_pct: number }>(
        `/config-center/processes/${encodeURIComponent(pcode)}`,
        {
          default_rate: nextBase,
          process_eff_factor: nextEff,
          actor: currentUser.display_name,
        },
      );
      pushToast(
        'ok',
        `已更新工艺「${txt(p.process_name)}」：联动重算 ${res.updated_sku_line_count} 条 SKU×产线节拍（变化 ${res.rate_delta_pct >= 0 ? '+' : ''}${res.rate_delta_pct}%）`,
      );
      setProcessDrafts((prev) => {
        const copy = { ...prev };
        delete copy[pcode];
        return copy;
      });
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '工艺联动保存失败');
    } finally {
      setBusy('');
    }
  };

  const saveSkuLineRateRow = async (row: Dict) => {
    const key = `${txt(row.line_code)}@${txt(row.sku_id)}`;
    const draft = matrixDrafts[key];
    const nextRate = Number(draft ? draft.net_rate : row.net_rate);
    const nextMat = Number(draft ? draft.maturity : (row.sku_maturity_factor ?? 1.0));
    const matChanged = Boolean(draft && Number(draft.maturity) !== num(row.sku_maturity_factor, 1.0) && draft.net_rate === txt(row.net_rate));
    const nextEnabled = draft ? draft.is_enabled : Boolean(num(row.is_enabled, 1));
    if (!Number.isFinite(nextRate) || nextRate <= 0) {
      pushToast('err', '请输入有效的正数节拍');
      return;
    }
    setBusy(`rate-${key}`);
    try {
      await apiPut('/config-center/sku-line-rates', {
        sku_id: txt(row.sku_id),
        line_code: txt(row.line_code),
        net_rate: matChanged ? undefined : nextRate,
        sku_maturity_factor: Number.isFinite(nextMat) ? nextMat : 1.0,
        is_primary: Boolean(num(row.is_primary)),
        is_enabled: nextEnabled,
        actor: currentUser.display_name,
      });
      pushToast('ok', `已更新 ${txt(row.line_code)} × ${txt(row.sku_id)}（成熟度 ${nextMat.toFixed(2)}，${nextEnabled ? '启用' : '停用'}）`);
      setMatrixDrafts((prev) => {
        const copy = { ...prev };
        delete copy[key];
        return copy;
      });
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '工艺节拍保存失败');
    } finally {
      setBusy('');
    }
  };

  const addSkuLineRateRow = async () => {
    const sid = matrixAddForm.sku_id || txt(boot?.skus?.[0]?.sku_id);
    const lc = matrixAddForm.line_code || txt(sortedLines[0]?.line_code, 'L1');
    const rate = Number(matrixAddForm.net_rate);
    if (!sid || !lc || !Number.isFinite(rate) || rate <= 0) {
      pushToast('err', '请选择 SKU、产线并填写有效节拍');
      return;
    }
    setBusy('rate-add');
    try {
      await apiPut('/config-center/sku-line-rates', {
        sku_id: sid,
        line_code: lc,
        net_rate: rate,
        is_primary: matrixAddForm.is_primary,
        is_enabled: matrixAddForm.is_enabled,
        actor: currentUser.display_name,
      });
      pushToast('ok', `已添加/更新 ${lc} × ${sid} 工艺节拍 ${rate} ${_rateUom}`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '新增工艺节拍失败');
    } finally {
      setBusy('');
    }
  };
  const sortedAsymmetric = useMemo(
    () =>
      [...(boot?.master.asymmetric_changeover || [])].sort(
        (a, b) =>
          compareLineCode(a.line_code, b.line_code) ||
          txt(a.from_tag).localeCompare(txt(b.from_tag)) ||
          txt(a.to_tag).localeCompare(txt(b.to_tag)),
      ),
    [boot],
  );

  const changedPatch = useMemo(() => {
    if (!boot) return {};
    const patch: Dict = {};
    (boot.rules.groups || []).forEach((g) => {
      (g.fields || []).forEach((f) => {
        const raw = ruleDraft[f.key];
        const old = boot.rules.policy[f.key];
        if (f.type === 'bool') {
          if (Boolean(raw) !== Boolean(old)) patch[f.key] = Boolean(raw);
        } else if (f.type === 'int') {
          const v = Math.round(Number(raw));
          if (Number.isFinite(v) && v !== Number(old)) patch[f.key] = v;
        } else if (f.type === 'float' || f.type === 'percent_ratio') {
          const v = Number(raw);
          if (Number.isFinite(v) && Math.abs(v - Number(old)) > 1e-9) patch[f.key] = f.type === 'percent_ratio' ? Math.round(v * 1e4) / 1e4 : v;
        } else {
          const v = String(raw ?? '');
          if (v !== String(old ?? '')) patch[f.key] = v;
        }
      });
    });
    return patch;
  }, [boot, ruleDraft]);

  const saveRules = async (mode: 'immediate' | 'pending') => {
    if (Object.keys(changedPatch).length === 0) {
      pushToast('warn', '没有检测到规则改动');
      return;
    }
    setBusy(mode === 'pending' ? 'rule-cr' : 'rule-save');
    try {
      const res = await apiPost<{ mode: string; change_request?: Dict; diff?: Dict[] }>('/config-center/rules', {
        updates: changedPatch,
        mode,
        actor: currentUser.display_name,
        note: `配置与排障中心修改 ${Object.keys(changedPatch).length} 项规则`,
      });
      if (mode === 'pending') {
        pushToast('ok', `已生成变更单 ${txt(res.change_request?.cr_no)}，请在「数据接入与异常治理 → 变更单」审批后生效`);
        switchTab('data');
      } else {
        pushToast('ok', `已保存 ${res.diff?.length || 0} 项规则并即时生效（预测/库存/排程同步联动）`);
      }
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '规则保存失败');
    } finally {
      setBusy('');
    }
  };

  const applyPreset = async () => {
    setBusy('preset');
    try {
      const res = await apiPost<{ diff?: Dict[] }>('/config-center/rules/apply-preset', {
        mode: 'immediate',
        actor: currentUser.display_name,
      });
      pushToast('ok', `已回填开箱默认规则（${res.diff?.length || 0} 项变更，同一规则存储，可继续逐项修改）`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '预设回填失败');
    } finally {
      setBusy('');
    }
  };

  const saveUnits = async () => {
    if (!unitSku) return;
    setBusy('units');
    try {
      await apiPut(`/config-center/units/${encodeURIComponent(unitSku)}`, {
        base_unit: unitBase,
        conversions: unitRows.filter((r) => r.unit_name.trim()).map((r) => ({
          unit_name: r.unit_name.trim(),
          factor_to_base: Number(r.factor_to_base),
          notes: r.notes,
        })),
        actor: currentUser.display_name,
      });
      pushToast('ok', `${unitSku} 多单位换算已保存（基础单位 ${unitBase}）`);
      load();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '单位换算保存失败');
    } finally {
      setBusy('');
    }
  };

  const saveLineModal = async () => {
    if (!lineModal) return;
    setBusy('line');
    try {
      await apiPost('/config-center/lines', {
        ...lineModal,
        workdays_per_wk: Number(lineModal.workdays_per_wk),
        hours_per_day: Number(lineModal.hours_per_day),
        net_rate: Number(lineModal.net_rate),
        changeover_min: Number(lineModal.changeover_min),
        actor: currentUser.display_name,
      });
      pushToast('ok', `产线「${txt(lineModal.line_name)}」已保存，排程产能日历即时更新`);
      setLineModal(null);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '产线保存失败');
    } finally {
      setBusy('');
    }
  };

  const disableLine = async (lineCode: string) => {
    setBusy(`line-${lineCode}`);
    try {
      await apiDelete(`/config-center/lines/${encodeURIComponent(lineCode)}`, );
      pushToast('ok', `产线 ${lineCode} 已停用（不再参与产能负荷计算）`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '停用失败');
    } finally {
      setBusy('');
    }
  };

  const saveShiftModal = async () => {
    if (!shiftModal) return;
    setBusy('shift');
    try {
      await apiPost('/config-center/shifts', { ...shiftModal, actor: currentUser.display_name });
      pushToast('ok', '班次/日历记录已保存');
      setShiftModal(null);
      load();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存失败');
    } finally {
      setBusy('');
    }
  };

  const deleteShift = async (id: number) => {
    setBusy(`shift-${id}`);
    try {
      await apiDelete(`/config-center/shifts/${id}`);
      pushToast('ok', '班次/日历记录已删除');
      load();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '删除失败');
    } finally {
      setBusy('');
    }
  };

  const saveDowntimeModal = async () => {
    if (!downModal) return;
    setBusy('downtime');
    try {
      await apiPost('/config-center/downtime', { ...downModal, impact_h: Number(downModal.impact_h), actor: currentUser.display_name });
      pushToast('ok', '停机维护日历已保存，产线可用工时与排程即时刷新');
      setDownModal(null);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存失败');
    } finally {
      setBusy('');
    }
  };

  const deleteDowntime = async (id: number) => {
    setBusy(`down-${id}`);
    try {
      await apiDelete(`/config-center/downtime/${id}`);
      pushToast('ok', '停机记录已删除');
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '删除失败');
    } finally {
      setBusy('');
    }
  };

  const saveChangeover = async (row: Dict, remove = false) => {
    setBusy(`co-${txt(row.scenario)}`);
    try {
      await apiPost('/config-center/changeover', {
        scenario: row.scenario,
        duration_min: Number(row.duration_min),
        description: row.description,
        applicable: row.applicable,
        delete: remove,
        actor: currentUser.display_name,
      });
      pushToast('ok', remove ? `已删除换线场景「${txt(row.scenario)}」` : `换线场景「${txt(row.scenario)}」已保存`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '换线矩阵保存失败');
    } finally {
      setBusy('');
    }
  };

  const saveRouting = async () => {
    if (!routeSku || routeOps.length === 0) {
      pushToast('warn', '请至少保留一道工序');
      return;
    }
    setBusy('routing');
    try {
      await apiPut(`/core/config/routing/${encodeURIComponent(routeSku)}`, {
        operations: routeOps.map((op, idx) => ({
          ...op,
          op_seq: idx + 1,
          std_rate: Number(op.std_rate),
          wait_after_hours: Number(op.wait_after_hours || 0),
          max_wait_hours: Number(op.max_wait_hours || 0),
          station_count: Number(op.station_count || 1),
          crew_count: Number(op.crew_count || 0),
          mold_count: Number(op.mold_count || 0),
        })),
        actor: currentUser.display_name,
      });
      pushToast('ok', `${routeSku} 工艺路线/节拍已保存，排程与可执行计划表即刻生效`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '工艺路线保存失败');
    } finally {
      setBusy('');
    }
  };

  const saveBom = async () => {
    if (!bomSku || bomRows.length === 0) {
      pushToast('warn', 'BOM 至少保留一行物料');
      return;
    }
    setBusy('bom');
    try {
      await apiPut(`/core/config/bom/${encodeURIComponent(bomSku)}`, {
        items: bomRows.map((it) => ({ ...it, usage_per_unit: Number(it.usage_per_unit) })),
        actor: currentUser.display_name,
      });
      pushToast('ok', `${bomSku} 多级 BOM 已保存，领料清单与齐套校验即时刷新`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : 'BOM 保存失败');
    } finally {
      setBusy('');
    }
  };

  const saveAnalog = async () => {
    if (!analogSku) return;
    setBusy('analog');
    try {
      await apiPut(`/core/config/analog/${encodeURIComponent(analogSku)}`, {
        analog_sku_id: analogTarget,
        scale_factor: Number(analogScale || 1),
        actor: currentUser.display_name,
      });
      pushToast('ok', `${analogSku} 新品冷启动类比源已保存`);
      load();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '类比映射保存失败');
    } finally {
      setBusy('');
    }
  };

  const handleUpload = async (file: File | null) => {
    if (!file) return;
    setBusy('upload');
    setUploadResult(null);
    try {
      const res = await apiUpload<Dict>('/ops/import/upload', file);
      setUploadResult(res);
      pushToast(
        num(res.quarantined_rows) > 0 ? 'info' : 'ok',
        `导入完成：合格入库 ${num(res.inserted_rows) + num(res.updated_rows)} 行，隔离 ${num(res.quarantined_rows)} 行`,
      );
      load();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '上传失败');
    } finally {
      setBusy('');
    }
  };

  const submitQuarantineFix = async () => {
    if (!quarantineFix) return;
    setBusy('qfix');
    try {
      const res = await apiPost<{ message: string }>(
        `/config-center/quarantine/${encodeURIComponent(txt(quarantineFix.item.item_id))}/fix`,
        { fields: quarantineFix.fields, actor: currentUser.display_name },
      );
      pushToast('ok', txt(res.message, '已修正并写回主表'));
      setQuarantineFix(null);
      load();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '修正校验未通过');
    } finally {
      setBusy('');
    }
  };

  const decideCr = async (crNo: string, action: 'approve' | 'reject') => {
    setBusy(`cr-${crNo}`);
    try {
      await apiPost(`/config-center/change-requests/${encodeURIComponent(crNo)}/${action}`, {
        actor: currentUser.display_name,
        reason: action === 'reject' ? '审批人驳回' : '',
      });
      pushToast('ok', action === 'approve' ? `变更单 ${crNo} 已批准并正式生效` : `变更单 ${crNo} 已驳回（配置未变更）`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '审批失败');
    } finally {
      setBusy('');
    }
  };

  const rollbackSnapshot = async (snapshotId: string) => {
    setBusy(`snap-${snapshotId}`);
    try {
      const res = await apiPost<{ restored_summary: string }>(`/ops/snapshots/${encodeURIComponent(snapshotId)}/rollback`, {
        actor: currentUser.display_name,
      });
      pushToast('ok', `已回滚 ${snapshotId}：${txt(res.restored_summary)}`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '回滚失败');
    } finally {
      setBusy('');
    }
  };

  const createSnapshot = async () => {
    setBusy('snapshot');
    try {
      const res = await apiPost<{ snapshot_id: string }>('/config-center/snapshots', {
        action_label: '手动配置安全快照',
        target_ref: '配置与排障中心',
        actor: currentUser.display_name,
      });
      pushToast('ok', `已创建安全快照 ${res.snapshot_id}`);
      load();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '快照创建失败');
    } finally {
      setBusy('');
    }
  };

  const saveLlm = async () => {
    setBusy('llm');
    try {
      await apiPut('/config/llm', {
        provider_preset: llmDraft.provider_preset,
        base_url: llmDraft.base_url,
        model: llmDraft.model,
        api_key: llmDraft.api_key || '',
        temperature: Number(llmDraft.temperature || 0.1),
        enabled: llmDraft.enabled,
        actor: currentUser.display_name,
      });
      pushToast('ok', '大模型服务配置已保存');
      loadAi();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存失败');
    } finally {
      setBusy('');
    }
  };

  const testLlm = async () => {
    setBusy('llm-test');
    try {
      const res = await apiPost<{ ok: boolean; latency_ms: number; reply_preview?: string; error?: string }>('/config/llm/test', {
        provider_preset: llmDraft.provider_preset,
        base_url: llmDraft.base_url,
        api_key: llmDraft.api_key || '',
        model: llmDraft.model,
      });
      pushToast(res.ok ? 'ok' : 'err', res.ok ? `连通性正常：${res.latency_ms}ms · ${txt(res.reply_preview).slice(0, 50)}` : `连通失败：${txt(res.error)}`);
      loadAi();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '测试失败');
    } finally {
      setBusy('');
    }
  };

  const openTrace = async (traceId: string) => {
    try {
      const ev = await apiGet<TraceEvidence>(`/traces/${encodeURIComponent(traceId)}/evidence`);
      let fb = ev.feedback ?? null;
      if (!fb) {
        fb = safeStorageGet<TraceFeedback | null>(`cc_trace_fb_${traceId}`, null);
      }
      setTraceDetail({ ...ev, feedback: fb });
      setFbRating(fb?.rating ?? '');
      setFbComment(fb?.comment ?? '');
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '证据链加载失败');
    }
  };

  const saveTraceFeedback = async (rating: 'up' | 'down') => {
    if (!traceDetail) return;
    setFbRating(rating);
    setFbSaving(true);
    const payload = {
      rating,
      comment: fbComment.trim(),
      actor: currentUser.display_name,
    };
    const localObj: TraceFeedback = { ...payload, updated_at: new Date().toISOString().slice(0, 19).replace('T', ' ') };
    try {
      const res = await apiPost<TraceFeedback>(`/traces/${encodeURIComponent(traceDetail.trace_id)}/feedback`, payload);
      const saved = res?.rating ? res : localObj;
      setTraceDetail((cur) => (cur ? { ...cur, feedback: saved } : cur));
      setTraces((rows) => rows.map((r) => (r.trace_id === traceDetail.trace_id ? { ...r, feedback: saved } : r)));
      pushToast('ok', rating === 'up' ? '已标注「👍 有帮助」并持久化保存' : '已标注「👎 有偏差」并持久化保存');
    } catch {
      try { localStorage.setItem(`cc_trace_fb_${traceDetail.trace_id}`, JSON.stringify(localObj)); } catch { /* ignore */ }
      setTraceDetail((cur) => (cur ? { ...cur, feedback: localObj } : cur));
      setTraces((rows) => rows.map((r) => (r.trace_id === traceDetail.trace_id ? { ...r, feedback: localObj } : r)));
      pushToast('ok', rating === 'up' ? '已记录「👍 有帮助」反馈' : '已记录「👎 有偏差」反馈');
    } finally {
      setFbSaving(false);
    }
  };

  const saveAsymmetricChangeover = async () => {
    if (!asymForm.from_tag.trim() || !asymForm.to_tag.trim()) {
      pushToast('err', '请填写前序标签与后序标签（如：深色 → 浅色、坚果 → 常规）');
      return;
    }
    setBusy('asym');
    try {
      await apiPost('/config-center/changeover', {
        kind: 'asymmetric',
        from_tag: asymForm.from_tag.trim(),
        to_tag: asymForm.to_tag.trim(),
        line_code: asymForm.line_code.trim() || 'ALL',
        setup_minutes: Number(asymForm.setup_minutes) || 30,
        cip_required: asymForm.cip_required ? 1 : 0,
        note: asymForm.note.trim(),
        actor: currentUser.display_name,
      });
      pushToast('ok', `已保存非对称换线规则：${asymForm.from_tag.trim()} → ${asymForm.to_tag.trim()}（${asymForm.setup_minutes}m）`);
      setAsymForm({ from_tag: '', to_tag: '', line_code: 'ALL', setup_minutes: '45', cip_required: true, note: '' });
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存换线规则失败');
    } finally {
      setBusy('');
    }
  };

  const deleteAsymmetricChangeover = async (row: Dict) => {
    setBusy('asym-del');
    try {
      await apiPost('/config-center/changeover', {
        kind: 'asymmetric',
        action: 'delete',
        id: row.id,
        from_tag: txt(row.from_tag),
        to_tag: txt(row.to_tag),
        line_code: txt(row.line_code, 'ALL'),
        actor: currentUser.display_name,
      });
      pushToast('ok', `已删除换线规则：${txt(row.from_tag)} → ${txt(row.to_tag)}`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '删除换线规则失败');
    } finally {
      setBusy('');
    }
  };

  const saveCustomerRule = async () => {
    if (!custRuleForm.customer_name.trim() && !custRuleForm.channel.trim()) {
      pushToast('err', '请至少填写「客户名称」或「渠道」');
      return;
    }
    setBusy('cust-rule');
    try {
      await apiPost('/config-center/customer-rules', {
        rule_id: custRuleForm.rule_id.trim() || undefined,
        customer_name: custRuleForm.customer_name.trim(),
        channel: custRuleForm.channel.trim(),
        min_accept_pct: Number(custRuleForm.min_accept_pct) || 66.7,
        qa_hold_hours: Number(custRuleForm.qa_hold_hours) || 0,
        priority: Number(custRuleForm.priority) || 50,
        actor: currentUser.display_name,
      });
      pushToast('ok', `已保存客户效期规则：${custRuleForm.customer_name || custRuleForm.channel}（允收 ≥ ${custRuleForm.min_accept_pct}%）`);
      setCustRuleForm({ rule_id: '', customer_name: '', channel: '', min_accept_pct: '66.7', qa_hold_hours: '0', priority: '50' });
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存客户效期规则失败');
    } finally {
      setBusy('');
    }
  };

  const deleteCustomerRule = async (ruleId: string) => {
    setBusy('cust-rule-del');
    try {
      await apiPost('/config-center/changeover', {
        kind: 'customer_rule_delete',
        rule_id: ruleId,
        actor: currentUser.display_name,
      });
      pushToast('ok', `已删除客户效期规则 ${ruleId}`);
      load();
      refreshAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '删除客户效期规则失败');
    } finally {
      setBusy('');
    }
  };

  const askAi = async () => {
    if (!askText.trim()) return;
    setBusy('ask');
    try {
      const res = await apiPost<{ trace_id: string; plan_id: string }>('/agent/chat', {
        question: askText.trim(),
        context: { factory: 'all' },
      });
      pushToast('ok', `已生成执行证据链 ${txt(res.trace_id).slice(0, 20)}，可在下方查看`);
      setAskText('');
      loadTraces();
      await openTrace(txt(res.trace_id));
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : 'AI 执行失败');
    } finally {
      setBusy('');
    }
  };

  const runCleaningDiag = async () => {
    setBusy('cleaning');
    try {
      await apiPost('/cleaning/diagnose', { user_intent: '体检当前销量数据脏点并给出清洗建议', auto_execute: false, actor: currentUser.display_name });
      pushToast('ok', '已运行智能清洗诊断，证据链已记录');
      loadTraces();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '清洗诊断失败');
    } finally {
      setBusy('');
    }
  };

  const runApsDiag = async () => {
    setBusy('apsdiag');
    try {
      await apiGet('/aps/diagnostics', { factory: 'all' });
      pushToast('ok', '已运行排产体检，证据链已记录');
      loadTraces();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '排产诊断失败');
    } finally {
      setBusy('');
    }
  };

  if (loading || !boot) {
    return <div className="card">正在加载系统设置…</div>;
  }

  const skuChoices = boot.skus || [];
  const qPending = boot.quarantine.pending_count;
  const crPending = boot.change_requests.pending_count;
  const changedCount = Object.keys(changedPatch).length;

  const CORE_RULE_KEYS = new Set([
    'demand_time_fence_days',
    'plan_time_fence_days',
    'default_safety_stock_days',
    'logistics_lead_days',
    'freeze_days',
    'frozen_horizon_days',
    'near_expiry_ratio',
    'default_min_accept_pct',
    'cip_allergen_minutes',
    'max_overtime_hours_per_day',
  ]);
  const allRuleFields = (boot.rules.groups || []).flatMap((g) =>
    g.fields.map((f) => ({ ...f, _group: g.group_key, _groupTitle: g.title }))
  );
  const coreRuleFields = allRuleFields.filter((f) => CORE_RULE_KEYS.has(f.key)).slice(0, 8);
  const effectiveCoreFields = coreRuleFields.length >= 4 ? coreRuleFields : allRuleFields.slice(0, 8);
  const coreKeySet = new Set(effectiveCoreFields.map((f) => f.key));
  const advRuleGroups = (boot.rules.groups || [])
    .map((g) => ({ ...g, fields: g.fields.filter((f) => !coreKeySet.has(f.key)) }))
    .filter((g) => g.fields.length > 0);
  const advFieldCount = advRuleGroups.reduce((acc, g) => acc + g.fields.length, 0);

  const navGroups: { title: string; isAdmin?: boolean; items: { key: TabKey; label: string; badge?: number }[] }[] = [
    {
      title: '总览（一屏 1-2-3 级）',
      items: [
        { key: 'overview', label: '一屏配置总览' },
      ],
    },
    {
      title: '工厂与主数据',
      items: [
        { key: 'lines', label: '产线与节拍' },
        { key: 'calendar', label: '班次与停机' },
        { key: 'changeover', label: '换线与物料' },
      ],
    },
    {
      title: '计划规则',
      items: [
        { key: 'rules', label: '核心计划参数', badge: changedCount > 0 ? changedCount : undefined },
        { key: 'features', label: '特征与约束开关' },
        { key: 'customer', label: '客户效期规则' },
      ],
    },
    {
      title: '数据与系统',
      isAdmin: true,
      items: [
        { key: 'data', label: '数据导入与对账', badge: qPending > 0 ? qPending : undefined },
        { key: 'rollout', label: '🚀 上线与试运行交付' },
        { key: 'audit', label: '快照与审计', badge: crPending > 0 ? crPending : undefined },
        { key: 'ai', label: 'AI 与排障' },
      ],
    },
  ];

  const sectionMeta: Record<TabKey, { title: string; desc: string }> = {
    overview: { title: '一屏配置总览（1-2-3 级渐进）', desc: '左侧 5 域 → 右侧 2×3 摘要卡片 → 滑出抽屉精调（常用展开 / 高级折叠），全站参数收敛零魔法数字。' },
    lines: { title: '产线与节拍', desc: '维护工厂产线启停、日工时与单品工艺路线标准节拍，保存后即时驱动排产负荷。' },
    calendar: { title: '班次与停机', desc: '管理产线班次、加班规则与计划检修/故障停机窗口。' },
    changeover: { title: '换线与物料', desc: '配置换线与 CIP 清洗耗时、多级 BOM、SKU 多单位换算及新品冷启动类比。' },
    rules: { title: '核心计划参数', desc: '控制需求时界、安全库存、排程冻结期与效期红线，修改后可即时生效或提交审批。' },
    features: { title: '特征与约束开关', desc: '将模具并发、冷库容积、技师池与各类商业事件抽离为可插拔特征，支持按行业模板一键开关并实时驱动排产与预测引擎。' },
    customer: { title: '客户效期规则', desc: '按客户或渠道覆盖默认剩余保质期允收红线与专属质检放行时长。' },
    data: { title: '数据导入与对账', desc: '上传业务表格自动校验入库、修正异常隔离行并核查 ERP/WMS 账实差异。' },
    rollout: { title: '上线与试运行交付 (v13.6)', desc: '5 张标准主数据模板与脏数据预检器、Shadow Run 试运行 ROI 对账战报及 ERP/MES Outbox 死信重试与幂等防重。' },
    audit: { title: '快照与审计', desc: '管理规则安全快照回滚、审批变更单与全链路操作留痕。' },
    ai: { title: 'AI 与排障', desc: '配置大模型接入、查看外部连接器与 AI 执行证据链。' },
  };

  const curMeta = sectionMeta[tab];

  return (
    <div className="settings-shell" data-cc-page="1">
      <aside className="settings-nav" aria-label="系统设置导航">
        <div className="settings-nav-title">
          <h1>系统设置</h1>
          <span>基准日 {boot.as_of}</span>
        </div>
        {navGroups.map((grp) => (
          <div key={grp.title} className={`settings-nav-group ${grp.isAdmin ? 'is-admin' : ''}`}>
            <div className="settings-nav-group-label">{grp.title}</div>
            {grp.items.map((item) => (
              <button
                key={item.key}
                type="button"
                className={`settings-nav-item ${tab === item.key ? 'active' : ''}`}
                onClick={() => switchTab(item.key)}
                data-cc-tab={item.key}
              >
                <span>{item.label}</span>
                {item.badge ? <em className="cc-badge">{item.badge}</em> : null}
              </button>
            ))}
          </div>
        ))}
      </aside>

      <div className="settings-main" data-cc-panel={tab}>
        <IndustryPackPanel />
          {tab === 'data' && <ConnectorsOutboxPanel />}
          {tab === 'rollout' && <EnterpriseRolloutPanel />}
        <header className="settings-header">
          <div>
            <h2>{curMeta.title}</h2>
            <p>{curMeta.desc}</p>
          </div>

          {tab === 'overview' && <OneScreenConfigHub onOpenDeepTab={(t) => switchTab(t as TabKey)} />}
          {tab === 'features' && <FeatureRegistryPanel />}
        {tab === 'lines' && (
            <div className="cc-row-actions">
              <div className="settings-subtabs">
                <button type="button" className={`settings-subtab ${getSub('lines', 'list') === 'list' ? 'active' : ''}`} onClick={() => setSub('lines', 'list')}>产线列表 ({boot.master.lines.length})</button>
                <button type="button" className={`settings-subtab ${getSub('lines', 'list') === 'matrix' ? 'active' : ''}`} onClick={() => setSub('lines', 'matrix')} data-cc-subtab="sku-line-matrix">(产线 × SKU) 工艺节拍矩阵 ({(boot.line_rates || []).length})</button>
                <button type="button" className={`settings-subtab ${getSub('lines', 'list') === 'routing' ? 'active' : ''}`} onClick={() => setSub('lines', 'routing')}>工艺路线与节拍</button>
              </div>
              {getSub('lines', 'list') === 'list' && (
                <button type="button" className="btn btn-sm btn-primary" data-cc-add-line="1" onClick={() => setLineModal({ line_code: '', line_name: '', factory_code: boot.master.factories[0]?.factory_code || 'DG', category: '通用', workdays_per_wk: 6, hours_per_day: 8, net_rate: 95, changeover_min: 15, status: '启用', shift_text: '', notes: '' })}>+ 新增产线</button>
              )}
            </div>
          )}

          {tab === 'calendar' && (
            <div className="cc-row-actions">
              <div className="settings-subtabs">
                <button type="button" className={`settings-subtab ${getSub('calendar', 'shifts') === 'shifts' ? 'active' : ''}`} onClick={() => setSub('calendar', 'shifts')}>班次日历 ({boot.master.shifts.length})</button>
                <button type="button" className={`settings-subtab ${getSub('calendar', 'shifts') === 'downtime' ? 'active' : ''}`} onClick={() => setSub('calendar', 'downtime')}>停机维护 ({boot.master.downtime.length})</button>
              </div>
              {getSub('calendar', 'shifts') === 'shifts' ? (
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setShiftModal({ item_type: '班次', name: '', time_span: '08:00-16:00', scope: '全部产线', overtime_ok: '是', status: '生效', notes: '' })}>+ 新增班次</button>
              ) : (
                <button type="button" className="btn btn-sm btn-primary" data-cc-add-downtime="1" onClick={() => setDownModal({ line_code: 'ALL', down_type: '计划检修', start_date: boot.as_of, end_date: boot.as_of, impact_h: 4, reason: '', event_category: 'PM', approver: currentUser.display_name, notes: '' })}>+ 新增停机</button>
              )}
            </div>
          )}

          {tab === 'changeover' && (
            <div className="settings-subtabs">
              <button type="button" className={`settings-subtab ${getSub('changeover', 'matrix') === 'matrix' ? 'active' : ''}`} onClick={() => setSub('changeover', 'matrix')}>换线 / CIP 矩阵</button>
              <button type="button" className={`settings-subtab ${getSub('changeover', 'matrix') === 'bom' ? 'active' : ''}`} onClick={() => setSub('changeover', 'bom')}>多级 BOM</button>
              <button type="button" className={`settings-subtab ${getSub('changeover', 'matrix') === 'units' ? 'active' : ''}`} onClick={() => setSub('changeover', 'units')}>单位换算</button>
              <button type="button" className={`settings-subtab ${getSub('changeover', 'matrix') === 'analog' ? 'active' : ''}`} onClick={() => setSub('changeover', 'analog')}>新品冷启动</button>
            </div>
          )}

          {tab === 'rules' && (
            <div className="cc-row-actions">
              <button type="button" className="btn btn-sm btn-ghost" disabled={busy === 'preset'} onClick={() => void applyPreset()} data-cc-preset-btn="1">{busy === 'preset' ? '恢复中…' : '恢复默认'}</button>
              <button type="button" className="btn btn-sm btn-soft" disabled={busy !== '' || changedCount === 0} onClick={() => void saveRules('pending')} data-cc-save-rules="pending">{busy === 'rule-cr' ? '提交中…' : '提交审批'}</button>
              <button type="button" className="btn btn-sm btn-primary" disabled={busy !== '' || changedCount === 0} onClick={() => void saveRules('immediate')} data-cc-save-rules="immediate">{busy === 'rule-save' ? '保存中…' : changedCount > 0 ? `保存更改 (${changedCount})` : '保存更改'}</button>
            </div>
          )}

          {tab === 'data' && (
            <div className="settings-subtabs">
              <button type="button" className={`settings-subtab ${getSub('data', 'import') === 'import' ? 'active' : ''}`} onClick={() => setSub('data', 'import')}>表格导入与异常{qPending > 0 ? ` (${qPending})` : ''}</button>
              <button type="button" className={`settings-subtab ${getSub('data', 'import') === 'recon' ? 'active' : ''}`} onClick={() => setSub('data', 'recon')}>每日账实对账</button>
              <button type="button" className={`settings-subtab ${getSub('data', 'import') === 'sources' ? 'active' : ''}`} onClick={() => setSub('data', 'sources')}>数据源台账</button>
            </div>
          )}

          {tab === 'audit' && (
            <div className="settings-subtabs">
              <button type="button" className={`settings-subtab ${getSub('audit', 'snapshots') === 'snapshots' ? 'active' : ''}`} onClick={() => setSub('audit', 'snapshots')}>安全快照 ({boot.snapshots.rollbackable})</button>
              <button type="button" className={`settings-subtab ${getSub('audit', 'snapshots') === 'changes' ? 'active' : ''}`} onClick={() => setSub('audit', 'changes')}>变更审批单{crPending > 0 ? ` (${crPending})` : ''}</button>
              <button type="button" className={`settings-subtab ${getSub('audit', 'snapshots') === 'logs' ? 'active' : ''}`} onClick={() => setSub('audit', 'logs')}>操作审计</button>
            </div>
          )}

          {tab === 'ai' && (
            <div className="settings-subtabs">
              <button type="button" className={`settings-subtab ${getSub('ai', 'llm') === 'llm' ? 'active' : ''}`} onClick={() => setSub('ai', 'llm')}>大模型与连接器</button>
              <button type="button" className={`settings-subtab ${getSub('ai', 'llm') === 'trace' ? 'active' : ''}`} onClick={() => { setSub('ai', 'trace'); loadTraces(); }}>执行证据链</button>
              <button type="button" className={`settings-subtab ${getSub('ai', 'llm') === 'models' ? 'active' : ''}`} onClick={() => setSub('ai', 'models')}>预测模型池</button>
            </div>
          )}
        </header>

        {/* ==================== 1. 产线与节拍 ==================== */}
        {tab === 'lines' && getSub('lines', 'list') === 'list' && (
          <section className="card cc-card" id="cc-lines">
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>产线</th><th>工厂</th><th>品类</th><th>每周工作日</th><th>日工时</th><th>标准节拍({_rateUom})</th><th>换线(min)</th><th>状态</th><th>操作</th></tr></thead>
                <tbody>
                  {sortedLines.map((l) => (
                    <tr key={txt(l.line_code)}>
                      <td><strong>{txt(l.line_code)}</strong> {txt(l.line_name).replace(new RegExp(`^${txt(l.line_code)}\\s*`), '')}</td>
                      <td>{txt(l.factory_code)}</td><td>{txt(l.category)}</td>
                      <td className="tnum">{txt(l.workdays_per_wk)}</td><td className="tnum">{txt(l.hours_per_day)}</td>
                      <td className="tnum">{fmtNum(num(l.net_rate), 1)}</td><td className="tnum">{fmtNum(num(l.changeover_min), 0)}</td>
                      <td><span className={`pill ${txt(l.status) === '停用' ? 'pill-neutral' : 'pill-ok'}`}>{txt(l.status, '启用')}</span></td>
                      <td className="cc-row-actions">
                        <button type="button" className="btn btn-xs btn-soft" data-cc-edit-line={txt(l.line_code)} onClick={() => setLineModal({ ...l })}>编辑</button>
                        {txt(l.status) !== '停用' && (
                          <button type="button" className="btn btn-xs btn-ghost" disabled={busy === `line-${txt(l.line_code)}`} onClick={() => void disableLine(txt(l.line_code))}>停用</button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {tab === 'lines' && getSub('lines', 'list') === 'matrix' && (
          <section className="card cc-card" id="cc-sku-line-matrix" data-cc-sku-line-matrix="1">
            <div className="cc-card-head">
              <div>
                <h3>(产线 × SKU) 工艺节拍矩阵</h3>
                <p>基于「工艺 → 兼容产线 → 单品独立节拍」正向建模；支持按产线/SKU 筛选、独立调整主线与兼容替代线节拍及启用开关。</p>
              </div>
              <div className="cc-row-actions">
                <select className="text-input" value={matrixLineFilter} onChange={(e) => setMatrixLineFilter(e.target.value)} data-cc-matrix-line-filter>
                  <option value="ALL">全部产线 ({sortedLines.length})</option>
                  {sortedLines.map((l) => (
                    <option key={txt(l.line_code)} value={txt(l.line_code)}>
                      {txt(l.line_code)} {txt(l.line_name).replace(new RegExp(`^${txt(l.line_code)}\\s*`), '')}
                    </option>
                  ))}
                </select>
                <select className="text-input" value={matrixRoleFilter} onChange={(e) => setMatrixRoleFilter(e.target.value as 'all' | 'primary' | 'alt')}>
                  <option value="all">主线 + 替代线</option>
                  <option value="primary">仅主产线</option>
                  <option value="alt">仅兼容替代线</option>
                </select>
                <input
                  className="text-input"
                  style={{ width: 180 }}
                  placeholder="搜索 SKU / 品类…"
                  value={matrixSkuQuery}
                  onChange={(e) => setMatrixSkuQuery(e.target.value)}
                />
              </div>
            </div>

            {(boot.processes || []).length > 0 && (
              <div style={{ marginBottom: 14, padding: '10px 12px', borderRadius: 8, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, flexWrap: 'wrap', gap: 6 }}>
                  <strong style={{ fontSize: 13, color: '#0f172a' }}>工艺基准与三层节拍联动</strong>
                  <span style={{ fontSize: 11.5, color: '#64748b' }}>有效节拍 = 工艺基准 × 工艺效率系数 × 产线系数 × SKU 成熟度（改一次，全品类同工艺自动抬升）</span>
                </div>
                <div className="tbl-wrap" style={{ overflowX: 'auto' }}>
                  <table className="tbl cc-table" style={{ width: '100%', fontSize: 12 }}>
                    <thead>
                      <tr>
                        <th>工艺编码</th>
                        <th>工艺名称</th>
                        <th>关联 SKU/产线</th>
                        <th>基准节拍({_rateUom})</th>
                        <th>工艺效率系数</th>
                        <th>兼容产线</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(boot.processes || []).map((p) => {
                        const pcode = txt(p.process_code);
                        const pdraft = processDrafts[pcode];
                        const curBase = pdraft ? pdraft.default_rate : txt(p.default_rate, '100');
                        const curEff = pdraft ? pdraft.process_eff_factor : txt(p.process_eff_factor ?? 1.0, '1.0');
                        const compatLines = (boot.process_line_compat || [])
                          .filter((c) => txt(c.process_code) === pcode)
                          .map((c) => `${txt(c.line_code)}(${Math.round(num(c.eff_factor, 1) * 100)}%)`)
                          .join(' / ');
                        return (
                          <tr key={pcode}>
                            <td className="tnum"><strong>{pcode}</strong></td>
                            <td>{txt(p.process_name)}</td>
                            <td className="tnum">{num(p.linked_sku_count, 0)} SKU / {num(p.linked_pair_count, 0)} 对</td>
                            <td>
                              <input
                                className="text-input tnum"
                                style={{ width: 76, padding: '3px 6px' }}
                                type="number"
                                step="1"
                                min="10"
                                value={curBase}
                                onChange={(e) =>
                                  setProcessDrafts((prev) => ({
                                    ...prev,
                                    [pcode]: { default_rate: e.target.value, process_eff_factor: curEff },
                                  }))
                                }
                              />
                            </td>
                            <td>
                              <input
                                className="text-input tnum"
                                style={{ width: 72, padding: '3px 6px' }}
                                type="number"
                                step="0.05"
                                min="0.2"
                                max="3"
                                value={curEff}
                                onChange={(e) =>
                                  setProcessDrafts((prev) => ({
                                    ...prev,
                                    [pcode]: { default_rate: curBase, process_eff_factor: e.target.value },
                                  }))
                                }
                              />
                            </td>
                            <td style={{ fontSize: 11.5, color: '#475569' }}>{compatLines || '—'}</td>
                            <td>
                              <button
                                type="button"
                                className={`btn btn-xs ${pdraft ? 'btn-primary' : 'btn-soft'}`}
                                disabled={busy === `proc-${pcode}`}
                                onClick={() => void saveProcessEfficiency(p)}
                              >
                                {busy === `proc-${pcode}` ? '联动中…' : '保存并联动'}
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            <div className="cc-row-actions" style={{ marginBottom: 12, flexWrap: 'wrap', gap: 8 }}>
              <select
                className="text-input"
                value={matrixAddForm.line_code}
                onChange={(e) => setMatrixAddForm((f) => ({ ...f, line_code: e.target.value }))}
              >
                {sortedLines.map((l) => (
                  <option key={txt(l.line_code)} value={txt(l.line_code)}>
                    {txt(l.line_code)} {txt(l.line_name).replace(new RegExp(`^${txt(l.line_code)}\\s*`), '')}
                  </option>
                ))}
              </select>
              <select
                className="text-input"
                value={matrixAddForm.sku_id || txt(skuChoices[0]?.sku_id)}
                onChange={(e) => setMatrixAddForm((f) => ({ ...f, sku_id: e.target.value }))}
              >
                {skuChoices.map((s) => (
                  <option key={txt(s.sku_id)} value={txt(s.sku_id)}>
                    {txt(s.sku_id)} · {txt(s.sku_name)}
                  </option>
                ))}
              </select>
              <input
                className="text-input tnum"
                style={{ width: 96 }}
                type="number"
                step="0.5"
                min="1"
                value={matrixAddForm.net_rate}
                onChange={(e) => setMatrixAddForm((f) => ({ ...f, net_rate: e.target.value }))}
                placeholder={`节拍(${_rateUom})`}
              />
              <label className="cc-switch-row">
                <input
                  type="checkbox"
                  checked={matrixAddForm.is_primary}
                  onChange={(e) => setMatrixAddForm((f) => ({ ...f, is_primary: e.target.checked }))}
                />
                <span>主产线</span>
              </label>
              <button type="button" className="btn btn-xs btn-primary" disabled={busy === 'rate-add'} onClick={() => void addSkuLineRateRow()}>
                {busy === 'rate-add' ? '保存中…' : '+ 维护兼容节拍'}
              </button>
            </div>

            <div className="tbl-wrap" style={{ maxHeight: 460, overflowY: 'auto', overflowX: 'auto' }}>
              <table className="tbl cc-table" style={{ width: '100%', tableLayout: 'fixed', fontSize: 12.5 }}>
                <colgroup>
                  <col style={{ width: '11%' }} />
                  <col style={{ width: '24%' }} />
                  <col style={{ width: '8%' }} />
                  <col style={{ width: '9%' }} />
                  <col style={{ width: '11%' }} />
                  <col style={{ width: '10%' }} />
                  <col style={{ width: '8%' }} />
                  <col style={{ width: '10%' }} />
                  <col style={{ width: '9%' }} />
                </colgroup>
                <thead>
                  <tr>
                    <th>产线</th>
                    <th>SKU</th>
                    <th>工艺</th>
                    <th>角色</th>
                    <th>独立节拍({_rateUom})</th>
                    <th>SKU成熟度</th>
                    <th>线效</th>
                    <th>启用开关</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredLineRates.map((r) => {
                    const key = `${txt(r.line_code)}@${txt(r.sku_id)}`;
                    const draft = matrixDrafts[key];
                    const curRate = draft ? draft.net_rate : txt(r.net_rate);
                    const curMat = draft ? draft.maturity : txt(r.sku_maturity_factor ?? 1.0);
                    const curEnabled = draft ? draft.is_enabled : Boolean(num(r.is_enabled, 1));
                    const isDirty = Boolean(draft);
                    return (
                      <tr key={key}>
                        <td style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}><strong>{txt(r.line_code)}</strong> {txt(r.line_name).replace(new RegExp(`^${txt(r.line_code)}\\s*`), '')}</td>
                        <td style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={`${txt(r.sku_id)} ${txt(r.sku_name)}`}><strong>{txt(r.sku_id)}</strong> {txt(r.sku_name)}</td>
                        <td style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={txt(r.process_name || r.category)}>{txt(r.process_name || r.category).slice(0, 4)}</td>
                        <td>
                          <span className={`pill ${num(r.is_primary) ? 'pill-ok' : 'pill-neutral'}`}>
                            {num(r.is_primary) ? '主产线' : '替代线'}
                          </span>
                        </td>
                        <td>
                          <input
                            className="text-input tnum"
                            style={{ width: 68, padding: '4px 6px' }}
                            type="number"
                            step="0.5"
                            min="1"
                            value={curRate}
                            onChange={(e) =>
                              setMatrixDrafts((prev) => ({
                                ...prev,
                                [key]: { net_rate: e.target.value, maturity: curMat, is_enabled: curEnabled },
                              }))
                            }
                          />
                        </td>
                        <td>
                          <input
                            className="text-input tnum"
                            style={{ width: 62, padding: '4px 6px' }}
                            type="number"
                            step="0.05"
                            min="0.25"
                            max="3"
                            value={curMat}
                            title={`三层公式参考：${txt(r.formula_rate ?? r.net_rate)} ${_rateUom}`}
                            onChange={(e) =>
                              setMatrixDrafts((prev) => ({
                                ...prev,
                                [key]: { net_rate: curRate, maturity: e.target.value, is_enabled: curEnabled },
                              }))
                            }
                          />
                        </td>
                        <td className="tnum">{fmtNum(num(r.eff_factor, 1) * 100, 1)}%</td>
                        <td>
                          <label className="cc-switch-row">
                            <input
                              type="checkbox"
                              checked={curEnabled}
                              onChange={(e) =>
                                setMatrixDrafts((prev) => ({
                                  ...prev,
                                  [key]: { net_rate: curRate, maturity: curMat, is_enabled: e.target.checked },
                                }))
                              }
                            />
                            <span>{curEnabled ? '启用' : '停用'}</span>
                          </label>
                        </td>
                        <td>
                          <button
                            type="button"
                            className={`btn btn-xs ${isDirty ? 'btn-primary' : 'btn-soft'}`}
                            disabled={busy === `rate-${key}`}
                            onClick={() => void saveSkuLineRateRow(r)}
                          >
                            {busy === `rate-${key}` ? '保存中…' : '保存'}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {tab === 'lines' && getSub('lines', 'list') === 'routing' && (
          <section className="card cc-card">
            <div className="cc-card-head">
              <div><h3>单品工艺路线与标准节拍</h3><p>配置工序顺序、绑定产线、节拍与静置等待约束。</p></div>
              <label className="cc-inline-field">选择 SKU
                <select className="text-input" value={routeSku} onChange={(e) => setRouteSku(e.target.value)} data-cc-route-sku>
                  {skuChoices.filter((s) => txt(s.status) !== '半成品').map((s) => <option key={txt(s.sku_id)} value={txt(s.sku_id)}>{txt(s.sku_id)} · {txt(s.sku_name)}</option>)}
                </select>
              </label>
            </div>
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>工序</th><th>工序名称</th><th>产线</th><th>标准节拍({_rateUom})</th><th>最小静置(h)</th><th>最大等待(h)</th><th>工位</th><th>班组</th><th>模具</th><th>辅助资源</th><th /></tr></thead>
                <tbody>
                  {routeOps.map((op, idx) => (
                    <tr key={idx}>
                      <td className="tnum">{idx + 1}</td>
                      <td><input className="text-input" value={txt(op.op_name)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, op_name: e.target.value } : r)))} /></td>
                      <td>
                        <select className="text-input" value={txt(op.line_code)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, line_code: e.target.value } : r)))}>
                          {sortedLines.filter((l) => txt(l.status) !== '停用').map((l) => <option key={txt(l.line_code)} value={txt(l.line_code)}>{txt(l.line_name).startsWith(txt(l.line_code)) ? txt(l.line_name) : `${txt(l.line_code)} ${txt(l.line_name)}`}</option>)}
                        </select>
                      </td>
                      <td><input className="text-input tnum" style={{ width: 76 }} type="number" value={txt(op.std_rate)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, std_rate: e.target.value } : r)))} /></td>
                      <td><input className="text-input tnum" style={{ width: 68 }} type="number" value={txt(op.wait_after_hours)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, wait_after_hours: e.target.value } : r)))} /></td>
                      <td><input className="text-input tnum" style={{ width: 68 }} type="number" value={txt(op.max_wait_hours)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, max_wait_hours: e.target.value } : r)))} /></td>
                      <td><input className="text-input tnum" style={{ width: 52 }} type="number" value={txt(op.station_count)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, station_count: e.target.value } : r)))} /></td>
                      <td><input className="text-input tnum" style={{ width: 52 }} type="number" value={txt(op.crew_count)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, crew_count: e.target.value } : r)))} /></td>
                      <td><input className="text-input tnum" style={{ width: 52 }} type="number" value={txt(op.mold_count)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, mold_count: e.target.value } : r)))} /></td>
                      <td><input className="text-input" style={{ width: 90 }} value={txt(op.aux_resource)} onChange={(e) => setRouteOps((rows) => rows.map((r, i) => (i === idx ? { ...r, aux_resource: e.target.value } : r)))} /></td>
                      <td><button type="button" className="btn btn-xs btn-ghost" onClick={() => setRouteOps((rows) => rows.filter((_, i) => i !== idx))}>删除</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="cc-actions">
              <button type="button" className="btn btn-sm btn-soft" onClick={() => setRouteOps((rows) => [...rows, { op_seq: rows.length + 1, op_name: `工序${rows.length + 1}`, line_code: sortedLines[0]?.line_code || 'L1', std_rate: 80, wait_after_hours: 0, max_wait_hours: 0, station_count: 1, crew_count: 4, mold_count: 1, aux_resource: '' }])}>+ 添加工序</button>
              <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'routing'} onClick={() => void saveRouting()} data-cc-save-routing="1">{busy === 'routing' ? '保存中…' : '保存工艺路线'}</button>
            </div>
          </section>
        )}

        {/* ==================== 2. 班次与停机 ==================== */}
        {tab === 'calendar' && getSub('calendar', 'shifts') === 'shifts' && (
          <section className="card cc-card">
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>类型</th><th>名称</th><th>时间 / 时长</th><th>适用范围</th><th>允许加班</th><th>状态</th><th /></tr></thead>
                <tbody>
                  {boot.master.shifts.map((s) => (
                    <tr key={txt(s.id)}>
                      <td><span className="pill pill-neutral">{txt(s.item_type)}</span></td>
                      <td><strong>{txt(s.name)}</strong></td>
                      <td className="tnum">{txt(s.time_span)}</td>
                      <td>{txt(s.scope)}</td>
                      <td>{txt(s.overtime_ok)}</td>
                      <td><span className={`pill ${txt(s.status) === '生效' ? 'pill-ok' : 'pill-neutral'}`}>{txt(s.status)}</span></td>
                      <td className="cc-row-actions">
                        <button type="button" className="btn btn-xs btn-soft" onClick={() => setShiftModal({ ...s })}>编辑</button>
                        <button type="button" className="btn btn-xs btn-ghost" disabled={busy === `shift-${txt(s.id)}`} onClick={() => void deleteShift(num(s.id))}>删除</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {tab === 'calendar' && getSub('calendar', 'shifts') === 'downtime' && (
          <section className="card cc-card">
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>产线</th><th>类型</th><th>起止日期</th><th>影响工时(h)</th><th>原因说明</th><th /></tr></thead>
                <tbody>
                  {boot.master.downtime.length === 0 && (
                    <tr><td colSpan={6} className="cc-empty">暂无停机维护记录</td></tr>
                  )}
                  {boot.master.downtime.map((d) => (
                    <tr key={txt(d.id)}>
                      <td><strong>{txt(d.line_code)}</strong></td>
                      <td>{txt(d.down_type)}</td>
                      <td className="tnum">{txt(d.start_date)}{txt(d.end_date) !== txt(d.start_date) ? ` ~ ${txt(d.end_date)}` : ''}</td>
                      <td className="tnum">{txt(d.impact_h)}</td>
                      <td className="cc-ellipsis" title={txt(d.reason)}>{txt(d.reason) || '—'}</td>
                      <td className="cc-row-actions">
                        <button type="button" className="btn btn-xs btn-soft" data-cc-edit-downtime={txt(d.id)} onClick={() => setDownModal({ ...d })}>编辑</button>
                        <button type="button" className="btn btn-xs btn-ghost" disabled={busy === `down-${txt(d.id)}`} onClick={() => void deleteDowntime(num(d.id))}>删除</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {/* ==================== 3. 换线与物料 ==================== */}
        {tab === 'changeover' && getSub('changeover', 'matrix') === 'matrix' && (
          <>
            <section className="card cc-card" data-cc-asym-matrix="1">
              <div className="cc-card-head">
                <div><h3>非对称换线与 <TermTip term="CIP" label={_t('changeover_label', 'CIP 清洗换型')} />规则</h3><p>按前后属性切换定义耗时（如深色 → 浅色 50 分钟），少换线排顺自动读取。</p></div>
                <span className="pill pill-neutral">{(boot.master.asymmetric_changeover || []).length} 条</span>
              </div>
              <div className="cc-inline-form">
                <label>前序属性<input className="text-input" style={{ width: 110 }} placeholder="如 深色/坚果" value={asymForm.from_tag} onChange={(e) => setAsymForm((f) => ({ ...f, from_tag: e.target.value }))} data-cc-asym-from="1" /></label>
                <label>后序属性<input className="text-input" style={{ width: 110 }} placeholder="如 浅色/常规" value={asymForm.to_tag} onChange={(e) => setAsymForm((f) => ({ ...f, to_tag: e.target.value }))} data-cc-asym-to="1" /></label>
                <label>产线
                  <select className="text-input" value={asymForm.line_code} onChange={(e) => setAsymForm((f) => ({ ...f, line_code: e.target.value }))}>
                    <option value="ALL">全部产线</option>
                    {sortedLines.map((l) => <option key={txt(l.line_code)} value={txt(l.line_code)}>{txt(l.line_name).startsWith(txt(l.line_code)) ? txt(l.line_name) : `${txt(l.line_code)} ${txt(l.line_name)}`}</option>)}
                  </select>
                </label>
                <label>耗时(分钟)<input className="text-input tnum" style={{ width: 78 }} type="number" min={0} max={240} value={asymForm.setup_minutes} onChange={(e) => setAsymForm((f) => ({ ...f, setup_minutes: e.target.value }))} data-cc-asym-min="1" /></label>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><input type="checkbox" checked={asymForm.cip_required} onChange={(e) => setAsymForm((f) => ({ ...f, cip_required: e.target.checked }))} /> 需 <TermTip term="CIP" label="CIP" /></label>
                <label>说明<input className="text-input" style={{ width: 130 }} placeholder="如 过敏原冲洗" value={asymForm.note} onChange={(e) => setAsymForm((f) => ({ ...f, note: e.target.value }))} /></label>
                <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'asym'} onClick={() => void saveAsymmetricChangeover()} data-cc-asym-save="1">{busy === 'asym' ? '保存中…' : '保存规则'}</button>
              </div>
              <div className="tbl-wrap" style={{ marginTop: 8 }}>
                <table className="tbl cc-table">
                  <thead><tr><th>前序</th><th>后序</th><th>产线</th><th>耗时</th><th><TermTip term="CIP" label="CIP" /></th><th>说明</th><th /></tr></thead>
                  <tbody>
                    {sortedAsymmetric.length === 0 && (
                      <tr><td colSpan={7} className="cc-empty">暂无非对称换线规则，可在上方新增</td></tr>
                    )}
                    {sortedAsymmetric.map((r, i) => (
                      <tr key={`${txt(r.id)}-${txt(r.from_tag)}-${txt(r.to_tag)}-${i}`}>
                        <td><strong>{txt(r.from_tag)}</strong></td>
                        <td><strong>{txt(r.to_tag)}</strong></td>
                        <td>{txt(r.line_code, 'ALL') === 'ALL' ? '全部产线' : txt(r.line_code)}</td>
                        <td className="tnum">{fmtNum(num(r.setup_minutes), 0)} 分钟</td>
                        <td><span className={`pill ${num(r.cip_required) ? 'pill-warn' : 'pill-neutral'}`}>{num(r.cip_required) ? '需 CIP' : '常规'}</span></td>
                        <td>{txt(r.note) || '—'}</td>
                        <td className="cc-row-actions">
                          <button type="button" className="btn btn-xs btn-soft" onClick={() => setAsymForm({ from_tag: txt(r.from_tag), to_tag: txt(r.to_tag), line_code: txt(r.line_code, 'ALL'), setup_minutes: String(num(r.setup_minutes, 30)), cip_required: Boolean(num(r.cip_required)), note: txt(r.note) })}>编辑</button>
                          <button type="button" className="btn btn-xs btn-ghost" disabled={busy === 'asym-del'} onClick={() => void deleteAsymmetricChangeover(r)}>删除</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="card cc-card">
              <div className="cc-card-head"><div><h3>通用换线场景</h3><p>未命中专属属性矩阵时的兜底换线耗时。</p></div></div>
              <div className="tbl-wrap">
                <table className="tbl cc-table">
                  <thead><tr><th>场景</th><th>时长(min)</th><th>说明</th><th>适用范围</th><th /></tr></thead>
                  <tbody>
                    {boot.master.changeover.map((c) => (
                      <tr key={txt(c.scenario)}>
                        <td><strong>{txt(c.scenario)}</strong></td>
                        <td><input className="text-input tnum" style={{ width: 82 }} type="number" value={txt(c.duration_min)} onChange={(e) => setBoot((b) => (b ? { ...b, master: { ...b.master, changeover: b.master.changeover.map((x) => (txt(x.scenario) === txt(c.scenario) ? { ...x, duration_min: e.target.value } : x)) } } : b))} /></td>
                        <td><input className="text-input" value={txt(c.description)} onChange={(e) => setBoot((b) => (b ? { ...b, master: { ...b.master, changeover: b.master.changeover.map((x) => (txt(x.scenario) === txt(c.scenario) ? { ...x, description: e.target.value } : x)) } } : b))} /></td>
                        <td><input className="text-input" value={txt(c.applicable)} onChange={(e) => setBoot((b) => (b ? { ...b, master: { ...b.master, changeover: b.master.changeover.map((x) => (txt(x.scenario) === txt(c.scenario) ? { ...x, applicable: e.target.value } : x)) } } : b))} /></td>
                        <td className="cc-row-actions">
                          <button type="button" className="btn btn-xs btn-primary" disabled={busy === `co-${txt(c.scenario)}`} onClick={() => void saveChangeover(c)}>保存</button>
                          <button type="button" className="btn btn-xs btn-ghost" disabled={busy === `co-${txt(c.scenario)}`} onClick={() => void saveChangeover(c, true)}>删除</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="cc-inline-form">
                <input className="text-input" placeholder="新场景名称，如 乳品 CIP" value={cdDraft.scenario} onChange={(e) => setCdDraft((d) => ({ ...d, scenario: e.target.value }))} />
                <input className="text-input tnum" style={{ width: 88 }} type="number" placeholder="分钟" value={cdDraft.duration_min} onChange={(e) => setCdDraft((d) => ({ ...d, duration_min: e.target.value }))} />
                <input className="text-input" placeholder="说明" value={cdDraft.description} onChange={(e) => setCdDraft((d) => ({ ...d, description: e.target.value }))} />
                <input className="text-input" placeholder="适用范围" value={cdDraft.applicable} onChange={(e) => setCdDraft((d) => ({ ...d, applicable: e.target.value }))} />
                <button type="button" className="btn btn-sm btn-primary" onClick={async () => { if (!cdDraft.scenario.trim()) { pushToast('warn', '请填写换线场景名称'); return; } await saveChangeover({ ...cdDraft, duration_min: Number(cdDraft.duration_min) }); setCdDraft({ scenario: '', duration_min: '15', description: '', applicable: '' }); }}>+ 新增场景</button>
              </div>
            </section>
          </>
        )}

        {tab === 'changeover' && getSub('changeover', 'matrix') === 'bom' && (
          <section className="card cc-card">
            <div className="cc-card-head">
              <div><h3>多级 BOM 配料单</h3><p>支持原料、包材与半成品节点，净需求展开与齐套检查自动递归。</p></div>
              <label className="cc-inline-field">选择 SKU
                <select className="text-input" value={bomSku} onChange={(e) => setBomSku(e.target.value)}>
                  {skuChoices.filter((s) => txt(s.status) !== '半成品').map((s) => <option key={txt(s.sku_id)} value={txt(s.sku_id)}>{txt(s.sku_id)} · {txt(s.sku_name)}</option>)}
                </select>
              </label>
            </div>
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>物料编码</th><th>名称</th><th>单位</th><th>单耗</th><th>类型</th><th>阶段</th><th /></tr></thead>
                <tbody>
                  {bomRows.map((it, idx) => (
                    <tr key={idx}>
                      <td><input className="text-input" value={txt(it.material_id)} onChange={(e) => setBomRows((rows) => rows.map((r, i) => (i === idx ? { ...r, material_id: e.target.value } : r)))} /></td>
                      <td><input className="text-input" value={txt(it.material_name)} onChange={(e) => setBomRows((rows) => rows.map((r, i) => (i === idx ? { ...r, material_name: e.target.value } : r)))} /></td>
                      <td><input className="text-input" style={{ width: 60 }} value={txt(it.unit)} onChange={(e) => setBomRows((rows) => rows.map((r, i) => (i === idx ? { ...r, unit: e.target.value } : r)))} /></td>
                      <td><input className="text-input tnum" style={{ width: 76 }} type="number" step="0.001" value={txt(it.usage_per_unit)} onChange={(e) => setBomRows((rows) => rows.map((r, i) => (i === idx ? { ...r, usage_per_unit: e.target.value } : r)))} /></td>
                      <td>
                        <select className="text-input" value={txt(it.child_type, '原料')} onChange={(e) => setBomRows((rows) => rows.map((r, i) => (i === idx ? { ...r, child_type: e.target.value } : r)))}>
                          <option value="原料">原料</option><option value="包材">包材</option><option value="半成品">半成品</option>
                        </select>
                      </td>
                      <td><input className="text-input" style={{ width: 84 }} value={txt(it.stage_name)} onChange={(e) => setBomRows((rows) => rows.map((r, i) => (i === idx ? { ...r, stage_name: e.target.value } : r)))} /></td>
                      <td><button type="button" className="btn btn-xs btn-ghost" onClick={() => setBomRows((rows) => rows.filter((_, i) => i !== idx))}>删除</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="cc-actions">
              <button type="button" className="btn btn-sm btn-soft" onClick={() => setBomRows((rows) => [...rows, { material_id: '', material_name: '', unit: 'kg', usage_per_unit: 0, child_type: '原料', stage_name: '' }])}>+ 添加物料</button>
              <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'bom'} onClick={() => void saveBom()}>{busy === 'bom' ? '保存中…' : '保存 BOM'}</button>
            </div>
          </section>
        )}

        {tab === 'changeover' && getSub('changeover', 'matrix') === 'units' && (
          <section className="card cc-card" id="cc-units">
            <div className="cc-card-head">
              <div><h3>SKU 多单位换算</h3><p>维护基础单位（{_uom}）与辅助单位的折算系数。</p></div>
              <label className="cc-inline-field">选择商品
                <select className="text-input" value={unitSku} onChange={(e) => setUnitSku(e.target.value)} data-cc-unit-sku>
                  {boot.units.map((u) => <option key={u.sku_id} value={u.sku_id}>{u.sku_id} · {u.sku_name}（{u.category}）</option>)}
                </select>
              </label>
            </div>
            <div className="cc-inline-form">
              <label>基础单位<input className="text-input" style={{ width: 90 }} value={unitBase} onChange={(e) => setUnitBase(e.target.value)} data-cc-unit-base /></label>
              {unitRows.map((r, idx) => (
                <div key={idx} className="cc-unit-row">
                  <span>1</span>
                  <input className="text-input" style={{ width: 72 }} placeholder="如 瓶" value={r.unit_name} onChange={(e) => setUnitRows((rows) => rows.map((x, i) => (i === idx ? { ...x, unit_name: e.target.value } : x)))} />
                  <span>=</span>
                  <input className="text-input tnum" style={{ width: 88 }} type="number" step="0.001" value={r.factor_to_base} onChange={(e) => setUnitRows((rows) => rows.map((x, i) => (i === idx ? { ...x, factor_to_base: e.target.value } : x)))} />
                  <span>{unitBase}</span>
                  <button type="button" className="btn btn-xs btn-soft" onClick={() => setUnitRows((rows) => rows.filter((_, i) => i !== idx))}>删除</button>
                </div>
              ))}
              <button type="button" className="btn btn-sm btn-soft" onClick={() => setUnitRows((rows) => [...rows, { unit_name: '', factor_to_base: '1', notes: '' }])}>+ 添加单位</button>
              <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'units'} onClick={() => void saveUnits()} data-cc-save-units="1">{busy === 'units' ? '保存中…' : '保存换算'}</button>
            </div>
          </section>
        )}

        {tab === 'changeover' && getSub('changeover', 'matrix') === 'analog' && (
          <section className="card cc-card">
            <div className="cc-card-head"><div><h3>新品冷启动类比映射</h3><p>历史销量不足的新品按指定类比单品或同品类均值生成初始预测。</p></div></div>
            <div className="cc-inline-form">
              <label>新品 SKU
                <select className="text-input" value={analogSku} onChange={(e) => setAnalogSku(e.target.value)}>
                  {skuChoices.map((s) => <option key={txt(s.sku_id)} value={txt(s.sku_id)}>{txt(s.sku_id)} · {txt(s.sku_name)}</option>)}
                </select>
              </label>
              <label>类比商品
                <select className="text-input" value={analogTarget} onChange={(e) => setAnalogTarget(e.target.value)}>
                  <option value="">同品类自动均值</option>
                  {skuChoices.map((s) => <option key={txt(s.sku_id)} value={txt(s.sku_id)}>{txt(s.sku_id)} · {txt(s.sku_name)}</option>)}
                </select>
              </label>
              <label>缩放系数<input className="text-input tnum" style={{ width: 80 }} type="number" step="0.05" value={analogScale} onChange={(e) => setAnalogScale(e.target.value)} /></label>
              <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'analog'} onClick={() => void saveAnalog()}>保存映射</button>
            </div>
            <div className="cc-hint-line" style={{ marginTop: 10 }}>
              当前映射：{boot.analog_map.length === 0 ? '暂无（默认按同品类均值）' : boot.analog_map.map((a) => `${txt(a.sku_id)} ← ${txt(a.analog_sku_id)} ×${txt(a.scale_factor)}`).join('；')}
            </div>
          </section>
        )}

        {/* ==================== 4. 核心计划参数 ==================== */}
        {tab === 'rules' && (
          <>
            <section className="card cc-card">
              <div className="cc-card-head">
                <div><h3>高频核心参数</h3><p>最近更新：{boot.rules.updated_by} · {boot.rules.updated_at}（含安全库存、<TermTip term="MOQ" label="MOQ" /> 最小起产批量与冻结期规则）</p></div>
                <span className="pill pill-neutral">{effectiveCoreFields.length} 项</span>
              </div>
              <div className="cc-rule-grid">
                {effectiveCoreFields.map((f) => (
                  <div className="cc-rule-field" key={f.key}>
                    <div className="cc-rule-label">
                      <strong>{f.label}</strong>
                      {f.help && <span>{f.help}</span>}
                    </div>
                    <FieldInput field={f} value={ruleDraft[f.key]} onChange={(v) => setRuleDraft((d) => ({ ...d, [f.key]: v }))} dataAttr={`${f._group}.${f.key}`} />
                  </div>
                ))}
              </div>
            </section>

            {advFieldCount > 0 && (
              <button type="button" className="settings-adv-toggle" onClick={() => setShowAdvRules((v) => !v)}>
                <span>{showAdvRules ? '收起高级计划参数' : `展开高级计划参数（${advFieldCount} 项低频参数）`}</span>
                <span>{showAdvRules ? '▲' : '▼'}</span>
              </button>
            )}

            {showAdvRules && advRuleGroups.map((g) => (
              <section className="card cc-card" key={g.group_key} id={`cc-rule-${g.group_key}`}>
                <div className="cc-card-head">
                  <div><h3>{g.title}</h3><p>{g.subtitle}</p></div>
                  <span className="pill pill-neutral">{g.fields.length} 项</span>
                </div>
                <div className="cc-rule-grid">
                  {g.fields.map((f) => (
                    <div className="cc-rule-field" key={f.key}>
                      <div className="cc-rule-label">
                        <strong>{f.label}</strong>
                        {f.help && <span>{f.help}</span>}
                      </div>
                      <FieldInput field={f} value={ruleDraft[f.key]} onChange={(v) => setRuleDraft((d) => ({ ...d, [f.key]: v }))} dataAttr={`${g.group_key}.${f.key}`} />
                    </div>
                  ))}
                </div>
              </section>
            ))}
          </>
        )}

        {/* ==================== 5. 客户效期规则（唯一入口） ==================== */}
        {tab === 'customer' && (
          <section className="card cc-card" data-cc-master-cust-rules="1">
            <div className="cc-inline-form">
              <label>客户名称<input className="text-input" style={{ width: 130 }} placeholder="如 山姆会员店" value={custRuleForm.customer_name} onChange={(e) => setCustRuleForm((f) => ({ ...f, customer_name: e.target.value }))} data-cc-cr-cust="1" /></label>
              <label>销售渠道<input className="text-input" style={{ width: 100 }} placeholder="如 KA/电商" value={custRuleForm.channel} onChange={(e) => setCustRuleForm((f) => ({ ...f, channel: e.target.value }))} data-cc-cr-chan="1" /></label>
              <label>允收红线(%)<input className="text-input tnum" style={{ width: 82 }} type="number" step="0.1" min={10} max={99} value={custRuleForm.min_accept_pct} onChange={(e) => setCustRuleForm((f) => ({ ...f, min_accept_pct: e.target.value }))} data-cc-cr-pct="1" /></label>
              <label>质检放行(h)<input className="text-input tnum" style={{ width: 72 }} type="number" min={0} max={168} value={custRuleForm.qa_hold_hours} onChange={(e) => setCustRuleForm((f) => ({ ...f, qa_hold_hours: e.target.value }))} /></label>
              <label>优先级<input className="text-input tnum" style={{ width: 64 }} type="number" min={1} max={999} value={custRuleForm.priority} onChange={(e) => setCustRuleForm((f) => ({ ...f, priority: e.target.value }))} /></label>
              <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'cust-rule'} onClick={() => void saveCustomerRule()} data-cc-cr-save="1">{busy === 'cust-rule' ? '保存中…' : custRuleForm.rule_id ? '更新规则' : '新增规则'}</button>
              {custRuleForm.rule_id && (
                <button type="button" className="btn btn-sm btn-ghost" onClick={() => setCustRuleForm({ rule_id: '', customer_name: '', channel: '', min_accept_pct: '66.7', qa_hold_hours: '0', priority: '50' })}>取消</button>
              )}
            </div>
            <div className="tbl-wrap" style={{ marginTop: 12 }}>
              <table className="tbl cc-table">
                <thead><tr><th>规则号</th><th>客户</th><th>渠道</th><th>剩余效期允收红线</th><th>专属质检放行(h)</th><th>优先级</th><th /></tr></thead>
                <tbody>
                  {boot.customer_rules.length === 0 && (
                    <tr><td colSpan={7} className="cc-empty">暂无客户专属规则，默认按全局效期红线执行</td></tr>
                  )}
                  {boot.customer_rules.map((r) => (
                    <tr key={txt(r.rule_id)}>
                      <td className="tnum">{txt(r.rule_id)}</td>
                      <td><strong>{txt(r.customer_name) || '任意客户'}</strong></td>
                      <td>{txt(r.channel) || '任意渠道'}</td>
                      <td className="tnum">{fmtNum(num(r.min_accept_pct), 1)}%</td>
                      <td className="tnum">{txt(r.qa_hold_hours)}</td>
                      <td className="tnum">{txt(r.priority)}</td>
                      <td className="cc-row-actions">
                        <button type="button" className="btn btn-xs btn-soft" onClick={() => setCustRuleForm({ rule_id: txt(r.rule_id), customer_name: txt(r.customer_name), channel: txt(r.channel), min_accept_pct: String(num(r.min_accept_pct, 66.7)), qa_hold_hours: String(num(r.qa_hold_hours, 0)), priority: String(num(r.priority, 50)) })}>编辑</button>
                        <button type="button" className="btn btn-xs btn-ghost" disabled={busy === 'cust-rule-del'} onClick={() => void deleteCustomerRule(txt(r.rule_id))}>删除</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {/* ==================== 6. 数据导入与对账 ==================== */}
        {tab === 'data' && getSub('data', 'import') === 'import' && (
          <>
            <section className="card cc-card">
              <div className="cc-card-head">
                <div><h3>上传业务表格</h3><p>支持 CSV / XLSX，正常行直接入库，异常行自动进入下方隔离区。</p></div>
                <label className="btn btn-sm btn-primary cc-upload-btn">
                  {busy === 'upload' ? '上传校验中…' : '选择文件并上传'}
                  <input type="file" accept=".csv,.xlsx,.xlsm" data-cc-upload="1" style={{ display: 'none' }} disabled={busy === 'upload'} onChange={(e) => { const f = e.target.files?.[0] || null; e.target.value = ''; void handleUpload(f); }} />
                </label>
              </div>
              {uploadResult && (
                <div className="cc-upload-result">
                  <strong>{txt(uploadResult.message)}</strong>
                  <span>批次 {txt(uploadResult.batch_id)} · 总行 {txt(uploadResult.total_rows)} · 新增 {txt(uploadResult.inserted_rows)} / 更新 {txt(uploadResult.updated_rows)} / 隔离 {txt(uploadResult.quarantined_rows)}</span>
                </div>
              )}
            </section>

            <section className="card cc-card" id="cc-quarantine">
              <div className="cc-card-head">
                <div><h3>异常数据隔离区</h3><p>修正后重新校验通过即写入主表。</p></div>
                <span className="pill pill-warn">{boot.quarantine.pending_count} 条待处理</span>
              </div>
              <div className="tbl-wrap">
                <table className="tbl cc-table">
                  <thead><tr><th>发现时间</th><th>来源</th><th>对象</th><th>异常原因</th><th>状态</th><th>操作</th></tr></thead>
                  <tbody>
                    {boot.quarantine.items.length === 0 && (
                      <tr><td colSpan={6} className="cc-empty">当前没有待处理的异常导入行</td></tr>
                    )}
                    {boot.quarantine.items.map((q) => (
                      <tr key={txt(q.item_id)}>
                        <td className="tnum">{txt(q.detected_at)}</td>
                        <td>{txt(q.source_system)}</td>
                        <td>{txt(q.entity)}</td>
                        <td className="cc-issue-cell">{txt(q.issue)}</td>
                        <td><span className={`pill ${txt(q.status) === '待处置' ? 'pill-warn' : 'pill-ok'}`}>{txt(q.status)}</span></td>
                        <td>
                          {txt(q.status) === '待处置' ? (
                            <div className="cc-row-actions">
                              <button type="button" className="btn btn-xs btn-primary" data-cc-fix={txt(q.item_id)} onClick={() => {
                                const raw = (q.raw_fields as Dict) || {};
                                const get = (keys: string[]) => { for (const k of keys) { if (raw[k] !== undefined && raw[k] !== null && String(raw[k]).trim() !== '') return String(raw[k]); } return ''; };
                                setQuarantineFix({ item: q, fields: { sku_id: get(['SKU', 'sku_id', '商品编码', 'sku']), week_start: get(['周起始', '日期', 'date', 'week_start']), actual_qty: get(['销量', 'actual_qty', '数量', 'qty']), unit: get(['单位', 'unit']), channel: get(['渠道', 'channel']), warehouse_code: get(['仓库编码', '仓库', 'warehouse_code', 'warehouse']) } });
                              }}>修正</button>
                              <button type="button" className="btn btn-xs btn-ghost" onClick={() => apiPost(`/config-center/quarantine/${encodeURIComponent(txt(q.item_id))}/ignore`, { actor: currentUser.display_name }).then(() => { pushToast('ok', '已忽略'); load(); }).catch((e: Error) => pushToast('err', e.message))}>忽略</button>
                            </div>
                          ) : <span className="cc-muted">{txt(q.resolved_at)}</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}

        {tab === 'data' && getSub('data', 'import') === 'recon' && (
          <section className="card cc-card">
            <div className="cc-card-head">
              <div><h3>ERP / WMS 每日账实对账</h3><p>差异超过 {boot.reconciliation.threshold_pct}% 触发熔断保护。</p></div>
              <button type="button" className="btn btn-sm btn-primary" onClick={() => apiPost('/governance/reconciliation/run').then(() => { pushToast('ok', '已完成对账'); load(); }).catch((e: Error) => pushToast('err', e.message))}>立即对账</button>
            </div>
            <div className="cc-kpi-row cc-kpi-row-compact" style={{ marginBottom: 12 }}>
              <div className="cc-kpi"><span>ERP 账面</span><strong>{fmtNum(num(boot.reconciliation.today.erp_qty), 0)}</strong><small> {_uom}</small></div>
              <div className="cc-kpi"><span>WMS 实盘</span><strong>{fmtNum(num(boot.reconciliation.today.wms_qty), 0)}</strong><small> {_uom}</small></div>
              <div className="cc-kpi"><span>差异率</span><strong>{txt(boot.reconciliation.today.diff_pct)}%</strong><small>{txt(boot.reconciliation.today.status)}</small></div>
            </div>
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>对账日</th><th>ERP</th><th>WMS</th><th>差异率</th><th>状态</th><th>说明</th></tr></thead>
                <tbody>
                  {boot.reconciliation.history.slice().reverse().map((r) => (
                    <tr key={txt(r.recon_date)}><td className="tnum">{txt(r.recon_date)}</td><td className="tnum">{fmtNum(num(r.erp_qty), 0)}</td><td className="tnum">{fmtNum(num(r.wms_qty), 0)}</td><td className="tnum">{txt(r.diff_pct)}%</td><td><span className={`pill ${txt(r.status) === '熔断' ? 'pill-risk' : 'pill-ok'}`}>{txt(r.status)}</span></td><td className="cc-issue-cell">{txt(r.note)}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {tab === 'data' && getSub('data', 'import') === 'sources' && (
          <section className="card cc-card">
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>数据源</th><th>类型</th><th>接入方式</th><th>同步频率</th><th>状态</th></tr></thead>
                <tbody>
                  {boot.data_sources.map((d) => (
                    <tr key={txt(d.source_name)}><td><strong>{txt(d.source_name)}</strong></td><td>{txt(d.source_type)}</td><td>{txt(d.mode)}</td><td>{txt(d.frequency)}</td><td><span className={`pill ${txt(d.status) === '正常' ? 'pill-ok' : 'pill-warn'}`}>{txt(d.status)}</span></td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {/* ==================== 7. 快照与审计 ==================== */}
        {tab === 'audit' && getSub('audit', 'snapshots') === 'snapshots' && (
          <section className="card cc-card">
            <div className="cc-card-head">
              <div><h3>安全快照</h3><p>可随时一键回滚至历史规则与计划状态。</p></div>
              <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'snapshot'} onClick={() => void createSnapshot()}>{busy === 'snapshot' ? '创建中…' : '+ 创建快照'}</button>
            </div>
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>快照号</th><th>域</th><th>说明</th><th>操作人</th><th>状态</th><th>时间</th><th /></tr></thead>
                <tbody>
                  {boot.snapshots.items.length === 0 && <tr><td colSpan={7} className="cc-empty">暂无安全快照</td></tr>}
                  {boot.snapshots.items.map((sn) => (
                    <tr key={txt(sn.snapshot_id)}>
                      <td className="tnum"><strong>{txt(sn.snapshot_id)}</strong></td><td>{txt(sn.domain)}</td><td>{txt(sn.action_label)}</td><td>{['undefined', 'null', 'None', ''].includes(txt(sn.actor)) ? '系统' : txt(sn.actor)}</td>
                      <td><span className={`pill ${txt(sn.status) === '可回滚' ? 'pill-ok' : 'pill-neutral'}`}>{txt(sn.status)}</span></td>
                      <td className="tnum">{txt(sn.created_at).slice(0, 19)}</td>
                      <td>{txt(sn.status) === '可回滚' && <button type="button" className="btn btn-xs btn-soft" disabled={busy === `snap-${txt(sn.snapshot_id)}`} onClick={() => void rollbackSnapshot(txt(sn.snapshot_id))}>一键回滚</button>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {tab === 'audit' && getSub('audit', 'snapshots') === 'changes' && (
          <section className="card cc-card">
            <div className="cc-cr-list">
              {boot.change_requests.items.length === 0 && <div className="cc-empty">暂无变更审批单</div>}
              {boot.change_requests.items.map((cr) => {
                const diffs = Array.isArray(cr.diff) ? (cr.diff as Dict[]) : [];
                return (
                  <div key={txt(cr.cr_no)} className={`cc-cr-item ${txt(cr.status) === '待审批' ? 'pending' : ''}`} data-cc-cr={txt(cr.cr_no)}>
                    <div className="cc-cr-head">
                      <div>
                        <strong className="tnum">{txt(cr.cr_no)}</strong>
                        <span className={`pill ${txt(cr.status) === '待审批' ? 'pill-warn' : txt(cr.status) === '已批准' ? 'pill-ok' : 'pill-neutral'}`}>{txt(cr.status)}</span>
                        <span className="cc-cr-scenario">{txt(cr.scenario)} · {txt(cr.actor)} · {txt(cr.created_at).slice(0, 19)}</span>
                      </div>
                      {txt(cr.status) === '待审批' && (
                        <div className="cc-row-actions">
                          <button type="button" className="btn btn-xs btn-primary" disabled={busy === `cr-${txt(cr.cr_no)}`} data-cc-approve-cr={txt(cr.cr_no)} onClick={() => void decideCr(txt(cr.cr_no), 'approve')}>批准生效</button>
                          <button type="button" className="btn btn-xs btn-ghost" disabled={busy === `cr-${txt(cr.cr_no)}`} data-cc-reject-cr={txt(cr.cr_no)} onClick={() => void decideCr(txt(cr.cr_no), 'reject')}>驳回</button>
                        </div>
                      )}
                    </div>
                    {diffs.length > 0 && (
                      <table className="tbl cc-table cc-diff-table">
                        <thead><tr><th>字段</th><th>变更前</th><th>变更后</th></tr></thead>
                        <tbody>
                          {diffs.map((d, i) => <tr key={i}><td>{txt(d.label, txt(d.key))}</td><td className="cc-before">{txt(d.before)}</td><td className="cc-after">{txt(d.after)}</td></tr>)}
                        </tbody>
                      </table>
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {tab === 'audit' && getSub('audit', 'snapshots') === 'logs' && (
          <section className="card cc-card">
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>变更前</th><th>变更后</th><th>状态</th></tr></thead>
                <tbody>
                  {(boot.audit_logs || []).map((a) => (
                    <tr key={txt(a.id)}><td className="tnum">{txt(a.logged_at)}</td><td>{txt(a.actor)}</td><td><span className="pill pill-neutral">{txt(a.action_type)}</span></td><td>{txt(a.target_obj)}</td><td className="cc-issue-cell">{txt(a.before_val)}</td><td className="cc-issue-cell">{txt(a.after_val)}</td><td>{txt(a.approval_status)}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {/* ==================== 8. AI 与排障 ==================== */}
        {tab === 'ai' && getSub('ai', 'llm') === 'llm' && (
          <div className="cc-grid-2">
            <section className="card cc-card">
              <div className="cc-card-head">
                <div><h3>大模型服务接入</h3><p>支持 OpenAI 兼容协议，密钥脱敏存储。</p></div>
                <span className={`pill ${llm?.has_api_key ? 'pill-ok' : 'pill-warn'}`}>{llm?.has_api_key ? '已配置' : '待配置'}</span>
              </div>
              <div className="cc-form-grid">
                <label>服务预设
                  <select className="text-input" value={llmDraft.provider_preset} onChange={(e) => setLlmDraft((d) => ({ ...d, provider_preset: e.target.value }))}>
                    {(llm?.presets || []).map((p, i) => { const code = txt(p.code || p.preset, `preset${i}`); return <option key={code} value={code}>{txt(p.name, code)}</option>; })}
                    {(!llm?.presets || llm.presets.length === 0) && <option value="qwen">通义千问（兼容模式）</option>}
                  </select>
                </label>
                <label>Base URL<input className="text-input" value={llmDraft.base_url} onChange={(e) => setLlmDraft((d) => ({ ...d, base_url: e.target.value }))} /></label>
                <label>模型名称<input className="text-input" value={llmDraft.model} onChange={(e) => setLlmDraft((d) => ({ ...d, model: e.target.value }))} /></label>
                <label>API Key（{llm?.api_key_masked || '未配置'}）<input className="text-input" type="password" placeholder="留空保留现有密钥" value={llmDraft.api_key} onChange={(e) => setLlmDraft((d) => ({ ...d, api_key: e.target.value }))} /></label>
                <label>温度<input className="text-input tnum" type="number" step="0.05" value={llmDraft.temperature} onChange={(e) => setLlmDraft((d) => ({ ...d, temperature: e.target.value }))} /></label>
                <label className="cc-check-label"><input type="checkbox" checked={llmDraft.enabled} onChange={(e) => setLlmDraft((d) => ({ ...d, enabled: e.target.checked }))} /> 启用模型服务</label>
              </div>
              <div className="cc-actions">
                <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'llm'} onClick={() => void saveLlm()}>{busy === 'llm' ? '保存中…' : '保存配置'}</button>
                <button type="button" className="btn btn-sm btn-soft" disabled={busy === 'llm-test'} onClick={() => void testLlm()}>{busy === 'llm-test' ? '测试中…' : '测试连通性'}</button>
              </div>
            </section>

            <section className="card cc-card">
              <div className="cc-card-head"><div><h3>外部系统连接器</h3><p>ERP / WMS / MES 接口运行状态。</p></div></div>
              <div className="tbl-wrap">
                <table className="tbl cc-table">
                  <thead><tr><th>名称</th><th>系统</th><th>方向</th><th>状态</th><th>上次同步</th></tr></thead>
                  <tbody>
                    {connectors.length === 0 && <tr><td colSpan={5} className="cc-empty">暂无外部连接器</td></tr>}
                    {connectors.map((c) => (
                      <tr key={c.connector_id}><td><strong>{c.name}</strong></td><td>{c.system_type}</td><td>{c.direction}</td><td><span className={`pill ${c.last_status.includes('失败') ? 'pill-risk' : c.is_enabled ? 'pill-ok' : 'pill-neutral'}`}>{c.is_enabled ? c.last_status : '已停用'}</span></td><td className="tnum">{c.last_sync_at || '—'}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        )}

        {tab === 'ai' && getSub('ai', 'llm') === 'trace' && (
          <section className="card cc-card">
            <div className="cc-card-head">
              <div><h3>AI 执行证据链</h3><p>查看每次 AI 问答、清洗与排产诊断的输入、工具调用、成本与反馈。</p></div>
              <div className="cc-row-actions">
                <button type="button" className="btn btn-sm btn-soft" disabled={busy === 'cleaning'} onClick={() => void runCleaningDiag()}>{busy === 'cleaning' ? '诊断中…' : '清洗诊断'}</button>
                <button type="button" className="btn btn-sm btn-soft" disabled={busy === 'apsdiag'} onClick={() => void runApsDiag()}>{busy === 'apsdiag' ? '诊断中…' : '排产诊断'}</button>
              </div>
            </div>
            <div className="cc-trace-ask">
              <input className="text-input" placeholder="输入业务问题测试 AI 证据链…" value={askText} onChange={(e) => setAskText(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && busy !== 'ask') void askAi(); }} data-cc-ask-input="1" />
              <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'ask'} onClick={() => void askAi()} data-cc-ask-btn="1">{busy === 'ask' ? '执行中…' : '执行测试'}</button>
            </div>
            <div className="cc-filter-row">
              <label>状态
                <select className="text-input" value={traceFilter.status} onChange={(e) => setTraceFilter((f) => ({ ...f, status: e.target.value }))} data-cc-trace-status>
                  <option value="all">全部</option><option value="ok">成功</option><option value="error">失败</option>
                </select>
              </label>
              <label>模块
                <select className="text-input" value={traceFilter.module} onChange={(e) => setTraceFilter((f) => ({ ...f, module: e.target.value }))} data-cc-trace-module>
                  {(() => {
                    const seen = new Set<string>(MODULE_OPTIONS.map((m) => m.value));
                    const extra = Object.keys(traceModuleCounts).filter((k) => !seen.has(k)).map((k) => ({ value: k, label: traceModuleLabels[k] || k }));
                    return [...MODULE_OPTIONS, ...extra].map((m) => {
                      const cnt = m.value === 'all' ? Object.values(traceModuleCounts).reduce((a, b) => a + b, 0) : traceModuleCounts[m.value];
                      return <option key={m.value} value={m.value}>{m.label}{cnt !== undefined && cnt > 0 ? ` (${cnt})` : ''}</option>;
                    });
                  })()}
                </select>
              </label>
              <button type="button" className="btn btn-sm btn-soft" onClick={() => loadTraces()}>刷新</button>
            </div>
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>时间</th><th>模块</th><th>任务</th><th>模型</th><th>状态</th><th>耗时</th><th>Token / 成本</th><th>反馈</th><th /></tr></thead>
                <tbody>
                  {traces.length === 0 && <tr><td colSpan={9} className="cc-empty">暂无执行记录</td></tr>}
                  {traces.map((t) => (
                    <tr key={t.trace_id} className="cc-trace-row" data-cc-trace-row={t.trace_id} onClick={() => void openTrace(t.trace_id)}>
                      <td className="tnum">{t.started_at}</td>
                      <td><span className="pill pill-neutral">{t.module_label}</span></td>
                      <td className="cc-issue-cell">{t.title}</td>
                      <td className="cc-muted">{t.model || t.mode || '—'}</td>
                      <td><span className={`pill ${t.status === 'error' ? 'pill-risk' : 'pill-ok'}`}>{t.status === 'error' ? '失败' : '成功'}</span></td>
                      <td className="tnum">{t.total_ms}ms</td>
                      <td className="tnum">{t.tokens.in}/{t.tokens.out}{(t.estimated_cost_yuan ?? 0) > 0 ? <span className="cc-muted"> · ¥{Number(t.estimated_cost_yuan).toFixed(4)}</span> : null}</td>
                      <td>{t.feedback ? <span className={`pill ${t.feedback.rating === 'up' ? 'pill-ok' : 'pill-risk'}`}>{t.feedback.rating === 'up' ? '👍 有帮助' : '👎 有偏差'}</span> : <span className="cc-muted">—</span>}</td>
                      <td><button type="button" className="btn btn-xs btn-soft" data-cc-open-trace={t.trace_id} onClick={(e) => { e.stopPropagation(); void openTrace(t.trace_id); }}>详情</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {tab === 'ai' && getSub('ai', 'llm') === 'models' && (
          <section className="card cc-card">
            <div className="cc-card-head"><div><h3>预测模型候选池（{boot.models.length} 个）</h3></div></div>
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>模型</th><th>类型</th><th>回测 <TermTip term="WAPE" label="WAPE" /></th><th>状态</th><th>适用品类</th></tr></thead>
                <tbody>
                  {boot.models.map((m, i) => (
                    <tr key={i}><td><strong>{txt(m.model_name || m.name || m.model_id)}</strong></td><td>{txt(m.model_type || m.family)}</td><td className="tnum">{fmtNum(num(m.backtest_wape), 2)}%</td><td>{txt(m.status || m.verdict)}</td><td>{txt(m.applicable_categories || m.category || '—')}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div style={{ marginTop: 14 }}><FactorStudioPanel /></div>
          </section>
        )}
      </div>

      {/* 产线编辑抽屉/弹窗（2 级交互） */}
      {lineModal && (
        <div className="cc-drawer-mask" onClick={() => setLineModal(null)}>
          <div className="cc-drawer" onClick={(e) => e.stopPropagation()} data-cc-line-modal="1">
            <div className="cc-drawer-head"><h3>{txt(lineModal.line_code) ? `编辑产线 ${txt(lineModal.line_code)}` : '新增产线'}</h3><button type="button" className="btn btn-xs btn-ghost" onClick={() => setLineModal(null)}>关闭</button></div>
            <div className="cc-form-grid">
              <label>产线名称<input className="text-input" value={txt(lineModal.line_name)} onChange={(e) => setLineModal((m) => (m ? { ...m, line_name: e.target.value } : m))} /></label>
              <label>所属工厂<select className="text-input" value={txt(lineModal.factory_code)} onChange={(e) => setLineModal((m) => (m ? { ...m, factory_code: e.target.value } : m))}>{boot.master.factories.map((f) => <option key={txt(f.factory_code)} value={txt(f.factory_code)}>{txt(f.factory_code)} · {txt(f.factory_name)}</option>)}</select></label>
              <label>品类<input className="text-input" value={txt(lineModal.category)} onChange={(e) => setLineModal((m) => (m ? { ...m, category: e.target.value } : m))} /></label>
              <label>班次说明<input className="text-input" value={txt(lineModal.shift_text)} onChange={(e) => setLineModal((m) => (m ? { ...m, shift_text: e.target.value } : m))} /></label>
              <label>每周工作日<input className="text-input tnum" type="number" min={1} max={7} value={txt(lineModal.workdays_per_wk)} onChange={(e) => setLineModal((m) => (m ? { ...m, workdays_per_wk: e.target.value } : m))} /></label>
              <label>每日工时(h)<input className="text-input tnum" type="number" step="0.5" value={txt(lineModal.hours_per_day)} onChange={(e) => setLineModal((m) => (m ? { ...m, hours_per_day: e.target.value } : m))} /></label>
              <label>标准节拍({_rateUom})<input className="text-input tnum" type="number" step="0.1" value={txt(lineModal.net_rate)} onChange={(e) => setLineModal((m) => (m ? { ...m, net_rate: e.target.value } : m))} /></label>
              <label>换线时长(min)<input className="text-input tnum" type="number" value={txt(lineModal.changeover_min)} onChange={(e) => setLineModal((m) => (m ? { ...m, changeover_min: e.target.value } : m))} /></label>
              <label>状态<select className="text-input" value={txt(lineModal.status, '启用')} onChange={(e) => setLineModal((m) => (m ? { ...m, status: e.target.value } : m))}><option value="启用">启用</option><option value="停用">停用</option></select></label>
              <label>备注<input className="text-input" value={txt(lineModal.notes)} onChange={(e) => setLineModal((m) => (m ? { ...m, notes: e.target.value } : m))} /></label>
            </div>
            <div className="cc-actions"><button type="button" className="btn btn-sm btn-primary" disabled={busy === 'line'} onClick={() => void saveLineModal()} data-cc-save-line="1">{busy === 'line' ? '保存中…' : '保存产线'}</button></div>
          </div>
        </div>
      )}

      {shiftModal && (
        <div className="cc-drawer-mask" onClick={() => setShiftModal(null)}>
          <div className="cc-drawer" onClick={(e) => e.stopPropagation()}>
            <div className="cc-drawer-head"><h3>{txt(shiftModal.id) ? '编辑班次/日历' : '新增班次/日历'}</h3><button type="button" className="btn btn-xs btn-ghost" onClick={() => setShiftModal(null)}>关闭</button></div>
            <div className="cc-form-grid">
              <label>类型<select className="text-input" value={txt(shiftModal.item_type, '班次')} onChange={(e) => setShiftModal((m) => (m ? { ...m, item_type: e.target.value } : m))}><option value="班次">班次</option><option value="日历例外">日历例外</option></select></label>
              <label>名称<input className="text-input" value={txt(shiftModal.name)} onChange={(e) => setShiftModal((m) => (m ? { ...m, name: e.target.value } : m))} /></label>
              <label>时间/时长<input className="text-input" value={txt(shiftModal.time_span)} onChange={(e) => setShiftModal((m) => (m ? { ...m, time_span: e.target.value } : m))} /></label>
              <label>适用范围<input className="text-input" value={txt(shiftModal.scope)} onChange={(e) => setShiftModal((m) => (m ? { ...m, scope: e.target.value } : m))} /></label>
              <label>是否可加班<select className="text-input" value={txt(shiftModal.overtime_ok, '否')} onChange={(e) => setShiftModal((m) => (m ? { ...m, overtime_ok: e.target.value } : m))}><option value="是">是</option><option value="否">否</option></select></label>
              <label>状态<input className="text-input" value={txt(shiftModal.status)} onChange={(e) => setShiftModal((m) => (m ? { ...m, status: e.target.value } : m))} /></label>
              <label>备注<input className="text-input" value={txt(shiftModal.notes)} onChange={(e) => setShiftModal((m) => (m ? { ...m, notes: e.target.value } : m))} /></label>
            </div>
            <div className="cc-actions"><button type="button" className="btn btn-sm btn-primary" disabled={busy === 'shift'} onClick={() => void saveShiftModal()}>保存</button></div>
          </div>
        </div>
      )}

      {downModal && (
        <div className="cc-drawer-mask" onClick={() => setDownModal(null)}>
          <div className="cc-drawer" onClick={(e) => e.stopPropagation()} data-cc-downtime-modal="1">
            <div className="cc-drawer-head"><h3>{txt(downModal.id) ? `编辑停机 #${txt(downModal.id)}` : '新增停机维护'}</h3><button type="button" className="btn btn-xs btn-ghost" onClick={() => setDownModal(null)}>关闭</button></div>
            <div className="cc-form-grid">
              <label>产线<select className="text-input" value={txt(downModal.line_code)} onChange={(e) => setDownModal((m) => (m ? { ...m, line_code: e.target.value } : m))}><option value="ALL">全部产线</option>{sortedLines.map((l) => <option key={txt(l.line_code)} value={txt(l.line_code)}>{txt(l.line_name).startsWith(txt(l.line_code)) ? txt(l.line_name) : `${txt(l.line_code)} ${txt(l.line_name)}`}</option>)}</select></label>
              <label>停机类型<input className="text-input" value={txt(downModal.down_type)} onChange={(e) => setDownModal((m) => (m ? { ...m, down_type: e.target.value } : m))} /></label>
              <label>开始日期<input className="text-input" type="date" value={txt(downModal.start_date)} onChange={(e) => setDownModal((m) => (m ? { ...m, start_date: e.target.value } : m))} /></label>
              <label>结束日期<input className="text-input" type="date" value={txt(downModal.end_date)} onChange={(e) => setDownModal((m) => (m ? { ...m, end_date: e.target.value } : m))} /></label>
              <label>影响工时(h)<input className="text-input tnum" type="number" step="0.5" value={txt(downModal.impact_h)} onChange={(e) => setDownModal((m) => (m ? { ...m, impact_h: e.target.value } : m))} /></label>
              <label>事件类别<select className="text-input" value={txt(downModal.event_category, 'PM')} onChange={(e) => setDownModal((m) => (m ? { ...m, event_category: e.target.value } : m))}><option value="PM">PM 计划检修</option><option value="BD">BD 突发故障</option><option value="PdM">PdM 预测预警</option></select></label>
              <label>原因<input className="text-input" value={txt(downModal.reason)} onChange={(e) => setDownModal((m) => (m ? { ...m, reason: e.target.value } : m))} /></label>
              <label>审批人<input className="text-input" value={txt(downModal.approver)} onChange={(e) => setDownModal((m) => (m ? { ...m, approver: e.target.value } : m))} /></label>
            </div>
            <div className="cc-actions"><button type="button" className="btn btn-sm btn-primary" disabled={busy === 'downtime'} onClick={() => void saveDowntimeModal()} data-cc-save-downtime="1">{busy === 'downtime' ? '保存中…' : '保存停机'}</button></div>
          </div>
        </div>
      )}

      {quarantineFix && (
        <div className="cc-drawer-mask" onClick={() => setQuarantineFix(null)}>
          <div className="cc-drawer" onClick={(e) => e.stopPropagation()} data-cc-qfix-modal="1">
            <div className="cc-drawer-head"><h3>修正异常行 {txt(quarantineFix.item.item_id)}</h3><button type="button" className="btn btn-xs btn-ghost" onClick={() => setQuarantineFix(null)}>关闭</button></div>
            <p className="cc-drawer-desc">异常原因：{txt(quarantineFix.item.issue)}。修正后提交会重新校验并真实写入销量主表。</p>
            <div className="cc-form-grid">
              <label>SKU 编码<input className="text-input" value={quarantineFix.fields.sku_id} onChange={(e) => setQuarantineFix((m) => (m ? { ...m, fields: { ...m.fields, sku_id: e.target.value } } : m))} /></label>
              <label>周起始/日期<input className="text-input" value={quarantineFix.fields.week_start} onChange={(e) => setQuarantineFix((m) => (m ? { ...m, fields: { ...m.fields, week_start: e.target.value } } : m))} /></label>
              <label>销量<input className="text-input" value={quarantineFix.fields.actual_qty} onChange={(e) => setQuarantineFix((m) => (m ? { ...m, fields: { ...m.fields, actual_qty: e.target.value } } : m))} /></label>
              <label>单位<input className="text-input" value={quarantineFix.fields.unit} onChange={(e) => setQuarantineFix((m) => (m ? { ...m, fields: { ...m.fields, unit: e.target.value } } : m))} /></label>
              <label>渠道<input className="text-input" value={quarantineFix.fields.channel} onChange={(e) => setQuarantineFix((m) => (m ? { ...m, fields: { ...m.fields, channel: e.target.value } } : m))} /></label>
              <label>仓库编码<input className="text-input" value={quarantineFix.fields.warehouse_code} onChange={(e) => setQuarantineFix((m) => (m ? { ...m, fields: { ...m.fields, warehouse_code: e.target.value } } : m))} /></label>
            </div>
            <div className="cc-actions">
              <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'qfix'} onClick={() => void submitQuarantineFix()} data-cc-submit-qfix="1">{busy === 'qfix' ? '校验并写入中…' : '校验通过并写回主表'}</button>
              <button type="button" className="btn btn-sm btn-ghost" onClick={() => setQuarantineFix(null)}>取消</button>
            </div>
          </div>
        </div>
      )}

      {traceDetail && (
        <div className="cc-drawer-mask" onClick={() => setTraceDetail(null)}>
          <div className="cc-drawer cc-drawer-wide" onClick={(e) => e.stopPropagation()} data-cc-trace-detail="1">
            <div className="cc-drawer-head">
              <div>
                <h3>执行证据链 · {traceDetail.trace_id}</h3>
                <div className="cc-muted">
                  {traceDetail.module_label} · {traceDetail.started_at} · 状态 {traceDetail.status === 'error' ? '失败' : '成功'} · 总耗时 {traceDetail.total_ms}ms · Token {traceDetail.tokens.in}↑/{traceDetail.tokens.out}↓（共 {traceDetail.tokens.total ?? (traceDetail.tokens.in + traceDetail.tokens.out)}） · 估算成本 ¥{Number(traceDetail.estimated_cost_yuan ?? 0).toFixed(4)} · 模型 {traceDetail.model || traceDetail.mode || '—'}
                </div>
              </div>
              <button type="button" className="btn btn-xs btn-ghost" onClick={() => setTraceDetail(null)}>关闭</button>
            </div>
            <div className="cc-evidence-block">
              <h4>1. 输入上下文</h4>
              <div className="cc-evidence-q">{traceDetail.question || '（无用户提问，为系统任务触发）'}</div>
              {Boolean(traceDetail.context) && Object.keys(traceDetail.context as Dict).length > 0 && <pre className="cc-pre">{pretty(traceDetail.context, 1600)}</pre>}
            </div>
            <div className="cc-evidence-block">
              <h4>2. 执行步骤（{traceDetail.steps.length} 步）</h4>
              {traceDetail.steps.map((st) => (
                <div key={st.step_index} className={`cc-step ${st.status === 'error' ? 'err' : ''}`}>
                  <div className="cc-step-head">
                    <strong>#{st.step_index} [{st.span_kind}] {st.name}</strong>
                    <span className={`pill ${st.status === 'error' ? 'pill-risk' : 'pill-ok'}`}>{st.status === 'error' ? '失败' : '成功'}</span>
                    <span className="cc-muted tnum">
                      {st.elapsed_ms}ms ({st.duration_pct ?? (traceDetail.total_ms > 0 ? Math.round((st.elapsed_ms / traceDetail.total_ms) * 1000) / 10 : 0)}%) · {st.started_at}
                    </span>
                  </div>
                  <div style={{ height: 4, background: 'rgba(148,163,184,0.2)', borderRadius: 4, margin: '4px 0 8px', overflow: 'hidden' }}>
                    <div
                      style={{
                        height: '100%',
                        width: `${Math.min(100, Math.max(2, Number(st.duration_pct ?? (traceDetail.total_ms > 0 ? (st.elapsed_ms / traceDetail.total_ms) * 100 : 0))))}%`,
                        background: st.status === 'error' ? '#ef4444' : '#3b82f6',
                        borderRadius: 4,
                      }}
                    />
                  </div>
                  <div className="cc-step-grid">
                    <div><label>入参 / 输入</label><pre className="cc-pre">{pretty(st.input, 2600)}</pre></div>
                    <div><label>输出 / 召回数据</label><pre className="cc-pre">{pretty(st.output || st.data_recalled, 4200)}</pre></div>
                  </div>
                  {(st.citations.length > 0 || st.rules.length > 0) && (
                    <div className="cc-step-cites">
                      {st.citations.map((c, i) => <span key={i} className="pill pill-neutral">引用 {txt(c.label || c.route || c)}</span>)}
                      {st.rules.map((r, i) => <span key={`r${i}`} className="pill pill-brand">{txt(r.rule_id || r.label)}：{txt(r.detail || r.label)}</span>)}
                    </div>
                  )}
                  {st.error && <div className="cc-error-box"><strong>错误：</strong>{st.error}{st.error_stack && <pre className="cc-pre">{st.error_stack}</pre>}</div>}
                </div>
              ))}
            </div>
            <div className="cc-evidence-block">
              <h4>3. 最终输出 / 决策依据</h4>
              <pre className="cc-pre cc-final-answer" data-cc-final-answer="1">{(traceDetail.final_answer || '（该任务无自然语言输出，详见上方步骤输出）').replace(/^#{1,6}\s*/gm, '').replace(/\*\*/g, '')}</pre>
              {traceDetail.citations.length > 0 && (
                <div className="cc-step-cites">
                  {traceDetail.citations.map((c, i) => <span key={i} className="pill pill-neutral">{txt(c.label || c.route)}</span>)}
                </div>
              )}
              {traceDetail.error && <div className="cc-error-box"><strong>异常摘要：</strong>{traceDetail.error}{traceDetail.error_stack && <pre className="cc-pre">{traceDetail.error_stack}</pre>}</div>}
            </div>
            <div className="cc-evidence-block" data-cc-trace-feedback="1">
              <h4>4. 业务员反馈标注（持续优化 AI 决策质量）</h4>
              <div className="cc-inline-form" style={{ alignItems: 'center' }}>
                <button
                  type="button"
                  className={`btn btn-sm ${fbRating === 'up' ? 'btn-primary' : 'btn-soft'}`}
                  disabled={fbSaving}
                  onClick={() => void saveTraceFeedback('up')}
                  data-cc-fb-up="1"
                >
                  👍 有帮助
                </button>
                <button
                  type="button"
                  className={`btn btn-sm ${fbRating === 'down' ? 'btn-danger' : 'btn-soft'}`}
                  disabled={fbSaving}
                  onClick={() => void saveTraceFeedback('down')}
                  data-cc-fb-down="1"
                >
                  👎 有偏差
                </button>
                <input
                  className="text-input"
                  style={{ flex: 1, minWidth: 220 }}
                  placeholder="补充反馈备注（如：缺料替代推荐准确 / 换线耗时估算偏低）"
                  value={fbComment}
                  onChange={(e) => setFbComment(e.target.value)}
                  data-cc-fb-comment="1"
                />
                {traceDetail.feedback?.updated_at && (
                  <span className="cc-muted">已标注 · {traceDetail.feedback.updated_at}</span>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
