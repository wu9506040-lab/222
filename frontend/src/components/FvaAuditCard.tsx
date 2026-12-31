import { useEffect, useState } from 'react';
import { apiGet, apiPost, fmtNum } from '../api/client';
import { useAppContext } from '../store/AppContext';

interface FvaSkuRow {
  sku_id: string;
  sku_name: string;
  wape_baseline?: number | null;
  wape_with_events?: number | null;
  fva_pp: number;
  bias_pct: number;
  bias_label: string;
  override_count?: number;
  winner?: string;
  adopt_advice?: string;
  verdict: string;
}

interface FvaAuditData {
  summary: {
    total_skus: number;
    measured_sku_count?: number;
    outlier_count?: number;
    has_real_fva_samples?: boolean;
    avg_wape_baseline?: number;
    avg_wape_with_events?: number;
    adopted_event_count?: number;
    total_manual_overrides?: number;
    avg_fva_pp: number;
    avg_bias_pct: number;
    bias_direction: string;
    value_adding_count: number;
    value_destroying_count: number;
    fva_score: number;
    headline: string;
  };
  negative_fva_skus: FvaSkuRow[];
  positive_fva_skus: FvaSkuRow[];
  sku_items?: FvaSkuRow[];
}

interface BiasDriverRow {
  category?: string;
  channel?: string;
  before_qty: number;
  adjust_qty: number;
  capital_delta_yuan: number;
}

interface BiasCorrectionPreview {
  factory: string;
  version: string;
  horizon_weeks: number;
  bias_4w_pct: number;
  threshold_pct: number;
  damping_ratio: number;
  triggered: boolean;
  recommended_adjustment_pct: number;
  before_8w_total: number;
  after_8w_total: number;
  excess_cases_8w: number;
  freed_capital_yuan: number;
  full_excess_cases_8w?: number;
  full_excess_capital_yuan?: number;
  cost_basis_note?: string;
  category_drivers: BiasDriverRow[];
  channel_drivers: BiasDriverRow[];
  active_correction?: {
    correction_id: string;
    adjustment_pct: number;
    before_8w_total?: number;
    after_8w_total?: number;
    freed_capital_yuan: number;
    excess_cases_8w: number;
    rows_written?: number;
    applied_at: string;
  } | null;
}

interface FvaAuditCardProps {
  onInspectSku?: (skuId: string) => void;
}

export default function FvaAuditCard({ onInspectSku }: FvaAuditCardProps) {
  const { factory, refreshTick, refreshAll, pushToast, currentUser } = useAppContext();
  const [data, setData] = useState<FvaAuditData | null>(null);
  const [biasPreview, setBiasPreview] = useState<BiasCorrectionPreview | null>(null);
  const [biasBusy, setBiasBusy] = useState<boolean>(false);
  const [showBiasDrivers, setShowBiasDrivers] = useState<boolean>(false);
  const [expanded, setExpanded] = useState(false);
  const [showAllNeg, setShowAllNeg] = useState(false);
  const [showAllPos, setShowAllPos] = useState(false);
  const [adoptingSku, setAdoptingSku] = useState<string>('');

  useEffect(() => {
    const fq = encodeURIComponent(factory || 'all');
    apiGet<FvaAuditData>(`/demand/fva-audit?factory=${fq}`)
      .then((res) => setData(res || null))
      .catch(() => setData(null));
    apiGet<BiasCorrectionPreview>(`/demand/bias-correction/preview?factory=${fq}`)
      .then((res) => setBiasPreview(res || null))
      .catch(() => setBiasPreview(null));
  }, [factory, refreshTick]);

  async function handleApplyBiasCorrection() {
    setBiasBusy(true);
    try {
      const res = await apiPost<{
        correction_id: string;
        adjustment_pct: number;
        before_8w_total: number;
        after_8w_total: number;
        excess_cases_8w: number;
        freed_capital_yuan: number;
        rows_written?: number;
      }>(
        '/demand/bias-correction/apply',
        { factory: factory || 'all', actor: currentUser?.display_name || '需求计划主管' },
      );
      const isCut = res.adjustment_pct < 0;
      pushToast(
        'ok',
        `已执行偏差阻尼纠偏 ${res.adjustment_pct > 0 ? '+' : ''}${res.adjustment_pct}%：8周总预测 ${fmtNum(res.before_8w_total, 0)} → ${fmtNum(res.after_8w_total, 0)} 箱（${isCut ? '调减' : '增补'} ${fmtNum(Math.abs(res.excess_cases_8w), 0)} 箱，按成本${isCut ? '释资' : '增资'} ¥${fmtNum(Math.abs(res.freed_capital_yuan) / 10000, 1)} 万，支持一键撤销）`,
      );
      refreshAll();
    } catch (e: unknown) {
      pushToast('err', `执行偏差纠偏失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setBiasBusy(false);
    }
  }

  async function handleRevertBiasCorrection() {
    setBiasBusy(true);
    try {
      const res = await apiPost<{ restored_rows: number }>(
        '/demand/bias-correction/revert',
        { factory: factory || 'all', actor: currentUser?.display_name || '需求计划主管' },
      );
      pushToast('ok', `已一键撤销偏差纠偏，精确还原 ${res.restored_rows} 条单品周度预测`);
      refreshAll();
    } catch (e: unknown) {
      pushToast('err', `撤销偏差纠偏失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setBiasBusy(false);
    }
  }

  async function handleAdoptAi(row: FvaSkuRow) {
    setAdoptingSku(row.sku_id);
    try {
      const res = await apiPost<{ cleared_overrides: number; message: string }>('/demand/fva-adopt-ai', {
        sku_id: row.sku_id,
        actor: currentUser?.display_name || '需求计划主管',
      });
      pushToast('ok', res.message || `已为「${row.sku_name}」恢复采纳 AI 系统建议值`);
      refreshAll();
    } catch (e: unknown) {
      pushToast('err', `回退采纳 AI 失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setAdoptingSku('');
    }
  }

  function handleJumpToConsensus(skuId: string) {
    if (onInspectSku) {
      onInspectSku(skuId);
      return;
    }
    const el = document.querySelector('[data-consensus-matrix-card="1"]') || document.querySelector('[data-consensus-gov="1"]');
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  if (!data?.summary) return null;
  const s = data.summary;
  const allNegSkus = (data.sku_items || [])
    .filter((x) => x.fva_pp < 0)
    .sort((a, b) => a.fva_pp - b.fva_pp);
  const allPosSkus = (data.sku_items || [])
    .filter((x) => x.fva_pp > 0)
    .sort((a, b) => b.fva_pp - a.fva_pp);
  const negRows = showAllNeg && allNegSkus.length > 0 ? allNegSkus : data.negative_fva_skus;
  const posRows = showAllPos && allPosSkus.length > 0 ? allPosSkus : data.positive_fva_skus;

  return (
    <section
      className="card"
      data-fva-audit-card="1"
      style={{
        padding: '12px 16px',
        marginBottom: 12,
        border: '1px solid rgba(37, 99, 235, 0.22)',
        background: 'linear-gradient(180deg, rgba(239, 246, 255, 0.55) 0%, #ffffff 55%)',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', minWidth: 0, flex: '1 1 auto' }}>
          <h3 style={{ margin: 0, fontSize: 13.5, fontWeight: 700, color: '#0f172a', whiteSpace: 'nowrap' }}>
            AI 预测 vs 人工复盘 (FVA)
          </h3>
          <span className={`pill ${s.avg_fva_pp >= 0 ? 'ok' : 'warn'}`} style={{ fontSize: 11, whiteSpace: 'nowrap' }}>
            综合分 {fmtNum(s.fva_score, 1)} · 净改善 {s.avg_fva_pp >= 0 ? '+' : ''}{fmtNum(s.avg_fva_pp, 2)} pp · 实测 {s.measured_sku_count ?? 0} 款{(s.outlier_count ?? 0) > 0 ? `（拦离群 ${s.outlier_count}）` : ''}
          </span>
          <span className="muted" style={{ fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={`${s.headline} · ${s.bias_direction}`}>
            {s.bias_direction}
          </span>
        </div>
        <button
          type="button"
          className="btn btn-xs"
          data-fva-toggle="1"
          style={{ fontSize: 11.5, whiteSpace: 'nowrap', flexShrink: 0 }}
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? '收起明细' : '查看 AI vs 人工对比明细'}
        </button>
      </div>

      {biasPreview && (biasPreview.triggered || biasPreview.active_correction) && (
        <div
          data-bias-correction-bar="1"
          style={{
            marginTop: 8,
            padding: '8px 12px',
            borderRadius: 8,
            border: biasPreview.active_correction ? '1px solid #a7f3d0' : '1px solid #fde68a',
            background: biasPreview.active_correction ? '#ecfdf5' : '#fffbeb',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 12,
            flexWrap: 'wrap',
            fontSize: 12,
          }}
        >
          <div style={{ color: biasPreview.active_correction ? '#065f46' : '#92400e', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            {biasPreview.active_correction ? (() => {
              const ac = biasPreview.active_correction;
              const isCut = ac.adjustment_pct < 0;
              return (
                <>
                  <span className="pill ok" style={{ fontSize: 11 }} data-bias-receipt="1">已执行偏差纠偏</span>
                  <span>
                    8周总预测 <b className="tnum">{fmtNum(ac.before_8w_total ?? biasPreview.before_8w_total, 0)}</b> → <b className="tnum">{fmtNum(ac.after_8w_total ?? biasPreview.after_8w_total, 0)}</b> 箱
                    {' '}· 调幅 <b>{ac.adjustment_pct > 0 ? '+' : ''}{ac.adjustment_pct}%</b>
                    {' '}· {isCut ? '净调减' : '净增补'} <b className="tnum">{fmtNum(Math.abs(ac.excess_cases_8w), 0)}</b> 箱
                    {' '}· 按单位成本{isCut ? '释资' : '增资'} <b className="tnum">¥{fmtNum(Math.abs(ac.freed_capital_yuan) / 10000, 1)} 万</b>
                  </span>
                </>
              );
            })() : (() => {
              const fullCases = Math.abs(biasPreview.full_excess_cases_8w ?? biasPreview.excess_cases_8w);
              const fullCapWan = Math.abs(biasPreview.full_excess_capital_yuan ?? biasPreview.freed_capital_yuan) / 10000;
              const isOver = biasPreview.bias_4w_pct > 0;
              return (
                <>
                  <span className="pill warn" style={{ fontSize: 11 }}>
                    慢性偏差 {biasPreview.bias_4w_pct > 0 ? '+' : ''}{biasPreview.bias_4w_pct}%
                  </span>
                  <span>
                    {isOver ? '持续乐观高估' : '持续保守低估'} → 全量{isOver ? '多备' : '缺口'}约 <b className="tnum">{fmtNum(fullCases, 0)}</b> 箱（成本口径 <b>¥{fmtNum(fullCapWan, 1)} 万</b>）；本次 {Math.round(biasPreview.damping_ratio * 100)}% 阻尼纠偏拟{isOver ? '调减' : '增补'} <b className="tnum">{fmtNum(Math.abs(biasPreview.excess_cases_8w), 0)}</b> 箱（8周 {fmtNum(biasPreview.before_8w_total, 0)} → {fmtNum(biasPreview.after_8w_total, 0)} 箱，{isOver ? '释资' : '增资'} <b>¥{fmtNum(Math.abs(biasPreview.freed_capital_yuan) / 10000, 1)} 万</b>）
                    {biasPreview.category_drivers.slice(0, 2).length > 0 && (
                      <span className="muted" style={{ marginLeft: 6 }}>
                        主因：{biasPreview.category_drivers.slice(0, 2).map((d) => d.category).join('、')}
                      </span>
                    )}
                  </span>
                </>
              );
            })()}
          </div>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <button
              type="button"
              className="btn btn-xs"
              data-bias-drivers-toggle="1"
              onClick={() => setShowBiasDrivers((v) => !v)}
            >
              {showBiasDrivers ? '收起归因' : '查看归因'}
            </button>
            {biasPreview.active_correction ? (
              <button
                type="button"
                className="btn btn-xs"
                data-bias-revert-btn="1"
                disabled={biasBusy}
                onClick={() => void handleRevertBiasCorrection()}
              >
                {biasBusy ? '撤销中…' : '一键撤销纠偏'}
              </button>
            ) : (
              <button
                type="button"
                className="btn btn-xs btn-primary"
                data-bias-apply-btn="1"
                disabled={biasBusy}
                onClick={() => void handleApplyBiasCorrection()}
              >
                {biasBusy ? '纠偏中…' : `一键阻尼纠偏 (${biasPreview.recommended_adjustment_pct > 0 ? '+' : ''}${biasPreview.recommended_adjustment_pct}%)`}
              </button>
            )}
          </div>
          {showBiasDrivers && (
            <div style={{ width: '100%', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 10, marginTop: 4, paddingTop: 8, borderTop: '1px dashed rgba(146,64,14,0.22)' }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 11.5, marginBottom: 4, color: '#334155' }}>品类影响 Top 4</div>
                {biasPreview.category_drivers.slice(0, 4).map((d, i) => (
                  <div key={d.category || i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11.5, padding: '2px 0' }}>
                    <span>{d.category}</span>
                    <span className="tnum">{d.adjust_qty > 0 ? '+' : ''}{fmtNum(d.adjust_qty, 0)} 箱 · ¥{fmtNum(Math.abs(d.capital_delta_yuan) / 10000, 1)}万</span>
                  </div>
                ))}
              </div>
              <div>
                <div style={{ fontWeight: 700, fontSize: 11.5, marginBottom: 4, color: '#334155' }}>渠道影响 Top 4</div>
                {biasPreview.channel_drivers.slice(0, 4).map((d, i) => (
                  <div key={d.channel || i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11.5, padding: '2px 0' }}>
                    <span>{d.channel}</span>
                    <span className="tnum">{d.adjust_qty > 0 ? '+' : ''}{fmtNum(d.adjust_qty, 0)} 箱 · ¥{fmtNum(Math.abs(d.capital_delta_yuan) / 10000, 1)}万</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {expanded && (
        <>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              flexWrap: 'wrap',
              marginTop: 10,
              fontSize: 11.5,
              color: '#334155',
            }}
          >
            <span style={{ padding: '1px 8px', borderRadius: 999, background: '#eff6ff', border: '1px solid #bfdbfe' }}>
              ① <b>已知事件</b>（合同/大促）→ 自动进入正式预测
            </span>
            <span style={{ padding: '1px 8px', borderRadius: 999, background: '#fffbeb', border: '1px solid #fde68a' }}>
              ② <b>突发事件</b>（急单/停产）→ 去顶部「多因子沙箱」模拟
            </span>
            <span style={{ padding: '1px 8px', borderRadius: 999, background: '#f8fafc', border: '1px solid #cbd5e1' }}>
              ③ <b>人工手工改数</b>（下方共识治理台）→ 历史出实绩后算 FVA，帮倒忙的商品可一键切为「未来改用 AI」（不改历史）
            </span>
          </div>
          <div
            data-fva-detail-grid="1"
            style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(420px, 1fr))', gap: 12, marginTop: 10 }}
          >
          <div style={{ padding: 10, borderRadius: 8, background: '#fef2f2', border: '1px solid #fecaca' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
              <span style={{ fontSize: 12.5, fontWeight: 700, color: '#991b1b' }}>
                🔴 负向噪音 Top SKU（AI 更准 · 人工调整后误差反而扩大）
              </span>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ fontSize: 11, color: '#b91c1c' }}>历史证明 AI 更准 → 建议未来周改用 AI</span>
                {allNegSkus.length > data.negative_fva_skus.length && (
                  <button
                    type="button"
                    className="btn-link-xs"
                    data-fva-toggle-all-neg="1"
                    onClick={() => setShowAllNeg((v) => !v)}
                    style={{ color: '#991b1b', fontWeight: 700 }}
                  >
                    {showAllNeg ? '收起 Top 5' : `展开全部 ${allNegSkus.length} 个`}
                  </button>
                )}
              </div>
            </div>
            {negRows.length === 0 ? (
              <div className="muted" style={{ fontSize: 12 }}>
                {(s.measured_sku_count ?? 0) > 0 && posRows.length > 0
                  ? '当前实测样本中暂无负向干预 SKU。'
                  : '暂无可对比的实绩回测样本（measured = 0），暂不出具正向改善结论。'}
              </div>
            ) : (
              <div style={{ maxHeight: showAllNeg ? 300 : undefined, overflowY: showAllNeg ? 'auto' : undefined }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11.5 }}>
                <thead>
                  <tr style={{ color: '#7f1d1d', borderBottom: '1px solid #fecaca', textAlign: 'left' }}>
                    <th style={{ padding: '3px 4px' }}>商品 (SKU)</th>
                    <th style={{ padding: '3px 4px', textAlign: 'right' }}>AI 误差</th>
                    <th style={{ padding: '3px 4px', textAlign: 'right' }}>人工调后</th>
                    <th style={{ padding: '3px 4px', textAlign: 'right' }}>调优增益</th>
                    <th style={{ padding: '3px 4px', textAlign: 'right' }}>未来周策略</th>
                  </tr>
                </thead>
                <tbody>
                  {negRows.map((it) => (
                    <tr key={it.sku_id} style={{ borderBottom: '1px dashed rgba(252,165,165,0.5)' }}>
                      <td style={{ padding: '5px 4px', fontWeight: 600, color: '#0f172a' }}>
                        {it.sku_id} · {it.sku_name}
                      </td>
                      <td className="tnum" style={{ padding: '5px 4px', textAlign: 'right', color: '#047857', fontWeight: 600 }}>
                        {it.wape_baseline != null ? `${fmtNum(it.wape_baseline, 1)}%` : '—'}
                      </td>
                      <td className="tnum" style={{ padding: '5px 4px', textAlign: 'right', color: '#dc2626', fontWeight: 600 }}>
                        {it.wape_with_events != null ? `${fmtNum(it.wape_with_events, 1)}%` : '—'}
                      </td>
                      <td className="tnum" style={{ padding: '5px 4px', textAlign: 'right', color: '#dc2626', fontWeight: 700 }}>
                        {fmtNum(it.fva_pp, 2)} pp
                      </td>
                      <td style={{ padding: '5px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <button
                          type="button"
                          className="btn btn-xs"
                          data-fva-adopt-ai={it.sku_id}
                          disabled={adoptingSku === it.sku_id}
                          title="仅清除该商品未来周的人工覆盖，让下周及以后采用 AI 预测（绝不修改历史数据）"
                          style={{ background: '#ffffff', borderColor: '#fca5a5', color: '#b91c1c', marginRight: 4 }}
                          onClick={() => void handleAdoptAi(it)}
                        >
                          {adoptingSku === it.sku_id ? '处理中…' : '未来改用 AI'}
                        </button>
                        <button
                          type="button"
                          className="btn-link-xs"
                          data-fva-jump-sku={it.sku_id}
                          onClick={() => handleJumpToConsensus(it.sku_id)}
                        >
                          去共识表
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            )}
          </div>

          <div style={{ padding: 10, borderRadius: 8, background: '#f0fdfa', border: '1px solid #99f6e4' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
              <span style={{ fontSize: 12.5, fontWeight: 700, color: '#115e59' }}>
                🟢 正向增值 Top SKU（人工/事件更准 · 有效降低误差）
              </span>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ fontSize: 11, color: '#0f766e' }}>历史证明人工更准 → 未来继续采纳共识</span>
                {allPosSkus.length > data.positive_fva_skus.length && (
                  <button
                    type="button"
                    className="btn-link-xs"
                    data-fva-toggle-all-pos="1"
                    onClick={() => setShowAllPos((v) => !v)}
                    style={{ color: '#0f766e', fontWeight: 700 }}
                  >
                    {showAllPos ? '收起 Top 5' : `展开全部 ${allPosSkus.length} 个`}
                  </button>
                )}
              </div>
            </div>
            {posRows.length === 0 ? (
              <div className="muted" style={{ fontSize: 12 }}>暂无显著正向增值记录。</div>
            ) : (
              <div style={{ maxHeight: showAllPos ? 300 : undefined, overflowY: showAllPos ? 'auto' : undefined }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11.5 }}>
                <thead>
                  <tr style={{ color: '#115e59', borderBottom: '1px solid #99f6e4', textAlign: 'left' }}>
                    <th style={{ padding: '3px 4px' }}>商品 (SKU)</th>
                    <th style={{ padding: '3px 4px', textAlign: 'right' }}>AI 误差</th>
                    <th style={{ padding: '3px 4px', textAlign: 'right' }}>人工调后</th>
                    <th style={{ padding: '3px 4px', textAlign: 'right' }}>调优增益</th>
                    <th style={{ padding: '3px 4px', textAlign: 'right' }}>采纳结论</th>
                  </tr>
                </thead>
                <tbody>
                  {posRows.map((it) => (
                    <tr key={it.sku_id} style={{ borderBottom: '1px dashed rgba(153,246,228,0.6)' }}>
                      <td style={{ padding: '5px 4px', fontWeight: 600, color: '#0f172a' }}>
                        {it.sku_id} · {it.sku_name}
                      </td>
                      <td className="tnum" style={{ padding: '5px 4px', textAlign: 'right', color: '#64748b' }}>
                        {it.wape_baseline != null ? `${fmtNum(it.wape_baseline, 1)}%` : '—'}
                      </td>
                      <td className="tnum" style={{ padding: '5px 4px', textAlign: 'right', color: '#0f766e', fontWeight: 700 }}>
                        {it.wape_with_events != null ? `${fmtNum(it.wape_with_events, 1)}%` : '—'}
                      </td>
                      <td className="tnum" style={{ padding: '5px 4px', textAlign: 'right', color: '#0f766e', fontWeight: 700 }}>
                        +{fmtNum(it.fva_pp, 2)} pp
                      </td>
                      <td style={{ padding: '5px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <span style={{ color: '#047857', fontWeight: 600, marginRight: 6 }}>✓ 采纳共识</span>
                        <button
                          type="button"
                          className="btn-link-xs"
                          data-fva-jump-sku={it.sku_id}
                          onClick={() => handleJumpToConsensus(it.sku_id)}
                        >
                          去共识表
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            )}
          </div>
        </div>
        </>
      )}
    </section>
  );
}
