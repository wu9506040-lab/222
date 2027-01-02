import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiGet, apiPost, isAbortError } from '../api/client';
import { useAppContext } from '../store/AppContext';
import {
  addDays,
  fetchV2Scopes,
  fetchV2Stages,
  fmtInt,
  fmtNum,
  fmtPct,
  fmtSigned,
  getExplicitV2Scope,
  pickV2Scope,
  rememberV2Scope,
  type V2AiExceptionDraft,
  type V2AiParseResult,
  type V2ContextData,
  type V2DictionaryTerm,
  type V2ExceptionResult,
  type V2Financials,
  type V2PlanData,
  type V2PlanKpis,
  type V2PlanningStagesData,
  type V2Scope,
  type V2ScopeOption,
  type V2SnapshotConfirmResult,
  type V2WorkOrderPackage,
} from '../utils/v2Api';

const PLAN_ORDER: Array<'A' | 'B' | 'C'> = ['A', 'B', 'C'];
const EXCEPTION_LABEL: Record<string, string> = {
  RUSH_ORDER: '紧急插单',
  LINE_OUTAGE: '产线停机缺人',
  RM_QC_REJECT: '来料质检不合格',
};
const STAGE_TABS = [
  { key: 'demand', label: '需求来源' },
  { key: 'net', label: '净需求' },
  { key: 'mps', label: 'MPS 主计划' },
  { key: 'aps', label: 'APS 排程' },
] as const;
type StageTabKey = typeof STAGE_TABS[number]['key'];

function unitForItem(ctx: V2ContextData | null, itemCode?: string | null): string {
  if (!ctx) return '单位';
  const fg = ctx.items.find((it) => it.item_code === itemCode);
  if (fg?.base_uom) return fg.base_uom;
  const raw = ctx.raw_items.find((it) => it.item_code === itemCode);
  if (raw?.base_uom) return raw.base_uom;
  return '单位';
}

function aggregateUnit(ctx: V2ContextData | null): string {
  if (!ctx || !ctx.items.length) return '单位';
  const units = Array.from(new Set(ctx.items.map((it) => String(it.base_uom || '').trim()).filter(Boolean)));
  return units.length === 1 ? units[0] : '单位';
}

function useEscapeAndOutside(open: boolean, busy: boolean, onClose: () => void, rootRef: React.RefObject<HTMLElement | null>) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) {
        e.stopPropagation();
        onClose();
      }
    };
    const onDown = (e: MouseEvent) => {
      const node = rootRef.current;
      if (!busy && node && e.target instanceof Node && !node.contains(e.target)) onClose();
    };
    window.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onDown);
    return () => {
      window.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onDown);
    };
  }, [open, busy, onClose, rootRef]);
}

function DictTip({
  termCode,
  dictionary,
  label,
  children,
}: {
  termCode: string;
  dictionary: V2DictionaryTerm[];
  label?: string;
  children?: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const term = dictionary.find((t) => t.term_code === termCode);
  const tipId = `v2-tip-${termCode}`;
  useEscapeAndOutside(open, false, () => setOpen(false), wrapRef);
  return (
    <span
      ref={wrapRef}
      className="v2-dict-tip-wrap"
      tabIndex={0}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      onBlur={() => setOpen(false)}
      aria-describedby={open ? tipId : undefined}
      data-testid={`v2-dict-tip-trigger-${termCode}`}
    >
      <span className="v2-dict-tip-label">
        {label || term?.display_name_zh || termCode}
        <span className="v2-dict-tip-dot" aria-hidden="true">?</span>
      </span>
      {children}
      {open && (
        <span className="v2-dict-popover" role="tooltip" id={tipId} data-testid="v2-dict-tip">
          <strong>{term?.display_name_zh || '业务数据字典'}</strong>
          <span>{term?.plain_explanation_zh || '该指标口径统一由配置中心业务数据字典维护。'}</span>
          {term?.version_no != null && <em>字典版本 v{term.version_no}</em>}
        </span>
      )}
    </span>
  );
}

function ModeSwitchBar({
  ctx,
  item,
  setItem,
  busy,
  onSwitch,
}: {
  ctx: V2ContextData;
  item: string;
  setItem: (v: string) => void;
  busy: boolean;
  onSwitch: (mode: 'MTS' | 'MTO') => void;
}) {
  const modeInfo = ctx.planning_modes[item] || {};
  const current = modeInfo.plan_mode === 'MTO' ? 'MTO' : 'MTS';
  return (
    <div className="v2-mode-box" data-testid="v2-mode-switch">
      <div className="v2-mode-headline">
        <span className="v2-eyebrow">计划模式快切</span>
        <select
          className="v2-select"
          aria-label="选择计划模式切换物料"
          value={item}
          onChange={(e) => setItem(e.target.value)}
          data-testid="v2-mode-item"
        >
          {ctx.items.map((it) => (
            <option key={it.item_code} value={it.item_code}>
              {it.item_code} · {it.item_name}
            </option>
          ))}
        </select>
      </div>
      <div className="v2-segmented" role="group" aria-label="MTS MTO 模式切换">
        <button
          type="button"
          className={`v2-seg-btn ${current === 'MTS' ? 'is-active' : ''}`}
          disabled={busy}
          onClick={() => onSwitch('MTS')}
          data-testid="v2-mode-MTS"
        >
          MTS 预测驱动
        </button>
        <button
          type="button"
          className={`v2-seg-btn ${current === 'MTO' ? 'is-active' : ''}`}
          disabled={busy}
          onClick={() => onSwitch('MTO')}
          data-testid="v2-mode-MTO"
        >
          MTO 订单驱动
        </button>
      </div>
      <span className="v2-mode-state" data-testid="v2-mode-state">
        当前 {ctx.planning_modes[item]?.plan_mode || 'MTS'} · 预测权重 {Number(modeInfo.forecast_weight ?? (current === 'MTS' ? 1 : 0))}
      </span>
    </div>
  );
}

function ExceptionDialog({
  ctx,
  eventType,
  busy,
  onClose,
  onSubmit,
}: {
  ctx: V2ContextData;
  eventType: string;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: Record<string, unknown>) => void;
}) {
  const modalRef = useRef<HTMLDivElement | null>(null);
  useEscapeAndOutside(true, busy, onClose, modalRef);
  const mtsItems = useMemo(
    () => ctx.items.filter((it) => (ctx.planning_modes[it.item_code]?.plan_mode || 'MTS') === 'MTS'),
    [ctx.items, ctx.planning_modes],
  );
  const [itemCode, setItemCode] = useState(mtsItems[0]?.item_code || ctx.items[0]?.item_code || '');
  const [qty, setQty] = useState('120');
  const [dueDate, setDueDate] = useState(addDays(ctx.window.plan_start, 2));
  const [orderNo, setOrderNo] = useState(`SO-RUSH-${addDays(ctx.window.plan_start, 2)}`);
  const [customer, setCustomer] = useState('');
  const [lineCode, setLineCode] = useState(ctx.lines[0] || '');
  const [startDate, setStartDate] = useState(addDays(ctx.window.plan_start, 3));
  const [endDate, setEndDate] = useState(addDays(ctx.window.plan_start, 4));
  const [disruptionMode, setDisruptionMode] = useState<'FULL_OUTAGE' | 'DERATING'>('FULL_OUTAGE');
  const [capacityRatio, setCapacityRatio] = useState('0.5');
  const [rawItem, setRawItem] = useState(ctx.raw_items[0]?.item_code || '');
  const [batchNo, setBatchNo] = useState(
    ctx.raw_batches.find((b) => b.item_code === (ctx.raw_items[0]?.item_code || ''))?.batch_no || ctx.raw_batches[0]?.batch_no || '',
  );
  const [description, setDescription] = useState('');

  const batchOptions = ctx.raw_batches.filter((b) => !rawItem || b.item_code === rawItem);
  const selectedBatch = ctx.raw_batches.find((b) => b.batch_no === batchNo);
  const selectedUnit = unitForItem(ctx, itemCode);
  const rawUnit = unitForItem(ctx, rawItem) || 'kg';

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const payload: Record<string, unknown> = {
      tenant_id: ctx.tenant_id,
      factory_code: ctx.factory_code,
      event_type: eventType,
      raw_description: description,
      source_channel: 'UI',
    };
    if (eventType === 'RUSH_ORDER') {
      Object.assign(payload, {
        item_code: itemCode,
        affected_qty: Number(qty),
        due_date: dueDate,
        order_no: orderNo,
        customer_code: customer || undefined,
        priority_level: 1,
        customer_tier: 'A',
      });
    } else if (eventType === 'LINE_OUTAGE') {
      Object.assign(payload, {
        line_code: lineCode,
        outage_start_time: startDate,
        outage_end_time: endDate,
        disruption_mode: disruptionMode,
        capacity_ratio: disruptionMode === 'DERATING' ? Number(capacityRatio) : undefined,
      });
    } else {
      Object.assign(payload, {
        item_code: rawItem,
        batch_no: batchNo,
        affected_qty: selectedBatch?.on_hand_qty ?? Number(qty),
      });
    }
    onSubmit(payload);
  };

  return (
    <div className="v2-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div ref={modalRef} className="v2-modal" role="dialog" aria-modal="true" aria-label={`触发异常：${EXCEPTION_LABEL[eventType] || eventType}`} data-testid="v2-exception-modal">
        <div className="v2-modal-head">
          <div>
            <span className="v2-eyebrow">异常事件入口</span>
            <h2>{EXCEPTION_LABEL[eventType] || eventType}</h2>
          </div>
          <button type="button" className="v2-icon-btn" aria-label="关闭" onClick={onClose} disabled={busy}>×</button>
        </div>
        <form className="v2-form" onSubmit={submit}>
          {eventType === 'RUSH_ORDER' && (
            <>
              <label className="v2-field">
                <span>插单物料</span>
                <select className="v2-select" value={itemCode} onChange={(e) => setItemCode(e.target.value)} data-testid="v2-rush-item">
                  {ctx.items.map((it) => <option key={it.item_code} value={it.item_code}>{it.item_code} · {it.item_name}</option>)}
                </select>
              </label>
              <div className="v2-field-row">
                <label className="v2-field">
                  <span>数量（{selectedUnit}）</span>
                  <input className="v2-input" type="number" min="1" value={qty} onChange={(e) => setQty(e.target.value)} required data-testid="v2-rush-qty" />
                </label>
                <label className="v2-field">
                  <span>交付日期</span>
                  <input className="v2-input" type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} required data-testid="v2-rush-due" />
                </label>
              </div>
              <div className="v2-field-row">
                <label className="v2-field">
                  <span>订单号</span>
                  <input className="v2-input" value={orderNo} onChange={(e) => setOrderNo(e.target.value)} required data-testid="v2-rush-order" />
                </label>
                <label className="v2-field">
                  <span>客户编码（可选）</span>
                  <input className="v2-input" value={customer} onChange={(e) => setCustomer(e.target.value)} placeholder="可选，如客户编码" data-testid="v2-rush-customer" />
                </label>
              </div>
            </>
          )}
          {eventType === 'LINE_OUTAGE' && (
            <>
              <label className="v2-field">
                <span>停机产线</span>
                <select className="v2-select" value={lineCode} onChange={(e) => setLineCode(e.target.value)} data-testid="v2-outage-line">
                  {ctx.lines.map((ln) => <option key={ln} value={ln}>{ln}</option>)}
                </select>
              </label>
              <div className="v2-field-row">
                <label className="v2-field">
                  <span>开始日期</span>
                  <input className="v2-input" type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} required data-testid="v2-outage-start" />
                </label>
                <label className="v2-field">
                  <span>结束日期</span>
                  <input className="v2-input" type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} required data-testid="v2-outage-end" />
                </label>
              </div>
              <div className="v2-field-row">
                <label className="v2-field">
                  <span>停机模式</span>
                  <select
                    className="v2-select"
                    value={disruptionMode}
                    onChange={(e) => setDisruptionMode(e.target.value === 'DERATING' ? 'DERATING' : 'FULL_OUTAGE')}
                    data-testid="v2-outage-mode"
                  >
                    <option value="FULL_OUTAGE">全停（停机日零产能）</option>
                    <option value="DERATING">降载（按比例折减产能与节拍）</option>
                  </select>
                </label>
                {disruptionMode === 'DERATING' && (
                  <label className="v2-field">
                    <span>产能系数（0~1）</span>
                    <input
                      className="v2-input"
                      type="number"
                      min="0.05"
                      max="1"
                      step="0.05"
                      value={capacityRatio}
                      onChange={(e) => setCapacityRatio(e.target.value)}
                      required
                      data-testid="v2-outage-ratio"
                    />
                  </label>
                )}
              </div>
            </>
          )}
          {eventType === 'RM_QC_REJECT' && (
            <>
              <label className="v2-field">
                <span>原料</span>
                <select
                  className="v2-select"
                  value={rawItem}
                  onChange={(e) => {
                    const next = e.target.value;
                    setRawItem(next);
                    const firstBatch = ctx.raw_batches.find((b) => b.item_code === next);
                    if (firstBatch) setBatchNo(firstBatch.batch_no);
                  }}
                  data-testid="v2-qc-item"
                >
                  {ctx.raw_items.map((it) => <option key={it.item_code} value={it.item_code}>{it.item_code} · {it.item_name}</option>)}
                </select>
              </label>
              <label className="v2-field">
                <span>拒收批次</span>
                <select className="v2-select" value={batchNo} onChange={(e) => setBatchNo(e.target.value)} data-testid="v2-qc-batch">
                  {batchOptions.map((b) => (
                    <option key={b.batch_no} value={b.batch_no}>
                      {b.batch_no} · {fmtInt(b.on_hand_qty)}{rawUnit} · {b.qc_status}
                    </option>
                  ))}
                </select>
              </label>
              <div className="v2-field-note">该批次将整批冻结为拒收，不参与任何方案领料；系统会先列出重排前阻塞工单。</div>
            </>
          )}
          <label className="v2-field">
            <span>补充说明（可选）</span>
            <input className="v2-input" value={description} onChange={(e) => setDescription(e.target.value)} placeholder="口语描述会自动记录在事件摘要中" />
          </label>
          <div className="v2-modal-actions">
            <button type="button" className="v2-btn v2-btn-ghost" onClick={onClose} disabled={busy}>取消</button>
            <button type="submit" className="v2-btn v2-btn-primary" disabled={busy} data-testid="v2-exception-submit">
              {busy ? '求解中…' : '生成 A/B/C 三方案'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

function AiExceptionDialog({
  ctx,
  busy,
  onClose,
  onSubmit,
}: {
  ctx: V2ContextData;
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: Record<string, unknown>) => void;
}) {
  const modalRef = useRef<HTMLDivElement | null>(null);
  const [text, setText] = useState('');
  const [parseBusy, setParseBusy] = useState(false);
  const [parsed, setParsed] = useState<V2AiParseResult | null>(null);
  const [draft, setDraft] = useState<V2AiExceptionDraft | null>(null);
  const [error, setError] = useState('');
  useEscapeAndOutside(true, parseBusy || busy, onClose, modalRef);
  const examples = ['某产线明天停机半天', '某批次原料质检不合格扣减 600kg', '大客户急插 120 件，要求 3 天后交货'];

  const patchDraft = (patch: Partial<V2AiExceptionDraft>) => {
    setDraft((prev) => (prev ? { ...prev, ...patch } : prev));
  };

  const runParse = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    if (!text.trim()) {
      setError('请先用一句话描述异常');
      return;
    }
    setParseBusy(true);
    setParsed(null);
    setDraft(null);
    try {
      const res = await apiPost<V2AiParseResult>('/v2/ai/parse-exception', {
        tenant_id: ctx.tenant_id,
        factory_code: ctx.factory_code,
        text: text.trim(),
        reference_date: ctx.window.plan_start,
      });
      setParsed(res);
      setDraft(res?.draft ? { ...res.draft } : null);
    } catch (err) {
      setError(err instanceof Error ? err.message : '一句话异常解析失败');
    } finally {
      setParseBusy(false);
    }
  };

  const canConfirm = !!draft && (
    draft.event_type === 'RUSH_ORDER'
      ? !!String(draft.item_code || '').trim() && Number(draft.affected_qty) > 0 && !!String(draft.due_date || '').trim()
      : draft.event_type === 'LINE_OUTAGE'
        ? !!String(draft.line_code || '').trim() && !!String(draft.outage_start_time || '').trim()
        : !!String(draft.item_code || '').trim() && !!String(draft.batch_no || '').trim()
  );

  const confirm = () => {
    if (!draft || !canConfirm) {
      setError('请先补齐异常事件必填字段');
      return;
    }
    setError('');
    const payload: Record<string, unknown> = {
      tenant_id: ctx.tenant_id,
      factory_code: ctx.factory_code,
      event_type: draft.event_type,
      raw_description: String(draft.raw_description || text).trim(),
      source_channel: 'AI_CONFIRMED',
    };
    if (draft.line_code) payload.line_code = draft.line_code;
    if (draft.item_code) payload.item_code = draft.item_code;
    if (draft.batch_no) payload.batch_no = draft.batch_no;
    if (draft.order_no) payload.order_no = draft.order_no;
    if (draft.affected_qty != null && String(draft.affected_qty) !== '') payload.affected_qty = Number(draft.affected_qty);
    if (draft.due_date) payload.due_date = draft.due_date;
    if (draft.customer_code) payload.customer_code = draft.customer_code;
    if (draft.customer_tier) payload.customer_tier = draft.customer_tier;
    if (draft.priority_level != null && String(draft.priority_level) !== '') payload.priority_level = Number(draft.priority_level);
    if (draft.outage_start_time) payload.outage_start_time = draft.outage_start_time;
    if (draft.outage_end_time) payload.outage_end_time = draft.outage_end_time;
    onSubmit(payload);
  };

  return (
    <div className="v2-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget && !parseBusy && !busy) onClose(); }}>
      <div ref={modalRef} className="v2-modal v2-modal-lg" role="dialog" aria-modal="true" aria-label="一句话录入异常" data-testid="v2-ai-exception-modal">
        <div className="v2-modal-head">
          <div><span className="v2-eyebrow">神经符号 AI 入口</span><h2>一句话录入异常</h2></div>
          <button type="button" className="v2-icon-btn" aria-label="关闭" onClick={onClose} disabled={parseBusy || busy}>×</button>
        </div>
        <form className="v2-form" onSubmit={runParse}>
          <label className="v2-field">
            <span>用一句话描述异常（AI 只抽取字段，排程与指标数字由确定性引擎计算）</span>
            <textarea
              className="v2-textarea v2-ai-textarea"
              rows={3}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="例如：某产线明天停机半天；某批次原料质检不合格扣减 600kg；大客户急插 120 件，要求 3 天后交货"
              data-testid="v2-ai-exception-text"
            />
          </label>
          <div className="v2-ai-examples">
            {examples.map((ex) => (
              <button key={ex} type="button" className="v2-chip v2-ai-example-chip" onClick={() => setText(ex)}>{ex}</button>
            ))}
          </div>
          {parsed?.degraded && (
            <div className="v2-ai-degraded" data-testid="v2-ai-exception-degraded">
              <strong>AI 入口暂不可用</strong>
              <p>{parsed.message || '尚未配置可用的大模型 API Key，请先完成模型配置后重试。'}</p>
              <p>可关闭窗口后使用上方三个手工异常入口，由确定性引擎继续生成 A/B/C 三方案。</p>
            </div>
          )}
          {draft && (
            <div className="v2-ai-draft" data-testid="v2-ai-exception-draft">
              <div className="v2-ai-draft-head">
                <strong>解析结果 · {EXCEPTION_LABEL[draft.event_type] || draft.event_type}</strong>
                <span>{parsed?.model || 'AI'} · 参考日期 {parsed?.reference_date || ctx.window.plan_start} · 请人工确认</span>
              </div>
              {parsed?.missing_fields && parsed.missing_fields.length > 0 && (
                <div className="v2-form-error">仍需补充字段：{parsed.missing_fields.join('、')}</div>
              )}
              {draft.event_type === 'RUSH_ORDER' && (
                <>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>插单物料编码</span><input className="v2-input" value={draft.item_code || ''} onChange={(e) => patchDraft({ item_code: e.target.value })} data-testid="v2-ai-field-item_code" /></label>
                    <label className="v2-field"><span>数量</span><input className="v2-input" type="number" min="0" value={draft.affected_qty ?? ''} onChange={(e) => patchDraft({ affected_qty: e.target.value === '' ? null : Number(e.target.value) })} data-testid="v2-ai-field-affected_qty" /></label>
                  </div>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>交付日期</span><input className="v2-input" type="date" value={(draft.due_date || '').slice(0, 10)} onChange={(e) => patchDraft({ due_date: e.target.value })} data-testid="v2-ai-field-due_date" /></label>
                    <label className="v2-field"><span>订单号</span><input className="v2-input" value={draft.order_no || ''} onChange={(e) => patchDraft({ order_no: e.target.value })} data-testid="v2-ai-field-order_no" /></label>
                  </div>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>客户编码（可选）</span><input className="v2-input" value={draft.customer_code || ''} onChange={(e) => patchDraft({ customer_code: e.target.value })} data-testid="v2-ai-field-customer_code" /></label>
                    <label className="v2-field"><span>优先级（1 最高）</span><input className="v2-input" type="number" min="1" max="9" value={draft.priority_level ?? ''} onChange={(e) => patchDraft({ priority_level: e.target.value === '' ? null : Number(e.target.value) })} /></label>
                  </div>
                </>
              )}
              {draft.event_type === 'LINE_OUTAGE' && (
                <>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>停机产线编码</span><input className="v2-input" value={draft.line_code || ''} onChange={(e) => patchDraft({ line_code: e.target.value })} data-testid="v2-ai-field-line_code" /></label>
                    <label className="v2-field"><span>结束日期</span><input className="v2-input" type="date" value={(draft.outage_end_time || draft.outage_start_time || '').slice(0, 10)} onChange={(e) => patchDraft({ outage_end_time: e.target.value })} data-testid="v2-ai-field-outage_end_time" /></label>
                  </div>
                  <label className="v2-field"><span>开始日期</span><input className="v2-input" type="date" value={(draft.outage_start_time || '').slice(0, 10)} onChange={(e) => patchDraft({ outage_start_time: e.target.value })} data-testid="v2-ai-field-outage_start_time" /></label>
                </>
              )}
              {draft.event_type === 'RM_QC_REJECT' && (
                <>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>原料编码</span><input className="v2-input" value={draft.item_code || ''} onChange={(e) => patchDraft({ item_code: e.target.value })} data-testid="v2-ai-field-item_code" /></label>
                    <label className="v2-field"><span>拒收批次号</span><input className="v2-input" value={draft.batch_no || ''} onChange={(e) => patchDraft({ batch_no: e.target.value })} data-testid="v2-ai-field-batch_no" /></label>
                  </div>
                  <label className="v2-field"><span>影响数量（kg，可选）</span><input className="v2-input" type="number" min="0" value={draft.affected_qty ?? ''} onChange={(e) => patchDraft({ affected_qty: e.target.value === '' ? null : Number(e.target.value) })} data-testid="v2-ai-field-affected_qty" /></label>
                </>
              )}
              <div className="v2-ai-draft-note">原始描述：{draft.raw_description || text}</div>
            </div>
          )}
          {error && <div className="v2-form-error">{error}</div>}
          <div className="v2-modal-actions">
            <button type="button" className="v2-btn v2-btn-ghost" onClick={onClose} disabled={parseBusy || busy}>关闭</button>
            <button type="submit" className="v2-btn v2-btn-primary" disabled={parseBusy || busy} data-testid="v2-ai-exception-parse">
              {parseBusy ? '解析中…' : '解析为异常事件'}
            </button>
            {draft && (
              <button type="button" className="v2-btn v2-btn-primary" disabled={!canConfirm || busy} onClick={confirm} data-testid="v2-ai-exception-confirm">
                {busy ? '求解中…' : '确认并生成三方案'}
              </button>
            )}
          </div>
        </form>
      </div>
    </div>
  );
}

function PlanCard({
  plan,
  selected,
  recommended,
  dictionary,
  baselineKpi,
  unitLabel,
  onSelect,
}: {
  plan: V2PlanData;
  selected: boolean;
  recommended: boolean;
  dictionary: V2DictionaryTerm[];
  baselineKpi: V2PlanKpis | null;
  unitLabel: string;
  onSelect: () => void;
}) {
  const k = plan.kpis;
  const fin: V2Financials | undefined = plan.financials;
  const ok = plan.hard_constraints === 'OK';
  const baseOtif = Number(baselineKpi?.otif_rate);
  const baseDos = Number(baselineKpi?.inventory_dos_total);
  const otifDelta = Number.isFinite(baseOtif) ? (Number(k.otif_rate) - baseOtif) * 100 : NaN;
  const dosDelta = Number.isFinite(baseDos) ? Number(k.inventory_dos_total ?? 0) - baseDos : NaN;
  const profitMode = fin?.profit_mode || plan.profit_mode || 'COST_PROXY_MISSING_PRICE';
  const netProfit = fin?.estimated_net_profit ?? plan.estimated_net_profit;
  const profitDelta = fin?.profit_delta ?? plan.profit_delta;
  const opCost = fin?.operational_cost_delta ?? plan.operational_cost_delta ?? 0;
  const costConfigured = fin?.cost_rates_configured === true;
  const appliedCount = (plan.applied_rules || []).length;
  return (
    <button
      type="button"
      className={`v2-plan-card ${selected ? 'is-selected' : ''} ${recommended ? 'is-recommended' : ''}`}
      onClick={onSelect}
      aria-pressed={selected}
      data-testid={`v2-plan-card-${plan.label}`}
    >
      <div className="v2-plan-card-top">
        <span className={`v2-plan-badge v2-plan-badge-${plan.label}`}>方案 {plan.label}</span>
        <span className="v2-plan-name">{plan.name}</span>
        {recommended && <span className="v2-rec-pill">推荐</span>}
      </div>
      <div className="v2-plan-kpis">
        <div className="v2-kpi-main">
          <DictTip termCode="otif_rate" dictionary={dictionary} label="订单满足率" />
          <strong className="v2-kpi-value">{fmtPct(k.otif_rate)}</strong>
          {Number.isFinite(otifDelta) && <em className={`v2-kpi-delta ${otifDelta < 0 ? 'is-down' : 'is-up'}`}>较基线 {fmtSigned(otifDelta, 2)} pp</em>}
        </div>
        <div className="v2-kpi-cell">
          <DictTip termCode="inventory_dos_days" dictionary={dictionary} label="库存天数" />
          <strong>{fmtNum(k.inventory_dos_total, 2)} 天</strong>
          {Number.isFinite(dosDelta) && <em className={`v2-kpi-delta ${dosDelta < 0 ? 'is-down' : 'is-up'}`}>较基线 {fmtSigned(dosDelta, 2)} 天</em>}
        </div>
        <div className="v2-kpi-cell">
          <DictTip termCode="changeover_standard" dictionary={dictionary} label="换型" />
          <strong>{fmtInt(k.changeover_count)} 次 / {fmtInt(k.changeover_minutes)} 分</strong>
        </div>
        <div className="v2-kpi-cell">
          <span className="v2-kpi-label">加班</span>
          <strong>{fmtNum(k.overtime_hours, 2)} h</strong>
        </div>
        <div className="v2-kpi-cell">
          <DictTip termCode="net_requirement_qty" dictionary={dictionary} label="缺口" />
          <strong>{fmtInt(k.shortage_qty)} {unitLabel}</strong>
        </div>
        <div className="v2-kpi-cell">
          <DictTip termCode="usable_available_qty" dictionary={dictionary} label="期末库存" />
          <strong>{fmtInt(k.ending_fg_inventory)} {unitLabel}</strong>
        </div>
        <div className="v2-kpi-finance" data-testid={`v2-plan-finance-${plan.label}`}>
          {!costConfigured ? (
            <>
              <span className="v2-kpi-label">未配置成本单价（去配置中心维护）</span>
              <strong>加班 {fmtNum(k.overtime_hours, 2)}h · 缺口 {fmtInt(k.shortage_qty)} {unitLabel}</strong>
              <em className="v2-kpi-delta">换型 {fmtInt(k.changeover_count)} 次 / {fmtInt(k.changeover_minutes)} 分</em>
            </>
          ) : profitMode === 'NET_PROFIT' && netProfit != null ? (
            <>
              <span className="v2-kpi-label">预计净边际利润</span>
              <strong>{fmtNum(netProfit, 2)} 元</strong>
              <em className={`v2-kpi-delta ${Number(profitDelta) < 0 ? 'is-down' : 'is-up'}`}>
                较基线 {fmtSigned(profitDelta, 2)} 元
              </em>
            </>
          ) : (
            <>
              <span className="v2-kpi-label">运营成本影响</span>
              <strong>{fmtNum(opCost, 2)} 元</strong>
              <em className="v2-kpi-delta">加班 + 换型 + 缺货违约成本</em>
            </>
          )}
        </div>
      </div>
      <div className="v2-plan-foot">
        <span className="v2-plan-changed">变动工单 {fmtInt(k.changed_work_orders)} 张{appliedCount > 0 ? ` · 规则 ${appliedCount} 条` : ''}</span>
        <span className={`v2-status-pill ${ok ? 'is-ok' : 'is-fail'}`}>
          {plan.status === 'ABSORBED' ? '缺口已吸收' : `硬约束 ${ok ? '通过' : '未通过'}`}
        </span>
      </div>
      {plan.deferred_orders.length > 0 && (
        <div className="v2-plan-deferred">顺延订单：{plan.deferred_orders.join('、')}</div>
      )}
      {Number(plan.unscheduled_qty || 0) > 0 && (
        <div className="v2-plan-deferred">未排缺口：{fmtInt(plan.unscheduled_qty)} {unitLabel}</div>
      )}
    </button>
  );
}

function StagesPanel({
  stages,
  loading,
  error,
  tab,
  setTab,
  dictionary,
}: {
  stages: V2PlanningStagesData | null;
  loading: boolean;
  error: string;
  tab: StageTabKey;
  setTab: (tab: StageTabKey) => void;
  dictionary: V2DictionaryTerm[];
}) {
  return (
    <section className="v2-stages-panel" aria-label="四阶段可追溯计划明细" data-testid="v2-stages-panel">
      <div className="v2-stages-head">
        <div>
          <span className="v2-eyebrow">标准四阶段可追溯</span>
          <h3>需求来源 → 净需求 → MPS 主计划 → APS 排程</h3>
        </div>
        <div className="v2-brief-tabs" role="tablist" aria-label="切换四阶段明细">
          {STAGE_TABS.map((it) => (
            <button
              key={it.key}
              type="button"
              role="tab"
              aria-selected={tab === it.key}
              className={`v2-brief-tab ${tab === it.key ? 'is-active' : ''}`}
              onClick={() => setTab(it.key)}
              data-testid={`v2-stage-tab-${it.key}`}
            >
              {it.label}
            </button>
          ))}
        </div>
      </div>
      {loading && <div className="v2-stage-loading">四阶段明细计算中…</div>}
      {!loading && error && <div className="v2-form-error" data-testid="v2-stages-error">{error}</div>}
      {!loading && !error && stages && tab === 'demand' && (
        <div className="v2-stage-body" data-testid="v2-stage-demand">
          <div className="v2-stage-summary">
            <span>预测合计 {fmtNum(stages.stage1_demand_sources.summary.forecast_total, 2)}</span>
            <span>在手订单合计 {fmtNum(stages.stage1_demand_sources.summary.sales_order_open_total, 2)}</span>
            <span>有效毛需求 {fmtNum(stages.stage1_demand_sources.summary.effective_gross_total, 2)}</span>
            <span>MTS {stages.stage1_demand_sources.summary.mts_items.length} 个 · MTO {stages.stage1_demand_sources.summary.mto_items.length} 个</span>
          </div>
          <div className="v2-stage-grid">
            {Object.values(stages.stage1_demand_sources.by_item).map((it) => (
              <div key={it.item_code} className="v2-stage-card">
                <div className="v2-stage-card-head">
                  <strong>{it.item_code} · {it.item_name}</strong>
                  <span className={`v2-stage-pill ${it.plan_mode === 'MTO' ? 'is-mto' : 'is-mts'}`}>{it.plan_mode} · 预测权重 {it.forecast_weight}</span>
                </div>
                <div className="v2-stage-kv">
                  <span>预测日需求 {fmtNum(Object.values(it.forecast_daily)[0], 2)} {it.base_uom}</span>
                  <span>有效毛需求 {fmtNum(it.effective_gross_total, 2)} {it.base_uom}</span>
                </div>
                <p className="v2-stage-note">{it.deduction_rule}</p>
              </div>
            ))}
          </div>
        </div>
      )}
      {!loading && !error && stages && tab === 'net' && (
        <div className="v2-stage-body" data-testid="v2-stage-net">
          <p className="v2-stage-note">{stages.stage2_net_requirements.explanation}</p>
          <div className="v2-table-scroll">
            <table className="v2-data-table">
              <thead>
                <tr><th>物料</th><th>日期</th><th>期初可用</th><th>安全库存</th><th>在途到货</th><th>毛需求</th><th>净需求</th><th>计划产出</th><th>期末库存</th></tr>
              </thead>
              <tbody>
                {Object.values(stages.stage2_net_requirements.by_item).flatMap((it) =>
                  Object.values(it.by_date).map((row) => (
                    <tr key={`${it.item_code}-${row.date}`}>
                      <td>{it.item_code}</td><td>{row.date}</td><td>{fmtNum(row.opening_available, 2)}</td>
                      <td>{fmtNum(row.safety_stock, 2)}</td><td>{fmtNum(row.in_transit_eta_arrivals, 2)}</td>
                      <td>{fmtNum(row.gross_requirement, 2)}</td><td><strong>{fmtNum(row.net_requirement, 2)}</strong></td>
                      <td>{fmtNum(row.planned_production, 2)}</td><td>{fmtNum(row.projected_ending_inventory, 2)} {row.base_uom}</td>
                    </tr>
                  )),
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {!loading && !error && stages && tab === 'mps' && (
        <div className="v2-stage-body" data-testid="v2-stage-mps">
          <p className="v2-stage-note">{stages.stage3_mps.balance_equation}</p>
          <div className="v2-table-scroll">
            <table className="v2-data-table">
              <thead>
                <tr><th>物料</th><th>日期</th><th>毛需求</th><th>计划产出</th><th>期末库存</th><th>安全库存</th><th>状态</th></tr>
              </thead>
              <tbody>
                {Object.values(stages.stage3_mps.by_item).flatMap((it) =>
                  Object.values(it.daily_balance).map((row) => (
                    <tr key={`${it.item_code}-${row.date}`}>
                      <td>{it.item_code}</td><td>{row.date}</td><td>{fmtNum(row.gross_requirement, 2)}</td>
                      <td>{fmtNum(row.planned_production, 2)}</td><td>{fmtNum(row.projected_ending_inventory, 2)} {it.base_uom}</td>
                      <td>{fmtNum(row.safety_stock, 2)}</td>
                      <td>{row.below_safety_stock ? '低于安全库存' : '正常'}</td>
                    </tr>
                  )),
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {!loading && !error && stages && tab === 'aps' && (
        <div className="v2-stage-body" data-testid="v2-stage-aps">
          <div className="v2-stage-summary">
            <span>工单 {stages.traceability.work_order_count} 张</span>
            <span>原料缺口 {fmtNum(stages.stage4_aps.raw_material_kitting.total_shortage_kg, 2)} kg</span>
            <span>过期拦截 {fmtNum(stages.stage4_aps.raw_material_kitting.expired_blocked_qty, 2)}</span>
            <span>软规则命中 {stages.traceability.applied_rules.filter((r) => r.hit).length} 条</span>
          </div>
          {stages.five_m_one_e_warnings.length > 0 && (
            <div className="v2-form-error">5M1E 预警：{stages.five_m_one_e_warnings.join('；')}</div>
          )}
          <div className="v2-table-scroll">
            <table className="v2-data-table">
              <thead>
                <tr><th>产线</th><th>日期</th><th>班次</th><th>工单数</th><th>产出</th><th>负荷/净产能</th><th>加班</th><th>负荷率</th><th>换型(分)</th><th>状态</th></tr>
              </thead>
              <tbody>
                {Object.values(stages.stage4_aps.by_line).flatMap((ln) =>
                  Object.values(ln.by_date).map((day) => (
                    <tr key={`${ln.line_code}-${day.calendar_date}`}>
                      <td>{ln.line_code}</td><td>{day.calendar_date}</td>
                      <td>{day.shifts.map((s) => `${s.shift_code} ${fmtNum(s.shift_hours, 1)}h`).join(' / ')}</td>
                      <td>{day.work_orders.length}</td><td>{fmtNum(day.output_qty, 2)}</td>
                      <td>{fmtNum(day.load_hours, 2)} / {fmtNum(day.net_available_hours, 2)} h</td>
                      <td>{fmtNum(day.overtime_hours, 2)} h</td><td>{fmtPct(day.capacity_utilization_rate)}</td>
                      <td>{fmtNum(day.changeover_minutes, 1)}</td>
                      <td>{day.capacity_violation ? '超限' : '正常'}</td>
                    </tr>
                  )),
                )}
              </tbody>
            </table>
          </div>
          <div className="v2-stage-summary">
            {stages.stage4_aps.routing_and_method && Object.values(stages.stage4_aps.routing_and_method).slice(0, 3).map((r) => (
              <span key={r.primary_line + r.std_rate_per_hour}>主产线 {r.primary_line} · 节拍 {fmtNum(r.std_rate_per_hour, 1)}/{r.base_uom}·h · 换型标准 {fmtNum(r.std_changeover_minutes, 0)} 分</span>
            ))}
            <DictTip termCode="changeover_standard" dictionary={dictionary} label="字典口径" />
          </div>
        </div>
      )}
    </section>
  );
}

function downloadJsonPackage(pkg: V2WorkOrderPackage, filename: string): void {
  const blob = new Blob([JSON.stringify(pkg, null, 2)], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // 延迟释放，避免部分浏览器在下载启动前对象 URL 失效
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function V2WorkbenchPage() {
  const { currentUser, isAuthenticated, pushToast } = useAppContext();
  const [scope, setScope] = useState<V2Scope | null>(null);
  const [scopeOptions, setScopeOptions] = useState<V2ScopeOption[]>([]);
  const [scopeLoading, setScopeLoading] = useState(true);
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [modeItem, setModeItem] = useState('');
  const [modeBusy, setModeBusy] = useState(false);
  const [modalType, setModalType] = useState<string | null>(null);
  const [aiModalOpen, setAiModalOpen] = useState(false);
  const [exceptionBusy, setExceptionBusy] = useState(false);
  const [result, setResult] = useState<V2ExceptionResult | null>(null);
  const [lastPayload, setLastPayload] = useState<Record<string, unknown> | null>(null);
  const [selectedPlan, setSelectedPlan] = useState<'A' | 'B' | 'C'>('C');
  const [exportBusy, setExportBusy] = useState(false);
  const [stages, setStages] = useState<V2PlanningStagesData | null>(null);
  const [stageTab, setStageTab] = useState<StageTabKey>('demand');
  const [stageLoading, setStageLoading] = useState(false);
  const [stageError, setStageError] = useState('');
  const [baselineSnapshotId, setBaselineSnapshotId] = useState('');
  const [baselineConfirmBusy, setBaselineConfirmBusy] = useState(false);
  const [baselineExportBusy, setBaselineExportBusy] = useState(false);
  const [exceptionSnapshotId, setExceptionSnapshotId] = useState('');
  const [exceptionConfirmBusy, setExceptionConfirmBusy] = useState(false);

  const initScope = useCallback(async (signal?: AbortSignal) => {
    setScopeLoading(true);
    setError('');
    try {
      const options = await fetchV2Scopes(signal);
      if (signal?.aborted) return;
      setScopeOptions(options);
      const picked = pickV2Scope(options, getExplicitV2Scope());
      if (picked) {
        rememberV2Scope(picked);
        setScope(picked);
      } else {
        setScope(null);
        setCtx(null);
        setLoading(false);
      }
    } catch (e) {
      if (isAbortError(e) || signal?.aborted) return;
      setScope(null);
      setLoading(false);
      setError(e instanceof Error ? e.message : '可用账套/工厂范围加载失败');
    } finally {
      if (!signal?.aborted) setScopeLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void initScope(controller.signal);
    return () => controller.abort();
  }, [initScope]);

  const loadContext = useCallback(async (signal?: AbortSignal) => {
    if (!scope) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError('');
    setStageError('');
    try {
      const data = await apiGet<V2ContextData>('/v2/planning/context', {
        tenant_id: scope.tenantId,
        factory_code: scope.factoryCode,
      }, { signal, noCache: true });
      if (signal?.aborted) return;
      setCtx(data);
      setModeItem((prev) => {
        if (prev && data.items.some((it) => it.item_code === prev)) return prev;
        const mts = data.items.find((it) => (data.planning_modes[it.item_code]?.plan_mode || 'MTS') === 'MTS');
        return mts?.item_code || data.items[0]?.item_code || '';
      });
      if (data.data_available !== false) {
        setStageLoading(true);
        try {
          const st = await fetchV2Stages(data.tenant_id, data.factory_code, signal);
          if (!signal?.aborted) setStages(st);
        } catch (stageErr) {
          if (!isAbortError(stageErr) && !signal?.aborted) {
            setStages(null);
            setStageError(stageErr instanceof Error ? stageErr.message : '四阶段明细加载失败');
          }
        } finally {
          if (!signal?.aborted) setStageLoading(false);
        }
      } else {
        setStages(null);
        setStageLoading(false);
      }
    } catch (e) {
      if (isAbortError(e) || signal?.aborted) return;
      setError(e instanceof Error ? e.message : '计划上下文加载失败');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [scope]);

  useEffect(() => {
    if (!scope) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setResult(null);
    setLastPayload(null);
    setExceptionSnapshotId('');
    setBaselineSnapshotId('');
    setStages(null);
    void loadContext(controller.signal);
    return () => controller.abort();
  }, [scope, loadContext]);

  const handleModeSwitch = async (target: 'MTS' | 'MTO') => {
    if (!ctx || !modeItem) return;
    const current = ctx.planning_modes[modeItem]?.plan_mode || 'MTS';
    if (current === target) return;
    setModeBusy(true);
    try {
      const res = await apiPost<{ version?: { version_no?: number | string } }>('/v2/planning/mode-switch', {
        tenant_id: ctx.tenant_id,
        factory_code: ctx.factory_code,
        item_code: modeItem,
        plan_mode: target,
        change_summary: `v2 执行面一键切换 ${modeItem} ${current}→${target}`,
      });
      pushToast('ok', `${modeItem} 已切换为 ${target}（控制面版本 v${res?.version?.version_no ?? '-'}）`);
      setResult(null);
      setExceptionSnapshotId('');
      setBaselineSnapshotId('');
      await loadContext();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '计划模式切换失败');
    } finally {
      setModeBusy(false);
    }
  };

  const handleExceptionSubmit = async (payload: Record<string, unknown>) => {
    setExceptionBusy(true);
    try {
      const data = await apiPost<V2ExceptionResult>('/v2/planning/exception', payload);
      setResult(data);
      setLastPayload(payload);
      setSelectedPlan(data.recommended_plan || 'C');
      setExceptionSnapshotId('');
      setModalType(null);
      setAiModalOpen(false);
      pushToast('ok', '三方案已生成：已按交期、成本换型与平衡目标完成确定性求解');
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '异常方案生成失败');
    } finally {
      setExceptionBusy(false);
    }
  };

  const selectPlan = (label: 'A' | 'B' | 'C') => {
    setSelectedPlan(label);
    setExceptionSnapshotId('');
  };

  const handleConfirmBaseline = async () => {
    if (!ctx) return;
    setBaselineConfirmBusy(true);
    try {
      const res = await apiPost<V2SnapshotConfirmResult>('/v2/planning/confirm', {
        tenant_id: ctx.tenant_id,
        factory_code: ctx.factory_code,
        plan_type: 'BASELINE',
      });
      setBaselineSnapshotId(res.snapshot_id);
      pushToast('ok', `标准基线已锁定快照 ${res.snapshot_id}（${res.work_order_count} 张工单）`);
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '基线快照锁定失败');
    } finally {
      setBaselineConfirmBusy(false);
    }
  };

  const handleExportBaselineSnapshot = async () => {
    if (!baselineSnapshotId) return;
    setBaselineExportBusy(true);
    try {
      const pkg = await apiGet<V2WorkOrderPackage>(
        `/v2/planning/snapshots/${encodeURIComponent(baselineSnapshotId)}/export`,
        undefined,
        { noCache: true },
      );
      downloadJsonPackage(pkg, `SCM_v2_标准工单包_基线_${baselineSnapshotId}.json`);
      pushToast('ok', `基线锁定快照已原样导出（${pkg.work_order_count ?? 0} 张工单，不重跑求解器）`);
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '基线快照导出失败');
    } finally {
      setBaselineExportBusy(false);
    }
  };

  const handleConfirmException = async () => {
    if (!result || !lastPayload || !ctx) return;
    setExceptionConfirmBusy(true);
    try {
      const res = await apiPost<V2SnapshotConfirmResult>('/v2/planning/confirm', {
        ...lastPayload,
        tenant_id: ctx.tenant_id,
        factory_code: ctx.factory_code,
        plan_type: 'EXCEPTION',
        plan_label: selectedPlan,
      });
      setExceptionSnapshotId(res.snapshot_id);
      pushToast('ok', `方案 ${selectedPlan} 已锁定快照 ${res.snapshot_id}`);
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '方案快照锁定失败');
    } finally {
      setExceptionConfirmBusy(false);
    }
  };

  const handleExport = async () => {
    if (!result || !lastPayload) return;
    setExportBusy(true);
    try {
      let pkg: V2WorkOrderPackage;
      if (exceptionSnapshotId) {
        pkg = await apiGet<V2WorkOrderPackage>(
          `/v2/planning/snapshots/${encodeURIComponent(exceptionSnapshotId)}/export`,
          undefined,
          { noCache: true },
        );
      } else {
        pkg = await apiPost<V2WorkOrderPackage>('/v2/planning/exception/export', {
          ...lastPayload,
          plan_label: selectedPlan,
        });
      }
      downloadJsonPackage(pkg, `SCM_v2_标准工单包_方案${selectedPlan}.json`);
      pushToast('ok', `方案 ${selectedPlan} 标准可执行工单包已导出（${pkg.work_order_count ?? 0} 张工单）`);
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '工单包导出失败');
    } finally {
      setExportBusy(false);
    }
  };

  const kpi = ctx?.baseline_kpi;
  const dictionary = ctx?.dictionary || [];
  const selectedPlanData = result?.plans?.[selectedPlan];
  const unitLabel = aggregateUnit(ctx);
  const resultUnit = unitForItem(ctx, result?.parsed_event?.item_code);
  const eventLabel = result ? (ctx?.exception_templates.find((t) => t.event_type === result.event_type)?.label || EXCEPTION_LABEL[result.event_type] || result.event_type) : '';

  return (
    <div className="v2-page" data-testid="v2-workbench">
      <div className="v2-topbar">
        <div className="v2-brand">
          <span className="v2-brand-mark">S2</span>
          <div>
            <div className="v2-brand-title">SCM v2 智能计划执行台</div>
            <div className="v2-brand-sub">{scope ? `账套 ${scope.tenantId} · 工厂 ${scope.factoryCode}` : '账套未配置'}{ctx ? ` · 计划期 ${ctx.window.plan_start} ~ ${ctx.window.plan_end}` : ''}</div>
          </div>
        </div>
        <div className="v2-topbar-right">
          {scopeOptions.length > 1 && scope && (
            <select
              className="v2-select v2-scope-select"
              aria-label="切换账套与工厂"
              value={String(Math.max(0, scopeOptions.findIndex((o) => o.tenant_id === scope.tenantId && o.factory_code === scope.factoryCode)))}
              onChange={(e) => {
                const picked = scopeOptions[Number(e.target.value)];
                if (!picked) return;
                const next = { tenantId: picked.tenant_id, factoryCode: picked.factory_code };
                rememberV2Scope(next);
                setResult(null);
                setSelectedPlan('C');
                setScope(next);
              }}
              data-testid="v2-scope-select"
            >
              {scopeOptions.map((o, idx) => (
                <option key={`${idx}-${o.tenant_id}-${o.factory_code}`} value={String(idx)}>
                  {o.label || `${o.tenant_id} / ${o.factory_code}`}
                </option>
              ))}
            </select>
          )}
          <span className="v2-user-chip">{currentUser?.role || '访客'}{isAuthenticated ? '' : ' · 只读'}</span>
          <Link to="/v2/config" className="v2-link-btn" data-testid="v2-config-link">配置中心 →</Link>
        </div>
      </div>

      {scopeLoading && <div className="v2-state-card">正在读取可用账套与工厂…</div>}
      {!scopeLoading && loading && <div className="v2-state-card">正在读取计划上下文…</div>}
      {!scopeLoading && !loading && error && (
        <div className="v2-state-card is-error">
          <strong>{scope ? '计划上下文加载失败' : '可用账套与工厂加载失败'}</strong>
          <span>{error}</span>
          <button type="button" className="v2-btn v2-btn-primary" onClick={() => void (scope ? loadContext() : initScope())}>重试</button>        </div>
      )}
      {!scopeLoading && !loading && !error && !scope && (
        <div className="v2-empty-stage">
          <div className="v2-empty-card" data-testid="v2-empty-scope">
            <span className="v2-eyebrow">尚未配置</span>
            <h2>当前没有可用的租户 / 工厂计划范围</h2>
            <p>后端没有发现已配置的租户、工厂与基线工单。请先在配置中心完成基础配置或导入基线排程工单，或检查数仓连接（SCM_DATA_SOURCE）后重试；页面不会自动填充任何演示账套。</p>
            <div className="v2-empty-steps">
              <button type="button" className="v2-btn v2-btn-primary" onClick={() => void initScope()}>重新检查</button>
              <Link to="/v2/config" className="v2-link-btn">前往配置中心</Link>
            </div>
          </div>
        </div>
      )}

      {!scopeLoading && !loading && !error && scope && ctx && ctx.data_available === false && (
        <div className="v2-empty-stage">
          <div className="v2-empty-card" data-testid="v2-no-data-context">
            <span className="v2-eyebrow">暂无业务数据</span>
            <h2>当前租户 / 工厂暂无可排程事实数据</h2>
            <p>{ctx.message || '数仓事实表为空且未配置基线工单，无法生成三方案或试算指标；请先导入事实数据或基线工单后重试。'}</p>
            <div className="v2-empty-steps">
              <button type="button" className="v2-btn v2-btn-primary" onClick={() => void loadContext()}>重新读取</button>
              <Link to="/v2/config" className="v2-link-btn">前往配置中心</Link>
            </div>
          </div>
        </div>
      )}

      {!scopeLoading && !loading && !error && scope && ctx && ctx.data_available !== false && (
        <>
          <section className="v2-actionbar" aria-label="计划执行操作入口">
            <ModeSwitchBar ctx={ctx} item={modeItem} setItem={setModeItem} busy={modeBusy} onSwitch={(m) => void handleModeSwitch(m)} />
            <div className="v2-exception-group">
              <div className="v2-exception-group-head">
                <span className="v2-eyebrow">异常触发</span>
                <button type="button" className="v2-ai-entry-btn" onClick={() => setAiModalOpen(true)} data-testid="v2-open-ai-exception">
                  一句话录入异常
                </button>
              </div>
              <div className="v2-exception-buttons">
                {ctx.exception_templates.map((tpl) => (
                  <button
                    key={tpl.event_type}
                    type="button"
                    className="v2-exception-btn"
                    title={tpl.hint}
                    onClick={() => setModalType(tpl.event_type)}
                    data-testid={`v2-trigger-${tpl.event_type}`}
                  >
                    <span className="v2-exception-dot" aria-hidden="true" />
                    {tpl.label}
                  </button>
                ))}
              </div>
            </div>
          </section>

          {kpi && (
            <section className="v2-baseline-strip" aria-label="当前基线指标">
              <div className="v2-baseline-title">
                <span className="v2-eyebrow">当前基线</span>
                <span className="v2-baseline-sub">{ctx.baseline_work_order_count} 张工单 · 已通过守恒与产能校验</span>
              </div>
              <div className="v2-baseline-kpis">
                <div className="v2-baseline-kpi">
                  <DictTip termCode="otif_rate" dictionary={dictionary} label="订单满足率" />
                  <strong>{fmtPct(kpi.otif_rate)}</strong>
                </div>
                <div className="v2-baseline-kpi">
                  <DictTip termCode="inventory_dos_days" dictionary={dictionary} label="库存天数" />
                  <strong>{fmtNum(kpi.inventory_dos_total, 2)} 天</strong>
                </div>
                <div className="v2-baseline-kpi">
                  <span className="v2-kpi-label">换型</span>
                  <strong>{fmtInt(kpi.changeover_count)} 次 / {fmtInt(kpi.changeover_minutes)} 分</strong>
                </div>
                <div className="v2-baseline-kpi">
                  <DictTip termCode="usable_available_qty" dictionary={dictionary} label="期末成品库存" />
                  <strong>{fmtInt(kpi.ending_fg_inventory)} {unitLabel}</strong>
                </div>
              </div>
            </section>
          )}

          <section className="v2-baseline-lockbar" aria-label="标准排程确认与锁定导出">
            <div>
              <span className="v2-eyebrow">主线一 · 标准四阶段与基线锁定</span>
              <div className="v2-export-sub">确认本次排程后锁定不可变快照，ERP/MES 标准工单包按锁定快照原样导出，不再重跑求解器。</div>
              {baselineSnapshotId && <div className="v2-snapshot-chip" data-testid="v2-baseline-snapshot-id">已锁定快照：{baselineSnapshotId}</div>}
            </div>
            <div className="v2-baseline-actions">
              <button type="button" className="v2-btn v2-btn-ghost" onClick={() => void handleConfirmBaseline()} disabled={baselineConfirmBusy} data-testid="v2-baseline-confirm">
                {baselineConfirmBusy ? '锁定中…' : '确认本次排程并锁定快照'}
              </button>
              <button type="button" className="v2-btn v2-btn-primary" onClick={() => void handleExportBaselineSnapshot()} disabled={!baselineSnapshotId || baselineExportBusy} data-testid="v2-baseline-export">
                {baselineExportBusy ? '导出中…' : '一键导出标准工单包（ERP/MES）'}
              </button>
            </div>
          </section>

          <StagesPanel
            stages={stages}
            loading={stageLoading}
            error={stageError}
            tab={stageTab}
            setTab={setStageTab}
            dictionary={dictionary}
          />

          {!result && (
            <section className="v2-empty-stage">
              <div className="v2-empty-card">
                <span className="v2-eyebrow">异常决策</span>
                <h2>选择一个异常事件，立即得到三套可执行方案</h2>
                <p>点击顶部「紧急插单 / 产线停机缺人 / 来料质检不合格」，系统将用确定性引擎重排计划，并给出保交期、控成本换型、平衡推荐三套方案与白话决策简报。</p>
                <div className="v2-empty-steps">
                  <span>1. 触发异常</span>
                  <span>2. 对比 A / B / C 三方案</span>
                  <span>3. 四段式简报确认</span>
                  <span>4. 一键导出标准工单包</span>
                </div>
              </div>
            </section>
          )}

          {result && (
            <>
              <section className="v2-result-head">
                <div>
                  <span className="v2-eyebrow">异常决策 · 三方案对比</span>
                  <h2>{eventLabel} · 方案对比</h2>
                </div>
                <span className="v2-event-chip" data-testid="v2-event-summary">
                  {result.parsed_event?.item_code ? `${result.parsed_event.item_code} · ` : ''}
                  {result.parsed_event?.line_code ? `${result.parsed_event.line_code} · ` : ''}
                  {result.parsed_event?.affected_qty != null ? `${fmtInt(result.parsed_event.affected_qty)} ${resultUnit} · ` : ''}
                  {result.parsed_event?.due_date ? `交期 ${result.parsed_event.due_date}` : ''}
                  {result.event_type === 'LINE_OUTAGE' && (result.disruption_mode === 'DERATING' || result.parsed_event?.disruption_mode === 'DERATING')
                    ? `降载 ${Math.round(Number(result.capacity_ratio ?? result.parsed_event?.capacity_ratio ?? 0.5) * 100)}%`
                    : ''}
                  {result.event_type === 'LINE_OUTAGE' && result.outage_window_output_and_load === 0 && result.disruption_mode !== 'DERATING' ? '停机窗口零产出' : ''}
                  {result.event_type === 'RM_QC_REJECT' && result.pre_replan_blocked ? `重排前缺口 ${result.pre_replan_blocked.shortage_kg}kg` : ''}
                  {result.event_type === 'RM_QC_REJECT' && result.status === 'ABSORBED' ? ' · 缺口已吸收' : ''}
                </span>
              </section>

              <section className="v2-plan-grid" aria-label="三方案对比卡">
                {PLAN_ORDER.map((label) => result.plans[label] && (
                  <PlanCard
                    key={label}
                    plan={result.plans[label]}
                    selected={selectedPlan === label}
                    recommended={result.recommended_plan === label}
                    dictionary={dictionary}
                    baselineKpi={kpi ?? null}
                    unitLabel={unitLabel}
                    onSelect={() => selectPlan(label)}
                  />
                ))}
              </section>

              <section className="v2-brief-panel" aria-label="四段式白话决策简报">
                <div className="v2-brief-head">
                  <div>
                    <span className="v2-eyebrow">四段式白话决策简报</span>
                    <h3>方案 {selectedPlan} · {selectedPlanData?.name || ''}</h3>
                  </div>
                  <div className="v2-brief-tabs" role="tablist" aria-label="切换方案简报">
                    {PLAN_ORDER.map((label) => (
                      <button
                        key={label}
                        type="button"
                        role="tab"
                        aria-selected={selectedPlan === label}
                        className={`v2-brief-tab ${selectedPlan === label ? 'is-active' : ''}`}
                        onClick={() => selectPlan(label)}
                        data-testid={`v2-brief-tab-${label}`}
                      >
                        方案 {label}
                      </button>
                    ))}
                  </div>
                </div>
                {selectedPlanData && (
                  <div className="v2-brief-grid">
                    <div className="v2-brief-block" data-testid="v2-brief-changed">
                      <span className="v2-brief-num">①</span>
                      <div><strong>改动了什么</strong><p>{selectedPlanData.brief.changed}</p></div>
                    </div>
                    <div className="v2-brief-block" data-testid="v2-brief-before-after">
                      <span className="v2-brief-num">②</span>
                      <div><strong>前后变化</strong><p>{selectedPlanData.brief.before_after}</p></div>
                    </div>
                    <div className="v2-brief-block" data-testid="v2-brief-impact">
                      <span className="v2-brief-num">③</span>
                      <div><strong>造成什么影响</strong><p>{selectedPlanData.brief.impact}</p></div>
                    </div>
                    <div className="v2-brief-block" data-testid="v2-brief-why">
                      <span className="v2-brief-num">④</span>
                      <div><strong>为什么这么改动</strong><p>{selectedPlanData.brief.why}</p></div>
                    </div>
                  </div>
                )}
              </section>

              <section className="v2-export-bar" aria-label="标准可执行工单包导出">
                <div>
                  <span className="v2-eyebrow">标准可执行工单包</span>
                  <div className="v2-export-title">方案 {selectedPlan} · {selectedPlanData?.name}</div>
                  <div className="v2-export-sub">
                    含 {selectedPlanData?.work_order_package?.work_order_count ?? 0} 张工单 · 硬约束 {selectedPlanData?.hard_constraints === 'OK' ? '通过' : '未通过'} · 仅输出标准包，不直写外部系统
                  </div>
                  {exceptionSnapshotId && (
                    <div className="v2-snapshot-chip" data-testid="v2-exception-snapshot-id">已锁定快照：{exceptionSnapshotId}</div>
                  )}
                  {selectedPlanData && Number(selectedPlanData.unscheduled_qty || 0) > 0 && (
                    <div className="v2-form-error" data-testid="v2-partial-suggestions">
                      部分满足：未排缺口 {fmtInt(selectedPlanData.unscheduled_qty)} {unitLabel}；
                      建议：{(selectedPlanData.scheduling_suggestions || []).join('；') || '评估跨线补产或加班'}
                    </div>
                  )}
                </div>
                <div className="v2-baseline-actions">
                  <button
                    type="button"
                    className="v2-btn v2-btn-ghost"
                    onClick={() => void handleConfirmException()}
                    disabled={exceptionConfirmBusy || exportBusy}
                    data-testid="v2-exception-confirm"
                  >
                    {exceptionConfirmBusy ? '锁定中…' : '确认选中方案并锁定快照'}
                  </button>
                  <button
                    type="button"
                    className="v2-btn v2-btn-primary v2-btn-export"
                    onClick={() => void handleExport()}
                    disabled={exportBusy}
                    data-testid="v2-export-package"
                  >
                    {exportBusy ? '导出中…' : '一键导出标准工单包（ERP/MES）'}
                  </button>
                </div>
              </section>
            </>
          )}
        </>
      )}

      {modalType && ctx && (
        <ExceptionDialog
          ctx={ctx}
          eventType={modalType}
          busy={exceptionBusy}
          onClose={() => { if (!exceptionBusy) setModalType(null); }}
          onSubmit={(payload) => void handleExceptionSubmit(payload)}
        />
      )}
      {aiModalOpen && ctx && (
        <AiExceptionDialog
          ctx={ctx}
          busy={exceptionBusy}
          onClose={() => { if (!exceptionBusy) setAiModalOpen(false); }}
          onSubmit={(payload) => void handleExceptionSubmit(payload)}
        />
      )}
    </div>
  );
}
