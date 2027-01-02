import { useState } from 'react';
import { fmtInt, fmtNum, fmtPct, type V2PlanningStagesData } from '../../utils/v2Api';
import { stage1Of, stage2Of, stage3Of, stage4Of } from './pages/v2PageUtils';

type StageKey = 'demand' | 'net' | 'mps' | 'aps';
const TABS: Array<{ key: StageKey; label: string; hint: string }> = [
  { key: 'demand', label: '① 需求来源', hint: '预测与订单冲减后的有效毛需求' },
  { key: 'net', label: '② 净需求', hint: '扣减可用库存与安全库存后的净需求' },
  { key: 'mps', label: '③ MPS 主计划', hint: '按日平衡的计划生产与期末库存' },
  { key: 'aps', label: '④ APS 排程', hint: '产线每日负荷、加班与换型明细' },
];

function StageTable({ stages, tab }: { stages: V2PlanningStagesData; tab: StageKey }) {
  const s1 = stage1Of(stages);
  const s2 = stage2Of(stages);
  const s3 = stage3Of(stages);
  const s4 = stage4Of(stages);
  if (tab === 'demand') {
    const items = Object.values(s1?.by_item || {});
    if (!items.length) return <div className="v2p-empty">暂无需求来源明细。</div>;
    return (
      <div className="v2p-table-wrap">
        <table className="v2p-table">
          <thead><tr><th>SKU</th><th>模式</th><th className="num">预测权重</th><th className="num">预测总量</th><th className="num">订单未交量</th><th className="num">有效毛需求</th></tr></thead>
          <tbody>
            {items.map((it) => (
              <tr key={it.item_code}>
                <td><span className="v2p-code">{it.item_code}</span></td><td>{it.plan_mode}</td><td className="num">{fmtNum(it.forecast_weight, 2)}</td>
                <td className="num">{fmtNum(it.forecast_total, 2)} {it.base_uom}</td><td className="num">{fmtNum(it.sales_order_open_total, 2)} {it.base_uom}</td>
                <td className="num">{fmtNum(it.effective_gross_total, 2)} {it.base_uom}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (tab === 'net') {
    const rows = Object.values(s2?.by_item || {}).flatMap((it) => Object.values(it.by_date || {}).map((r) => ({ item: it.item_code, r })));
    if (!rows.length) return <div className="v2p-empty">暂无净需求明细。</div>;
    return (
      <div className="v2p-table-wrap">
        <table className="v2p-table">
          <thead><tr><th>SKU</th><th>日期</th><th className="num">期初可用</th><th className="num">安全库存</th><th className="num">毛需求</th><th className="num">净需求</th><th className="num">计划生产</th><th className="num">期末库存</th></tr></thead>
          <tbody>
            {rows.slice(0, 36).map(({ item, r }) => (
              <tr key={`${item}-${r.date}`}>
                <td><span className="v2p-code">{item}</span></td><td>{r.date}</td><td className="num">{fmtNum(r.opening_available, 2)}</td><td className="num">{fmtNum(r.safety_stock, 2)}</td>
                <td className="num">{fmtNum(r.gross_requirement, 2)}</td><td className="num">{fmtNum(r.net_requirement, 2)}</td><td className="num">{fmtNum(r.planned_production, 2)}</td>
                <td className="num">{fmtNum(r.projected_ending_inventory, 2)} {r.base_uom}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (tab === 'mps') {
    const rows = Object.values(s3?.by_item || {}).flatMap((it) => Object.values(it.daily_balance || {}).map((r) => ({ item: it.item_code, uom: it.base_uom, r })));
    if (!rows.length) return <div className="v2p-empty">暂无 MPS 主计划明细。</div>;
    return (
      <div className="v2p-table-wrap">
        <table className="v2p-table">
          <thead><tr><th>SKU</th><th>日期</th><th className="num">毛需求</th><th className="num">计划生产</th><th className="num">预计期末库存</th><th className="num">安全库存</th><th>状态</th></tr></thead>
          <tbody>
            {rows.slice(0, 36).map(({ item, uom, r }) => (
              <tr key={`${item}-${r.date}`}>
                <td><span className="v2p-code">{item}</span></td><td>{r.date}</td><td className="num">{fmtNum(r.gross_requirement, 2)}</td><td className="num">{fmtNum(r.planned_production, 2)}</td>
                <td className="num">{fmtNum(r.projected_ending_inventory, 2)} {uom}</td><td className="num">{fmtNum(r.safety_stock, 2)}</td>
                <td><span className={`v2p-pill ${r.below_safety_stock ? 'warn' : 'ok'}`}>{r.below_safety_stock ? '低于安全库存' : '正常'}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  const rows = Object.values(s4?.by_line || {}).flatMap((line) => Object.values(line.by_date || {}).map((d) => ({ line: line.line_code, d })));
  if (!rows.length) return <div className="v2p-empty">暂无 APS 排程明细。</div>;
  return (
    <div className="v2p-table-wrap">
      <table className="v2p-table">
        <thead><tr><th>产线</th><th>日期</th><th className="num">产出</th><th className="num">负荷(h)</th><th className="num">净可用(h)</th><th className="num">加班(h)</th><th className="num">产能利用率</th><th className="num">换型(分)</th></tr></thead>
        <tbody>
          {rows.slice(0, 42).map(({ line, d }) => (
            <tr key={`${line}-${d.calendar_date}`}>
              <td><span className="v2p-code">{line}</span></td><td>{d.calendar_date}</td><td className="num">{fmtNum(d.output_qty, 2)}</td><td className="num">{fmtNum(d.load_hours, 2)}</td>
              <td className="num">{fmtNum(d.net_available_hours, 2)}</td><td className="num">{fmtNum(d.overtime_hours, 2)}</td><td className="num">{fmtPct(d.capacity_utilization_rate)}</td>
              <td className="num">{fmtInt(d.changeover_minutes)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 折叠式四阶段明细（需求 → 净需求 → MPS → APS），全部读取 /v2/planning/stages。 */
export function V2FourStageDrawer({ stages, loading, error }: { stages: V2PlanningStagesData | null; loading: boolean; error: string }) {
  const [tab, setTab] = useState<StageKey>('demand');
  return (
    <div className="v2p-stage-drawer" data-testid="v2-plan-stage-drawer">
      <div className="v2p-stage-tabs" role="tablist" aria-label="四阶段明细">
        {TABS.map((t) => (
          <button key={t.key} type="button" role="tab" aria-selected={tab === t.key} className={`v2p-stage-tab${tab === t.key ? ' active' : ''}`} onClick={() => setTab(t.key)} data-testid={`v2-plan-stage-tab-${t.key}`}>
            <strong>{t.label}</strong><span>{t.hint}</span>
          </button>
        ))}
      </div>
      {loading ? <div className="v2p-loading">正在加载四阶段明细…</div> : null}
      {error ? <div className="v2p-alert">四阶段明细加载失败：{error}</div> : null}
      {!loading && !error && stages ? <StageTable stages={stages} tab={tab} /> : null}
      {!loading && !error && !stages ? <div className="v2p-empty">暂无四阶段明细。</div> : null}
    </div>
  );
}
