/**
 * 全站统一时序图表工具引擎（对标 SAP IBP / o9 / Datawrapper / ECharts / TradingView）：
 * - 自适应时间粒度（自动 / 周 / 月 / 季）
 * - 聚合口径（总量 / 周均，彻底消除 4 周月 vs 5 周月假波浪与首尾残月断崖）
 * - 双层自然日历 X 轴布局（第一行自然月/日或中文月，第二行仅在首刻度与跨年边界加粗标四位年份，彻底去除轴上反直觉 W 码）
 * - 数学保证末端刻度永不与前一个刻度撞车重叠
 * - 不完整周期识别（残月 / 残季标注）与节假日标签防碰撞抽稀
 * - 零负零归零工具与日期区间合法性校验
 */

export type GranularityChoice = 'auto' | 'week' | 'month' | 'quarter';
export type EffectiveGranularity = 'week' | 'month' | 'quarter';
export type AggregationMode = 'sum' | 'weekly_avg';

export function resolveGranularity(choice: GranularityChoice, weekCount: number): EffectiveGranularity {
  if (choice !== 'auto') return choice;
  if (weekCount > 78) return 'quarter';
  if (weekCount > 20) return 'month';
  return 'week';
}

export function granularityLabel(g: EffectiveGranularity): string {
  if (g === 'quarter') return '季';
  if (g === 'month') return '月';
  return '周';
}

export function monthKeyOf(isoDate: string): string {
  return isoDate.slice(0, 7);
}

export function quarterKeyOf(isoDate: string): string {
  const y = isoDate.slice(0, 4);
  const m = Number(isoDate.slice(5, 7)) || 1;
  const q = Math.ceil(m / 3);
  return `${y}-Q${q}`;
}

/** 从任意 ISO 日期 / YYYY-MM / YYYY-Q# 键中提取 4 位年份 */
export function extractYear(key: string): string {
  const m = /^(\d{4})/.exec((key || '').trim());
  return m ? m[1] : '';
}

/** 统一自然日历短刻度（不含年份，年份由第二层锚点行单独展示） */
export function formatCalendarTickLabel(
  isoOrKey: string,
  granularity: EffectiveGranularity,
  partialWeeks?: number,
): string {
  if (!isoOrKey) return '—';
  const suffix = partialWeeks && partialWeeks > 0 ? `(${partialWeeks}周)` : '';
  if (granularity === 'quarter') {
    const qm = /Q([1-4])/.exec(isoOrKey);
    return qm ? `Q${qm[1]}${suffix}` : `${isoOrKey}${suffix}`;
  }
  if (granularity === 'month') {
    const mm = /^\d{4}-(\d{2})/.exec(isoOrKey);
    const mNum = mm ? Number(mm[1]) : 0;
    return mNum >= 1 && mNum <= 12 ? `${mNum}月${suffix}` : `${isoOrKey.slice(5, 7)}月${suffix}`;
  }
  // week：自然日历 MM/DD，不再拼接反直觉 ISO W 码
  const dm = /^\d{4}-(\d{2})-(\d{2})/.exec(isoOrKey);
  return dm ? `${dm[1]}/${dm[2]}` : isoOrKey;
}

export function formatQuarterAxis(qk: string): string {
  return qk.replace('-', ' ');
}

export function isPartialPeriod(granularity: EffectiveGranularity, bucketWeeks: number): boolean {
  if (granularity === 'month') return bucketWeeks > 0 && bucketWeeks < 4;
  if (granularity === 'quarter') return bucketWeeks > 0 && bucketWeeks < 11;
  return false;
}

/**
 * 动态计算横轴刻度显示索引：
 * 数学保证最右侧末刻度与倒数第二个可见刻度之间至少保持 0.72 * step 的安全间距，彻底杜绝末端撞车。
 */
export function shouldShowAxisTick(index: number, total: number, maxTicks = 11): boolean {
  if (total <= 0) return false;
  if (total <= maxTicks) return true;
  const step = Math.ceil((total - 1) / Math.max(1, maxTicks - 1));
  if (index === 0) return true;
  if (index === total - 1) return true;
  const minEndGap = Math.max(2, Math.ceil(step * 0.72));
  if (total - 1 - index < minEndGap) return false;
  return index % step === 0;
}

export interface DualLayerAxisLayout {
  /** 需要显示第一行日期刻度的索引集合 */
  visibleTickIndices: Set<number>;
  /** 需要显示第二行加粗四位年份的索引 -> 年份文本（首个可见刻度 + 每次跨年后的首个可见刻度） */
  yearAnchorByIndex: Map<number, string>;
  /** 跨年分隔竖线所在的数据索引列表（year[i] !== year[i-1]） */
  yearBoundaryIndices: number[];
}

/**
 * 计算双层自然日历 X 轴布局（对标 Datawrapper / ECharts / TradingView）：
 * - visibleTickIndices：防碰撞抽稀后的自然日期刻度
 * - yearAnchorByIndex：首个刻度 + 每次跨入新年的首个可见刻度标注完整 4 位年份（如 2026 / 2027）
 * - yearBoundaryIndices：精确跨年位置索引，供图表绘制极淡跨年纵向参考线
 */
export function computeDualLayerAxisLayout(
  isoKeys: string[],
  maxTicks = 11,
): DualLayerAxisLayout {
  const total = isoKeys.length;
  const visibleTickIndices = new Set<number>();
  const yearAnchorByIndex = new Map<number, string>();
  const yearBoundaryIndices: number[] = [];

  for (let i = 0; i < total; i++) {
    if (shouldShowAxisTick(i, total, maxTicks)) {
      visibleTickIndices.add(i);
    }
    if (i > 0) {
      const yPrev = extractYear(isoKeys[i - 1]);
      const yCur = extractYear(isoKeys[i]);
      if (yPrev && yCur && yCur !== yPrev) {
        yearBoundaryIndices.push(i);
      }
    }
  }

  let lastLabeledYear = '';
  const sortedVisible = Array.from(visibleTickIndices).sort((a, b) => a - b);
  for (const idx of sortedVisible) {
    const yr = extractYear(isoKeys[idx]);
    if (yr && yr !== lastLabeledYear) {
      yearAnchorByIndex.set(idx, yr);
      lastLabeledYear = yr;
    }
  }

  return { visibleTickIndices, yearAnchorByIndex, yearBoundaryIndices };
}

/**
 * 高密度图表自动隐藏背景柱子（对标 Power BI 规范：>24 个点时用纯折线避免柱子成栅栏）。
 */
export function shouldAutoHideBars(pointCount: number): boolean {
  return pointCount > 24;
}

/**
 * 长区间自动启用底部 Brush 缩放滑块。
 */
export function shouldShowBrush(pointCount: number): boolean {
  return pointCount > 16;
}

/**
 * 节假日/大促标签防重复与防碰撞抽稀：
 * 1) 相邻同文案去重；
 * 2) 高密度区间内保证任意两个展示的节假日标签之间至少间隔 minGap 个槽位。
 */
export function pickVisibleHolidayIndices(
  labels: Array<string | null | undefined>,
  totalPoints: number,
): Set<number> {
  const visible = new Set<number>();
  const minGap = totalPoints > 44 ? 5 : totalPoints > 28 ? 4 : totalPoints > 18 ? 3 : totalPoints > 12 ? 2 : 1;
  let lastShownIdx = -999;
  let lastShownText = '';

  labels.forEach((raw, idx) => {
    const txt = (raw || '').trim();
    if (!txt) return;
    if (txt === lastShownText && idx - lastShownIdx <= Math.max(2, minGap)) return;
    if (idx - lastShownIdx < minGap) return;
    visible.add(idx);
    lastShownIdx = idx;
    lastShownText = txt;
  });

  return visible;
}

/** 彻底消除 JavaScript -0 显示为 "-0" 的问题 */
export function zeroSafe(n: number): number {
  if (!Number.isFinite(n) || Math.abs(n) < 1e-9) return 0;
  return n;
}

export interface DateRangeCheck {
  valid: boolean;
  error?: string;
  isFormatError?: boolean;
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
function _isRealIsoDate(s: string): boolean {
  if (!ISO_DATE_RE.test(s)) return false;
  const dt = new Date(`${s}T00:00:00Z`);
  return !Number.isNaN(dt.getTime()) && dt.toISOString().slice(0, 10) === s;
}

export function validateDateRange(start: string, end: string): DateRangeCheck {
  if (start && !_isRealIsoDate(start.trim())) {
    return { valid: false, isFormatError: true, error: `开始日期「${start}」格式非法，须为 YYYY-MM-DD` };
  }
  if (end && !_isRealIsoDate(end.trim())) {
    return { valid: false, isFormatError: true, error: `结束日期「${end}」格式非法，须为 YYYY-MM-DD` };
  }
  if (start && end && start > end) {
    return {
      valid: false,
      error: `结束日期（${end}）不能早于开始日期（${start}），请重新选择或点击自动对调。`,
    };
  }
  return { valid: true };
}
