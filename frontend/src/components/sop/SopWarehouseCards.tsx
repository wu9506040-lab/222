import React from 'react';
import { fmtNum } from '../../api/client';
import { RichHoverCard } from '../RichHoverCard';
import { SlideDrawer } from '../SlideDrawer';
import { TermTip } from '../TermTip';
import TraceNumber from '../TraceNumber';
import type {
  ChannelShelfLifeAlert,
  ExpiryBoardData,
  InventoryHealthResponse,
  MaterialsV3Response,
  MetricUnit,
  SeverityFilter,
  SopPolicyUi,
  ViewTab,
  WarehouseInfo,
} from './sopTypes';

interface SopWarehouseCardsProps {
  kpis?: InventoryHealthResponse['kpis'];
  matKpis?: MaterialsV3Response['kpis'];
  warehouses: WarehouseInfo[];
  healthTotal: number;
  unit: MetricUnit;
  uom: string;
  view: ViewTab;
  whFilter: string;
  setWhFilter: (wh: string) => void;
  setSevFilter: (sev: SeverityFilter) => void;
  setView: (v: ViewTab) => void;
  setProductSubView: (v: 'alerts' | 'expiry' | 'ledger') => void;
  shelfLifeEnabled: boolean;
  policyUi?: SopPolicyUi;
  channelAlerts: ChannelShelfLifeAlert[];
  expiryBoard: ExpiryBoardData | null;
}

export const SopWarehouseCards = React.memo(function SopWarehouseCards({
  kpis,
  matKpis,
  warehouses,
  healthTotal,
  unit,
  uom,
  view,
  whFilter,
  setWhFilter,
  setSevFilter,
  setView,
  setProductSubView,
  shelfLifeEnabled,
  policyUi,
  channelAlerts,
  expiryBoard,
}: SopWarehouseCardsProps) {
  return (
    <div className="v3-sop-kpis">
      {/* KPI 1：总库存与 DOS */}
      <RichHoverCard
        title="全网总库存与周转天数 (DOS)"
        badge={`DOS ${fmtNum(kpis?.dos_days ?? 0, 1)} 天`}
        badgeTone={(kpis?.dos_days ?? 0) <= (kpis?.dos_target_days ?? 35) ? 'ok' : 'warn'}
        formula={`全网总库存 = ${warehouses.length || 6} 仓在库现货 + 在途调拨；DOS = 全网在库现货 ÷ 全网日均需求`}
        rows={[
          { label: `${warehouses.length || 6} 仓在库现货`, value: `${fmtNum(kpis?.on_hand_qty ?? 0, 0)} ${uom}（¥${fmtNum(kpis?.on_hand_value_wan ?? 0, 1)}万）`, bold: true },
          { label: '在途调拨库存', value: `${fmtNum(kpis?.in_transit_qty ?? 0, 0)} ${uom}（¥${fmtNum(kpis?.in_transit_value_wan ?? 0, 1)}万）` },
          { label: '目标周转红线', value: `≤ ${kpis?.dos_target_days ?? 35} 天` },
        ]}
        bullets={['口径与经营总览、销售预测净需求及系统设置账实对账 100% 同源。']}
      >
        <div className="card v3-kpi-card">
          <div className="v3-kpi-head">
            <span>全网总库存与周转 (<TermTip term="DOS" label="DOS" />)</span>
            <span className={`pill ${(kpis?.dos_days ?? 0) <= (kpis?.dos_target_days ?? 35) ? 'pill-ok' : 'pill-warn'}`}>
              DOS {fmtNum(kpis?.dos_days ?? 0, 1)} 天
            </span>
          </div>
          <div className="v3-kpi-val tnum">
            {unit === 'qty'
              ? `${fmtNum(kpis?.total_stock_qty ?? 0, 0)} ${uom}`
              : `¥${fmtNum(kpis?.total_stock_value_wan ?? 0, 1)} 万`}
          </div>
          <div className="v3-kpi-sub tnum">
            <span>
              现货 {unit === 'qty' ? `${fmtNum(kpis?.on_hand_qty ?? 0, 0)} ${uom}` : `¥${fmtNum(kpis?.on_hand_value_wan ?? 0, 1)}万`}
            </span>
            <span>
              在途 {unit === 'qty' ? `${fmtNum(kpis?.in_transit_qty ?? 0, 0)} ${uom}` : `¥${fmtNum(kpis?.in_transit_value_wan ?? 0, 1)}万`}
            </span>
          </div>
          <div className="v3-kpi-foot">目标周转 ≤ {kpis?.dos_target_days ?? 35} 天 · 全网仓库口径</div>
        </div>
      </RichHoverCard>

      {/* KPI 2：5 色健康度进度条（支持点击筛选对应异常类别） */}
      <RichHoverCard
        title={`全网库存 5 色健康度判定标准（共 ${healthTotal} 个 SKU×仓组合）`}
        badge="点击色段联动筛选"
        badgeTone="brand"
        formula="逐仓×逐SKU 实时判定：临期(<1/3保质期) > 缺货(<安全线或DOS<7天) > 偏低(DOS<14天) > 积压(DOS>42天) > 健康"
        rows={(kpis?.health_buckets ?? []).map((b) => ({
          label: b.label,
          value: `${b.pct}% · ${b.count} / ${healthTotal} 个 SKU×仓`,
          sub: b.hint,
        }))}
        footer="点击下方色条或图例项可直接筛出对应异常待办"
      >
        <div className="card v3-kpi-card">
          <div className="v3-kpi-head">
            <span>全网库存健康度（5 色分布）</span>
            <span className="v3-kpi-hint">点击色段可筛选</span>
          </div>
          <div className="v3-health-bar" role="img" aria-label="全网库存5色健康度分布">
            {(kpis?.health_buckets ?? []).map((b) => {
              const mapSev: SeverityFilter = b.key === 'shortage' ? 'shortage' : b.key === 'expiry' ? 'expiry' : b.key === 'overstock' ? 'overstock' : 'all';
              return (
                <div
                  key={b.key}
                  className="v3-health-seg"
                  style={{ width: `${Math.max(b.pct, b.count > 0 ? 4 : 0)}%`, background: b.color, cursor: 'pointer' }}
                  onClick={() => {
                    setView('product');
                    setProductSubView('alerts');
                    setSevFilter(mapSev);
                  }}
                  title={`${b.label}：${b.count} / ${healthTotal} 个 SKU×仓（${b.pct}% · ${b.hint}）`}
                >
                  {b.pct >= 14 ? `${Math.round(b.pct)}%` : ''}
                </div>
              );
            })}
          </div>
          <div className="v3-health-legend">
            {(kpis?.health_buckets ?? []).map((b) => {
              const mapSev: SeverityFilter = b.key === 'shortage' ? 'shortage' : b.key === 'expiry' ? 'expiry' : b.key === 'overstock' ? 'overstock' : 'all';
              return (
                <div
                  key={b.key}
                  className="v3-health-leg-item"
                  style={{ cursor: 'pointer' }}
                  onClick={() => {
                    setView('product');
                    setProductSubView('alerts');
                    setSevFilter(mapSev);
                  }}
                >
                  <span className="v3-dot-lbl">
                    <i style={{ background: b.color }} />
                    {b.label}
                  </span>
                  <strong className="tnum">{b.pct}%</strong>
                  <small>{b.count} 项×仓</small>
                </div>
              );
            })}
          </div>
        </div>
      </RichHoverCard>

      {/* KPI 3：食品临期 (<1/3 保质期) 与库龄分布 */}
      <RichHoverCard
        title={shelfLifeEnabled ? '食品临期 (<1/3保质期) 与分渠道效期' : '通用库存库龄结构与呆滞监控'}
        badge={shelfLifeEnabled ? `${kpis?.expiry_risk.near_expiry_count ?? 0} 批预警` : '库龄呆滞视图'}
        badgeTone="warn"
        formula={
          shelfLifeEnabled
            ? `高端商超 ≥ ${policyUi?.channel_shelf_life_ka_pct ?? 67}% · 电商 ≥ ${policyUi?.channel_shelf_life_ecom_pct ?? 50}% · 特通清仓红线 < ${policyUi?.channel_shelf_life_clearance_pct ?? 33}%`
            : '已在系统设置「计划与排程规则」关闭保质期管控：按库龄天数监控周转（>42天偏慢积压预警）'
        }
        rows={(kpis?.expiry_risk.aging_buckets ?? []).map((a) => ({
          label: a.label,
          value: `${a.pct}%`,
          bold: a.key === 'expiry',
          tone: a.key === 'expiry' ? 'risk' : a.key === 'slow' ? 'warn' : 'ok',
        }))}
        bullets={[
          shelfLifeEnabled
            ? `当前临期库存 ${fmtNum(kpis?.expiry_risk.near_expiry_qty ?? 0, 0)} ${uom}，占压资金 ¥${fmtNum(kpis?.expiry_risk.near_expiry_value_wan ?? 0, 1)} 万；分渠道分级命中 ${channelAlerts.length} 批`
            : '当前采用离散制造/无保质期策略，如需开启效期管控可前往「配置与排障 → 计划与排程规则 → 库存安全水位与效期红线」开启。',
        ]}
      >
        <div className="card v3-kpi-card" data-sop-shelf-card="1" style={{ cursor: 'pointer' }} onClick={() => { if (shelfLifeEnabled) { setView('product'); setProductSubView('expiry'); } else { setSevFilter('overstock'); } }}>
          <div className="v3-kpi-head">
            <span>{shelfLifeEnabled ? '物理临期 (<1/3报废红线)' : '库存库龄与呆滞资金（无保质期模式）'}</span>
            <span className="pill pill-warn">
              {shelfLifeEnabled ? `${kpis?.expiry_risk.near_expiry_count ?? 0} 批次预警` : '已关效期 · 库龄模式'}
            </span>
          </div>
          <div className="v3-kpi-val tnum">
            {unit === 'qty'
              ? `${fmtNum(kpis?.expiry_risk.near_expiry_qty ?? 0, 0)} ${uom}`
              : `¥${fmtNum(kpis?.expiry_risk.near_expiry_value_wan ?? 0, 1)} 万`}
          </div>
          <div className="v3-health-bar v3-aging-bar">
            {(kpis?.expiry_risk.aging_buckets ?? []).map((a) => (
              <div
                key={a.key}
                className="v3-health-seg"
                style={{ width: `${Math.max(a.pct, a.pct > 0 ? 4 : 0)}%`, background: a.color }}
                title={`${a.label}：${a.pct}%`}
              />
            ))}
          </div>
          <div className="v3-aging-legend">
            {(kpis?.expiry_risk.aging_buckets ?? []).map((a) => (
              <span key={a.key} className="v3-aging-leg-item">
                <i style={{ background: a.color }} />
                {a.label.replace(/（.*?）/g, '')} <strong>{a.pct}%</strong>
              </span>
            ))}
          </div>
          <div className="v3-kpi-foot" data-sop-expiry-bridge="1">
            {shelfLifeEnabled
              ? `物理 <1/3 报废线 · 另按 KA 2/3 拒收线拦截 ${fmtNum(expiryBoard?.summary?.at_risk_expiry_qty ?? 0, 0)} ${uom}（点此看渠道止损）`
              : '当前企业策略关闭效期管控 · 按库龄与周转天数监控呆滞风险'}
          </div>
        </div>
      </RichHoverCard>

      {/* KPI 4：库容饱和度 / 原料齐套率 */}
      <div className="card v3-kpi-card">
        {view === 'product' ? (
          <>
            <div className="v3-kpi-head">
              <span>各仓库容饱和度</span>
              <span className={`pill ${(kpis?.capacity_summary.congested_count ?? 0) > 0 ? 'pill-warn' : 'pill-ok'}`}>
                均值 {fmtNum(kpis?.capacity_summary.avg_saturation_pct ?? 0, 1)}%
              </span>
            </div>
            <div className="v3-wh-sat-list">
              {warehouses.map((w) => {
                const tone = w.saturation_pct >= 80 ? '#ef4444' : w.saturation_pct >= 55 ? '#10b981' : '#3b82f6';
                return (
                  <RichHoverCard
                    key={w.warehouse_code}
                    title={`${w.warehouse_name}（${w.role}）`}
                    badge={`饱和度 ${w.saturation_pct}% · ${w.status}`}
                    badgeTone={w.saturation_pct >= 80 ? 'risk' : 'ok'}
                    formula={`饱和度 = 已占库容(${fmtNum(w.used_cases, 0)} ${uom}) ÷ 设计库容(${fmtNum(w.capacity_cases, 0)} ${uom}) = ${w.saturation_pct}%`}
                    rows={[
                      { label: '已占库容', value: `${fmtNum(w.used_cases, 0)} ${uom}`, bold: true },
                      { label: '剩余可用库位', value: `${fmtNum(w.free_cases ?? Math.max(0, w.capacity_cases - w.used_cases), 0)} ${uom}`, tone: (w.free_cases ?? 0) < 2000 ? 'risk' : 'ok' },
                      ...(w.top_skus ?? []).slice(0, 3).map((ts) => ({
                        label: `占仓 Top · ${ts.sku_name}`,
                        value: `${fmtNum(ts.on_hand, 0)} ${uom} (${ts.share_pct !== undefined && ts.share_pct !== null ? ts.share_pct : '—'}%)`,
                      })),
                    ]}
                    footer="点击该仓行可按仓库筛选异常与全网库存明细"
                  >
                    <div
                      className="v3-wh-sat-row"
                      style={{ cursor: 'pointer' }}
                      onClick={() => {
                        setWhFilter(whFilter === w.warehouse_code ? 'all' : w.warehouse_code);
                        setView('product');
                        setProductSubView('alerts');
                      }}
                    >
                      <span className="v3-wh-sat-name">{w.warehouse_name}</span>
                      <div className="v3-wh-sat-track">
                        <div className="v3-wh-sat-fill" style={{ width: `${Math.min(100, w.saturation_pct)}%`, background: tone }} />
                      </div>
                      <strong className="tnum">{w.saturation_pct}%</strong>
                    </div>
                  </RichHoverCard>
                );
              })}
            </div>
          </>
        ) : (
          <RichHoverCard
            title="未来 14 天原料齐套率白盒口径"
            badge={`拦截 ${matKpis?.blocked_wo_count ?? 0} 单`}
            badgeTone={(matKpis?.blocked_wo_count ?? 0) > 0 ? 'risk' : 'ok'}
            formula="原料齐套率 = (总工单数 − 缺料拦截工单数) ÷ 总工单数 × 100%"
            rows={[
              { label: '当前齐套率', value: `${fmtNum(matKpis?.kitting_rate_pct ?? 0, 1)}%（基线 ${fmtNum(matKpis?.base_kitting_rate_pct ?? 0, 1)}%）`, bold: true },
              { label: '已启用替代料', value: `${matKpis?.active_alternate_count ?? 0} 项 · 释放 ${matKpis?.released_wo_count ?? 0} 单` },
              { label: '参与校验工单', value: `${matKpis?.total_work_orders ?? 0} 笔（未来 14 天）` },
              ...(matKpis?.kitting_reconciliation?.one_line_summary
                ? [{ label: '跨页统一对账', value: matKpis.kitting_reconciliation.one_line_summary, tone: 'warn' as const }]
                : []),
            ]}
          >
            <div>
              <div className="v3-kpi-head">
                <span>未来 14 天原料齐套率</span>
                <span className={`pill ${(matKpis?.blocked_wo_count ?? 0) > 0 ? 'pill-risk' : 'pill-ok'}`}>
                  拦截 {matKpis?.blocked_wo_count ?? 0} 单
                </span>
              </div>
              <div className="v3-kpi-val tnum">
                <TraceNumber traceRef="kitting_rate:all:main" title="点击查看 14 天原料齐套率白盒公式与受阻明细">
                  {fmtNum(matKpis?.kitting_rate_pct ?? 0, 1)}%
                </TraceNumber>
                {(matKpis?.kitting_delta_pct ?? 0) > 0 && (
                  <small className="v3-delta-up">+{matKpis?.kitting_delta_pct}% 替代料增益</small>
                )}
              </div>
              <div className="v3-kpi-sub tnum">
                <span>已启用替代料 {matKpis?.active_alternate_count ?? 0} 项</span>
                <span>释放工单 {matKpis?.released_wo_count ?? 0} 笔</span>
              </div>
              <div className="v3-kpi-foot">共 {matKpis?.total_work_orders ?? 0} 笔 14 天排产工单参与 BOM 齐套校验</div>
            </div>
          </RichHoverCard>
        )}
      </div>
    </div>
  );
});

interface SopChannelTierDrawerProps {
  open: boolean;
  onClose: () => void;
  channelAlerts: ChannelShelfLifeAlert[];
  policyUi?: SopPolicyUi;
  uom: string;
  onNavigateConfig: () => void;
}

export const SopChannelTierDrawer = React.memo(function SopChannelTierDrawer({
  open,
  onClose,
  channelAlerts,
  policyUi,
  uom,
  onNavigateConfig,
}: SopChannelTierDrawerProps) {
  return (
    <SlideDrawer
      open={open}
      onClose={onClose}
      title={`分渠道保质期允收分级预警（${channelAlerts.length} 批）`}
      subtitle={`高端商超 ≥${policyUi?.channel_shelf_life_ka_pct ?? 67}% · 电商 ≥${policyUi?.channel_shelf_life_ecom_pct ?? 50}% · 特通 ≥${policyUi?.channel_shelf_life_clearance_pct ?? 33}%`}
      width={560}
      headerExtra={
        <button type="button" className="btn btn-xs btn-soft" onClick={onNavigateConfig}>
          调整渠道允收红线 →
        </button>
      }
    >
      <div className="v3-drawer-stack">
        <div className="banner banner-warn" style={{ margin: 0, fontSize: 12 }}>
          提前 30 天拦截临近商超红线批次并建议改配电商/经销消化，避免等到跌破 1/3 才折价报废。
        </div>
        <div className="v3-channel-tier-chips">
          {channelAlerts.map((ca, idx) => (
            <div key={`${ca.sku_id}-${ca.warehouse_name}-${idx}`} className={`v3-channel-chip is-${ca.tone}`}>
              <div className="v3-channel-chip-top">
                <strong>{ca.sku_name}</strong>
                <span className={`pill pill-${ca.tone === 'risk' ? 'risk' : ca.tone === 'warn' ? 'warn' : 'info'}`}>{ca.tier_label}</span>
              </div>
              <div className="v3-channel-chip-sub tnum">
                {ca.warehouse_name} · {fmtNum(ca.on_hand, 0)}{uom} · 剩 {ca.remain_days}/{ca.total_days}天 ({ca.ratio_pct}%)
              </div>
              <small>{ca.recommended_action}</small>
            </div>
          ))}
        </div>
      </div>
    </SlideDrawer>
  );
});
