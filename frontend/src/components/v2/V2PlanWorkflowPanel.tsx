import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { apiGet, apiPost, isAbortError } from '../../api/client';
import { useV2Dictionary, useV2Scope } from '../../hooks/useV2Scope';
import { useAppContext } from '../../store/AppContext';
import {
  fmtInt,
  fmtNum,
  fmtPct,
  type V2ContextData,
  type V2PlanningStagesData,
  type V2SnapshotConfirmResult,
  type V2WorkOrderPackage,
} from '../../utils/v2Api';
import { V2DictTip } from './V2DictTip';
import { aggregateUnit, downloadJsonPackage } from './v2UiShared';

type StageKey = 'demand' | 'net' | 'mps' | 'aps';

const STAGE_TABS: Array<{ key: StageKey; label: string; hint: string }> = [
  { key: 'demand', label: '① 需求来源', hint: '预测与销售订单冲减后的有效毛需求' },
  { key: 'net', label: '② 净需求', hint: '扣减可用库存与安全库存后的净需求' },
  { key: 'mps', label: '③ MPS 主计划', hint: '按日平衡的预计生产与期末库存' },
  { key: 'aps', label: '④ APS 排程', hint: '产线班次负荷、加班与换型明细' },
];

function StageDetail({ stages, tab }: { stages: V2PlanningStagesData; tab: StageKey }) {
  const s1 = stages.stage1_demand_sources || stages.stages?.stage1_demand_sources;
  const s2 = stages.stage2_net_requirements || stages.stages?.stage2_net_requirements;
  const s3 = stages.stage3_mps || stages.stages?.stage3_mps;
  const s4 = stages.stage4_aps || stages.stages?.stage4_aps;

  if (tab === 'demand') {
    const items = Object.values(s1?.by_item || {});
    if (!items.length) return <div className="v2u-empty-line" data-testid="v2-plan-stage-empty">暂无需求来源明细（数据为 0 行，不展示推算数字）。</div>;
    return (
      <div className="v2u-table-scroll" data-testid="v2-plan-stage-table">
        <table className="v2-data-table v2u-table">
          <thead><tr><th>SKU</th><th>模式</th><th>预测权重</th><th>预测总量</th><th>订单未交量</th><th>有效毛需求</th></tr></thead>
          <tbody>
            {items.map((it) => (
              <tr key={it.item_code}>
                <td>{it.item_code}</td><td>{it.plan_mode}</td><td>{fmtNum(it.forecast_weight, 2)}</td>
                <td>{fmtNum(it.forecast_total, 2)} {it.base_uom}</td><td>{fmtNum(it.sales_order_open_total, 2)} {it.base_uom}</td>
                <td>{fmtNum(it.effective_gross_total, 2)} {it.base_uom}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (tab === 'net') {
    const rows = Object.values(s2?.by_item || {}).flatMap((it) => Object.values(it.by_date || {}).map((r) => ({ item: it.item_code, r })));
    if (!rows.length) return <div className="v2u-empty-line" data-testid="v2-plan-stage-empty">暂无净需求明细（数据为 0 行）。</div>;
    return (
      <div className="v2u-table-scroll" data-testid="v2-plan-stage-table">
        <table className="v2-data-table v2u-table">
          <thead><tr><th>SKU</th><th>日期</th><th>期初可用</th><th>安全库存</th><th>毛需求</th><th>净需求</th><th>计划生产</th><th>期末库存</th></tr></thead>
          <tbody>
            {rows.slice(0, 24).map(({ item, r }) => (
              <tr key={`${item}-${r.date}`}>
                <td>{item}</td><td>{r.date}</td><td>{fmtNum(r.opening_available, 2)}</td><td>{fmtNum(r.safety_stock, 2)}</td>
                <td>{fmtNum(r.gross_requirement, 2)}</td><td>{fmtNum(r.net_requirement, 2)}</td><td>{fmtNum(r.planned_production, 2)}</td>
                <td>{fmtNum(r.projected_ending_inventory, 2)} {r.base_uom}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (tab === 'mps') {
    const rows = Object.values(s3?.by_item || {}).flatMap((it) => Object.values(it.daily_balance || {}).map((r) => ({ item: it.item_code, uom: it.base_uom, r })));
    if (!rows.length) return <div className="v2u-empty-line" data-testid="v2-plan-stage-empty">暂无 MPS 主计划明细（数据为 0 行）。</div>;
    return (
      <div className="v2u-table-scroll" data-testid="v2-plan-stage-table">
        <table className="v2-data-table v2u-table">
          <thead><tr><th>SKU</th><th>日期</th><th>毛需求</th><th>计划生产</th><th>预计期末库存</th><th>安全库存</th><th>状态</th></tr></thead>
          <tbody>
            {rows.slice(0, 24).map(({ item, uom, r }) => (
              <tr key={`${item}-${r.date}`}>
                <td>{item}</td><td>{r.date}</td><td>{fmtNum(r.gross_requirement, 2)}</td><td>{fmtNum(r.planned_production, 2)}</td>
                <td>{fmtNum(r.projected_ending_inventory, 2)} {uom}</td><td>{fmtNum(r.safety_stock, 2)}</td>
                <td>{r.below_safety_stock ? '低于安全库存' : '正常'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  const rows = Object.values(s4?.by_line || {}).flatMap((line) => Object.values(line.by_date || {}).map((d) => ({ line: line.line_code, d })));
  if (!rows.length) return <div className="v2u-empty-line" data-testid="v2-plan-stage-empty">暂无 APS 排程明细（数据为 0 行）。</div>;
  return (
    <div className="v2u-table-scroll" data-testid="v2-plan-stage-table">
      <table className="v2-data-table v2u-table">
        <thead><tr><th>产线</th><th>日期</th><th>产出</th><th>负荷(h)</th><th>净可用(h)</th><th>加班(h)</th><th>产能利用率</th><th>换型(分)</th></tr></thead>
        <tbody>
          {rows.slice(0, 24).map(({ line, d }) => (
            <tr key={`${line}-${d.calendar_date}`}>
              <td>{line}</td><td>{d.calendar_date}</td><td>{fmtNum(d.output_qty, 2)}</td><td>{fmtNum(d.load_hours, 2)}</td>
              <td>{fmtNum(d.net_available_hours, 2)}</td><td>{fmtNum(d.overtime_hours, 2)}</td><td>{fmtPct(d.capacity_utilization_rate)}</td>
              <td>{fmtInt(d.changeover_minutes)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 主线一 · 标准四阶段作业条：嵌入 /mps 与 /aps 顶部，保留原甘特/负荷图，仅收敛核心操作。 */
export function V2PlanWorkflowPanel({ compact = false, showKpiCards = false }: { compact?: boolean; showKpiCards?: boolean }) {
  const { scope, loading: scopeLoading } = useV2Scope();
  const { dictionary } = useV2Dictionary(scope?.tenantId);
  const { pushToast } = useAppContext();
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [stages, setStages] = useState<V2PlanningStagesData | null>(null);
  const [selectedItem, setSelectedItem] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [stagesLoading, setStagesLoading] = useState(false);
  const [stagesError, setStagesError] = useState('');
  const [showStages, setShowStages] = useState(false);
  const [stageTab, setStageTab] = useState<StageKey>('demand');
  const [modeBusy, setModeBusy] = useState(false);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [exportBusy, setExportBusy] = useState(false);
  const [snapshotId, setSnapshotId] = useState('');

  const loadContext = useCallback(async (signal?: AbortSignal) => {
    if (!scope) {
      setCtx(null);
      return;
    }
    setLoading(true);
    setError('');
    try {
      const data = await apiGet<V2ContextData>(
        '/v2/planning/context',
        { tenant_id: scope.tenantId, factory_code: scope.factoryCode },
        { noCache: true, signal },
      );
      if (signal?.aborted) return;
      setCtx(data);
      setSelectedItem((prev) => (prev && data.items.some((it) => it.item_code === prev) ? prev : (data.items[0]?.item_code || '')));
    } catch (err) {
      if (signal?.aborted || isAbortError(err)) return;
      setCtx(null);
      setError(err instanceof Error ? err.message : '标准计划上下文加载失败');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [scope]);

  const loadStages = useCallback(async (signal?: AbortSignal) => {
    if (!scope) {
      setStages(null);
      return;
    }
    setStagesLoading(true);
    setStagesError('');
    try {
      const data = await apiGet<V2PlanningStagesData>(
        '/v2/planning/stages',
        { tenant_id: scope.tenantId, factory_code: scope.factoryCode },
        { noCache: true, signal },
      );
      if (!signal?.aborted) setStages(data);
    } catch (err) {
      if (signal?.aborted || isAbortError(err)) return;
      setStages(null);
      setStagesError(err instanceof Error ? err.message : '四阶段明细加载失败');
    } finally {
      if (!signal?.aborted) setStagesLoading(false);
    }
  }, [scope]);

  useEffect(() => {
    const ctrl = new AbortController();
    setSnapshotId('');
    setShowStages(false);
    setStages(null);
    void loadContext(ctrl.signal);
    void loadStages(ctrl.signal);
    return () => ctrl.abort();
  }, [loadContext, loadStages]);

  const loadChartData = useMemo(() => {
    const s4 = stages?.stage4_aps || stages?.stages?.stage4_aps;
    const buckets = new Map<string, { date: string; 负荷小时: number; 净可用小时: number }>();
    Object.values(s4?.by_line || {}).forEach((line) => {
      Object.values(line.by_date || {}).forEach((d) => {
        const key = d.calendar_date;
        const cur = buckets.get(key) || { date: key, 负荷小时: 0, 净可用小时: 0 };
        cur.负荷小时 = Number((cur.负荷小时 + Number(d.load_hours || 0)).toFixed(2));
        cur.净可用小时 = Number((cur.净可用小时 + Number(d.net_available_hours || 0)).toFixed(2));
        buckets.set(key, cur);
      });
    });
    return Array.from(buckets.values()).sort((a, b) => a.date.localeCompare(b.date));
  }, [stages]);

  const inventoryChartData = useMemo(() => {
    const s3 = stages?.stage3_mps || stages?.stages?.stage3_mps;
    return (s3?.weekly_summary || []).map((w) => ({
      week: String(w.week_start || '').slice(5),
      计划生产: Number(Number(w.planned_production_total || 0).toFixed(2)),
      毛需求: Number(Number(w.gross_requirement_total || 0).toFixed(2)),
      期末库存: Number(Object.values(w.ending_inventory_by_item || {}).reduce((acc, v) => acc + Number(v || 0), 0).toFixed(2)),
    }));
  }, [stages]);

  const planSummary = useMemo(() => {
    const s3 = stages?.stage3_mps || stages?.stages?.stage3_mps;
    const s4 = stages?.stage4_aps || stages?.stages?.stage4_aps;
    const totalPlanned = Object.values(s3?.by_item || {}).reduce((acc, it) => acc + Number(it.total_planned_production || 0), 0);
    let bottleneckLine = '';
    let maxLoadRatio = 0;
    Object.values(s4?.by_line || {}).forEach((line) => {
      let load = 0;
      let net = 0;
      Object.values(line.by_date || {}).forEach((d) => {
        load += Number(d.load_hours || 0);
        net += Number(d.net_available_hours || 0);
      });
      const ratio = net > 0 ? load / net : 0;
      if (ratio > maxLoadRatio) {
        maxLoadRatio = ratio;
        bottleneckLine = line.line_code;
      }
    });
    return { totalPlanned, bottleneckLine, maxLoadRatio };
  }, [stages]);

  const unit = aggregateUnit(ctx);
  const bKpi = ctx?.baseline_kpi || null;

  const items = ctx?.items || [];
  const selectedInfo = items.find((it) => it.item_code === selectedItem);
  const modeInfo = selectedItem ? ctx?.planning_modes?.[selectedItem] : undefined;
  const currentMode = String(modeInfo?.plan_mode || 'MTS').toUpperCase();
  const forecastWeight = modeInfo?.forecast_weight ?? (currentMode === 'MTS' ? 1 : 0);
  const canOperate = Boolean(scope && ctx && selectedItem);

  const handleModeSwitch = async (target: 'MTS' | 'MTO') => {
    if (!scope || !selectedItem || !ctx) return;
    if (currentMode === target) return;
    setModeBusy(true);
    try {
      const res = await apiPost<{ version?: { version_no?: number | string } }>('/v2/planning/mode-switch', {
        tenant_id: scope.tenantId,
        factory_code: scope.factoryCode,
        item_code: selectedItem,
        plan_mode: target,
        change_summary: `${selectedItem} 计划模式一键切换 ${currentMode}→${target}`,
      });
      pushToast('ok', `${selectedItem} 已切换为 ${target}（控制面版本 v${res?.version?.version_no ?? '-'}）`);
      setSnapshotId('');
      await loadContext();
      await loadStages();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '计划模式切换失败');
    } finally {
      setModeBusy(false);
    }
  };

  const handleConfirm = async () => {
    if (!scope || !ctx) return;
    setConfirmBusy(true);
    try {
      const res = await apiPost<V2SnapshotConfirmResult>('/v2/planning/confirm', {
        tenant_id: scope.tenantId,
        factory_code: scope.factoryCode,
        plan_type: 'BASELINE',
      });
      setSnapshotId(res.snapshot_id);
      pushToast('ok', `标准排程已锁定快照 ${res.snapshot_id}（${res.work_order_count} 张工单）`);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '快照锁定失败');
    } finally {
      setConfirmBusy(false);
    }
  };

  const handleExport = async () => {
    if (!snapshotId) return;
    setExportBusy(true);
    try {
      const pkg = await apiGet<V2WorkOrderPackage>(
        `/v2/planning/snapshots/${encodeURIComponent(snapshotId)}/export`,
        undefined,
        { noCache: true },
      );
      downloadJsonPackage(pkg, `SCM_v2_标准工单包_基线_${snapshotId}.json`);
      pushToast('ok', `锁定快照已原样导出（${pkg.work_order_count ?? 0} 张工单，不重跑求解器）`);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '标准工单包导出失败');
    } finally {
      setExportBusy(false);
    }
  };

  return (
    <section className={`v2u-panel v2u-plan-panel${compact ? ' is-compact' : ''}`} data-testid="v2-plan-workflow-panel" aria-label="标准排程核心操作">
      {!scope && !scopeLoading ? <div className="v2u-inline-alert" data-testid="v2-plan-empty">当前账号暂无可用的账套/工厂范围，请确认平台配置。</div> : null}
      {error ? <div className="v2u-inline-alert" data-testid="v2-plan-error">标准计划上下文加载失败：{error}</div> : null}
      <div className="v2u-plan-bar">
        <div className="v2u-plan-title">
          <span className="v2-eyebrow">主线一 · 标准四阶段（需求 → 净需求 → MPS → APS）</span>
          <div className="v2u-plan-title-line">
            <label className="v2u-inline-field">
              <span>当前 SKU</span>
              <select
                className="v2-select v2u-select"
                value={selectedItem}
                onChange={(e) => { setSelectedItem(e.target.value); setSnapshotId(''); }}
                disabled={!items.length}
                data-testid="v2-plan-item-select"
              >
                {!items.length ? <option value="">暂无 SKU</option> : null}
                {items.map((it) => <option key={it.item_code} value={it.item_code}>{it.item_code} · {it.item_name}</option>)}
              </select>
            </label>
            {loading ? <span className="v2u-muted" data-testid="v2-plan-loading">加载中…</span> : null}
            {ctx?.window ? <span className="v2u-muted">计划窗口 {ctx.window.plan_start} ~ {ctx.window.plan_end}</span> : null}
          </div>
        </div>
        <div className="v2u-mode-box">
          <span className="v2u-step-tag">① 计划模式快切</span>
          <div className="v2u-segmented" role="group" aria-label="MTS/MTO 计划模式">
            <button type="button" className={`v2u-seg-btn${currentMode === 'MTS' ? ' is-active' : ''}`} disabled={!canOperate || modeBusy} onClick={() => void handleModeSwitch('MTS')} data-testid="v2-plan-mode-MTS">MTS 备货</button>
            <button type="button" className={`v2u-seg-btn${currentMode === 'MTO' ? ' is-active' : ''}`} disabled={!canOperate || modeBusy} onClick={() => void handleModeSwitch('MTO')} data-testid="v2-plan-mode-MTO">MTO 按单</button>
          </div>
          <span className="v2u-mode-state" data-testid="v2-plan-mode-state">
            {selectedInfo ? `${selectedItem} · ${currentMode} · 预测权重 ${fmtNum(forecastWeight, 1)}` : '暂无 SKU'}
          </span>
        </div>
        <div className="v2u-plan-actions">
          <span className="v2u-step-tag">② 四阶段与参数</span>
          <button type="button" className="v2-btn v2-btn-ghost" onClick={() => setShowStages((v) => !v)} disabled={!scope} data-testid="v2-plan-toggle-stages">
            {showStages ? '收起四阶段明细' : '查看四阶段明细'}
          </button>
          <Link to="/config?tab=v2_control" className="v2-btn v2-btn-ghost" data-testid="v2-plan-goto-config">产线/班次/5M1E 去配置中心</Link>
        </div>
        <div className="v2u-plan-actions">
          <span className="v2u-step-tag">③ 锁定与导出</span>
          <button type="button" className="v2-btn v2-btn-primary" disabled={!scope || !ctx || confirmBusy} onClick={() => void handleConfirm()} data-testid="v2-plan-confirm">
            {confirmBusy ? '锁定中…' : '确认排程并锁定快照'}
          </button>
          <button type="button" className="v2-btn v2-btn-primary" disabled={!snapshotId || exportBusy} onClick={() => void handleExport()} data-testid="v2-plan-export">
            {exportBusy ? '导出中…' : '一键导出标准工单包（ERP/MES）'}
          </button>
          {snapshotId ? <span className="v2u-snapshot-chip" data-testid="v2-plan-snapshot-id">快照已锁定：{snapshotId}</span> : null}
        </div>
      </div>

      {!loading && ctx && !items.length ? <div className="v2u-empty-line" data-testid="v2-plan-empty">当前账套暂无可用 SKU 主数据，未生成任何排程数字。</div> : null}

      {showKpiCards && ctx ? (
        <div className="v136-kpi-grid-4 v2u-plan-kpi-grid" data-testid="v2-plan-kpi-grid">
          <div className="v136-kpi-card" data-testid="v2-plan-kpi-orders">
            <div className="v136-kpi-label">14 天计划总工单 / 计划生产总量</div>
            <div className="v136-kpi-val tnum">{fmtInt(ctx.baseline_work_order_count)} 单 · {stages ? `${fmtNum(planSummary.totalPlanned, 0)} ${unit}` : '—'}</div>
            <div className="v136-kpi-sub">覆盖 {items.length} 个成品 SKU · 计划窗口 {ctx.window.plan_start} ~ {ctx.window.plan_end}</div>
          </div>
          <div className="v136-kpi-card" data-testid="v2-plan-kpi-otif">
            <div className="v136-kpi-label"><V2DictTip termCode="otif_rate" dictionary={dictionary} label="14 天订单满足率 OTIF" /></div>
            <div className="v136-kpi-val tnum" style={{ color: (bKpi?.otif_rate ?? 0) >= 0.96 ? '#15803d' : '#b45309' }}>{bKpi ? fmtPct(bKpi.otif_rate) : '—'}</div>
            <div className="v136-kpi-sub">目标 ≥ 96.0% · 换型 {fmtInt(bKpi?.changeover_count)} 次 / {fmtInt(bKpi?.changeover_minutes)} 分</div>
          </div>
          <div className="v136-kpi-card" data-testid="v2-plan-kpi-load">
            <div className="v136-kpi-label">全厂产线负荷 / 瓶颈产线</div>
            <div className="v136-kpi-val tnum" style={{ color: planSummary.maxLoadRatio >= 0.85 ? '#dc2626' : '#0f172a' }}>{planSummary.bottleneckLine ? fmtPct(planSummary.maxLoadRatio) : '—'} / {planSummary.bottleneckLine || '—'}</div>
            <div className="v136-kpi-sub">按 APS 净可用工时与负荷汇总 · 确定性排程</div>
          </div>
          <div className="v136-kpi-card" data-testid="v2-plan-kpi-risk">
            <div className="v136-kpi-label"><V2DictTip termCode="usable_available_qty" dictionary={dictionary} label="交付缺口 / 期末有效库存" /></div>
            <div className="v136-kpi-val tnum" style={{ color: Number(bKpi?.shortage_qty || 0) > 0 ? '#dc2626' : '#15803d' }}>{bKpi ? `缺口 ${fmtInt(bKpi.shortage_qty)} ${unit}` : '—'}</div>
            <div className="v136-kpi-sub">加班 {fmtNum(bKpi?.overtime_hours, 2)} h · 期末有效库存 {fmtInt(bKpi?.ending_fg_inventory)} {unit}</div>
          </div>
        </div>
      ) : null}

      <div className="v2u-mini-chart-grid" data-testid="v2-plan-mini-charts">
        <div className="v2u-mini-chart-card" data-testid="v2-plan-load-chart">
          <div className="v2u-chart-title">APS 产线负荷：每日负荷 vs 净可用工时（v2 确定性排程）</div>
          {loadChartData.length ? (
            <div className="v2u-mini-chart-box">
              <ResponsiveContainer width="100%" height={156}>
                <BarChart data={loadChartData} margin={{ top: 6, right: 10, left: 2, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="date" tickLine={false} axisLine={false} tick={{ fontSize: 10 }} />
                  <YAxis tickLine={false} axisLine={false} width={44} tick={{ fontSize: 10 }} />
                  <Tooltip />
                  <Legend wrapperStyle={{ fontSize: 11 }} />
                  <Bar dataKey="负荷小时" fill="#2563eb" radius={[3, 3, 0, 0]} maxBarSize={16} />
                  <Bar dataKey="净可用小时" fill="#93c5fd" radius={[3, 3, 0, 0]} maxBarSize={16} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          ) : <div className="v2u-empty-line">{stagesLoading ? '正在加载 APS 负荷明细…' : '暂无 APS 负荷明细（数据为 0 行）。'}</div>}
        </div>
        <div className="v2u-mini-chart-card" data-testid="v2-plan-inventory-chart">
          <div className="v2u-chart-title">MPS 库存平衡：每周计划生产 vs 毛需求与期末库存</div>
          {inventoryChartData.length ? (
            <div className="v2u-mini-chart-box">
              <ResponsiveContainer width="100%" height={156}>
                <BarChart data={inventoryChartData} margin={{ top: 6, right: 10, left: 2, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="week" tickLine={false} axisLine={false} tick={{ fontSize: 10 }} />
                  <YAxis tickLine={false} axisLine={false} width={44} tick={{ fontSize: 10 }} />
                  <Tooltip />
                  <Legend wrapperStyle={{ fontSize: 11 }} />
                  <Bar dataKey="计划生产" fill="#0ea5e9" radius={[3, 3, 0, 0]} maxBarSize={16} />
                  <Bar dataKey="毛需求" fill="#f59e0b" radius={[3, 3, 0, 0]} maxBarSize={16} />
                  <Bar dataKey="期末库存" fill="#10b981" radius={[3, 3, 0, 0]} maxBarSize={16} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          ) : <div className="v2u-empty-line">{stagesLoading ? '正在加载 MPS 库存平衡…' : '暂无 MPS 库存平衡明细（数据为 0 行）。'}</div>}
        </div>
      </div>

      {showStages ? (
        <div className="v2u-stage-drawer" data-testid="v2-plan-stage-drawer">
          <div className="v2u-stage-tabs" role="tablist" aria-label="四阶段明细">
            {STAGE_TABS.map((t) => (
              <button key={t.key} type="button" role="tab" aria-selected={stageTab === t.key} className={`v2u-stage-tab${stageTab === t.key ? ' is-active' : ''}`} onClick={() => setStageTab(t.key)} data-testid={`v2-plan-stage-tab-${t.key}`}>
                <strong>{t.label}</strong><span>{t.hint}</span>
              </button>
            ))}
          </div>
          {stagesLoading ? <div className="v2u-inline-loading" data-testid="v2-plan-stage-loading">正在加载四阶段明细…</div> : null}
          {stagesError ? <div className="v2u-inline-alert" data-testid="v2-plan-stage-error">四阶段明细加载失败：{stagesError}</div> : null}
          {!stagesLoading && !stagesError && stages ? <StageDetail stages={stages} tab={stageTab} /> : null}
          {!stagesLoading && !stagesError && !stages ? <div className="v2u-empty-line">暂无四阶段明细。</div> : null}
        </div>
      ) : null}
    </section>
  );
}
