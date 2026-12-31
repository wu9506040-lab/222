import type { MutableRefObject, PointerEvent as ReactPointerEvent } from 'react';
import type { ApsJob, DayLabel, TimelineBlock } from '../ApsInterventionModals';
import { computeLiveRipple } from './apsHelpers';
import type { LiveRippleResult } from './apsTypes';

export interface PointerDragState {
  moId: string;
  job: ApsJob;
  originLine: string;
  startX: number;
  startY: number;
  grabOffsetPx: number;
  started: boolean;
}

export interface CreatePointerJobDragParams {
  freezeDays: number;
  freezeMode: string;
  allowFreezeGapInsert: boolean;
  canEditGantt: boolean;
  horizonDays: number;
  visibleJobs: ApsJob[];
  maintBlocks: TimelineBlock[];
  dayLabels: DayLabel[];
  dragSnapStep: 'free' | '30m' | '1h' | 'snap_prev';
  changeoverMode: string;
  pointerDragRef: MutableRefObject<PointerDragState | null>;
  rafMoveRef: MutableRefObject<number | null>;
  draggingMoRef: MutableRefObject<string | null>;
  dragGrabOffsetPxRef: MutableRefObject<number>;
  dragJobDurationHRef: MutableRefObject<number>;
  liveRippleRef: MutableRefObject<LiveRippleResult | null>;
  suppressClickMoRef: MutableRefObject<string | null>;
  setDraggingMoId: (moId: string | null) => void;
  setLiveRipple: (updater: LiveRippleResult | null | ((cur: LiveRippleResult | null) => LiveRippleResult | null)) => void;
  pushToast: (kind: 'ok' | 'err' | 'info' | 'warn', msg: string, action?: { label: string; onClick: () => void }) => void;
  onFreezeBlocked?: (info: { reason: string; actionPath: string; moId?: string }) => void;
  handleDragMove: (moId: string, lineCode: string, date: string, dayIdx: number, startHour: number) => Promise<void>;
}

export function createStartPointerJobDrag(params: CreatePointerJobDragParams) {
  const {
    freezeDays,
    freezeMode,
    allowFreezeGapInsert,
    canEditGantt,
    horizonDays,
    visibleJobs,
    maintBlocks,
    dayLabels,
    dragSnapStep,
    changeoverMode,
    pointerDragRef,
    rafMoveRef,
    draggingMoRef,
    dragGrabOffsetPxRef,
    dragJobDurationHRef,
    liveRippleRef,
    suppressClickMoRef,
    setDraggingMoId,
    setLiveRipple,
    pushToast,
    onFreezeBlocked,
    handleDragMove,
  } = params;

  return function startPointerJobDrag(e: ReactPointerEvent<HTMLDivElement>, job: ApsJob, frozen: boolean) {
    if (e.button !== 0) return;
    if ((e.target as HTMLElement | null)?.closest('button')) return;
    const barRect = e.currentTarget.getBoundingClientRect();
    const grabOffsetPx = Math.max(0, Math.min(barRect.width, e.clientX - barRect.left));
    pointerDragRef.current = {
      moId: job.mo_id,
      job,
      originLine: job.line_code,
      startX: e.clientX,
      startY: e.clientY,
      grabOffsetPx,
      started: false,
    };
    const trackRectCache = new Map<string, DOMRect>();
    const jobsByLineCache = new Map<string, ApsJob[]>();
    for (const j of visibleJobs) {
      if (j.axis_start_hour === null || j.status === '缺料待排' || j.status === '排不下') continue;
      const arr = jobsByLineCache.get(j.line_code);
      if (arr) arr.push(j);
      else jobsByLineCache.set(j.line_code, [j]);
    }
    const maintsByLineCache = new Map<string, TimelineBlock[]>();
    for (const m of maintBlocks) {
      const arr = maintsByLineCache.get(m.line_code);
      if (arr) arr.push(m);
      else maintsByLineCache.set(m.line_code, [m]);
    }
    const cleanup = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onCancel);
      if (rafMoveRef.current !== null) {
        cancelAnimationFrame(rafMoveRef.current);
        rafMoveRef.current = null;
      }
    };
    const onMove = (ev: PointerEvent) => {
      const pd = pointerDragRef.current;
      if (!pd) return;
      const dist = Math.hypot(ev.clientX - pd.startX, ev.clientY - pd.startY);
      if (!pd.started) {
        if (dist < 5) return;
        if (frozen) {
          pointerDragRef.current = null;
          cleanup();
          const reason = `${job.mo_id} 位于前 ${freezeDays} 天硬冻结区，禁止直接拖拽`;
          const actionPath = '可点开工单抽屉「主管授权临时解冻」，或在「配置中心 → 计划与排程规则」调整冻结天数/模式';
          onFreezeBlocked?.({ reason, actionPath, moId: job.mo_id });
          pushToast('warn', `🔒 ${reason}（${actionPath}）`);
          return;
        }
        if (!canEditGantt) {
          pointerDragRef.current = null;
          cleanup();
          pushToast('info', '🔒 正式排产已开启防误触保护：请点击顶栏「进入沙箱调产」自由拖拽（改乱可一键放弃）');
          return;
        }
        pd.started = true;
        draggingMoRef.current = pd.moId;
        dragGrabOffsetPxRef.current = pd.grabOffsetPx;
        dragJobDurationHRef.current = Math.max(0.75, pd.job.duration_hours || pd.job.plan_hours || 4);
        setDraggingMoId(pd.moId);
        // #159: 拖拽启动时一次性缓存产线泳道 DOMRect 与按产线分桶的工单/维保列表，避免每帧强制 reflow 与全量过滤
        trackRectCache.clear();
        document.querySelectorAll<HTMLElement>('[data-track-line]').forEach((el) => {
          const lc = el.dataset.trackLine;
          if (lc) trackRectCache.set(lc, el.getBoundingClientRect());
        });
      }
      const cx = ev.clientX;
      const cy = ev.clientY;
      if (rafMoveRef.current !== null) return;
      rafMoveRef.current = requestAnimationFrame(() => {
        rafMoveRef.current = null;
        const active = pointerDragRef.current;
        if (!active || !active.started) return;
        let targetLine = '';
        let rect: DOMRect | undefined;
        for (const [lc, r] of trackRectCache.entries()) {
          if (cy >= r.top && cy <= r.bottom && r.width > 0) {
            targetLine = lc;
            rect = r;
            break;
          }
        }
        if (!targetLine || !rect) {
          const els = document.elementsFromPoint(cx, cy);
          const trackEl = els.find((el) => el instanceof HTMLElement && el.dataset.trackLine) as HTMLElement | undefined;
          if (!trackEl) return;
          targetLine = trackEl.dataset.trackLine || '';
          rect = trackEl.getBoundingClientRect();
          if (targetLine && rect.width > 0) trackRectCache.set(targetLine, rect);
        }
        if (!targetLine || !rect || rect.width <= 0) return;
        const trackJobs = jobsByLineCache.get(targetLine) ?? [];
        const trackHpd = trackJobs[0]?.axis_hours_per_day || 12;
        const trackTotalH = horizonDays * trackHpd;
        const trackMaints = maintsByLineCache.get(targetLine) ?? [];
        const rawLeftPx = cx - rect.left - active.grabOffsetPx;
        const relX = Math.max(0, Math.min(0.999, rawLeftPx / rect.width));
        const res = computeLiveRipple({
          draggedJob: active.job,
          targetLineCode: targetLine,
          rawAxisHour: relX * trackTotalH,
          lineJobs: trackJobs,
          maintBlocks: trackMaints,
          dayLabels,
          hoursPerDay: trackHpd,
          totalAxisH: trackTotalH,
          freezeDays,
          freezeMode,
          allowFreezeGapInsert,
          dragSnapStep,
          changeoverMode,
        });
        liveRippleRef.current = res;
        setLiveRipple((cur) =>
          cur &&
          cur.lineCode === res.lineCode &&
          cur.date === res.date &&
          cur.startHour === res.startHour &&
          cur.rippleCount === res.rippleCount &&
          cur.isForbidden === res.isForbidden
            ? cur
            : res,
        );
      });
    };
    const finishDrag = (commit: boolean) => {
      const pd = pointerDragRef.current;
      const lr = liveRippleRef.current;
      pointerDragRef.current = null;
      draggingMoRef.current = null;
      dragGrabOffsetPxRef.current = 0;
      liveRippleRef.current = null;
      setDraggingMoId(null);
      setLiveRipple(null);
      cleanup();
      if (pd?.started) {
        suppressClickMoRef.current = pd.moId;
        window.setTimeout(() => {
          if (suppressClickMoRef.current === pd.moId) suppressClickMoRef.current = null;
        }, 120);
        if (commit && lr && lr.date) {
          if (lr.isForbidden) {
            const reason = lr.forbiddenReason || `目标日期 ${lr.date}（D${lr.dayIdx + 1}）位于前 ${freezeDays} 天冻结区，已自动回弹`;
            const actionPath = `请拖至 D${freezeDays + 1} 及以后弹性区，或在「配置中心 → 计划与排程规则」开启冻结期空闲槽插单`;
            onFreezeBlocked?.({ reason, actionPath, moId: pd.moId });
            pushToast('warn', `🔒 ${reason}（${actionPath}）`);
          } else {
            void handleDragMove(pd.moId, lr.lineCode, lr.date, lr.dayIdx, lr.startHour);
          }
        }
      }
    };
    const onUp = () => finishDrag(true);
    const onCancel = () => finishDrag(false);
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onCancel);
  };
}
