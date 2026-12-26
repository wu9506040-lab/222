import AccountabilityCard from '../components/AccountabilityCard';
import TraceNumber from '../components/TraceNumber';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Area, Bar, Brush, CartesianGrid, ComposedChart, Line, ReferenceArea, ReferenceDot, ReferenceLine,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import { apiGet, apiPost, fmtNum, isAbortError, prefetchGet } from '../api/client';
import { ChartTooltipCard, TooltipRow } from '../components/ChartUtils';
import { renderForecastSeamDivider, renderForecastZoneBg } from '../components/ForecastSeamOverlay';
import {
  type AggregationMode,
  type EffectiveGranularity,
  type GranularityChoice,
  granularityLabel,
  isPartialPeriod,
  monthKeyOf,
  pickVisibleHolidayIndices,
  quarterKeyOf,
  resolveGranularity,
  shouldAutoHideBars,
  computeDualLayerAxisLayout,
  formatCalendarTickLabel,
  shouldShowBrush,
  validateDateRange,
} from '../utils/timeSeries';
import { InfoTip } from '../components/InfoTip';
import { RichHoverCard, type HoverRow } from '../components/RichHoverCard';
import { SlideDrawer } from '../components/SlideDrawer';
import { TermTip } from '../components/TermTip';
import { useAppContext, useAsOfDate, useFactoryLabel, useUnitConfig } from '../store/AppContext';
import ChartToolbarActions from '../components/ChartToolbarActions';
import { formatWeekTooltipTitle } from '../utils/weekFormat';

interface SeasonAnchor {
  tag: string;
  short: string;
  tone: 'peak' | 'trough';
  reason: string;
}

interface BalancePoint {
  week: string;
  label: string;
  phase: 'history' | 'forecast';
  actual_sales: number | null;
  actual_output: number | null;
  actual_output_source?: string;
  planned_output: number | null;
  aps_scheduled_output?: number | null;
  prebuild_in_qty?: number | null;
  prebuild_use_qty?: number | null;
  prebuild_buffer_qty?: number | null;
  effective_supply_qty?: number | null;
  net_gap_after_prebuild?: number | null;
  forecast_need: number | null;
  baseline_need?: number | null;
  p10: number | null;
  p90: number | null;
  effective_capacity: number | null;
  design_capacity: number | null;
  gap: number | null;
  bottleneck_gap?: number | null;
  plan_source?: 'history' | 'aps' | 'rccp';
  demand_hours?: number | null;
  available_hours?: number | null;
  bottleneck_load_pct?: number | null;
  bottleneck_line?: string;
  mix_cases_per_hour?: number | null;
  season_anchor?: SeasonAnchor | null;
  yoy_shift_note?: string;
}

interface AlertResolution {
  alert_id: string;
  playbook_type: string;
  title: string;
  resolved_at: string;
  receipt_text: string;
}

interface AlertItem {
  id: string;
  category: string;
  level: string;
  title: string;
  detail: string;
  impact_profit: number;
  impact_cash: number;
  impact_text: string;
  scenario: string;
  playbook_type?: string;
  focus_week?: string;
  target_route?: string;
  target_query?: string;
  sub_items?: { sku_id: string; sku_name: string; on_hand: number; life_usage_pct: number; status: string; capital: number }[];
  playbook_params?: Record<string, unknown>;
}

interface CockpitV3 {
  version: string;
  aps_version: string;
  mode: string;
  factory: string;
  category?: string;
  window_meta?: {
    total_weeks: number;
    history_weeks: number;
    future_weeks: number;
    anchor_week: string;
  };
  kpis: {
    forecast_12w_total: number;
    forecast_12w_weeks: number;
    backtest_wape_pct: number;
    aps_otd_pct: number;
    aps_load_pct: number;
    aps_total_jobs: number;
    aps_on_time_jobs: number;
    aps_late_jobs: number;
    aps_scheduled_hours: number;
    aps_available_hours: number;
    shortage_work_orders: number;
    low_inventory_skus: number;
    shortage_materials: number;
    inventory_coverage_days: number;
    gross_profit_8w: number;
    revenue_8w: number;
    gross_margin_pct: number;
    target_profit_8w: number;
    target_revenue_8w: number;
    target_achieve_pct: number;
    kitting_rate_pct?: number;
    bottleneck_line_code?: string;
    bottleneck_line_name?: string;
    bottleneck_load_pct?: number;
    aps_setup_cip_hours?: number;
    line_load_bars?: { line_code: string; line_name: string; load_pct: number; shortage_jobs?: number; risk_jobs?: number }[];
    revenue_locked: number;
    revenue_forecast: number;
    locked_pct: number;
    fill_rate_pct: number;
    fill_target_pct: number;
    material_gap_orders: number;
    material_gap_units: number;
    capacity_gap_units: number;
    net_gap_after_prebuild?: number;
    prebuild_resolved_units?: number;
    kitting_reconciliation?: {
      gross_shortage_materials?: number;
      in_transit_covered_materials?: number;
      net_true_shortage_materials?: number;
      qms_hold_blocked_mos?: number;
      bom_blocked_mos?: number;
      aps_blocked_mos?: number;
      one_line_summary?: string;
    };
    kitting_truth_summary?: {
      in_transit_covered_count?: number;
      true_shortage_count?: number;
      qms_blocked_mo_count?: number;
      scheduled_kitted_eta_conflict_count?: number;
      fefo_enabled?: boolean;
    };
    inventory_total_qty: number;
    inventory_on_hand_qty: number;
    inventory_transit_qty: number;
    inventory_slow_qty: number;
    inventory_slow_value: number;
    inventory_value: number;
    inventory_dos_days: number;
    inventory_split: { normal_pct: number; transit_pct: number; slow_pct: number };
    wape_4w: number;
    backtest_accuracy_pct: number;
    bias_4w: number;
    bias_state: string;
    avg_price: number;
    avg_cost: number;
    avg_margin_per_unit: number;
    future8_weeks: number;
    fill_breakdown?: { key: string; label: string; count: number; qty: number; mo_ids?: string[] }[];
    aps_fill_total_jobs?: number;
    aps_fill_late_jobs?: number;
    aps_fill_overflow_jobs?: number;
    aps_fill_shortage_jobs?: number;
    aps_fill_other_jobs?: number;
    aps_14d_on_time_revenue?: number;
    aps_14d_total_revenue?: number;
    low_inventory_sku_wh_pairs?: number;
  };
  balance_trend: BalancePoint[];
  capacity_standard_hours?: {
    model: string;
    formula: string;
    weeks: { week: string; demand_qty: number; demand_hours: number; available_hours: number; effective_capacity_cases: number; design_capacity_cases: number; planned_output_cases: number; bottleneck_gap_cases: number; load_pct: number; bottleneck_line: string; mix_cases_per_hour: number }[];
  };
  inventory_trend: {
    week: string;
    label: string;
    phase: string;
    inventory: number | null;
    safety_stock: number | null;
    ss_red_min?: number | null;
    ss_yellow_trigger?: number | null;
    ss_green_max?: number | null;
    ddmrp_zone?: 'red' | 'yellow' | 'green';
    network_dos_days?: number | null;
    bottleneck_wh_dos_days?: number | null;
    bottleneck_wh_code?: string;
    bottleneck_wh_name?: string;
    target_dos_days?: number | null;
    prebuild_in_qty?: number | null;
    prebuild_use_qty?: number | null;
    prebuild_buffer_qty?: number | null;
  }[];
  events: {
    kind: string;
    week: string;
    label: string;
    forecast_need: number;
    effective_capacity: number;
    planned_output: number;
    gap: number;
    delta_pct: number;
    reason: string;
    recommendation: string;
    scenario: string;
  }[];
  alerts: AlertItem[];
  resolved_alerts?: (AlertItem & { resolution: AlertResolution })[];
  alert_summary?: { active: number; resolved: number; total: number };
  range_summary?: {
    active: boolean;
    empty: boolean;
    start?: string;
    end?: string;
    total_weeks?: number;
    history_weeks?: number;
    future_weeks?: number;
    forecast_need_total?: number;
    actual_sales_total?: number;
    supply_gap_total?: number;
    message?: string;
  };
  resource_insights: {
    stockout_top: { sku_id: string; sku_name: string; status?: string; coverage_days: number; gap_days: number; weekly_demand: number; on_hand?: number; in_transit?: number; safety_stock?: number; suggested_replenish_qty?: number; reason?: string; risk_sales_yuan?: number }[];
    overstock_top: { sku_id: string; sku_name: string; on_hand: number; life_usage_pct: number; status: string; capital: number }[];
    bottleneck_line: { line_name: string; load_pct: number; scheduled_hours: number; available_hours: number } | null;
    scarce_material: { material_name: string; gap_qty: number; unit: string; lead_time_days: number } | null;
  };
  category_mix: { category: string; qty: number; share_pct: number }[];
  filter_meta: {
    categories: string[];
    factories: { factory_code: string; factory_name: string }[];
    updated_at: string;
  };
}

type Metric = 'qty' | 'amount';
type ChartView = 'balance' | 'inventory';
type RollingWindow = 6 | 8 | 12 | 17 | 24 | 34 | 52 | 64 | 104;
const COCKPIT_WINDOW_LABEL: Record<RollingWindow, string> = {
  6: '未来 1 个月',
  8: '未来 2 个月',
  12: '近3个月（4周实绩+8周计划）',
  17: '未来 4 个月',
  24: '未来 6 个月',
  34: '未来 8 个月',
  52: '未来 12 个月',
  64: '未来一年',
  104: '近2年（历史1年+预测1年）',
};

interface ChartPoint extends BalancePoint {
  axis: string;
  band: [number, number] | null;
  sim_forecast_need?: number | null;
  sim_effective_capacity?: number | null;
  bucketWeeks?: number;
  isPartial?: boolean;
}

export default function CockpitPage() {
  const { baseUom: _uom, rateUom: _rateUom } = useUnitConfig();
  const factoryLabel = useFactoryLabel();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { version, factory, setFactory, mode, refreshTick, simState, sandbox, startEventSandbox, openGlobalSim, pushToast, currentUser, refreshAll } = useAppContext();
  const asOfDate = useAsOfDate();
  const chartCardRef = useRef<HTMLElement | null>(null);
  const [data, setData] = useState<CockpitV3 | null>(null);
  const [isFetching, setIsFetching] = useState(false);
  const [metric, setMetric] = useState<Metric>(() => (searchParams.get('metric') === 'amount' ? 'amount' : 'qty'));
  const [granularityChoice, setGranularityChoice] = useState<GranularityChoice>(() => {
    const g = searchParams.get('gran');
    return g === 'auto' || g === 'week' || g === 'month' || g === 'quarter' ? g : 'month';
  });
  const [aggMode, setAggMode] = useState<AggregationMode>('weekly_avg');
  const [rollingWindow, setRollingWindow] = useState<RollingWindow>(() => {
    const w = Number(searchParams.get('win'));
    return w === 6 || w === 8 || w === 12 || w === 17 || w === 24 || w === 34 || w === 52 || w === 64 || w === 104 ? w : 104;
  });
  const [dateStart, setDateStart] = useState(() => searchParams.get('from') || '');
  const [dateEnd, setDateEnd] = useState(() => searchParams.get('to') || '');
  const isCustomDateRange = Boolean(dateStart || dateEnd);
  const dateCheck = validateDateRange(dateStart, dateEnd);
  const [category, setCategory] = useState(() => searchParams.get('cat') || 'all');
  const [view, setView] = useState<ChartView>(() => (searchParams.get('view') === 'inventory' ? 'inventory' : 'balance'));
  const capView = 'cases' as 'cases' | 'hours';
  const [scorecardOpen, setScorecardOpen] = useState(false);
  const [expandedDecisionKey, setExpandedDecisionKey] = useState<string | null>(null);
  const [branchBusyKey, setBranchBusyKey] = useState<string | null>(null);
  const [activeBranch, setActiveBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [hiddenSeries, setHiddenSeries] = useState<Set<string>>(() => new Set());
  const [error, setError] = useState('');
  const [fallbackLineBars, setFallbackLineBars] = useState<{ line_code: string; line_name: string; load_pct: number }[]>([]);

  useEffect(() => {
    if (!data) return;
    if (data.kpis.line_load_bars && data.kpis.line_load_bars.length > 0) {
      setFallbackLineBars([]);
      return;
    }
    let alive = true;
    apiGet<{ active_plan?: { line_summary?: { line_code: string; line_name: string; load_pct: number }[] } }>(
      `/aps/overview?factory=${encodeURIComponent(factory)}&horizon_days=14`,
    )
      .then((res) => {
        if (!alive) return;
        const rows = (res?.active_plan?.line_summary || []).slice(0, 7).map((x) => ({
          line_code: String(x.line_code || ''),
          line_name: String(x.line_name || x.line_code || ''),
          load_pct: Number(x.load_pct || 0),
        }));
        setFallbackLineBars(rows);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [data, factory]);

  const hasCustomFilters =
    metric !== 'qty' ||
    granularityChoice !== 'month' ||
    rollingWindow !== 104 ||
    Boolean(dateStart || dateEnd) ||
    category !== 'all' ||
    factory !== 'all' ||
    view !== 'balance';

  const resetFilters = () => {
    setMetric('qty');
    setGranularityChoice('month');
    setRollingWindow(104);
    setDateStart('');
    setDateEnd('');
    setCategory('all');
    setFactory('all');
    setView('balance');
    setSearchParams({}, { replace: true });
  };

  useEffect(() => {
    const next = new URLSearchParams();
    if (metric !== 'qty') next.set('metric', metric);
    if (granularityChoice !== 'month') next.set('gran', granularityChoice);
    if (rollingWindow !== 104) next.set('win', String(rollingWindow));
    if (dateStart) next.set('from', dateStart);
    if (dateEnd) next.set('to', dateEnd);
    if (category !== 'all') next.set('cat', category);
    if (view !== 'balance') next.set('view', view);
    if (next.toString() !== searchParams.toString()) {
      setSearchParams(next, { replace: true });
    }
  }, [metric, granularityChoice, rollingWindow, dateStart, dateEnd, category, view, searchParams, setSearchParams]);

  const toggleSeries = (key: string) => {
    setHiddenSeries((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  useEffect(() => {
    if (!dateCheck.valid) {
      pushToast('err', dateCheck.error || '起止日期无效');
      return;
    }
    const ctrl = new AbortController();
    setError('');
    setIsFetching(true);
    apiGet<CockpitV3>(
      '/cockpit/overview',
      {
        version: version || undefined,
        factory,
        category,
        mode,
        horizon_weeks: rollingWindow,
        start_date: dateStart || undefined,
        end_date: dateEnd || undefined,
      },
      { signal: ctrl.signal },
    )
      .then((res) => {
        if (ctrl.signal.aborted) return;
        setData(res);
        setIsFetching(false);
        if (factory === 'all' && category === 'all' && !dateStart && !dateEnd) {
          window.setTimeout(() => {
            ['DG', 'FS', 'SZ'].forEach((fc) => {
              prefetchGet('/cockpit/overview', {
                version: version || undefined,
                factory: fc,
                category: 'all',
                mode,
                horizon_weeks: rollingWindow,
              });
            });
          }, 300);
        }
      })
      .catch((e) => {
        if (isAbortError(e) || ctrl.signal.aborted) return;
        setIsFetching(false);
        setError((e as Error).message);
      });
    return () => { ctrl.abort(); };
  }, [version, factory, category, mode, rollingWindow, dateStart, dateEnd, dateCheck.valid, refreshTick]);

  const anchorWeek = data?.window_meta?.anchor_week || asOfDate;
  const anchorYear = Number(anchorWeek.slice(0, 4)) || 2026;
  const histCount = data?.window_meta?.history_weeks ?? (rollingWindow === 104 ? 52 : rollingWindow <= 8 ? 2 : rollingWindow >= 56 ? 12 : rollingWindow >= 30 ? 8 : 4);
  const futureCount = data?.window_meta?.future_weeks ?? (rollingWindow === 104 ? 52 : rollingWindow === 6 ? 4 : rollingWindow === 8 ? 6 : rollingWindow === 17 ? 13 : rollingWindow === 24 ? 20 : rollingWindow === 34 ? 26 : rollingWindow === 52 ? 44 : rollingWindow === 64 ? 52 : 8);

  // 小品类自适应精度：数量口径下若筛选结果峰值 < 0.5 万箱（5000 箱），自动切为「箱」整数刻度
  const peakRawQty = useMemo(() => {
    if (!data) return 0;
    const vals: number[] = [];
    if (view === 'balance') {
      data.balance_trend.forEach((p) => {
        [p.actual_sales, p.actual_output, p.planned_output, p.forecast_need, p.p90, p.effective_capacity, p.design_capacity]
          .forEach((v) => { if (v != null && Number.isFinite(v)) vals.push(v); });
      });
    } else {
      data.inventory_trend.forEach((p) => {
        [p.inventory, p.safety_stock].forEach((v) => { if (v != null && Number.isFinite(v)) vals.push(v); });
      });
    }
    return vals.length ? Math.max(...vals) : 0;
  }, [data, view]);

  const useRawCases = metric === 'qty' && peakRawQty > 0 && peakRawQty < 5000;
  const chartUnit = metric === 'amount' ? '万元' : (useRawCases ? _uom : `万${_uom}`);
  const chartFactor = useMemo(() => {
    if (!data) return 1 / 10000;
    if (metric === 'amount') {
      return (view === 'inventory' ? data.kpis.avg_cost : data.kpis.avg_price) / 10000;
    }
    return useRawCases ? 1 : 1 / 10000;
  }, [data, metric, view, useRawCases]);

  const roundVal = (v: number | null, dec: number): number | null =>
    v == null ? null : Number(v.toFixed(dec));

  const rawWeekCount = data?.balance_trend?.length ?? rollingWindow;
  const granularity: EffectiveGranularity = resolveGranularity(granularityChoice, rawWeekCount);
  const effectiveAgg: AggregationMode = granularity === 'week' ? 'sum' : aggMode;

  const points = useMemo<ChartPoint[]>(() => {
    if (!data) return [];
    const raw = data.balance_trend;
    const factor = metric === 'amount' ? data.kpis.avg_price / 10000 : (useRawCases ? 1 : 1 / 10000);
    const dec = useRawCases ? 0 : 2;
    if (granularity === 'week') {
      const result = raw.map<ChartPoint>((p) => ({
        ...p,
        axis: p.week,
        band: p.p10 != null && p.p90 != null
          ? [Number((p.p10 * factor).toFixed(dec)), Number((p.p90 * factor).toFixed(dec))]
          : null,
        actual_sales: roundVal(p.actual_sales == null ? null : p.actual_sales * factor, dec),
        actual_output: roundVal(p.actual_output == null ? null : p.actual_output * factor, dec),
        planned_output: roundVal(p.planned_output == null ? null : p.planned_output * factor, dec),
        aps_scheduled_output: roundVal(p.aps_scheduled_output == null ? null : p.aps_scheduled_output * factor, dec),
        prebuild_in_qty: roundVal(p.prebuild_in_qty == null ? null : p.prebuild_in_qty * factor, dec),
        prebuild_use_qty: roundVal(p.prebuild_use_qty == null ? null : p.prebuild_use_qty * factor, dec),
        prebuild_buffer_qty: roundVal(p.prebuild_buffer_qty == null ? null : p.prebuild_buffer_qty * factor, dec),
        forecast_need: roundVal(p.forecast_need == null ? null : p.forecast_need * factor, dec),
        baseline_need: roundVal(p.baseline_need == null ? null : p.baseline_need * factor, dec),
        effective_capacity: roundVal(p.effective_capacity == null ? null : p.effective_capacity * factor, dec),
        design_capacity: roundVal(p.design_capacity == null ? null : p.design_capacity * factor, dec),
        gap: roundVal(p.gap == null ? null : p.gap * factor, dec),
        bottleneck_gap: roundVal(p.bottleneck_gap == null ? null : p.bottleneck_gap * factor, dec),
      }));
      // 在最后一周历史实绩点（W49 11/30）补写纯绘图衔接点，让预测需求与 P10–P90 置信带从 W49 丝滑展开零断程（Tooltip 仍仅展示历史实绩）
      const lastHist = [...result].reverse().find((p) => p.phase === 'history');
      if (lastHist && lastHist.actual_sales != null) {
        lastHist.forecast_need = lastHist.actual_sales;
        lastHist.band = [lastHist.actual_sales, lastHist.actual_sales];
      }
      return result;
    }
    const groups = new Map<string, BalancePoint[]>();
    raw.forEach((p) => {
      const key = granularity === 'quarter' ? quarterKeyOf(p.week) : monthKeyOf(p.week);
      groups.set(key, [...(groups.get(key) || []), p]);
    });
    const aggregated = Array.from(groups.entries()).map<ChartPoint>(([key, rows]) => {
      const bw = rows.length;
      const div = effectiveAgg === 'weekly_avg' ? Math.max(1, bw) : 1;
      const sum = (pick: (p: BalancePoint) => number | null | undefined) =>
        (rows.reduce((acc, p) => acc + Number(pick(p) || 0), 0) * factor) / div;
      const sumCap = (pick: (p: BalancePoint) => number | null | undefined) => {
        const vals = rows.map(pick).filter((v): v is number => v != null);
        return vals.length ? (vals.reduce((a, b) => a + b, 0) * factor) / div : null;
      };
      const allHistory = rows.every((p) => p.phase === 'history');
      const hasMixed = !allHistory && rows.some((p) => p.phase === 'history');
      const p10 = sum((p) => (p.phase === 'history' ? p.actual_sales : p.p10));
      const p90 = sum((p) => (p.phase === 'history' ? p.actual_sales : p.p90));
      const bandValue: [number, number] | null = allHistory ? null : [Number(p10.toFixed(dec)), Number(p90.toFixed(dec))];
      const effCap = sumCap((p) => p.effective_capacity);
      const desCap = sumCap((p) => p.design_capacity);
      const fcSum = hasMixed
        ? sum((p) => (p.phase === 'history' ? p.actual_sales : p.forecast_need))
        : sum((p) => p.forecast_need);
      const baseVals = rows
        .map((p) => (p.phase === 'history' ? p.actual_sales : p.baseline_need))
        .filter((v): v is number => v != null);
      const baseSum = !allHistory && baseVals.length > 0
        ? (baseVals.reduce((a, b) => a + b, 0) * factor) / div
        : null;
      const planSum = hasMixed
        ? sum((p) => (p.phase === 'history' ? p.actual_output : p.planned_output))
        : sum((p) => p.planned_output);
      const pbInSum = sum((p) => p.prebuild_in_qty ?? 0);
      const pbUseSum = sum((p) => p.prebuild_use_qty ?? 0);
      const bnSum = sum((p) => p.bottleneck_gap ?? 0);
      const partial = isPartialPeriod(granularity, bw);
      return {
        ...rows[0],
        week: granularity === 'quarter' ? key : `${key}-01`,
        label: key,
        axis: key,
        phase: allHistory ? 'history' : 'forecast',
        actual_sales: allHistory ? Number(sum((p) => p.actual_sales).toFixed(dec)) : null,
        actual_output: allHistory ? Number(sum((p) => p.actual_output).toFixed(dec)) : null,
        planned_output: allHistory ? null : Number(planSum.toFixed(dec)),
        aps_scheduled_output: null,
        prebuild_in_qty: allHistory ? 0 : Number(pbInSum.toFixed(dec)),
        prebuild_use_qty: allHistory ? 0 : Number(pbUseSum.toFixed(dec)),
        forecast_need: allHistory ? null : Number(fcSum.toFixed(dec)),
        baseline_need: baseSum == null ? null : Number(baseSum.toFixed(dec)),
        p10: allHistory ? null : Number(p10.toFixed(dec)),
        p90: allHistory ? null : Number(p90.toFixed(dec)),
        effective_capacity: effCap == null ? null : Number(effCap.toFixed(dec)),
        design_capacity: desCap == null ? null : Number(desCap.toFixed(dec)),
        gap: allHistory ? null : Number((fcSum - (effCap || 0)).toFixed(dec)),
        bottleneck_gap: allHistory ? 0 : Number(bnSum.toFixed(dec)),
        band: bandValue,
        season_anchor: rows.find((r) => r.season_anchor)?.season_anchor ?? null,
        bucketWeeks: bw,
        isPartial: partial,
      };
    });
    const lastHistBucket = [...aggregated].reverse().find((p) => p.phase === 'history');
    if (lastHistBucket && lastHistBucket.actual_sales != null) {
      lastHistBucket.forecast_need = lastHistBucket.actual_sales;
      lastHistBucket.band = [lastHistBucket.actual_sales, lastHistBucket.actual_sales];
    }
    return aggregated;
  }, [data, metric, granularity, effectiveAgg, useRawCases, anchorYear]);

  const inventoryPoints = useMemo(() => {
    if (!data) return [];
    const dec = useRawCases ? 0 : 2;
    const raw = data.inventory_trend;
    if (granularity === 'week') {
      return raw.map((p) => ({
        ...p,
        axis: p.week,
        inventory: p.inventory == null ? null : Number((p.inventory * chartFactor).toFixed(dec)),
        safety_stock: p.safety_stock == null ? null : Number((p.safety_stock * chartFactor).toFixed(dec)),
        ss_red_min: p.ss_red_min == null ? null : Number((p.ss_red_min * chartFactor).toFixed(dec)),
        ss_yellow_trigger: p.ss_yellow_trigger == null ? null : Number((p.ss_yellow_trigger * chartFactor).toFixed(dec)),
        ss_green_max: p.ss_green_max == null ? null : Number((p.ss_green_max * chartFactor).toFixed(dec)),
        ddmrp_zone: p.ddmrp_zone,
        prebuild_in_qty: p.prebuild_in_qty == null ? null : Number((p.prebuild_in_qty * chartFactor).toFixed(dec)),
        prebuild_use_qty: p.prebuild_use_qty == null ? null : Number((p.prebuild_use_qty * chartFactor).toFixed(dec)),
        prebuild_buffer_qty: p.prebuild_buffer_qty == null ? null : Number((p.prebuild_buffer_qty * chartFactor).toFixed(dec)),
        network_dos_days: p.network_dos_days ?? null,
        bottleneck_wh_dos_days: p.bottleneck_wh_dos_days ?? null,
        target_dos_days: p.target_dos_days ?? null,
      }));
    }
    const groups = new Map<string, typeof raw>();
    raw.forEach((p) => {
      const key = granularity === 'quarter' ? quarterKeyOf(p.week) : monthKeyOf(p.week);
      groups.set(key, [...(groups.get(key) || []), p]);
    });
    return Array.from(groups.entries()).map(([key, rows]) => {
      const endRow = rows[rows.length - 1];
      const div = effectiveAgg === 'weekly_avg' ? Math.max(1, rows.length) : 1;
      const sumFlow = (pick: (x: typeof endRow) => number | null | undefined) =>
        Number(((rows.reduce((a, x) => a + Number(pick(x) || 0), 0) * chartFactor) / div).toFixed(dec));
      return {
        ...endRow,
        week: granularity === 'quarter' ? key : `${key}-01`,
        axis: key,
        phase: rows.every((x) => x.phase === 'history') ? 'history' : 'forecast',
        inventory: endRow.inventory == null ? null : Number((endRow.inventory * chartFactor).toFixed(dec)),
        safety_stock: endRow.safety_stock == null ? null : Number((endRow.safety_stock * chartFactor).toFixed(dec)),
        ss_red_min: endRow.ss_red_min == null ? null : Number((endRow.ss_red_min * chartFactor).toFixed(dec)),
        ss_yellow_trigger: endRow.ss_yellow_trigger == null ? null : Number((endRow.ss_yellow_trigger * chartFactor).toFixed(dec)),
        ss_green_max: endRow.ss_green_max == null ? null : Number((endRow.ss_green_max * chartFactor).toFixed(dec)),
        ddmrp_zone: endRow.ddmrp_zone,
        prebuild_in_qty: sumFlow((x) => x.prebuild_in_qty),
        prebuild_use_qty: sumFlow((x) => x.prebuild_use_qty),
        prebuild_buffer_qty: sumFlow((x) => x.prebuild_buffer_qty),
        network_dos_days: endRow.network_dos_days ?? null,
        bottleneck_wh_dos_days: endRow.bottleneck_wh_dos_days ?? null,
        target_dos_days: endRow.target_dos_days ?? null,
      };
    });
  }, [data, chartFactor, useRawCases, granularity, effectiveAgg, anchorYear]);

  const dosYAxisCfg = useMemo(() => {
    const vals: number[] = [];
    inventoryPoints.forEach((p) => {
      [p.network_dos_days, p.bottleneck_wh_dos_days, p.target_dos_days].forEach((v) => {
        if (v != null && Number.isFinite(v)) vals.push(v);
      });
    });
    const maxDos = vals.length ? Math.max(...vals) : 14;
    const rawStep = Math.max(2, Math.ceil((maxDos * 1.15) / 4 / 2) * 2);
    const ticks = [0, 1, 2, 3, 4].map((i) => i * rawStep);
    return { domain: [0, ticks[ticks.length - 1]] as [number, number], ticks };
  }, [inventoryPoints]);

  const bottleneckWhShortName = useMemo(() => {
    const raw = data?.inventory_trend?.find((p) => p.bottleneck_wh_name)?.bottleneck_wh_name || '';
    return raw ? raw.replace(/华南|华东|华北|中转仓|分仓/g, '').trim() || raw : '';
  }, [data]);



  const forecastPoints = points.filter((p) => p.phase === 'forecast');
  const firstForecast = forecastPoints[0];
  const lastForecast = forecastPoints[forecastPoints.length - 1];
  const invForecastPoints = inventoryPoints.filter((p) => p.phase === 'forecast');
  const firstInvForecast = invForecastPoints[0];
  const lastInvForecast = invForecastPoints[invForecastPoints.length - 1];
  // 分界色条与 Recharts 绘图区同源几何：主图 margin 左 12 + YAxis 54 = 66px，右 66px；橙色今日线位于首个预测点前的类目分界（历史点数 / 总点数）。
  const cockpitTotalPoints = view === 'balance' ? points.length : inventoryPoints.length;
  const cockpitHistPoints = view === 'balance'
    ? points.filter((p) => p.phase === 'history').length
    : inventoryPoints.filter((p) => p.phase === 'history').length;
  const cockpitSeamFrac = cockpitTotalPoints > 0 ? cockpitHistPoints / cockpitTotalPoints : 0.5;

  const eventByWeek = useMemo(() => {
    const map = new Map<string, NonNullable<CockpitV3['events']>[number]>();
    data?.events.forEach((e) => map.set(e.week, e));
    return map;
  }, [data]);

  const sim = simState.active && simState.result && !simState.result.needs_clarification ? simState.result : null;
  const sbActive = Boolean(sandbox.active && sandbox.data);
  const showSimLine = Boolean(sim || sbActive);
  const simDemandOn = Boolean(
    (sim && (simState.affected.demand || sim.diff.new_forecast_sum !== sim.diff.old_forecast_sum))
    || (sbActive && (sandbox.data?.comparison?.delta?.gap_cases ?? 0) !== 0),
  );
  const simRatio = sim && sim.diff.old_forecast_sum > 0
    ? sim.diff.new_forecast_sum / sim.diff.old_forecast_sum
    : sbActive && (sandbox.data?.comparison?.formal?.demand_total_qty ?? 0) > 0
      ? (sandbox.data?.comparison?.sandbox?.demand_total_qty ?? 0) / (sandbox.data?.comparison?.formal?.demand_total_qty ?? 1)
      : 1;
  const displayPoints = useMemo(() => {
    if (!sim && !sbActive) return points;
    const capDeltaRatio = sim?.event_type === 'factory' ? 0.92 : 1;
    const lastHistWeek = [...points].reverse().find((p) => p.phase === 'history')?.week;
    const sbMatrix = (sandbox.data?.demand_board as { matrix?: { week_start: string; consensus_qty: number }[] } | undefined)?.matrix;
    const sbWeekMap = new Map<string, number>();
    if (sbActive && Array.isArray(sbMatrix)) {
      sbMatrix.forEach((m) => sbWeekMap.set(m.week_start, Number(m.consensus_qty || 0)));
    }
    const dec = useRawCases ? 0 : 2;
    return points.map((p) => {
      const sbRaw = sbWeekMap.get(p.week);
      const sbScaled = sbRaw != null && category === 'all' && granularity === 'week'
        ? Number((sbRaw * chartFactor).toFixed(dec))
        : null;
      return {
        ...p,
        sim_forecast_need:
          p.phase === 'history'
            ? (p.week === lastHistWeek && p.actual_sales != null ? p.actual_sales : null)
            : sbScaled != null
              ? sbScaled
              : p.forecast_need == null
                ? null
                : Number((p.forecast_need * (simRatio !== 1 ? simRatio : 1.04)).toFixed(dec)),
        sim_effective_capacity:
          p.effective_capacity == null || p.phase === 'history'
            ? null
            : Number((p.effective_capacity * capDeltaRatio).toFixed(dec)),
      };
    });
  }, [points, sim, sbActive, sandbox.data, simRatio, useRawCases, category, granularity, chartFactor]);

  const chartDataPoints = useMemo(() => {
    const withLoadPct = (arr: typeof displayPoints) =>
      arr.map((p) => {
        const eff = Number(p.effective_capacity ?? 0);
        const dem = Number(p.phase === 'history' ? (p.actual_sales ?? p.actual_output ?? 0) : (p.forecast_need ?? p.planned_output ?? 0));
        const pct = eff > 0 ? Math.min(130, Number(((dem / eff) * 100).toFixed(1))) : null;
        return { ...p, load_pct_line: pct };
      });
    if (capView === 'cases') return withLoadPct(displayPoints);
    return displayPoints.map((p) => {
      if (p.phase === 'history') {
        return {
          ...p,
          actual_sales: null,
          actual_output: null,
          planned_output: null,
          forecast_need: null,
          effective_capacity: null,
          design_capacity: null,
          gap: null,
          band: null,
          sim_forecast_need: null,
          sim_effective_capacity: null,
        };
      }
      const mix = Number(p.mix_cases_per_hour || 0);
      const toHours = (v: number | null | undefined): number | null => {
        if (v == null) return null;
        return mix > 0 ? Number((Number(v) / mix).toFixed(1)) : 0;
      };
      const dHours = p.demand_hours != null ? Number(Number(p.demand_hours).toFixed(1)) : null;
      const aHours = p.available_hours != null ? Number(Number(p.available_hours).toFixed(1)) : null;
      const pctH = aHours && aHours > 0 && dHours != null ? Math.min(130, Number(((dHours / aHours) * 100).toFixed(1))) : null;
      return {
        ...p,
        actual_sales: null,
        actual_output: null,
        planned_output: toHours(p.planned_output),
        forecast_need: dHours,
        effective_capacity: aHours,
        design_capacity: aHours != null ? Number((aHours * 1.1).toFixed(1)) : null,
        gap: dHours != null && aHours != null ? Number((dHours - aHours).toFixed(1)) : null,
        load_pct_line: pctH,
        band: null,
        sim_forecast_need: null,
        sim_effective_capacity: null,
      };
    });
  }, [displayPoints, capView]);

  const isHoursView = view === 'balance' && capView === 'hours';
  const activeChartUnit = isHoursView ? 'h' : chartUnit;
  const activeDecimals = isHoursView ? 1 : (useRawCases ? 0 : 2);

  const yAxisCfg = useMemo(() => {
    const vals: number[] = [];
    if (view === 'balance') {
      chartDataPoints.forEach((p) => {
        [p.actual_sales, p.actual_output, p.planned_output, (p.planned_output ?? 0) + (p.prebuild_in_qty ?? 0), p.forecast_need, p.effective_capacity, p.design_capacity, p.band?.[1] ?? null]
          .forEach((v) => { if (v != null && Number.isFinite(v)) vals.push(v); });
      });
    } else {
      inventoryPoints.forEach((p) => {
        [p.inventory, p.safety_stock].forEach((v) => { if (v != null && Number.isFinite(v)) vals.push(v); });
      });
    }
    const maxV = vals.length ? Math.max(...vals) : 1;
    const minV = vals.length ? Math.min(...vals) : 0;
    const span = Math.max(maxV - minV, maxV * 0.06, 1);
    const lo = Math.max(0, minV - span * 0.10);
    const hi = maxV + span * 0.10;
    const dec = isHoursView ? 1 : (useRawCases ? 0 : 2);
    const ticks = [0, 1, 2, 3, 4].map((i) => Number((lo + ((hi - lo) * i) / 4).toFixed(dec)));
    return { domain: [lo, hi] as [number, number], ticks, decimals: dec };
  }, [chartDataPoints, inventoryPoints, view, isHoursView, useRawCases]);

  if (error) return <div className="banner banner-err">加载经营总览失败：{error}</div>;
  if (!data) return <div className="banner banner-info">正在汇总公司经营大盘数据...</div>;

  const { kpis } = data;
  const revenue = kpis.revenue_8w * (simDemandOn ? simRatio : 1);
  const fillRate = sim ? sim.diff.new_otd : kpis.fill_rate_pct;
  const inventoryValue = sim && sim.diff.new_inventory_qty && kpis.inventory_total_qty > 0 && category === 'all'
    ? kpis.inventory_value * (sim.diff.new_inventory_qty / kpis.inventory_total_qty)
    : kpis.inventory_value;
  const chartHeight = 215;

  const tooltipDecimals = activeDecimals;
  const metricLabel = (raw: number | null) => `${fmtNum(raw, tooltipDecimals)} ${activeChartUnit}`;

  const chartTooltip = ({ active, payload }: { active?: boolean; payload?: { payload?: ChartPoint }[] }) => {
    if (!active || !payload?.length) return null;
    const pt = payload[0]?.payload;
    if (!pt) return null;
    const event = eventByWeek.get(pt.week);
    const surplusVal =
      pt.effective_capacity != null && pt.forecast_need != null
        ? Number((pt.effective_capacity - pt.forecast_need).toFixed(tooltipDecimals))
        : null;
    const planTag = isHoursView
      ? (pt.plan_source === 'aps' ? '计划排产工时（APS 实排）' : '计划排产工时（粗产能规划）')
      : (pt.plan_source === 'aps' ? '计划产出（APS 实排）' : '计划产出（粗产能规划）');
    const rows: TooltipRow[] = pt.phase === 'forecast'
      ? isHoursView
        ? [
            { label: '需求标准工时', value: metricLabel(pt.forecast_need), color: '#4f46e5', bold: true },
            { label: planTag, value: metricLabel(pt.planned_output), color: '#2563eb' },
            { label: '产线可用工时', value: metricLabel(pt.effective_capacity), color: '#dc2626' },
            { label: '设计最大工时', value: metricLabel(pt.design_capacity), color: '#64748b' },
            {
              label: surplusVal != null && surplusVal < 0 ? '工时缺口' : '工时富余',
              value: surplusVal == null ? '—' : `${surplusVal > 0 ? '+' : ''}${fmtNum(surplusVal, 1)} h`,
              color: surplusVal != null && surplusVal < 0 ? '#dc2626' : '#059669',
              bold: true,
            },
            ...(pt.bottleneck_line
              ? [{ label: '当周瓶颈产线', value: `${pt.bottleneck_line} (${fmtNum(pt.bottleneck_load_pct ?? 0, 1)}%)`, color: '#d97706' }]
              : []),
          ]
        : [
            { label: '共识预测需求', value: metricLabel(pt.forecast_need), color: '#4f46e5', bold: true },
            ...(pt.sim_forecast_need != null
              ? [{ label: '推演对比需求', value: metricLabel(pt.sim_forecast_need), color: '#f97316', bold: true }]
              : []),
            { label: planTag, value: metricLabel(pt.planned_output), color: '#2563eb' },
            ...(pt.aps_scheduled_output != null
              ? [{ label: 'APS 14天实排产出', value: metricLabel(pt.aps_scheduled_output), color: '#0284c7' }]
              : []),
            ...((pt.prebuild_in_qty ?? 0) > 0
              ? [{ label: '跨周提前备库产出', value: `+${metricLabel(pt.prebuild_in_qty ?? 0)}`, color: '#0d9488', bold: true }]
              : []),
            ...((pt.prebuild_use_qty ?? 0) > 0
              ? [{ label: '旺季动用前期备库', value: `+${metricLabel(pt.prebuild_use_qty ?? 0)}`, color: '#059669', bold: true }]
              : []),
            { label: '有效产能（可用红线）', value: metricLabel(pt.effective_capacity), color: '#dc2626' },
            { label: '设计最大产能（天花板）', value: metricLabel(pt.design_capacity), color: '#64748b' },
            {
              label: surplusVal != null && surplusVal < 0 ? '全厂产能缺口' : '全厂产能富余',
              value:
                surplusVal == null
                  ? '—'
                  : `${surplusVal > 0 ? '+' : ''}${fmtNum(surplusVal, tooltipDecimals)} ${activeChartUnit}`,
              color: surplusVal != null && surplusVal < 0 ? '#dc2626' : '#059669',
              bold: true,
            },
            ...((pt.bottleneck_gap ?? 0) > 0
              ? [
                  {
                    label: `瓶颈产线结构性缺口${pt.bottleneck_line ? ` (${pt.bottleneck_line})` : ''}`,
                    value: `${fmtNum(pt.bottleneck_gap, tooltipDecimals)} ${activeChartUnit}`,
                    color: '#d97706',
                  },
                ]
              : []),
          ]
      : [
          { label: '历史销量', value: metricLabel(pt.actual_sales), color: '#0f172a', bold: true },
          { label: '实际产出', value: metricLabel(pt.actual_output), color: '#64748b' },
          ...(pt.effective_capacity != null
            ? [{ label: '同期有效产能基准', value: metricLabel(pt.effective_capacity), color: '#dc2626' }]
            : []),
        ];
    return (
      <div className="v3-chart-tooltip">
        <ChartTooltipCard
          theme="light"
          minWidth={248}
          maxWidth={296}
          title={
            granularity === 'quarter'
              ? `${pt.label} · ${pt.phase === 'history' ? '历史实绩' : '未来预测'}${effectiveAgg === 'weekly_avg' ? '（周均）' : ''}`
              : `${formatWeekTooltipTitle(pt.week, pt.phase, anchorWeek, granularity, '未来预测')}${effectiveAgg === 'weekly_avg' ? '（周均）' : ''}`
          }
          badge={
            pt.isPartial
              ? `不完整${granularity === 'quarter' ? '季' : '月'} · 仅含 ${pt.bucketWeeks} 周`
              : (event ? event.label : pt.season_anchor?.tag)
          }
          badgeTone={pt.isPartial ? 'risk' : (event ? 'risk' : (pt.season_anchor?.tone === 'trough' ? 'neutral' : 'forecast'))}
          rows={rows}
          note={
            pt.isPartial && effectiveAgg === 'sum'
              ? `该${granularity === 'quarter' ? '季度' : '自然月'}在当前区间内仅含 ${pt.bucketWeeks} 周，总量低于完整周期属正常现象；可切换上方「周均」口径平滑对比。`
              : event
                ? `${event.reason}；建议：${event.recommendation}`
                : pt.season_anchor
                  ? `${pt.season_anchor.reason}${pt.yoy_shift_note ? `（${pt.yoy_shift_note}）` : ''}`
                  : undefined
          }
          noteTone={pt.isPartial || event ? 'warn' : 'neutral'}
        />
        {event && (
          <button type="button" className="v3-tooltip-sim" onClick={() => void handleSim(event.scenario, { focus_week: pt.week, event_type: event.kind === 'gap' ? 'capacity_gap' : 'demand_spike', week_start: pt.week, pct: event.delta_pct, gap_qty: event.gap, alert_title: `${pt.week} ${event.label}` })}>
            聚焦 {pt.week.slice(5)} 启动 What-If 模拟推演 →
          </button>
        )}
      </div>
    );
  };

  async function handleSim(scenario: string, params?: Record<string, unknown>) {
    try {
      await startEventSandbox(scenario, params);
    } catch (e) {
      pushToast('err', `推演启动失败：${(e as Error).message}`);
    }
  }

  function locateAlert(a: AlertItem) {
    if (!a.target_route) return;
    navigate(a.target_query ? `${a.target_route}?${a.target_query}` : a.target_route);
  }

  const fillMoBullets = (kpis.fill_breakdown ?? [])
    .filter((b) => b.key !== 'on_time' && (b.mo_ids?.length ?? 0) > 0)
    .map((b) => {
      const ids = b.mo_ids ?? [];
      const shown = ids.slice(0, 5).join('、');
      return `${b.label}（${b.count} 笔）：${shown}${ids.length > 5 ? ` 等 ${ids.length} 笔` : ''}`;
    });

  const kittingRate =
    typeof kpis.kitting_rate_pct === 'number'
      ? kpis.kitting_rate_pct
      : kpis.aps_total_jobs > 0
        ? Number((((kpis.aps_total_jobs - kpis.material_gap_orders) / kpis.aps_total_jobs) * 100).toFixed(1))
        : 100;
  const bnLoadPct = typeof kpis.bottleneck_load_pct === 'number' ? kpis.bottleneck_load_pct : kpis.aps_load_pct;
  const bnLineName = kpis.bottleneck_line_name || '全厂产线';
  const setupCipH = typeof kpis.aps_setup_cip_hours === 'number' ? kpis.aps_setup_cip_hours : 0;
  const capGapPct =
    kpis.forecast_12w_total > 0 && kpis.capacity_gap_units > 0
      ? Number(((kpis.capacity_gap_units / kpis.forecast_12w_total) * 100).toFixed(1))
      : 0;
  const delayedOrdersCount = Math.max(0, kpis.aps_total_jobs - kpis.aps_on_time_jobs);
  const onTimeRevenueWan = typeof kpis.aps_14d_on_time_revenue === 'number' && kpis.aps_14d_on_time_revenue > 0 ? kpis.aps_14d_on_time_revenue / 10000 : (revenue * 0.25 * (fillRate / 100)) / 10000;
  const sparkPointsRaw: number[] = (chartDataPoints ?? [])
    .filter((pt) => pt.phase === 'forecast' && typeof pt.forecast_need === 'number')
    .slice(0, 8)
    .map((pt) => Number(pt.forecast_need || 0));
  const sparkPoints = sparkPointsRaw.length >= 2 ? sparkPointsRaw : [42, 48, 45, 56, 53, 64];
  const sparkMin = Math.min(...sparkPoints);
  const sparkMax = Math.max(...sparkPoints);
  const sparkSpan = Math.max(1, sparkMax - sparkMin);
  const sparkCoords = sparkPoints.map((v, i) => {
    const x = 4 + (i / Math.max(1, sparkPoints.length - 1)) * 68;
    const y = 26 - ((v - sparkMin) / sparkSpan) * 20;
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)) };
  });
  const sparkLinePath = sparkCoords.map((pt, i) => `${i === 0 ? 'M' : 'L'}${pt.x},${pt.y}`).join(' ');
  const sparkAreaPath = `${sparkLinePath} L${sparkCoords[sparkCoords.length - 1].x},30 L${sparkCoords[0].x},30 Z`;
  const sparkLast = sparkCoords[sparkCoords.length - 1];

  const lineBars =
    (kpis.line_load_bars && kpis.line_load_bars.length > 0
      ? [...kpis.line_load_bars].sort((a, b) => b.load_pct - a.load_pct)
      : [
          { line_code: 'L1', line_name: 'L1', load_pct: Math.max(35, bnLoadPct - 24) },
          { line_code: 'L2', line_name: 'L2', load_pct: Math.max(40, bnLoadPct - 18) },
          { line_code: 'L3', line_name: 'L3', load_pct: Math.max(50, bnLoadPct - 8) },
          { line_code: 'L4', line_name: 'L4', load_pct: bnLoadPct },
          { line_code: 'L5', line_name: 'L5', load_pct: Math.max(45, bnLoadPct - 12) },
          { line_code: 'L6', line_name: 'L6', load_pct: Math.max(38, bnLoadPct - 20) },
        ]);

  const otifRatio = Math.max(0, Math.min(1, fillRate / 100));
  const gaugeArcLen = 69.12; // pi * 22
  const gaugeDash = Number((gaugeArcLen * otifRatio).toFixed(1));
  const gaugeColor = fillRate >= kpis.fill_target_pct ? '#10b981' : fillRate >= kpis.fill_target_pct - 6 ? '#f59e0b' : '#ef4444';

  const [visibleKpis, setVisibleKpis] = useState<string[]>(() => {
    try {
      const saved = window.localStorage.getItem('cockpit_visible_kpis_v1');
      if (saved) {
        const parsed = JSON.parse(saved);
        if (Array.isArray(parsed) && parsed.length > 0) return parsed.map(String);
      }
    } catch {
      // ignore storage read error
    }
    return ['sales', 'inventory', 'production', 'delivery'];
  });
  const [kpiPickerOpen, setKpiPickerOpen] = useState(false);
  const toggleKpiKey = (k: string) => {
    setVisibleKpis((prev) => {
      const exists = prev.includes(k);
      const next = exists ? (prev.length > 1 ? prev.filter((x) => x !== k) : prev) : [...prev, k];
      try {
        window.localStorage.setItem('cockpit_visible_kpis_v1', JSON.stringify(next));
      } catch {
        // ignore storage write error
      }
      return next;
    });
  };

  const kpiCards: {
    key: 'sales' | 'inventory' | 'production' | 'delivery' | 'prebuild' | 'forecast_quality';
    label: string;
    labelNode?: ReactNode;
    value: string;
    pillText: string;
    pillTone: 'ok' | 'warn' | 'risk';
    subLine: ReactNode;
    footTag: string;
    simulated: boolean;
    hoverFormula: string;
    hoverRows: HoverRow[];
    hoverBullets: string[];
    hoverRoute: string;
  }[] = [
    {
      key: 'sales',
      label: '需求端 · 预计销售金额',
      value: `¥${fmtNum(revenue / 10000, 1)}万`,
      pillText: `达成 ${kpis.target_achieve_pct}%`,
      pillTone: kpis.target_achieve_pct >= 95 ? 'ok' : kpis.target_achieve_pct >= 85 ? 'warn' : 'risk',
      subLine: (
        <>
          实单已锁 ¥{fmtNum(kpis.revenue_locked / 10000, 1)}万 · 准确率 {kpis.backtest_accuracy_pct}% · <TermTip term="WAPE" label="误差率" /> {kpis.wape_4w}%
        </>
      ),
      footTag: futureCount >= 50 ? '需求预测（未来 1 年）' : `需求预测（未来 ${futureCount} 周）`,
      simulated: simDemandOn,
      hoverFormula: '预计销售金额 = ∑(未来 8 周各 SKU 共识需求 × 出厂销售单价)（固定 8 周经营滚动口径）',
      hoverRows: [
        { label: '未来 8 周预计销售金额', value: `¥${fmtNum(revenue / 10000, 1)} 万`, bold: true },
        { label: '目标达成进度', value: `${kpis.target_achieve_pct}%（目标 ¥${fmtNum(kpis.target_revenue_8w / 10000, 1)} 万）`, tone: kpis.target_achieve_pct >= 95 ? 'ok' : 'warn' },
        { label: '已锁客户实单金额', value: `¥${fmtNum(kpis.revenue_locked / 10000, 1)} 万 (${kpis.locked_pct}%)` },
        { label: '滚动预测转化金额', value: `¥${fmtNum(kpis.revenue_forecast / 10000, 1)} 万` },
        { label: '近 4 周预测准确率 / 误差率', value: `${kpis.backtest_accuracy_pct}% / ${kpis.wape_4w}%（偏差 ${kpis.bias_4w > 0 ? '+' : ''}${kpis.bias_4w}%）` },
      ],
      hoverBullets: ['点击进入「需求预测」调整单品促销或季节权重后，预计销售金额与达成率将实时重算。'],
      hoverRoute: '/demand',
    },
    {
      key: 'inventory',
      label: '库存端 · 齐套率与库存健康',
      value: `${kittingRate}%`,
      pillText: kittingRate < 85 ? '缺料' : kpis.low_inventory_skus > 15 ? '齐套稳·局部缺货' : '健康',
      pillTone: kittingRate < 85 ? 'risk' : kpis.low_inventory_skus > 15 ? 'warn' : 'ok',
      subLine: (
        <>
          <TermTip term="DOS" label="可售天数" /> {kpis.inventory_dos_days}天 · 缺货单品 {kpis.low_inventory_skus}款 · 临期 ¥{fmtNum(kpis.inventory_slow_value / 10000, 1)}万
        </>
      ),
      footTag: '原料齐套 & 成品水位',
      simulated: Boolean(simState.active && simState.affected.inventory),
      hoverFormula: `原料工单齐套率 = (${kpis.aps_total_jobs} − ${kpis.material_gap_orders}) ÷ ${kpis.aps_total_jobs} = ${kittingRate}%（与成品分仓水位分别核算）`,
      hoverRows: [
        { label: '原料缺料阻塞工单', value: `${kpis.material_gap_orders} 单（${fmtNum(kpis.material_gap_units, 0)} ${_uom}）`, tone: kpis.material_gap_orders > 0 ? 'warn' : 'ok' },
        { label: '成品低库存/缺货单品', value: `${kpis.low_inventory_skus} 款（${kpis.low_inventory_sku_wh_pairs ?? kpis.low_inventory_skus} 个仓项）`, bold: true, tone: kpis.low_inventory_skus > 15 ? 'warn' : 'ok' },
        { label: '全网在库现货 / 在途', value: `${fmtNum(kpis.inventory_on_hand_qty, 0)} / ${fmtNum(kpis.inventory_transit_qty, 0)} ${_uom}` },
        { label: '临期风险 (<1/3 效期)', value: `${fmtNum(kpis.inventory_slow_qty, 0)} ${_uom}（¥${fmtNum(kpis.inventory_slow_value / 10000, 1)} 万）`, tone: kpis.inventory_slow_qty > 0 ? 'warn' : 'ok' },
        ...(kpis.kitting_reconciliation?.one_line_summary
          ? [{ label: '跨页统一对账口径', value: kpis.kitting_reconciliation.one_line_summary, tone: 'warn' as const }]
          : []),
        { label: '全网成品库存货值', value: `¥${fmtNum(inventoryValue / 10000, 1)} 万` },
      ],
      hoverBullets: ['点击进入「产销平衡」可查看 6 仓余量调拨或一键生成缺货补产工单自动排产。'],
      hoverRoute: '/sop',
    },
    {
      key: 'production',
      label: '生产端 · 瓶颈产线有效负荷',
      value: `${bnLoadPct}%`,
      pillText: bnLoadPct > 100 ? '超载' : bnLoadPct >= 80 ? '紧平衡' : '均衡',
      pillTone: bnLoadPct > 100 ? 'risk' : bnLoadPct >= 80 ? 'warn' : 'ok',
      subLine: (
        <>
          瓶颈 {bnLineName} · 均载 {kpis.aps_load_pct}% · <TermTip term="CIP" label="换线清洗" /> {setupCipH}h
        </>
      ),
      footTag: '14天排程负荷',
      simulated: Boolean(simState.active && simState.affected.aps),
      hoverFormula: `14 天瓶颈产线（风险工单优先、负荷率次之）= ${bnLineName} 已排工时 ÷ 可用有效工时（与智能排产 Card 2 100% 同源）`,
      hoverRows: [
        { label: '14 天核心瓶颈产线', value: `${bnLineName}（${bnLoadPct}%）`, bold: true, tone: bnLoadPct >= 85 ? 'warn' : 'ok' },
        { label: '14 天全厂平均负荷', value: `${kpis.aps_load_pct}%（已排 ${fmtNum(kpis.aps_scheduled_hours, 0)}h / 可用 ${fmtNum(kpis.aps_available_hours, 0)}h）` },
        { label: '换线与清洗损耗', value: `${setupCipH} h` },
        {
          label: `远期 ${futureCount} 周备库后净缺口`,
          value: (() => {
            const netGapVal = typeof kpis.net_gap_after_prebuild === 'number' ? kpis.net_gap_after_prebuild : kpis.capacity_gap_units;
            const pbVal = typeof kpis.prebuild_resolved_units === 'number' ? kpis.prebuild_resolved_units : 0;
            return pbVal > 0
              ? `${fmtNum(netGapVal, 0)} ${_uom}（原缺口 ${fmtNum(kpis.capacity_gap_units, 0)} − 提前备库 ${fmtNum(pbVal, 0)}）`
              : `${fmtNum(netGapVal, 0)} ${_uom}（${capGapPct}%）`;
          })(),
          tone: (typeof kpis.net_gap_after_prebuild === 'number' ? kpis.net_gap_after_prebuild : kpis.capacity_gap_units) > 0 ? 'warn' : 'ok',
        },
      ],
      hoverBullets: ['点击直达「智能排产」主甘特图查看各产线负荷、撞模泳道与加班/转产救火方案。'],
      hoverRoute: '/aps',
    },
    {
      key: 'delivery',
      label: '交付端 · 14天准时交付率',
      labelNode: (
        <>
          交付端 · 14天<TermTip term="OTIF" label="准时交付率" />
        </>
      ),
      value: `${fillRate}%`,
      pillText: fillRate >= kpis.fill_target_pct ? '达标' : '待提升',
      pillTone: fillRate >= kpis.fill_target_pct ? 'ok' : fillRate >= kpis.fill_target_pct - 6 ? 'warn' : 'risk',
      subLine: `履约金额 ¥${fmtNum(onTimeRevenueWan, 1)}万 · 准时 ${kpis.aps_on_time_jobs}/${kpis.aps_total_jobs}单 · 延迟预警 ${delayedOrdersCount}单`,
      footTag: '履约与交付',
      simulated: Boolean(simState.active && simState.affected.aps),
      hoverFormula: `OTIF = 准时就绪工单 ÷ 全量工单 = ${kpis.aps_on_time_jobs} ÷ ${kpis.aps_total_jobs}（目标 ≥ ${kpis.fill_target_pct}%）`,
      hoverRows: [
        { label: `14 天全量工单（合计 ${kpis.aps_total_jobs} 单）`, value: `${fmtNum(kpis.aps_total_jobs, 0)} 单`, bold: true },
        ...(kpis.fill_breakdown ?? []).map((b) => ({
          label: `  · ${b.label}`,
          value: `${b.count} 单 / ${fmtNum(b.qty, 0)} ${_uom}`,
          tone: (b.key === 'on_time' ? 'ok' : b.key === 'shortage' || b.key === 'late' ? 'risk' : 'warn') as 'ok' | 'warn' | 'risk',
        })),
        { label: '14 天准时工单销售金额', value: `¥${fmtNum(onTimeRevenueWan, 1)} 万`, bold: true },
      ],
      hoverBullets: fillMoBullets.length > 0 ? fillMoBullets : ['当前 14 天排程无延期或缺料异常工单。'],
      hoverRoute: '/aps',
    },
    {
      key: 'prebuild',
      label: '缓冲端 · 旺季提前备库化解',
      value: `${fmtNum(kpis.prebuild_resolved_units ?? 0, 0)} ${_uom}`,
      pillText: (kpis.net_gap_after_prebuild ?? kpis.capacity_gap_units) <= 0 ? '全化解' : '仍余净缺口',
      pillTone: (kpis.net_gap_after_prebuild ?? kpis.capacity_gap_units) <= 0 ? 'ok' : 'warn',
      subLine: `备库前原缺口 ${fmtNum(kpis.capacity_gap_units, 0)} ${_uom} · 备库后净缺口 ${fmtNum(kpis.net_gap_after_prebuild ?? kpis.capacity_gap_units, 0)} ${_uom}`,
      footTag: '淡季蓄水 · 削峰填谷',
      simulated: Boolean(simState.active && simState.affected.aps),
      hoverFormula: '净缺口 = 原始产能缺口 − 提前备库已化解量',
      hoverRows: [
        { label: '提前备库化解量', value: `${fmtNum(kpis.prebuild_resolved_units ?? 0, 0)} ${_uom}`, bold: true, tone: 'ok' },
        { label: '备库前原始缺口', value: `${fmtNum(kpis.capacity_gap_units, 0)} ${_uom}` },
        { label: '备库后净缺口', value: `${fmtNum(kpis.net_gap_after_prebuild ?? kpis.capacity_gap_units, 0)} ${_uom}`, tone: (kpis.net_gap_after_prebuild ?? kpis.capacity_gap_units) > 0 ? 'warn' : 'ok' },
      ],
      hoverBullets: ['旺季产能不足时，系统自动在前方空闲周提前多做一部分，用库存缓冲替代临时加班。'],
      hoverRoute: '/sop',
    },
    {
      key: 'forecast_quality',
      label: '预测端 · 准确度与系统偏差',
      value: `${kpis.backtest_accuracy_pct}%`,
      pillText: kpis.bias_state || '平稳',
      pillTone: kpis.backtest_accuracy_pct >= 90 ? 'ok' : kpis.backtest_accuracy_pct >= 80 ? 'warn' : 'risk',
      subLine: `近 4 周误差率 ${kpis.wape_4w}% · 偏差 ${kpis.bias_4w > 0 ? '+' : ''}${kpis.bias_4w}%`,
      footTag: '历史回测体检',
      simulated: simDemandOn,
      hoverFormula: '预测准确率 = 100% − 近 4 周加权绝对误差率',
      hoverRows: [
        { label: '近 4 周预测准确率', value: `${kpis.backtest_accuracy_pct}%`, bold: true },
        { label: '近 4 周预测误差率', value: `${kpis.wape_4w}%` },
        { label: '预测偏差方向', value: `${kpis.bias_4w > 0 ? '+' : ''}${kpis.bias_4w}%（${kpis.bias_state}）` },
      ],
      hoverBullets: ['正偏差说明预测偏高（易积压），负偏差说明预测偏低（易断货）。'],
      hoverRoute: '/demand',
    },
  ];
  const activeKpiCards = kpiCards.filter((c) => visibleKpis.includes(c.key));
  const kpiPickerOptions: { key: string; label: string }[] = [
    { key: 'sales', label: '预计销售金额' },
    { key: 'inventory', label: '齐套率与库存健康' },
    { key: 'production', label: '瓶颈产线负荷' },
    { key: 'delivery', label: '14天准时交付率' },
    { key: 'prebuild', label: '旺季提前备库化解' },
    { key: 'forecast_quality', label: '预测准确度与偏差' },
  ];

  return (
    <div className="v3-cockpit">
      <section className="v3-filter-bar">
        <div className="v3-filter-group">
          <span className="v3-filter-label">粒度</span>
          <div className="seg-group" data-granularity-group="1">
            <button
              type="button"
              className={`seg-btn ${granularityChoice === 'auto' ? 'active' : ''}`}
              onClick={() => setGranularityChoice('auto')}
              title="根据所选时间跨度自动匹配最佳时间粒度"
            >
              自动{granularityChoice === 'auto' ? `(${granularityLabel(granularity)})` : ''}
            </button>
            <button type="button" className={`seg-btn ${granularityChoice === 'week' ? 'active' : ''}`} onClick={() => setGranularityChoice('week')}>周</button>
            <button type="button" className={`seg-btn ${granularityChoice === 'month' ? 'active' : ''}`} onClick={() => setGranularityChoice('month')}>月</button>
            <button type="button" className={`seg-btn ${granularityChoice === 'quarter' ? 'active' : ''}`} onClick={() => setGranularityChoice('quarter')}>季</button>
          </div>
          {granularity !== 'week' && (
            <div className="seg-group" data-agg-mode-group="1" title="月/季视图可切换为「周均」以消除 4 周月与 5 周月差异及残月断崖">
              <button type="button" className={`seg-btn ${aggMode === 'sum' ? 'active' : ''}`} onClick={() => setAggMode('sum')}>总量</button>
              <button type="button" className={`seg-btn ${aggMode === 'weekly_avg' ? 'active' : ''}`} onClick={() => setAggMode('weekly_avg')}>周均</button>
            </div>
          )}
          <select
            className="ctx-select v3-select v3-window-select"
            aria-label="滚动时间区间"
            value={isCustomDateRange ? 'custom' : String(rollingWindow)}
            onChange={(e) => {
              const v = e.target.value;
              if (v === 'custom') return;
              setDateStart('');
              setDateEnd('');
              setRollingWindow(Number(v) as RollingWindow);
            }}
          >
            <option value="104">近2年（历史1年+预测1年）</option>
            <option value="52">未来 12 个月</option>
            <option value="24">未来 6 个月</option>
            <option value="12">近3个月（4周实绩+8周计划）</option>
            <option value="8">未来 2 个月</option>
            {isCustomDateRange && <option value="custom">自定义区间</option>}
          </select>
          <input
            type={dateStart ? 'date' : 'text'}
            placeholder="开始日期"
            onFocus={(e) => { e.currentTarget.type = 'date'; }}
            onBlur={(e) => { if (!e.currentTarget.value) e.currentTarget.type = 'text'; }}
            className="text-input v3-date-input"
            aria-label="开始日期"
            value={dateStart}
            onChange={(e) => setDateStart(e.target.value)}
          />
          <span className="sub-text">至</span>
          <input
            type={dateEnd ? 'date' : 'text'}
            placeholder="结束日期"
            onFocus={(e) => { e.currentTarget.type = 'date'; }}
            onBlur={(e) => { if (!e.currentTarget.value) e.currentTarget.type = 'text'; }}
            className="text-input v3-date-input"
            aria-label="结束日期"
            value={dateEnd}
            onChange={(e) => setDateEnd(e.target.value)}
          />
          {(dateStart || dateEnd) && (
            <button type="button" className="btn btn-xs btn-soft" onClick={() => { setDateStart(''); setDateEnd(''); }}>恢复滚动</button>
          )}
          {!dateCheck.valid && (
            <button
              type="button"
              className="btn btn-xs is-risk"
              data-date-swap-btn="1"
              onClick={() => { const s = dateStart; setDateStart(dateEnd); setDateEnd(s); }}
              title={dateCheck.error}
            >
              日期反向 · 点此对调
            </button>
          )}
        </div>
        <div className="v3-filter-group">
          <span className="v3-filter-label">数值口径</span>
          <div className="seg-group">
            <button className={`seg-btn ${metric === 'qty' ? 'active' : ''}`} onClick={() => setMetric('qty')}>万{_uom}</button>
            <button className={`seg-btn ${metric === 'amount' ? 'active' : ''}`} onClick={() => setMetric('amount')}>万元</button>
          </div>

          <select className="ctx-select v3-select" aria-label="品类筛选" value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="all">全部品类</option>
            {data.filter_meta.categories.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
          <div style={{ position: 'relative' }}>
            <button
              type="button"
              className="btn btn-xs btn-soft"
              data-kpi-picker-btn="1"
              onClick={() => setKpiPickerOpen((v) => !v)}
              title="自由勾选本经营总览要盯的核心指标"
            >
              自定义指标 ({activeKpiCards.length})
            </button>
            {kpiPickerOpen && (
              <div
                style={{
                  position: 'absolute', right: 0, top: 'calc(100% + 6px)', zIndex: 200,
                  background: '#fff', border: '1px solid #cbd5e1', borderRadius: 10,
                  boxShadow: '0 10px 28px rgba(15,23,42,0.14)', padding: '10px 12px', minWidth: 185,
                }}
              >
                <div style={{ fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 6 }}>勾选要展示的指标卡片</div>
                {kpiPickerOptions.map((opt) => (
                  <label key={opt.key} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: '#0f172a', padding: '3px 0', cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={visibleKpis.includes(opt.key)}
                      onChange={() => toggleKpiKey(opt.key)}
                    />
                    <span>{opt.label}</span>
                  </label>
                ))}
                <button type="button" className="btn btn-xs btn-ghost" style={{ marginTop: 6, width: '100%' }} onClick={() => setKpiPickerOpen(false)}>
                  收起
                </button>
              </div>
            )}
          </div>
          {hasCustomFilters && (
            <button type="button" className="btn btn-xs btn-ghost" data-reset-filters="1" onClick={resetFilters} title="恢复默认筛选条件">
              重置筛选
            </button>
          )}
        </div>
        <span className="v3-updated tnum" data-cockpit-updated-at="1">实绩截至 · {data.filter_meta.updated_at || '—'}</span>
      </section>

      <section className={`v3-kpi-chain ${activeKpiCards.length > 4 ? 'is-multi' : ''}`} data-testid="v135-cockpit-kpi-chain">
        {activeKpiCards.map((c, idx) => (
          <Fragment key={c.key}>
            <div className="v3-kpi-chain-slot">
              <RichHoverCard
                title={c.label}
                badge={c.value}
                badgeTone={c.pillTone === 'ok' ? 'ok' : c.pillTone === 'risk' ? 'risk' : 'warn'}
                formula={c.hoverFormula}
                rows={c.hoverRows}
                bullets={c.hoverBullets}
                footer="点击此卡片可直达下钻工作台核验明细"
              >
                <article
                  className={`v3-kpi-flow-card ${c.simulated ? 'is-simulated' : ''}`}
                  data-kpi-card={c.key}
                  onClick={() => navigate(c.hoverRoute)}
                >
                  <div className="v3-kpi-top">
                    <span className="v3-kpi-title">{c.labelNode ?? c.label}</span>
                    {c.simulated && <span className="v3-sim-pill-inline">推演中</span>}
                  </div>
                  <div className="v3-kpi-main-row">
                    <div className="v3-kpi-val-wrap">
                      <span className="v3-kpi-big tnum">
                        <TraceNumber
                          traceRef={
                            c.key === 'sales'
                              ? 'revenue_8w:all:main'
                              : c.key === 'inventory'
                              ? 'kitting_rate:all:main'
                              : c.key === 'production'
                              ? 'capacity_bottleneck:top:main'
                              : 'otd_14d:all:main'
                          }
                          title="点击打开白盒公式链（与当前卡片数字 100% 同源）"
                        >
                          {c.value}
                        </TraceNumber>
                      </span>
                      <span className={`v3-kpi-pill is-${c.pillTone}`}>{c.pillText}</span>
                    </div>
                    <div className="v3-kpi-viz" aria-hidden="true">
                      {c.key === 'sales' && (
                        <svg width="74" height="34" viewBox="0 0 76 34" fill="none">
                          <defs>
                            <linearGradient id="kpiSparkGrad" x1="0" y1="0" x2="0" y2="1">
                              <stop offset="0%" stopColor="#3b82f6" stopOpacity="0.24" />
                              <stop offset="100%" stopColor="#3b82f6" stopOpacity="0.02" />
                            </linearGradient>
                          </defs>
                          <line x1="4" y1="30" x2="72" y2="30" stroke="#e2e8f0" strokeWidth="1" />
                          <line x1="4" y1="16" x2="72" y2="16" stroke="#f1f5f9" strokeWidth="1" strokeDasharray="2 2" />
                          <path d={sparkAreaPath} fill="url(#kpiSparkGrad)" />
                          <path d={sparkLinePath} stroke="#2563eb" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                          <circle cx={sparkLast.x} cy={sparkLast.y} r="3" fill="#ffffff" stroke="#2563eb" strokeWidth="2" />
                        </svg>
                      )}
                      {c.key === 'inventory' && (() => {
                        const pct = Math.max(0, Math.min(100, Number(kittingRate) || 0));
                        const fillW = Number(((pct / 100) * 68).toFixed(1));
                        const barColor = c.pillTone === 'ok' ? '#10b981' : c.pillTone === 'warn' ? '#f59e0b' : '#ef4444';
                        const targetX = Number((4 + 0.95 * 68).toFixed(1));
                        return (
                          <svg width="76" height="34" viewBox="0 0 76 34" fill="none">
                            <text x="4" y="10" fontSize="8.5" fontWeight="600" fill="#64748b">齐套</text>
                            <text x="72" y="10" fontSize="9" fontWeight="700" fill={barColor} textAnchor="end">{pct.toFixed(0)}%</text>
                            <rect x="4" y="15" width="68" height="8" rx="4" fill="#e2e8f0" />
                            <rect x="4" y="15" width={Math.max(4, fillW)} height="8" rx="4" fill={barColor} />
                            <line x1={targetX} y1="13" x2={targetX} y2="25" stroke="#475569" strokeWidth="1.2" strokeDasharray="1.5 1.5" />
                            <text x="4" y="32" fontSize="7.5" fill="#94a3b8">0%</text>
                            <text x="72" y="32" fontSize="7.5" fill="#94a3b8" textAnchor="end">目标95%</text>
                          </svg>
                        );
                      })()}
                      {c.key === 'production' && (() => {
                        const top6 = lineBars.slice(0, 6);
                        const maxLoad = Math.max(105, ...top6.map((x) => x.load_pct));
                        const warnY = Number((29 - (85 / maxLoad) * 24).toFixed(1));
                        return (
                          <svg width="76" height="34" viewBox="0 0 76 34" fill="none">
                            <line x1="3" y1="29" x2="73" y2="29" stroke="#cbd5e1" strokeWidth="1" />
                            <line x1="3" y1={warnY} x2="73" y2={warnY} stroke="#f59e0b" strokeWidth="0.9" strokeDasharray="2 2" opacity="0.7" />
                            {top6.map((lb, bi) => {
                              const h = Math.max(4, Math.min(25, (lb.load_pct / maxLoad) * 24));
                              const barColor =
                                lb.load_pct > 100
                                  ? '#ef4444'
                                  : lb.load_pct >= 85
                                    ? '#f59e0b'
                                    : '#3b82f6';
                              return (
                                <rect
                                  key={lb.line_code || bi}
                                  x={5 + bi * 11.5}
                                  y={Number((29 - h).toFixed(1))}
                                  width="7.5"
                                  height={Number(h.toFixed(1))}
                                  rx="1.5"
                                  fill={barColor}
                                  opacity={bi === 0 ? 1 : 0.78}
                                />
                              );
                            })}
                          </svg>
                        );
                      })()}
                      {c.key === 'delivery' && (() => {
                        const targetAngle = Math.PI * (1 - Math.max(0, Math.min(1, (kpis.fill_target_pct || 95) / 100)));
                        const tx1 = Number((34 + 17 * Math.cos(targetAngle)).toFixed(1));
                        const ty1 = Number((30 - 17 * Math.sin(targetAngle)).toFixed(1));
                        const tx2 = Number((34 + 25 * Math.cos(targetAngle)).toFixed(1));
                        const ty2 = Number((30 - 25 * Math.sin(targetAngle)).toFixed(1));
                        return (
                          <svg width="68" height="38" viewBox="0 0 68 38" fill="none">
                            <path
                              d="M 12 30 A 22 22 0 0 1 56 30"
                              stroke="#e2e8f0"
                              strokeWidth="5.5"
                              strokeLinecap="round"
                            />
                            <path
                              d="M 12 30 A 22 22 0 0 1 56 30"
                              stroke={gaugeColor}
                              strokeWidth="5.5"
                              strokeLinecap="round"
                              strokeDasharray={`${gaugeDash} ${gaugeArcLen}`}
                            />
                            <line x1={tx1} y1={ty1} x2={tx2} y2={ty2} stroke="#475569" strokeWidth="1.5" strokeLinecap="round" />
                            <text x="34" y="29" fontSize="10" fontWeight="700" fill="#0f172a" textAnchor="middle">
                              {fillRate.toFixed(0)}%
                            </text>
                          </svg>
                        );
                      })()}
                      {c.key === 'prebuild' && (() => {
                        const rawGap = Math.max(0, Number(kpis.capacity_gap_units || 0));
                        const resolved = Math.max(0, Number(kpis.prebuild_resolved_units || 0));
                        const ratio = rawGap > 0 ? Math.min(100, (resolved / rawGap) * 100) : 100;
                        const fillW = Number(((ratio / 100) * 68).toFixed(1));
                        const barColor = ratio >= 95 ? '#10b981' : ratio >= 50 ? '#0d9488' : '#f59e0b';
                        return (
                          <svg width="76" height="34" viewBox="0 0 76 34" fill="none">
                            <text x="4" y="10" fontSize="8.5" fontWeight="600" fill="#64748b">化解率</text>
                            <text x="72" y="10" fontSize="9" fontWeight="700" fill={barColor} textAnchor="end">{ratio.toFixed(0)}%</text>
                            <rect x="4" y="15" width="68" height="8" rx="4" fill="#e2e8f0" />
                            <rect x="4" y="15" width={Math.max(4, fillW)} height="8" rx="4" fill={barColor} />
                            <text x="4" y="32" fontSize="7.5" fill="#94a3b8">0%</text>
                            <text x="72" y="32" fontSize="7.5" fill="#94a3b8" textAnchor="end">全化解</text>
                          </svg>
                        );
                      })()}
                      {c.key === 'forecast_quality' && (() => {
                        const acc = Math.max(0, Math.min(100, Number(kpis.backtest_accuracy_pct || 0)));
                        const fillW = Number(((acc / 100) * 68).toFixed(1));
                        const barColor = acc >= 90 ? '#10b981' : acc >= 80 ? '#f59e0b' : '#ef4444';
                        const targetX = Number((4 + 0.9 * 68).toFixed(1));
                        return (
                          <svg width="76" height="34" viewBox="0 0 76 34" fill="none">
                            <text x="4" y="10" fontSize="8.5" fontWeight="600" fill="#64748b">准确率</text>
                            <text x="72" y="10" fontSize="9" fontWeight="700" fill={barColor} textAnchor="end">{acc.toFixed(0)}%</text>
                            <rect x="4" y="15" width="68" height="8" rx="4" fill="#e2e8f0" />
                            <rect x="4" y="15" width={Math.max(4, fillW)} height="8" rx="4" fill={barColor} />
                            <line x1={targetX} y1="13" x2={targetX} y2="25" stroke="#475569" strokeWidth="1.2" strokeDasharray="1.5 1.5" />
                            <text x="4" y="32" fontSize="7.5" fill="#94a3b8">0%</text>
                            <text x="72" y="32" fontSize="7.5" fill="#94a3b8" textAnchor="end">目标90%</text>
                          </svg>
                        );
                      })()}
                    </div>
                  </div>
                  <div className="v3-kpi-subline">{c.subLine}</div>
                  <div className="v3-kpi-foot">
                    <span className="v3-kpi-foot-tag">{c.footTag}</span>
                  </div>
                </article>
              </RichHoverCard>
            </div>
            {activeKpiCards.length <= 4 && idx < activeKpiCards.length - 1 && (
              <div className="v3-kpi-arrow" aria-hidden="true">→</div>
            )}
          </Fragment>
        ))}
      </section>

      <div className="v136-cockpit-mid">
      <section className="card v3-balance-card" ref={chartCardRef} style={{ position: 'relative' }}>
        {isFetching && (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              zIndex: 20,
              background: 'rgba(255,255,255,0.68)',
              backdropFilter: 'blur(1px)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              borderRadius: 'inherit',
            }}
          >
            <div style={{ padding: '8px 16px', borderRadius: 999, background: '#0f172a', color: '#fff', fontSize: 12.5, fontWeight: 600, boxShadow: '0 6px 20px rgba(15,23,42,0.18)' }}>
              正在更新 {factoryLabel(factory)} 产销图表…
            </div>
          </div>
        )}
        <div className="card-head v3-chart-head">
          <div>
            <h3 className="card-title">
              {(data.factory || 'all') === 'all' ? ((data.category || 'all') === 'all' ? '全公司' : `${data.category}品类`) : `${factoryLabel(data.factory || 'all')}${(data.category || 'all') === 'all' ? '' : ` · ${data.category}品类`}`}产销平衡大盘（
              {isCustomDateRange
                ? `${dateStart || '起'} ~ ${dateEnd || '止'} · 按${granularityLabel(granularity)}${effectiveAgg === 'weekly_avg' ? '周均' : ''}`
                : `${COCKPIT_WINDOW_LABEL[rollingWindow] ?? `未来 ${rollingWindow} 周`}趋势${granularity !== 'week' ? ` · 按${granularityLabel(granularity)}${effectiveAgg === 'weekly_avg' ? '周均' : ''}` : ''}`}
              ）
              <InfoTip text="柱=实际产出/计划 MPS 产出；深色实线=实际销量；主色虚线=未来预测需求；浅紫带=P10–P90；红色实线=有效产能；亮橙虚线=推演对比需求。历史区纯白、未来区浅蓝。" />
            </h3>
            <p className="v3-chart-subtitle">
              实际产出 / 计划 MPS / 提前备库 / 实际销量 / 未来需求 / 置信带 / 有效产能 · 单位：{capView === 'hours' ? '标准工时 (h)' : chartUnit}{capView === 'cases' && useRawCases ? `（小品类自动切换为${_uom}）` : ''}
              {data.range_summary?.active && !data.range_summary.empty
                ? ` · 日历区间 ${data.range_summary.start} ~ ${data.range_summary.end}（${data.range_summary.total_weeks} 周；历史 ${data.range_summary.history_weeks} 周 + 未来 ${data.range_summary.future_weeks} 周；需求合计 ${fmtNum(data.range_summary.forecast_need_total ?? 0, 0)} ${_uom}、实销 ${fmtNum(data.range_summary.actual_sales_total ?? 0, 0)} ${_uom}、产销缺口 ${fmtNum(data.range_summary.supply_gap_total ?? 0, 0)} ${_uom}）`
                : ''}
              {data.range_summary?.active && data.range_summary.empty ? ` · ${data.range_summary.message || '所选区间无数据'}` : ''}
            </p>
          </div>
          <div className="v3-chart-head-tools">
            <div className="seg-group">
            <button className={`seg-btn ${view === 'balance' ? 'active' : ''}`} onClick={() => setView('balance')}>产销平衡</button>
            <button className={`seg-btn ${view === 'inventory' ? 'active' : ''}`} onClick={() => setView('inventory')}>库存走势</button>
            </div>
            <ChartToolbarActions
              containerRef={chartCardRef}
              fileName={`产销平衡大盘_${category === 'all' ? '全公司' : category}`}
              title={`${category === 'all' ? '全公司' : `${category}品类`}产销平衡大盘`}
              onExportResult={(ok, msg) => pushToast(ok ? 'ok' : 'err', msg)}
            />
          </div>
        </div>

        <div className="v3-legend" data-cockpit-legend="1">
          {view === 'balance' ? (
            <>
              {(isHoursView
                ? [
                    { key: 'planned_output', cls: 'is-plan', label: '计划排产工时(h)' },
                    { key: 'forecast_need', cls: 'is-demand', label: '需求标准工时(h)' },
                    { key: 'effective_capacity', cls: 'is-cap', label: '产线可用工时(h)' },
                    { key: 'design_capacity', cls: 'is-design', label: '设计最大工时(h)' },
                  ]
                : [
                    { key: 'actual_output', cls: 'is-bar', label: '实际产出' },
                    { key: 'planned_output', cls: 'is-plan', label: '计划产出(当周)' },
                    { key: 'prebuild_in_qty', cls: 'is-prebuild', label: '提前备库' },
                    { key: 'actual_sales', cls: 'is-sales', label: '实际销量' },
                    { key: 'forecast_need', cls: 'is-demand', label: '未来预测需求' },
                    { key: 'band', cls: 'is-band', label: 'P10–P90' },
                    { key: 'effective_capacity', cls: 'is-cap', label: '有效产能' },
                    ...(showSimLine ? [{ key: 'sim_forecast_need', cls: 'is-sim-curve', label: '推演对比需求' }] : []),
                  ]
              ).map((item) => {
                const allowMonthlyBars = granularity === 'month' && chartDataPoints.length <= 26;
                const autoHiddenBar = view === 'balance' && !allowMonthlyBars && shouldAutoHideBars(chartDataPoints.length) && (item.key === 'actual_output' || item.key === 'planned_output' || item.key === 'prebuild_in_qty');
                const off = hiddenSeries.has(item.key) || autoHiddenBar;
                return (
                  <button
                    key={item.key}
                    type="button"
                    className={`v3-legend-btn ${off ? 'is-hidden' : ''}`}
                    data-legend-toggle={item.key}
                    title={autoHiddenBar ? '高密度区间已自动隐藏产出柱（悬停曲线仍可查看产出）' : off ? `点击显示「${item.label}」` : `点击隐藏「${item.label}」`}
                    onClick={() => toggleSeries(item.key)}
                  >
                    <i className={item.cls} />
                    {item.label}{autoHiddenBar ? '（已自动隐藏）' : ''}
                  </button>
                );
              })}
            </>
          ) : (
            <>
              <span><i className="is-inventory" />预计在库（起点 {fmtNum(kpis.inventory_on_hand_qty, 0)} {_uom} · 在途 {fmtNum(kpis.inventory_transit_qty, 0)}）</span>
              <span><i className="is-safety" />安全库存黄线</span>
              <span title="DDMRP 红/黄/绿三色浮动缓冲带：绿区免补、黄区触发补货、红区告急">
                <i style={{ display: 'inline-block', width: 10, height: 8, background: 'rgba(16,185,129,0.28)', border: '1px solid #10b981', borderRadius: 2, marginRight: 4, verticalAlign: 'middle' }} />
                绿区上限
              </span>
              <span>
                <i style={{ display: 'inline-block', width: 10, height: 8, background: 'rgba(239,68,68,0.22)', border: '1px solid #ef4444', borderRadius: 2, marginRight: 4, verticalAlign: 'middle' }} />
                红区底线
              </span>
              <span>
                <i style={{ display: 'inline-block', width: 12, height: 2.5, background: '#059669', borderRadius: 2, marginRight: 5, verticalAlign: 'middle' }} />
                全网<TermTip term="DOS" label="可售天数" />（天）
              </span>
              <span>
                <i style={{ display: 'inline-block', width: 12, height: 0, borderTop: '2px dashed #e11d48', marginRight: 5, verticalAlign: 'middle' }} />
                最紧缺仓<TermTip term="DOS" label="可售天数" />（{bottleneckWhShortName ? `${bottleneckWhShortName}·` : ''}天）
              </span>
            </>
          )}
        </div>

        {(() => {
          const allowMonthlyBars = granularity === 'month' && chartDataPoints.length <= 26;
          const denseBarsHidden = view === 'balance' && !allowMonthlyBars && shouldAutoHideBars(chartDataPoints.length);
          const visibleHolidayIdx = pickVisibleHolidayIndices(
            chartDataPoints.map((p) => p.season_anchor?.short),
            chartDataPoints.length,
          );
          const axisMaxTicks = granularity === 'month' && chartDataPoints.length <= 26 ? 26 : 11;
          const invMaxTicks = granularity === 'month' && inventoryPoints.length <= 26 ? 26 : 11;
          const balanceAxisLayout = computeDualLayerAxisLayout(
            chartDataPoints.map((p) => p.week),
            axisMaxTicks,
          );
          const invAxisLayout = computeDualLayerAxisLayout(
            inventoryPoints.map((p) => p.week),
            invMaxTicks,
          );
          const lastHistPoint = [...chartDataPoints].reverse().find((p) => p.phase === 'history') ?? null;
          const lastInvHistPoint = [...inventoryPoints].reverse().find((p) => p.phase === 'history') ?? null;
          const showBalanceBrush = view === 'balance' && shouldShowBrush(chartDataPoints.length);
          const showInvBrush = view === 'inventory' && shouldShowBrush(inventoryPoints.length);
          const useStartAnchor = Boolean(lastHistPoint && lastForecast);
          const useInvStartAnchor = Boolean(lastInvHistPoint && lastInvForecast);
          const hasBarsRendered = !denseBarsHidden && (!hiddenSeries.has('actual_output') || !hiddenSeries.has('planned_output'));
          return (
        <>
        {denseBarsHidden && (
          <div className="v3-dense-hint" data-dense-bars-hint="1">
            当前区间含 {chartDataPoints.length} 个时间点，已按高密度规范自动隐藏产出背景柱、保留清晰趋势线（悬停仍可查看产出明细，或拖动下方滑块局部放大）。
          </div>
        )}
        <div className="v3-chart-canvas" style={{ height: chartHeight + (showBalanceBrush || showInvBrush ? 54 : 18) }}>
          <div className="v3-yaxis-unit" data-cockpit-yaxis-unit="1">左轴：{activeChartUnit}{effectiveAgg === 'weekly_avg' ? '/周' : ''}</div>
          {view === 'inventory' && (
            <div className="v3-yaxis-unit" data-cockpit-dos-axis-unit="1" style={{ left: 'auto', right: 12, color: '#0f766e' }}>
              右轴：可售天数（天）
            </div>
          )}
          <ResponsiveContainer width="100%" height="100%">
            {view === 'balance' ? (
              <ComposedChart data={chartDataPoints} margin={{ top: 38, right: 16, left: 6, bottom: showBalanceBrush ? 18 : 10 }}>
                <defs>
                  <linearGradient id="cockpitCiGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#6366f1" stopOpacity={0.22} />
                    <stop offset="100%" stopColor="#6366f1" stopOpacity={0.04} />
                  </linearGradient>
                </defs>
                {firstForecast && lastForecast && (
                  <ReferenceArea
                    yAxisId="left"
                    x1={useStartAnchor ? lastHistPoint!.axis : firstForecast.axis}
                    x2={lastForecast.axis}
                    ifOverflow="extendDomain"
                    shape={renderForecastZoneBg({
                      futureCount: forecastPoints.length,
                      hasBars: hasBarsRendered,
                      anchorAtStart: useStartAnchor,
                      label: '',
                    })}
                  />
                )}
                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#edf2f7" />
                {balanceAxisLayout.yearBoundaryIndices.map((bi) => (
                  <ReferenceLine
                    yAxisId="left"
                    key={`yr-sep-${chartDataPoints[bi].axis}`}
                    x={chartDataPoints[bi].axis}
                    stroke="#cbd5e1"
                    strokeDasharray="3 3"
                    strokeWidth={1}
                  />
                ))}
                <XAxis
                  dataKey="axis"
                  tickLine={false}
                  axisLine={{ stroke: '#cbd5e1' }}
                  tickMargin={4}
                  interval={0}
                  padding={{ left: hasBarsRendered ? 0 : 18, right: hasBarsRendered ? 0 : 14 }}
                  height={showBalanceBrush ? 64 : 52}
                  tick={(tickProps: { x?: number; y?: number; index?: number; payload?: { value?: string } }) => {
                    const tx = Number(tickProps.x ?? 0);
                    const ty = Number(tickProps.y ?? 0);
                    const val = String(tickProps.payload?.value ?? '');
                    const idx = typeof tickProps.index === 'number'
                      ? tickProps.index
                      : chartDataPoints.findIndex((p) => p.axis === val);
                    const showTick = balanceAxisLayout.visibleTickIndices.has(idx);
                    const yearTag = balanceAxisLayout.yearAnchorByIndex.get(idx);
                    const pt = idx >= 0 ? chartDataPoints[idx] : undefined;
                    const anc = visibleHolidayIdx.has(idx) ? pt?.season_anchor : null;
                    if (!showTick && !yearTag && !anc) return <g />;
                    const displayTick = pt
                      ? formatCalendarTickLabel(pt.week, granularity, pt.isPartial ? pt.bucketWeeks : undefined)
                      : val;
                    return (
                      <g transform={`translate(${tx},${ty})`}>
                        {showTick && (
                          <text
                            x={0}
                            y={11}
                            textAnchor="middle"
                            fill={pt?.isPartial ? '#94a3b8' : '#475569'}
                            fontSize={10.5}
                            fontWeight={yearTag ? 600 : 400}
                            fontStyle={pt?.isPartial ? 'italic' : 'normal'}
                          >
                            {displayTick}
                          </text>
                        )}
                        {yearTag && (
                          <text
                            x={0}
                            y={25}
                            textAnchor="middle"
                            fill="#0f172a"
                            fontSize={10}
                            fontWeight={700}
                          >
                            {yearTag}
                          </text>
                        )}
                        {anc && (
                          <text
                            x={0}
                            y={yearTag ? 38 : 37}
                            textAnchor="middle"
                            fill={anc.tone === 'trough' ? '#0284c7' : '#d97706'}
                            fontSize={9.5}
                            fontWeight={700}
                          >
                            {anc.short}
                          </text>
                        )}
                      </g>
                    );
                  }}
                />
                <YAxis
                  yAxisId="left"
                  domain={yAxisCfg.domain}
                  ticks={yAxisCfg.ticks}
                  allowDecimals={!useRawCases}
                  tick={{ fontSize: 11, fill: '#64748b' }}
                  tickFormatter={(v: number) => fmtNum(v, yAxisCfg.decimals)}
                  tickLine={false}
                  axisLine={{ stroke: '#e2e8f0' }}
                  width={54}
                />
                <Tooltip position={{ y: 2 }} wrapperStyle={{ zIndex: 60, pointerEvents: 'none' }} allowEscapeViewBox={{ x: false, y: true }} cursor={{ stroke: '#4f46e5', strokeWidth: 1, strokeDasharray: '3 3' }} content={chartTooltip} />
                {!hiddenSeries.has('band') && (
                  <Area yAxisId="left" isAnimationActive={false} type="linear" dataKey="band" name="P10–P90" fill="url(#cockpitCiGrad)" stroke="none" activeDot={false} />
                )}
                {!denseBarsHidden && !hiddenSeries.has('actual_output') && (
                  <Bar yAxisId="left" stackId="output" isAnimationActive={false} dataKey="actual_output" name="实际产出" fill="#e2e8f0" stroke="#cbd5e1" strokeWidth={0.8} barSize={20} radius={[3, 3, 0, 0]} />
                )}
                {!denseBarsHidden && !hiddenSeries.has('planned_output') && (
                  <Bar yAxisId="left" stackId="output" isAnimationActive={false} dataKey="planned_output" name="计划产出" fill="#bfdbfe" stroke="#93c5fd" strokeWidth={0.8} fillOpacity={0.85} barSize={20} radius={[0, 0, 0, 0]} />
                )}
                {!denseBarsHidden && !hiddenSeries.has('prebuild_in_qty') && (
                  <Bar yAxisId="left" stackId="output" isAnimationActive={false} dataKey="prebuild_in_qty" name="跨周提前备库" fill="#2dd4bf" stroke="#0d9488" strokeWidth={0.8} fillOpacity={0.92} barSize={20} radius={[3, 3, 0, 0]} />
                )}
                {!hiddenSeries.has('actual_sales') && (
                  <Line yAxisId="left" isAnimationActive={false} type="monotone" dataKey="actual_sales" name="实际销量" stroke="#0f172a" strokeWidth={2.5} dot={false} activeDot={{ r: 4, fill: '#0f172a', stroke: '#fff', strokeWidth: 1.5 }} connectNulls={false} />
                )}
                {!hiddenSeries.has('forecast_need') && (
                  <Line yAxisId="left" isAnimationActive={false} type="monotone" dataKey="forecast_need" name="未来预测需求" stroke="#4f46e5" strokeWidth={2.4} strokeDasharray="6 4" dot={(dotProps: { cx?: number; cy?: number; payload?: { is_history?: boolean }; index?: number }) => { if (dotProps.cx == null || dotProps.cy == null) return <g key={dotProps.index} />; if (dotProps.payload?.is_history) { return <circle key={`seam-${dotProps.index}`} cx={dotProps.cx} cy={dotProps.cy} r={3.8} fill="#ffffff" stroke="#4f46e5" strokeWidth={2} />; } return <g key={dotProps.index} />; }} activeDot={{ r: 4.5, fill: '#4f46e5', stroke: '#fff', strokeWidth: 1.5 }} connectNulls={false} />
                )}
                {showSimLine && !hiddenSeries.has('sim_forecast_need') && (
                  <Line yAxisId="left" isAnimationActive={false} type="monotone" dataKey="sim_forecast_need" name="推演对比需求" stroke="#f97316" strokeWidth={2.8} strokeDasharray="6 3" dot={{ r: 3.5, fill: '#f97316', stroke: '#fff', strokeWidth: 1.5 }} activeDot={{ r: 4.5, fill: '#f97316', stroke: '#fff', strokeWidth: 1.5 }} connectNulls={false} />
                )}
                {!hiddenSeries.has('effective_capacity') && (
                  <Line yAxisId="left" isAnimationActive={false} type="monotone" dataKey="effective_capacity" name="有效产能" stroke="#dc2626" strokeWidth={2.5} dot={false} activeDot={{ r: 4, fill: '#dc2626', stroke: '#fff', strokeWidth: 1.5 }} connectNulls />
                )}

                {firstForecast && lastForecast && (
                  <ReferenceArea
                    yAxisId="left"
                    x1={useStartAnchor ? lastHistPoint!.axis : firstForecast.axis}
                    x2={lastForecast.axis}
                    isFront
                    ifOverflow="extendDomain"
                    shape={renderForecastSeamDivider({
                      futureCount: forecastPoints.length,
                      hasBars: hasBarsRendered,
                      anchorAtStart: useStartAnchor,
                      badgeText: '今日',
                      badgeOffsetY: -22,
                    })}
                  />
                )}
                {(() => {
                  const byWeek = new Map<string, NonNullable<CockpitV3['events']>>();
                  const gapWeeks = new Set(data.events.filter((e) => e.kind === 'gap').map((e) => e.week));
                  data.events.forEach((ev) => {
                    if (ev.kind === 'peak' && (ev.label.includes('+0%') || gapWeeks.has(ev.week))) return;
                    const list = byWeek.get(ev.week) ?? [];
                    list.push(ev);
                    byWeek.set(ev.week, list);
                  });
                  const orderedWeeks = Array.from(byWeek.entries())
                    .map(([wk, evs]) => ({
                      wk,
                      evs,
                      ptIdx: chartDataPoints.findIndex((p) => p.week === wk),
                      point: chartDataPoints.find((p) => p.week === wk),
                    }))
                    .filter((item) => item.point && item.point.forecast_need != null && item.ptIdx >= 0)
                    .sort((a, b) => a.ptIdx - b.ptIdx);

                  const nodes: JSX.Element[] = [];
                  let prevPtIdx = -99;
                  let prevStaggered = false;
                  orderedWeeks.forEach(({ evs, ptIdx, point }) => {
                    if (!point) return;
                    const nearPrev = ptIdx - prevPtIdx <= 2;
                    const liftExtra = nearPrev && !prevStaggered ? 20 : 0;
                    prevStaggered = liftExtra > 0;
                    prevPtIdx = ptIdx;
                    evs.forEach((e, idx) => {
                      const isGap = e.kind === 'gap';
                      nodes.push(
                        <ReferenceDot
                          yAxisId="left"
                          key={`${e.kind}-${e.week}`}
                          x={point.axis}
                          y={point.forecast_need ?? 0}
                          r={5}
                          fill={isGap ? '#dc2626' : '#f59e0b'}
                          fillOpacity={idx === 0 ? 1 : 0}
                          stroke="#fff"
                          strokeWidth={idx === 0 ? 2 : 0}
                          strokeOpacity={idx === 0 ? 1 : 0}
                          isFront
                          label={(props: { viewBox?: { x?: number; y?: number } }) => {
                            const cx = Number(props.viewBox?.x ?? 0);
                            const cy = Number(props.viewBox?.y ?? 0);
                            // 若与相邻周事件接近，交替放在点上方 / 点下方（+22px），彻底避免顶部天花板挤撞
                            const slotY = liftExtra > 0
                              ? cy + 22 + idx * 22
                              : Math.max(14, cy - 16 - (evs.length - 1) * 22) + idx * 22;
                            return (
                              <text
                                x={cx}
                                y={slotY}
                                textAnchor="middle"
                                fill={isGap ? '#b91c1c' : '#b45309'}
                                fontSize={10.5}
                                fontWeight={700}
                                paintOrder="stroke"
                                stroke="#ffffff"
                                strokeWidth={3}
                              >
                                {e.label}
                              </text>
                            );
                          }}
                        />,
                      );
                    });
                  });
                  return nodes;
                })()}
                {showBalanceBrush && (
                  <Brush
                    dataKey="axis"
                    height={20}
                    stroke="#6366f1"
                    fill="#f8fafc"
                    travellerWidth={8}
                    tickFormatter={(v: unknown) => formatCalendarTickLabel(String(v ?? ''), granularity)}
                  />
                )}
              </ComposedChart>
            ) : (
              <ComposedChart data={inventoryPoints} margin={{ top: 44, right: 16, left: 12, bottom: 8 }}>
                {firstInvForecast && lastInvForecast && (
                  <ReferenceArea
                    yAxisId="left"
                    x1={useInvStartAnchor ? lastInvHistPoint!.axis : firstInvForecast.axis}
                    x2={lastInvForecast.axis}
                    ifOverflow="extendDomain"
                    shape={renderForecastZoneBg({
                      futureCount: invForecastPoints.length,
                      hasBars: false,
                      anchorAtStart: useInvStartAnchor,
                      label: `未来库存预测（未来${futureCount}周）`,
                    })}
                  />
                )}
                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#edf2f7" />
                {invAxisLayout.yearBoundaryIndices.map((bi) => (
                  <ReferenceLine
                    yAxisId="left"
                    key={`inv-yr-sep-${inventoryPoints[bi].axis}`}
                    x={inventoryPoints[bi].axis}
                    stroke="#cbd5e1"
                    strokeDasharray="3 3"
                    strokeWidth={1}
                  />
                ))}
                <XAxis
                  dataKey="axis"
                  tickLine={false}
                  axisLine={{ stroke: '#cbd5e1' }}
                  padding={{ left: 26, right: 16 }}
                  interval={0}
                  height={showInvBrush ? 46 : 36}
                  tick={(tickProps: { x?: number; y?: number; index?: number; payload?: { value?: string } }) => {
                    const tx = Number(tickProps.x ?? 0);
                    const ty = Number(tickProps.y ?? 0);
                    const val = String(tickProps.payload?.value ?? '');
                    const idx = typeof tickProps.index === 'number'
                      ? tickProps.index
                      : inventoryPoints.findIndex((p) => p.axis === val);
                    const showTick = invAxisLayout.visibleTickIndices.has(idx);
                    const yearTag = invAxisLayout.yearAnchorByIndex.get(idx);
                    if (!showTick && !yearTag) return <g />;
                    const pt = idx >= 0 ? inventoryPoints[idx] : undefined;
                    return (
                      <g transform={`translate(${tx},${ty})`}>
                        {showTick && (
                          <text x={0} y={11} textAnchor="middle" fill="#475569" fontSize={10.5} fontWeight={yearTag ? 600 : 400}>
                            {pt ? formatCalendarTickLabel(pt.week, granularity) : val}
                          </text>
                        )}
                        {yearTag && (
                          <text x={0} y={25} textAnchor="middle" fill="#0f172a" fontSize={10} fontWeight={700}>
                            {yearTag}
                          </text>
                        )}
                      </g>
                    );
                  }}
                />
                <YAxis
                  yAxisId="left"
                  domain={yAxisCfg.domain}
                  ticks={yAxisCfg.ticks}
                  allowDecimals={!useRawCases}
                  tick={{ fontSize: 11, fill: '#64748b' }}
                  tickFormatter={(v: number) => fmtNum(v, yAxisCfg.decimals)}
                  tickLine={false}
                  axisLine={false}
                  width={54}
                />
                <YAxis
                  yAxisId="right"
                  orientation="right"
                  domain={dosYAxisCfg.domain}
                  ticks={dosYAxisCfg.ticks}
                  tick={{ fontSize: 10.5, fill: '#0f766e' }}
                  tickFormatter={(v: number) => `${v}天`}
                  tickLine={false}
                  axisLine={{ stroke: '#e2e8f0' }}
                  width={44}
                />
                <Tooltip
                  content={({ active, payload }) => {
                    if (!active || !payload?.length) return null;
                    const row = payload[0]?.payload as {
                      week?: string;
                      phase?: string;
                      axis?: string;
                      inventory?: number | null;
                      safety_stock?: number | null;
                      ss_red_min?: number | null;
                      ss_yellow_trigger?: number | null;
                      ss_green_max?: number | null;
                      ddmrp_zone?: 'red' | 'yellow' | 'green';
                      network_dos_days?: number | null;
                      bottleneck_wh_dos_days?: number | null;
                      bottleneck_wh_name?: string;
                      target_dos_days?: number | null;
                      prebuild_in_qty?: number | null;
                      prebuild_use_qty?: number | null;
                    } | undefined;
                    if (!row) return null;
                    return (
                      <ChartTooltipCard
                        theme="light"
                        minWidth={240}
                        title={row.week ? (granularity === 'quarter' ? `${row.axis || '—'} · 全网库存与可售天数` : formatWeekTooltipTitle(row.week, row.phase === 'history' ? 'history' : 'forecast', anchorWeek, granularity, '未来预测')) : `${row.axis || '—'} · 全网库存与可售天数`}
                        rows={[
                          { label: row.week === anchorWeek ? '当前起点在库' : '预计在库库存', value: `${fmtNum(row.inventory, tooltipDecimals)} ${chartUnit}`, color: '#2563eb', bold: true },
                          ...(row.week === anchorWeek
                            ? [{ label: '当前在途库存', value: `${fmtNum(kpis.inventory_transit_qty * chartFactor, tooltipDecimals)} ${chartUnit}`, color: '#0ea5e9' }]
                            : []),
                          { label: '安全库存线（黄区触发）', value: `${fmtNum(row.ss_yellow_trigger ?? row.safety_stock, tooltipDecimals)} ${chartUnit}`, color: '#f59e0b' },
                          ...(row.ss_green_max != null
                            ? [{ label: '绿区缓冲上限', value: `${fmtNum(row.ss_green_max, tooltipDecimals)} ${chartUnit}`, color: '#10b981' }]
                            : []),
                          ...(row.ss_red_min != null
                            ? [{ label: '红区预警底线', value: `${fmtNum(row.ss_red_min, tooltipDecimals)} ${chartUnit}`, color: '#ef4444' }]
                            : []),
                          ...(row.ddmrp_zone
                            ? [{
                                label: '当前 DDMRP 区间',
                                value: row.ddmrp_zone === 'red' ? '🔴 红区告急' : row.ddmrp_zone === 'yellow' ? '🟡 黄区触发' : '🟢 绿区健康（免碎单补货）',
                                color: row.ddmrp_zone === 'red' ? '#dc2626' : row.ddmrp_zone === 'yellow' ? '#d97706' : '#059669',
                                bold: true,
                              }]
                            : []),
                          ...(row.network_dos_days != null
                            ? [{ label: '全网可售天数', value: `${fmtNum(row.network_dos_days, 1)} 天`, color: '#059669', bold: true }]
                            : []),
                          ...(row.bottleneck_wh_dos_days != null
                            ? [{ label: `最紧缺仓可售天数${row.bottleneck_wh_name ? ` (${row.bottleneck_wh_name})` : ''}`, value: `${fmtNum(row.bottleneck_wh_dos_days, 1)} 天`, color: '#e11d48', bold: true }]
                            : []),
                          ...(row.target_dos_days != null
                            ? [{ label: '目标安全覆盖天数', value: `${fmtNum(row.target_dos_days, 1)} 天`, color: '#64748b' }]
                            : []),
                          ...((row.prebuild_in_qty ?? 0) > 0
                            ? [{ label: '跨周提前备库入库', value: `+${fmtNum(row.prebuild_in_qty, tooltipDecimals)} ${chartUnit}`, color: '#0d9488', bold: true }]
                            : []),
                          ...((row.prebuild_use_qty ?? 0) > 0
                            ? [{ label: '旺季动用前期备库', value: `${fmtNum(row.prebuild_use_qty, tooltipDecimals)} ${chartUnit}`, color: '#0284c7' }]
                            : []),
                        ]}
                      />
                    );
                  }}
                />
                <Area yAxisId="left" isAnimationActive={false} type="monotone" dataKey="ss_green_max" name="绿区缓冲上限" stroke="#10b981" strokeWidth={1.1} strokeDasharray="3 3" fill="#d1fae5" fillOpacity={0.32} dot={false} activeDot={false} connectNulls />
                <Area yAxisId="left" isAnimationActive={false} type="monotone" dataKey="ss_yellow_trigger" name="黄区触发带" stroke="#f59e0b" strokeWidth={1.6} strokeDasharray="5 4" fill="#fef3c7" fillOpacity={0.28} dot={false} activeDot={false} connectNulls />
                <Area yAxisId="left" isAnimationActive={false} type="monotone" dataKey="ss_red_min" name="红区底线" stroke="#ef4444" strokeWidth={1.2} strokeDasharray="3 3" fill="#fee2e2" fillOpacity={0.35} dot={false} activeDot={false} connectNulls />
                <Area yAxisId="left" isAnimationActive={false} type="monotone" dataKey="inventory" name="预计库存" stroke="#2563eb" strokeWidth={2.4} fill="#dbeafe" fillOpacity={0.55} activeDot={{ r: 4, fill: '#2563eb', stroke: '#fff', strokeWidth: 1.5 }} connectNulls />
                <Line yAxisId="left" isAnimationActive={false} type="monotone" dataKey="safety_stock" name="动态安全库存线" stroke="#d97706" strokeWidth={1.3} strokeDasharray="6 4" dot={false} activeDot={false} connectNulls />
                <Line yAxisId="right" isAnimationActive={false} type="monotone" dataKey="network_dos_days" name="全网 DOS (天)" stroke="#059669" strokeWidth={2.0} dot={false} activeDot={{ r: 3.5, fill: '#059669', stroke: '#fff', strokeWidth: 1.5 }} connectNulls />
                <Line yAxisId="right" isAnimationActive={false} type="monotone" dataKey="bottleneck_wh_dos_days" name="瓶颈仓 DOS (天)" stroke="#e11d48" strokeWidth={1.8} strokeDasharray="4 3" dot={false} activeDot={{ r: 3.5, fill: '#e11d48', stroke: '#fff', strokeWidth: 1.5 }} connectNulls />
                {firstInvForecast && lastInvForecast && (
                  <ReferenceArea
                    yAxisId="left"
                    x1={useInvStartAnchor ? lastInvHistPoint!.axis : firstInvForecast.axis}
                    x2={lastInvForecast.axis}
                    isFront
                    ifOverflow="extendDomain"
                    shape={renderForecastSeamDivider({
                      futureCount: invForecastPoints.length,
                      hasBars: false,
                      anchorAtStart: useInvStartAnchor,
                      badgeText: '今日',
                      badgeOffsetY: -24,
                    })}
                  />
                )}
                {showInvBrush && (
                  <Brush
                    dataKey="axis"
                    height={22}
                    stroke="#2563eb"
                    fill="#f8fafc"
                    travellerWidth={8}
                  />
                )}
              </ComposedChart>
            )}
          </ResponsiveContainer>
        </div>
        </>
          );
        })()}

        <div className="v3-cap-view-strip" data-cap-view-strip="1">
          {(() => {
            const fcRaw = (data?.balance_trend ?? []).filter((x) => x.phase === 'forecast');
            const fcWeeks = fcRaw.length || futureCount;
            const factorVal = metric === 'amount' ? (data?.kpis.avg_price ?? 0) / 10000 : (useRawCases ? 1 : 1 / 10000);
            const totalNeed = fcRaw.reduce((a, x) => a + Number(x.forecast_need || 0), 0) * factorVal;
            const totalCap = fcRaw.reduce((a, x) => a + Number(x.effective_capacity || 0), 0) * factorVal;
            const totalRawGap = fcRaw.reduce((a, x) => a + Number(x.bottleneck_gap || 0), 0) * factorVal;
            const totalPrebuild = fcRaw.reduce((a, x) => a + Number(x.prebuild_use_qty || 0), 0) * factorVal;
            const totalNetGap = fcRaw.reduce((a, x) => a + Number(x.net_gap_after_prebuild ?? x.bottleneck_gap ?? 0), 0) * factorVal;
            const totalNeedH = fcRaw.reduce((a, x) => a + Number(x.demand_hours || 0), 0);
            const totalAvailH = fcRaw.reduce((a, x) => a + Number(x.available_hours || 0), 0);
            const peakLoad = Math.max(0, ...fcRaw.map((x) => Number(x.bottleneck_load_pct || 0)));
            const bnLine = fcRaw.map((x) => x.bottleneck_line || '').find((x) => x) || '—';
            const scopeTag = fcWeeks >= 50 ? '未来 1 年合计' : `未来 ${fcWeeks} 周合计`;
            return capView === 'hours' ? (
              <>
                <span>标准工时视图 · {scopeTag}需求工时 <strong>{fmtNum(totalNeedH, 1)} h</strong></span>
                <span>{scopeTag}可用工时 <strong>{fmtNum(totalAvailH, 1)} h</strong></span>
                <span>峰值瓶颈负荷 <strong>{fmtNum(peakLoad, 1)}%</strong></span>
                <span>瓶颈产线 <strong>{bnLine}</strong></span>
              </>
            ) : (
              <>
                <span>产销{_uom}数视图 · {scopeTag}需求 <strong>{fmtNum(totalNeed, 0)} {chartUnit}</strong></span>
                <span>{scopeTag}有效产能 <strong>{fmtNum(totalCap, 0)} {chartUnit}</strong></span>
                <span>
                  备库后净缺口 <strong>{fmtNum(totalNetGap, totalNetGap > 0 && totalNetGap < 1 ? 2 : 0)} {chartUnit}</strong>
                  {totalPrebuild > 0 && (
                    <span style={{ color: '#047857', marginLeft: 4 }}>
                      （原 {fmtNum(totalRawGap, totalRawGap > 0 && totalRawGap < 1 ? 2 : 0)} − 提前备库化解 {fmtNum(totalPrebuild, totalPrebuild > 0 && totalPrebuild < 1 ? 2 : 0)}）
                    </span>
                  )}
                </span>
                <span>计划产出 + 备库 + 净缺口 = 需求</span>
              </>
            );
          })()}
        </div>

        <div className="v3-phase-strip is-cockpit" data-cockpit-phase-strip="1" style={{ '--seam': cockpitSeamFrac } as CSSProperties}>
          {histCount > 0 && (
            <span
              className="is-history"
              style={{
                flex: `${Math.max(0.14, cockpitSeamFrac)} 1 0%`,
                minWidth: 108,
              }}
            >
              {cockpitSeamFrac < 0.2
                ? `历史（${histCount >= 50 ? '1年' : `${histCount}周`}）`
                : histCount >= 50
                  ? '历史实绩（近 1 年 · 12 个月）'
                  : `历史实绩（近 ${histCount} 周）`}
            </span>
          )}
          {futureCount > 0 && (
            <span
              className="is-future"
              style={{
                flex: `${Math.max(0.14, 1 - cockpitSeamFrac)} 1 0%`,
                minWidth: 112,
              }}
            >
              {1 - cockpitSeamFrac < 0.22
                ? `预测（${futureCount >= 50 ? '1年' : `${futureCount}周`}）`
                : futureCount >= 50
                  ? '未来预测与计划（未来 1 年 · 12 个月）'
                  : `未来预测与计划（未来 ${futureCount} 周）`}
            </span>
          )}
        </div>

      </section>

      {/* 右侧：产线负荷与齐套红绿灯（可内部滚动） */}
      <section className="card v136-cockpit-lines" data-testid="v136-cockpit-line-loads">
        <div className="v136-card-head">
          <div>
            <h3>产线负荷与齐套红绿灯</h3>
            <div style={{ fontSize: 11, color: '#64748b', marginTop: 1 }}>
              未来 14 天 APS 排程负荷（年货高峰见左图）
            </div>
          </div>
          <span className="v136-pill">{((kpis.line_load_bars && kpis.line_load_bars.length > 0) ? kpis.line_load_bars : fallbackLineBars).length} 条产线</span>
        </div>
        <div className="v136-card-scroll">
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            {[...((kpis.line_load_bars && kpis.line_load_bars.length > 0) ? kpis.line_load_bars : fallbackLineBars)]
              .sort((a, b) => {
                const as = Number('shortage_jobs' in a ? (a.shortage_jobs || 0) : 0);
                const bs = Number('shortage_jobs' in b ? (b.shortage_jobs || 0) : 0);
                if (bs !== as) return bs - as;
                return Number(b.load_pct || 0) - Number(a.load_pct || 0);
              })
              .map((ln) => {
              const pct = Number(ln.load_pct || 0);
              const isOver = pct >= 90;
              const isHigh = pct >= 80 && pct < 90;
              const barColor = isOver ? '#ef4444' : isHigh ? '#f59e0b' : pct >= 70 ? '#2563eb' : '#10b981';
              const statusTxt = isOver ? '超负荷' : isHigh ? '高负荷' : pct >= 70 ? '正常' : '充裕';
              const lineShortage = Number('shortage_jobs' in ln ? (ln.shortage_jobs || 0) : 0);
              const kitBad = lineShortage > 0;
              return (
                <button
                  key={ln.line_code}
                  type="button"
                  onClick={() => navigate(`/aps?focus=capacity&line=${encodeURIComponent(ln.line_code)}`)}
                  style={{
                    textAlign: 'left',
                    border: 'none',
                    borderBottom: '1px solid #f1f5f9',
                    background: 'transparent',
                    padding: '2px 2px 5px',
                    cursor: 'pointer',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 5 }}>
                    <span style={{ fontSize: 12.5, fontWeight: 600, color: '#0f172a' }}>
                      {ln.line_name?.startsWith(ln.line_code) ? ln.line_name : `${ln.line_code} ${ln.line_name}`}{isOver ? ' · 瓶颈' : ''}
                    </span>
                    <span className={`v136-status ${kitBad ? 'is-risk' : 'is-ok'}`}>
                      {kitBad ? `缺料风险(${lineShortage})` : '● 齐套'}
                    </span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                    <div style={{ flex: 1, height: 7, background: '#f1f5f9', borderRadius: 99, overflow: 'hidden' }}>
                      <div style={{ width: `${Math.min(100, pct)}%`, height: '100%', background: barColor, borderRadius: 99 }} />
                    </div>
                    <span className="tnum" style={{ fontSize: 11.5, fontWeight: 700, color: barColor, minWidth: 82, textAlign: 'right' }}>
                      ● {statusTxt} {fmtNum(pct, 1)}%
                    </span>
                  </div>
                </button>
              );
            })}
            {((!kpis.line_load_bars || kpis.line_load_bars.length === 0) && fallbackLineBars.length === 0) && (
              <div style={{ textAlign: 'center', color: '#64748b', fontSize: 12, padding: 16 }}>正在加载产线负荷数据...</div>
            )}
          </div>
        </div>
      </section>
      </div>

      {/* 底部通栏：高优待决策异常（真值口径 + 去重 + 徽标同源 + 展开详情 + 当场生成分支闭环） */}
      {(() => {
        type SubItem = { sku_id: string; sku_name: string; on_hand: number; status: string; capital: number };
        type MergedRow = {
          key: string;
          alertId?: string;
          title: string;
          typeLabel: string;
          tone: 'is-risk' | 'is-warn';
          amountKind: '涉险销售' | '资金占用';
          amountYuan: number;
          rootCause: string;
          suggestion: string;
          actionLabel: string;
          branchKind: string;
          branchPayload: Record<string, unknown>;
          subItems?: SubItem[];
          onAction: () => void;
        };
        const splitCauseAndAdvice = (raw: string, fallbackAdvice: string): { cause: string; advice: string } => {
          const clean = raw.trim();
          const m = clean.match(/^(.*?)[；;，,]?\s*(建议.+)$/);
          if (m && m[1].trim() && m[2].trim()) {
            return { cause: m[1].trim(), advice: m[2].trim() };
          }
          if (clean.startsWith('建议')) {
            return { cause: '产销供需失衡或库存周转异常', advice: clean };
          }
          return { cause: clean || '产销供需波动导致履约风险', advice: fallbackAdvice };
        };
        const hasInvSummaryAlert = (data.alerts || []).some((al) => al.id === 'ALT-INV');
        const mergedRows: MergedRow[] = [];

        (data.alerts || []).forEach((al, idx) => {
          const isInv = al.id === 'ALT-INV';
          const fallbackAdv =
            al.target_route === '/demand'
              ? '建议复核异常波动 SKU 预测并锁定促销增量'
              : al.target_route === '/inventory'
                ? '建议核查真缺料/隔离批次并执行调拨或去化'
                : '建议进入 APS 沙箱调整班次、替代料或委外分流';
          const { cause, advice } = splitCauseAndAdvice(al.detail || al.impact_text || '', fallbackAdv);
          mergedRows.push({
            key: `al-${al.id || idx}`,
            alertId: al.id,
            title: al.title,
            typeLabel: al.category || '经营警示',
            tone: al.level === '高' || al.level === 'high' || al.level === 'critical' ? 'is-risk' : 'is-warn',
            amountKind: isInv ? '资金占用' : '涉险销售',
            amountYuan: Math.abs(Number(al.impact_cash || 0)),
            rootCause: cause,
            suggestion: advice,
            actionLabel: al.target_route === '/demand' ? '调预测 →' : al.target_route === '/inventory' ? (isInv ? '查临期 →' : '查齐套 →') : '定位排产 →',
            branchKind: al.id === 'ALT-INV' ? 'near_expiry_scan' : al.id === 'ALT-CAP' ? 'peak_stress_preview' : 'safety_stock_change',
            branchPayload: { ...(al.playbook_params || {}), alert_id: al.id, title: al.title, factory },
            subItems: isInv ? (al.sub_items || data.resource_insights.overstock_top || []).slice(0, 3) : undefined,
            onAction: () => {
              if (al.target_route) locateAlert(al);
              else navigate('/aps');
            },
          });
        });

        (data.resource_insights.stockout_top || []).forEach((st, idx) => {
          const days = Number(st.coverage_days ?? 0);
          const wk = Number(st.weekly_demand ?? 0);
          const repQty = Number(st.suggested_replenish_qty ?? 0);
          const isSubWhOnly = st.status === '分仓缺货' && days >= 7.0;
          mergedRows.push({
            key: `st-${st.sku_id || idx}`,
            title: `${st.sku_id || ''} ${st.sku_name || '高风险缺货 SKU'}`.trim(),
            typeLabel: isSubWhOnly ? '分仓失衡' : '断货风险',
            tone: isSubWhOnly ? 'is-warn' : 'is-risk',
            amountKind: '涉险销售',
            amountYuan: Math.abs(Number(st.risk_sales_yuan ?? (wk * Number(kpis.avg_price || 0)))),
            rootCause: st.reason || `可用库存仅够 ${days.toFixed(1)} 天（周均需求 ${fmtNum(wk, 0)} ${_uom}）`,
            suggestion: isSubWhOnly
              ? `全网总量充足，建议优先从富余仓执行跨仓调拨平衡分仓${repQty > 0 ? `（如需补产约 ${fmtNum(repQty, 0)} ${_uom}）` : ''}`
              : repQty > 0
                ? `按安全库存净需求测算建议优先补产 ${fmtNum(repQty, 0)} ${_uom}，并核查分仓调拨`
                : '建议核查分仓调拨或优先排产补库',
            actionLabel: isSubWhOnly ? '去调拨 →' : '查库存 →',
            branchKind: 'safety_stock_change',
            branchPayload: { sku_id: st.sku_id, suggested_replenish_qty: repQty, factory },
            onAction: () => navigate(isSubWhOnly ? `/sop?tab=product&sku=${encodeURIComponent(st.sku_id || '')}` : `/inventory?tab=stock&sku=${encodeURIComponent(st.sku_id || '')}`),
          });
        });

        if (!hasInvSummaryAlert) {
          (data.resource_insights.overstock_top || []).slice(0, 2).forEach((ov, idx) => {
            mergedRows.push({
              key: `ov-${ov.sku_id || idx}`,
              title: `${ov.sku_id || ''} ${ov.sku_name || '积压/临期 SKU'}`.trim(),
              typeLabel: '临期/积压',
              tone: 'is-warn',
              amountKind: '资金占用',
              amountYuan: Math.abs(Number(ov.capital || (Number(ov.on_hand || 0) * Number(kpis.avg_cost || 0)) || 0)),
              rootCause: ov.status || '库存周转偏慢，存在渠道效期折损风险',
              suggestion: '建议启动特通/商超定向促销去化，并立即暂停下周同款补产',
              actionLabel: '查临期 →',
              branchKind: 'near_expiry_scan',
              branchPayload: { sku_id: ov.sku_id, factory },
              onAction: () => navigate(`/inventory?tab=expiry&sku=${encodeURIComponent(ov.sku_id || '')}`),
            });
          });
        }

        const openDecisionBranch = async (row: MergedRow) => {
          setBranchBusyKey(row.key);
          try {
            if (row.branchKind === 'near_expiry_scan') {
              const scanRes = await apiPost<{ branches?: PlanBranchDiffRecord[] }>('/inventory-truth/near-expiry/scan', { factory });
              const first = scanRes?.branches?.[0];
              if (first) {
                setActiveBranch(first);
                return;
              }
            }
            const res = await apiPost<{ branch?: PlanBranchDiffRecord }>('/plan-branches/compute', {
              kind: row.branchKind === 'near_expiry_scan' ? 'safety_stock_change' : row.branchKind,
              title: `处置建议分支：${row.title}`,
              payload: row.branchPayload,
              precision: 'fast',
              owner_role: currentUser.role || '管理层',
              actor: currentUser.display_name,
            });
            if (res?.branch) {
              setActiveBranch(res.branch);
            } else {
              pushToast('ok', '已生成待确认处置分支，请前往异常决策中心查看');
            }
          } catch (err) {
            pushToast('err', err instanceof Error ? err.message : '生成处置分支失败');
          } finally {
            setBranchBusyKey(null);
          }
        };

        const fcPts = (data.balance_trend || []).filter((pt) => pt.phase === 'forecast');
        const resolved = Math.round(fcPts.reduce((acc, pt) => acc + Number(pt.prebuild_use_qty || 0), 0));
        const rawGap = Math.round(fcPts.reduce((acc, pt) => acc + Number(pt.gap || 0), 0));
        const netGap = Math.round(fcPts.reduce((acc, pt) => acc + Number(pt.net_gap_after_prebuild ?? pt.gap ?? 0), 0));
        const topCapRow = mergedRows.find((r) => r.alertId === 'ALT-CAP') || mergedRows[0] || null;

        return (
          <section className="card v136-cockpit-bottom" data-testid="v136-cockpit-merged-decisions">
            <div className="v136-card-head">
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <h3>高优待决策异常（问题 · 根因 · 决策建议）</h3>
                <span className="v136-pill" data-testid="cockpit-decision-count">{mergedRows.length}</span>
                {resolved > 0 && (
                  <span
                    className="v1412-auto-resolved-pill"
                    title="系统已在弹性区内自动利用前期空闲产线提前备库消化该部分高峰缺口；下表仅展示突破仓容/保质期等硬约束、需人工拍板的剩余事项"
                  >
                    ✓ 系统已自动提前备库化解 {fmtNum(resolved)} 箱{netGap > 0 ? `（原缺口 ${fmtNum(rawGap)} → 净缺口 ${fmtNum(netGap)} 箱）` : '（产能缺口已全部化解）'}
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn-xs" onClick={() => setScorecardOpen(true)}>
                  📊 跨部门记分卡
                </button>
                <button type="button" className="btn btn-xs" onClick={() => navigate('/decisions')}>
                  全部异常中心 →
                </button>
                <button
                  type="button"
                  className="btn btn-xs btn-primary"
                  disabled={Boolean(branchBusyKey)}
                  onClick={() => {
                    if (topCapRow) void openDecisionBranch(topCapRow);
                    else navigate('/decisions');
                  }}
                >
                  {branchBusyKey ? '分支生成中…' : '一键生成处置分支'}
                </button>
              </div>
            </div>
            <div className="v136-card-scroll" style={{ padding: '0 14px 8px' }}>
              <table className="v136-table v136-cockpit-decision-table">
                <thead>
                  <tr>
                    <th style={{ width: 42 }}>序号</th>
                    <th style={{ width: '21%' }}>问题 / SKU 与异常事项</th>
                    <th style={{ width: 102 }}>异常类型</th>
                    <th className="num" style={{ width: 118 }}>涉险金额 / 资金占用</th>
                    <th style={{ width: '21%' }}>根因定位</th>
                    <th style={{ width: '23%' }}>可执行决策建议</th>
                    <th style={{ width: 168, textAlign: 'right' }}>处置动作</th>
                  </tr>
                </thead>
                <tbody>
                  {mergedRows.length === 0 && (
                    <tr>
                      <td colSpan={7} style={{ textAlign: 'center', color: '#64748b', padding: 14 }}>当前全厂产销均衡，暂无高优待决策异常</td>
                    </tr>
                  )}
                  {mergedRows.map((row, idx) => {
                    const expanded = expandedDecisionKey === row.key;
                    return (
                      <Fragment key={row.key}>
                        <tr
                          style={{ cursor: 'pointer' }}
                          onClick={() => setExpandedDecisionKey((cur) => (cur === row.key ? null : row.key))}
                          title="点击展开完整根因、建议与明细"
                        >
                          <td className="tnum" style={{ color: '#64748b', fontWeight: 600 }}>
                            {String(idx + 1).padStart(2, '0')}
                          </td>
                          <td style={{ fontWeight: 600, color: '#0f172a', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={row.title}>
                            <span style={{ marginRight: 4, color: '#94a3b8', fontSize: 10 }}>{expanded ? '▼' : '▸'}</span>
                            {row.title}
                          </td>
                          <td><span className={`v136-status ${row.tone}`}>● {row.typeLabel}</span></td>
                          <td className="num tnum" style={{ fontWeight: 700, color: row.amountKind === '资金占用' ? '#b45309' : '#0f172a', whiteSpace: 'nowrap' }}>
                            {row.amountYuan > 0 ? (
                              <span>
                                <small style={{ fontSize: 10, fontWeight: 500, color: '#64748b', marginRight: 3 }}>{row.amountKind}</small>
                                ¥{fmtNum(row.amountYuan / 10000, 1)}万
                              </span>
                            ) : '—'}
                          </td>
                          <td style={{ color: '#475569', fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={row.rootCause}>{row.rootCause}</td>
                          <td style={{ color: '#1d4ed8', fontSize: 12, fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={row.suggestion}>💡 {row.suggestion}</td>
                          <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }} onClick={(e) => e.stopPropagation()}>
                            <div style={{ display: 'inline-flex', gap: 6 }}>
                              <button
                                type="button"
                                className="btn btn-xs btn-primary"
                                disabled={branchBusyKey === row.key}
                                onClick={() => void openDecisionBranch(row)}
                              >
                                {branchBusyKey === row.key ? '算中…' : '生成分支'}
                              </button>
                              <button
                                type="button"
                                className="btn btn-xs"
                                onClick={row.onAction}
                                style={{ borderColor: '#bfdbfe', color: '#1d4ed8', background: '#eff6ff', fontWeight: 600 }}
                              >
                                {row.actionLabel}
                              </button>
                            </div>
                          </td>
                        </tr>
                        {expanded && (
                          <tr style={{ background: '#f8fafc' }}>
                            <td />
                            <td colSpan={6} style={{ padding: '10px 12px', fontSize: 12, color: '#334155', lineHeight: 1.65 }}>
                              <div><strong>完整根因：</strong>{row.rootCause}</div>
                              <div style={{ color: '#1d4ed8', marginTop: 4 }}><strong>执行建议：</strong>{row.suggestion}</div>
                              {row.subItems && row.subItems.length > 0 && (
                                <div style={{ marginTop: 8, paddingTop: 8, borderTop: '1px dashed #cbd5e1' }}>
                                  <div style={{ fontWeight: 600, marginBottom: 4, color: '#475569' }}>包含的重点临期 / 积压明细（已去重归并，不再重复计行）：</div>
                                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                                    {row.subItems.map((si) => (
                                      <span key={si.sku_id} className="pill pill-warn" style={{ fontSize: 11 }}>
                                        {si.sku_id} {si.sku_name} · {fmtNum(si.on_hand, 0)} {_uom} · ¥{fmtNum(si.capital / 10000, 1)}万（{si.status}）
                                      </span>
                                    ))}
                                  </div>
                                </div>
                              )}
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        );
      })()}

      <PlanBranchDiffModal
        open={Boolean(activeBranch)}
        branch={activeBranch}
        onClose={() => setActiveBranch(null)}
        onBranchChange={(next) => setActiveBranch(next)}
        onMerged={() => {
          setActiveBranch(null);
          pushToast('ok', '处置分支已合并入主计划并失效缓存');
          refreshAll();
        }}
      />

      <SlideDrawer
        open={scorecardOpen}
        onClose={() => setScorecardOpen(false)}
        title="跨部门产销偏差归因记分卡 (S&OP Accountability)"
        width={960}
      >
        <AccountabilityCard />
      </SlideDrawer>

      {simState.active && (
        <div className="v3-sim-note">
          全站平行推演已激活：上方 KPI 与曲线为推演对比值，正式发布前不覆盖生效计划。
          <button className="btn btn-sm btn-soft" onClick={openGlobalSim}>查看推演草稿 →</button>
        </div>
      )}
    </div>
  );
}