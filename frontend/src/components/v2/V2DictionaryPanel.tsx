import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost, isAbortError } from '../../api/client';
import { useV2Scope } from '../../hooks/useV2Scope';
import { useAppContext } from '../../store/AppContext';
import { fmtNum, type V2ContextData, type V2DictionaryTerm } from '../../utils/v2Api';

interface DictionaryPreview {
  term_code?: string;
  old_value?: number | null;
  new_value?: number | null;
  delta?: number | null;
  delta_pp?: number | null;
  by_item?: Record<string, number>;
  no_data?: boolean;
  message?: string;
  window_start?: string;
  window_end?: string;
}
interface DictionaryDraftRes { draft?: V2DictionaryTerm; }

function isPlainTerm(term: V2DictionaryTerm): boolean {
  return String(term.term_category || '').toUpperCase() === 'TERM' && !String(term.formula_expression || '').trim();
}

function DictEditModal({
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
  const plain = isPlainTerm(term);
  const [displayName, setDisplayName] = useState(term.display_name_zh || term.term_code);
  const [explanation, setExplanation] = useState(term.plain_explanation_zh || '');
  const [formula, setFormula] = useState(term.formula_expression || '');
  const [effectiveFrom, setEffectiveFrom] = useState(ctx.window.plan_start);
  const [dateTo, setDateTo] = useState(ctx.window.snapshot_date);
  const [preview, setPreview] = useState<DictionaryPreview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !busy) onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  const runPreview = async () => {
    setError('');
    if (plain) { setError('纯术语词条仅维护白话释义，不执行 30 天历史公式回测'); return; }
    if (!formula.trim()) { setError('公式不能为空'); return; }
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
    if (!explanation.trim()) { setError('业务白话释义不能为空'); return; }
    if (!plain) {
      if (activate && !preview) { setError('请先试算 30 天历史影响并确认后再生效'); return; }
      if (activate && preview?.no_data) { setError('当前没有足够历史数据，无法确认生效'); return; }
      if (activate && !confirmed) { setError('请先勾选确认 30 天历史影响与生效日期'); return; }
    }
    setBusy(true);
    try {
      const draftRes = await apiPost<DictionaryDraftRes>(`/v2/dictionary/terms/${encodeURIComponent(term.term_code)}/drafts`, {
        tenant_id: ctx.tenant_id,
        display_name_zh: displayName,
        plain_explanation_zh: explanation,
        formula_expression: plain ? '' : formula,
        term_category: term.term_category || undefined,
        effective_from: effectiveFrom,
        date_to: dateTo,
        days: 30,
      });
      if (activate) {
        const versionNo = draftRes?.draft?.version_no;
        if (versionNo == null) throw new Error('草稿版本号缺失');
        await apiPost(`/v2/dictionary/terms/${encodeURIComponent(term.term_code)}/versions/${versionNo}/activate?tenant_id=${encodeURIComponent(ctx.tenant_id)}`, {});
      }
      onDone(activate ? '业务数据字典已保存并确认生效' : '业务数据字典草稿已保存');
    } catch (err) {
      setError(err instanceof Error ? err.message : '字典草稿保存失败');
    } finally {
      setBusy(false);
    }
  };

  const activateDisabled = busy || (!plain && (!preview || !confirmed || Boolean(preview.no_data)));

  return (
    <div className="v2-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div className="v2-modal v2-modal-lg" role="dialog" aria-modal="true" aria-label={`编辑业务数据字典：${term.term_code}`} data-testid="v2-cfg-dict-modal">
        <div className="v2-modal-head">
          <div>
            <span className="v2-eyebrow">{plain ? '业务数据字典 · 纯术语白话释义' : '业务数据字典 · 可配公式与 30 天回测'}</span>
            <h2>{term.term_code} · {term.display_name_zh}</h2>
          </div>
          <button type="button" className="v2-icon-btn" aria-label="关闭" onClick={onClose} disabled={busy}>×</button>
        </div>
        <div className="v2-form">
          <div className="v2-field-row">
            <label className="v2-field"><span>中文名称</span>
              <input className="v2-input" value={displayName} onChange={(e) => setDisplayName(e.target.value)} data-testid="v2-cfg-dict-name" />
            </label>
            <label className="v2-field"><span>生效日期 effective_from</span>
              <input className="v2-input" type="date" value={effectiveFrom} onChange={(e) => setEffectiveFrom(e.target.value)} data-testid="v2-cfg-dict-effective-from" />
            </label>
          </div>
          <label className="v2-field"><span>业务白话说明（全站 ? 悬停提示读取此字段）</span>
            <input className="v2-input" value={explanation} onChange={(e) => setExplanation(e.target.value)} data-testid="v2-cfg-dict-explanation" />
          </label>
          {!plain ? (
            <>
              <label className="v2-field"><span>公式表达式</span>
                <textarea className="v2-textarea" rows={3} value={formula} onChange={(e) => setFormula(e.target.value)} placeholder="例如 SUM(on_time_qty) / SUM(shipped_qty)" data-testid="v2-cfg-dict-formula" />
              </label>
              <div className="v2-field-row">
                <label className="v2-field"><span>历史窗口截止日</span>
                  <input className="v2-input" type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} data-testid="v2-cfg-dict-date-to" />
                </label>
                <div className="v2-field v2-field-btn-align">
                  <span>30 天历史影响</span>
                  <button type="button" className="v2-btn" onClick={() => void runPreview()} disabled={busy} data-testid="v2-cfg-dict-preview-btn">
                    {busy ? '试算中…' : '试算 30 天历史影响'}
                  </button>
                </div>
              </div>
              <div className="v2-field-note">当前支持 30 天历史回测的指标：otif_rate（OTIF 准时足量交付率）；其他指标将返回明确的“不支持”提示。</div>
            </>
          ) : (
            <div className="v2-field-note" data-testid="v2-cfg-dict-plain-term-note">该词条为纯术语（TERM），仅维护白话释义；公式编辑与 30 天历史影响预览已隐藏，保存后直接生成新版本并生效。</div>
          )}
          {!plain && preview ? (
            <div className="v2-preview-box" data-testid="v2-cfg-dict-preview">
              <div className="v2-preview-head">
                <strong>30 天历史影响预览</strong>
                <span>{preview.window_start} ~ {preview.window_end} · 草稿保存前试算，不改历史快照</span>
              </div>
              {preview.no_data ? (
                <div className="v2-form-error" data-testid="v2-cfg-dict-preview-nodata">{String(preview.message || '当前没有足够的历史数据，无法试算。')}</div>
              ) : (
                <>
                  <div className="v2-preview-grid">
                    <div><span>当前生效值</span><strong>{fmtNum(preview.old_value, 4)}</strong></div>
                    <div><span>候选公式值</span><strong>{fmtNum(preview.new_value, 4)}</strong></div>
                    <div><span>变化</span><strong className={Number(preview.delta) < 0 ? 'v2-delta-down' : 'v2-delta-up'}>{fmtNum(preview.delta, 4)} / {fmtNum(preview.delta_pp, 2)} pp</strong></div>
                  </div>
                  {preview.by_item && Object.keys(preview.by_item).length > 0 ? (
                    <div className="v2-preview-items">
                      {Object.entries(preview.by_item).map(([sku, val]) => <span key={sku} className="v2-chip">{sku} · {fmtNum(val, 2)}</span>)}
                    </div>
                  ) : null}
                  <label className="v2-confirm-check" data-testid="v2-cfg-dict-confirm-label">
                    <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} data-testid="v2-cfg-dict-confirm-check" />
                    我已确认上述 30 天历史影响，并按 effective_from={effectiveFrom} 生效
                  </label>
                </>
              )}
            </div>
          ) : null}
          {error ? <div className="v2-form-error" data-testid="v2-cfg-dict-error">{error}</div> : null}
          <div className="v2-modal-actions">
            <button type="button" className="v2-btn v2-btn-ghost" onClick={onClose} disabled={busy}>取消</button>
            {!plain ? <button type="button" className="v2-btn" onClick={() => void persist(false)} disabled={busy} data-testid="v2-cfg-dict-save-draft">仅保存草稿</button> : null}
            <button type="button" className="v2-btn v2-btn-primary" onClick={() => void persist(true)} disabled={activateDisabled} data-testid="v2-cfg-dict-activate-btn">
              {plain ? '保存白话释义并生效' : '确认生效'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

/** 配置中心模块：业务数据字典（纯术语释义 / 指标公式 30 天历史回测 + 人工勾选确认）。 */
export function V2DictionaryPanel() {
  const { scope, loading: scopeLoading } = useV2Scope();
  const { pushToast } = useAppContext();
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [terms, setTerms] = useState<V2DictionaryTerm[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [editing, setEditing] = useState<V2DictionaryTerm | null>(null);

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    if (!scope) { setCtx(null); setTerms([]); return; }
    setLoading(true);
    setError('');
    try {
      const [c, t] = await Promise.all([
        apiGet<V2ContextData>('/v2/planning/context', { tenant_id: scope.tenantId, factory_code: scope.factoryCode }, { signal, noCache: true }),
        apiGet<V2DictionaryTerm[]>('/v2/dictionary/terms', { tenant_id: scope.tenantId }, { signal, noCache: true }),
      ]);
      if (signal?.aborted) return;
      setCtx(c);
      setTerms(Array.isArray(t) ? t : []);
    } catch (err) {
      if (signal?.aborted || isAbortError(err)) return;
      setCtx(null);
      setTerms([]);
      setError(err instanceof Error ? err.message : '业务数据字典加载失败');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [scope]);

  useEffect(() => {
    const ctrl = new AbortController();
    void loadAll(ctrl.signal);
    return () => ctrl.abort();
  }, [loadAll]);

  return (
    <section className="v2u-cfg-panel" data-testid="v2-cfg-dictionary-panel">
      <div className="v2u-cfg-head">
        <div>
          <span className="v2-eyebrow">配置中心 · 业务数据字典</span>
          <h3>全站指标口径与白话解释统一在这里维护，主屏只留 ? 悬停</h3>
        </div>
        <button type="button" className="v2-btn v2-btn-ghost" onClick={() => void loadAll()} disabled={loading || !scope}>刷新</button>
      </div>
      {!scope && !scopeLoading ? <div className="v2u-inline-alert">当前账号暂无可用的账套/工厂范围。</div> : null}
      {error ? <div className="v2u-inline-alert" data-testid="v2-cfg-dict-error">业务数据字典加载失败：{error}</div> : null}
      {loading && !terms.length ? <div className="v2u-inline-loading">正在加载业务数据字典…</div> : null}
      {!loading && !error && scope && !terms.length ? <div className="v2u-empty-line" data-testid="v2-cfg-dict-empty">当前账套暂无字典词条（0 行）。</div> : null}
      {terms.length > 0 ? (
        <div className="v2u-table-scroll" data-testid="v2-cfg-dict-table">
          <table className="v2-data-table v2u-table">
            <thead><tr><th>词条编码</th><th>中文名称</th><th>分类</th><th>版本/状态</th><th>生效日</th><th>白话解释</th><th>公式口径</th><th>操作</th></tr></thead>
            <tbody>
              {terms.map((t, idx) => {
                const plain = isPlainTerm(t);
                return (
                  <tr key={`${t.term_code}-${t.version_no ?? idx}-${t.status ?? ''}-${idx}`} data-term-code={t.term_code}>
                    <td><code className="v2u-code">{t.term_code}</code></td>
                    <td>{t.display_name_zh}</td>
                    <td>{plain ? '纯术语 TERM' : '指标公式'}</td>
                    <td>v{t.version_no ?? '—'} · {t.status || '—'}</td>
                    <td>{t.effective_from || '—'}</td>
                    <td className="v2u-cell-wrap">{t.plain_explanation_zh || '—'}</td>
                    <td className="v2u-cell-wrap">{t.formula_expression || '—'}</td>
                    <td>
                      <button type="button" className="v2-btn v2-btn-ghost v2u-btn-sm" onClick={() => setEditing(t)} data-testid={`v2-cfg-dict-edit-${t.term_code}`}>
                        编辑{plain ? '释义' : '公式'}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
      {editing && ctx ? (
        <DictEditModal
          ctx={ctx}
          term={editing}
          onClose={() => setEditing(null)}
          onDone={(message) => {
            setEditing(null);
            pushToast('ok', message);
            void loadAll();
          }}
        />
      ) : null}
    </section>
  );
}
