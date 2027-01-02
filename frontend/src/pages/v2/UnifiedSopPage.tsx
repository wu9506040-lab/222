import { useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { fmtNum, fmtPct } from '../../utils/v2Api';
import { useV2Planning } from '../../hooks/useV2Planning';
import { UnifiedPageHeader, UnifiedPageState } from '../../components/v2/UnifiedPageHeader';
import { fgUnit, itemNameOf, shortDate, stage1Of, stage2Of, stage3Of, stage4Of } from '../../components/v2/pages/v2PageUtils';

export default function UnifiedSopPage() {
  const navigate = useNavigate();
  const { scope, scopeLoading, scopeError, ctx, stages, loading, error, reload, reloadScope } = useV2Planning();
  const s1 = stage1Of(stages);
  const s2 = stage2Of(stages);
  const s3 = stage3Of(stages);
  const s4 = stage4Of(stages);
  const unit = fgUnit(ctx);

  const metrics = useMemo(() => {
    const effectiveDemand = Object.values(s1?.by_item || {}).reduce((acc, it) => acc + Number(it.effective_gross_total || 0), 0);
    const plannedOutput = Object.values(s3?.by_item || {}).reduce((acc, it) => acc + Number(it.total_planned_production || 0), 0);
    let totalLoad = 0;
    let totalNet = 0;
    const lineStats: Array<{ code: string; name: string; load: number; net: number; util: number }> = [];
    Object.values(s4?.by_line || {}).forEach((line) => {
      let load = 0;
      let net = 0;
      Object.values(line.by_date || {}).forEach((d) => {
        load += Number(d.load_hours || 0);
        net += Number(d.net_available_hours || 0);
      });
      totalLoad += load;
      totalNet += net;
      lineStats.push({ code: line.line_code, name: line.line_name, load, net, util: net > 0 ? load / net : 0 });
    });
    const bottleneck = lineStats.slice().sort((a, b) => b.util - a.util)[0] || null;
    return { effectiveDemand, plannedOutput, totalLoad, totalNet, avgLoad: totalNet > 0 ? totalLoad / totalNet : 0, bottleneck };
  }, [s1, s3, s4]);

  const chartData = useMemo(() => {
    const map = new Map<string, { date: string; 有效需求: number; 计划产出: number; 净可用产能工时: number; 负荷工时: number }>();
    Object.values(s2?.by_item || {}).forEach((item) => {
      Object.values(item.by_date || {}).forEach((r) => {
        const cur = map.get(r.date) || { date: r.date, 有效需求: 0, 计划产出: 0, 净可用产能工时: 0, 负荷工时: 0 };
        cur.有效需求 = Number((cur.有效需求 + Number(r.gross_requirement || 0)).toFixed(2));
        cur.计划产出 = Number((cur.计划产出 + Number(r.planned_production || 0)).toFixed(2));
        map.set(r.date, cur);
      });
    });
    Object.values(s4?.by_line || {}).forEach((line) => {
      Object.values(line.by_date || {}).forEach((d) => {
        const cur = map.get(d.calendar_date) || { date: d.calendar_date, 有效需求: 0, 计划产出: 0, 净可用产能工时: 0, 负荷工时: 0 };
        cur.净可用产能工时 = Number((cur.净可用产能工时 + Number(d.net_available_hours || 0)).toFixed(2));
        cur.负荷工时 = Number((cur.负荷工时 + Number(d.load_hours || 0)).toFixed(2));
        map.set(d.calendar_date, cur);
      });
    });
    return Array.from(map.values()).sort((a, b) => a.date.localeCompare(b.date));
  }, [s2, s4]);

  const balanceRows = useMemo(() => {
    const codes = Array.from(new Set([
      ...Object.keys(s2?.by_item || {}),
      ...Object.keys(s3?.by_item || {}),
    ]));
    return codes.map((code) => {
      const n = s2?.by_item?.[code];
      const m = s3?.by_item?.[code];
      const gross = Number(n?.total_gross_requirement ?? m?.total_gross_requirement ?? 0);
      const net = Number(n?.total_net_requirement ?? 0);
      const planned = Number(m?.total_planned_production ?? 0);
      const daily = Object.values(m?.daily_balance || {});
      const belowDays = daily.filter((r) => r.below_safety_stock).length;
      const minEnding = daily.length ? Math.min(...daily.map((r) => Number(r.projected_ending_inventory || 0))) : null;
      const safety = daily.length ? Math.max(...daily.map((r) => Number(r.safety_stock || 0))) : Number(n?.safety_stock || 0);
      return {
        code,
        name: itemNameOf(ctx, code),
        unit: m?.base_uom || n?.base_uom || itemUnit(ctx, code),
        gross,
        net,
        planned,
        gap: Number((planned - gross).toFixed(2)),
        minEnding,
        safety,
        belowDays,
      };
    });
  }, [ctx, s2, s3]);

  function itemUnit(context: typeof ctx, code: string): string {
    const it = (context?.items || []).find((x) => x.item_code === code);
    return it?.base_uom || '单位';
  }

  const hasData = Boolean(ctx && stages && chartData.length > 0);
  const scopeLabel = scope ? `${scope.tenantId} · ${scope.factoryCode}` : scopeLoading ? '范围加载中…' : '未选择账套/工厂';

  return (
    <div className="v2p-page" data-page-id="sop" data-testid="v2p-sop">
      <UnifiedPageHeader
        eyebrow="产销平衡 · 净需求 / MPS / APS 产能联动"
        title="产销平衡"
        description="将有效需求、净需求、主计划产出与产线净可用产能放在同一张图与同一张表里，一眼看清供需缺口与安全库存风险。"
        scopeLabel={scopeLabel}
        actions={(
          <>
            <button type="button" className="v2-btn v2-btn-ghost" onClick={() => navigate('/demand')} data-testid="v2p-sop-open-demand">查看需求预测</button>
            <button type="button" className="v2-btn v2-btn-primary" onClick={() => navigate('/mps')} data-testid="v2p-sop-open-mps">进入主生产计划</button>
          </>
        )}
      />
      <UnifiedPageState
        scopeLoading={scopeLoading}
        scopeError={scopeError}
        loading={loading}
        error={error}
        hasData={hasData}
        emptyText="当前账套暂无供需平衡与产能数据。"
        onRetry={reload}
        onRetryScope={reloadScope}
      />

      {hasData ? (
        <>
          <div className="v2p-cards" data-testid="v2p-sop-kpi-grid">
            <div className="v2p-card is-accent" data-testid="v2p-sop-kpi-demand">
              <div className="v2p-card-label">总有效需求</div>
              <div className="v2p-card-value">{fmtNum(metrics.effectiveDemand, 0)} {unit}</div>
              <div className="v2p-card-sub">预测与订单冲减后的有效毛需求合计</div>
            </div>
            <div className="v2p-card" data-testid="v2p-sop-kpi-output">
              <div className="v2p-card-label">总计划产出</div>
              <div className="v2p-card-value">{fmtNum(metrics.plannedOutput, 0)} {unit}</div>
              <div className="v2p-card-sub">MPS 主计划平衡后的计划生产总量</div>
            </div>
            <div className="v2p-card" data-testid="v2p-sop-kpi-capacity">
              <div className="v2p-card-label">总净可用产能工时</div>
              <div className="v2p-card-value">{fmtNum(metrics.totalNet, 1)} h</div>
              <div className="v2p-card-sub">总负荷 {fmtNum(metrics.totalLoad, 1)} h · 按 APS 产线班次日历汇总</div>
            </div>
            <div className="v2p-card" data-testid="v2p-sop-kpi-load">
              <div className="v2p-card-label">平均产线负荷率</div>
              <div className={`v2p-card-value ${metrics.avgLoad >= 0.85 ? 'warn' : 'ok'}`}>{fmtPct(metrics.avgLoad)}</div>
              <div className="v2p-card-sub">
                {metrics.bottleneck ? `瓶颈产线：${metrics.bottleneck.code} ${metrics.bottleneck.name} · ${fmtPct(metrics.bottleneck.util)}` : '暂无产线负荷'}
              </div>
            </div>
          </div>

          <section className="v2p-panel" data-testid="v2p-sop-chart">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">供需与产能平衡（按日）</h2>
                <div className="v2p-panel-sub">柱状：有效需求 vs 计划产出（左轴 {unit}）；折线：净可用产能工时（右轴 h）</div>
              </div>
              <span className="v2p-pill info">deterministic · v2 stages</span>
            </div>
            <div className="v2p-chart-box is-tall">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={chartData} margin={{ top: 8, right: 8, left: 2, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="date" tickFormatter={(v) => shortDate(String(v))} tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
                  <YAxis yAxisId="left" tickLine={false} axisLine={false} width={46} tick={{ fontSize: 11 }} />
                  <YAxis yAxisId="right" orientation="right" tickLine={false} axisLine={false} width={42} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Legend wrapperStyle={{ fontSize: 11.5 }} />
                  <Bar yAxisId="left" dataKey="有效需求" fill="#2563eb" radius={[4, 4, 0, 0]} maxBarSize={18} />
                  <Bar yAxisId="left" dataKey="计划产出" fill="#93c5fd" radius={[4, 4, 0, 0]} maxBarSize={18} />
                  <Line yAxisId="right" type="monotone" dataKey="净可用产能工时" stroke="#f59e0b" strokeWidth={2.4} dot={{ r: 3 }} />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          </section>

          <section className="v2p-panel" data-testid="v2p-sop-table-panel">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">SKU 产销平衡明细</h2>
                <div className="v2p-panel-sub">供需缺口 = 计划产出 − 毛需求；安全库存状态按 MPS 每日余额逐日校验</div>
              </div>
              <span className="v2p-pill info">共 {balanceRows.length} 个 SKU</span>
            </div>
            <div className="v2p-table-wrap">
              <table className="v2p-table" data-testid="v2p-sop-table">
                <thead>
                  <tr>
                    <th>SKU / 商品</th><th>单位</th><th className="num">毛需求</th><th className="num">净需求</th>
                    <th className="num">计划产出</th><th className="num">供需差</th><th className="num">最低期末库存</th>
                    <th className="num">安全库存</th><th>安全库存状态</th>
                  </tr>
                </thead>
                <tbody>
                  {balanceRows.map((r) => (
                    <tr key={r.code} data-testid={`v2p-sop-row-${r.code}`}>
                      <td><strong>{r.name}</strong><div className="v2p-panel-sub"><span className="v2p-code">{r.code}</span></div></td>
                      <td>{r.unit}</td>
                      <td className="num">{fmtNum(r.gross, 2)}</td>
                      <td className="num">{fmtNum(r.net, 2)}</td>
                      <td className="num">{fmtNum(r.planned, 2)}</td>
                      <td className="num">
                        <span className={`v2p-pill ${r.gap >= 0 ? 'ok' : 'risk'}`}>{r.gap >= 0 ? `+${fmtNum(r.gap, 2)}` : fmtNum(r.gap, 2)}</span>
                      </td>
                      <td className="num">{r.minEnding == null ? '—' : `${fmtNum(r.minEnding, 2)} ${r.unit}`}</td>
                      <td className="num">{fmtNum(r.safety, 2)} {r.unit}</td>
                      <td>
                        <span className={`v2p-pill ${r.belowDays === 0 ? 'ok' : r.belowDays >= 3 ? 'risk' : 'warn'}`}>
                          {r.belowDays === 0 ? '安全库存达标' : `低于安全库存 ${r.belowDays} 天`}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : null}
    </div>
  );
}
