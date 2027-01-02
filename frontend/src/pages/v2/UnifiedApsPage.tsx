import { Fragment, useEffect, useMemo, useState } from 'react';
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
import { apiGet, apiPost, isAbortError } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import {
  fmtInt,
  fmtNum,
  fmtPct,
  type V2SnapshotConfirmResult,
  type V2WorkOrderPackage,
} from '../../utils/v2Api';
import { useV2Planning } from '../../hooks/useV2Planning';
import { UnifiedPageHeader, UnifiedPageState } from '../../components/v2/UnifiedPageHeader';
import { V2FourStageDrawer } from '../../components/v2/V2FourStageDrawer';
import { V2PlanModeControls } from '../../components/v2/V2PlanModeControls';
import { downloadJsonPackage } from '../../components/v2/v2UiShared';
import { shortDate, stage4Of } from '../../components/v2/pages/v2PageUtils';

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
function weekdayOf(date: string): string {
  const d = new Date(`${date}T00:00:00Z`);
  return Number.isNaN(d.getTime()) ? '' : WEEKDAYS[d.getUTCDay()];
}

export default function UnifiedApsPage() {
  const { pushToast } = useAppContext();
  const { scope, scopeLoading, scopeError, ctx, stages, loading, error, reload, reloadScope } = useV2Planning();
  const s4 = stage4Of(stages);
  const [showStages, setShowStages] = useState(false);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [exportBusy, setExportBusy] = useState(false);
  const [snapshotId, setSnapshotId] = useState('');
  const [loadLine, setLoadLine] = useState('');

  useEffect(() => {
    setSnapshotId('');
    setShowStages(false);
    setLoadLine('');
  }, [scope?.tenantId, scope?.factoryCode]);

  const lines = useMemo(
    () => Object.values(s4?.by_line || {}).sort((a, b) => a.line_code.localeCompare(b.line_code)),
    [s4],
  );
  const dates = useMemo(() => {
    const set = new Set<string>();
    lines.forEach((line) => Object.keys(line.by_date || {}).forEach((d) => set.add(d)));
    return Array.from(set).sort();
  }, [lines]);

  useEffect(() => {
    if (!lines.length) { setLoadLine(''); return; }
    setLoadLine((prev) => (prev && lines.some((l) => l.line_code === prev) ? prev : lines[0].line_code));
  }, [lines]);

  const activeLine = lines.find((l) => l.line_code === loadLine) || lines[0] || null;

  const loadChartData = useMemo(() => {
    if (!activeLine) return [];
    return Object.values(activeLine.by_date || {}).sort((a, b) => a.calendar_date.localeCompare(b.calendar_date)).map((d) => ({
      date: d.calendar_date,
      负荷小时: Number(Number(d.load_hours || 0).toFixed(2)),
      净可用小时: Number(Number(d.net_available_hours || 0).toFixed(2)),
      负荷率: Number((Number(d.capacity_utilization_rate || 0) * 100).toFixed(1)),
      加班小时: Number(Number(d.overtime_hours || 0).toFixed(2)),
      换型分钟: Number(Number(d.changeover_minutes || 0).toFixed(1)),
    }));
  }, [activeLine]);

  const lineStats = useMemo(() => lines.map((line) => {
    const dayValues = Object.values(line.by_date || {});
    const totalLoad = dayValues.reduce((acc, d) => acc + Number(d.load_hours || 0), 0);
    const totalNet = dayValues.reduce((acc, d) => acc + Number(d.net_available_hours || 0), 0);
    const overtime = dayValues.reduce((acc, d) => acc + Number(d.overtime_hours || 0), 0);
    const changeover = dayValues.reduce((acc, d) => acc + Number(d.changeover_minutes || 0), 0);
    const woCount = dayValues.reduce((acc, d) => acc + (d.work_orders || []).length, 0);
    return {
      code: line.line_code,
      name: line.line_name,
      totalLoad,
      totalNet,
      util: totalNet > 0 ? totalLoad / totalNet : 0,
      overtime,
      changeover,
      woCount,
      output: Number(line.total_output_qty || 0),
    };
  }), [lines]);

  const activeStat = lineStats.find((s) => s.code === activeLine?.line_code) || null;
  const totalWoCount = lineStats.reduce((acc, s) => acc + s.woCount, 0);

  const handleConfirm = async () => {
    if (!scope) return;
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
      if (isAbortError(err)) return;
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
      pushToast('ok', `锁定快照已原样导出（${pkg.work_order_count ?? 0} 张标准工单）`);
    } catch (err) {
      if (isAbortError(err)) return;
      pushToast('err', err instanceof Error ? err.message : '标准工单包导出失败');
    } finally {
      setExportBusy(false);
    }
  };

  const hasData = Boolean(ctx && stages && lines.length > 0);
  const scopeLabel = scope ? `${scope.tenantId} · ${scope.factoryCode}` : scopeLoading ? '范围加载中…' : '未选择账套/工厂';
  const ganttCols = `150px repeat(${Math.max(dates.length, 1)}, minmax(72px, 1fr))`;

  return (
    <div className="v2p-page" data-page-id="aps" data-testid="v2p-aps">
      <UnifiedPageHeader
        eyebrow="高级排程 APS · 14 天产线排程与产能负荷"
        title="高级排程"
        description="标准四阶段求解结果直接驱动 14 天产线甘特图与负荷柱状图：每条工单、换型、加班与净可用工时全部来自 v2 确定性引擎。"
        scopeLabel={scopeLabel}
      />

      <div className="v2p-action-bar" data-testid="v2p-aps-action-bar">
        <V2PlanModeControls ctx={ctx} scope={scope} reload={reload} testPrefix="v2-plan" />
        <div className="v2p-action-group">
          <span className="v2p-action-label">四阶段</span>
          <button type="button" className="v2p-mini-btn" onClick={() => setShowStages((v) => !v)} disabled={!ctx} data-testid="v2-plan-toggle-stages">
            {showStages ? '收起四阶段明细' : '查看四阶段明细'}
          </button>
        </div>
        <div className="v2p-action-group">
          <span className="v2p-action-label">快照与导出</span>
          <button type="button" className="v2-btn v2-btn-primary" disabled={!ctx || confirmBusy} onClick={() => void handleConfirm()} data-testid="v2-plan-confirm">
            {confirmBusy ? '锁定中…' : '确认排程并锁定快照'}
          </button>
          <button type="button" className="v2-btn v2-btn-primary" disabled={!snapshotId || exportBusy} onClick={() => void handleExport()} data-testid="v2-plan-export">
            {exportBusy ? '导出中…' : '一键导出标准工单包（ERP/MES）'}
          </button>
          {snapshotId ? <span className="v2p-snapshot" data-testid="v2-plan-snapshot-id">快照已锁定：{snapshotId}</span> : null}
        </div>
      </div>

      {showStages ? <V2FourStageDrawer stages={stages} loading={loading} error={error} /> : null}

      <UnifiedPageState
        scopeLoading={scopeLoading}
        scopeError={scopeError}
        loading={loading}
        error={error}
        hasData={hasData}
        emptyText="当前账套暂无 APS 排程工单与产线日历数据。"
        onRetry={reload}
        onRetryScope={reloadScope}
      />

      {hasData ? (
        <>
          <section className="v2p-panel" data-testid="v2p-aps-gantt-panel">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">14 天产线排程甘特图（{fmtInt(dates.length)} 天 · {fmtInt(totalWoCount)} 张工单）</h2>
                <div className="v2p-panel-sub">按产线逐日展示真实工单条：工单号 / SKU / 数量与真实单位 / 换型标记；横向可滚动扫视全部产线</div>
              </div>
              <div className="v2p-dot-legend">
                <span><i className="v2p-dot" />常规工单</span>
                <span><i className="v2p-dot co" />含换型工单</span>
              </div>
            </div>
            <div className="v2p-gantt-wrap">
              <div className="v2p-gantt-grid" style={{ gridTemplateColumns: ganttCols }} data-testid="v2p-aps-gantt" role="table" aria-label="14 天产线排程甘特图">
                <div className="v2p-gantt-head">产线 / 日期</div>
                {dates.map((d) => (
                  <div className="v2p-gantt-head is-date" key={d} data-testid={`v2p-aps-date-${d}`}>
                    <strong>{shortDate(d)}</strong><span>{weekdayOf(d)}</span>
                  </div>
                ))}
                {lines.map((line) => {
                  const stat = lineStats.find((x) => x.code === line.line_code);
                  return (
                    <Fragment key={line.line_code}>
                      <div className="v2p-gantt-linecell" data-testid={`v2p-aps-line-${line.line_code}`}>
                        <strong>{line.line_code} · {line.line_name}</strong>
                        <span>负荷 {fmtNum(stat?.totalLoad ?? 0, 1)}h / 净可用 {fmtNum(stat?.totalNet ?? 0, 1)}h</span>
                        <span>利用率 {fmtPct(stat?.util ?? 0)} · {fmtInt(stat?.woCount ?? 0)} 张工单</span>
                      </div>
                      {dates.map((d) => {
                        const day = line.by_date?.[d];
                        const wos = day?.work_orders || [];
                        return (
                          <div className={`v2p-gantt-cell${wos.length ? '' : ' is-empty'}`} key={`${line.line_code}-${d}`} data-testid={`v2p-aps-cell-${line.line_code}-${d}`}>
                            {wos.map((wo) => {
                              const coMin = Number(wo.changeover_minutes || 0);
                              return (
                                <div className={`v2p-wo-chip${coMin > 0 ? ' is-co' : ''}`} key={`${wo.wo_no}-${wo.calendar_date || d}`} data-testid={`v2p-aps-wo-${wo.wo_no}`}>
                                  <strong>{wo.wo_no}</strong>
                                  <span>{wo.item_code}</span>
                                  <span>{fmtNum(wo.qty, 0)} {wo.base_uom || '单位'}</span>
                                  {coMin > 0 ? <span>换型 {fmtInt(coMin)} 分</span> : null}
                                </div>
                              );
                            })}
                          </div>
                        );
                      })}
                    </Fragment>
                  );
                })}
              </div>
            </div>
          </section>

          <section className="v2p-panel" data-testid="v2p-aps-load-panel">
            <div className="v2p-panel-head">
              <div>
                <h2 className="v2p-panel-title">产线每日负荷 vs 净可用工时</h2>
                <div className="v2p-panel-sub">点击右侧产线切换明细；悬停柱条查看当日负荷与净可用工时</div>
              </div>
              <div className="v2p-line-tabs" role="tablist" aria-label="选择负荷产线">
                {lineStats.map((s) => (
                  <button key={s.code} type="button" role="tab" aria-selected={s.code === activeLine?.line_code} className={`v2p-mini-btn${s.code === activeLine?.line_code ? ' active' : ''}`} onClick={() => setLoadLine(s.code)} data-testid={`v2p-aps-load-line-${s.code}`}>
                    {s.code} {s.name}
                  </button>
                ))}
              </div>
            </div>
            <div className="v2p-chart-box is-short" data-testid="v2p-aps-load-chart">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={loadChartData} margin={{ top: 8, right: 12, left: 2, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="date" tickFormatter={(v) => shortDate(String(v))} tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
                  <YAxis unit="h" tickLine={false} axisLine={false} width={46} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Legend wrapperStyle={{ fontSize: 11.5 }} />
                  <Bar dataKey="负荷小时" fill="#2563eb" radius={[4, 4, 0, 0]} maxBarSize={20} />
                  <Bar dataKey="净可用小时" fill="#93c5fd" radius={[4, 4, 0, 0]} maxBarSize={20} />
                </BarChart>
              </ResponsiveContainer>
            </div>
            {activeStat ? (
              <div className="v2p-action-group" style={{ marginTop: 8 }} data-testid="v2p-aps-line-summary">
                <span className="v2p-pill info">{activeStat.code} {activeStat.name}</span>
                <span className="v2p-pill">负荷率 {fmtPct(activeStat.util)}</span>
                <span className="v2p-pill">加班 {fmtNum(activeStat.overtime, 2)} h</span>
                <span className="v2p-pill">换型 {fmtInt(activeStat.changeover)} 分</span>
                <span className="v2p-pill">产出 {fmtNum(activeStat.output, 0)}</span>
                <span className="v2p-footnote">负荷 {fmtNum(activeStat.totalLoad, 1)}h / 净可用 {fmtNum(activeStat.totalNet, 1)}h</span>
              </div>
            ) : null}
          </section>
        </>
      ) : null}
    </div>
  );
}
