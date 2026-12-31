import { useState, type CSSProperties, type ReactNode } from 'react';
import { apiPost, fmtNum } from '../../api/client';
import type { ApsJob, DayLabel, LineLoad } from '../ApsInterventionModals';
import { LockIcon } from '../Icons';
import { TermTip } from '../TermTip';
import { SkuProfileDrawer } from '../common/SkuProfileDrawer';
import { DEFAULT_HORIZON_DAYS, QUICK_HORIZONS } from './apsHelpers';
import { ApsOrderRoutingGantt } from './ApsOrderRoutingGantt';
import { ApsProcessCapabilityMatrix } from './ApsProcessCapabilityMatrix';
import type { ApsOverviewV3, LiveRippleResult } from './apsTypes';

type GanttViewMode = 'resource' | 'order_routing' | 'process_matrix';

export interface ApsGanttShellProps {
  horizonDays: number;
  horizonDaysState: number;
  setHorizonDaysState: (val: number) => void;
  freezeDays: number;
  freezePct: number;
  groupByProcess: boolean;
  setGroupByProcess: (fn: (v: boolean) => boolean) => void;
  draggingMoId: string | null;
  liveRipple: LiveRippleResult | null;
  draggedJobObj: ApsJob | null;
  dragCompatRates: Map<string, number>;
  ganttFocusMode: boolean;
  setGanttFocusMode: (fn: (v: boolean) => boolean) => void;
  allJobs: ApsJob[];
  firmPlannedBusy: boolean;
  setFirmPlannedBusy: (val: boolean) => void;
  opBusy: boolean;
  factory: string;
  currentUserDisplayName?: string;
  uom: string;
  pushToast: (kind: 'ok' | 'err' | 'info' | 'warn', msg: string) => void;
  refreshAll: () => void;
  blockingRiskPoolCount: number;
  watchPoolCount: number;
  aiRecommendationsCount: number;
  setPoolOpen: (open: boolean) => void;
  setAiRecsOpen: (open: boolean) => void;
  onlyAbnormal: boolean;
  setOnlyAbnormal: (val: boolean) => void;
  lineFocusFilter: string;
  setLineFocusFilter: (val: string) => void;
  search: string;
  setSearch: (val: string) => void;
  ganttZoom: 'day' | 'shift' | 'hour';
  setGanttZoom: (zoom: 'day' | 'shift' | 'hour') => void;
  applyQuickHorizon: (days: number) => void;
  dragSnapStep: 'free' | '30m' | '1h' | 'snap_prev';
  setDragSnapStep: (step: 'free' | '30m' | '1h' | 'snap_prev') => void;
  shiftGanttStart: (deltaDays: number) => void;
  ganttStart: string;
  setGanttStart: (val: string) => void;
  ganttEnd: string;
  setGanttEnd: (val: string) => void;
  effectiveData: ApsOverviewV3 | null;
  handleDateRangeChange: (start: string, end: string) => void;
  dayLabels: DayLabel[];
  expandedLinesSize: number;
  lines: LineLoad[];
  toggleExpandAll: () => void;
  changeoverLabel: string;
  factoryLabel: (code?: string) => string;
  selectedMoId?: string | null;
  onSelectMo?: (moId: string) => void;
  focusSkuRequest?: string;
  onClearFocusSkuRequest?: () => void;
  canUndo?: boolean;
  undoCount?: number;
  lastUndoLabel?: string;
  onUndo?: () => void;
  freezeDragNotice?: { reason: string; actionPath: string; moId?: string } | null;
  onDismissFreezeDragNotice?: () => void;
  onOpenFreezeConfig?: () => void;
  children: ReactNode;
}

export function ApsGanttShell({
  horizonDays,
  horizonDaysState,
  setHorizonDaysState,
  freezeDays,
  freezePct,
  groupByProcess,
  setGroupByProcess,
  draggingMoId,
  liveRipple,
  draggedJobObj,
  dragCompatRates,
  ganttFocusMode,
  setGanttFocusMode,
  allJobs,
  firmPlannedBusy,
  setFirmPlannedBusy,
  opBusy,
  factory,
  currentUserDisplayName,
  uom,
  pushToast,
  refreshAll,
  blockingRiskPoolCount,
  watchPoolCount,
  aiRecommendationsCount,
  setPoolOpen,
  setAiRecsOpen,
  onlyAbnormal,
  setOnlyAbnormal,
  lineFocusFilter,
  setLineFocusFilter,
  search,
  setSearch,
  ganttZoom,
  setGanttZoom,
  applyQuickHorizon,
  dragSnapStep,
  setDragSnapStep,
  shiftGanttStart,
  ganttStart,
  setGanttStart,
  ganttEnd,
  setGanttEnd,
  effectiveData,
  handleDateRangeChange,
  dayLabels,
  expandedLinesSize,
  lines,
  toggleExpandAll,
  changeoverLabel,
  factoryLabel,
  selectedMoId = null,
  onSelectMo,
  focusSkuRequest = '',
  onClearFocusSkuRequest,
  canUndo = false,
  undoCount = 0,
  lastUndoLabel = '',
  onUndo,
  freezeDragNotice = null,
  onDismissFreezeDragNotice,
  onOpenFreezeConfig,
  children,
}: ApsGanttShellProps) {
  const plannedIds = allJobs
    .filter((j) => j.order_type === 'planned_forecast' || String(j.mo_id).startsWith('PL-'))
    .map((j) => String(j.mo_id));

  const [showLegend, setShowLegend] = useState(false);
  const [viewMode, setViewMode] = useState<GanttViewMode>('resource');
  const [focusSkuId, setFocusSkuId] = useState<string>('');
  const [profileSkuId, setProfileSkuId] = useState<string>('');
  const [orderFilterReq, setOrderFilterReq] = useState<{ mode: 'all' | 'multi_op' | 'multi_bom' | 'vtype_div'; seq: number }>({ mode: 'all', seq: 0 });
  const fjspNet = effectiveData?.fjsp_network;
  const effFocusSku = focusSkuRequest || focusSkuId;
  const linkedMos = selectedMoId && fjspNet?.mo_network_map ? (fjspNet.mo_network_map[selectedMoId] ?? []) : [];
  const jumpToOrderSku = (skuId: string) => {
    setFocusSkuId(skuId);
    setViewMode('order_routing');
  };

  return (
    <div className="card v3-gantt-card">
      <div className="v3-gantt-head v149-gantt-head">
        <div className="v149-gantt-head-top v1417-gantt-head-top">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <h3
              style={{ margin: 0, fontSize: 14 }}
              title="每条产线为连续时间轨道 · 支持自由落点保留工序间休息/缓冲空档（08:00–20:00）· 拖拽时实时显示时刻与前单间距"
            >
              {horizonDays} 天排程甘特图
            </h3>
            <button
              type="button"
              className={`btn btn-xs ${groupByProcess ? 'btn-primary' : 'btn-soft'}`}
              data-aps-group-process="1"
              onClick={() => setGroupByProcess((v) => !v)}
              title="按工艺族分组展示，使 L2/L7、L4/L9 等兼容姐妹线紧挨在一起，跨线拖拽更直观"
            >
              {groupByProcess ? '⊞ 已按工艺族分组' : '☰ 按工艺族分组'}
            </button>
            {draggingMoId && liveRipple && draggedJobObj && liveRipple.lineCode !== draggedJobObj.line_code && (() => {
              const origR = Number(draggedJobObj.net_rate || 100);
              const newR = dragCompatRates.get(liveRipple.lineCode) || origR;
              const origH = Number(draggedJobObj.plan_hours || 0);
              const newH = newR > 0 ? Number((Number(draggedJobObj.plan_qty || 0) / newR).toFixed(1)) : origH;
              const dh = Number((newH - origH).toFixed(1));
              return (
                <span className="v153-drag-preview-pill" data-aps-drag-preview="1">
                  跨线预览：{draggedJobObj.line_code} ({origH.toFixed(1)}h) → {liveRipple.lineCode} ({newH.toFixed(1)}h · {dh >= 0 ? '+' : ''}{dh}h)
                </span>
              );
            })()}
            <button
              type="button"
              className={`btn btn-xs ${ganttFocusMode ? 'btn-primary' : 'btn-soft'}`}
              data-aps-focus-toggle="1"
              onClick={() => setGanttFocusMode((v) => !v)}
              title={ganttFocusMode ? '恢复顶部工具栏与 KPI 指标带' : '隐藏顶部工具栏与指标带，最大化甘特图可视高度'}
            >
              {ganttFocusMode ? '✕ 退出专注' : '⛶ 专注甘特图'}
            </button>
            {onUndo && (
              <button
                type="button"
                className="btn btn-xs"
                data-gantt-undo-btn="1"
                disabled={!canUndo || opBusy}
                style={
                  canUndo && !opBusy
                    ? { background: '#f59e0b', borderColor: '#d97706', color: '#0f172a', fontWeight: 700 }
                    : undefined
                }
                onClick={onUndo}
                title={canUndo ? `撤销上一步：${lastUndoLabel || '最近操作'}（快捷键 Ctrl+Z）` : '拖动或调整工单后可在此一键撤销'}
              >
                {`↩ 撤销${typeof undoCount === 'number' && undoCount > 0 ? ` (${undoCount})` : ''}`}
              </button>
            )}
            {plannedIds.length > 0 && (
              <button
                type="button"
                className="btn btn-xs btn-primary"
                data-aps-firm-planned="1"
                disabled={firmPlannedBusy || opBusy}
                onClick={async () => {
                  setFirmPlannedBusy(true);
                  try {
                    const res = await apiPost<{ firmed_count: number; skipped_existing: number; total_firmed_qty: number }>(
                      '/aps/planned-orders/firm',
                      { mo_ids: plannedIds, factory: factory || 'all', horizon_days: horizonDays, actor: currentUserDisplayName || '排程主管' },
                    );
                    pushToast('ok', `已将 ${res.firmed_count} 笔预排单下发为正式工单（合计 ${fmtNum(res.total_firmed_qty, 0)} ${uom}${res.skipped_existing > 0 ? `，跳过已存在 ${res.skipped_existing} 笔` : ''}）`);
                    refreshAll();
                  } catch (e: unknown) {
                    pushToast('err', `下发预排转工单失败：${e instanceof Error ? e.message : '未知错误'}`);
                  } finally {
                    setFirmPlannedBusy(false);
                  }
                }}
                title="将当前视图内的月度预测滚动预排单（PL-*）一键确认下发为正式工单（MO-*）"
              >
                {firmPlannedBusy ? '下发中…' : `✓ 下发预排转工单 (${plannedIds.length})`}
              </button>
            )}
          </div>
          <div className="v149-gantt-head-right">
            <button
              type="button"
              className="btn btn-xs v3-insight-trigger is-risk"
              data-open-pool="1"
              onClick={() => setPoolOpen(true)}
              title="打开待排产与异常工单池：阻塞风险（与顶部交付风险同源）及部分齐套/QMS 关注单"
            >
              ⚠ 异常池 <b className="tnum">{blockingRiskPoolCount}</b>
              {watchPoolCount > 0 && <span style={{ opacity: 0.78, fontWeight: 500, marginLeft: 4 }}>· 关注 {watchPoolCount}</span>}
            </button>
            <button
              type="button"
              className="btn btn-xs v3-insight-trigger is-ai"
              data-open-ai-recs="1"
              onClick={() => setAiRecsOpen(true)}
              title="打开 AI 智能排程调度推荐：瓶颈加班、换线/CIP 聚团与替代料解锁"
            >
              ✦ AI 建议 <b className="tnum">{aiRecommendationsCount}</b>
            </button>
            <label className="sop-risk-check">
              <input type="checkbox" checked={onlyAbnormal} onChange={(e) => setOnlyAbnormal(e.target.checked)} />
              仅看异常
            </label>
            {lineFocusFilter !== 'all' && (
              <button
                type="button"
                className="pill pill-info"
                style={{ cursor: 'pointer', border: 'none' }}
                onClick={() => setLineFocusFilter('all')}
                title="点击清除精确产线筛选"
              >
                产线: {lineFocusFilter} ×
              </button>
            )}
            {(search || onlyAbnormal || lineFocusFilter !== 'all') && (
              <button
                type="button"
                className="btn btn-xs btn-soft"
                data-aps-reset-filter="1"
                onClick={() => {
                  setSearch('');
                  setOnlyAbnormal(false);
                  setLineFocusFilter('all');
                }}
              >
                重置筛选
              </button>
            )}
            <input
              className="text-input v3-queue-search"
              placeholder="搜工单号 / SKU / 产线"
              title="搜工单号 / SKU / 产线"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
        </div>
        <div className="v149-gantt-head-controls">
          <div className="v149-gantt-head-left">
            <span className="v149-snap-label">缩放</span>
            <div className="seg-group" data-gantt-zoom="1" title="甘特图时间缩放：天 / 班次（2小时刻度）/ 小时（1小时刻度）">
              {(['day', 'shift', 'hour'] as const).map((z) => (
                <button key={z} type="button" className={`seg-btn ${ganttZoom === z ? 'active' : ''}`} onClick={() => setGanttZoom(z)} data-gantt-zoom-btn={z}>
                  {z === 'day' ? '天' : z === 'shift' ? '班次' : '小时'}
                </button>
              ))}
            </div>
            <span className="v149-snap-label">视界</span>
            <div className="seg-group" data-gantt-horizon-presets="1" title="快捷排程视界天数">
              {QUICK_HORIZONS.map((d) => (
                <button
                  key={d}
                  type="button"
                  className={`seg-btn ${horizonDays === d && !ganttEnd ? 'active' : ''}`}
                  onClick={() => applyQuickHorizon(d)}
                  data-horizon-btn={d}
                >
                  {d}天
                </button>
              ))}
            </div>
            <span className="v149-snap-label">拖拽落点</span>
            <div className="seg-group" data-gantt-snap-mode="1" title="控制拖拽放手时的对齐方式：自由15分可精确保留工序间1小时休息间隔；紧贴前单则自动衔接上一工单末尾">
              {([
                ['free', '自由15分'],
                ['30m', '30分'],
                ['1h', '1小时'],
                ['snap_prev', '紧贴前单'],
              ] as const).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  className={`seg-btn ${dragSnapStep === key ? 'active' : ''}`}
                  onClick={() => setDragSnapStep(key)}
                  data-snap-btn={key}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          <div className="v149-gantt-head-right">
            <div className="v3-gantt-cal" data-gantt-calendar="1">
              <button type="button" className="btn btn-xs" onClick={() => shiftGanttStart(-7)} data-gantt-pan="prev">◀ 前7天</button>
              <input
                type="date"
                className="text-input v3-date-input"
                aria-label="甘特起始日"
                value={ganttStart || effectiveData?.start_date || ''}
                onChange={(e) => handleDateRangeChange(e.target.value, ganttEnd)}
                data-gantt-start-input="1"
              />
              <span className="sub-text" style={{ margin: '0 2px' }}>~</span>
              <input
                type="date"
                className="text-input v3-date-input"
                aria-label="甘特截止日"
                value={ganttEnd || effectiveData?.end_date || dayLabels[dayLabels.length - 1]?.date || ''}
                onChange={(e) => handleDateRangeChange(ganttStart || effectiveData?.start_date || '', e.target.value)}
                data-gantt-end-input="1"
              />
              <button type="button" className="btn btn-xs" onClick={() => shiftGanttStart(7)} data-gantt-pan="next">后7天 ▶</button>
              {(ganttStart || ganttEnd || horizonDaysState !== DEFAULT_HORIZON_DAYS) && (
                <button
                  type="button"
                  className="btn btn-xs btn-soft"
                  onClick={() => { setGanttStart(''); setGanttEnd(''); setHorizonDaysState(DEFAULT_HORIZON_DAYS); }}
                >
                  回基准周
                </button>
              )}
            </div>
            <button type="button" className="btn btn-xs btn-soft" data-expand-all-btn="1" onClick={toggleExpandAll}>
              {expandedLinesSize >= lines.length && lines.length > 0 ? '全部收起 ▴' : '展开全部 SKU ▾'}
            </button>
          </div>
        </div>
      </div>

      {/* 三视图切换器 + 跨产线订单网络追踪条 */}
      <div className="v3-gantt-view-bar">
        <div className="seg-group v3-gantt-view-tabs" data-aps-view-tabs="1">
          <button type="button" className={`seg-btn ${viewMode === 'resource' ? 'active' : ''}`} data-aps-view-tab="resource" onClick={() => setViewMode('resource')}>
            产线资源视图
          </button>
          <button type="button" className={`seg-btn ${viewMode === 'order_routing' ? 'active' : ''}`} data-aps-view-tab="order_routing" onClick={() => setViewMode('order_routing')}>
            订单 / BOM 工序视图{fjspNet ? ` (${fjspNet.summary.multi_op_sku_count})` : ''}
          </button>
          <button type="button" className={`seg-btn ${viewMode === 'process_matrix' ? 'active' : ''}`} data-aps-view-tab="process_matrix" onClick={() => setViewMode('process_matrix')}>
            工艺能力矩阵{fjspNet ? ` (${fjspNet.summary.work_center_count})` : ''}
          </button>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <button
            type="button"
            className={`btn btn-xs ${viewMode === 'order_routing' && orderFilterReq.mode === 'vtype_div' ? 'btn-primary' : 'btn-soft'}`}
            data-aps-quick-va="1"
            onClick={() => {
              setFocusSkuId('');
              setViewMode('order_routing');
              setOrderFilterReq((p) => ({ mode: 'vtype_div', seq: p.seq + 1 }));
            }}
            title="直达 V 型共前道分流与 A 型合流汇聚组"
          >
            🔀 V/A 分流汇聚 (V:{fjspNet?.divergent_groups?.length ?? 0} · A:{fjspNet?.convergent_groups?.length ?? 0})
          </button>
          <button
            type="button"
            className="btn btn-xs btn-soft"
            data-aps-quick-sku-profile="1"
            onClick={() => {
              const selJob = selectedMoId ? allJobs.find((j) => j.mo_id === selectedMoId) : null;
              const targetSku = selJob?.sku_id || effFocusSku || allJobs[0]?.sku_id || '';
              if (targetSku) setProfileSkuId(targetSku);
              else pushToast('info', '当前暂无可查看的商品画像');
            }}
            title="一键打开当前选中工单或主排商品的商品画像与工艺路线"
          >
            📦 商品画像与工艺
          </button>
          {viewMode === 'resource' && (
            <button type="button" className="btn btn-xs btn-ghost" data-aps-legend-toggle="1" onClick={() => setShowLegend((v) => !v)}>
              {showLegend ? '▾ 收起色块图例' : '? 展开 11 色图例说明'}
            </button>
          )}
        </div>
      </div>
      {freezeDragNotice && (
        <div
          className="v3-network-trace-banner"
          data-freeze-drag-banner="1"
          style={{ background: '#fffbeb', borderColor: '#fcd34d', color: '#92400e', marginBottom: 6 }}
        >
          <span>
            <strong>🔒 冻结区拖拽已拦截：</strong>{freezeDragNotice.reason} · <em>{freezeDragNotice.actionPath}</em>
          </span>
          <div style={{ display: 'flex', gap: 6, flexShrink: 0 }}>
            {freezeDragNotice.moId && onSelectMo && (
              <button
                type="button"
                className="btn btn-xs btn-primary"
                data-freeze-open-mo="1"
                onClick={() => { onSelectMo(freezeDragNotice.moId!); onDismissFreezeDragNotice?.(); }}
              >
                打开工单授权解冻
              </button>
            )}
            {onOpenFreezeConfig && (
              <button
                type="button"
                className="btn btn-xs btn-soft"
                data-freeze-open-cfg="1"
                onClick={() => { onOpenFreezeConfig(); onDismissFreezeDragNotice?.(); }}
              >
                去配置冻结规则
              </button>
            )}
            <button type="button" className="btn btn-xs btn-ghost" onClick={onDismissFreezeDragNotice}>知道了</button>
          </div>
        </div>
      )}
      {linkedMos.length > 0 && selectedMoId && (
        <div className="v3-network-trace-banner" data-network-trace-banner="1">
          <span>
            🔗 已高亮 <strong>{selectedMoId}</strong> 关联的 <strong>{linkedMos.length}</strong> 张跨线 / 同 SKU / BOM 上下游工单：{linkedMos.slice(0, 6).join('、')}{linkedMos.length > 6 ? '…' : ''}
          </span>
          {fjspNet && (
            <button
              type="button"
              className="btn btn-xs btn-soft"
              onClick={() => {
                const hit = allJobs.find((j) => j.mo_id === selectedMoId);
                if (hit) jumpToOrderSku(hit.sku_id);
                else setViewMode('order_routing');
              }}
            >
              在订单/BOM工序视图查看完整链路 →
            </button>
          )}
        </div>
      )}
      {viewMode === 'resource' && showLegend && <div className="v3-gantt-legend">
        <span><i className="v3-lg is-locked" />冻结锁定 (D1–D{freezeDays} 禁拖拽)</span>
        <span><i className="v3-lg is-normal" />正常排产（可拖拽换日/换线）</span>
        <span><i className="v3-lg is-late" />预计延期</span>
        <span><i className="v3-lg is-overflow" />产能溢出（排不下）</span>
        <span><i className="v3-lg is-shortage" />缺料拦截</span>
        <span><i className="v3-lg is-cip" />换线 / <TermTip term="CIP" label={changeoverLabel} /></span>
        <span><i className="v3-lg is-maint" />检修 / 故障（<TermTip term="MTTR" label="MTTR" /> · 点击删改）</span>
        <span><TermTip term="QMS" label="QMS" /> 隔离 / <TermTip term="WIP" label="WIP" /> 报工</span>
        <span className="v3-lg-pill is-overload">红格 = 当日多 SKU 耗能超上限</span>
      </div>}

      {viewMode === 'process_matrix' ? (
        fjspNet ? (
          <ApsProcessCapabilityMatrix
            network={fjspNet}
            lines={lines}
            uom={uom}
            onJumpToSku={jumpToOrderSku}
          />
        ) : (
          <div className="empty-state" style={{ padding: 24 }}>暂无工艺能力矩阵数据，请先重新求解排程。</div>
        )
      ) : (
      <div
        className={`v3-gantt-wrap zoom-${ganttZoom} ${horizonDays > 21 ? 'is-wide-horizon' : ''} ${draggingMoId ? 'is-dragging-active is-pointer-dragging' : ''}`}
        data-gantt-zoom-level={ganttZoom}
        style={{ '--gantt-canvas-w': ganttZoom === 'hour' ? `${Math.max(1200, horizonDays * 210)}px` : ganttZoom === 'shift' ? `${Math.max(1080, horizonDays * 130)}px` : '100%' } as CSSProperties}
      >
        {/* 分区横幅：硬冻结区 vs 弹性排程区 */}
        <div className="v3-gantt-zone-row">
          <div className="v3-gantt-lane-col">{viewMode === 'order_routing' ? 'SKU / BOM / 工序与资源' : '产线 ▸ SKU 与负荷'}</div>
          <div className="v3-gantt-zone-track">
            {freezePct > 0 && (
              <div className="v3-zone-frozen" style={{ width: `${Math.min(100, freezePct)}%` }}>
                <LockIcon size={11} /> 硬冻结区 (D1–D{Math.min(freezeDays, horizonDays)} · 防误触锁定)
              </div>
            )}
            {freezePct < 100 && (
              <div className="v3-zone-flex" style={{ width: `${Math.max(0, 100 - freezePct)}%` }}>
                {viewMode === 'order_routing'
                  ? `弹性排程区 (D${freezeDays + 1}–D${horizonDays} · 真实时间轴对齐工序与转移批搭接)`
                  : `弹性排程区 (D${freezeDays + 1}–D${horizonDays} · 拖拽换日/跨产线 · 点击日负荷格调白/晚班)`}
              </div>
            )}
          </div>
        </div>

        {/* 14 天日期表头 */}
        <div className="v3-gantt-days-row">
          <div className="v3-gantt-lane-col is-sub">{Array.from(new Set(lines.map((l) => factoryLabel(l.factory_code)))).join(' / ') || '全厂产线'}（{lines.length} 线）</div>
          <div className="v3-gantt-days-grid" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
            {dayLabels.map((d, idx) => (
              <div
                key={d.date}
                className={`v3-gantt-day-cell ${idx < freezeDays ? 'is-frozen-day' : ''} ${d.is_weekend ? 'is-wknd' : ''}`}
              >
                <strong>D{idx + 1}{(idx === 0 || (idx > 0 && d.date.slice(0, 4) !== dayLabels[idx - 1].date.slice(0, 4))) ? <em style={{ marginLeft: 3, fontSize: 10.5, fontStyle: 'normal', color: '#1d4ed8', background: '#eff6ff', padding: '0 3px', borderRadius: 3 }}>{d.date.slice(0, 4)}</em> : null}</strong>
                <span>{d.date.slice(5).replace('-', '/')}</span>
                {ganttZoom === 'shift' && (
                  <em className="v3-zoom-sub is-shift">
                    <span title="白班 08:00–20:00 (12h)">白班</span>
                    <span title="晚班 20:00–次日08:00 (12h)">晚班</span>
                  </em>
                )}
                {ganttZoom === 'hour' && (
                  <em className="v3-zoom-sub is-hour">
                    <span>08</span><span>10</span><span>12</span><span>14</span><span>16</span><span>18</span><span>20</span>
                  </em>
                )}
              </div>
            ))}
          </div>
        </div>

        {viewMode === 'order_routing' ? (
          fjspNet ? (
            <ApsOrderRoutingGantt
              network={fjspNet}
              dayLabels={dayLabels}
              horizonDays={horizonDays}
              freezeDays={freezeDays}
              uom={uom}
              focusSkuId={effFocusSku}
              selectedMoId={selectedMoId}
              onSelectMo={(moId) => onSelectMo?.(moId)}
              onClearFocusSku={() => { setFocusSkuId(''); onClearFocusSkuRequest?.(); }}
              onOpenSkuProfile={(sid) => setProfileSkuId(sid)}
              requestedFilterMode={orderFilterReq.mode}
              filterRequestSeq={orderFilterReq.seq}
            />
          ) : (
            <div className="empty-state" style={{ padding: 24 }}>暂无订单/BOM 工序网络数据。</div>
          )
        ) : (
          children
        )}
      </div>
      )}
      <SkuProfileDrawer open={Boolean(profileSkuId)} skuId={profileSkuId} onClose={() => setProfileSkuId('')} onSaved={refreshAll} onSwitchSku={(sid) => setProfileSkuId(sid)} />
    </div>
  );
}
