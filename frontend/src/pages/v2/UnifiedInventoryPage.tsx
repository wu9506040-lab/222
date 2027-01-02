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
import { fmtInt, fmtNum, fmtPct } from '../../utils/v2Api';
import { useV2Planning } from '../../hooks/useV2Planning';
import { UnifiedPageHeader, UnifiedPageState } from '../../components/v2/UnifiedPageHeader';
import { fgUnit, itemNameOf, rawUnitOf, stage3Of, stage4Of } from '../../components/v2/pages/v2PageUtils';

const QC_LABEL: Record<string, { label: string; tone: string }> = {
  AVAILABLE: { label: '合格可用', tone: 'ok' },
  QC_HOLD: { label: '质检隔离', tone: 'warn' },
  QUARANTINE: { label: '质检隔离', tone: 'warn' },
  REJECTED: { label: '不合格冻结', tone: 'risk' },
  EXPIRED: { label: '已过期', tone: 'risk' },
};

export default function UnifiedInventoryPage() {
  const navigate = useNavigate();
  const { scope, scopeLoading, scopeError, ctx, stages, loading, error, reload, reloadScope } = useV2Planning();
  const s3 = stage3Of(stages);
  const s4 = stage4Of(stages);
  const kitting = s4?.raw_material_kitting || null;
  const batches = ctx?.raw_batches || [];
  const rawItems = ctx?.raw_items || [];
  const fgItems = ctx?.items || [];
  const fgUom = fgUnit(ctx);
  const k = ctx?.baseline_kpi || null;

  const rawAvailByUnit = useMemo(() => {
    const map = new Map<string, number>();
    batches.forEach((b) => {
      if (String(b.qc_status || '').toUpperCase() !== 'AVAILABLE') return;
      const u = rawUnitOf(ctx, b.item_code) || '单位';
      map.set(u, Number(((map.get(u) || 0) + Number(b.on_hand_qty || 0)).toFixed(2)));
    });
    return Array.from(map.entries()).map(([unit, qty]) => ({ unit, qty })).sort((a, b) => b.qty - a.qty);
  }, [batches, ctx]);

  const batchStats = useMemo(() => {
    const blocked = batches.filter((b) => String(b.qc_status || '').toUpperCase() !== 'AVAILABLE');
    const allocBySource = new Map<string, number>();
    (kitting?.allocations || []).forEach((a) => {
      const key = a.source_id || '';
      if (!key) return;
      allocBySource.set(key, Number(((allocBySource.get(key) || 0) + Number(a.allocated_qty || 0)).toFixed(3)));
    });
    const shortageFromKit = kitting?.shortage_by_item || {};
    const shortageFromBom = kitting?.bom_explosion?.kitting_shortage_by_item || {};
    const shortageItems = new Set<string>();
    Object.entries({ ...shortageFromKit, ...shortageFromBom }).forEach(([code, qty]) => {
      if (Number(qty || 0) > 0) shortageItems.add(code);
    });
    const totalMaterials = rawItems.length;
    const okMaterials = Math.max(0, totalMaterials - shortageItems.size);
    return {
      blockedCount: blocked.length,
      blockedQty: blocked.reduce((acc, b) => acc + Number(b.on_hand_qty || 0), 0),
      allocBySource,
      shortageItems: Array.from(shortageItems),
      totalMaterials,
      okMaterials,
      kittingRate: totalMaterials > 0 ? okMaterials / totalMaterials : null,
      expiredBlocked: Number(kitting?.expired_blocked_qty || 0),
      rejectedAllocs: Number(kitting?.rejected_batch_allocs || 0),
    };
  }, [batches, kitting, rawItems.length]);

  const fgRows = useMemo(() => Object.entries(s3?.by_item || {}).map(([code, item]) => {
    const days = Object.values(item.daily_balance || {}).sort((a, b) => a.date.localeCompare(b.date));
    const last = days[days.length - 1];
    return {
      code,
      name: itemNameOf(ctx, code),
      unit: item.base_uom || fgUom,
      ending: Number(last?.projected_ending_inventory ?? 0),
      safety: Number(last?.safety_stock ?? 0),
      below: Boolean(last?.below_safety_stock),
    };
  }).sort((a, b) => a.code.localeCompare(b.code)), [ctx, fgUom, s3]);

  const fgChartData = fgRows.map((r) => ({ sku: r.code, 期末库存: r.ending, 安全库存: r.safety }));
  const hasData = Boolean(ctx && stages && (batches.length > 0 || fgRows.length > 0));
  const scopeLabel = scope ? `${scope.tenantId} · ${scope.factoryCode}` : scopeLoading ? '范围加载中…' : '未选择账套/工厂';
  const mainAvail = rawAvailByUnit[0] || null;
  const otherAvail = rawAvailByUnit.slice(1);

  return (
    <div className="v2p-page" data-page-id="inventory" data-testid="v2p-inventory">
      <UnifiedPageHeader
        eyebrow="库存齐套 · 成品水位、原料批次与 FEFO 分配"
        title="库存齐套"
        description="成品期末库存对照安全库存，原料批次按真实计量单位展示可用量、质检状态、效期与已分配量；齐套率按 BOM 物料缺口实时计算。"
        scopeLabel={scopeLabel}
        actions={(
          <>
            <button type="button" className="v2-btn v2-btn-ghost" onClick={() => navigate('/decisions')} data-testid="v2p-inventory-open-decisions">来料质检异常处理</button>
            <button type="button" className="v2-btn v2-btn-primary" onClick={() => navigate('/mps')} data-testid="v2p-inventory-open-mps">进入主生产计划</button>
          </>
        )}
      />
      <UnifiedPageState
        scopeLoading={scopeLoading}
        scopeError={scopeError}
        loading={loading}
        error={error}
        hasData={hasData}
        emptyText="当前账套暂无成品库存、原料批次或齐套数据。"
        onRetry={reload}
        onRetryScope={reloadScope}
      />

      {hasData ? (
        <>
          <div className="v2p-cards" data-testid="v2p-inventory-kpi-grid">
            <div className="v2p-card is-accent" data-testid="v2p-inventory-kpi-fg">
              <div className="v2p-card-label">成品可用库存</div>
              <div className="v2p-card-value">{fmtInt(k?.ending_fg_inventory ?? 0)} {fgUom}</div>
              <div className="v2p-card-sub">期末有效库存 · 覆盖 {fmtInt(fgItems.length)} 个成品 SKU，已扣除冻结与过期影响</div>
            </div>
            <div className="v2p-card" data-testid="v2p-inventory-kpi-raw">
              <div className="v2p-card-label">原料合格库存</div>
              <div className="v2p-card-value">{mainAvail ? `${fmtNum(mainAvail.qty, 0)} ${mainAvail.unit}` : '—'}</div>
              <div className="v2p-card-sub">
                {mainAvail ? `合格批次合计 · 其他单位：${otherAvail.length ? otherAvail.map((x) => `${fmtNum(x.qty, 0)} ${x.unit}`).join(' · ') : '无'}` : '暂无合格原料批次'}
              </div>
            </div>
            <div className="v2p-card" data-testid="v2p-inventory-kpi-blocked">
              <div className="v2p-card-label">质检隔离 / 过期拦截量</div>
              <div className={`v2p-card-value ${batchStats.blockedCount > 0 || batchStats.expiredBlocked > 0 ? 'warn' : 'ok'}`}>
                {fmtInt(batchStats.blockedCount)} 批
              </div>
              <div className="v2p-card-sub">
                冻结在库 {fmtNum(batchStats.blockedQty, 0)} · FEFO 过期剔除 {fmtNum(batchStats.expiredBlocked, 2)} · 不合格领用拦截 {batchStats.rejectedAllocs} 次
              </div>
            </div>
            <div className="v2p-card" data-testid="v2p-inventory-kpi-kitting">
              <div className="v2p-card-label">齐套率（无缺口物料占比）</div>
              <div className={`v2p-card-value ${batchStats.kittingRate != null && batchStats.kittingRate < 1 ? 'warn' : 'ok'}`}>
                {batchStats.kittingRate == null ? '—' : fmtPct(batchStats.kittingRate)}
              </div>
              <div className="v2p-card-sub">
                无缺口 {batchStats.okMaterials} / {batchStats.totalMaterials} 类物料
                {batchStats.shortageItems.length ? ` · 缺口：${batchStats.shortageItems.join('、')}` : ' · 当前无缺口物料'}
              </div>
            </div>
          </div>

          <section className="v2p-panel" data-testid="v2p-inventory-fg-chart">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">成品库存水位 vs 安全库存</h2>
                <div className="v2p-panel-sub">取 MPS 计划窗口最后一日余额；低于安全库存的 SKU 自动标红提示（单位：{fgUom}）</div>
              </div>
              <span className="v2p-pill info">{fgRows.length} 个成品 SKU</span>
            </div>
            {fgChartData.length ? (
              <div className="v2p-chart-box is-short">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={fgChartData} margin={{ top: 8, right: 12, left: 2, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="sku" tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
                    <YAxis tickLine={false} axisLine={false} width={46} tick={{ fontSize: 11 }} />
                    <Tooltip />
                    <Legend wrapperStyle={{ fontSize: 11.5 }} />
                    <Bar dataKey="期末库存" fill="#2563eb" radius={[4, 4, 0, 0]} maxBarSize={28} />
                    <Bar dataKey="安全库存" fill="#f59e0b" radius={[4, 4, 0, 0]} maxBarSize={28} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : <div className="v2p-empty-chart">暂无成品库存数据。</div>}
            <div className="v2p-dot-legend" style={{ marginTop: 6 }}>
              {fgRows.map((r) => (
                <span key={r.code} data-testid={`v2p-inventory-fg-${r.code}`}>
                  <i className="v2p-dot" style={{ background: r.below ? '#f87171' : '#2563eb' }} />
                  {r.code}：期末 {fmtNum(r.ending, 0)} / 安全 {fmtNum(r.safety, 0)} {r.unit}
                  {r.below ? ' · 低于安全库存' : ' · 达标'}
                </span>
              ))}
            </div>
          </section>

          <section className="v2p-panel" data-testid="v2p-inventory-batch-panel">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">原料批次效期 / 状态明细</h2>
                <div className="v2p-panel-sub">按物料真实 base_uom 展示在库、已分配与剩余可用；质检隔离批次不得被排程领用</div>
              </div>
              <span className="v2p-pill info">共 {batches.length} 个批次</span>
            </div>
            <div className="v2p-table-wrap">
              <table className="v2p-table" data-testid="v2p-inventory-batch-table">
                <thead>
                  <tr>
                    <th>物料</th><th>批次号</th><th className="num">在库数量</th><th>单位</th><th>QC 状态</th>
                    <th>效期</th><th className="num">已分配量</th><th className="num">剩余可用</th><th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  {batches.map((b) => {
                    const status = String(b.qc_status || 'AVAILABLE').toUpperCase();
                    const meta = QC_LABEL[status] || { label: status, tone: 'warn' };
                    const u = rawUnitOf(ctx, b.item_code) || '单位';
                    const allocated = batchStats.allocBySource.get(b.batch_no) || 0;
                    const remain = status === 'AVAILABLE' ? Math.max(0, Number(b.on_hand_qty || 0) - allocated) : 0;
                    return (
                      <tr key={b.batch_no} data-testid={`v2p-inventory-batch-${b.batch_no}`}>
                        <td><strong>{itemNameOf(ctx, b.item_code)}</strong><div className="v2p-panel-sub"><span className="v2p-code">{b.item_code}</span></div></td>
                        <td><span className="v2p-code">{b.batch_no}</span></td>
                        <td className="num">{fmtNum(b.on_hand_qty, 2)}</td>
                        <td>{u}</td>
                        <td><span className={`v2p-pill ${status === 'AVAILABLE' ? 'ok' : 'warn'}`}>{status}</span></td>
                        <td>{b.expiry_date || '—'}</td>
                        <td className="num">{fmtNum(allocated, 2)} {u}</td>
                        <td className="num"><strong>{fmtNum(remain, 2)} {u}</strong></td>
                        <td><span className={`v2p-pill ${meta.tone}`}>{meta.label}</span></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {kitting ? (
              <div className="v2p-footnote" style={{ marginTop: 6 }}>
                齐套口径：FEFO 分配记录 {fmtInt((kitting.allocations || []).length)} 条 · BOM 展开原材料净需求 {Object.keys(kitting.bom_explosion?.raw_net_requirements || {}).length} 类；同一工作令按批次先进先出分配。
              </div>
            ) : null}
          </section>
        </>
      ) : null}
    </div>
  );
}
