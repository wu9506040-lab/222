import { useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Bar,
  BarChart,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { fmtInt, fmtNum, fmtPct } from '../../utils/v2Api';
import { useV2Planning } from '../../hooks/useV2Planning';
import { UnifiedPageHeader, UnifiedPageState } from '../../components/v2/UnifiedPageHeader';
import { V2DictTip } from '../../components/v2/V2DictTip';
import { fgUnit, shortDate, stage2Of, stage4Of } from '../../components/v2/pages/v2PageUtils';

const LINE_COLORS = ['#2563eb', '#0ea5e9', '#f59e0b', '#10b981', '#8b5cf6'];

export default function UnifiedCockpitPage() {
  const navigate = useNavigate();
  const { scope, scopeLoading, scopeError, ctx, stages, dictionary, loading, error, reload, reloadScope } = useV2Planning();
  const k = ctx?.baseline_kpi || null;
  const unit = fgUnit(ctx);

  const trendData = useMemo(() => {
    const s2 = stage2Of(stages);
    const map = new Map<string, { date: string; 有效毛需求: number; 计划产出: number; 期末库存: number }>();
    Object.values(s2?.by_item || {}).forEach((item) => {
      Object.values(item.by_date || {}).forEach((r) => {
        const cur = map.get(r.date) || { date: r.date, 有效毛需求: 0, 计划产出: 0, 期末库存: 0 };
        cur.有效毛需求 = Number((cur.有效毛需求 + Number(r.gross_requirement || 0)).toFixed(2));
        cur.计划产出 = Number((cur.计划产出 + Number(r.planned_production || 0)).toFixed(2));
        cur.期末库存 = Number((cur.期末库存 + Number(r.projected_ending_inventory || 0)).toFixed(2));
        map.set(r.date, cur);
      });
    });
    return Array.from(map.values()).sort((a, b) => a.date.localeCompare(b.date));
  }, [stages]);

  const lineSummary = useMemo(() => {
    const s4 = stage4Of(stages);
    const byDate = new Map<string, { date: string; [key: string]: string | number }>();
    const lines = Object.values(s4?.by_line || {}).map((line) => {
      let totalLoad = 0;
      let totalNet = 0;
      let maxDayUtil = 0;
      let peakDate = '';
      Object.values(line.by_date || {}).forEach((d) => {
        const load = Number(d.load_hours || 0);
        const net = Number(d.net_available_hours || 0);
        totalLoad += load;
        totalNet += net;
        const util = Number(d.capacity_utilization_rate ?? (net > 0 ? load / net : 0));
        if (util > maxDayUtil) { maxDayUtil = util; peakDate = d.calendar_date; }
        const cur = byDate.get(d.calendar_date) || { date: d.calendar_date };
        cur[line.line_code] = Number((util * 100).toFixed(1));
        byDate.set(d.calendar_date, cur);
      });
      return {
        line_code: line.line_code,
        line_name: line.line_name,
        totalLoad: Number(totalLoad.toFixed(2)),
        totalNet: Number(totalNet.toFixed(2)),
        util: totalNet > 0 ? totalLoad / totalNet : 0,
        peakDate,
        maxDayUtil,
      };
    });
    const bottleneck = lines.slice().sort((a, b) => b.util - a.util)[0] || null;
    return {
      lines,
      bottleneck,
      chartData: Array.from(byDate.values()).sort((a, b) => String(a.date).localeCompare(String(b.date))),
    };
  }, [stages]);

  const hasData = Boolean(ctx && k && stages && (trendData.length > 0 || lineSummary.lines.length > 0));
  const scopeLabel = scope ? `${scope.tenantId} · ${scope.factoryCode}` : scopeLoading ? '范围加载中…' : '未选择账套/工厂';

  return (
    <div className="v2p-page" data-page-id="cockpit" data-testid="v2p-cockpit">
      <UnifiedPageHeader
        eyebrow="经营总览 · 一套数智仓事实驱动全站"
        title="经营总览"
        description="核心指标、产销平衡趋势与产线负荷全部直连标准计划上下文与四阶段结果，不再混用旧库空数据。"
        scopeLabel={scopeLabel}
        actions={(
          <>
            <button type="button" className="v2-btn v2-btn-ghost" onClick={() => navigate('/aps')} data-testid="v2p-cockpit-open-aps">进入高级排程</button>
            <button type="button" className="v2-btn v2-btn-primary" onClick={() => navigate('/decisions')} data-testid="v2p-cockpit-open-decisions">进入异常处理</button>
          </>
        )}
      />
      <UnifiedPageState
        scopeLoading={scopeLoading}
        scopeError={scopeError}
        loading={loading}
        error={error}
        hasData={hasData}
        emptyText="当前账套暂无可用的标准计划基线数据，未生成任何推算指标。"
        onRetry={reload}
        onRetryScope={reloadScope}
      />

      {hasData && k ? (
        <>
          <div className="v2p-cards" data-testid="v2p-kpi-grid">
            <div className="v2p-card is-accent" data-testid="v2p-kpi-otif">
              <div className="v2p-card-label"><V2DictTip termCode="otif_rate" dictionary={dictionary} label="订单满足率 OTIF" /></div>
              <div className="v2p-card-value">{fmtPct(k.otif_rate)}</div>
              <div className="v2p-card-sub">按交期与数量加权的订单满足率 · 基线口径</div>
            </div>
            <div className="v2p-card" data-testid="v2p-kpi-dos">
              <div className="v2p-card-label"><V2DictTip termCode="inventory_dos_days" dictionary={dictionary} label="库存周转天数 DOS" /></div>
              <div className="v2p-card-value">{fmtNum(k.inventory_dos_total ?? k.inventory_dos_days_total, 2)} 天</div>
              <div className="v2p-card-sub">基线库存健康度 · 越低周转越快</div>
            </div>
            <div className="v2p-card" data-testid="v2p-kpi-changeover">
              <div className="v2p-card-label"><V2DictTip termCode="changeover_standard" dictionary={dictionary} label="换型次数 / 工时" /></div>
              <div className="v2p-card-value sm">{fmtInt(k.changeover_count)} 次 / {fmtInt(k.changeover_minutes)} 分</div>
              <div className="v2p-card-sub">基线工单切换频次与标准换型耗时</div>
            </div>
            <div className="v2p-card" data-testid="v2p-kpi-ending">
              <div className="v2p-card-label"><V2DictTip termCode="usable_available_qty" dictionary={dictionary} label="期末可用库存" /></div>
              <div className="v2p-card-value">{fmtInt(k.ending_fg_inventory)} {unit}</div>
              <div className="v2p-card-sub">已扣除冻结 / 不合格与过期批次影响</div>
            </div>
          </div>

          <div className="v2p-grid-cockpit">
            <section className="v2p-panel" data-testid="v2p-cockpit-trend-chart">
              <div className="v2p-panel-head">
                <div>
                  <h2 className="v2p-panel-title">产销平衡趋势（日度）</h2>
                  <div className="v2p-panel-sub">有效毛需求 vs 计划产出 vs 期末库存水位 · 来自 stage2 净需求与 MPS 平衡</div>
                </div>
                <span className="v2p-pill info">单位：{unit}</span>
              </div>
              {trendData.length ? (
                <div className="v2p-chart-box is-tall">
                  <ResponsiveContainer width="100%" height="100%">
                    <ComposedChart data={trendData} margin={{ top: 8, right: 12, left: 2, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" vertical={false} />
                      <XAxis dataKey="date" tickFormatter={(v) => shortDate(String(v))} tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
                      <YAxis tickLine={false} axisLine={false} width={48} tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Legend wrapperStyle={{ fontSize: 11.5 }} />
                      <Bar dataKey="有效毛需求" fill="#2563eb" radius={[4, 4, 0, 0]} maxBarSize={20} />
                      <Bar dataKey="计划产出" fill="#93c5fd" radius={[4, 4, 0, 0]} maxBarSize={20} />
                      <Line type="monotone" dataKey="期末库存" stroke="#10b981" strokeWidth={2.4} dot={{ r: 3 }} />
                    </ComposedChart>
                  </ResponsiveContainer>
                </div>
              ) : <div className="v2p-empty-chart">暂无产销平衡趋势数据。</div>}
            </section>

            <section className="v2p-panel" data-testid="v2p-cockpit-load-chart">
              <div className="v2p-panel-head">
                <div>
                  <h2 className="v2p-panel-title">各产线负荷与瓶颈（每日）</h2>
                  <div className="v2p-panel-sub">
                    {lineSummary.bottleneck
                      ? `瓶颈产线：${lineSummary.bottleneck.line_code} ${lineSummary.bottleneck.line_name} · 平均负荷 ${fmtPct(lineSummary.bottleneck.util)}`
                      : '各产线每日负荷率与净可用工时'}
                  </div>
                </div>
                <span className="v2p-pill warn">瓶颈 {lineSummary.bottleneck?.line_code || '—'}</span>
              </div>
              {lineSummary.chartData.length ? (
                <div className="v2p-chart-box is-tall">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={lineSummary.chartData} margin={{ top: 8, right: 12, left: 2, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" vertical={false} />
                      <XAxis dataKey="date" tickFormatter={(v) => shortDate(String(v))} tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
                      <YAxis unit="%" tickLine={false} axisLine={false} width={48} tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Legend wrapperStyle={{ fontSize: 11.5 }} />
                      {lineSummary.lines.map((line, idx) => (
                        <Bar key={line.line_code} dataKey={line.line_code} name={`${line.line_code} ${line.line_name}`} fill={LINE_COLORS[idx % LINE_COLORS.length]} radius={[3, 3, 0, 0]} maxBarSize={12} />
                      ))}
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              ) : <div className="v2p-empty-chart">暂无产线负荷数据。</div>}
              <div className="v2p-dot-legend" style={{ marginTop: 8 }}>
                {lineSummary.lines.map((line, idx) => (
                  <span key={line.line_code} data-testid={`v2p-cockpit-line-${line.line_code}`}>
                    <i className="v2p-dot" style={{ background: LINE_COLORS[idx % LINE_COLORS.length] }} />
                    {line.line_code}：负荷 {fmtNum(line.totalLoad, 1)}h / 净可用 {fmtNum(line.totalNet, 1)}h · {fmtPct(line.util)}
                  </span>
                ))}
              </div>
            </section>
          </div>
        </>
      ) : null}
    </div>
  );
}
