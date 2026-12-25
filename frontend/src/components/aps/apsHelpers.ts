import type { ApsJob, DailyCalendarCell, TimelineBlock } from '../ApsInterventionModals';
import type { JobTone, LaneLayoutResult, PlacedBlock } from './apsTypes';

export const DEFAULT_HORIZON_DAYS = 14;
export const QUICK_HORIZONS = [3, 7, 14, 21, 30] as const;
export const LANE_ROW_PAD = 6;
export const LANE_ITEM_H = 30;
export const LANE_ROW_GAP = 5;
export const LANE_ROW_STRIDE = LANE_ITEM_H + LANE_ROW_GAP;
export const LANE_GAP_PCT = 0.15;
export const CIP_INNER_GAP_PCT = 0.22;
export const MAX_NUDGE_PCT = 1.6;

export function layoutLaneItems(
  jobs: ApsJob[],
  cips: TimelineBlock[],
  maints: TimelineBlock[],
  totalAxisH: number,
  minHeight = 46,
): LaneLayoutResult {
  const safeAxis = Math.max(1, totalAxisH);
  const toPct = (h: number) => Math.max(0, Math.min(100, (h / safeAxis) * 100));

  const cipByMo = new Map<string, TimelineBlock>();
  const orphanCips: TimelineBlock[] = [];
  const jobMoSet = new Set(jobs.map((j) => j.mo_id));
  cips.forEach((cb) => {
    if (cb.mo_id && jobMoSet.has(cb.mo_id) && !cipByMo.has(cb.mo_id)) {
      cipByMo.set(cb.mo_id, cb);
    } else if (!cb.mo_id) {
      orphanCips.push(cb);
    }
  });

  type Unit =
    | { kind: 'maint'; desiredLeft: number; width: number; maint: TimelineBlock; key: string }
    | { kind: 'orphanCip'; desiredLeft: number; width: number; cip: TimelineBlock; key: string }
    | {
        kind: 'job';
        desiredLeft: number;
        totalWidth: number;
        cipWidth: number;
        jobWidth: number;
        cip?: TimelineBlock;
        job: ApsJob;
        key: string;
      };

  const units: Unit[] = [];

  maints.forEach((mb, idx) => {
    const startPct = toPct(mb.start_hour);
    const rawW = (Math.max(1, mb.hours) / safeAxis) * 100;
    const width = Math.max(2.6, Math.min(100 - startPct, rawW));
    units.push({ kind: 'maint', desiredLeft: startPct, width, maint: mb, key: `m-${mb.id ?? idx}` });
  });

  orphanCips.forEach((cb, idx) => {
    const startPct = toPct(cb.start_hour);
    const width = cb.type === 'cip' ? 2.1 : 1.45;
    units.push({ kind: 'orphanCip', desiredLeft: startPct, width, cip: cb, key: `oc-${idx}` });
  });

  jobs.forEach((job) => {
    const startH = job.axis_start_hour ?? 0;
    const endH =
      job.axis_end_hour !== null && job.axis_end_hour !== undefined && job.axis_end_hour > startH
        ? job.axis_end_hour
        : startH + Math.max(1.5, job.duration_hours || job.plan_hours || 4);
    const jobStartPct = toPct(startH);
    const jobEndPct = toPct(endH);
    const cip = cipByMo.get(job.mo_id);

    if (cip) {
      const cipW = cip.type === 'cip' ? 2.0 : 1.35;
      const cipStartPct = Math.min(jobStartPct, toPct(cip.start_hour));
      const desiredJobLeft = cipStartPct + cipW + CIP_INNER_GAP_PCT;
      const rawJobW = Math.max(2.8, jobEndPct - desiredJobLeft);
      const totalWidth = cipW + CIP_INNER_GAP_PCT + rawJobW;
      units.push({
        kind: 'job',
        desiredLeft: cipStartPct,
        totalWidth,
        cipWidth: cipW,
        jobWidth: rawJobW,
        cip,
        job,
        key: job.mo_id,
      });
    } else {
      const rawJobW = Math.max(2.8, jobEndPct - jobStartPct);
      units.push({
        kind: 'job',
        desiredLeft: jobStartPct,
        totalWidth: rawJobW,
        cipWidth: 0,
        jobWidth: rawJobW,
        job,
        key: job.mo_id,
      });
    }
  });

  units.sort((a, b) => {
    if (Math.abs(a.desiredLeft - b.desiredLeft) > 0.01) return a.desiredLeft - b.desiredLeft;
    const rank = (k: Unit['kind']) => (k === 'maint' ? 0 : k === 'orphanCip' ? 1 : 2);
    return rank(a.kind) - rank(b.kind);
  });

  const subLaneEnds: number[] = [-LANE_GAP_PCT];
  const blocks: PlacedBlock[] = [];

  for (const u of units) {
    const unitW = u.kind === 'job' ? u.totalWidth : u.width;
    let chosenLane = -1;
    let placedLeft = u.desiredLeft;

    for (let li = 0; li < subLaneEnds.length; li += 1) {
      const minAllowed = subLaneEnds[li] + LANE_GAP_PCT;
      if (u.desiredLeft >= minAllowed) {
        chosenLane = li;
        placedLeft = u.desiredLeft;
        break;
      }
      if (minAllowed - u.desiredLeft <= MAX_NUDGE_PCT && minAllowed + unitW <= 99.8) {
        chosenLane = li;
        placedLeft = minAllowed;
        break;
      }
    }

    if (chosenLane === -1) {
      chosenLane = subLaneEnds.length;
      subLaneEnds.push(-LANE_GAP_PCT);
      placedLeft = Math.max(0, u.desiredLeft);
    }

    const minLaneLeft = Math.max(0, subLaneEnds[chosenLane] + LANE_GAP_PCT);
    placedLeft = Math.max(minLaneLeft, placedLeft);
    const maxAvailW = Math.max(1.4, 99.8 - placedLeft);

    if (u.kind === 'maint') {
      const w = Math.min(u.width, maxAvailW);
      blocks.push({ key: u.key, kind: 'maint', leftPct: placedLeft, widthPct: w, subLane: chosenLane, maint: u.maint });
      subLaneEnds[chosenLane] = placedLeft + w;
    } else if (u.kind === 'orphanCip') {
      const w = Math.min(u.width, maxAvailW);
      blocks.push({ key: u.key, kind: 'cip', leftPct: placedLeft, widthPct: w, subLane: chosenLane, cip: u.cip });
      subLaneEnds[chosenLane] = placedLeft + w;
    } else if (u.cip) {
      const cipW = Math.min(u.cipWidth, maxAvailW * 0.4);
      const jobLeft = placedLeft + cipW + CIP_INNER_GAP_PCT;
      const jobW = Math.max(1.8, Math.min(u.jobWidth, 99.8 - jobLeft));
      blocks.push({
        key: `cip-${u.job.mo_id}`,
        kind: 'cip',
        leftPct: placedLeft,
        widthPct: cipW,
        subLane: chosenLane,
        cip: u.cip,
      });
      blocks.push({
        key: u.job.mo_id,
        kind: 'job',
        leftPct: jobLeft,
        widthPct: jobW,
        subLane: chosenLane,
        job: u.job,
      });
      subLaneEnds[chosenLane] = jobLeft + jobW;
    } else {
      const jobW = Math.max(1.8, Math.min(u.jobWidth, maxAvailW));
      blocks.push({
        key: u.job.mo_id,
        kind: 'job',
        leftPct: placedLeft,
        widthPct: jobW,
        subLane: chosenLane,
        job: u.job,
      });
      subLaneEnds[chosenLane] = placedLeft + jobW;
    }
  }

  const subLaneCount = Math.max(1, subLaneEnds.length);
  const trackHeight = Math.max(
    minHeight,
    LANE_ROW_PAD * 2 + subLaneCount * LANE_ITEM_H + (subLaneCount - 1) * LANE_ROW_GAP,
  );
  return { blocks, subLaneCount, trackHeight };
}

export function compareLineCode(a?: string, b?: string): number {
  const sa = String(a || '').trim().toUpperCase();
  const sb = String(b || '').trim().toUpperCase();
  const ma = sa.match(/^([A-Z]*)(\d+)(.*)$/);
  const mb = sb.match(/^([A-Z]*)(\d+)(.*)$/);
  if (ma && mb) {
    if (ma[1] !== mb[1]) return ma[1].localeCompare(mb[1]);
    const na = parseInt(ma[2], 10);
    const nb = parseInt(mb[2], 10);
    if (na !== nb) return na - nb;
    return ma[3].localeCompare(mb[3]);
  }
  return sa.localeCompare(sb);
}

export function formatLineDisplay(lineCode?: string, lineName?: string): string {
  const lc = String(lineCode || '').trim();
  let ln = String(lineName || '').trim();
  if (!ln) return lc;
  if (lc) {
    const escaped = lc.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    ln = ln.replace(new RegExp(`^(?:${escaped}\\s+)+`, 'i'), `${lc} `);
    if (ln.toUpperCase().startsWith(lc.toUpperCase())) return ln;
    return `${lc} ${ln}`;
  }
  return ln;
}

export function isJobInFreezeZone(job: ApsJob, freezeDays: number, freezeMode = 'hybrid'): boolean {
  const supUnfrozen = Boolean((job as unknown as Record<string, unknown>).supervisor_unfrozen);
  if (supUnfrozen && !job.is_frozen) return false;
  if (job.is_frozen || job.locked) return true;
  if (freezeMode === 'order_status') return false;
  if (freezeDays > 0 && job.start_day !== null && job.start_day < freezeDays) return true;
  return false;
}

export function isJobQmsHeld(job: ApsJob): boolean {
  const rec = job as unknown as Record<string, unknown>;
  return Boolean(rec.qms_blocked) || Number(rec.qms_quarantined_qty || 0) > 0;
}

export function getJobTone(job: ApsJob, freezeDays: number, simChanged: boolean): JobTone {
  if (job.freeze_broken_by_downtime) return 'sim';
  if (isJobInFreezeZone(job, freezeDays)) return 'locked';
  if (simChanged) return 'sim';
  if (job.status === '缺料待排' || job.kitting_status === '缺料' || job.kitting_status === '部分齐套' || isJobQmsHeld(job)) return 'shortage';
  if (job.status === '排不下' || job.status === '产能溢出') return 'overflow';
  if (job.on_time === false) return 'late';
  return 'normal';
}

export function toneLabel(tone: JobTone): string {
  if (tone === 'locked') return '冻结锁定';
  if (tone === 'sim') return '推演草稿';
  if (tone === 'shortage') return '缺料拦截';
  if (tone === 'overflow') return '产能溢出（排不下）';
  if (tone === 'late') return '预计延期';
  return '正常排产';
}

export function tonePill(tone: JobTone): string {
  if (tone === 'locked') return 'pill pill-lock';
  if (tone === 'sim') return 'pill pill-sim';
  if (tone === 'shortage') return 'pill pill-warn';
  if (tone === 'overflow') return 'pill pill-warn';
  if (tone === 'late') return 'pill pill-risk';
  return 'pill pill-ok';
}

export function shiftShortLabel(cell: DailyCalendarCell): string {
  if (cell.is_off) return cell.is_custom ? '已停线' : '周日休';
  if (cell.is_overloaded) return `超${Math.round(cell.load_pct)}%`;
  if (cell.shift_mode === 'double_shift') return '双班';
  if (cell.shift_mode === 'triple_shift') return '三班';
  if (cell.overtime_hours > 0 && cell.is_custom) return `+${cell.overtime_hours}h`;
  return `${Math.round(cell.used_hours)}/${Math.round(cell.cap_hours)}h`;
}

export function formatShiftClock(offsetHours: number, shiftStartHour = 8): string {
  const safeOffset = Math.max(0, Number.isFinite(offsetHours) ? offsetHours : 0);
  const totalMin = Math.round((shiftStartHour + safeOffset) * 60);
  const hh = Math.floor(totalMin / 60) % 24;
  const mm = totalMin % 60;
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
}
