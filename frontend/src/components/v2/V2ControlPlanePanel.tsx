import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost, isAbortError } from '../../api/client';
import { useV2Scope } from '../../hooks/useV2Scope';
import { useAppContext } from '../../store/AppContext';
import type { V2ContextData, V2ControlPlaneVersion } from '../../utils/v2Api';

interface LineSummary { line_code: string; line_name?: string; line_type?: string; }
interface Constraints5M1E { oee_factor?: Record<string, number>; fefo?: boolean; safety_stock_mode?: string; [key: string]: unknown; }
interface ShiftsCalendar { week_pattern?: Array<{ weekday?: number; shift_hours?: number; overtime_cap_hours?: number }>; maintenance_windows?: unknown[]; shutdown_days?: string[]; [key: string]: unknown; }
const DOMAIN_LABEL: Record<string, string> = {
  LINES: '产线配置',
  SHIFTS_CALENDAR: '班次日历',
  CONSTRAINTS_5M1E: '5M1E 约束',
  PLANNING_MODE: '计划模式',
};
const DOMAINS = ['LINES', 'SHIFTS_CALENDAR', 'CONSTRAINTS_5M1E', 'PLANNING_MODE'];

function prettyJson(value: unknown): string {
  try { return JSON.stringify(value ?? {}, null, 2); } catch { return '{}'; }
}

function CpModal({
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
  const [domain, setDomain] = useState('PLANNING_MODE');
  const [effectiveFrom, setEffectiveFrom] = useState(ctx.window.snapshot_date || ctx.window.plan_start);
  const [summary, setSummary] = useState('配置中心新建草稿版本');
  const active = versions.find((v) => v.config_domain === domain && v.status === 'ACTIVE');
  const [payloadText, setPayloadText] = useState(prettyJson(active?.payload_json || {}));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !busy) onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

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
      <div className="v2-modal v2-modal-lg" role="dialog" aria-modal="true" aria-label="新建控制面配置版本" data-testid="v2-cfg-cp-modal">
        <div className="v2-modal-head">
          <div><span className="v2-eyebrow">版本化控制面</span><h2>新建控制面配置草稿版本</h2></div>
          <button type="button" className="v2-icon-btn" aria-label="关闭" onClick={onClose} disabled={busy}>×</button>
        </div>
        <form className="v2-form" onSubmit={submit}>
          <div className="v2-field-row">
            <label className="v2-field"><span>配置域</span>
              <select className="v2-select" value={domain} onChange={(e) => changeDomain(e.target.value)} data-testid="v2-cfg-cp-domain">
                {DOMAINS.map((d) => <option key={d} value={d}>{DOMAIN_LABEL[d]}</option>)}
              </select>
            </label>
            <label className="v2-field"><span>生效日期 effective_from</span>
              <input className="v2-input" type="date" value={effectiveFrom} onChange={(e) => setEffectiveFrom(e.target.value)} required data-testid="v2-cfg-cp-effective-from" />
            </label>
          </div>
          <label className="v2-field"><span>变更说明</span>
            <input className="v2-input" value={summary} onChange={(e) => setSummary(e.target.value)} data-testid="v2-cfg-cp-summary" />
          </label>
          <label className="v2-field"><span>配置内容（JSON，保存为 DRAFT，列表点击确认生效后才会生效）</span>
            <textarea className="v2-textarea" rows={11} value={payloadText} onChange={(e) => setPayloadText(e.target.value)} data-testid="v2-cfg-cp-payload" />
          </label>
          {error ? <div className="v2-form-error" data-testid="v2-cfg-cp-error">{error}</div> : null}
          <div className="v2-modal-actions">
            <button type="button" className="v2-btn v2-btn-ghost" onClick={onClose} disabled={busy}>取消</button>
            <button type="submit" className="v2-btn v2-btn-primary" disabled={busy} data-testid="v2-cfg-cp-save-draft">{busy ? '保存中…' : '保存草稿版本'}</button>
          </div>
        </form>
      </div>
    </div>
  );
}

/** 配置中心模块：版本化控制面（产线/班次/5M1E/计划模式）+ 成本单价参数维护。 */
export function V2ControlPlanePanel() {
  const { scope, loading: scopeLoading } = useV2Scope();
  const { pushToast } = useAppContext();
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [versions, setVersions] = useState<V2ControlPlaneVersion[]>([]);
  const [activeLines, setActiveLines] = useState<LineSummary[]>([]);
  const [activeConstraints, setActiveConstraints] = useState<Constraints5M1E>({});
  const [activeShifts, setActiveShifts] = useState<ShiftsCalendar>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [actionBusy, setActionBusy] = useState('');
  const [modalOpen, setModalOpen] = useState(false);
  const [costOvertime, setCostOvertime] = useState('');
  const [costChangeover, setCostChangeover] = useState('');
  const [costShortage, setCostShortage] = useState('');
  const [costError, setCostError] = useState('');
  const [costBusy, setCostBusy] = useState(false);

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    if (!scope) { setCtx(null); setVersions([]); return; }
    setLoading(true);
    setError('');
    try {
      const context = await apiGet<V2ContextData>('/v2/planning/context', { tenant_id: scope.tenantId, factory_code: scope.factoryCode }, { signal, noCache: true });
      if (signal?.aborted) return;
      setCtx(context);
      const eff = context.window.plan_start;
      const [v, lines, cons, shifts] = await Promise.all([
        apiGet<V2ControlPlaneVersion[]>('/v2/control-plane/versions', { tenant_id: scope.tenantId }, { signal, noCache: true }),
        apiGet<LineSummary[]>('/v2/control-plane/lines', { tenant_id: scope.tenantId, effective_on: eff }, { signal, noCache: true }),
        apiGet<Constraints5M1E>('/v2/control-plane/constraints', { tenant_id: scope.tenantId, effective_on: eff }, { signal, noCache: true }),
        apiGet<ShiftsCalendar>('/v2/control-plane/shifts', { tenant_id: scope.tenantId, effective_on: eff }, { signal, noCache: true }),
      ]);
      if (signal?.aborted) return;
      setVersions(Array.isArray(v) ? v : []);
      setActiveLines(Array.isArray(lines) ? lines : []);
      const consObj = cons && typeof cons === 'object' && !Array.isArray(cons) ? cons : {};
      setActiveConstraints(consObj);
      setActiveShifts(shifts && typeof shifts === 'object' && !Array.isArray(shifts) ? shifts : {});
      const ot = Number(consObj.overtime_cost_per_hour || 0);
      const co = Number(consObj.changeover_cost_per_event || 0);
      const sp = Number(consObj.shortage_penalty_per_unit || 0);
      setCostOvertime(ot > 0 ? String(ot) : '');
      setCostChangeover(co > 0 ? String(co) : '');
      setCostShortage(sp > 0 ? String(sp) : '');
    } catch (err) {
      if (signal?.aborted || isAbortError(err)) return;
      setCtx(null);
      setVersions([]);
      setError(err instanceof Error ? err.message : '版本化控制面加载失败');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [scope]);

  useEffect(() => {
    const ctrl = new AbortController();
    void loadAll(ctrl.signal);
    return () => ctrl.abort();
  }, [loadAll]);

  const activateVersion = async (domain: string, versionNo: number, isRollback: boolean) => {
    if (!ctx) return;
    setActionBusy(`${domain}-${versionNo}`);
    try {
      await apiPost(`/v2/control-plane/versions/${encodeURIComponent(domain)}/${versionNo}/activate?tenant_id=${encodeURIComponent(ctx.tenant_id)}`, {});
      pushToast('ok', `${DOMAIN_LABEL[domain] || domain} v${versionNo} 已${isRollback ? '回滚生效' : '确认生效'}`);
      await loadAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '配置版本生效失败');
    } finally {
      setActionBusy('');
    }
  };

  const saveCostRates = async () => {
    if (!ctx) return;
    setCostError('');
    const raw = [costOvertime.trim(), costChangeover.trim(), costShortage.trim()];
    if (raw.some((x) => x === '')) { setCostError('请完整填写三个成本单价（加班元/小时、换型元/次、缺货违约元/单位），未发生项可填 0'); return; }
    const ot = Number(costOvertime);
    const co = Number(costChangeover);
    const sp = Number(costShortage);
    if ([ot, co, sp].some((x) => !Number.isFinite(x) || x < 0)) { setCostError('成本单价必须为不小于 0 的数字'); return; }
    setCostBusy(true);
    try {
      const merged: Constraints5M1E = {
        ...activeConstraints,
        overtime_cost_per_hour: ot,
        changeover_cost_per_event: co,
        shortage_penalty_per_unit: sp,
      };
      const created = await apiPost<{ version_no?: number; version?: { version_no?: number } }>('/v2/control-plane/versions', {
        tenant_id: ctx.tenant_id,
        config_domain: 'CONSTRAINTS_5M1E',
        payload_json: merged,
        effective_from: ctx.window.snapshot_date || ctx.window.plan_start,
        status: 'DRAFT',
        change_summary: '配置中心维护作业成本单价：加班/换型/缺货违约',
      });
      const versionNo = created?.version_no ?? created?.version?.version_no;
      if (versionNo == null) throw new Error('新建成本单价版本未返回版本号');
      await apiPost(`/v2/control-plane/versions/CONSTRAINTS_5M1E/${versionNo}/activate?tenant_id=${encodeURIComponent(ctx.tenant_id)}`, {});
      pushToast('ok', `成本单价已写入 CONSTRAINTS_5M1E v${versionNo} 并确认生效`);
      await loadAll();
    } catch (err) {
      setCostError(err instanceof Error ? err.message : '成本单价保存失败');
    } finally {
      setCostBusy(false);
    }
  };

  const activeFor = (domain: string) => versions.find((v) => v.config_domain === domain && v.status === 'ACTIVE');
  const configuredCost = [costOvertime, costChangeover, costShortage].some((v) => Number(v) > 0);
  const sortedVersions = [...versions].sort((a, b) => `${a.config_domain}-${String(b.version_no).padStart(4, '0')}`.localeCompare(`${b.config_domain}-${String(a.version_no).padStart(4, '0')}`));

  return (
    <section className="v2u-cfg-panel" data-testid="v2-cfg-control-panel">
      <div className="v2u-cfg-head">
        <div>
          <span className="v2-eyebrow">配置中心 · 版本化控制面（版本化 + effective_from）</span>
          <h3>产线、班次、5M1E 约束与计划模式统一收口，历史版本可查、可回滚</h3>
        </div>
        <div className="v2u-cfg-head-actions">
          <button type="button" className="v2-btn v2-btn-ghost" onClick={() => void loadAll()} disabled={loading || !scope}>刷新</button>
          <button type="button" className="v2-btn v2-btn-primary" onClick={() => setModalOpen(true)} disabled={!ctx} data-testid="v2-cfg-cp-new">新建草稿版本</button>
        </div>
      </div>
      {!scope && !scopeLoading ? <div className="v2u-inline-alert">当前账号暂无可用的账套/工厂范围。</div> : null}
      {error ? <div className="v2u-inline-alert" data-testid="v2-cfg-cp-error">版本化控制面加载失败：{error}</div> : null}
      {loading && !ctx ? <div className="v2u-inline-loading">正在加载控制面配置…</div> : null}

      <div className="v2u-cp-card-grid">
        {DOMAINS.map((domain) => {
          const act = activeFor(domain);
          return (
            <div key={domain} className="v2u-cp-card" data-testid={`v2-cfg-cp-card-${domain}`}>
              <span className="v2u-step-tag">{DOMAIN_LABEL[domain]}</span>
              <strong>v{act?.version_no ?? '—'} · {act?.status || '暂无 ACTIVE'}</strong>
              <span className="v2u-muted">生效日 {act?.effective_from || '—'}</span>
              <span className="v2u-cp-card-body">
                {domain === 'LINES' ? `${activeLines.length} 条产线：${activeLines.map((l) => l.line_code).join('、') || '—'}` : null}
                {domain === 'SHIFTS_CALENDAR' ? `班次日历 ${Array.isArray(activeShifts.week_pattern) ? `${activeShifts.week_pattern.length} 条周模式` : '未配置'} · 停机窗口 ${Array.isArray(activeShifts.maintenance_windows) ? activeShifts.maintenance_windows.length : 0} 项` : null}
                {domain === 'CONSTRAINTS_5M1E' ? `FEFO ${activeConstraints.fefo === false ? '关闭' : '开启'} · 安全库存口径 ${String(activeConstraints.safety_stock_mode || '—')} · 成本单价 ${configuredCost ? '已配置' : '未配置'}` : null}
                {domain === 'PLANNING_MODE' ? `默认 ${String((act?.payload_json as Record<string, unknown> | undefined)?.default_plan_mode || '—')} · SKU 覆盖 ${Object.keys(((act?.payload_json as Record<string, unknown> | undefined)?.sku_overrides as Record<string, unknown>) || {}).length} 项` : null}
              </span>
            </div>
          );
        })}
      </div>

      <div className="v2u-cost-box" data-testid="v2-cfg-cost-box">
        <div className="v2u-cost-head">
          <div>
            <strong>作业成本单价（决定 /decisions 方案对比卡展示真实成本还是物理量差异）</strong>
            <span className="v2u-muted">未配置时方案卡明确提示“未配置成本单价”，绝不展示虚假 0.00 元；保存后生成 CONSTRAINTS_5M1E 新版本并立即生效。</span>
          </div>
          <span className={`v2-status-pill ${configuredCost ? 'is-ok' : 'is-warn'}`} data-testid="v2-cfg-cost-status">{configuredCost ? '已配置成本单价' : '未配置成本单价'}</span>
        </div>
        <div className="v2u-cost-grid">
          <label className="v2-field"><span>加班单价（元/小时）</span>
            <input className="v2-input" type="number" min="0" step="0.01" value={costOvertime} onChange={(e) => setCostOvertime(e.target.value)} placeholder="例如 120" data-testid="v2-cfg-cost-overtime" />
          </label>
          <label className="v2-field"><span>换型单价（元/次）</span>
            <input className="v2-input" type="number" min="0" step="0.01" value={costChangeover} onChange={(e) => setCostChangeover(e.target.value)} placeholder="例如 15" data-testid="v2-cfg-cost-changeover" />
          </label>
          <label className="v2-field"><span>缺货违约单价（元/单位）</span>
            <input className="v2-input" type="number" min="0" step="0.01" value={costShortage} onChange={(e) => setCostShortage(e.target.value)} placeholder="例如 8" data-testid="v2-cfg-cost-shortage" />
          </label>
          <div className="v2u-cost-action">
            <button type="button" className="v2-btn v2-btn-primary" disabled={!ctx || costBusy} onClick={() => void saveCostRates()} data-testid="v2-cfg-cost-save">
              {costBusy ? '保存中…' : '保存成本单价并生效'}
            </button>
          </div>
        </div>
        {costError ? <div className="v2-form-error" data-testid="v2-cfg-cost-error">{costError}</div> : null}
      </div>

      <div className="v2u-subhead">
        <strong>历史版本与确认生效 / 回滚</strong>
        <span className="v2u-muted">共 {versions.length} 个版本；草稿确认生效，历史归档版本可一键回滚生效</span>
      </div>
      {!loading && !error && scope && !versions.length ? <div className="v2u-empty-line" data-testid="v2-cfg-cp-empty">当前账套暂无控制面版本（0 行）。</div> : null}
      {sortedVersions.length > 0 ? (
        <div className="v2u-table-scroll" data-testid="v2-cfg-cp-table">
          <table className="v2-data-table v2u-table">
            <thead><tr><th>配置域</th><th>版本</th><th>状态</th><th>生效日</th><th>变更说明</th><th>审批/创建</th><th>操作</th></tr></thead>
            <tbody>
              {sortedVersions.map((v) => {
                const key = `${v.config_domain}-${v.version_no}`;
                const archived = v.status === 'ARCHIVED';
                return (
                  <tr key={`${key}-${v.id ?? v.effective_from}`}>
                    <td>{DOMAIN_LABEL[v.config_domain] || v.config_domain}</td>
                    <td>v{v.version_no}</td>
                    <td><span className={`v2-status-pill ${v.status === 'ACTIVE' ? 'is-ok' : v.status === 'DRAFT' ? 'is-warn' : 'is-neutral'}`}>{v.status}</span></td>
                    <td>{v.effective_from || '—'}</td>
                    <td className="v2u-cell-wrap">{v.change_summary || '—'}</td>
                    <td>{v.approved_by || v.created_by || '—'}</td>
                    <td>
                      {v.status === 'ACTIVE' ? <span className="v2-muted">当前生效</span> : (
                        <button type="button" className="v2-btn v2-btn-sm v2-btn-primary" disabled={actionBusy === key} onClick={() => void activateVersion(v.config_domain, Number(v.version_no), archived)} data-testid={`v2-cfg-cp-activate-${v.config_domain}-${v.version_no}`}>
                          {actionBusy === key ? '生效中…' : archived ? '回滚生效' : '确认生效'}
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
      {modalOpen && ctx ? (
        <CpModal ctx={ctx} versions={versions} onClose={() => setModalOpen(false)} onDone={() => { setModalOpen(false); pushToast('ok', '控制面草稿版本已保存'); void loadAll(); }} />
      ) : null}
    </section>
  );
}
