import { useAppContext, useAsOfDate } from '../store/AppContext';
import { useEffect, useMemo, useState } from 'react';
import { fmtNum } from '../api/client';

export interface DayLabel {
  label: string;
  date: string;
  is_weekend: boolean;
}

export interface StageSegment {
  step_no: number;
  stage_name: string;
  tone: 'prep' | 'qc' | 'pack' | string;
  hours: number;
  start_pct: number;
  width_pct: number;
}

export interface ApsJob {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  factory_code?: string;
  plan_qty: number;
  plan_hours: number;
  setup_hours: number;
  setup_type?: string;
  net_rate?: number;
  is_frozen: boolean;
  freeze_broken_by_downtime?: boolean;
  locked?: boolean;
  is_locked?: boolean;
  pinned_start_hour?: number | null;
  stage_label?: string;
  order_level?: string;
  order_type?: string;
  station_slot?: number;
  overlap_ratio?: number;
  stage_segments?: StageSegment[];
  ss_borrow_qty?: number;
  ss_replenish_date?: string;
  partial_deliver_qty?: number;
  backorder_qty?: number;
  manual_override_note?: string;
  conflict_reasons?: string[];
  start_day: number | null;
  end_day?: number | null;
  start_hour: number;
  axis_hours_per_day?: number;
  axis_start_hour: number | null;
  axis_end_hour?: number | null;
  duration_hours: number;
  start_date: string;
  end_date?: string;
  due_date: string;
  due_hour: number;
  due_margin_hours?: number | null;
  kitting_status: string;
  shortage_detail: string;
  on_time: boolean;
  status: string;
  allowed_lines: string[];
  changeover_rule?: string;
  reason?: string;
  is_sandbox_new?: boolean;
  is_sandbox_modified?: boolean;
  sandbox_note?: string;
  check_status?: 'green' | 'red' | 'yellow_override';
  check_issues?: string[];
  replenish_warning?: string;
  override_reason?: string;
  overtime_hours_added?: number;
  root_cause_type?: string;
  root_cause_detail?: string;
  clock_start?: string;
  clock_end?: string;
  prev_mo_id?: string;
  prev_sku_name?: string;
  next_mo_id?: string;
  next_sku_name?: string;
  continuation_from_prev_day?: boolean;
  sellout_days_est?: number;
  overproduction_expiry_risk?: boolean;
  route_operations?: { op_seq: number; op_name: string; duration_hours: number; wait_after_hours: number; is_hard_wait: boolean; resource: string; start_offset_h?: number }[];
  route_source?: string;
  cooling_hold_hours?: number;
  qa_hold_hours?: number;
  hard_wait_hours?: number;
  staff_count?: number;
  mold_count?: number;
  equipment?: string;
  shift_plan?: string;
  bom_losses?: { material_id: string; material_name: string; unit: string; usage_per_unit: number; scrap_rate_pct: number; standard_need: number; need_with_loss: number; on_hand: number; in_transit: number; gap_qty: number; eta_date: string; supplier: string }[];
  bom_loss_total_qty?: number;
  pegging?: {
    demand_source: string;
    orders: { order_id: string; customer: string; channel: string; qty: number; due_date: string; priority: string; order_type: string }[];
    order_qty_sum: number;
    forecast_fill_qty: number;
    forecast_ratio_pct: number;
    downstream: string;
    semi_finished: { upstream_mo_id: string; upstream_sku: string; upstream_line: string; upstream_end: string; link_type: string } | null;
  };
}

export interface LineLoad {
  line_code: string;
  line_name: string;
  factory_code?: string;
  category?: string;
  continuous_ops?: boolean;
  rest_weekday?: number;
  parallel_stations?: number;
  load_pct: number;
  scheduled_hours: number;
  available_hours: number;
  job_count: number;
  overflow_count?: number;
  shortage_count?: number;
}

export interface TimelineBlock {
  id?: number;
  line_code: string;
  start_date?: string;
  end_date?: string;
  start_hour: number;
  hours: number;
  impact_h?: number;
  type: string;
  event_category?: 'PM' | 'BD' | 'PdM';
  status?: 'active' | 'recovered' | 'degraded' | 'converted';
  degraded_speed_pct?: number;
  source?: string;
  label: string;
  rule?: string;
  mo_id?: string;
  sku_name?: string;
  down_type?: string;
}

export interface DailyTimeSlice {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  kind: 'run' | 'setup' | 'cip' | 'downtime';
  start_hour: number;
  end_hour: number;
  start_clock: string;
  end_clock: string;
  hours: number;
  qty: number;
  station_slot: number;
  setup_type?: string;
}

export interface DailyCalendarCell {
  day_idx: number;
  plan_date: string;
  shift_mode: string;
  is_custom: boolean;
  is_off: boolean;
  base_hours: number;
  overtime_hours: number;
  downtime_hours: number;
  cap_hours: number;
  used_hours: number;
  used_qty: number;
  sku_count: number;
  load_pct: number;
  is_overloaded: boolean;
  slices?: DailyTimeSlice[];
}

export interface SkuLineRowMeta {
  sku_id: string;
  sku_name: string;
  line_code: string;
  net_rate: number;
  eff_factor: number;
  is_primary: boolean;
  job_count: number;
  total_qty: number;
  total_hours: number;
}

export interface SkuLineRateEntry {
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  net_rate: number;
  eff_factor: number;
  is_primary: boolean;
  daily_capacity_cases: number;
  is_custom: boolean;
}

export interface UndoStackItem {
  snapshot_id: string;
  action_label: string;
  target_ref: string;
  actor: string;
  created_at: string;
}

export interface AvailableSkuItem {
  sku_id: string;
  sku_name: string;
  main_line: string;
  category: string;
  unit: string;
}

export interface DailyPlanRow {
  plan_date: string;
  day_label: string;
  workshop_name: string;
  line_code: string;
  line_name: string;
  shift_label: string;
  day_cap_hours: number;
  day_load_pct: number;
  mo_id: string;
  sku_id: string;
  sku_name: string;
  daily_qty: number;
  daily_hours: number;
  net_rate: number;
  setup_note: string;
  due_date: string;
  is_frozen: boolean;
  check_status: string;
}

export interface DispatchRow {
  mo_id: string;
  factory_code: string;
  workshop_name: string;
  line_code: string;
  line_name: string;
  start_date: string;
  due_date: string;
  sku_id: string;
  sku_name: string;
  plan_qty: number;
  plan_hours: number;
  is_frozen: boolean;
  check_status: string;
}

export interface PickingRow {
  mo_id: string;
  line_name: string;
  start_date: string;
  sku_id: string;
  sku_name: string;
  stage_name?: string;
  material_id: string;
  material_name: string;
  required_qty: number;
  unit: string;
  on_hand: number;
  status: string;
}

export interface ExpediteAlternateRow {
  mo_id?: string;
  sku_id?: string;
  sku_name?: string;
  line_name?: string;
  due_date?: string;
  supplier?: string;
  material_id: string;
  material_name: string;
  required_qty?: number;
  on_hand?: number;
  in_transit?: number;
  shortage_gap?: number;
  shortage_qty?: number;
  unit: string;
  current_eta?: string;
  eta_date?: string;
  impacted_mos?: string[];
  has_alternate?: boolean;
  alt_material_id?: string;
  alt_material_name?: string;
  alt_enabled?: boolean;
  recommended_action?: string;
  action_suggestion?: string;
}

export interface DispatchSheetData {
  factory: string;
  target_date: string;
  line_code?: string;
  available_dates: string[];
  available_lines?: { line_code: string; line_name: string }[];
  summary: {
    total_orders: number;
    total_daily_rows?: number;
    total_qty: number;
    total_hours: number;
    total_materials: number;
    expedite_count?: number;
  };
  daily_plan_rows?: DailyPlanRow[];
  dispatch_rows: DispatchRow[];
  picking_rows: PickingRow[];
  expedite_and_alternate_rows?: ExpediteAlternateRow[];
  abnormal_items?: {
    mo_id: string;
    sku_id: string;
    sku_name: string;
    line_code: string;
    due_date: string;
    status: string;
    root_cause_type: string;
    root_cause_detail: string;
  }[];
}

export interface ShortageChannelRow {
  channel_name: string;
  priority_rank: number;
  share_pct: number;
  demand_qty: number;
  allocated_qty: number;
  shortage_qty: number;
  fill_rate_pct: number;
  status: string;
}

export interface ShortageSkuItem {
  sku_id: string;
  sku_name: string;
  category: string;
  main_line: string;
  demand_qty: number;
  supply_qty: number;
  shortage_qty: number;
  fill_rate_pct: number;
  channels: ShortageChannelRow[];
}

export interface ShortageAllocationBoard {
  factory: string;
  weeks: string[];
  shortage_sku_count: number;
  total_shortage_qty: number;
  items: ShortageSkuItem[];
}

const SHIFT_PRESETS: { value: string; label: string; base: number; ot: number; off: boolean }[] = [
  { value: 'standard', label: '常规单班（8h）', base: 8, ot: 0, off: false },
  { value: 'overtime_2h', label: '平日加班 +2h（10h）', base: 8, ot: 2, off: false },
  { value: 'overtime_4h', label: '平日加班 +4h（12h）', base: 8, ot: 4, off: false },
  { value: 'double_shift', label: '双班倒（16h）', base: 16, ot: 0, off: false },
  { value: 'triple_shift', label: '三班连轴不停（22h）', base: 22, ot: 0, off: false },
  { value: 'weekend_open', label: '周末开班（8+2h）', base: 8, ot: 2, off: false },
  { value: 'shutdown', label: '单线计划停线（0h）', base: 0, ot: 0, off: true },
];

const REST_WD_OPTIONS: { value: number; label: string }[] = [
  { value: -1, label: '人休机不停（四班三倒 · 7天连轴无休）' },
  { value: 6, label: '单线周日公休（6天/周）' },
  { value: 2, label: '单线周三错峰轮休（周日照常开班）' },
  { value: 1, label: '单线周二错峰轮休（周日照常开班）' },
  { value: 5, label: '单线周六错峰轮休（周日照常开班）' },
];

export function DailyShiftModal({
  open,
  lineCode,
  lineName,
  cell,
  dayLabels = [],
  currentContinuousOps = false,
  currentRestWeekday = 6,
  currentParallelStations = 1,
  busy,
  onClose,
  onSubmit,
  onSubmitBatch,
  onSubmitLinePolicy,
}: {
  open: boolean;
  lineCode: string;
  lineName: string;
  cell: DailyCalendarCell | null;
  dayLabels?: DayLabel[];
  currentContinuousOps?: boolean;
  currentRestWeekday?: number;
  currentParallelStations?: number;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    line_code: string;
    plan_date: string;
    shift_mode: string;
    base_hours: number;
    overtime_hours: number;
    is_off: boolean;
    notes: string;
  }) => void;
  onSubmitBatch?: (payload: {
    line_code: string;
    plan_dates: string[];
    shift_mode: string;
    base_hours: number;
    overtime_hours: number;
    is_off: boolean;
    notes: string;
  }) => void;
  onSubmitLinePolicy?: (payload: {
    line_code: string;
    continuous_ops: boolean;
    rest_weekday: number;
    parallel_stations: number;
  }) => void;
}) {
  const [shiftMode, setShiftMode] = useState('standard');
  const [baseHours, setBaseHours] = useState(8);
  const [otHours, setOtHours] = useState(0);
  const [notes, setNotes] = useState('');
  const [batchMode, setBatchMode] = useState(false);
  const [selectedDates, setSelectedDates] = useState<string[]>([]);
  const [restWd, setRestWd] = useState<number>(6);
  const [stations, setStations] = useState<number>(1);

  useEffect(() => {
    if (!cell) return;
    const matched = SHIFT_PRESETS.find((p) => p.value === cell.shift_mode);
    setShiftMode(matched ? matched.value : cell.is_off ? 'shutdown' : 'standard');
    setBaseHours(cell.base_hours);
    setOtHours(cell.overtime_hours);
    setNotes('');
    setBatchMode(false);
    setSelectedDates([cell.plan_date]);
    setRestWd(currentContinuousOps ? -1 : currentRestWeekday);
    setStations(Math.max(1, currentParallelStations));
  }, [cell, currentContinuousOps, currentRestWeekday, currentParallelStations]);

  if (!open || !cell) return null;

  const isOff = shiftMode === 'shutdown';
  const activeDates = batchMode && selectedDates.length > 0 ? selectedDates : [cell.plan_date];
  const estExtraCost = isOff ? 0 : Math.round((Math.max(0, baseHours - 8) * 0.35 + otHours) * 1240) * activeDates.length;

  const toggleDate = (dt: string) => {
    setSelectedDates((prev) => (prev.includes(dt) ? prev.filter((x) => x !== dt) : [...prev, dt]));
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 520 }} onClick={(e) => e.stopPropagation()} data-modal="daily-shift">
        <div className="modal-head">
          <div>
            <strong>单线班次与加班调节 · {lineName} ({lineCode})</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              仅作用于 {lineCode} 本产线，不影响其他产线 · 日期 {cell.plan_date}（D{cell.day_idx + 1}）· 已占 {fmtNum(cell.used_hours, 1)}h / 上限 {fmtNum(cell.cap_hours, 1)}h
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          {dayLabels.length > 1 && onSubmitBatch && (
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
              <div className="seg-group">
                <button type="button" className={`seg-btn ${!batchMode ? 'active' : ''}`} onClick={() => setBatchMode(false)}>
                  单日调班
                </button>
                <button type="button" className={`seg-btn ${batchMode ? 'active' : ''}`} data-shift-batch-tab="1" onClick={() => setBatchMode(true)}>
                  批量多日排班
                </button>
              </div>
              {batchMode && (
                <div style={{ display: 'flex', gap: 5 }}>
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() => setSelectedDates(dayLabels.filter((d) => d.is_weekend).map((d) => d.date))}
                  >
                    全选周末
                  </button>
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() => setSelectedDates(dayLabels.slice(0, 7).map((d) => d.date))}
                  >
                    首周7天
                  </button>
                </div>
              )}
            </div>
          )}

          {batchMode && dayLabels.length > 0 && (
            <div style={{ marginBottom: 10 }}>
              <div className="sub-text">勾选要批量应用班次的日期（已选 {selectedDates.length} 天，单次撤销可整批回退）：</div>
              <div className="v3-batch-days-grid">
                {dayLabels.map((d) => {
                  const picked = selectedDates.includes(d.date);
                  return (
                    <button
                      key={d.date}
                      type="button"
                      className={`v3-batch-day-chip ${picked ? 'is-picked' : ''}`}
                      data-batch-date={d.date}
                      onClick={() => toggleDate(d.date)}
                    >
                      {d.date.slice(5)} {d.is_weekend ? '休' : ''}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="v3-shift-presets">
            {SHIFT_PRESETS.map((p) => (
              <button
                key={p.value}
                type="button"
                className={`btn btn-xs ${shiftMode === p.value ? 'btn-primary' : ''}`}
                data-shift-preset={p.value}
                onClick={() => {
                  setShiftMode(p.value);
                  setBaseHours(p.base);
                  setOtHours(p.ot);
                }}
              >
                {p.label}
              </button>
            ))}
          </div>
          <div className="sim-form-grid" style={{ marginTop: 12 }}>
            <label className="sim-field">
              <span>正班工时（h）</span>
              <input
                type="number"
                min={0}
                max={24}
                step={1}
                disabled={isOff}
                value={baseHours}
                onChange={(e) => setBaseHours(Math.max(0, Math.min(24, Number(e.target.value) || 0)))}
              />
            </label>
            <label className="sim-field">
              <span>加班工时（h）</span>
              <input
                type="number"
                min={0}
                max={12}
                step={0.5}
                disabled={isOff}
                value={otHours}
                onChange={(e) => setOtHours(Math.max(0, Math.min(12, Number(e.target.value) || 0)))}
              />
            </label>
          </div>
          <label className="sim-field" style={{ marginTop: 10 }}>
            <span>调班/加班备注（可选）</span>
            <input
              type="text"
              placeholder="如：大促保交期临时开双班 / 订单回落周日停线"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          </label>
          <div className="v3-modal-hint tnum" style={{ marginTop: 10 }}>
            适用天数：<strong>{activeDates.length} 天</strong> · 单日上限：<strong>{isOff ? '0 h（停线）' : `${fmtNum(Math.max(0, baseHours + otHours), 1)} h`}</strong>
            · 预计额外班次/加班成本：<strong>¥{fmtNum(estExtraCost, 0)}</strong>
          </div>

          {onSubmitLinePolicy && (
            <div
              data-line-policy-box="1"
              style={{
                marginTop: 12,
                padding: '10px 12px',
                borderRadius: 8,
                background: '#f8fafc',
                border: '1px solid #cbd5e1',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <strong style={{ fontSize: 12.5 }}>单线独立轮休 / 人休机不停设置（仅影响 {lineCode}）</strong>
                <span className="pill pill-brand" style={{ fontSize: 10.5 }}>设备日历 ≠ 人事放假</span>
              </div>
              <div className="sim-form-grid">
                <label className="sim-field">
                  <span>{lineCode} 本线周期运转模式</span>
                  <select
                    className="v3-select"
                    data-line-rest-select="1"
                    value={restWd}
                    onChange={(e) => setRestWd(Number(e.target.value))}
                  >
                    {REST_WD_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>{opt.label}</option>
                    ))}
                  </select>
                </label>
                <label className="sim-field">
                  <span>同线并发工位数（多 SKU 并排）</span>
                  <input
                    type="number"
                    min={1}
                    max={6}
                    value={stations}
                    data-line-stations-input="1"
                    onChange={(e) => setStations(Math.max(1, Math.min(6, Number(e.target.value) || 1)))}
                  />
                </label>
              </div>
              <div style={{ marginTop: 8, display: 'flex', justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-xs btn-soft"
                  disabled={busy}
                  data-line-policy-save="1"
                  onClick={() =>
                    onSubmitLinePolicy({
                      line_code: lineCode,
                      continuous_ops: restWd === -1,
                      rest_weekday: restWd,
                      parallel_stations: stations,
                    })
                  }
                >
                  应用 {lineCode} 独立周期班制
                </button>
              </div>
            </div>
          )}
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || (batchMode && selectedDates.length === 0)}
            data-daily-shift-save="1"
            onClick={() => {
              if (batchMode && onSubmitBatch && selectedDates.length > 0) {
                onSubmitBatch({
                  line_code: lineCode,
                  plan_dates: selectedDates,
                  shift_mode: shiftMode,
                  base_hours: isOff ? 0 : baseHours,
                  overtime_hours: isOff ? 0 : otHours,
                  is_off: isOff,
                  notes,
                });
              } else {
                onSubmit({
                  line_code: lineCode,
                  plan_date: cell.plan_date,
                  shift_mode: shiftMode,
                  base_hours: isOff ? 0 : baseHours,
                  overtime_hours: isOff ? 0 : otHours,
                  is_off: isOff,
                  notes,
                });
              }
            }}
          >
            {busy ? '正在重算…' : batchMode ? `批量应用 ${selectedDates.length} 天并重算` : '应用班次并重算产能'}
          </button>
        </div>
      </div>
    </div>
  );
}

export function SkuRateModal({
  open,
  skuId,
  skuName,
  lineCode,
  lineName,
  currentRate,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  skuId: string;
  skuName: string;
  lineCode: string;
  lineName: string;
  currentRate: number;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: { sku_id: string; line_code: string; net_rate: number }) => void;
}) {
  const [rate, setRate] = useState(currentRate || 60);

  useEffect(() => {
    setRate(currentRate || 60);
  }, [currentRate, skuId, lineCode]);

  if (!open) return null;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 440 }} onClick={(e) => e.stopPropagation()} data-modal="sku-rate">
        <div className="modal-head">
          <div>
            <strong>调整 SKU 工艺节拍 / 效率</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              {skuId} {skuName} @ {lineName} ({lineCode})
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          <label className="sim-field">
            <span>独立生产节拍（箱 / 小时）</span>
            <input
              type="number"
              min={10}
              max={600}
              step={5}
              value={rate}
              data-sku-rate-input="1"
              onChange={(e) => setRate(Math.max(5, Number(e.target.value) || 0))}
            />
          </label>
          <div className="v3-shift-presets" style={{ marginTop: 10 }}>
            {[0.75, 0.9, 1.0, 1.25, 1.5].map((f) => {
              const targetR = Math.round(Math.max(10, (currentRate || 60) * f));
              return (
                <button key={f} type="button" className="btn btn-xs" onClick={() => setRate(targetR)}>
                  {Math.round(f * 100)}% ({targetR}箱/h)
                </button>
              );
            })}
          </div>
          <div className="v3-modal-hint" style={{ marginTop: 10 }}>
            当前节拍 <strong>{fmtNum(currentRate, 1)}</strong> 箱/h → 调整后 <strong>{fmtNum(rate, 1)}</strong> 箱/h。
            调大节拍后该 SKU 工单耗时缩短、甘特条实时变窄；调小节拍则工单条实时变宽。
          </div>
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || rate <= 0}
            data-sku-rate-save="1"
            onClick={() => onSubmit({ sku_id: skuId, line_code: lineCode, net_rate: rate })}
          >
            {busy ? '重算中…' : '保存节拍并重算甘特图'}
          </button>
        </div>
      </div>
    </div>
  );
}

export function AddBackupLineModal({
  open,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    line_name: string;
    factory_code: string;
    category: string;
    hours_per_day: number;
    workdays_per_wk: number;
    net_rate: number;
    changeover_min: number;
  }) => void;
}) {
  const { meta } = useAppContext();
  const [lineName, setLineName] = useState('L7 备用高速包装线');
  const [factoryCode, setFactoryCode] = useState('DG');
  const [category, setCategory] = useState('通用');
  const [hoursPerDay, setHoursPerDay] = useState(8);
  const [workdaysPerWk, setWorkdaysPerWk] = useState(6);
  const [netRate, setNetRate] = useState(95);

  if (!open) return null;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 460 }} onClick={(e) => e.stopPropagation()} data-modal="add-line">
        <div className="modal-head">
          <div>
            <strong>新增 / 启用备用产线</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              启用后立即出现在甘特图 Y 轴，并自动开放全品类 SKU 跨线拖拽与拆单分流
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          <div className="sim-form-grid">
            <label className="sim-field">
              <span>备用产线名称</span>
              <input
                type="text"
                value={lineName}
                data-backup-line-name="1"
                onChange={(e) => setLineName(e.target.value)}
              />
            </label>
            <label className="sim-field">
              <span>所属工厂</span>
              <select aria-label="所属工厂" value={factoryCode} onChange={(e) => setFactoryCode(e.target.value)}>
                {(meta?.factories && meta.factories.length > 0
                  ? meta.factories
                  : []
                ).map((f) => (
                  <option key={f.factory_code} value={f.factory_code}>
                    {f.factory_name} ({f.factory_code})
                  </option>
                ))}
              </select>
            </label>
            <label className="sim-field">
              <span>适用工艺品类</span>
              <select value={category} onChange={(e) => setCategory(e.target.value)}>
                <option value="通用">全品类通用备线</option>
                <option value="糖果">糖果专用备线</option>
                <option value="通用">通用备线</option>
                <option value="专项">专项工艺备线</option>
                <option value="果冻">果冻专用备线</option>
              </select>
            </label>
            <label className="sim-field">
              <span>标准工艺节拍（箱/h）</span>
              <input type="number" min={20} max={300} step={5} value={netRate} onChange={(e) => setNetRate(Number(e.target.value) || 80)} />
            </label>
            <label className="sim-field">
              <span>日工作时长（h）</span>
              <input type="number" min={4} max={24} value={hoursPerDay} onChange={(e) => setHoursPerDay(Number(e.target.value) || 8)} />
            </label>
            <label className="sim-field">
              <span>周开班天数</span>
              <input type="number" min={1} max={7} value={workdaysPerWk} onChange={(e) => setWorkdaysPerWk(Number(e.target.value) || 6)} />
            </label>
          </div>
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || !lineName.trim()}
            data-backup-line-save="1"
            onClick={() =>
              onSubmit({
                line_name: lineName.trim(),
                factory_code: factoryCode,
                category,
                hours_per_day: hoursPerDay,
                workdays_per_wk: workdaysPerWk,
                net_rate: netRate,
                changeover_min: 15,
              })
            }
          >
            {busy ? '启用中…' : '立即启用并加入排程'}
          </button>
        </div>
      </div>
    </div>
  );
}

export function CreateDowntimeModal({
  open,
  lines,
  dayLabels,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  lines: LineLoad[];
  dayLabels: DayLabel[];
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    line_code: string;
    down_type: string;
    event_category: 'PM' | 'BD' | 'PdM';
    source: string;
    start_date: string;
    impact_h: number;
    reason: string;
  }) => void;
}) {
  const asOfDate = useAsOfDate();
  const todayDate = dayLabels[0]?.date || asOfDate;
  const defaultFutureDate = dayLabels[4]?.date || todayDate;
  const [eventCat, setEventCat] = useState<'PM' | 'BD' | 'PdM'>('PM');
  const [lineCode, setLineCode] = useState(lines[0]?.line_code || 'L1');
  const [downType, setDownType] = useState('计划检修');
  const [startDate, setStartDate] = useState(defaultFutureDate);
  const [impactH, setImpactH] = useState(4);
  const [reason, setReason] = useState('季度例行预防性检修与关键件校准');

  useEffect(() => {
    if (!open) return;
    if (lines.length && !lines.some((l) => l.line_code === lineCode)) setLineCode(lines[0].line_code);
    if (eventCat === 'BD') {
      setStartDate(todayDate);
    } else if (dayLabels[4]?.date) {
      setStartDate(dayLabels[4].date);
    }
  }, [open, lines, dayLabels, lineCode, eventCat, todayDate]);

  if (!open) return null;

  const switchCategory = (cat: 'PM' | 'BD' | 'PdM') => {
    setEventCat(cat);
    if (cat === 'PM') {
      setDownType('计划检修');
      setStartDate(defaultFutureDate);
      setImpactH(4);
      setReason('季度例行预防性检修与关键件校准');
    } else if (cat === 'BD') {
      setDownType('突发故障');
      setStartDate(todayDate);
      setImpactH(3);
      setReason('MES/Andon 现场报修：主传动伺服异常突发停机抢修');
    } else {
      setDownType('设备预测预警');
      setStartDate(dayLabels[5]?.date || defaultFutureDate);
      setImpactH(3);
      setReason('IoT 振动/温升监测预警：建议提前安排检修或降速扛单');
    }
  };

  const effSource =
    eventCat === 'BD'
      ? 'MES/Andon 实时报修'
      : eventCat === 'PdM'
        ? 'IoT 传感器预测预警'
        : 'CMMS/设备维保计划';

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 500 }} onClick={(e) => e.stopPropagation()} data-modal="create-downtime">
        <div className="modal-head">
          <div>
            <strong>设备计划检修 / 现场突发报修 / 预测预警</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              严格区分三类真实工厂设备事件：计划检修可移期取消，突发故障仅限今日报修并支持提前修好/延长/降速
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          <div className="seg-group" style={{ marginBottom: 12, width: '100%' }}>
            <button
              type="button"
              className={`seg-btn ${eventCat === 'PM' ? 'active' : ''}`}
              data-dt-cat-tab="PM"
              onClick={() => switchCategory('PM')}
            >
              📅 计划检修 (PM)
            </button>
            <button
              type="button"
              className={`seg-btn ${eventCat === 'BD' ? 'active' : ''}`}
              data-dt-cat-tab="BD"
              onClick={() => switchCategory('BD')}
            >
              🚨 今日突发报修 (BD)
            </button>
            <button
              type="button"
              className={`seg-btn ${eventCat === 'PdM' ? 'active' : ''}`}
              data-dt-cat-tab="PdM"
              onClick={() => switchCategory('PdM')}
            >
              📡 设备预测预警 (PdM)
            </button>
          </div>

          <div
            className="v3-modal-hint"
            style={{
              marginBottom: 10,
              background: eventCat === 'BD' ? '#fef2f2' : eventCat === 'PdM' ? '#fffbeb' : '#eff6ff',
              borderColor: eventCat === 'BD' ? '#fecaca' : eventCat === 'PdM' ? '#fde68a' : '#bfdbfe',
            }}
          >
            {eventCat === 'PM' && '📅 计划检修（CMMS）：提前预约的保养/大修窗口，可随时推迟、缩短或取消给急单让路。'}
            {eventCat === 'BD' && `🚨 现场突发故障（MES/Andon）：无人能预知未来故障，故严格限定登记今日（${todayDate} / D1）。登记后支持「提前修好恢复」「延长 ETTR」「带病降速运行」。`}
            {eventCat === 'PdM' && '📡 设备预测隐患预警（IoT）：传感器提前捕捉的隐患信号，暂不硬阻断排产，可一键转为计划检修或降速扛急单。'}
          </div>

          <div className="sim-form-grid">
            <label className="sim-field">
              <span>受影响产线</span>
              <select value={lineCode} onChange={(e) => setLineCode(e.target.value)} data-dt-line-select="1">
                {lines.map((l) => (
                  <option key={l.line_code} value={l.line_code}>{l.line_name} ({l.line_code})</option>
                ))}
              </select>
            </label>
            <label className="sim-field">
              <span>事件子类</span>
              <select value={downType} onChange={(e) => setDownType(e.target.value)}>
                {eventCat === 'PM' && (
                  <>
                    <option value="计划检修">计划设备检修</option>
                    <option value="模具保养">模具深度保养</option>
                    <option value="CIP大保养">周期性 CIP 大保养</option>
                  </>
                )}
                {eventCat === 'BD' && (
                  <>
                    <option value="突发故障">现场突发故障抢修</option>
                    <option value="紧急停机">质量/安全紧急停线</option>
                  </>
                )}
                {eventCat === 'PdM' && (
                  <>
                    <option value="设备预测预警">IoT 振动/温升预警</option>
                    <option value="关键备件寿命预警">关键易损件寿命预警</option>
                  </>
                )}
              </select>
            </label>
            <label className="sim-field">
              <span>{eventCat === 'BD' ? '发生日期（锁定今日 D1）' : '计划/预警日期'}</span>
              {eventCat === 'BD' ? (
                <input type="text" value={`D1 · ${todayDate}（今日现场）`} readOnly disabled data-dt-bd-date-locked="1" />
              ) : (
                <select value={startDate} onChange={(e) => setStartDate(e.target.value)}>
                  {dayLabels.map((d, idx) => (
                    <option key={d.date} value={d.date}>D{idx + 1} · {d.date} ({d.label})</option>
                  ))}
                </select>
              )}
            </label>
            <label className="sim-field">
              <span>{eventCat === 'BD' ? '预计修复时长 ETTR（h）' : eventCat === 'PdM' ? '若检修预计耗时（h）' : '计划检修时长（h）'}</span>
              <input type="number" min={0.5} max={16} step={0.5} value={impactH} onChange={(e) => setImpactH(Number(e.target.value) || 2)} />
            </label>
          </div>
          <label className="sim-field" style={{ marginTop: 10 }}>
            <span>现场说明 / 来源备注（{effSource}）</span>
            <input type="text" value={reason} onChange={(e) => setReason(e.target.value)} />
          </label>
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            data-dt-create-save="1"
            onClick={() =>
              onSubmit({
                line_code: lineCode,
                down_type: downType,
                event_category: eventCat,
                source: effSource,
                start_date: eventCat === 'BD' ? todayDate : startDate,
                impact_h: impactH,
                reason,
              })
            }
          >
            {busy
              ? '重排中…'
              : eventCat === 'BD'
                ? '登记今日突发故障并重排'
                : eventCat === 'PdM'
                  ? '挂起设备预测预警（不阻塞）'
                  : '登记计划检修并重排'}
          </button>
        </div>
      </div>
    </div>
  );
}

export function CreateWoModal({
  open,
  skus,
  lines,
  dayLabels,
  freezeDays,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  skus: AvailableSkuItem[];
  lines: LineLoad[];
  dayLabels: DayLabel[];
  freezeDays: number;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    sku_id: string;
    line_code: string;
    qty: number;
    due_date: string;
    priority: string;
    is_urgent_insert: boolean;
    pinned_start_date: string;
  }) => void;
}) {
  const [skuId, setSkuId] = useState(skus[0]?.sku_id || '');
  const [lineCode, setLineCode] = useState(skus[0]?.main_line || lines[0]?.line_code || 'L1');
  const [qty, setQty] = useState(600);
  const [dueDate, setDueDate] = useState(dayLabels[5]?.date || dayLabels[0]?.date || '');
  const [priority, setPriority] = useState('急');
  const [isUrgent, setIsUrgent] = useState(true);
  const [pinnedStart, setPinnedStart] = useState('');

  useEffect(() => {
    if (!open) return;
    const first = skus[0];
    if (first && !skus.some((s) => s.sku_id === skuId)) {
      setSkuId(first.sku_id);
      setLineCode(first.main_line || lines[0]?.line_code || 'L1');
    }
    if (dayLabels[5]?.date) setDueDate(dayLabels[5].date);
  }, [open, skus, lines, dayLabels, skuId]);

  if (!open) return null;

  const flexDays = dayLabels.slice(freezeDays);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 480 }} onClick={(e) => e.stopPropagation()} data-modal="create-wo">
        <div className="modal-head">
          <div>
            <strong>新增工单 / 急单插队</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              开启「急单插队」后优先抢占产线槽位，并实时提示被挤占延后的工单与影响
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          <div className="sim-form-grid">
            <label className="sim-field">
              <span>目标商品 SKU</span>
              <select
                value={skuId}
                data-wo-sku-select="1"
                onChange={(e) => {
                  const sid = e.target.value;
                  setSkuId(sid);
                  const found = skus.find((s) => s.sku_id === sid);
                  if (found?.main_line) setLineCode(found.main_line);
                }}
              >
                {skus.map((s) => (
                  <option key={s.sku_id} value={s.sku_id}>{s.sku_id} {s.sku_name} ({s.main_line})</option>
                ))}
              </select>
            </label>
            <label className="sim-field">
              <span>排产产线（支持备用线）</span>
              <select value={lineCode} onChange={(e) => setLineCode(e.target.value)}>
                {lines.map((l) => (
                  <option key={l.line_code} value={l.line_code}>{l.line_name} ({l.line_code})</option>
                ))}
              </select>
            </label>
            <label className="sim-field">
              <span>工单产量（箱）</span>
              <input
                type="number"
                min={50}
                max={20000}
                step={50}
                value={qty}
                data-wo-qty-input="1"
                onChange={(e) => setQty(Math.max(50, Number(e.target.value) || 50))}
              />
            </label>
            <label className="sim-field">
              <span>承诺交期</span>
              <select value={dueDate} onChange={(e) => setDueDate(e.target.value)}>
                {dayLabels.slice(1).map((d, idx) => (
                  <option key={d.date} value={d.date}>D{idx + 2} · {d.date}</option>
                ))}
              </select>
            </label>
            <label className="sim-field">
              <span>工单优先级</span>
              <select value={priority} onChange={(e) => setPriority(e.target.value)}>
                <option value="急">急（最高优先）</option>
                <option value="高">高</option>
                <option value="中">中</option>
              </select>
            </label>
            <label className="sim-field">
              <span>指定最早开工日（可选）</span>
              <select value={pinnedStart} onChange={(e) => setPinnedStart(e.target.value)}>
                <option value="">自动最优寻槽</option>
                {flexDays.map((d, idx) => (
                  <option key={d.date} value={d.date}>D{freezeDays + idx + 1} · {d.date}</option>
                ))}
              </select>
            </label>
          </div>
          <label className="sim-check-label" style={{ marginTop: 12, fontSize: 12.5, fontWeight: 600, color: '#9a3412' }}>
            <input type="checkbox" checked={isUrgent} onChange={(e) => setIsUrgent(e.target.checked)} />
            <span>以「急单插队」模式入排（优先插队齐套，并检测报告被挤占的工单）</span>
          </label>
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || qty <= 0}
            data-wo-create-save="1"
            onClick={() =>
              onSubmit({
                sku_id: skuId,
                line_code: lineCode,
                qty,
                due_date: dueDate,
                priority: isUrgent ? '急' : priority,
                is_urgent_insert: isUrgent,
                pinned_start_date: pinnedStart,
              })
            }
          >
            {busy ? '正在建单重排…' : isUrgent ? '确认急单插队并重排' : '确认新增工单'}
          </button>
        </div>
      </div>
    </div>
  );
}

export function MergeWoModal({
  open,
  jobs,
  freezeDays,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  jobs: ApsJob[];
  freezeDays: number;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: { mo_ids: string[]; target_due_date: string }) => void;
}) {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [targetDue, setTargetDue] = useState('');

  const skuGroups = useMemo(() => {
    const map = new Map<string, ApsJob[]>();
    jobs.forEach((j) => {
      const frozen = j.is_frozen || j.locked || (j.start_day !== null && j.start_day < freezeDays);
      if (frozen) return;
      map.set(j.sku_id, [...(map.get(j.sku_id) || []), j]);
    });
    return Array.from(map.entries())
      .filter(([, arr]) => arr.length >= 2)
      .sort((a, b) => b[1].length - a[1].length);
  }, [jobs, freezeDays]);

  useEffect(() => {
    if (!open) return;
    if (skuGroups.length > 0) {
      const firstTwo = skuGroups[0][1].slice(0, 2);
      setSelectedIds(firstTwo.map((x) => x.mo_id));
      setTargetDue(firstTwo[0]?.due_date || '');
    } else {
      setSelectedIds([]);
      setTargetDue('');
    }
  }, [open, skuGroups]);

  if (!open) return null;

  const selectedJobs = jobs.filter((j) => selectedIds.includes(j.mo_id));
  const selectedSku = selectedJobs[0]?.sku_id || '';
  const mergedQty = selectedJobs.reduce((a, b) => a + b.plan_qty, 0);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 540 }} onClick={(e) => e.stopPropagation()} data-modal="merge-wo">
        <div className="modal-head">
          <div>
            <strong>同 SKU 工单合单（减少换线与 CIP 清洗损耗）</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              勾选 2 笔及以上相同 SKU 的弹性区工单合并生产，避免过敏原重复清洗
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          {skuGroups.length === 0 ? (
            <div className="empty-state">
              当前弹性区暂无同一 SKU 的多笔待合工单（可先拆单或新增同 SKU 工单后合单）。
            </div>
          ) : (
            <div className="v3-merge-groups">
              {skuGroups.map(([sid, list]) => (
                <div key={sid} className="v3-merge-group">
                  <div className="v3-merge-group-head">
                    <strong>{sid} {list[0].sku_name}</strong>
                    <span>{list.length} 笔弹性工单可合单</span>
                  </div>
                  <div className="v3-merge-items">
                    {list.map((j) => {
                      const checked = selectedIds.includes(j.mo_id);
                      const disabled = Boolean(selectedSku && selectedSku !== j.sku_id && !checked);
                      return (
                        <label key={j.mo_id} className={`v3-merge-item ${checked ? 'is-on' : ''}`}>
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={disabled}
                            onChange={(e) => {
                              if (e.target.checked) {
                                const next = [...selectedIds, j.mo_id];
                                setSelectedIds(next);
                                if (!targetDue || j.due_date < targetDue) setTargetDue(j.due_date);
                              } else {
                                setSelectedIds(selectedIds.filter((id) => id !== j.mo_id));
                              }
                            }}
                          />
                          <span className="tnum">
                            <strong>{j.mo_id}</strong> · {j.line_name} · {fmtNum(j.plan_qty, 0)} 箱 · 交期 {j.due_date}
                          </span>
                        </label>
                      );
                    })}
                  </div>
                </div>
              ))}
              {selectedIds.length >= 2 && (
                <div className="v3-modal-hint tnum">
                  已选 <strong>{selectedIds.length}</strong> 笔同 SKU 工单，合并后总批量 <strong>{fmtNum(mergedQty, 0)} 箱</strong>，交期取 <strong>{targetDue}</strong>。
                </div>
              )}
            </div>
          )}
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || selectedIds.length < 2}
            data-wo-merge-save="1"
            onClick={() => onSubmit({ mo_ids: selectedIds, target_due_date: targetDue })}
          >
            {busy ? '合单重排中…' : `确认合并 (${selectedIds.length} 单)`}
          </button>
        </div>
      </div>
    </div>
  );
}

export function ShortageAllocationModal({
  open,
  board,
  loading,
  busy,
  onClose,
  onSave,
}: {
  open: boolean;
  board: ShortageAllocationBoard | null;
  loading: boolean;
  busy: boolean;
  onClose: () => void;
  onSave: (payload: {
    sku_id: string;
    allocations: { channel_name: string; priority_rank: number; share_pct: number }[];
  }) => void;
}) {
  const [activeSku, setActiveSku] = useState('');
  const [draftChannels, setDraftChannels] = useState<{ channel_name: string; priority_rank: number; share_pct: number }[]>([]);

  const activeItem = useMemo(() => {
    if (!board?.items.length) return null;
    return board.items.find((x) => x.sku_id === activeSku) || board.items[0];
  }, [board, activeSku]);

  useEffect(() => {
    if (!activeItem) return;
    setActiveSku(activeItem.sku_id);
    setDraftChannels(
      activeItem.channels.map((c) => ({
        channel_name: c.channel_name,
        priority_rank: c.priority_rank,
        share_pct: c.share_pct,
      })),
    );
  }, [activeItem]);

  if (!open) return null;

  const previewRows = (() => {
    if (!activeItem) return [];
    const sorted = [...draftChannels].sort((a, b) => a.priority_rank - b.priority_rank);
    const totalPct = sorted.reduce((acc, c) => acc + Math.max(0, c.share_pct), 0) || 100;
    let remSupply = activeItem.supply_qty;
    return sorted.map((c) => {
      const chDem = Math.round(activeItem.demand_qty * (Math.max(0, c.share_pct) / totalPct));
      const alloc = Math.min(chDem, remSupply);
      remSupply = Math.max(0, remSupply - alloc);
      const short = Math.max(0, chDem - alloc);
      const fill = chDem > 0 ? Number(((alloc / chDem) * 100).toFixed(1)) : 100;
      return {
        ...c,
        demand_qty: chDem,
        allocated_qty: alloc,
        shortage_qty: short,
        fill_rate_pct: fill,
        status: short <= 0 ? '足额保障' : alloc > 0 ? '部分欠货' : '全额欠货',
      };
    });
  })();

  function movePriority(idx: number, dir: -1 | 1) {
    const sorted = [...draftChannels].sort((a, b) => a.priority_rank - b.priority_rank);
    const target = idx + dir;
    if (target < 0 || target >= sorted.length) return;
    const tmp = sorted[idx];
    sorted[idx] = sorted[target];
    sorted[target] = tmp;
    setDraftChannels(sorted.map((c, i) => ({ ...c, priority_rank: i + 1 })));
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 760, width: '92vw' }} onClick={(e) => e.stopPropagation()} data-modal="shortage-alloc">
        <div className="modal-head">
          <div>
            <strong>产能不足缺货 · 区域/渠道优先分货（保谁、欠谁）</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              按优先级顺序逐级分配有限产能：高优先渠道足额保供，缺口显性归集至低优先渠道
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          {loading || !board ? (
            <div className="empty-state">正在核对各 SKU 产销缺口与渠道分货…</div>
          ) : (
            <>
              <div className="v3-dispatch-bar">
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{ fontSize: 12, color: '#475569' }}>选择缺口 SKU：</span>
                  <select className="v3-select" value={activeItem?.sku_id || ''} onChange={(e) => setActiveSku(e.target.value)}>
                    {board.items.map((it) => (
                      <option key={it.sku_id} value={it.sku_id}>
                        {it.sku_id} {it.sku_name}（需求 {fmtNum(it.demand_qty, 0)} / 排产 {fmtNum(it.supply_qty, 0)} / 缺口 {fmtNum(it.shortage_qty, 0)} 箱）
                      </option>
                    ))}
                  </select>
                </div>
                <span className="pill pill-warn tnum">
                  缺货 SKU {board.shortage_sku_count} 个 · 总缺口 {fmtNum(board.total_shortage_qty, 0)} 箱
                </span>
              </div>

              {activeItem && (
                <>
                  <div className="v3-promo-kpis" style={{ marginBottom: 10 }}>
                    <div><span>2 周共识需求</span><strong className="tnum">{fmtNum(activeItem.demand_qty, 0)} 箱</strong></div>
                    <div><span>APS 可供排产</span><strong className="tnum">{fmtNum(activeItem.supply_qty, 0)} 箱</strong></div>
                    <div><span>当前供给缺口</span><strong className={`tnum ${activeItem.shortage_qty > 0 ? 'is-gap-neg' : 'is-gap-ok'}`}>{fmtNum(activeItem.shortage_qty, 0)} 箱</strong></div>
                    <div><span>综合满足率</span><strong className="tnum">{activeItem.fill_rate_pct}%</strong></div>
                  </div>
                  <div className="tbl-wrap">
                    <table className="tbl v3-compact-tbl">
                      <thead>
                        <tr>
                          <th>优先级</th>
                          <th>区域 / 渠道</th>
                          <th className="num">需求占比(%)</th>
                          <th className="num">渠道需求(箱)</th>
                          <th className="num">保供分货(箱)</th>
                          <th className="num">欠货缺口(箱)</th>
                          <th>保供状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        {previewRows.map((row, idx) => (
                          <tr key={row.channel_name}>
                            <td>
                              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                                <strong className="tnum">P{row.priority_rank}</strong>
                                <button type="button" className="btn btn-xs" disabled={idx === 0} onClick={() => movePriority(idx, -1)}>↑</button>
                                <button type="button" className="btn btn-xs" disabled={idx === previewRows.length - 1} onClick={() => movePriority(idx, 1)}>↓</button>
                              </div>
                            </td>
                            <td><strong>{row.channel_name}</strong></td>
                            <td className="num">
                              <input
                                type="number"
                                className="v3-cell-input tnum"
                                style={{ width: 64 }}
                                min={0}
                                max={100}
                                step={5}
                                value={row.share_pct}
                                onChange={(e) => {
                                  const v = Math.max(0, Math.min(100, Number(e.target.value) || 0));
                                  setDraftChannels((prev) =>
                                    prev.map((c) => (c.channel_name === row.channel_name ? { ...c, share_pct: v } : c)),
                                  );
                                }}
                              />
                            </td>
                            <td className="num tnum">{fmtNum(row.demand_qty, 0)}</td>
                            <td className="num tnum is-gap-ok"><strong>{fmtNum(row.allocated_qty, 0)}</strong></td>
                            <td className={`num tnum ${row.shortage_qty > 0 ? 'is-gap-neg' : 'is-gap-ok'}`}>
                              {row.shortage_qty > 0 ? `-${fmtNum(row.shortage_qty, 0)}` : '0'}
                            </td>
                            <td>
                              <span className={`pill ${row.shortage_qty <= 0 ? 'pill-ok' : row.allocated_qty > 0 ? 'pill-warn' : 'pill-risk'}`}>
                                {row.status} ({row.fill_rate_pct}%)
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </>
          )}
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>关闭</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || !activeItem}
            data-shortage-alloc-save="1"
            onClick={() => {
              if (!activeItem) return;
              onSave({ sku_id: activeItem.sku_id, allocations: draftChannels });
            }}
          >
            {busy ? '保存中…' : '保存优先分货方案'}
          </button>
        </div>
      </div>
    </div>
  );
}

// ============================================================================
// V5.0 人机共驾弹窗 1：同线并排添加多 SKU & 多工序重叠（可顺带借用安全库存平衡）
// ============================================================================
export function ParallelAddSkuModal({
  open,
  lineCode,
  lineName,
  skus,
  dayLabels,
  freezeDays,
  dailyCapCases,
  dayUsedCasesByDate,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  lineCode: string;
  lineName: string;
  skus: AvailableSkuItem[];
  dayLabels: DayLabel[];
  freezeDays: number;
  dailyCapCases: number;
  dayUsedCasesByDate: Record<string, number>;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    line_code: string;
    sku_id: string;
    plan_date: string;
    qty: number;
    station_slot: number;
    overlap_ratio: number;
    ss_borrow_qty: number;
    replenish_date: string;
    due_date: string;
    note: string;
  }) => void;
}) {
  const flexDays = useMemo(() => dayLabels.slice(freezeDays), [dayLabels, freezeDays]);
  const [skuId, setSkuId] = useState(skus[0]?.sku_id || '');
  const [planDate, setPlanDate] = useState(flexDays[0]?.date || '');
  const [qty, setQty] = useState(600);
  const [stationSlot, setStationSlot] = useState(2);
  const [overlapPct, setOverlapPct] = useState(40);
  const [ssBorrow, setSsBorrow] = useState(0);
  const [replDate, setReplDate] = useState(flexDays[Math.min(4, Math.max(0, flexDays.length - 1))]?.date || '');
  const [note, setNote] = useState('');

  useEffect(() => {
    if (!open) return;
    const sameLineSku = skus.find((s) => s.main_line === lineCode) || skus[0];
    if (sameLineSku) setSkuId(sameLineSku.sku_id);
    if (flexDays[0]) setPlanDate(flexDays[0].date);
    if (flexDays[Math.min(4, Math.max(0, flexDays.length - 1))]) {
      setReplDate(flexDays[Math.min(4, Math.max(0, flexDays.length - 1))].date);
    }
    setQty(500);
    setStationSlot(2);
    setOverlapPct(40);
    setSsBorrow(0);
    setNote('');
  }, [open, lineCode, skus, flexDays]);

  if (!open) return null;

  const existingUsed = dayUsedCasesByDate[planDate] ?? 0;
  const prodQty = Math.max(0, qty - ssBorrow);
  const totalAfter = existingUsed + prodQty;
  const overflowCases = Math.max(0, Math.round(totalAfter - dailyCapCases));

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 560 }} onClick={(e) => e.stopPropagation()} data-modal="parallel-add-sku">
        <div className="modal-head">
          <div>
            <strong>同线并排添加多 SKU &amp; 多工序并发 · {lineName} ({lineCode})</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              支持在同产线同一天并排跑多个 SKU 与多工序流水重叠；超出产线日上限时，人工可直接决定借用多少安全库存并定回补日
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          <div className="sim-form-grid">
            <label className="sim-field">
              <span>并排添加的 SKU</span>
              <select className="v3-select" data-parallel-sku-select="1" value={skuId} onChange={(e) => setSkuId(e.target.value)}>
                {skus.map((s) => (
                  <option key={s.sku_id} value={s.sku_id}>{s.sku_id} · {s.sku_name}（主线 {s.main_line}）</option>
                ))}
              </select>
            </label>
            <label className="sim-field">
              <span>并排生产日期（弹性区）</span>
              <select className="v3-select" data-parallel-date-select="1" value={planDate} onChange={(e) => setPlanDate(e.target.value)}>
                {flexDays.map((d, idx) => (
                  <option key={d.date} value={d.date}>D{freezeDays + idx + 1} · {d.date}</option>
                ))}
              </select>
            </label>
            <label className="sim-field">
              <span>客户需求总量（箱）</span>
              <input
                type="number"
                min={50}
                step={50}
                data-parallel-qty-input="1"
                value={qty}
                onChange={(e) => setQty(Math.max(50, Number(e.target.value) || 50))}
              />
            </label>
            <label className="sim-field">
              <span>并发工位 / 分支通道</span>
              <select className="v3-select" value={stationSlot} onChange={(e) => setStationSlot(Number(e.target.value))}>
                <option value={2}>工位 2（与工位 1 同日并排）</option>
                <option value={3}>工位 3（三通道并排）</option>
                <option value={1}>工位 1（主线顺排）</option>
              </select>
            </label>
          </div>

          <div style={{ marginTop: 10 }}>
            <label className="sim-field">
              <span>前道 → 后道流水重叠转批比例：<strong>{overlapPct}%</strong>（前道完成 {100 - overlapPct}% 即同步启动后道包装）</span>
              <input
                type="range"
                min={0}
                max={80}
                step={5}
                value={overlapPct}
                onChange={(e) => setOverlapPct(Number(e.target.value))}
              />
            </label>
          </div>

          <div
            style={{
              marginTop: 10,
              padding: '10px 12px',
              borderRadius: 8,
              background: overflowCases > 0 ? '#fff7ed' : '#ecfdf5',
              border: `1px solid ${overflowCases > 0 ? '#fdba74' : '#6ee7b7'}`,
              fontSize: 12.5,
            }}
            className="tnum"
          >
            <div>
              {lineCode} 当日上限约 <strong>{fmtNum(dailyCapCases, 0)} 箱</strong> · 已排 {fmtNum(existingUsed, 0)} 箱 + 本次实产 <strong>{fmtNum(prodQty, 0)} 箱</strong> = <strong>{fmtNum(totalAfter, 0)} 箱</strong>
              {overflowCases > 0 ? (
                <span style={{ color: '#c2410c', marginLeft: 6 }}>
                  （超上限 {fmtNum(overflowCases, 0)} 箱 → 建议下方借用安全库存平衡）
                </span>
              ) : (
                <span style={{ color: '#047857', marginLeft: 6 }}>（✓ 产能受控，零加班）</span>
              )}
            </div>
            {overflowCases > 0 && (
              <button
                type="button"
                className="btn btn-xs btn-soft"
                style={{ marginTop: 6 }}
                data-parallel-auto-borrow="1"
                onClick={() => setSsBorrow(Math.min(qty - 50, overflowCases))}
              >
                一键按缺口借用安全库存 {Math.min(qty - 50, overflowCases)} 箱（保 100% 交付 + 零加班）
              </button>
            )}
          </div>

          <div className="sim-form-grid" style={{ marginTop: 10 }}>
            <label className="sim-field">
              <span>人工决定：本次借用安全库存（箱，0 = 不动库存）</span>
              <input
                type="number"
                min={0}
                max={Math.max(0, qty - 50)}
                step={50}
                data-parallel-ss-borrow="1"
                value={ssBorrow}
                onChange={(e) => setSsBorrow(Math.max(0, Math.min(qty - 50, Number(e.target.value) || 0)))}
              />
            </label>
            <label className="sim-field">
              <span>自动生成安全库存回补单日期</span>
              <select className="v3-select" disabled={ssBorrow <= 0} value={replDate} onChange={(e) => setReplDate(e.target.value)}>
                {flexDays.map((d) => (
                  <option key={d.date} value={d.date}>{d.date}</option>
                ))}
              </select>
            </label>
          </div>

          <label className="sim-field" style={{ marginTop: 8 }}>
            <span>人工经验备注（写入工单与审计）</span>
            <input
              type="text"
              placeholder="如：两款糖共用熬糖锅、2号机并排包装，差额先借安全库存下周补回"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            data-parallel-submit="1"
            onClick={() =>
              onSubmit({
                line_code: lineCode,
                sku_id: skuId,
                plan_date: planDate,
                qty,
                station_slot: stationSlot,
                overlap_ratio: overlapPct / 100,
                ss_borrow_qty: ssBorrow,
                replenish_date: replDate,
                due_date: planDate,
                note,
              })
            }
          >
            {busy ? '排程重算中…' : ssBorrow > 0 ? `确认并排生产 ${prodQty}箱 + 借安全库存 ${ssBorrow}箱` : `确认同线并排添加 ${qty}箱`}
          </button>
        </div>
      </div>
    </div>
  );
}

// ============================================================================
// V5.0 人机共驾弹窗 2：安全库存蓄水池平衡（系统出初稿 + 人工逐 SKU 改写 + 自动淡日回补）
// ============================================================================
export interface SafetyStockBalanceCandidate {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  line_load_pct: number;
  start_date: string;
  due_date: string;
  on_time: boolean;
  plan_qty: number;
  net_rate: number;
  on_hand_qty: number;
  daily_demand: number;
  safety_stock_qty: number;
  redline_qty: number;
  max_borrowable_qty: number;
  suggested_borrow_qty: number;
  current_ss_borrow_qty: number;
  suggested_replenish_date: string;
  is_tight: boolean;
}

export interface SafetyStockBorrowRecord {
  borrow_id: string;
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  plan_date: string;
  demand_qty: number;
  scheduled_prod_qty: number;
  borrowed_ss_qty: number;
  remaining_ss_qty: number;
  remaining_dos_days: number;
  replenish_date: string;
  replenish_mo_id: string;
  actor: string;
  reason: string;
  status: string;
  created_at: string;
}

export interface SafetyStockBalanceBoard {
  safety_stock_days: number;
  available_replenish_dates: string[];
  candidates: SafetyStockBalanceCandidate[];
  active_borrows: SafetyStockBorrowRecord[];
}

export function SafetyStockBalanceModal({
  open,
  board,
  loading,
  busy,
  onClose,
  onApply,
}: {
  open: boolean;
  board: SafetyStockBalanceBoard | null;
  loading: boolean;
  busy: boolean;
  onClose: () => void;
  onApply: (adjustments: { mo_id: string; borrow_qty: number; replenish_date: string; reason: string }[]) => void;
}) {
  const [draftBorrow, setDraftBorrow] = useState<Record<string, number>>({});
  const [draftRepl, setDraftRepl] = useState<Record<string, string>>({});
  const [draftReason, setDraftReason] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!open || !board) return;
    const bMap: Record<string, number> = {};
    const rMap: Record<string, string> = {};
    const nMap: Record<string, string> = {};
    board.candidates.forEach((c) => {
      bMap[c.mo_id] = c.suggested_borrow_qty;
      rMap[c.mo_id] = c.suggested_replenish_date;
      nMap[c.mo_id] = '';
    });
    setDraftBorrow(bMap);
    setDraftRepl(rMap);
    setDraftReason(nMap);
  }, [open, board]);

  if (!open) return null;

  const cands = board?.candidates ?? [];
  const activeCount = cands.filter((c) => (draftBorrow[c.mo_id] ?? 0) > 0).length;
  const totalBorrow = cands.reduce((acc, c) => acc + (draftBorrow[c.mo_id] ?? 0), 0);
  const estHoursFreed = cands.reduce(
    (acc, c) => acc + ((draftBorrow[c.mo_id] ?? 0) / Math.max(1, c.net_rate || 60)),
    0,
  );

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ maxWidth: 940 }} onClick={(e) => e.stopPropagation()} data-modal="ss-balance">
        <div className="modal-head">
          <div>
            <strong>安全库存蓄水池平衡（削峰填谷 · 人工拍板借用 + 自动淡日回补）</strong>
            <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
              库存本来就是拿来平衡产能峰谷的：系统先给出高负荷工单借用初稿，您可根据真实业务经验逐单改成 0（保安全垫）或加借，确认后自动在淡日生成回补工单
            </small>
          </div>
          <button type="button" className="link-btn" onClick={onClose}>关闭</button>
        </div>
        <div className="modal-body">
          {loading || !board ? (
            <div className="empty-state">正在核算各工单三仓现货、安全库存红线与产线空闲回补窗…</div>
          ) : (
            <>
              <div className="v3-shortage-kpis" style={{ marginBottom: 10 }}>
                <div><span>拟借库工单数</span><strong className="tnum">{activeCount} 笔</strong></div>
                <div><span>拟借用安全库存合计</span><strong className="tnum is-gap-ok">{fmtNum(totalBorrow, 0)} 箱</strong></div>
                <div><span>预计释放当期产线工时</span><strong className="tnum">{fmtNum(estHoursFreed, 1)} h（零加班费）</strong></div>
                <div><span>自动生成淡日回补单</span><strong className="tnum">{activeCount} 笔</strong></div>
              </div>

              <div className="tbl-wrap" style={{ maxHeight: 330, overflowY: 'auto' }}>
                <table className="tbl v3-compact-tbl" data-ss-balance-table="1">
                  <thead>
                    <tr>
                      <th>工单 / SKU</th>
                      <th>产线负荷</th>
                      <th className="num">原排产(箱)</th>
                      <th className="num">在库 / 安全垫</th>
                      <th className="num">人工决定借用(箱)</th>
                      <th>淡日回补日期</th>
                      <th>人工经验备注</th>
                    </tr>
                  </thead>
                  <tbody>
                    {cands.slice(0, 12).map((c) => {
                      const val = draftBorrow[c.mo_id] ?? 0;
                      return (
                        <tr key={c.mo_id}>
                          <td>
                            <strong>{c.mo_id}</strong> {c.sku_name}
                            <br />
                            <small className="tnum">{c.sku_id} · 交期 {c.due_date.slice(5)} {!c.on_time ? '⚠延期风险' : ''}</small>
                          </td>
                          <td>
                            <span className={`pill ${c.line_load_pct >= 85 ? 'pill-risk' : 'pill-neutral'}`}>
                              {c.line_code} {c.line_load_pct}%
                            </span>
                          </td>
                          <td className="num tnum">
                            <strong>{fmtNum(c.plan_qty, 0)}</strong>
                            {val > 0 && <small style={{ display: 'block', color: '#047857' }}>实产 {fmtNum(c.plan_qty - val, 0)}</small>}
                          </td>
                          <td className="num tnum">
                            {fmtNum(c.on_hand_qty, 0)} / {fmtNum(c.safety_stock_qty, 0)}
                            <small style={{ display: 'block', color: '#64748b' }}>最多可借 {fmtNum(c.max_borrowable_qty, 0)}</small>
                          </td>
                          <td className="num">
                            <input
                              type="number"
                              className="v3-cell-input tnum"
                              style={{ width: 76 }}
                              min={0}
                              max={Math.max(0, Math.min(c.plan_qty - 50, c.max_borrowable_qty))}
                              step={50}
                              data-ss-borrow-input={c.mo_id}
                              value={val}
                              onChange={(e) => {
                                const v = Math.max(0, Math.min(c.plan_qty - 50, Number(e.target.value) || 0));
                                setDraftBorrow((prev) => ({ ...prev, [c.mo_id]: v }));
                              }}
                            />
                          </td>
                          <td>
                            <select
                              className="v3-select"
                              disabled={val <= 0}
                              value={draftRepl[c.mo_id] || c.suggested_replenish_date}
                              onChange={(e) => setDraftRepl((prev) => ({ ...prev, [c.mo_id]: e.target.value }))}
                            >
                              {board.available_replenish_dates.map((dt) => (
                                <option key={dt} value={dt}>{dt.slice(5)}</option>
                              ))}
                            </select>
                          </td>
                          <td>
                            <input
                              type="text"
                              className="text-input"
                              style={{ width: 165, padding: '3px 6px', fontSize: 11.5 }}
                              placeholder="如：大促品不动 / 先借后补"
                              value={draftReason[c.mo_id] || ''}
                              onChange={(e) => setDraftReason((prev) => ({ ...prev, [c.mo_id]: e.target.value }))}
                            />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {board.active_borrows.length > 0 && (
                <div style={{ marginTop: 12 }}>
                  <div className="sub-text" style={{ marginBottom: 4 }}>
                    <strong>已生效安全库存借用与淡日回补台账（{board.active_borrows.length} 笔）</strong>
                  </div>
                  <div className="tbl-wrap" style={{ maxHeight: 130, overflowY: 'auto' }}>
                    <table className="tbl v3-compact-tbl">
                      <thead>
                        <tr>
                          <th>原工单 / 商品</th>
                          <th className="num">借用箱数</th>
                          <th>关联回补工单</th>
                          <th>计划回补日</th>
                          <th>决策人 / 经验备注</th>
                        </tr>
                      </thead>
                      <tbody>
                        {board.active_borrows.slice(0, 6).map((b) => (
                          <tr key={b.borrow_id}>
                            <td><strong>{b.mo_id}</strong> {b.sku_name}</td>
                            <td className="num tnum is-gap-ok"><strong>{fmtNum(b.borrowed_ss_qty, 0)} 箱</strong></td>
                            <td className="tnum">{b.replenish_mo_id}</td>
                            <td className="tnum">{b.replenish_date}</td>
                            <td>{b.actor} · {b.reason}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || activeCount === 0}
            data-ss-balance-apply="1"
            onClick={() => {
              const list = cands
                .filter((c) => (draftBorrow[c.mo_id] ?? 0) > 0)
                .map((c) => ({
                  mo_id: c.mo_id,
                  borrow_qty: draftBorrow[c.mo_id] ?? 0,
                  replenish_date: draftRepl[c.mo_id] || c.suggested_replenish_date,
                  reason: draftReason[c.mo_id] || '人工拍板借用安全库存平衡产能，淡日自动回补',
                }));
              if (list.length > 0) onApply(list);
            }}
          >
            {busy ? '重排并生成回补单中…' : `确认借用 ${fmtNum(totalBorrow, 0)} 箱安全库存并自动建回补单`}
          </button>
        </div>
      </div>
    </div>
  );
}
