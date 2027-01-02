import { useEffect, useMemo, useState } from 'react';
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
import { apiPost, isAbortError } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import { fmtInt, fmtNum, type V2StageDemandItem } from '../../utils/v2Api';
import { useV2Planning } from '../../hooks/useV2Planning';
import { UnifiedPageHeader, UnifiedPageState } from '../../components/v2/UnifiedPageHeader';
import { fgUnit, itemNameOf, shortDate, stage1Of } from '../../components/v2/pages/v2PageUtils';

function dailyRows(it: V2StageDemandItem): Array<{ date: string; 预测需求: number; 在手订单: number; 有效毛需求: number }> {
  const dates = new Set<string>([
    ...Object.keys(it.forecast_daily || {}),
    ...Object.keys(it.sales_order_daily || {}),
    ...Object.keys(it.effective_gross_daily || {}),
  ]);
  return Array.from(dates).sort().map((date) => ({
    date,
    预测需求: Number(Number(it.forecast_daily?.[date] || 0).toFixed(2)),
    在手订单: Number(Number(it.sales_order_daily?.[date] || 0).toFixed(2)),
    有效毛需求: Number(Number(it.effective_gross_daily?.[date] || 0).toFixed(2)),
  }));
}

export default function UnifiedDemandPage() {
  const navigate = useNavigate();
  const { pushToast } = useAppContext();
  const { scope, scopeLoading, scopeError, ctx, stages, loading, error, reload, reloadScope } = useV2Planning();
  const s1 = stage1Of(stages);
  const items = useMemo(() => Object.values(s1?.by_item || {}), [s1]);
  const [selectedSku, setSelectedSku] = useState('');
  const [busySku, setBusySku] = useState('');

  useEffect(() => {
    setSelectedSku((prev) => {
      if (prev && items.some((it) => it.item_code === prev)) return prev;
      const preferred = items.find((it) => String(it.plan_mode || '').toUpperCase() === 'MTS') || items[0];
      return preferred?.item_code || '';
    });
  }, [items]);

  const unit = fgUnit(ctx);
  const summary = useMemo(() => {
    const mtsItems = items.filter((it) => String(it.plan_mode || '').toUpperCase() === 'MTS');
    const mtoItems = items.filter((it) => String(it.plan_mode || '').toUpperCase() === 'MTO');
    return {
      mtsForecast: mtsItems.reduce((acc, it) => acc + Number(it.forecast_total || 0), 0),
      openOrders: items.reduce((acc, it) => acc + Number(it.sales_order_open_total || 0), 0),
      effectiveGross: items.reduce((acc, it) => acc + Number(it.effective_gross_total || 0), 0),
      mtsCount: mtsItems.length,
      mtoCount: mtoItems.length,
    };
  }, [items]);

  const skuChartData = useMemo(() => items.map((it) => ({
    sku: it.item_code,
    预测需求: Number(Number(it.forecast_total || 0).toFixed(2)),
    在手订单: Number(Number(it.sales_order_open_total || 0).toFixed(2)),
    有效毛需求: Number(Number(it.effective_gross_total || 0).toFixed(2)),
  })), [items]);

  const selectedItem = items.find((it) => it.item_code === selectedSku) || null;
  const dailyChartData = useMemo(() => (selectedItem ? dailyRows(selectedItem) : []), [selectedItem]);
  const hasData = Boolean(ctx && stages && items.length > 0);
  const scopeLabel = scope ? `${scope.tenantId} · ${scope.factoryCode}` : scopeLoading ? '范围加载中…' : '未选择账套/工厂';

  const switchMode = async (itemCode: string, target: 'MTS' | 'MTO') => {
    if (!scope) return;
    setBusySku(itemCode);
    try {
      await apiPost('/v2/planning/mode-switch', {
        tenant_id: scope.tenantId,
        factory_code: scope.factoryCode,
        item_code: itemCode,
        plan_mode: target,
        change_summary: `需求预测页一键切换 ${itemCode} → ${target}`,
      });
      pushToast('ok', `${itemCode} 计划模式已切换为 ${target}`);
      reload();
    } catch (err) {
      if (isAbortError(err)) return;
      pushToast('err', err instanceof Error ? err.message : '计划模式切换失败');
    } finally {
      setBusySku('');
    }
  };

  return (
    <div className="v2p-page" data-page-id="demand" data-testid="v2p-demand">
      <UnifiedPageHeader
        eyebrow="需求预测 · 需求来源阶段（stage1）"
        title="需求预测"
        description="预测需求、在手确认订单与冲减后的有效毛需求同屏对照；支持按 SKU 查看每日三口径走势，并可一键切换 MTS/MTO。"
        scopeLabel={scopeLabel}
        actions={(
          <>
            <button type="button" className="v2-btn v2-btn-ghost" onClick={() => navigate('/sop')} data-testid="v2p-demand-open-sop">进入产销平衡</button>
            <button type="button" className="v2-btn v2-btn-primary" onClick={() => navigate('/mps')} data-testid="v2p-demand-open-mps">进入主生产计划</button>
          </>
        )}
      />
      <UnifiedPageState
        scopeLoading={scopeLoading}
        scopeError={scopeError}
        loading={loading}
        error={error}
        hasData={hasData}
        emptyText="当前账套暂无需求预测与订单明细，未展示推算数字。"
        onRetry={reload}
        onRetryScope={reloadScope}
      />

      {hasData ? (
        <>
          <div className="v2p-cards" data-testid="v2p-demand-kpi-grid">
            <div className="v2p-card is-accent" data-testid="v2p-demand-kpi-mts">
              <div className="v2p-card-label">MTS 预测合计</div>
              <div className="v2p-card-value">{fmtNum(summary.mtsForecast, 0)} {unit}</div>
              <div className="v2p-card-sub">MTS 备货模式下纳入预测驱动的需求合计</div>
            </div>
            <div className="v2p-card" data-testid="v2p-demand-kpi-orders">
              <div className="v2p-card-label">在手确认订单合计</div>
              <div className="v2p-card-value">{fmtNum(summary.openOrders, 0)} {unit}</div>
              <div className="v2p-card-sub">计划窗口内未交销售订单总量</div>
            </div>
            <div className="v2p-card" data-testid="v2p-demand-kpi-gross">
              <div className="v2p-card-label">有效毛需求合计</div>
              <div className="v2p-card-value">{fmtNum(summary.effectiveGross, 0)} {unit}</div>
              <div className="v2p-card-sub">预测与订单冲减后的有效需求，将进入净需求计算</div>
            </div>
            <div className="v2p-card" data-testid="v2p-demand-kpi-distribution">
              <div className="v2p-card-label">MTS / MTO SKU 分布</div>
              <div className="v2p-card-value">{fmtInt(summary.mtsCount)} / {fmtInt(summary.mtoCount)}</div>
              <div className="v2p-card-sub">MTS 备货 {summary.mtsCount} 个 · MTO 按单 {summary.mtoCount} 个</div>
            </div>
          </div>

          <div className="v2p-grid-2">
            <section className="v2p-panel" data-testid="v2p-demand-chart-sku">
              <div className="v2p-panel-head">
                <div>
                  <h2 className="v2p-panel-title">按 SKU 需求对比</h2>
                  <div className="v2p-panel-sub">预测需求 vs 在手订单 vs 冲减后有效毛需求（单位：{unit}）</div>
                </div>
              </div>
              <div className="v2p-chart-box">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={skuChartData} margin={{ top: 8, right: 12, left: 2, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="sku" tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
                    <YAxis tickLine={false} axisLine={false} width={44} tick={{ fontSize: 11 }} />
                    <Tooltip />
                    <Legend wrapperStyle={{ fontSize: 11.5 }} />
                    <Bar dataKey="预测需求" fill="#2563eb" radius={[4, 4, 0, 0]} maxBarSize={18} />
                    <Bar dataKey="在手订单" fill="#f59e0b" radius={[4, 4, 0, 0]} maxBarSize={18} />
                    <Bar dataKey="有效毛需求" fill="#10b981" radius={[4, 4, 0, 0]} maxBarSize={18} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </section>

            <section className="v2p-panel" data-testid="v2p-demand-chart-daily">
              <div className="v2p-panel-head">
                <div>
                  <h2 className="v2p-panel-title">所选 SKU 按日需求对比</h2>
                  <div className="v2p-panel-sub">展示每日预测需求、在手订单与有效毛需求（{selectedItem?.base_uom || unit}）</div>
                </div>
                <select
                  className="v2p-select"
                  value={selectedSku}
                  onChange={(e) => setSelectedSku(e.target.value)}
                  data-testid="v2p-demand-sku-select"
                  aria-label="选择需求趋势 SKU"
                >
                  {items.map((it) => <option key={it.item_code} value={it.item_code}>{it.item_code} · {it.item_name}</option>)}
                </select>
              </div>
              {dailyChartData.length ? (
                <div className="v2p-chart-box">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={dailyChartData} margin={{ top: 8, right: 12, left: 2, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" vertical={false} />
                      <XAxis dataKey="date" tickFormatter={(v) => shortDate(String(v))} tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
                      <YAxis tickLine={false} axisLine={false} width={44} tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Legend wrapperStyle={{ fontSize: 11.5 }} />
                      <Bar dataKey="预测需求" fill="#2563eb" radius={[3, 3, 0, 0]} maxBarSize={16} />
                      <Bar dataKey="在手订单" fill="#f59e0b" radius={[3, 3, 0, 0]} maxBarSize={16} />
                      <Bar dataKey="有效毛需求" fill="#10b981" radius={[3, 3, 0, 0]} maxBarSize={16} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              ) : <div className="v2p-empty-chart">所选 SKU 暂无按日需求数据。</div>}
            </section>
          </div>

          <section className="v2p-panel" data-testid="v2p-demand-table-panel">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">SKU 需求明细</h2>
                <div className="v2p-panel-sub">计划模式、预测权重、日均预测、在手订单与有效毛需求（单位严格读取真实 base_uom）</div>
              </div>
              <span className="v2p-pill info">共 {items.length} 个 SKU</span>
            </div>
            <div className="v2p-table-wrap">
              <table className="v2p-table" data-testid="v2p-demand-table">
                <thead>
                  <tr>
                    <th>SKU / 商品</th><th>计划模式</th><th className="num">预测权重</th><th className="num">日均预测</th>
                    <th className="num">在手订单</th><th className="num">有效毛需求</th><th>单位</th><th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((it) => {
                    const dailyValues = Object.values(it.forecast_daily || {}).map((v) => Number(v || 0));
                    const avgDaily = dailyValues.length ? dailyValues.reduce((a, b) => a + b, 0) / dailyValues.length : 0;
                    const mode = String(it.plan_mode || 'MTS').toUpperCase();
                    const busy = busySku === it.item_code;
                    return (
                      <tr key={it.item_code} data-testid={`v2p-demand-row-${it.item_code}`}>
                        <td><strong>{it.item_name || itemNameOf(ctx, it.item_code)}</strong><div className="v2p-panel-sub"><span className="v2p-code">{it.item_code}</span></div></td>
                        <td><span className={`v2p-pill ${mode === 'MTS' ? 'info' : 'warn'}`}>{mode}</span></td>
                        <td className="num">{fmtNum(it.forecast_weight, 2)}</td>
                        <td className="num">{fmtNum(avgDaily, 2)} {it.base_uom}</td>
                        <td className="num">{fmtNum(it.sales_order_open_total, 2)} {it.base_uom}</td>
                        <td className="num"><strong>{fmtNum(it.effective_gross_total, 2)} {it.base_uom}</strong></td>
                        <td>{it.base_uom}</td>
                        <td>
                          <div className="v2p-mode-group">
                            <button type="button" className={`v2p-mini-btn${mode === 'MTS' ? ' active' : ''}`} disabled={busy || mode === 'MTS'} onClick={() => void switchMode(it.item_code, 'MTS')} data-testid={`v2p-demand-mode-${it.item_code}-MTS`}>MTS</button>
                            <button type="button" className={`v2p-mini-btn${mode === 'MTO' ? ' active' : ''}`} disabled={busy || mode === 'MTO'} onClick={() => void switchMode(it.item_code, 'MTO')} data-testid={`v2p-demand-mode-${it.item_code}-MTO`}>MTO</button>
                            <button type="button" className="v2p-mini-btn" onClick={() => navigate('/mps')} data-testid={`v2p-demand-to-mps-${it.item_code}`}>去 MPS</button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : null}
    </div>
  );
}
