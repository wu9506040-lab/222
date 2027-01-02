import { useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { fmtNum } from '../../utils/v2Api';
import { useV2Planning } from '../../hooks/useV2Planning';
import { UnifiedPageHeader, UnifiedPageState } from '../../components/v2/UnifiedPageHeader';
import { V2PlanModeControls } from '../../components/v2/V2PlanModeControls';
import { fgUnit, itemNameOf, shortDate, stage2Of, stage3Of } from '../../components/v2/pages/v2PageUtils';

export default function UnifiedMpsPage() {
  const navigate = useNavigate();
  const { scope, scopeLoading, scopeError, ctx, stages, loading, error, reload, reloadScope } = useV2Planning();
  const s2 = stage2Of(stages);
  const s3 = stage3Of(stages);
  const unit = fgUnit(ctx);

  const weeklyData = useMemo(() => (s3?.weekly_summary || []).map((w) => ({
    week: w.week_start,
    计划生产: Number(Number(w.planned_production_total || 0).toFixed(2)),
    毛需求: Number(Number(w.gross_requirement_total || 0).toFixed(2)),
    期末库存: Number(Object.values(w.ending_inventory_by_item || {}).reduce((acc, v) => acc + Number(v || 0), 0).toFixed(2)),
  })), [s3]);

  const rows = useMemo(() => {
    const out: Array<{
      code: string; name: string; unit: string; date: string; gross: number; net: number; planned: number;
      ending: number; safety: number; below: boolean;
    }> = [];
    Object.entries(s3?.by_item || {}).forEach(([code, m]) => {
      const netDates = s2?.by_item?.[code]?.by_date || {};
      Object.values(m.daily_balance || {}).sort((a, b) => a.date.localeCompare(b.date)).forEach((r) => {
        const n = netDates[r.date];
        out.push({
          code,
          name: itemNameOf(ctx, code),
          unit: m.base_uom || '单位',
          date: r.date,
          gross: Number(r.gross_requirement || 0),
          net: Number(n?.net_requirement ?? 0),
          planned: Number(r.planned_production || 0),
          ending: Number(r.projected_ending_inventory || 0),
          safety: Number(r.safety_stock || 0),
          below: Boolean(r.below_safety_stock),
        });
      });
    });
    return out.sort((a, b) => (a.code === b.code ? a.date.localeCompare(b.date) : a.code.localeCompare(b.code)));
  }, [ctx, s2, s3]);

  const hasData = Boolean(ctx && stages && (weeklyData.length > 0 || rows.length > 0));
  const scopeLabel = scope ? `${scope.tenantId} · ${scope.factoryCode}` : scopeLoading ? '范围加载中…' : '未选择账套/工厂';

  return (
    <div className="v2p-page" data-page-id="mps" data-testid="v2p-mps">
      <UnifiedPageHeader
        eyebrow="主生产计划 MPS · 净需求与周计划平衡"
        title="主生产计划"
        description="MTS/MTO 一键快切，按周对照计划生产、毛需求与期末库存；下方逐 SKU 逐日列出净需求、计划生产与安全库存状态。"
        scopeLabel={scopeLabel}
        actions={(
          <>
            <button type="button" className="v2-btn v2-btn-ghost" onClick={() => navigate('/sop')} data-testid="v2p-mps-open-sop">查看产销平衡</button>
            <button type="button" className="v2-btn v2-btn-primary" onClick={() => navigate('/aps')} data-testid="v2p-mps-open-aps">进入高级排程</button>
          </>
        )}
      />

      <div className="v2p-action-bar" data-testid="v2p-mps-action-bar">
        <V2PlanModeControls ctx={ctx} scope={scope} reload={reload} testPrefix="v2-plan" />
        <span className="v2p-footnote">切换后由控制面重新计算 MPS 与下游 APS，再回到标准化快照。</span>
      </div>

      <UnifiedPageState
        scopeLoading={scopeLoading}
        scopeError={scopeError}
        loading={loading}
        error={error}
        hasData={hasData}
        emptyText="当前账套暂无 MPS 主计划与净需求数据。"
        onRetry={reload}
        onRetryScope={reloadScope}
      />

      {hasData ? (
        <>
          <section className="v2p-panel" data-testid="v2p-mps-chart">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">MPS 每周计划生产 vs 毛需求 vs 期末库存</h2>
                <div className="v2p-panel-sub">全部 SKU 按周汇总 · 来自 stage3_mps.weekly_summary（单位：{unit}）</div>
              </div>
              <span className="v2p-pill info">{weeklyData.length} 周计划</span>
            </div>
            {weeklyData.length ? (
              <div className="v2p-chart-box is-short">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={weeklyData} margin={{ top: 8, right: 12, left: 2, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="week" tickFormatter={(v) => shortDate(String(v))} tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
                    <YAxis tickLine={false} axisLine={false} width={48} tick={{ fontSize: 11 }} />
                    <Tooltip />
                    <Legend wrapperStyle={{ fontSize: 11.5 }} />
                    <Bar dataKey="计划生产" fill="#0ea5e9" radius={[4, 4, 0, 0]} maxBarSize={44} />
                    <Bar dataKey="毛需求" fill="#f59e0b" radius={[4, 4, 0, 0]} maxBarSize={44} />
                    <Bar dataKey="期末库存" fill="#10b981" radius={[4, 4, 0, 0]} maxBarSize={44} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : <div className="v2p-empty-chart">暂无 MPS 周计划数据。</div>}
          </section>

          <section className="v2p-panel" data-testid="v2p-mps-table-panel">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">MPS 主生产计划与净需求明细（按 SKU × 日）</h2>
                <div className="v2p-panel-sub">左表数据来自 stage2_net_requirements + stage3_mps.daily_balance；单位严格读取真实 base_uom</div>
              </div>
              <span className="v2p-pill info">共 {rows.length} 条日计划</span>
            </div>
            <div className="v2p-table-wrap">
              <table className="v2p-table" data-testid="v2p-mps-table">
                <thead>
                  <tr>
                    <th>SKU / 商品</th><th>日期</th><th className="num">毛需求</th><th className="num">净需求</th>
                    <th className="num">计划生产</th><th className="num">预计期末库存</th><th className="num">安全库存</th><th>单位</th><th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={`${r.code}-${r.date}`} data-testid={`v2p-mps-row-${r.code}-${r.date}`}>
                      <td><strong>{r.name}</strong><div className="v2p-panel-sub"><span className="v2p-code">{r.code}</span></div></td>
                      <td>{r.date}</td>
                      <td className="num">{fmtNum(r.gross, 2)}</td>
                      <td className="num">{fmtNum(r.net, 2)}</td>
                      <td className="num">{fmtNum(r.planned, 2)}</td>
                      <td className="num">{fmtNum(r.ending, 2)}</td>
                      <td className="num">{fmtNum(r.safety, 2)}</td>
                      <td>{r.unit}</td>
                      <td><span className={`v2p-pill ${r.below ? 'warn' : 'ok'}`}>{r.below ? '低于安全库存' : '正常'}</span></td>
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
