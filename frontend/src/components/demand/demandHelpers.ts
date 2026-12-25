import type { Activity, RollingWindow } from './demandTypes';

export const DEMAND_WINDOW_LABEL: Record<RollingWindow, string> = {
  4: '未来 1 个月',
  8: '未来 2 个月',
  13: '未来 3 个月',
  26: '未来半年',
  52: '近2年（历史1年+预测1年）',
};

export function windowSplit(w: RollingWindow): { histN: number; futureN: number } {
  if (w === 4) return { histN: 4, futureN: 4 };
  if (w === 13) return { histN: 4, futureN: 13 };
  if (w === 26) return { histN: 8, futureN: 26 };
  if (w === 52) return { histN: 52, futureN: 52 };
  return { histN: 4, futureN: 8 };
}

/** 生成等间距的细粒度规整刻度（1/1.2/1.5/2/2.5/3/4/5/6/8/10），兼顾饱满填充与规整可读。 */
export function buildNiceTicks(minVal: number, maxVal: number, segments = 5): { domain: [number, number]; ticks: number[] } {
  const safeMin = Math.max(0, minVal);
  const span = Math.max(maxVal - safeMin, Math.max(Math.abs(maxVal) * 0.05, 1));
  const rawStep = span / segments;
  const mag = 10 ** Math.floor(Math.log10(Math.max(rawStep, 1e-9)));
  const norm = rawStep / mag;
  const candidates = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10];
  const niceNorm = candidates.find((c) => norm <= c) ?? 10;
  const step = niceNorm * mag;
  const lo = Math.max(0, Math.floor(safeMin / step) * step);
  const hi = Math.ceil(maxVal / step) * step;
  const ticks: number[] = [];
  const count = Math.max(3, Math.min(7, Math.round((hi - lo) / step)));
  for (let i = 0; i <= count; i += 1) {
    ticks.push(Number((lo + step * i).toFixed(6)));
  }
  return { domain: [ticks[0], ticks[ticks.length - 1]], ticks };
}

export function addDaysIso(iso: string, days: number): string {
  const parts = iso.slice(0, 10).split('-').map(Number);
  const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2] + days));
  return dt.toISOString().slice(0, 10);
}

export function activityId(a: Activity): string {
  return `${a.event_id}-${a.start_week}`;
}

export function skuOfNode(id: string): string {
  const parts = id.split(':');
  return parts[0] === 'wh' || parts[0] === 'spu' || parts[0] === 'sku' ? parts[1] || '' : '';
}

export function ciBandLabel(level: number): string {
  if (level === 80) return 'P10–P90';
  if (level === 90) return 'P5–P95';
  if (level === 95) return 'P2–P98';
  const lo = Math.max(1, Math.round((100 - level) / 2));
  return `P${lo}–P${100 - lo}`;
}

export function weekLabel(iso: string): string {
  return iso ? iso.slice(5).replace('-', '/') : '—';
}

export function monthKey(iso: string): string {
  return iso.slice(0, 7);
}
