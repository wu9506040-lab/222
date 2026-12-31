import { memo } from 'react';
import type { MutableRefObject, PointerEvent as ReactPointerEvent } from 'react';
import { fmtNum } from '../../api/client';
import type { ApsJob, DayLabel, TimelineBlock } from '../ApsInterventionModals';
import { LockIcon } from '../Icons';
import { RichHoverCard, type RichHoverContent } from '../RichHoverCard';
import {
  LANE_ITEM_H,
  LANE_ROW_PAD,
  LANE_ROW_STRIDE,
  computeVisualSegments,
  getJobTone,
  isJobInFreezeZone,
} from './apsHelpers';
import type { LiveRippleResult, PlacedBlock } from './apsTypes';

export interface WoDiffEntry {
  before_start?: string;
  after_start?: string;
  before_line?: string;
  after_line?: string;
  change_summary?: string;
}

export interface ApsGanttTrackBlocksProps {
  blocks: PlacedBlock[];
  lineCode: string;
  trackHeight: number;
  hpd?: number;
  totalAxisH?: number;
  lineMaints?: TimelineBlock[];
  horizonDays: number;
  dayLabels: DayLabel[];
  freezeDays: number;
  freezePct: number;
  freezeMode: string;
  allowFreezeGapInsert: boolean;
  liveRipple: LiveRippleResult | null;
  draggingMoId: string | null;
  isFoodPack: boolean;
  woDiffByMo: Map<string, WoDiffEntry>;
  simChangedIds: Set<string>;
  selectedMoId: string | null;
  setSelectedMoId: (moId: string) => void;
  highlightMoId: string;
  rippleMoIds: Set<string>;
  recomputeChangedMoIds?: Set<string>;
  networkLinkedMoIds?: Set<string>;
  canEditGantt: boolean;
  uom: string;
  suppressClickMoRef: MutableRefObject<string | null>;
  startPointerJobDrag: (e: ReactPointerEvent<HTMLDivElement>, job: ApsJob, frozen: boolean) => void;
  handleSelectJob: (job: ApsJob) => void;
  onEditMaint: (mb: TimelineBlock) => void;
}

export const ApsGanttTrackBlocks = memo(function ApsGanttTrackBlocks({
  blocks,
  lineCode,
  trackHeight,
  hpd = 12,
  totalAxisH,
  lineMaints = [],
  horizonDays,
  dayLabels,
  freezeDays,
  freezePct,
  freezeMode,
  allowFreezeGapInsert,
  liveRipple,
  draggingMoId,
  isFoodPack,
  woDiffByMo,
  simChangedIds,
  selectedMoId,
  setSelectedMoId,
  highlightMoId,
  rippleMoIds,
  recomputeChangedMoIds,
  networkLinkedMoIds,
  canEditGantt,
  uom,
  suppressClickMoRef,
  startPointerJobDrag,
  handleSelectJob,
  onEditMaint,
}: ApsGanttTrackBlocksProps) {
  const effTotalAxisH = totalAxisH ?? horizonDays * 12;
  const activePreview = liveRipple && liveRipple.lineCode === lineCode ? liveRipple : null;

  return (
    <div
      className={`v3-gantt-track ${draggingMoId ? 'is-drag-active' : ''}`}
      data-track-line={lineCode}
      style={{ height: `${trackHeight}px` }}
    >
      <div className="v3-track-freeze-bg" style={{ width: `${freezePct}%` }} />
      <div className="v3-track-freeze-line" style={{ left: `${freezePct}%` }} />

      {/* 连续时间轴背景刻度（按天分隔 + 周日休斜纹，不再按整天格子硬截断） */}
      <div className="v3-track-grid" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
        {dayLabels.map((d, idx) => {
          const isFrz = idx < freezeDays && (freezeMode === 'fixed_days' || (freezeMode === 'hybrid' && !allowFreezeGapInsert));
          return (
            <div
              key={d.date}
              data-drop-line={lineCode}
              data-drop-date={d.date}
              className={`v3-track-cell ${d.is_weekend ? 'is-wknd' : ''} ${isFrz ? 'is-frz' : ''}`}
            />
          );
        })}
      </div>

      {/* v15.2 弹性换线/CIP 前缀实时指示 + 连续时间轴实时落点虚影与推挤计数 */}
      {activePreview && activePreview.elasticCip.widthPct > 0 && !activePreview.isForbidden && (
        <div
          className={`v152-elastic-cip is-${activePreview.elasticCip.kind}`}
          data-gantt-elastic-cip="1"
          style={{
            left: `${activePreview.elasticCip.leftPct}%`,
            width: `${activePreview.elasticCip.widthPct}%`,
          }}
          title={activePreview.elasticCip.label}
        >
          {activePreview.elasticCip.kind === 'cip' ? (isFoodPack ? 'CIP' : '换模') : '换'}
        </div>
      )}
      {activePreview && (
        <div
          className={`v149-drop-preview ${activePreview.isForbidden ? 'is-forbidden' : ''}`}
          data-gantt-drop-preview="1"
          style={{
            left: `${activePreview.leftPct}%`,
            width: `${activePreview.widthPct}%`,
          }}
        >
          <span className="v149-drop-badge tnum">
            {activePreview.isForbidden
              ? `🔒 ${activePreview.forbiddenReason || `冻结区禁落 (${activePreview.date.slice(5)})`}`
              : `${activePreview.date.slice(5)} ${activePreview.clockStart}→${activePreview.clockEnd} · ${activePreview.elasticCip.label}${
                  activePreview.rippleCount > 0 ? ` · 推挤 ${activePreview.rippleCount} 单` : ''
                }${
                  activePreview.gapHours !== null ? ` · 空档 +${activePreview.gapHours}h` : ''
                }${(() => {
                  const lateCount = activePreview.rippleCount > 0
                    ? blocks.filter((b) => b.job && b.job.due_date && activePreview.date > b.job.due_date.slice(0, 10)).length
                    : 0;
                  return lateCount > 0 ? ` · ⚠ 新增 ${lateCount} 单逾期` : ' · ✓ 0 逾期(安全)';
                })()}`}
          </span>
        </div>
      )}

      {/* v13.3 甘特图原位虚影对比（展示被挤动工单的原排日期槽位） */}
      {Array.from(woDiffByMo.entries()).map(([moId, diff]) => {
        if (!diff.before_start || !diff.after_start || diff.before_start === diff.after_start) return null;
        if (diff.before_line && diff.before_line !== lineCode) return null;
        const bIdx = dayLabels.findIndex((d) => d.date === diff.before_start);
        const aIdx = dayLabels.findIndex((d) => d.date === diff.after_start);
        if (bIdx < 0) return null;
        const shiftDays = aIdx >= 0 ? aIdx - bIdx : 1;
        const leftPct = (bIdx / Math.max(1, horizonDays)) * 100;
        const widthPct = Math.max(5.5, (1 / Math.max(1, horizonDays)) * 92);
        return (
          <div
            key={`ghost-${moId}`}
            className="v133-ghost-bar"
            data-gantt-ghost={moId}
            style={{
              left: `${leftPct}%`,
              width: `${widthPct}%`,
              top: `${LANE_ROW_PAD}px`,
              height: `${LANE_ITEM_H}px`,
            }}
            title={`原位虚影：${moId} 原排 ${diff.before_start}，现已顺延至 ${diff.after_start}（${shiftDays > 0 ? `+${shiftDays}` : shiftDays} 天），点击定位工单`}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setSelectedMoId(moId); } }}
            onClick={() => setSelectedMoId(moId)}
          >
            <span>原位 {diff.before_start.slice(5)} ({shiftDays > 0 ? `+${shiftDays}天` : `${shiftDays}天`})</span>
          </div>
        );
      })}

      {/* 严格非重叠布局块（检修 / 换线与CIP / 可拖拽工单条） */}
      {blocks.map((blk) => {
        const topPx = LANE_ROW_PAD + blk.subLane * LANE_ROW_STRIDE;
        if (blk.kind === 'maint' && blk.maint) {
          const mb = blk.maint;
          const evCat = mb.event_category || (mb.down_type?.includes('预警') ? 'PdM' : mb.down_type?.includes('故障') ? 'BD' : 'PM');
          const evStatus = mb.status || 'active';
          const clsTone =
            evStatus === 'degraded'
              ? 'is-degraded'
              : evCat === 'BD'
                ? 'is-bd'
                : evCat === 'PdM'
                  ? 'is-pdm'
                  : 'is-pm';
          const shortTxt =
            evStatus === 'degraded'
              ? `降速${mb.degraded_speed_pct ?? 70}%`
              : evCat === 'BD'
                ? (() => {
                    const stg = String(mb.confirm_stage || 'T0_REPORTED');
                    const tag = stg === 'T3_RESOLVED' ? 'T3完' : stg === 'T2_PARTS_WAIT' ? 'T2件' : stg === 'T1_TRIAGED' ? 'T1诊' : 'T0报';
                    return `故障·${tag}`;
                  })()
                : evCat === 'PdM'
                  ? '预警'
                  : '检修';
          const dtHover: RichHoverContent = {
            title: `${mb.line_code} · ${evCat === 'BD' ? '现场突发故障 (BD)' : evCat === 'PdM' ? '设备预测预警 (PdM)' : '计划检修 (PM)'}`,
            badge: evStatus === 'degraded' ? `带病降速 ${mb.degraded_speed_pct ?? 70}%` : evCat === 'PdM' ? '不阻断排产' : `停机 ${mb.impact_h ?? mb.hours}h`,
            badgeTone: evCat === 'BD' ? 'risk' : evCat === 'PdM' || evStatus === 'degraded' ? 'warn' : 'neutral',
            subtitle: mb.label,
            rows: [
              { label: '日期', value: mb.start_date || '—' },
              { label: '数据来源', value: mb.source || (evCat === 'BD' ? 'MES/Andon 实时报修' : evCat === 'PdM' ? 'IoT 传感器预警' : 'CMMS 维保计划') },
              {
                label: '产能影响',
                value:
                  evCat === 'PdM'
                    ? '0h（预警态，尚未停机）'
                    : evStatus === 'degraded'
                      ? `产线按 ${mb.degraded_speed_pct ?? 70}% 节拍降速运行`
                      : `硬性停机 ${mb.impact_h ?? mb.hours}h`,
                tone: evCat === 'BD' ? 'risk' : evCat === 'PdM' ? 'ok' : 'warn',
              },
            ],
            footer:
              evCat === 'BD'
                ? '点击打开实时故障处置台：支持提前修好恢复开机 / 延长 ETTR / 转为带病降速运行'
                : evCat === 'PdM'
                  ? '点击可一键转为计划检修（PM）、带病降速扛急单或忽略预警'
                  : '点击可推迟日期、缩短时长或取消计划检修（为急单让路）',
          };
          return (
            <RichHoverCard key={blk.key} content={dtHover} width={340} as="div" className="v3-gantt-job-wrap">
              <button
                type="button"
                className={`v3-gantt-maint ${clsTone}`}
                data-maint-id={mb.id ?? ''}
                data-maint-cat={evCat}
                data-maint-status={evStatus}
                style={{
                  left: `${blk.leftPct}%`,
                  width: `${blk.widthPct}%`,
                  top: `${topPx}px`,
                  height: `${LANE_ITEM_H}px`,
                }}
                onClick={() => onEditMaint(mb)}
              >
                {shortTxt}
              </button>
            </RichHoverCard>
          );
        }
        if (blk.kind === 'cip' && blk.cip) {
          const cb = blk.cip;
          const isCip = cb.type === 'cip';
          return (
            <div
              key={blk.key}
              className={`v3-gantt-cip ${isCip ? 'is-cip' : ''}`}
              style={{
                left: `${blk.leftPct}%`,
                width: `${blk.widthPct}%`,
                top: `${topPx + 3}px`,
                height: `${LANE_ITEM_H - 6}px`,
              }}
              title={`${cb.label}（${cb.hours}h）· ${cb.rule || '换线工艺'} · 前置工单 ${cb.mo_id || ''}`}
            >
              {isCip ? (isFoodPack ? 'CIP' : '换模') : '换'}
            </div>
          );
        }
        if (blk.kind === 'job' && blk.job) {
          const job = blk.job;
          const frozen = isJobInFreezeZone(job, freezeDays);
          const tone = getJobTone(job, freezeDays, simChangedIds.has(job.mo_id));
          const isSel = selectedMoId === job.mo_id;
          const isUltraNarrow = blk.widthPct < 4.6;
          const isNarrow = blk.widthPct < 7.5;
          const tlStatus = job.check_status || (tone === 'late' || tone === 'shortage' ? 'red' : 'green');
          const slotNum = job.station_slot ?? 1;
          const ovRatio = job.overlap_ratio ?? 0;
          const isSfg = job.item_type === 'semi_finished';
          const moTail = String(job.mo_id || '').replace(/^.*-/, '#');
          const procLabel = job.op_name || job.process_name || '';
          const procTag = procLabel ? procLabel.replace(/^(前道|后道)/, '').slice(0, 2) : '';
          const subtitleParts = [
            job.sku_id,
            procLabel || job.line_name,
            ...(isSfg ? ['半成品'] : []),
            ...(slotNum >= 2 ? [`并行机台 ${slotNum}`] : []),
            ...(ovRatio > 0.01 ? [`转批搭接 ${Math.round(ovRatio * 100)}%`] : []),
          ];
          const jobHover: RichHoverContent = {
            title: `${job.mo_id} · ${job.sku_name}`,
            badge: job.freeze_broken_by_downtime ? '⚡故障穿透重排' : frozen ? '冻结锁定' : tone === 'late' ? '交期风险' : tone === 'shortage' ? '缺料拦截' : '正常排产',
            badgeTone: job.freeze_broken_by_downtime ? 'warn' : frozen ? 'neutral' : tone === 'late' || tone === 'shortage' ? 'risk' : 'ok',
            subtitle: subtitleParts.join(' · '),
            rows: [
              ...(job.upstream_sfg_name
                ? [{ label: '上游半成品母料', value: job.upstream_sfg_name, tone: 'brand' as const }]
                : []),
              {
                label: '排程起止时刻',
                value: `${job.start_date?.slice(5) || '—'} ${job.clock_start || '08:00'} → ${job.end_date?.slice(5) || '—'} ${job.clock_end || '—'}`,
                tone: 'brand',
              },
              {
                label: '生产数量与工时',
                value: `${fmtNum(job.plan_qty, 0)} ${uom} · 净加工 ${fmtNum(job.plan_hours, 1)}h${(job.setup_hours ?? 0) > 0 ? ` + 换线/CIP ${fmtNum(job.setup_hours ?? 0, 2)}h` : ''}`,
              },
              {
                label: '承诺交期 / 齐套',
                value: `${job.due_date || '—'} · ${job.kitting_status}`,
                tone: job.on_time && job.kitting_status === '齐套' ? 'ok' : 'risk',
              },
              ...(job.pegging
                ? [
                    {
                      label: '实单 / 预测占比',
                      value: `实单 ${Math.round((job.pegging as { real_order_ratio_pct?: number }).real_order_ratio_pct ?? (100 - (job.pegging.forecast_ratio_pct ?? 0)))}% (${fmtNum(job.pegging.order_qty_sum, 0)} ${uom}) · 预测 ${Math.round(job.pegging.forecast_ratio_pct ?? 0)}% (${fmtNum(job.pegging.forecast_fill_qty, 0)} ${uom})`,
                    },
                  ]
                : []),
              ...(job.prev_mo_id || job.next_mo_id
                ? [
                    {
                      label: '同线前后接续',
                      value: `${job.prev_mo_id ? `接 ${job.prev_mo_id}(${job.prev_sku_name?.slice(0, 6) || ''})` : '本线首单'} → 本单${job.next_mo_id ? ` → ${job.next_mo_id}` : ''}`,
                    },
                  ]
                : []),
              ...(job.continuation_from_prev_day
                ? [{ label: '跨日连续生产', value: '与前日同 SKU 续产（免重洗 0h）', tone: 'ok' as const }]
                : []),
              ...((job.ss_borrow_qty ?? 0) > 0
                ? [{ label: '安全库存借用', value: `已借 ${fmtNum(job.ss_borrow_qty ?? 0, 0)} ${uom}（${job.ss_replenish_date} 淡日回补）`, tone: 'warn' as const }]
                : []),
              ...(job.overproduction_expiry_risk
                ? [{ label: '防超产临期预警', value: `预计售罄 ${job.sellout_days_est} 天，建议拆小批防滞销`, tone: 'warn' as const }]
                : []),
            ],
            bullets: [
              ...(job.root_cause_detail ? [`异常归因：${job.root_cause_detail}`] : []),
              ...(job.manual_override_note ? [`人工经验备注：${job.manual_override_note}`] : []),
            ],
            footer: frozen
              ? `前 ${freezeDays} 天硬冻结区保护 · 点击查看工单白盒详情`
              : canEditGantt
                ? '沙箱/编辑已解锁 · 支持直接拖拽改日/换线 · 点击打开详情与分批微调'
                : '🔒 正式发布防误触只读态 · 点顶栏「进入沙箱调产」即可拖拽改日/跨线 · 点击查看工单详情',
          };
          const rippled = activePreview ? activePreview.rippledJobs[job.mo_id] : undefined;
          const effLeftPct = rippled ? rippled.leftPct : blk.leftPct;
          const effWidthPct = rippled ? rippled.widthPct : blk.widthPct;
          const jobAxisStart = Number(job.axis_start_hour ?? 0);
          const jobAxisSpan =
            job.axis_end_hour != null && Number(job.axis_end_hour) > jobAxisStart
              ? Number(job.axis_end_hour) - jobAxisStart
              : Math.max(0.75, Number(job.duration_hours || job.plan_hours || 4));
          const visualSegs = rippled
            ? rippled.segments
            : computeVisualSegments(
                jobAxisStart,
                jobAxisSpan,
                dayLabels,
                hpd,
                lineMaints,
                effTotalAxisH,
              );
          const isSplitBar = visualSegs.length > 1;
          return (
            <RichHoverCard
              key={blk.key}
              content={jobHover}
              width={350}
              as="div"
              className="v3-gantt-job-wrap"
            >
              <div
                role="button"
                tabIndex={0}
                data-mo-id={job.mo_id}
                data-sku-id={job.sku_id}
                data-line-code={job.line_code}
                data-frozen={frozen ? '1' : '0'}
                data-freeze-broken={job.freeze_broken_by_downtime ? '1' : '0'}
                data-editable={canEditGantt && !frozen ? '1' : '0'}
                data-split-segments={isSplitBar ? String(visualSegs.length) : '1'}
                className={`v3-gantt-job is-${tone} ${(job.order_type === 'planned_forecast' || String(job.mo_id).startsWith('PL-')) ? 'is-planned-forecast' : ''} ${isNarrow ? 'is-narrow' : ''} ${isUltraNarrow ? 'is-ultra-narrow' : ''} ${!canEditGantt && !frozen ? 'is-readonly' : ''} ${rippleMoIds.has(job.mo_id) ? 'is-ripple' : ''} ${recomputeChangedMoIds?.has(job.mo_id) ? 'is-recompute-changed' : ''} ${networkLinkedMoIds?.has(job.mo_id) && !isSel ? 'is-network-linked' : ''} ${rippled ? 'is-live-rippled' : ''} ${isSplitBar ? 'is-split-bar' : ''} ${isSel ? 'is-selected' : ''} ${highlightMoId === job.mo_id ? 'v3-deep-highlight' : ''} ${draggingMoId === job.mo_id ? 'is-dragging' : ''}`}
                style={{
                  left: `${effLeftPct}%`,
                  width: `${effWidthPct}%`,
                  top: `${topPx}px`,
                  height: `${LANE_ITEM_H}px`,
                }}
                onPointerDown={(e) => startPointerJobDrag(e, job, frozen)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    handleSelectJob(job);
                  }
                }}
                onClick={() => {
                  if (suppressClickMoRef.current === job.mo_id) {
                    suppressClickMoRef.current = null;
                    return;
                  }
                  handleSelectJob(job);
                }}
              >
                {isSplitBar && (
                  <>
                    <span className="v152-split-bridge" style={{ left: 0, right: 0 }} aria-hidden="true" />
                    {visualSegs.map((seg, si) => {
                      const relLeft = ((seg.leftPct - effLeftPct) / Math.max(0.5, effWidthPct)) * 100;
                      const relW = (seg.widthPct / Math.max(0.5, effWidthPct)) * 100;
                      return (
                        <span
                          key={`seg-${si}`}
                          className="v152-split-seg"
                          aria-hidden="true"
                          style={{
                            left: `${Math.max(0, Math.min(99, relLeft))}%`,
                            width: `${Math.max(2, Math.min(100 - Math.max(0, relLeft), relW))}%`,
                          }}
                        />
                      );
                    })}
                  </>
                )}
                <i className={`v3-tl-dot is-${tlStatus}`} aria-label={`状态灯:${tlStatus}`} />
                {rippled && (
                  <span className="v152-ripple-delta tnum" title={`实时推挤预览：松手后预计顺延 +${rippled.deltaHours}h`}>
                    +{rippled.deltaHours}h
                  </span>
                )}
                {tone === 'locked' && <LockIcon size={10} />}
                {(job.order_type === 'planned_forecast' || String(job.mo_id).startsWith('PL-')) && (
                  <span className="v3-v5-tag" style={{ background: '#eff6ff', color: '#1d4ed8', border: '1px dashed #60a5fa', fontWeight: 700 }} title="月度预测滚动预排单（未下发车间，可自由拖拽调整）">预排</span>
                )}
                {tone === 'sim' && <span className="v3-sim-badge">沙箱</span>}
                {recomputeChangedMoIds?.has(job.mo_id) && (
                  <span
                    className="v3-v5-tag"
                    data-recompute-moved={job.mo_id}
                    style={{ background: '#dbeafe', color: '#1d4ed8', border: '1px solid #60a5fa', fontWeight: 700 }}
                  >
                    已重排
                  </span>
                )}
                {(() => {
                  const diffItem = woDiffByMo.get(job.mo_id);
                  const movedDate = diffItem && diffItem.before_start && diffItem.after_start && diffItem.before_start !== diffItem.after_start;
                  if (movedDate) {
                    const compactShift = blk.widthPct < 11;
                    return (
                      <span
                        className="v3-v5-tag"
                        data-gantt-shifted={job.mo_id}
                        style={{ background: '#fef3c7', color: '#92400e', border: '1px solid #f59e0b', fontWeight: 700, padding: compactShift ? '0 3px' : undefined }}
                        title={`故障/沙箱级联挪单：原排 ${diffItem.before_start} → 现排 ${diffItem.after_start}`}
                      >
                        {compactShift ? '挪' : `挪 ${String(diffItem.before_start).slice(5)}→${String(diffItem.after_start).slice(5)}`}
                      </span>
                    );
                  }
                  if (job.freeze_broken_by_downtime) {
                    return (
                      <span
                        className="v3-v5-tag"
                        data-gantt-shifted={job.mo_id}
                        style={{ background: '#fee2e2', color: '#991b1b', border: '1px solid #f87171', fontWeight: 700 }}
                        title="受突发故障影响穿透冻结区顺延"
                      >
                        故障顺延
                      </span>
                    );
                  }
                  return null;
                })()}
                {blk.widthPct >= 10 && Number((job as unknown as Record<string, unknown>).transfer_batch_saved_h || 0) > 0 && (
                  <span
                    className="v3-v5-tag"
                    style={{ background: '#ecfdf5', color: '#065f46', border: '1px solid #6ee7b7' }}
                    title={`BOM 转运批搭接节省提前期 ${Number((job as unknown as Record<string, unknown>).transfer_batch_saved_h).toFixed(1)}h`}
                  >
                    搭接-{Number((job as unknown as Record<string, unknown>).transfer_batch_saved_h).toFixed(1)}h
                  </span>
                )}
                {(() => {
                  const rec = job as unknown as Record<string, unknown>;
                  const qmsQty = Number(rec.qms_quarantined_qty || 0);
                  const qmsItem = String(rec.qms_quarantined_item || '');
                  const subQty = Number(rec.subcontract_linked_qty || 0);
                  const subVendor = String(rec.subcontract_vendor || '');
                  return (
                    <>
                      {qmsQty > 0 && (
                        <span
                          className="v3-v5-tag"
                          data-gantt-qms-hold={job.mo_id}
                          style={{ background: '#f3e8ff', color: '#6b21a8', border: '1px solid #c084fc', fontWeight: 700 }}
                          title={`QMS 质量隔离扣料提醒：${qmsItem} 当前隔离 ${qmsQty}`}
                        >
                          {blk.widthPct >= 6 ? '🧪QMS' : '🧪'}
                        </span>
                      )}
                      {subQty > 0 && blk.widthPct >= 8 && (
                        <span
                          className="v3-v5-tag"
                          data-gantt-subcontract={job.mo_id}
                          style={{ background: '#ccfbf1', color: '#115e59', border: '1px solid #2dd4bf', fontWeight: 700 }}
                          title={`关联委外分流：${subVendor}（${subQty} ${uom}）`}
                        >
                          🏭委外
                        </span>
                      )}
                    </>
                  );
                })()}
                {blk.widthPct >= 7.5 && (job.station_slot ?? 1) >= 2 && <span className="v3-v5-tag is-slot">工位{job.station_slot}</span>}
                {blk.widthPct >= 7.5 && (job.ss_borrow_qty ?? 0) > 0 && <span className="v3-v5-tag is-ss">借库</span>}
                {blk.widthPct >= 7.5 && (job.partial_deliver_qty ?? 0) > 0 && <span className="v3-v5-tag is-bo">分批</span>}
                {blk.widthPct >= 7.5 && job.overproduction_expiry_risk && <span className="v3-v5-tag is-ss">防超产</span>}
                {blk.widthPct >= 7.5 && job.replenish_warning && <span className="v3-repl-badge">待补采</span>}
                {Number((job as unknown as Record<string, unknown>).wip_pct || 0) > 0 && (
                  <span
                    className="v135-wip-bar"
                    data-gantt-wip={job.mo_id}
                    style={{ width: `${Math.min(100, Number((job as unknown as Record<string, unknown>).wip_pct || 0))}%` }}
                    title={`现场已完工 ${Number((job as unknown as Record<string, unknown>).completed_qty || 0)} / ${job.plan_qty} (${Number((job as unknown as Record<string, unknown>).wip_pct || 0)}%)`}
                  />
                )}
                {isSfg && (
                  <span className="v3-v5-tag" style={{ background: '#f3e8ff', color: '#6b21a8', border: '1px solid #c084fc', fontWeight: 700 }}>
                    半成品
                  </span>
                )}
                {job.family_color && (
                  <span data-family-dot="1" title={`产品族: ${job.family_name || job.family_id} · 过敏原: ${job.allergen_tag || '无'} · BOM ${job.bom_version_locked || 'V1.0'}`} style={{ display: 'inline-block', width: 7, height: 7, borderRadius: '50%', background: job.family_color, border: '1px solid rgba(255,255,255,0.9)', marginRight: 4, flexShrink: 0 }} />
                )}
                {(job.cip_queue_wait_h ?? 0) > 0 && (
                  <span data-cip-queue-badge="1" title={`共享 CIP 站排队等待 +${job.cip_queue_wait_h}h`} style={{ fontSize: 10, padding: '0 3px', borderRadius: 3, background: '#7c3aed', color: '#fff', marginRight: 3, flexShrink: 0 }}>
                    CIP+{job.cip_queue_wait_h}h
                  </span>
                )}
                <span className={`v3-job-txt ${isNarrow || isUltraNarrow ? 'is-compact' : ''}`} style={isUltraNarrow ? { fontSize: 10, padding: '0 2px' } : undefined}>
                  {isNarrow || isUltraNarrow
                    ? `${job.sku_id.replace(/^SKU-/i, '')} ${moTail}`
                    : `${procTag ? `[${procTag}] ` : ''}${job.sku_id} ${job.sku_name} ${moTail}${job.clock_start ? ` (${fmtNum(job.plan_hours, 1)}h)` : ''}`}
                </span>
              </div>
            </RichHoverCard>
          );
        }
        return null;
      })}
    </div>
  );
});
