import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost, isAbortError } from '../../api/client';
import { useV2Scope } from '../../hooks/useV2Scope';
import { useAppContext } from '../../store/AppContext';
import type { V2ContextData, V2ExperienceRule } from '../../utils/v2Api';

interface RuleActionRes { status?: string; }

function statusClass(status: string): string {
  const s = String(status || '').toUpperCase();
  if (s === 'ACTIVE' || s === 'PASS' || s === 'PASSED' || s === 'OK') return 'is-ok';
  if (s === 'CONFLICT' || s === 'FAIL') return 'is-fail';
  if (s === 'DRAFT' || s === 'PENDING') return 'is-warn';
  return 'is-neutral';
}

/** 配置中心模块：AI 经验规则库（仅列表、启停、冲突预检与人工确认生效；本轮不新增任何 AI 编译入口）。 */
export function V2RulesPanel() {
  const { scope, loading: scopeLoading } = useV2Scope();
  const { pushToast } = useAppContext();
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [rules, setRules] = useState<V2ExperienceRule[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [actionBusy, setActionBusy] = useState('');

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    if (!scope) { setCtx(null); setRules([]); return; }
    setLoading(true);
    setError('');
    try {
      const [c, r] = await Promise.all([
        apiGet<V2ContextData>('/v2/planning/context', { tenant_id: scope.tenantId, factory_code: scope.factoryCode }, { signal, noCache: true }),
        apiGet<V2ExperienceRule[]>('/v2/experience-rules', { tenant_id: scope.tenantId }, { signal, noCache: true }),
      ]);
      if (signal?.aborted) return;
      setCtx(c);
      setRules(Array.isArray(r) ? r : []);
    } catch (err) {
      if (signal?.aborted || isAbortError(err)) return;
      setCtx(null);
      setRules([]);
      setError(err instanceof Error ? err.message : '经验规则库加载失败');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [scope]);

  useEffect(() => {
    const ctrl = new AbortController();
    void loadAll(ctrl.signal);
    return () => ctrl.abort();
  }, [loadAll]);

  const checkConflict = async (ruleCode: string) => {
    if (!ctx) return;
    setActionBusy(`conflict-${ruleCode}`);
    try {
      const res = await apiPost<RuleActionRes>(`/v2/experience-rules/${encodeURIComponent(ruleCode)}/conflict-check?tenant_id=${encodeURIComponent(ctx.tenant_id)}`, {});
      pushToast(res?.status === 'CONFLICT' ? 'warn' : 'ok', `规则 ${ruleCode} 冲突预检结果：${res?.status || '已完成'}`);
      await loadAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '冲突预检失败');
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
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '规则确认生效失败');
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
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '规则停用失败');
    } finally {
      setActionBusy('');
    }
  };

  const softCount = rules.filter((r) => String(r.constraint_strength || '').toUpperCase() === 'SOFT').length;
  const hardCount = rules.filter((r) => String(r.constraint_strength || '').toUpperCase() === 'HARD').length;
  const activeCount = rules.filter((r) => r.status === 'ACTIVE').length;

  return (
    <section className="v2u-cfg-panel" data-testid="v2-cfg-rules-panel">
      <div className="v2u-cfg-head">
        <div>
          <span className="v2-eyebrow">配置中心 · AI 经验规则库（Admin 控制面）</span>
          <h3>默认 SOFT 软约束，冲突预检后由人工确认生效；HARD 仅限人工显式升格特例</h3>
        </div>
        <button type="button" className="v2-btn v2-btn-ghost" onClick={() => void loadAll()} disabled={loading || !scope}>刷新</button>
      </div>
      <div className="v2u-cfg-summary-row">
        <span className="v2-chip">共 {rules.length} 条规则</span>
        <span className="v2-chip">ACTIVE {activeCount}</span>
        <span className="v2-chip">默认 SOFT {softCount}</span>
        <span className="v2-chip">人工升格 HARD 特例 {hardCount}</span>
      </div>
      {!scope && !scopeLoading ? <div className="v2u-inline-alert">当前账号暂无可用的账套/工厂范围。</div> : null}
      {error ? <div className="v2u-inline-alert" data-testid="v2-cfg-rule-error">经验规则库加载失败：{error}</div> : null}
      {loading && !rules.length ? <div className="v2u-inline-loading">正在加载经验规则库…</div> : null}
      {!loading && !error && scope && !rules.length ? <div className="v2u-empty-line" data-testid="v2-cfg-rule-empty">当前账套暂无经验规则（0 行）。</div> : null}
      {rules.length > 0 ? (
        <div className="v2-rule-grid" data-testid="v2-cfg-rule-list">
          {rules.map((r) => (
            <div key={r.rule_code} className="v2-rule-card" data-testid={`v2-cfg-rule-${r.rule_code}`}>
              <div className="v2-rule-head">
                <div>
                  <strong>{r.title_zh}</strong>
                  <div className="v2-sub-code">{r.rule_code}</div>
                </div>
                <div className="v2-rule-badges">
                  <span className={`v2-status-pill ${String(r.constraint_strength || '').toUpperCase() === 'HARD' ? 'is-hard' : 'is-soft'}`}>{r.constraint_strength}</span>
                  <span className={`v2-status-pill ${statusClass(r.status)}`}>{r.status}</span>
                </div>
              </div>
              <p className="v2-rule-text">{r.raw_nl_text || '—'}</p>
              <div className="v2-rule-meta">
                <span>优先级权重 <strong>{r.priority_weight}</strong></span>
                <span>冲突预检 <span className={`v2-status-pill ${statusClass(r.conflict_check_status)}`} data-testid={`v2-cfg-rule-conflict-status-${r.rule_code}`}>{r.conflict_check_status}</span></span>
                <span>命中 <strong>{Number(r.hit_count || 0)}</strong> 次</span>
              </div>
              <div className="v2-rule-scope">
                适用范围：{r.scope_json ? Object.entries(r.scope_json).map(([k, v]) => `${k}=${Array.isArray(v) ? v.join('/') : String(v)}`).join(' · ') : '—'}
              </div>
              {String(r.constraint_strength || '').toUpperCase() === 'HARD' ? (
                <div className="v2-rule-note">人工显式升格 HARD 特例：默认规则仍为 SOFT，需通过冲突预检后由人工确认生效。</div>
              ) : (
                <div className="v2-rule-note">默认 SOFT 软约束：带优先级权重参与软评分，不阻断硬约束，不直接生效。</div>
              )}
              <div className="v2-rule-actions">
                <button type="button" className="v2-btn v2-btn-sm" disabled={actionBusy === `conflict-${r.rule_code}`} onClick={() => void checkConflict(r.rule_code)} data-testid={`v2-cfg-rule-conflict-${r.rule_code}`}>
                  {actionBusy === `conflict-${r.rule_code}` ? '预检中…' : '冲突预检'}
                </button>
                {r.status === 'ACTIVE' ? (
                  <span className="v2-muted" data-testid={`v2-cfg-rule-active-${r.rule_code}`}>当前生效</span>
                ) : (
                  <button type="button" className="v2-btn v2-btn-sm v2-btn-primary" disabled={actionBusy === `activate-${r.rule_code}` || r.conflict_check_status === 'CONFLICT'} onClick={() => void activateRule(r.rule_code)} data-testid={`v2-cfg-rule-activate-${r.rule_code}`}>
                    {actionBusy === `activate-${r.rule_code}` ? '生效中…' : '一键确认生效'}
                  </button>
                )}
                {r.status !== 'DISABLED' ? (
                  <button type="button" className="v2-btn v2-btn-sm" disabled={actionBusy === `disable-${r.rule_code}`} onClick={() => void disableRule(r.rule_code)} data-testid={`v2-cfg-rule-disable-${r.rule_code}`}>
                    {actionBusy === `disable-${r.rule_code}` ? '停用中…' : '停用'}
                  </button>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      ) : null}
    </section>
  );
}
