/**
 * U8 + 附录 B：全站统一数字、金额、百分比与北京时间 (UTC+8) 格式化工具。
 */

const CST_OFFSET_MS = 8 * 60 * 60 * 1000;

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n);
}

/**
 * 将后端存储的 UTC 时间字符串（如 "2026-12-31 09:15:22" 或 ISO "...Z"）
 * 统一格式化为北京时间 (UTC+8) "YYYY-MM-DD HH:mm"。
 * 若输入已带明确时区偏移（如 +08:00），则直接按该时间戳转 UTC+8，避免重复加 8 小时。
 */
export function formatDateTimeCST(raw: string | null | undefined, withSeconds = false): string {
  const s = String(raw || '').trim();
  if (!s) return '—';
  // Pure date "YYYY-MM-DD" without time: return as-is
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;

  let normalized = s.replace(' ', 'T');
  // Backend SQLite/Python utcnow() emits naive "YYYY-MM-DD HH:MM:SS" -> treat as UTC
  const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(normalized);
  if (!hasTz && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(normalized)) {
    normalized = `${normalized}Z`;
  }

  const ms = Date.parse(normalized);
  if (Number.isNaN(ms)) return s;

  const d = new Date(ms + CST_OFFSET_MS);
  const y = d.getUTCFullYear();
  const mo = pad2(d.getUTCMonth() + 1);
  const day = pad2(d.getUTCDate());
  const hh = pad2(d.getUTCHours());
  const mm = pad2(d.getUTCMinutes());
  if (withSeconds) {
    const ss = pad2(d.getUTCSeconds());
    return `${y}-${mo}-${day} ${hh}:${mm}:${ss}`;
  }
  return `${y}-${mo}-${day} ${hh}:${mm}`;
}

export function formatCompactMoneyYuan(yuan: number | null | undefined): string {
  if (yuan === null || yuan === undefined || !Number.isFinite(yuan)) return '—';
  const abs = Math.abs(yuan);
  const sign = yuan < 0 ? '-' : '';
  if (abs >= 100_000_000) {
    return `${sign}¥${(abs / 100_000_000).toFixed(2)}亿`;
  }
  if (abs >= 10_000) {
    return `${sign}¥${(abs / 10_000).toFixed(1)}万`;
  }
  return `${sign}¥${Math.round(abs).toLocaleString('zh-CN')}`;
}

export function formatPct(val: number | null | undefined, digits = 1): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  return `${Number(val).toFixed(digits)}%`;
}

export function formatQty(val: number | null | undefined, uom = '箱', digits = 0): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  const formatted = Number(val).toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  return uom ? `${formatted} ${uom}` : formatted;
}
