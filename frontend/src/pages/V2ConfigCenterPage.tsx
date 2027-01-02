import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiGet, apiPost, isAbortError } from '../api/client';
import { useAppContext } from '../store/AppContext';
import {
  fetchV2Scopes,
  fmtNum,
  getExplicitV2Scope,
  pickV2Scope,
  rememberV2Scope,
  type V2AiRuleCompileResult,
  type V2ContextData,
  type V2ControlPlaneVersion,
  type V2DictionaryTerm,
  type V2ExperienceRule,
  type V2Scope,
  type V2ScopeOption,
} from '../utils/v2Api';

interface LineSummary {
  line_code: string;
  line_name?: string;
  line_type?: string;
}

interface MaintenanceWindow {
  line_code?: string;
  start?: string;
  date?: string;
  calendar_date?: string;
  deduct_hours?: number | string;
  hours?: number | string;
  downtime_deduct_hours?: number | string;
}

interface RuleActionRes {
  status?: string;
}

interface DictionaryPreview {
  term_code?: string;
  old_value?: number | null;
  new_value?: number | null;
  delta?: number | null;
  delta_pp?: number | null;
  by_item?: Record<string, number>;
  no_data?: boolean;
  reason?: string;
  message?: string;
  window_start?: string;
  window_end?: string;
  supported_metrics?: { term_code: string; display_name_zh: string }[];
}

interface DictionaryDraftRes {
  draft?: V2DictionaryTerm;
  preview?: DictionaryPreview;
}

interface Constraints5M1E {
  oee_factor?: Record<string, number>;
  fefo?: boolean;
  safety_stock_mode?: string;
  [key: string]: unknown;
}

interface ShiftsCalendar {
  week_pattern?: Array<{ weekday?: number; shift_hours?: number; overtime_cap_hours?: number }>;
  maintenance_windows?: MaintenanceWindow[];
  shutdown_days?: string[];
  [key: string]: unknown;
}

interface PlanningModePayload {
  default_plan_mode?: string;
  sku_overrides?: Record<string, string>;
}

interface LinesPayload {
  lines?: LineSummary[];
}

function useModalEscape(open: boolean, busy: boolean, onClose: () => void, ref: React.RefObject<HTMLDivElement | null>) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) {
        e.stopPropagation();
        onClose();
      }
    };
    const onDown = (e: MouseEvent) => {
      const node = ref.current;
      if (!busy && node && e.target instanceof Node && !node.contains(e.target)) onClose();
    };
    window.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onDown);
    return () => {
      window.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onDown);
    };
  }, [open, busy, onClose, ref]);
}

const DOMAIN_LABEL: Record<string, string> = {
  LINES: '产线配置',
  SHIFTS_CALENDAR: '班次日历',
  CONSTRAINTS_5M1E: '5M1E 约束',
  PLANNING_MODE: '计划模式',
};

function statusClass(status: string): string {
  const s = String(status || '').toUpperCase();
  if (s === 'ACTIVE' || s === 'PASSED' || s === 'OK') return 'is-ok';
  if (s === 'CONFLICT' || s === 'FAIL') return 'is-fail';
  if (s === 'DRAFT' || s === 'PENDING') return 'is-warn';
  return 'is-neutral';
}

function prettyJson(value: unknown): string {
  try {
    return JSON.stringify(value ?? {}, null, 2);
  } catch {
    return '{}';
  }
}

function ControlPlaneModal({
  ctx,
  versions,
  onClose,
  onDone,
}: {
  ctx: V2ContextData;
  versions: V2ControlPlaneVersion[];
  onClose: () => void;
  onDone: () => void;
}) {
  const modalRef = useRef<HTMLDivElement | null>(null);
  const [domain, setDomain] = useState('PLANNING_MODE');
  const [effectiveFrom, setEffectiveFrom] = useState(ctx.window.plan_start);
  const [summary, setSummary] = useState('配置中心新建版本');
  const active = versions.find((v) => v.config_domain === domain && v.status === 'ACTIVE');
  const [payloadText, setPayloadText] = useState(prettyJson(active?.payload_json || {}));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useModalEscape(true, busy, onClose, modalRef);

  const changeDomain = (next: string) => {
    setDomain(next);
    const nextActive = versions.find((v) => v.config_domain === next && v.status === 'ACTIVE');
    setPayloadText(prettyJson(nextActive?.payload_json || {}));
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    let payload: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(payloadText);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('必须为 JSON 对象');
      payload = parsed as Record<string, unknown>;
    } catch (err) {
      setError(`payload JSON 非法：${err instanceof Error ? err.message : '解析失败'}`);
      return;
    }
    setBusy(true);
    try {
      await apiPost('/v2/control-plane/versions', {
        tenant_id: ctx.tenant_id,
        config_domain: domain,
        payload_json: payload,
        effective_from: effectiveFrom,
        status: 'DRAFT',
        change_summary: summary,
      });
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : '新建配置版本失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="v2-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div ref={modalRef} className="v2-modal v2-modal-lg" role="dialog" aria-modal="true" aria-label="新建控制面配置版本" data-testid="v2-cp-modal">
        <div className="v2-modal-head">
          <div><span className="v2-eyebrow">版本化配置</span><h2>新建控制面配置版本</h2></div>
          <button type="button" className="v2-icon-btn" aria-label="关闭" onClick={onClose} disabled={busy}>×</button>
        </div>
        <form className="v2-form" onSubmit={submit}>
          <div className="v2-field-row">
            <label className="v2-field">
              <span>配置域</span>
              <select className="v2-select" value={domain} onChange={(e) => changeDomain(e.target.value)} data-testid="v2-cp-domain">
                {Object.entries(DOMAIN_LABEL).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
              </select>
            </label>
            <label className="v2-field">
              <span>生效日期 effective_from</span>
              <input className="v2-input" type="date" value={effectiveFrom} onChange={(e) => setEffectiveFrom(e.target.value)} required data-testid="v2-cp-effective-from" />
            </label>
          </div>
          <label className="v2-field">
            <span>变更说明</span>
            <input className="v2-input" value={summary} onChange={(e) => setSummary(e.target.value)} />
          </label>
          <label className="v2-field">
            <span>配置内容（JSON，保存为 DRAFT，再由列表确认生效）</span>
            <textarea className="v2-textarea" rows={12} value={payloadText} onChange={(e) => setPayloadText(e.target.value)} data-testid="v2-cp-payload" />
          </label>
          {error && <div className="v2-form-error">{error}</div>}
          <div className="v2-modal-actions">
            <button type="button" className="v2-btn v2-btn-ghost" onClick={onClose} disabled={busy}>取消</button>
            <button type="submit" className="v2-btn v2-btn-primary" disabled={busy} data-testid="v2-cp-save-draft">{busy ? '保存中…' : '保存草稿版本'}</button>
          </div>
        </form>
      </div>
    </div>
  );
}

function DictionaryModal({
  ctx,
  term,
  onClose,
  onDone,
}: {
  ctx: V2ContextData;
  term: V2DictionaryTerm;
  onClose: () => void;
  onDone: (message: string) => void;
}) {
  const modalRef = useRef<HTMLDivElement | null>(null);
  const isPlainTerm = String(term.term_category || '').toUpperCase() === 'TERM' && !String(term.formula_expression || '').trim();
  const [displayName, setDisplayName] = useState(term.display_name_zh || term.term_code);
  const [explanation, setExplanation] = useState(term.plain_explanation_zh || '');
  const [formula, setFormula] = useState(term.formula_expression || '');
  const [effectiveFrom, setEffectiveFrom] = useState(ctx.window.plan_start);
  const [dateTo, setDateTo] = useState(ctx.window.snapshot_date);
  const [preview, setPreview] = useState<DictionaryPreview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useModalEscape(true, busy, onClose, modalRef);

  const runPreview = async () => {
    setError('');
    if (isPlainTerm) {
      setError('纯术语词条仅维护白话释义，不执行 30 天历史公式回测');
      return;
    }
    if (!formula.trim()) {
      setError('公式不能为空');
      return;
    }
    setBusy(true);
    try {
      const data = await apiGet<DictionaryPreview>(`/v2/dictionary/terms/${encodeURIComponent(term.term_code)}/preview`, {
        tenant_id: ctx.tenant_id,
        candidate_formula_expression: formula,
        date_to: dateTo,
        days: 30,
      }, { noCache: true });
      setPreview(data);
      setConfirmed(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : '30 天历史影响试算失败');
    } finally {
      setBusy(false);
    }
  };

  const persist = async (activate: boolean) => {
    setError('');
    if (!explanation.trim()) {
      setError('业务白话释义不能为空');
      return;
    }
    if (!isPlainTerm) {
      if (activate && !preview) {
        setError('请先试算 30 天历史影响并确认后再生效');
        return;
      }
      if (activate && preview?.no_data) {
        setError('当前没有足够历史数据，无法确认生效');
        return;
      }
      if (activate && !confirmed) {
        setError('请先勾选确认 30 天历史影响与生效日期');
        return;
      }
    }
    setBusy(true);
    try {
      const draftRes = await apiPost<DictionaryDraftRes>(`/v2/dictionary/terms/${encodeURIComponent(term.term_code)}/drafts`, {
        tenant_id: ctx.tenant_id,
        display_name_zh: displayName,
        plain_explanation_zh: explanation,
        formula_expression: isPlainTerm ? '' : formula,
        term_category: term.term_category || undefined,
        effective_from: effectiveFrom,
        date_to: dateTo,
        days: 30,
      });
      if (activate) {
        const versionNo = draftRes?.draft?.version_no;
        if (versionNo == null) throw new Error('草稿版本号缺失');
        await apiPost(
          `/v2/dictionary/terms/${encodeURIComponent(term.term_code)}/versions/${versionNo}/activate?tenant_id=${encodeURIComponent(ctx.tenant_id)}`,
          {},
        );
      }
      onDone(activate ? '业务数据字典已保存并确认生效' : '业务数据字典草稿已保存');
    } catch (err) {
      setError(err instanceof Error ? err.message : '字典草稿保存失败');
    } finally {
      setBusy(false);
    }
  };

  const activateDisabled = busy || (!isPlainTerm && (!preview || !confirmed || Boolean(preview.no_data)));

  return (
    <div className="v2-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div ref={modalRef} className="v2-modal v2-modal-lg" role="dialog" aria-modal="true" aria-label={`编辑业务数据字典：${term.term_code}`} data-testid="v2-dict-modal">
        <div className="v2-modal-head">
          <div>
            <span className="v2-eyebrow">{isPlainTerm ? '业务数据字典 · 纯术语白话释义' : '业务数据字典 · 可配公式'}</span>
            <h2>{term.term_code} · {term.display_name_zh}</h2>
          </div>
          <button type="button" className="v2-icon-btn" aria-label="关闭" onClick={onClose} disabled={busy}>×</button>
        </div>
        <div className="v2-form">
          <div className="v2-field-row">
            <label className="v2-field">
              <span>中文名称</span>
              <input className="v2-input" value={displayName} onChange={(e) => setDisplayName(e.target.value)} data-testid="v2-dict-name" />
            </label>
            <label className="v2-field">
              <span>生效日期 effective_from</span>
              <input className="v2-input" type="date" value={effectiveFrom} onChange={(e) => setEffectiveFrom(e.target.value)} data-testid="v2-dict-effective-from" />
            </label>
          </div>
          <label className="v2-field">
            <span>业务白话说明（主界面悬停提示读取此字段）</span>
            <input className="v2-input" value={explanation} onChange={(e) => setExplanation(e.target.value)} data-testid="v2-dict-explanation" />
          </label>
          {!isPlainTerm && (
            <>
              <label className="v2-field">
                <span>公式表达式</span>
                <textarea className="v2-textarea" rows={3} value={formula} onChange={(e) => setFormula(e.target.value)} placeholder="例如 SUM(on_time_qty) / SUM(shipped_qty)" data-testid="v2-dict-formula" />
              </label>
              <div className="v2-field-row">
                <label className="v2-field">
                  <span>历史窗口截止日</span>
                  <input className="v2-input" type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
                </label>
                <div className="v2-field v2-field-btn-align">
                  <span>30 天历史影响</span>
                  <button type="button" className="v2-btn" onClick={() => void runPreview()} disabled={busy} data-testid="v2-dict-preview-btn">
                    {busy ? '试算中…' : '试算 30 天历史影响'}
                  </button>
                </div>
              </div>
              <div className="v2-field-note">当前支持 30 天历史回测的指标：otif_rate（OTIF 准时足量交付率）；其他指标将返回明确的不支持提示。</div>
            </>
          )}
          {isPlainTerm && (
            <div className="v2-field-note" data-testid="v2-dict-plain-term-note">该词条为纯术语（TERM），仅维护白话释义；公式编辑与 30 天历史影响预览已隐藏，保存后直接生成新版本。</div>
          )}

          {!isPlainTerm && preview && (
            <div className="v2-preview-box" data-testid="v2-dict-preview">
              <div className="v2-preview-head">
                <strong>30 天历史影响预览</strong>
                <span>{preview.window_start} ~ {preview.window_end} · 草稿保存前试算，不改历史快照</span>
              </div>
              {preview.no_data ? (
                <div className="v2-form-error" data-testid="v2-dict-preview-nodata">
                  {String(preview.message || '当前没有足够的历史数据，无法试算；请先确认字典生效版本与发运事实数据。')}
                </div>
              ) : (
                <>
                  <div className="v2-preview-grid">
                    <div><span>当前生效值</span><strong>{fmtNum(preview.old_value, 4)}</strong></div>
                    <div><span>候选公式值</span><strong>{fmtNum(preview.new_value, 4)}</strong></div>
                    <div><span>变化</span><strong className={Number(preview.delta) < 0 ? 'v2-delta-down' : 'v2-delta-up'}>{fmtNum(preview.delta, 4)} / {fmtNum(preview.delta_pp, 2)} pp</strong></div>
                  </div>
                  {preview.by_item && Object.keys(preview.by_item).length > 0 && (
                    <div className="v2-preview-items">
                      {Object.entries(preview.by_item).map(([sku, val]) => (
                        <span key={sku} className="v2-chip">{sku} · {fmtNum(val, 2)}</span>
                      ))}
                    </div>
                  )}
                  <label className="v2-confirm-check" data-testid="v2-dict-confirm-label">
                    <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} data-testid="v2-dict-confirm-check" />
                    我已确认上述 30 天历史影响，并按 effective_from={effectiveFrom} 生效
                  </label>
                </>
              )}
            </div>
          )}
          {error && <div className="v2-form-error">{error}</div>}
          <div className="v2-modal-actions">
            <button type="button" className="v2-btn v2-btn-ghost" onClick={onClose} disabled={busy}>取消</button>
            {!isPlainTerm && <button type="button" className="v2-btn" onClick={() => void persist(false)} disabled={busy} data-testid="v2-dict-save-draft">仅保存草稿</button>}
            <button type="button" className="v2-btn v2-btn-primary" onClick={() => void persist(true)} disabled={activateDisabled} data-testid="v2-dict-activate-btn" title={!isPlainTerm && !preview ? '请先试算 30 天历史影响' : !isPlainTerm && preview?.no_data ? '暂无历史数据，无法确认生效' : !isPlainTerm && !confirmed ? '请勾选确认' : ''}>
              {isPlainTerm ? '保存白话释义并生效' : '确认生效'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function AiRuleDialog({
  ctx,
  onClose,
  onDone,
}: {
  ctx: V2ContextData;
  onClose: () => void;
  onDone: (message: string) => void;
}) {
  const modalRef = useRef<HTMLDivElement | null>(null);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [compiled, setCompiled] = useState<V2AiRuleCompileResult | null>(null);
  const [ruleCode, setRuleCode] = useState('');
  const [error, setError] = useState('');
  useModalEscape(true, busy, onClose, modalRef);

  const runCompile = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    if (!text.trim()) {
      setError('请先用一句话描述业务经验');
      return;
    }
    setBusy(true);
    setCompiled(null);
    try {
      const res = await apiPost<V2AiRuleCompileResult>('/v2/ai/compile-rule', {
        tenant_id: ctx.tenant_id,
        raw_nl_text: text.trim(),
        factory_code: ctx.factory_code,
      });
      setCompiled(res);
      if (res?.draft?.rule_code) setRuleCode(res.draft.rule_code);
    } catch (err) {
      setError(err instanceof Error ? err.message : '一句话经验规则编译失败');
    } finally {
      setBusy(false);
    }
  };

  const saveDraft = async () => {
    if (!compiled?.draft) return;
    const draft = compiled.draft;
    const code = ruleCode.trim();
    if (!code) {
      setError('请填写规则编码');
      return;
    }
    const conflictStatus = compiled.conflict_check?.status || draft.conflict_check_status || '';
    if (conflictStatus === 'CONFLICT') {
      setError('冲突预检未通过，不能保存草稿');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await apiPost('/v2/experience-rules', {
        tenant_id: ctx.tenant_id,
        rule_code: code,
        raw_nl_text: draft.raw_nl_text || text.trim(),
        title_zh: draft.title_zh || text.trim().slice(0, 24),
        constraint_strength: 'SOFT',
        priority_weight: draft.priority_weight,
        scope_json: draft.scope_json || {},
        compiled_dsl_json: draft.compiled_dsl_json || {},
        explicit_hard_escalation: false,
        factory_code: ctx.factory_code,
      });
      onDone(`AI 经验规则 ${code} 已保存为 DRAFT 草案，请在规则列表核对冲突预检后一键确认生效`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'AI 经验规则保存草稿失败');
    } finally {
      setBusy(false);
    }
  };

  const draft = compiled?.draft || null;
  const conflictStatus = compiled?.conflict_check?.status || draft?.conflict_check_status || '';

  return (
    <div className="v2-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div ref={modalRef} className="v2-modal v2-modal-lg" role="dialog" aria-modal="true" aria-label="一句话沉淀经验" data-testid="v2-ai-rule-modal">
        <div className="v2-modal-head">
          <div><span className="v2-eyebrow">神经符号 AI 入口</span><h2>一句话沉淀经验</h2></div>
          <button type="button" className="v2-icon-btn" aria-label="关闭" onClick={onClose} disabled={busy}>×</button>
        </div>
        <form className="v2-form" onSubmit={runCompile}>
          <label className="v2-field">
            <span>用一句话写下业务经验（默认编译为 SOFT 软约束草案，只做冲突预检，不自动生效）</span>
            <textarea
              className="v2-textarea v2-ai-textarea"
              rows={3}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="例如：交期接近时，同品类产品尽量排在一起连续生产，减少换型"
              data-testid="v2-ai-rule-text"
            />
          </label>
          {compiled?.degraded && (
            <div className="v2-ai-degraded" data-testid="v2-ai-rule-degraded">
              <strong>AI 入口暂不可用</strong>
              <p>{compiled.message || '尚未配置可用的大模型 API Key，请先完成模型配置后重试。'}</p>
              <p>当前不会自动生成、保存或生效任何规则。</p>
            </div>
          )}
          {draft && (
            <div className="v2-ai-draft" data-testid="v2-ai-rule-draft">
              <div className="v2-ai-draft-head">
                <strong>草案 · {draft.title_zh || '未命名规则'}</strong>
                <span>{compiled?.model || 'AI'} · 人工确认前不保存、不生效</span>
              </div>
              <div className="v2-rule-meta">
                <span className={`v2-status-pill ${draft.constraint_strength === 'HARD' ? 'is-hard' : 'is-soft'}`}>{draft.constraint_strength || 'SOFT'}</span>
                <span>优先级权重 <strong>{draft.priority_weight ?? '—'}</strong></span>
                <span>冲突预检 <span className={`v2-status-pill ${conflictStatus === 'CONFLICT' ? 'is-fail' : conflictStatus === 'PASSED' ? 'is-ok' : 'is-neutral'}`}>{conflictStatus || 'PENDING'}</span></span>
              </div>
              <div className="v2-rule-scope">适用范围：{draft.scope_json && Object.keys(draft.scope_json).length ? JSON.stringify(draft.scope_json) : '未限定（全局）'}</div>
              <pre className="v2-ai-dsl">{prettyJson(draft.compiled_dsl_json || {})}</pre>
              {compiled?.guardrail_notes && compiled.guardrail_notes.length > 0 && (
                <div className="v2-ai-guardrail">{compiled.guardrail_notes.map((n) => <div key={n}>护栏：{n}</div>)}</div>
              )}
              {conflictStatus === 'CONFLICT' && (
                <div className="v2-form-error">冲突预检未通过：{JSON.stringify(compiled?.conflict_check?.detail || draft.conflict_detail_json || {})}</div>
              )}
              <label className="v2-field">
                <span>规则编码（保存到规则库前可修改）</span>
                <input className="v2-input" value={ruleCode} onChange={(e) => setRuleCode(e.target.value)} placeholder="例如 EXP-AI-001" data-testid="v2-ai-rule-code" />
              </label>
            </div>
          )}
          {error && <div className="v2-form-error">{error}</div>}
          <div className="v2-modal-actions">
            <button type="button" className="v2-btn v2-btn-ghost" onClick={onClose} disabled={busy}>关闭</button>
            <button type="submit" className="v2-btn v2-btn-primary" disabled={busy} data-testid="v2-ai-rule-compile">
              {busy ? '编译中…' : '编译为默认 SOFT 草案'}
            </button>
            {draft && (
              <button type="button" className="v2-btn v2-btn-primary" disabled={busy || conflictStatus === 'CONFLICT' || !ruleCode.trim()} onClick={() => void saveDraft()} data-testid="v2-ai-rule-save">
                确认保存为草稿
              </button>
            )}
          </div>
        </form>
      </div>
    </div>
  );
}

export default function V2ConfigCenterPage() {
  const { pushToast } = useAppContext();
  const [scope, setScope] = useState<V2Scope | null>(null);
  const [scopeOptions, setScopeOptions] = useState<V2ScopeOption[]>([]);
  const [scopeLoading, setScopeLoading] = useState(true);
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [versions, setVersions] = useState<V2ControlPlaneVersion[]>([]);
  const [terms, setTerms] = useState<V2DictionaryTerm[]>([]);
  const [rules, setRules] = useState<V2ExperienceRule[]>([]);
  const [activeLines, setActiveLines] = useState<LineSummary[]>([]);
  const [activeConstraints, setActiveConstraints] = useState<Constraints5M1E>({});
  const [activeShifts, setActiveShifts] = useState<ShiftsCalendar>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [cpModalOpen, setCpModalOpen] = useState(false);
  const [dictModalTerm, setDictModalTerm] = useState<V2DictionaryTerm | null>(null);
  const [aiRuleOpen, setAiRuleOpen] = useState(false);
  const [actionBusy, setActionBusy] = useState('');

  const initScope = useCallback(async (signal?: AbortSignal) => {
    setScopeLoading(true);
    setError('');
    try {
      const options = await fetchV2Scopes(signal);
      if (signal?.aborted) return;
      setScopeOptions(options);
      const picked = pickV2Scope(options, getExplicitV2Scope());
      if (picked) {
        rememberV2Scope(picked);
        setScope(picked);
      } else {
        setScope(null);
        setCtx(null);
        setLoading(false);
      }
    } catch (e) {
      if (isAbortError(e) || signal?.aborted) return;
      setScope(null);
      setLoading(false);
      setError(e instanceof Error ? e.message : '可用账套/工厂范围加载失败');
    } finally {
      if (!signal?.aborted) setScopeLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void initScope(controller.signal);
    return () => controller.abort();
  }, [initScope]);

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    if (!scope) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError('');
    try {
      const context = await apiGet<V2ContextData>('/v2/planning/context', {
        tenant_id: scope.tenantId,
        factory_code: scope.factoryCode,
      }, { signal, noCache: true });
      if (signal?.aborted) return;
      setCtx(context);
      const eff = context.window.plan_start;
      const [v, t, r, lines, cons, shifts] = await Promise.all([
        apiGet<V2ControlPlaneVersion[]>('/v2/control-plane/versions', { tenant_id: scope.tenantId }, { signal, noCache: true }),
        apiGet<V2DictionaryTerm[]>('/v2/dictionary/terms', { tenant_id: scope.tenantId }, { signal, noCache: true }),
        apiGet<V2ExperienceRule[]>('/v2/experience-rules', { tenant_id: scope.tenantId }, { signal, noCache: true }),
        apiGet<LineSummary[]>('/v2/control-plane/lines', { tenant_id: scope.tenantId, effective_on: eff }, { signal, noCache: true }),
        apiGet<Constraints5M1E>('/v2/control-plane/constraints', { tenant_id: scope.tenantId, effective_on: eff }, { signal, noCache: true }),
        apiGet<ShiftsCalendar>('/v2/control-plane/shifts', { tenant_id: scope.tenantId, effective_on: eff }, { signal, noCache: true }),
      ]);
      if (signal?.aborted) return;
      setVersions(Array.isArray(v) ? v : []);
      setTerms(Array.isArray(t) ? t : []);
      setRules(Array.isArray(r) ? r : []);
      setActiveLines(Array.isArray(lines) ? lines : []);
      setActiveConstraints(cons && typeof cons === 'object' ? cons : {});
      setActiveShifts(shifts && typeof shifts === 'object' ? shifts : {});
    } catch (e) {
      if (isAbortError(e) || signal?.aborted) return;
      setError(e instanceof Error ? e.message : '配置中心数据加载失败');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [scope]);

  useEffect(() => {
    if (!scope) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    void loadAll(controller.signal);
    return () => controller.abort();
  }, [scope, loadAll]);

  const activateVersion = async (domain: string, versionNo: number) => {
    if (!ctx) return;
    setActionBusy(`${domain}-${versionNo}`);
    try {
      await apiPost(`/v2/control-plane/versions/${encodeURIComponent(domain)}/${versionNo}/activate?tenant_id=${encodeURIComponent(ctx.tenant_id)}`, {});
      pushToast('ok', `${DOMAIN_LABEL[domain] || domain} v${versionNo} 已确认生效`);
      await loadAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '配置版本生效失败');
    } finally {
      setActionBusy('');
    }
  };

  const checkRuleConflict = async (ruleCode: string) => {
    if (!ctx) return;
    setActionBusy(`conflict-${ruleCode}`);
    try {
      const res = await apiPost<RuleActionRes>(`/v2/experience-rules/${encodeURIComponent(ruleCode)}/conflict-check?tenant_id=${encodeURIComponent(ctx.tenant_id)}`, {});
      pushToast(res?.status === 'CONFLICT' ? 'warn' : 'ok', `规则 ${ruleCode} 冲突预检结果：${res?.status || '已完成'}`);
      await loadAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '冲突预检失败');
    } finally {
      setActionBusy('');
    }
  };

  const activateRule = async (ruleCode: string) => {
    if (!ctx) return;
    setActionBusy(`activate-${ruleCode}`);
    try {
      const res = await apiPost<RuleActionRes>(`/v2/experience-rules/${encodeURIComponent(ruleCode)}/activate?tenant_id=${encodeURIComponent(ctx.tenant_id)}`, {});
      pushToast('ok', `规则 ${ruleCode} 已${res?.status === 'ACTIVE' ? '确认生效' : '更新'}`);
      await loadAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '规则确认生效失败');
    } finally {
      setActionBusy('');
    }
  };

  const disableRule = async (ruleCode: string) => {
    if (!ctx) return;
    setActionBusy(`disable-${ruleCode}`);
    try {
      await apiPost<RuleActionRes>(`/v2/experience-rules/${encodeURIComponent(ruleCode)}/disable?tenant_id=${encodeURIComponent(ctx.tenant_id)}`, {});
      pushToast('ok', `规则 ${ruleCode} 已停用，不再参与排程软评分`);
      await loadAll();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '规则停用失败');
    } finally {
      setActionBusy('');
    }
  };

  const groupedTerms = useMemo(() => {
    return [...terms].sort((a, b) => `${a.term_code}-${String(a.version_no).padStart(3, '0')}`.localeCompare(`${b.term_code}-${String(b.version_no).padStart(3, '0')}`));
  }, [terms]);

  const activeVersionOf = (domain: string) => versions.find((v) => v.config_domain === domain && v.status === 'ACTIVE');
  const versionLabel = (domain: string) => {
    const v = activeVersionOf(domain);
    return v?.version_no != null ? `v${v.version_no}` : '未配置';
  };
  const linesPayload = (activeVersionOf('LINES')?.payload_json || {}) as LinesPayload;
  const planningPayload = (activeVersionOf('PLANNING_MODE')?.payload_json || {}) as PlanningModePayload;
  const lineSummaries: LineSummary[] = activeLines.length
    ? activeLines
    : (Array.isArray(linesPayload.lines) ? linesPayload.lines : []);
  const weekPattern = Array.isArray(activeShifts.week_pattern) ? activeShifts.week_pattern : [];
  const maintenanceWindows: MaintenanceWindow[] = Array.isArray(activeShifts.maintenance_windows)
    ? activeShifts.maintenance_windows
    : [];
  const shutdownDays = Array.isArray(activeShifts.shutdown_days) ? activeShifts.shutdown_days : [];
  const oeeFactor = activeConstraints.oee_factor && typeof activeConstraints.oee_factor === 'object'
    ? activeConstraints.oee_factor
    : {};

  return (
    <div className="v2-page" data-testid="v2-config-center">
      <div className="v2-topbar">
        <div className="v2-brand">
          <span className="v2-brand-mark">S2</span>
          <div>
            <div className="v2-brand-title">SCM v2 配置中心</div>
            <div className="v2-brand-sub">{scope ? `账套 ${scope.tenantId} · 工厂 ${scope.factoryCode}` : '账套未配置'} · 版本化生效与历史影响可追溯</div>
          </div>
        </div>
        <div className="v2-topbar-right">
          {scopeOptions.length > 1 && scope && (
            <select
              className="v2-select v2-scope-select"
              aria-label="切换账套与工厂"
              value={String(Math.max(0, scopeOptions.findIndex((o) => o.tenant_id === scope.tenantId && o.factory_code === scope.factoryCode)))}
              onChange={(e) => {
                const picked = scopeOptions[Number(e.target.value)];
                if (!picked) return;
                const next = { tenantId: picked.tenant_id, factoryCode: picked.factory_code };
                rememberV2Scope(next);
                setScope(next);
              }}
              data-testid="v2-config-scope-select"
            >
              {scopeOptions.map((o, idx) => (
                <option key={`${idx}-${o.tenant_id}-${o.factory_code}`} value={String(idx)}>
                  {o.label || `${o.tenant_id} / ${o.factory_code}`}
                </option>
              ))}
            </select>
          )}
          <Link to="/v2" className="v2-link-btn" data-testid="v2-back-workbench">← 返回计划执行台</Link>
        </div>
      </div>

      <div className="v2-config-nav">
        <a href="#v2-config-control-plane" className="v2-config-nav-item">控制面配置</a>
        <a href="#v2-config-dictionary" className="v2-config-nav-item">业务数据字典</a>
        <a href="#v2-config-rules" className="v2-config-nav-item">AI 经验规则库</a>
      </div>

      {scopeLoading && <div className="v2-state-card">正在读取可用账套与工厂…</div>}
      {!scopeLoading && loading && <div className="v2-state-card">正在读取配置中心数据…</div>}
      {!scopeLoading && !loading && error && (
        <div className="v2-state-card is-error">
          <strong>{scope ? '配置中心加载失败' : '可用账套与工厂加载失败'}</strong><span>{error}</span>
          <button type="button" className="v2-btn v2-btn-primary" onClick={() => void (scope ? loadAll() : initScope())}>重试</button>
        </div>
      )}
      {!scopeLoading && !loading && !error && !scope && (
        <div className="v2-empty-stage">
          <div className="v2-empty-card" data-testid="v2-config-empty-scope">
            <span className="v2-eyebrow">尚未配置</span>
            <h2>当前没有可用的租户 / 工厂配置范围</h2>
            <p>后端没有发现已配置的租户、工厂与基线工单。请先完成基础数据导入或检查数仓连接（SCM_DATA_SOURCE）后重试；页面不会自动填充任何演示账套。</p>
            <div className="v2-empty-steps">
              <button type="button" className="v2-btn v2-btn-primary" onClick={() => void initScope()}>重新检查</button>
              <Link to="/v2" className="v2-link-btn">返回计划执行台</Link>
            </div>
          </div>
        </div>
      )}

      {!scopeLoading && !loading && !error && scope && ctx && (
        <>
          <section id="v2-config-control-plane" className="v2-section" data-testid="v2-section-control-plane">
            <div className="v2-section-head">
              <div>
                <span className="v2-eyebrow">版本化控制面 · 点线面约束统一收口</span>
                <h2>产线 · 班次 · 5M1E 约束与计划模式</h2>
              </div>
              <button type="button" className="v2-btn v2-btn-primary" onClick={() => setCpModalOpen(true)} data-testid="v2-cp-new-version">
                新建配置版本
              </button>
            </div>

            <div className="v2-cp-summary-grid">
              <div className="v2-cp-card">
                <div className="v2-cp-card-head"><span>产线配置</span><span className="v2-chip">{versionLabel('LINES')}</span></div>
                <div className="v2-cp-list">
                  {lineSummaries.map((ln) => (
                    <div key={ln.line_code} className="v2-cp-row">
                      <strong>{ln.line_code}</strong><span>{ln.line_name || ln.line_type || '产线'}</span>
                    </div>
                  ))}
                </div>
              </div>
              <div className="v2-cp-card">
                <div className="v2-cp-card-head"><span>班次日历</span><span className="v2-chip">{versionLabel('SHIFTS_CALENDAR')}</span></div>
                <div className="v2-cp-list">
                  {weekPattern.length > 0 ? (
                    <div className="v2-cp-row"><strong>周班次</strong><span>{weekPattern.length} 个工作日模板 · 标准 {fmtNum(weekPattern[0]?.shift_hours, 1)}h / 加班上限 {fmtNum(weekPattern[0]?.overtime_cap_hours, 1)}h</span></div>
                  ) : (
                    <div className="v2-cp-row"><strong>周班次</strong><span>按生效版本执行</span></div>
                  )}
                  {maintenanceWindows.slice(0, 2).map((w, i) => (
                    <div key={i} className="v2-cp-row"><strong>维护窗口</strong><span>{w.line_code} · {String(w.start || w.date || w.calendar_date || '').slice(0, 10)} · 扣减 {w.deduct_hours ?? w.hours ?? w.downtime_deduct_hours ?? 0}h</span></div>
                  ))}
                  {shutdownDays.length > 0 && (
                    <div className="v2-cp-row"><strong>停产日</strong><span>{shutdownDays.join('、')}</span></div>
                  )}
                </div>
              </div>
              <div className="v2-cp-card">
                <div className="v2-cp-card-head"><span>5M1E 约束</span><span className="v2-chip">{versionLabel('CONSTRAINTS_5M1E')}</span></div>
                <div className="v2-cp-list">
                  {Object.entries(oeeFactor).map(([line, val]) => (
                    <div key={line} className="v2-cp-row"><strong>{line}</strong><span>OEE 系数 {fmtNum(val, 2)}</span></div>
                  ))}
                  <div className="v2-cp-row"><strong>批次与库存</strong><span>FEFO {activeConstraints.fefo ? '开启' : '关闭'} · 安全库存模式 {activeConstraints.safety_stock_mode || 'MTS_ONLY'}</span></div>
                </div>
              </div>
              <div className="v2-cp-card">
                <div className="v2-cp-card-head"><span>计划模式</span><span className="v2-chip">{versionLabel('PLANNING_MODE')}</span></div>
                <div className="v2-cp-list">
                  <div className="v2-cp-row"><strong>默认模式</strong><span>{planningPayload.default_plan_mode || 'MTS'}</span></div>
                  {Object.entries(planningPayload.sku_overrides || {}).map(([sku, mode]) => (
                    <div key={sku} className="v2-cp-row"><strong>{sku}</strong><span className="v2-chip">{String(mode)}</span></div>
                  ))}
                </div>
              </div>
            </div>

            <div className="v2-table-wrap">
              <table className="v2-table">
                <thead><tr><th>配置域</th><th>版本</th><th>状态</th><th>生效日期</th><th>变更说明</th><th>操作</th></tr></thead>
                <tbody>
                  {[...versions].sort((a, b) => `${a.config_domain}-${String(b.version_no).padStart(3, '0')}`.localeCompare(`${b.config_domain}-${String(a.version_no).padStart(3, '0')}`)).map((v) => (
                    <tr key={`${v.config_domain}-${v.version_no}`}>
                      <td><strong>{DOMAIN_LABEL[v.config_domain] || v.config_domain}</strong></td>
                      <td>v{v.version_no}</td>
                      <td><span className={`v2-status-pill ${statusClass(v.status)}`}>{v.status}</span></td>
                      <td>{String(v.effective_from || '').slice(0, 10)}</td>
                      <td className="v2-td-wrap">{v.change_summary || '—'}</td>
                      <td>
                        {v.status === 'ACTIVE' ? (
                          <span className="v2-muted">当前生效</span>
                        ) : (
                          <button
                            type="button"
                            className="v2-btn v2-btn-sm v2-btn-primary"
                            disabled={actionBusy === `${v.config_domain}-${v.version_no}`}
                            onClick={() => void activateVersion(v.config_domain, Number(v.version_no))}
                            data-testid={`v2-cp-activate-${v.config_domain}-${v.version_no}`}
                          >
                            {actionBusy === `${v.config_domain}-${v.version_no}` ? '生效中…' : '确认生效'}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section id="v2-config-dictionary" className="v2-section" data-testid="v2-section-dictionary">
            <div className="v2-section-head">
              <div>
                <span className="v2-eyebrow">业务数据字典 · 指标口径唯一来源</span>
                <h2>可配公式与 30 天历史影响预览</h2>
              </div>
              <span className="v2-chip">主界面指标悬停提示读取生效版本</span>
            </div>
            <div className="v2-table-wrap">
              <table className="v2-table">
                <thead><tr><th>术语 / 指标</th><th>版本</th><th>状态</th><th>生效日期</th><th>业务白话说明</th><th>公式</th><th>操作</th></tr></thead>
                <tbody>
                  {groupedTerms.map((t) => {
                    const plainTerm = String(t.term_category || '').toUpperCase() === 'TERM' && !String(t.formula_expression || '').trim();
                    return (
                    <tr key={`${t.term_code}-${t.version_no}`} className={t.status === 'ACTIVE' ? 'is-active-row' : undefined}>
                      <td><strong>{t.display_name_zh}</strong><div className="v2-sub-code">{t.term_code}</div></td>
                      <td>v{t.version_no ?? 1}</td>
                      <td><span className={`v2-status-pill ${statusClass(t.status || '')}`}>{t.status || '—'}</span></td>
                      <td>{String(t.effective_from || '').slice(0, 10) || '—'}</td>
                      <td className="v2-td-wrap">{t.plain_explanation_zh || '—'}</td>
                      <td className="v2-td-formula">{t.formula_expression || '—'}</td>
                      <td>
                        <button type="button" className="v2-btn v2-btn-sm" onClick={() => setDictModalTerm(t)} data-testid={`v2-dict-edit-${t.term_code}`}>
                          {plainTerm ? '编辑白话释义' : '编辑公式'}
                        </button>
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          <section id="v2-config-rules" className="v2-section" data-testid="v2-section-rules">
            <div className="v2-section-head">
              <div>
                <span className="v2-eyebrow">AI 经验规则库 · 默认软约束，冲突预检后确认生效</span>
                <h2>口语经验沉淀与可追溯命中</h2>
              </div>
              <div className="v2-section-actions">
                <span className="v2-chip">默认 SOFT · 人工显式升格才为 HARD</span>
                <button type="button" className="v2-ai-entry-btn v2-ai-entry-btn-solid" onClick={() => setAiRuleOpen(true)} data-testid="v2-open-ai-rule">
                  一句话沉淀经验
                </button>
              </div>
            </div>
            <div className="v2-rule-grid">
              {rules.map((r) => (
                <div key={r.rule_code} className="v2-rule-card" data-testid={`v2-rule-${r.rule_code}`}>
                  <div className="v2-rule-head">
                    <div>
                      <strong>{r.title_zh}</strong>
                      <div className="v2-sub-code">{r.rule_code}</div>
                    </div>
                    <div className="v2-rule-badges">
                      <span className={`v2-status-pill ${r.constraint_strength === 'HARD' ? 'is-hard' : 'is-soft'}`}>{r.constraint_strength}</span>
                      <span className={`v2-status-pill ${statusClass(r.status)}`}>{r.status}</span>
                    </div>
                  </div>
                  <p className="v2-rule-text">{r.raw_nl_text || '—'}</p>
                  <div className="v2-rule-meta">
                    <span>优先级权重 <strong>{r.priority_weight}</strong></span>
                    <span>冲突预检 <span className={`v2-status-pill ${statusClass(r.conflict_check_status)}`}>{r.conflict_check_status}</span></span>
                    <span>命中 <strong>{Number(r.hit_count || 0)}</strong> 次</span>
                  </div>
                  <div className="v2-rule-scope">
                    适用范围：{r.scope_json ? Object.entries(r.scope_json).map(([k, v]) => `${k}=${Array.isArray(v) ? v.join('/') : String(v)}`).join(' · ') : '—'}
                  </div>
                  {r.constraint_strength === 'HARD' && (
                    <div className="v2-rule-note">人工显式升格 HARD 特例：默认规则仍为 SOFT，需通过冲突预检后由人工确认生效。</div>
                  )}
                  <div className="v2-rule-actions">
                    <button
                      type="button"
                      className="v2-btn v2-btn-sm"
                      disabled={actionBusy === `conflict-${r.rule_code}`}
                      onClick={() => void checkRuleConflict(r.rule_code)}
                      data-testid={`v2-rule-conflict-${r.rule_code}`}
                    >
                      {actionBusy === `conflict-${r.rule_code}` ? '预检中…' : '冲突预检'}
                    </button>
                    {r.status === 'ACTIVE' ? (
                      <span className="v2-muted">当前生效</span>
                    ) : (
                      <button
                        type="button"
                        className="v2-btn v2-btn-sm v2-btn-primary"
                        disabled={actionBusy === `activate-${r.rule_code}` || r.conflict_check_status === 'CONFLICT'}
                        onClick={() => void activateRule(r.rule_code)}
                        data-testid={`v2-rule-activate-${r.rule_code}`}
                      >
                        {actionBusy === `activate-${r.rule_code}` ? '生效中…' : '一键确认生效'}
                      </button>
                    )}
                    {r.status !== 'DISABLED' && (
                      <button
                        type="button"
                        className="v2-btn v2-btn-sm"
                        disabled={actionBusy === `disable-${r.rule_code}`}
                        onClick={() => void disableRule(r.rule_code)}
                        data-testid={`v2-rule-disable-${r.rule_code}`}
                      >
                        {actionBusy === `disable-${r.rule_code}` ? '停用中…' : '停用'}
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </section>
        </>
      )}

      {cpModalOpen && ctx && (
        <ControlPlaneModal ctx={ctx} versions={versions} onClose={() => setCpModalOpen(false)} onDone={() => { setCpModalOpen(false); pushToast('ok', '控制面草稿版本已保存'); void loadAll(); }} />
      )}
      {dictModalTerm && ctx && (
        <DictionaryModal ctx={ctx} term={dictModalTerm} onClose={() => setDictModalTerm(null)} onDone={(message) => { setDictModalTerm(null); pushToast('ok', message); void loadAll(); }} />
      )}
      {aiRuleOpen && ctx && (
        <AiRuleDialog ctx={ctx} onClose={() => setAiRuleOpen(false)} onDone={(message) => { setAiRuleOpen(false); pushToast('ok', message); void loadAll(); }} />
      )}
    </div>
  );
}
