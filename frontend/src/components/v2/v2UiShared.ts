import type { V2ContextData, V2PlanData, V2WorkOrderPackage } from '../../utils/v2Api';

export function unitForItem(ctx: V2ContextData | null, itemCode?: string | null): string {
  if (!ctx) return '单位';
  const fg = ctx.items.find((it) => it.item_code === itemCode);
  if (fg?.base_uom) return fg.base_uom;
  const raw = ctx.raw_items.find((it) => it.item_code === itemCode);
  if (raw?.base_uom) return raw.base_uom;
  return '单位';
}

export function aggregateUnit(ctx: V2ContextData | null): string {
  if (!ctx || !ctx.items.length) return '单位';
  const units = Array.from(new Set(ctx.items.map((it) => String(it.base_uom || '').trim()).filter(Boolean)));
  return units.length === 1 ? units[0] : '单位';
}

export function downloadJsonPackage(pkg: V2WorkOrderPackage | Record<string, unknown>, filename: string): void {
  const blob = new Blob([JSON.stringify(pkg, null, 2)], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** 方案物理量差异（成本单价未配置时用于替代虚假 0.00 元）。 */
export function planPhysicalLine(plan: V2PlanData, unit: string): string {
  const k = plan.kpis;
  return `加班 ${Number(k.overtime_hours || 0).toFixed(2)}h · 换型 ${Math.round(Number(k.changeover_count || 0))} 次/${Math.round(Number(k.changeover_minutes || 0))} 分 · 缺口 ${Math.round(Number(k.shortage_qty || 0))} ${unit}`;
}

export function costRatesConfigured(plan: V2PlanData | null | undefined): boolean {
  return Boolean(plan?.financials?.cost_rates_configured);
}
