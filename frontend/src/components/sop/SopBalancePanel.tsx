import { useState } from 'react';
import { SopOverviewChart } from '../charts/SopOverviewChart';
import { fmtNum } from '../../api/client';
import TraceNumber from '../TraceNumber';
import type { SopBalanceOverview } from './sopTypes';

export interface SopBalancePanelProps {
  balanceData: SopBalanceOverview | null;
  loading?: boolean;
  error?: string;
  onRetry?: () => void;
  uom: string;
  branchBusyKey: string;
  onOpenBalanceBranch: (week?: string, bottleneckLine?: string, gapQty?: number) => void;
  onSwitchToProduct: () => void;
  onNavigateInventory: () => void;
  onNavigateAps: (week: string, bottleneckLine?: string) => void;
}

export function SopBalancePanel({
  balanceData,
  loading = false,
  error = '',
  onRetry,
  uom,
  branchBusyKey,
  onOpenBalanceBranch,
  onSwitchToProduct,
  onNavigateInventory,
  onNavigateAps,
}: SopBalancePanelProps) {
  const [onlyGapWeeks, setOnlyGapWeeks] = useState(false);
  if (!balanceData) {
    return (
      <div className="v1413-balance-wrap" data-sop-balance-panel="1">
        <div
          role={error ? 'alert' : 'status'}
          data-state-banner={error ? 'error' : 'loading'}
          style={{
            display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12,
            padding: '16px 20px', borderRadius: 10,
            background: error ? '#fef2f2' : '#f8fafc',
            border: `1px solid ${error ? '#fecaca' : '#e2e8f0'}`,
            color: error ? '#991b1b' : '#475569',
          }}
        >
          <div>
            <strong>{error ? '产销平衡数据加载失败（不展示虚假 0 缺口）' : loading ? '正在计算产销平衡与跨线分流数据…' : '暂无产销平衡数据'}</strong>
            {error && <div style={{ fontSize: 12, marginTop: 2 }}>{error}</div>}
          </div>
          {error && onRetry && (
            <button type="button" className="btn btn-sm" onClick={onRetry}>重试加载</button>
          )}
        </div>
      </div>
    );
  }
  const fcRows = (balanceData?.balance_trend || []).filter((pt) => pt.phase === 'forecast');
  const visibleRows = onlyGapWeeks
    ? fcRows.filter((pt) => Math.round(Number(pt.net_gap_after_balance ?? pt.net_gap_after_prebuild ?? pt.gap ?? 0)) > 0)
    : fcRows;
  const invByWk = new Map((balanceData?.inventory_trend || []).map((x) => [x.week, x]));
  const totalDemand = Math.round(fcRows.reduce((a, r) => a + Number(r.forecast_need || 0), 0));
  const totalCap = Math.round(fcRows.reduce((a, r) => a + Number(r.effective_capacity || 0), 0));
  const totalPrebuildUse = Math.round(fcRows.reduce((a, r) => a + Number(r.prebuild_use_qty || 0), 0));
  const totalAltResolved = Math.round(fcRows.reduce((a, r) => a + Number(r.alt_line_resolved_qty || 0), 0));
  const totalRawGap = Math.round(fcRows.reduce((a, r) => a + Number(r.gap || 0), 0));
  const totalNetGap = Math.round(fcRows.reduce((a, r) => a + Number(r.net_gap_after_balance ?? r.net_gap_after_prebuild ?? r.gap ?? 0), 0));
  const totalMitigated = totalPrebuildUse + totalAltResolved;
  const topTransfers = balanceData?.balance_waterfall?.top_transfers || [];

  return (
    <div className="v1413-balance-wrap" data-sop-balance-panel="1">
      <div className="v3-sop-kpis">
        
      <div className="card v3-kpi-card">
          <div className="v3-kpi-label">未来 {fcRows.length} 周预测总需求</div>
          <div className="v3-kpi-val tnum">
            <TraceNumber traceRef="demand_total:all:main" title="点击查看未来 8 周需求预测构成公式">
              {fmtNum(totalDemand)} {uom}
            </TraceNumber>
          </div>
          <div className="v3-kpi-sub">与经营总览、需求预测 100% 同源</div>
        </div>
        <div className="card v3-kpi-card">
          <div className="v3-kpi-label">区间有效总产能</div>
          <div className="v3-kpi-val tnum">
            <TraceNumber traceRef="capacity_bottleneck:top:main" title="点击查看瓶颈产线与有效工时公式">
              {fmtNum(totalCap)} {uom}
            </TraceNumber>
          </div>
          <div className="v3-kpi-sub">按 12h/天工作制与三层工艺节拍核算</div>
        </div>
        <div className="card v3-kpi-card">
          <div className="v3-kpi-label">备库 + 跨线自动化解</div>
          <div className="v3-kpi-val tnum" style={{ color: '#047857' }}>+{fmtNum(totalMitigated)} {uom}</div>
          <div className="v3-kpi-sub">
            原缺口 {fmtNum(totalRawGap)} · 备库 +{fmtNum(totalPrebuildUse)} · 跨线 +{fmtNum(totalAltResolved)}
            {topTransfers.length > 0 ? `（${topTransfers.slice(0, 2).map((t) => `${t.from_line}→${t.to_line}`).join('/')}）` : ''}
          </div>
        </div>
        <div className="card v3-kpi-card">
          <div className="v3-kpi-label">均衡后净缺口（需人工拍板）</div>
          <div className="v3-kpi-val tnum" style={{ color: totalNetGap > 0 ? '#dc2626' : '#047857' }}>
            <TraceNumber traceRef="net_gap:all:main" title="点击查看备库与跨线分流后真实净缺口计算链">
              {fmtNum(totalNetGap)} {uom}
            </TraceNumber>
          </div>
          <div className="v3-kpi-sub">
            {totalNetGap > 0 ? '已吃满兼容线与弹性备库，建议瓶颈加班/外协' : '全部周次产销平衡，无需额外加班'}
          </div>
        </div>
      </div>

      <SopOverviewChart
        data={fcRows.map((r) => ({
          week: r.week,
          demand: Number(r.forecast_need || 0),
          capacity: Number(r.effective_capacity || 0),
          prebuild: Number(r.prebuild_use_qty || 0),
        }))}
        onSelectWeek={(wk) => onNavigateAps(wk)}
      />

      <div className="card" style={{ padding: 16 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
          <div>
            <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: '#0f172a' }}>
              周度产-销-存平衡总表（需求 · 产能 · 提前备库 · 期末库存 · 净缺口）
            </h3>
            <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
              与经营总览大盘同源计算；点击「生成加班/外协分支试算」可在当前页对比三套产能方案成本，点击「成品库存与分仓调拨」可下钻单品水位。
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <button type="button" className={`ds-chip ${onlyGapWeeks ? 'is-active' : ''}`} data-sop-gap-only-chip="1" onClick={() => setOnlyGapWeeks((v) => !v)}>
              {onlyGapWeeks ? '✓ 仅看净缺口周' : '仅看净缺口周'}
            </button>
            {totalNetGap > 0 && (
              <button
                type="button"
                className="btn btn-xs btn-primary"
                disabled={branchBusyKey === 'balance-all'}
                onClick={() => onOpenBalanceBranch(undefined, undefined, totalNetGap)}
              >
                {branchBusyKey === 'balance-all' ? '试算中…' : '生成加班/外协分支试算'}
              </button>
            )}
            <button type="button" className="btn btn-xs" onClick={onSwitchToProduct}>
              去分仓补货与调拨 →
            </button>
            <button type="button" className="btn btn-xs btn-soft" onClick={onNavigateInventory}>
              去库存齐套与质检放行 →
            </button>
            <a className="btn btn-xs" href="/config?tab=rules">调安全库存天数 →</a>
          </div>
        </div>
        <div style={{ overflowX: 'auto' }}>
          <table className="v136-table">
            <thead>
              <tr>
                <th>周次</th>
                <th className="num">预测需求 ({uom})</th>
                <th className="num">有效产能 ({uom})</th>
                <th className="num">计划产出含备库 ({uom})</th>
                <th className="num">提前备库入 / 用</th>
                <th className="num">同工艺跨线分流</th>
                <th className="num">均衡后净缺口 ({uom})</th>
                <th className="num">期末预计库存</th>
                <th>平衡状态</th>
                <th className="ds-sticky-act" style={{ textAlign: 'right' }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {visibleRows.map((pt) => {
                const pbIn = Math.round(Number(pt.prebuild_in_qty || 0));
                const pbUse = Math.round(Number(pt.prebuild_use_qty || 0));
                const altQty = Math.round(Number(pt.alt_line_resolved_qty || 0));
                const altRoutes = Array.from(new Set((pt.alt_line_transfers || []).map((t) => `${t.from_line}→${t.to_line}`))).slice(0, 2);
                const netGap = Math.round(Number(pt.net_gap_after_balance ?? pt.net_gap_after_prebuild ?? pt.gap ?? 0));
                const rawGap = Math.round(Number(pt.gap || 0));
                const invPt = invByWk.get(pt.week);
                const statusLabel = netGap > 0
                  ? '净缺口需处置'
                  : altQty > 0
                    ? '跨线均衡化解'
                    : rawGap > 0 && pbUse > 0
                      ? '提前备库已化解'
                      : pbIn > 0
                        ? '提前备库蓄水'
                        : '产销平衡';
                const statusCls = netGap > 0 ? 'is-risk' : rawGap > 0 ? 'is-ok' : pbIn > 0 ? 'is-warn' : 'is-ok';
                return (
                  <tr key={pt.week}>
                    <td className="tnum" style={{ fontWeight: 600 }}>{pt.week}</td>
                    <td className="num tnum">{fmtNum(Math.round(pt.forecast_need))}</td>
                    <td className="num tnum">{fmtNum(Math.round(pt.effective_capacity))}</td>
                    <td className="num tnum" style={{ fontWeight: 600 }}>
                      {fmtNum(Math.round(pt.planned_output_with_prebuild ?? pt.planned_output))}
                    </td>
                    <td className="num tnum" style={{ color: '#047857' }}>
                      {pbIn > 0 ? `+${fmtNum(pbIn)} 入` : ''}{pbIn > 0 && pbUse > 0 ? ' / ' : ''}{pbUse > 0 ? `${fmtNum(pbUse)} 用` : (pbIn === 0 ? '—' : '')}
                    </td>
                    <td className="num tnum" style={{ color: '#0369a1', whiteSpace: 'nowrap' }}>
                      {altQty > 0 ? (
                        <span>
                          +{fmtNum(altQty)}
                          {altRoutes.length > 0 && (
                            <span className="pill" style={{ marginLeft: 4, fontSize: 10, padding: '1px 5px', background: '#e0f2fe', color: '#075985' }}>
                              {altRoutes.join('/')}
                            </span>
                          )}
                        </span>
                      ) : '—'}
                    </td>
                    <td className="num tnum" style={{ fontWeight: 700, color: netGap > 0 ? '#dc2626' : '#047857' }}>
                      {netGap > 0 ? fmtNum(netGap) : '0'}
                    </td>
                    <td className="num tnum">
                      {invPt ? `${fmtNum(Math.round(invPt.inventory))} (${invPt.network_dos_days ?? '—'}天)` : '—'}
                    </td>
                    <td>
                      <span className={`v136-status ${statusCls}`}>{statusLabel}</span>
                    </td>
                    <td className="ds-sticky-act" style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      {netGap > 0 ? (
                        <div style={{ display: 'inline-flex', gap: 6 }}>
                          <button
                            type="button"
                            className="btn btn-xs btn-soft"
                            disabled={branchBusyKey === pt.week}
                            onClick={() => onOpenBalanceBranch(pt.week, pt.bottleneck_line, netGap)}
                          >
                            {branchBusyKey === pt.week ? '算中…' : '分支试算'}
                          </button>
                          <button
                            type="button"
                            className="btn btn-xs btn-soft"
                            onClick={() => onNavigateAps(pt.week, pt.bottleneck_line)}
                          >
                            去排程 →
                          </button>
                        </div>
                      ) : (
                        <span className="muted" style={{ fontSize: 12 }}>无需干预</span>
                      )}
                    </td>
                  </tr>
                );
              })}
              {fcRows.length === 0 && (
                <tr><td colSpan={10} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>正在加载产销平衡总表…</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
