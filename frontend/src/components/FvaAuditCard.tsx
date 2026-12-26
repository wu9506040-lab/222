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

interface FvaAuditCardProps {
  onInspectSku?: (skuId: string) => void;
}

export default function FvaAuditCard({ onInspectSku }: FvaAuditCardProps) {
  const { factory, refreshTick, refreshAll, pushToast, currentUser } = useAppContext();
  const [data, setData] = useState<FvaAuditData | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [showAllNeg, setShowAllNeg] = useState(false);
  const [showAllPos, setShowAllPos] = useState(false);
  const [adoptingSku, setAdoptingSku] = useState<string>('');

  useEffect(() => {
    apiGet<FvaAuditData>(`/demand/fva-audit?factory=${encodeURIComponent(factory || 'all')}`)
      .then((res) => setData(res || null))
      .catch(() => setData(null));
  }, [factory, refreshTick]);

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
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <h3 style={{ margin: 0, fontSize: 14.5, fontWeight: 700, color: '#0f172a' }}>
              FVA 历史复盘与未来采纳策略（AI 预测 vs 人工调整）
            </h3>
            <span className={`pill ${s.avg_fva_pp >= 0 ? 'ok' : 'warn'}`} style={{ fontSize: 11 }}>
              综合分 {fmtNum(s.fva_score, 1)} · 净改善 {s.avg_fva_pp >= 0 ? '+' : ''}{fmtNum(s.avg_fva_pp, 2)} pp
            </span>
          </div>
          <div className="muted" style={{ fontSize: 12, marginTop: 3 }}>
            {s.headline} · {s.bias_direction}
          </div>
        </div>
        <button
          type="button"
          className="btn"
          data-fva-toggle="1"
          style={{ fontSize: 12, whiteSpace: 'nowrap' }}
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? '收起对比明细' : '查看 AI vs 人工对比明细'}
        </button>
      </div>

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
              <div className="muted" style={{ fontSize: 12 }}>暂无负向干预 SKU，所有调整均带来正向改善。</div>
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
