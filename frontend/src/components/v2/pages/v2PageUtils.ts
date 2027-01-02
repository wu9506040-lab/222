import type {
  V2ContextData,
  V2PlanningStagesData,
  V2Stage1DemandSources,
  V2Stage2NetRequirements,
  V2Stage3Mps,
  V2Stage4Aps,
  V2WorkOrder,
} from '../../../utils/v2Api';

export function stage1Of(stages: V2PlanningStagesData | null): V2Stage1DemandSources | null {
  return stages?.stage1_demand_sources || stages?.stages?.stage1_demand_sources || null;
}
export function stage2Of(stages: V2PlanningStagesData | null): V2Stage2NetRequirements | null {
  return stages?.stage2_net_requirements || stages?.stages?.stage2_net_requirements || null;
}
export function stage3Of(stages: V2PlanningStagesData | null): V2Stage3Mps | null {
  return stages?.stage3_mps || stages?.stages?.stage3_mps || null;
}
export function stage4Of(stages: V2PlanningStagesData | null): V2Stage4Aps | null {
  return stages?.stage4_aps || stages?.stages?.stage4_aps || null;
}

export function shortDate(value: string | undefined | null): string {
  return value ? String(value).slice(5) : '';
}

export function itemNameOf(ctx: V2ContextData | null, code: string): string {
  const fg = (ctx?.items || []).find((it) => it.item_code === code);
  if (fg?.item_name) return fg.item_name;
  const raw = (ctx?.raw_items || []).find((it) => it.item_code === code);
  return raw?.item_name || code;
}

export function itemUnitOf(ctx: V2ContextData | null, code: string | null | undefined): string {
  if (!ctx || !code) return '单位';
  const fg = (ctx.items || []).find((it) => it.item_code === code);
  if (fg?.base_uom) return fg.base_uom;
  const raw = (ctx.raw_items || []).find((it) => it.item_code === code);
  return raw?.base_uom || '单位';
}

export function rawUnitOf(ctx: V2ContextData | null, code: string | null | undefined): string {
  if (!ctx || !code) return '';
  const raw = (ctx.raw_items || []).find((it) => it.item_code === code);
  return raw?.base_uom || '';
}

export function fgUnit(ctx: V2ContextData | null): string {
  if (!ctx || !ctx.items.length) return '单位';
  const units = Array.from(new Set(ctx.items.map((it) => String(it.base_uom || '').trim()).filter(Boolean)));
  return units.length === 1 ? units[0] : '单位';
}

export function collectWorkOrders(stages: V2PlanningStagesData | null): Array<V2WorkOrder & { date: string }> {
  const s4 = stage4Of(stages);
  const out: Array<V2WorkOrder & { date: string }> = [];
  Object.values(s4?.by_line || {}).forEach((line) => {
    Object.values(line.by_date || {}).forEach((day) => {
      (day.work_orders || []).forEach((wo) => {
        out.push({ ...wo, date: wo.calendar_date || day.calendar_date });
      });
    });
  });
  return out;
}
