import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { fmtNum } from '../../api/client';
import { useAppContext, useAsOfDate, useUnitConfig } from '../../store/AppContext';
import {
  REST_WD_OPTIONS,
  SHIFT_PRESETS,
  type DailyCalendarCell,
  type DayLabel,
  type LineLoad,
} from './apsInterventionTypes';

export function DailyShiftModal({
  open,
  lineCode,
  lineName,
  cell,
  dayLabels = [],
  currentContinuousOps = false,
  currentRestWeekday = 6,
  currentParallelStations = 1,
  overtimeCostPerHour,
  nightShiftPremiumRatio,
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
  overtimeCostPerHour?: number | null;
  nightShiftPremiumRatio?: number | null;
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
  const [shiftMode, setShiftMode] = useState('day_only');
  const [baseHours, setBaseHours] = useState(12);
  const [otHours, setOtHours] = useState(0);
  const [notes, setNotes] = useState('');
  const [batchMode, setBatchMode] = useState(false);
  const [selectedDates, setSelectedDates] = useState<string[]>([]);
  const [restWd, setRestWd] = useState<number>(6);
  const [stations, setStations] = useState<number>(1);
  const initKeyRef = useRef<string>('');

  useEffect(() => {
    if (!open || !cell) {
      initKeyRef.current = '';
      return;
    }
    const key = `${open}:${lineCode}:${cell.plan_date}`;
    if (initKeyRef.current === key) return;
    initKeyRef.current = key;
    const totalH = (cell.base_hours || 0) + (cell.overtime_hours || 0);
    let resolved = 'day_only';
    if (cell.is_off || cell.shift_mode === 'shutdown') {
      resolved = 'shutdown';
    } else if (cell.shift_mode === 'two_shift' || cell.shift_mode === 'double_shift' || cell.shift_mode === 'triple_shift' || totalH >= 20) {
      resolved = 'two_shift';
    } else if (cell.shift_mode === 'day_plus_half_night' || (totalH > 12.5 && totalH < 20)) {
      resolved = 'day_plus_half_night';
    } else if (SHIFT_PRESETS.some((p) => p.value === cell.shift_mode)) {
      resolved = cell.shift_mode;
    } else {
      resolved = 'day_only';
    }
    setShiftMode(resolved);
    setBaseHours(cell.base_hours);
    setOtHours(cell.overtime_hours);
    setNotes('');
    setBatchMode(false);
    setSelectedDates([cell.plan_date]);
    setRestWd(currentContinuousOps ? -1 : currentRestWeekday);
    setStations(Math.max(1, currentParallelStations));
  }, [open, lineCode, cell, currentContinuousOps, currentRestWeekday, currentParallelStations]);

  if (!open || !cell) return null;

  const isOff = shiftMode === 'shutdown';
  const activeDates = batchMode && selectedDates.length > 0 ? selectedDates : [cell.plan_date];
  const hasPolicyRates = overtimeCostPerHour != null && nightShiftPremiumRatio != null;
  const estExtraCost = !hasPolicyRates
    ? null
    : isOff
      ? 0
      : Math.round((Math.max(0, baseHours - 12) * nightShiftPremiumRatio + otHours) * overtimeCostPerHour) * activeDates.length;

  const toggleDate = (dt: string) => {
    setSelectedDates((prev) => (prev.includes(dt) ? prev.filter((x) => x !== dt) : [...prev, dt]));
  };

  return createPortal(
    <div className="modal-backdrop" style={{ zIndex: 'var(--z-modal, 1100)' }} onClick={onClose}>
      <div className="modal-card" role="dialog" aria-modal="true" style={{ maxWidth: 520 }} onClick={(e) => e.stopPropagation()} data-modal="daily-shift">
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
              placeholder="如：大促保交期开两班倒 / 不忙停晚班仅跑白班"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          </label>
          <div className="v3-modal-hint tnum" style={{ marginTop: 10 }}>
            适用天数：<strong>{activeDates.length} 天</strong> · 单日上限：<strong>{isOff ? '0 h（停线）' : `${fmtNum(Math.max(0, baseHours + otHours), 1)} h`}</strong>
            · 预计额外班次/加班成本：<strong>{estExtraCost == null ? '待策略配置' : `¥${fmtNum(estExtraCost, 0)}`}</strong>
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
    </div>,
    document.body,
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
  const { rateUom } = useUnitConfig();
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
            <span>独立生产节拍（{rateUom}）</span>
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
                  {Math.round(f * 100)}% ({targetR}{rateUom})
                </button>
              );
            })}
          </div>
          <div className="v3-modal-hint" style={{ marginTop: 10 }}>
            当前节拍 <strong>{fmtNum(currentRate, 1)}</strong> {rateUom} → 调整后 <strong>{fmtNum(rate, 1)}</strong> {rateUom}。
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
  const { rateUom } = useUnitConfig();
  const [lineName, setLineName] = useState('');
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
                <option value="专用备线">主力品类专用备线</option>
                <option value="通用">通用备线</option>
                <option value="专项">专项工艺备线</option>
                <option value="果冻">果冻专用备线</option>
              </select>
            </label>
            <label className="sim-field">
              <span>标准工艺节拍（{rateUom}）</span>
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
  const [lineCode, setLineCode] = useState(lines[0]?.line_code || '');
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
                    <option value="CIP大保养">周期性深层大保养</option>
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
