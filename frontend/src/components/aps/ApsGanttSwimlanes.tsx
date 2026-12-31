import { memo, useMemo, useState, type ReactNode } from 'react';
import { getLoadSeverity } from '../../utils/loadSeverity';
import { ApsLineLoadOverview } from '../charts/ApsLineLoadOverview';
import { fmtNum } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import type { ApsJob, DailyCalendarCell, DayLabel, LineLoad, TimelineBlock } from '../ApsInterventionModals';
import { RichHoverCard, type RichHoverContent } from '../RichHoverCard';
import { layoutLaneItems, shiftShortLabel } from './apsHelpers';
import type { SkuLineRowMeta } from './apsInterventionTypes';
import type { FjspRoutingNetwork, PlacedBlock } from './apsTypes';

export interface ApsGanttSwimlanesProps {
  linesOrderedForGantt: LineLoad[];
  visibleJobs: ApsJob[];
  horizonDays: number;
  freezeDays: number;
  cleaningBlocks: TimelineBlock[];
  maintBlocks: TimelineBlock[];
  expandedLines: Set<string>;
  skuRowsByLine: Record<string, SkuLineRowMeta[]>;
  dailyCalMatrix: Record<string, DailyCalendarCell[]>;
  groupByProcess: boolean;
  dragCompatRates: Map<string, number>;
  draggedJobObj: ApsJob | null;
  dayLabels: DayLabel[];
  uom: string;
  rateUom: string;
  toggleExpandLine: (lineCode: string) => void;
  setShiftModalTarget: (target: { lineCode: string; lineName: string; cell: DailyCalendarCell } | null) => void;
  setParallelAddLine: (target: { lineCode: string; lineName: string } | null) => void;
  setRateModalTarget: (target: { skuId: string; skuName: string; lineCode: string; lineName: string; currentRate: number } | null) => void;
  ensureEditableAndRun: (actionLabel: string, fn: () => void) => Promise<void>;
  fjspNetwork?: FjspRoutingNetwork;
  highlightLineCode?: string;
  onInspectSkuRouting?: (skuId: string) => void;
  renderTrackBlocks: (
    blocks: PlacedBlock[],
    lineCode: string,
    trackHeight: number,
    hpd?: number,
    totalAxisH?: number,
    _trackJobs?: ApsJob[],
    lineMaints?: TimelineBlock[],
  ) => ReactNode;
}

export const ApsGanttSwimlanes = memo(function ApsGanttSwimlanes({
  linesOrderedForGantt,
  visibleJobs,
  horizonDays,
  freezeDays,
  cleaningBlocks,
  maintBlocks,
  expandedLines,
  skuRowsByLine,
  dailyCalMatrix,
  groupByProcess,
  dragCompatRates,
  draggedJobObj,
  dayLabels,
  uom,
  rateUom,
  toggleExpandLine,
  setShiftModalTarget,
  setParallelAddLine,
  setRateModalTarget,
  ensureEditableAndRun,
  fjspNetwork,
  highlightLineCode = '',
  onInspectSkuRouting,
  renderTrackBlocks,
}: ApsGanttSwimlanesProps) {
  const { platformCaps } = useAppContext();
  const isFoodPack = (platformCaps?.active_pack_id || 'fmcg_food') === 'fmcg_food';
  const [pinnedLines, setPinnedLines] = useState<Set<string>>(() => new Set());
  const [clickedHighlightLine, setClickedHighlightLine] = useState<string>('');
  const activeHighlightLine = clickedHighlightLine || highlightLineCode;
  const togglePinLine = (code: string) => setPinnedLines((prev) => {
    const next = new Set(prev);
    if (next.has(code)) next.delete(code);
    else next.add(code);
    return next;
  });
  const sortedLinesWithPins = useMemo(() => {
    if (pinnedLines.size === 0) return linesOrderedForGantt;
    return [...linesOrderedForGantt].sort((a, b) => Number(pinnedLines.has(b.line_code)) - Number(pinnedLines.has(a.line_code)));
  }, [linesOrderedForGantt, pinnedLines]);
  const jobsByLine = useMemo(() => {
    const map = new Map<string, ApsJob[]>();
    for (const j of visibleJobs) {
      if (j.axis_start_hour === null || j.status === '缺料待排' || j.status === '排不下') continue;
      const arr = map.get(j.line_code);
      if (arr) arr.push(j);
      else map.set(j.line_code, [j]);
    }
    return map;
  }, [visibleJobs]);
  const cipsByLine = useMemo(() => {
    const map = new Map<string, TimelineBlock[]>();
    for (const b of cleaningBlocks) {
      const arr = map.get(b.line_code);
      if (arr) arr.push(b);
      else map.set(b.line_code, [b]);
    }
    return map;
  }, [cleaningBlocks]);
  const maintsByLine = useMemo(() => {
    const map = new Map<string, TimelineBlock[]>();
    for (const b of maintBlocks) {
      const arr = map.get(b.line_code);
      if (arr) arr.push(b);
      else map.set(b.line_code, [b]);
    }
    return map;
  }, [maintBlocks]);

  return (
    <>
      <ApsLineLoadOverview
        lines={linesOrderedForGantt.map((l) => ({ line_code: l.line_code, line_name: l.line_name, load_pct: l.load_pct, job_count: l.job_count }))}
        onSelectLine={(code) => {
          setClickedHighlightLine(code);
          const el = document.querySelector<HTMLElement>(`[data-line="${code}"], [data-line-group="${code}"]`);
          el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
          window.setTimeout(() => setClickedHighlightLine((cur) => (cur === code ? '' : cur)), 3600);
        }}
        defaultExpanded={false}
      />
      {sortedLinesWithPins.map((line, lineIdx) => {
        const lineJobs = jobsByLine.get(line.line_code) ?? [];
        const hpd = lineJobs[0]?.axis_hours_per_day || 12;
        const totalAxisH = horizonDays * hpd;
        const lineCips = cipsByLine.get(line.line_code) ?? [];
        const lineMaints = maintsByLine.get(line.line_code) ?? [];
        const layout = layoutLaneItems(lineJobs, lineCips, lineMaints, totalAxisH, 46);
        const isExpanded = expandedLines.has(line.line_code);
        const skuRows = skuRowsByLine[line.line_code] ?? [];
        const dayCells = dailyCalMatrix[line.line_code] ?? [];
        const lineHasOverload = dayCells.some((c) => c.is_overloaded);
        const curFam = groupByProcess ? String(line.primary_process_name || line.category || '综合工艺') : '';
        const prevFam = (groupByProcess && lineIdx > 0) ? String(sortedLinesWithPins[lineIdx - 1].primary_process_name || sortedLinesWithPins[lineIdx - 1].category || '综合工艺') : '';
        const showProcHeader = groupByProcess && (lineIdx === 0 || curFam !== prevFam);
        const extraProcs = (line.supported_processes && line.supported_processes.length > 1) ? line.supported_processes.slice(1) : [];
        const compatRate = dragCompatRates.get(line.line_code);
        const isDragOther = Boolean(draggedJobObj && line.line_code !== draggedJobObj.line_code);
        const dragLaneCls = isDragOther ? (compatRate ? 'is-drag-compatible' : 'is-drag-incompatible') : '';

        return (
          <div key={line.line_code} className="v3-gantt-line-group" data-line-group={line.line_code}>
            {showProcHeader && (() => {
              const wcMeta = fjspNetwork?.work_centers.find(
                (wc) => wc.process_code === line.primary_process_code || wc.process_name === curFam,
              );
              return (
                <div className="v153-gantt-proc-header" data-proc-group-header={curFam}>
                  <span>
                    ⊞ 工作中心：{curFam}
                    {wcMeta ? ` · ${wcMeta.line_count} 条兼容产线 · ${wcMeta.sku_count} 个 SKU 共用 · 负荷 ${wcMeta.avg_load_pct}%` : ''}
                  </span>
                </div>
              );
            })()}
            <div className={`v3-gantt-lane ${lineHasOverload ? 'is-line-overloaded' : ''} ${dragLaneCls} ${activeHighlightLine === line.line_code ? 'is-line-highlighted' : ''}`} data-line={line.line_code} data-line-highlighted={activeHighlightLine === line.line_code ? '1' : '0'}>
              <div className="v3-gantt-lane-col is-line">
                <div className="v3-lane-name">
                  <button
                    type="button"
                    className="v3-line-expand-btn"
                    data-expand-line={line.line_code}
                    title={isExpanded ? '收起 SKU 子行' : `展开查看 ${skuRows.length} 个独立 SKU 子行`}
                    onClick={() => toggleExpandLine(line.line_code)}
                  >
                    {isExpanded ? '▾' : '▸'}
                  </button>
                  <strong className="v3-line-title" title={line.line_name}>{line.line_name}</strong>
                  {extraProcs.length > 0 && (
                    <span
                      className="pill pill-neutral"
                      style={{ fontSize: 10, padding: '0 4px', whiteSpace: 'nowrap' }}
                      title={`支持多工艺：${(line.supported_processes || []).join(' / ')}`}
                    >
                      兼{extraProcs.length}
                    </span>
                  )}
                  <span className={`tnum ${line.load_pct >= 90 || lineHasOverload ? 'is-risk-txt' : ''}`} title={line.load_denominator_label || '产线负荷率'}>{line.load_pct}%</span>
                  {typeof line.oee_pct === 'number' && (
                    <span data-line-oee-badge="1" title={line.load_denominator_label || `OEE ${line.oee_pct}%`} style={{ fontSize: 10, padding: '1px 4px', borderRadius: 4, background: '#f1f5f9', color: '#475569', marginLeft: 4 }}>
                      OEE {line.oee_pct}%
                    </span>
                  )}
                  <button
                    type="button"
                    className={`v3-lane-pin-icon ${pinnedLines.has(line.line_code) ? 'is-pinned' : ''}`}
                    data-pin-line={line.line_code}
                    aria-label={pinnedLines.has(line.line_code) ? `取消置顶 ${line.line_name}` : `置顶 ${line.line_name}`}
                    title={pinnedLines.has(line.line_code) ? '取消置顶此产线' : '置顶此产线以便跨线对比空档'}
                    onClick={() => togglePinLine(line.line_code)}
                  >
                    {pinnedLines.has(line.line_code) ? '★' : '☆'}
                  </button>
                </div>
                {isDragOther && compatRate && draggedJobObj && (
                  <span className="v153-compat-badge">
                    ✓ 可转 · {compatRate.toFixed(0)}{uom}/h ({(Number(draggedJobObj.plan_qty || 0) / compatRate).toFixed(1)}h)
                  </span>
                )}
                <div className="v3-wh-sat-track">
                  <div
                    className="v3-wh-sat-fill"
                    style={{
                      width: `${Math.min(100, line.load_pct)}%`,
                      background: lineHasOverload ? '#b91c1c' : getLoadSeverity(line.load_pct).color,
                    }}
                  />
                </div>
                <div className="v3-lane-footer-compact">
                  <small className="tnum v3-lane-stat-line" title={`${line.job_count}单 · ${skuRows.length} SKU · ${fmtNum(line.scheduled_hours, 0)}/${fmtNum(line.available_hours, 0)}h`}>
                    {line.job_count}单 · {fmtNum(line.scheduled_hours, 0)}/{fmtNum(line.available_hours, 0)}h
                  </small>
                  <div className="v3-lane-footer-actions">
                    <button
                      type="button"
                      className="v3-lane-shift-chip"
                      data-line-cal-pill={line.line_code}
                      title="点击设置本产线独立班制（白班/两班倒/错峰轮休/人休机不停）"
                      onClick={() => {
                        const sampleCell = dayCells[freezeDays] || dayCells[0];
                        if (sampleCell) setShiftModalTarget({ lineCode: line.line_code, lineName: line.line_name, cell: sampleCell });
                      }}
                    >
                      {line.continuous_ops || line.rest_weekday === -1 ? '7天连轴' : line.rest_weekday === 2 ? '白12·三休' : line.rest_weekday === 1 ? '白12·二休' : '白12·日休'}
                    </button>
                    <button
                      type="button"
                      className="v3-lane-add-chip"
                      data-parallel-add-line={line.line_code}
                      title={`向 ${line.line_name} 同日并排添加多 SKU 与多工序并发`}
                      onClick={() => void ensureEditableAndRun(`${line.line_name} 同线并排SKU`, () => setParallelAddLine({ lineCode: line.line_code, lineName: line.line_name }))}
                    >
                      +并排
                    </button>
                  </div>
                </div>
              </div>

              <div className="v3-gantt-track-col">
                {/* 14天产线×日期容量上限与多SKU汇总负荷条（点击任意格调节班次/加班/停线） */}
                <div className="v3-gantt-daily-strip" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
                  {dayLabels.map((dl, idx) => {
                    const cell = dayCells[idx] || {
                      day_idx: idx,
                      plan_date: dl.date,
                      shift_mode: dl.is_weekend ? 'weekend_off' : 'standard',
                      is_custom: false,
                      is_off: dl.is_weekend,
                      base_hours: dl.is_weekend ? 0 : 8,
                      overtime_hours: 0,
                      downtime_hours: 0,
                      cap_hours: dl.is_weekend ? 0 : 8,
                      used_hours: 0,
                      used_qty: 0,
                      sku_count: 0,
                      load_pct: 0,
                      is_overloaded: false,
                    };
                    const slicePalette = ['#2563eb', '#0d9488', '#7c3aed', '#0284c7', '#059669'];
                    const cellSlices = cell.slices ?? [];
                    const isTwoShift = !cell.is_off && (cell.cap_hours >= 20 || cell.shift_mode === 'two_shift' || cell.shift_mode === 'double_shift' || cell.shift_mode === 'triple_shift');
                    const isNightOff = !cell.is_off && cell.cap_hours > 0 && cell.cap_hours <= 12.5;
                    const dayHover: RichHoverContent = {
                      title: `${line.line_name} · ${dl.date}（D${idx + 1}）`,
                      badge: cell.is_overloaded
                        ? `超载 ${cell.load_pct}%`
                        : cell.is_off
                          ? cell.shift_mode === 'shutdown'
                            ? '已停线'
                            : '默认轮休'
                          : `负荷 ${cell.load_pct}%`,
                      badgeTone: cell.is_overloaded ? 'risk' : cell.is_off ? 'neutral' : cell.load_pct >= 85 ? 'warn' : 'ok',
                      subtitle: cell.is_off
                        ? '当日全天停线/轮休（白班与晚班均未开班，点击可单日开班）'
                        : isTwoShift
                          ? `白班 08:00–20:00 (12h) + 晚班 20:00–次日08:00 (12h)${cell.downtime_hours > 0 ? ` − 停机 ${cell.downtime_hours}h` : ''} = 上限 ${cell.cap_hours}h`
                          : isNightOff
                            ? `仅开白班 08:00–20:00 (${cell.base_hours}h) · 晚班停机${cell.downtime_hours > 0 ? ` − 停机 ${cell.downtime_hours}h` : ''} = 上限 ${cell.cap_hours}h`
                            : `白班 ${cell.base_hours}h + 晚班加班 ${cell.overtime_hours}h${cell.downtime_hours > 0 ? ` − 停机 ${cell.downtime_hours}h` : ''} = 上限 ${cell.cap_hours}h`,
                      timelineHeader:
                        cellSlices.length > 0
                          ? `当日小时级排布明细（已排 ${cell.used_hours}h / 上限 ${cell.cap_hours}h · ${cell.sku_count} 个 SKU 共 ${fmtNum(cell.used_qty, 0)} ${uom}）`
                          : undefined,
                      timelineTotalHours: Math.max(cell.cap_hours || 8, cell.used_hours || 8),
                      timelineSegments: cellSlices.map((sl, si) => ({
                        label:
                          sl.kind === 'run'
                            ? `${sl.sku_id} ${sl.sku_name}${sl.station_slot >= 2 ? ` [工位${sl.station_slot}]` : ''}`
                            : `${sl.sku_name}${sl.setup_type ? ` (${sl.setup_type})` : ''}`,
                        startClock: sl.start_clock,
                        endClock: sl.end_clock,
                        hours: sl.hours,
                        qty: sl.qty,
                        color:
                          sl.kind === 'downtime'
                            ? '#ef4444'
                            : sl.kind === 'cip'
                              ? '#f59e0b'
                              : sl.kind === 'setup'
                                ? '#94a3b8'
                                : slicePalette[si % slicePalette.length],
                      })),
                      rows:
                        cellSlices.length === 0
                          ? [
                              { label: '当日可用产能上限', value: `${cell.cap_hours} h` },
                              { label: '已排占用工时', value: `${cell.used_hours} h（空闲可承接插单/回补）`, tone: 'ok' },
                            ]
                          : [
                              {
                                label: '剩余可用工时',
                                value: `${fmtNum(Math.max(0, cell.cap_hours - cell.used_hours), 1)} h`,
                                tone: cell.is_overloaded ? 'risk' : 'ok',
                              },
                            ],
                      footer: '点击此格可切换白班/两班倒（12h+12h）/停晚班或单线人休机不停',
                    };
                    return (
                      <RichHoverCard key={dl.date} content={dayHover} width={410} as="div" className="v3-daily-cell-wrap">
                        <button
                          type="button"
                          data-day-cell={`${line.line_code}-${dl.date}`}
                          className={`v3-gantt-daily-cell tnum ${cell.is_overloaded ? 'is-overloaded' : ''} ${cell.is_off ? 'is-off' : ''} ${cell.is_custom ? 'is-custom' : ''} ${isTwoShift ? 'is-two-shift' : ''} ${isNightOff ? 'is-night-off' : ''}`}
                          onClick={() => void ensureEditableAndRun(`${line.line_name} ${dl.date} 班次加班`, () => setShiftModalTarget({ lineCode: line.line_code, lineName: line.line_name, cell }))}
                        >
                          {shiftShortLabel(cell)}
                        </button>
                      </RichHoverCard>
                    );
                  })}
                </div>

                {renderTrackBlocks(layout.blocks, line.line_code, layout.trackHeight, hpd, totalAxisH, lineJobs, lineMaints)}
              </div>
            </div>

            {/* 展开后的独立 SKU 子行（Y 轴第二层） */}
            {isExpanded && (
              skuRows.length > 0 ? (
                skuRows.map((sr) => {
                  const skuJobs = lineJobs.filter((j) => j.sku_id === sr.sku_id);
                  const skuMoSet = new Set(skuJobs.map((j) => j.mo_id));
                  const skuCips = lineCips.filter((cb) => cb.mo_id && skuMoSet.has(cb.mo_id));
                  const skuLayout = layoutLaneItems(skuJobs, skuCips, [], totalAxisH, 42);
                  return (
                    <div
                      key={`${line.line_code}-${sr.sku_id}`}
                      className="v3-gantt-lane v3-gantt-sku-row"
                      data-sku-row={`${line.line_code}-${sr.sku_id}`}
                    >
                      <div className="v3-gantt-lane-col is-sku-child">
                        <div className="v3-sku-child-head">
                          <span className="v3-sku-branch">└</span>
                          <strong title={`${sr.sku_id} ${sr.sku_name}`}>{sr.sku_name}</strong>
                          <button
                            type="button"
                            className="btn btn-xs v3-rate-chip-btn"
                            data-rate-btn={`${line.line_code}-${sr.sku_id}`}
                            title={`调整该 SKU 在此产线的独立工艺节拍（${rateUom}）`}
                            onClick={() =>
                              setRateModalTarget({
                                skuId: sr.sku_id,
                                skuName: sr.sku_name,
                                lineCode: line.line_code,
                                lineName: line.line_name,
                                currentRate: sr.net_rate,
                              })
                            }
                          >
                            {fmtNum(sr.net_rate, 0)}{rateUom} ⚙
                          </button>
                        </div>
                        <small className="tnum">
                          {sr.sku_id} · {sr.job_count}单 · {fmtNum(sr.total_qty, 0)}{uom} · {fmtNum(sr.total_hours, 1)}h
                        </small>
                      </div>
                      <div className="v3-gantt-track-col">
                        {renderTrackBlocks(skuLayout.blocks, line.line_code, skuLayout.trackHeight, hpd, totalAxisH, lineJobs, lineMaints)}
                        {skuJobs.length > 0 && (
                          <div className="v3-sku-continuity-bar" data-sku-continuity="1">
                            {skuJobs.slice(0, 3).map((sj) => {
                              const contTail =
                                (sj.station_slot ?? 1) >= 2
                                  ? `∥ 工位${sj.station_slot}并排`
                                  : sj.prev_mo_id
                                    ? `↳ 接 ${sj.prev_mo_id}${sj.setup_hours && sj.setup_hours > 0 ? ` (+${fmtNum(sj.setup_hours, 1)}${isFoodPack ? 'h洗' : 'h换'})` : ` (${isFoodPack ? '免洗' : '免换'})`}`
                                    : '本线首单';
                              const timeSpanLabel = sj.end_date && sj.start_date && sj.end_date !== sj.start_date
                                ? `${sj.start_date.slice(5)} ${sj.clock_start || '08:00'}→${sj.end_date.slice(5)} ${sj.clock_end || '—'}`
                                : `${sj.start_date?.slice(5)} ${sj.clock_start || '08:00'}→${sj.clock_end || '—'}`;
                              const fullTitle = `${sj.mo_id} ${timeSpanLabel} (${fmtNum(sj.plan_hours, 1)}h) · ${contTail}`;
                              return (
                                <span key={`cont-${sj.mo_id}`} className="v3-cont-chip tnum" title={fullTitle}>
                                  <strong>{sj.mo_id}</strong> {timeSpanLabel} ({fmtNum(sj.plan_hours, 1)}h) · {contTail}
                                </span>
                              );
                            })}
                          </div>
                        )}
                        {(() => {
                          const net = fjspNetwork?.order_networks.find((n) => n.sku_id === sr.sku_id);
                          const ops = net?.mo_chains?.[0]?.operations ?? [];
                          if (!net || (ops.length < 2 && net.bom_upstream.length === 0)) return null;
                          return (
                            <div className="v3-routing-ribbon" data-routing-ribbon={sr.sku_id}>
                              <span className="v3-routing-ribbon-label">真实工艺/BOM:</span>
                              <span className="v3-routing-ribbon-chain tnum">
                                {ops.map((op, i) => (
                                  <span key={`${sr.sku_id}-op-${op.op_seq}`}>
                                    {i > 0 && <em className="v3-routing-arrow">{ops[i - 1].wait_after_hours > 0 ? `→(静置${ops[i - 1].wait_after_hours}h)→` : op.transfer_overlap_hours > 0 ? `∥(搭接${op.transfer_overlap_hours}h)→` : '→'}</em>}
                                    <strong>Op{op.op_seq} {op.op_name}</strong> [{op.line_code}]
                                  </span>
                                ))}
                                {net.bom_upstream.length > 0 && (
                                  <span className="v3-routing-semi"> · 半成品: {net.bom_upstream.map((u) => `${u.semi_sku_name}(≥${u.min_lag_hours}h)`).join(', ')}</span>
                                )}
                              </span>
                              {onInspectSkuRouting && (
                                <button type="button" className="btn btn-xs btn-ghost v3-routing-jump" onClick={() => onInspectSkuRouting(sr.sku_id)}>
                                  BOM/工序网 ↗
                                </button>
                              )}
                            </div>
                          );
                        })()}
                      </div>
                    </div>
                  );
                })
              ) : (
                <div className="v3-gantt-lane v3-gantt-sku-row is-empty-sku">
                  <div className="v3-gantt-lane-col is-sku-child">
                    <small>└ 该产线当前暂无工单，可将其他产线工单直接拖拽至此分流</small>
                  </div>
                  <div className="v3-gantt-track-col">
                    {renderTrackBlocks([], line.line_code, 38, hpd, totalAxisH, lineJobs, lineMaints)}
                  </div>
                </div>
              )
            )}
          </div>
        );
      })}
    </>
  );
});
