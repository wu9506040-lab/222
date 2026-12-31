import { createPortal } from 'react-dom';
import { useEffect, useState } from 'react';
import { apiPost, fmtNum } from '../../api/client';
import { useAppContext, useAsOfDate, useUnitConfig } from '../../store/AppContext';

interface CtpFinancialVerdict {
  unit_price: number;
  unit_cost: number;
  order_revenue: number;
  base_gross_profit: number;
  extra_prod_cost: number;
  displaced_penalty: number;
  net_incremental_profit: number;
  earliest_promise_date: string;
  recommendation_code: string;
  recommendation_text: string;
}

interface CtpCompatibleLine {
  line_code: string;
  line_name: string;
  factory_code: string;
  is_primary: boolean;
  effective_rate: number;
  est_hours: number;
}

interface CtpDisplacedOrder {
  mo_id: string;
  sku_name: string;
  orig_due_date: string;
  delay_days: number;
  plan_qty: number;
}

interface CtpResult {
  parsed: {
    sku_id: string;
    sku_name: string;
    main_line: string;
    qty: number;
    unit: string;
    due_date: string;
    customer?: string;
  };
  verdict: string;
  verdict_level: 'green' | 'amber' | 'red';
  financial_verdict?: CtpFinancialVerdict;
  compatible_lines?: CtpCompatibleLine[];
  displaced_orders?: CtpDisplacedOrder[];
  inventory_check: {
    total_on_hand: number;
    near_expiry_excluded: number;
    qa_hold_blocked: number;
    active_soft_pegs_qty: number;
    safety_stock: number;
    free_finished_goods: number;
    from_stock_qty: number;
    need_produce_qty: number;
    can_reserve?: boolean;
  };
  bom_check: {
    is_kitted: boolean;
    shortage_count: number;
    shortages: Array<{
      material_id: string;
      material_name: string;
      required: number;
      available: number;
      gap: number;
      unit: string;
      eta_date: string;
      supplier: string;
    }>;
  };
  reply_script: string;
}

interface CtpEvaluatorModalProps {
  open: boolean;
  onClose: () => void;
  skus: Array<{ sku_id: string; sku_name: string }>;
  onCommitted?: () => void;
  onApplyToUrgent?: (draft: { sku_id: string; qty: number; due_date: string }) => void;
}

export default function CtpEvaluatorModal({ open, onClose, skus, onCommitted, onApplyToUrgent }: CtpEvaluatorModalProps) {
  const { baseUom: _uom } = useUnitConfig();
  const asOfDate = useAsOfDate();
  const { pushToast, currentUser } = useAppContext();

  const defaultDue = (() => {
    const base = asOfDate ? new Date(asOfDate) : new Date();
    base.setDate(base.getDate() + 10);
    return base.toISOString().slice(0, 10);
  })();

  const sellableSkus = skus.filter(
    (s) => !s.sku_id.startsWith('SFG-') && (s as { item_type?: string }).item_type !== 'semi_finished',
  );
  const [skuId, setSkuId] = useState<string>(sellableSkus[0]?.sku_id || '');
  const [qty, setQty] = useState<number>(3000);
  const [dueDate, setDueDate] = useState<string>(defaultDue);
  const [rawText, setRawText] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(false);
  const [reserving, setReserving] = useState<boolean>(false);
  const [result, setResult] = useState<CtpResult | null>(null);

  useEffect(() => {
    if (!open || sellableSkus.length === 0) return;
    if (!sellableSkus.some((s) => s.sku_id === skuId)) {
      setSkuId(sellableSkus[0].sku_id);
    }
  }, [open, skuId, sellableSkus]);

  if (!open) return null;

  async function handleEvaluate() {
    setLoading(true);
    setResult(null);
    try {
      const payload = rawText.trim()
        ? { raw_text: rawText.trim(), sku_id: skuId || undefined, qty: qty > 0 ? qty : undefined, due_date: dueDate || undefined }
        : { sku_id: skuId, qty, due_date: dueDate };
      const res = await apiPost<CtpResult>('/aps/urgent/feasibility-check', payload);
      setResult(res);
    } catch (e: unknown) {
      pushToast('err', `CTP 评估失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setLoading(false);
    }
  }

  async function handleReserveStock() {
    if (!result || result.inventory_check.from_stock_qty <= 0) return;
    setReserving(true);
    try {
      await apiPost('/orders/soft-pegs', {
        sku_id: result.parsed.sku_id,
        qty: result.inventory_check.from_stock_qty,
        customer: result.parsed.customer || '急单客户',
        requested_due_date: result.parsed.due_date,
        actor: currentUser?.display_name || '销售计划员',
      });
      pushToast('ok', `已临时预占现货 ${fmtNum(result.inventory_check.from_stock_qty, 0)} ${_uom}（防超卖锁定）`);
      onCommitted?.();
    } catch (e: unknown) {
      pushToast('err', `预占现货失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setReserving(false);
    }
  }

  const fv = result?.financial_verdict;
  const levelBg = result?.verdict_level === 'green' ? '#ecfdf5' : result?.verdict_level === 'amber' ? '#fffbeb' : '#fef2f2';
  const levelColor = result?.verdict_level === 'green' ? '#065f46' : result?.verdict_level === 'amber' ? '#92400e' : '#991b1b';

  return createPortal(
    <div className="modal-backdrop" onClick={onClose} style={{ zIndex: 'var(--z-modal, 1100)' }}>
      <div
        className="modal-card"
        role="dialog"
        aria-modal="true"
        aria-label="急单 CTP 可承诺量与利润穿透评估"
        data-ctp-modal="1"
        onClick={(e) => e.stopPropagation()}
        style={{ width: 'min(760px, 94vw)', maxHeight: '88vh', overflowY: 'auto', padding: 18, background: '#fff', borderRadius: 12 }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <div>
            <h3 style={{ margin: 0, fontSize: 16 }}>⚡ 急单 CTP 可承诺量与利润穿透评估</h3>
            <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
              一次穿透：全网可用现货（剔除临期/待检/预占） → BOM 原料与 ETA → 兼容产线与挤占工单 → 净增贡献利润
            </div>
          </div>
          <button type="button" className="btn btn-xs" style={{ whiteSpace: 'nowrap' }} onClick={onClose}>关闭</button>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr 1.2fr auto', gap: 8, alignItems: 'end', marginBottom: 8 }}>
          <label style={{ fontSize: 12 }}>
            商品 SKU
            <select className="input" style={{ width: '100%', marginTop: 3 }} value={skuId} onChange={(e) => setSkuId(e.target.value)}>
              {sellableSkus.map((s) => (
                <option key={s.sku_id} value={s.sku_id}>{s.sku_id} · {s.sku_name}</option>
              ))}
            </select>
          </label>
          <label style={{ fontSize: 12 }}>
            急单数量 ({_uom})
            <input className="input" type="number" min={1} style={{ width: '100%', marginTop: 3 }} value={qty} onChange={(e) => setQty(Number(e.target.value) || 0)} />
          </label>
          <label style={{ fontSize: 12 }}>
            要求交期
            <input className="input" type="date" style={{ width: '100%', marginTop: 3 }} value={dueDate} onChange={(e) => setDueDate(e.target.value)} />
          </label>
          <button
            type="button"
            className="btn btn-primary"
            data-ctp-run-btn="1"
            disabled={loading || qty <= 0}
            onClick={() => void handleEvaluate()}
          >
            {loading ? '穿透中…' : '立即穿透评估'}
          </button>
        </div>

        <input
          className="input"
          style={{ width: '100%', fontSize: 12, marginBottom: 12 }}
          placeholder="可选：直接粘贴客户微信/邮件急单原话，如「客户急加 3000 件指定品项，5 天内交付」"
          value={rawText}
          onChange={(e) => setRawText(e.target.value)}
        />

        {result && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ padding: '10px 14px', borderRadius: 8, background: levelBg, color: levelColor, border: `1px solid ${levelColor}33` }}>
              <div style={{ fontWeight: 700, fontSize: 14 }}>{result.verdict}</div>
              {fv && <div style={{ fontSize: 12.5, marginTop: 3 }}>{fv.recommendation_text} · 最早可承诺交期 <b>{fv.earliest_promise_date || '待料齐/扩能后重算'}</b></div>}
            </div>

            {fv && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 8 }}>
                <div style={{ padding: 10, borderRadius: 8, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
                  <div className="muted" style={{ fontSize: 11 }}>订单收入</div>
                  <div className="tnum" style={{ fontWeight: 700, fontSize: 15 }}>¥{fmtNum(fv.order_revenue, 0)}</div>
                </div>
                <div style={{ padding: 10, borderRadius: 8, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
                  <div className="muted" style={{ fontSize: 11 }}>订单基础贡献利润</div>
                  <div className="tnum" style={{ fontWeight: 700, fontSize: 15 }}>¥{fmtNum(fv.base_gross_profit, 0)}</div>
                </div>
                <div style={{ padding: 10, borderRadius: 8, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
                  <div className="muted" style={{ fontSize: 11 }}>加班换线 + 挤占罚金</div>
                  <div className="tnum" style={{ fontWeight: 700, fontSize: 15, color: '#b45309' }}>−¥{fmtNum(fv.extra_prod_cost + fv.displaced_penalty, 0)}</div>
                </div>
                <div style={{ padding: 10, borderRadius: 8, background: fv.net_incremental_profit >= 0 ? '#ecfdf5' : '#fef2f2', border: '1px solid #cbd5e1' }}>
                  <div className="muted" style={{ fontSize: 11 }}>净增贡献利润</div>
                  <div className="tnum" style={{ fontWeight: 700, fontSize: 15, color: fv.net_incremental_profit >= 0 ? '#047857' : '#dc2626' }}>
                    ¥{fmtNum(fv.net_incremental_profit, 0)}
                  </div>
                </div>
              </div>
            )}

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
              <div style={{ padding: 10, borderRadius: 8, border: '1px solid #e2e8f0', fontSize: 12 }}>
                <div style={{ fontWeight: 700, marginBottom: 4 }}>① 现货可直发 vs 需新产</div>
                <div>总在库 {fmtNum(result.inventory_check.total_on_hand, 0)} − 临期 {fmtNum(result.inventory_check.near_expiry_excluded, 0)} − 待检 {fmtNum(result.inventory_check.qa_hold_blocked, 0)} − 安全 {fmtNum(result.inventory_check.safety_stock, 0)} − 预占 {fmtNum(result.inventory_check.active_soft_pegs_qty, 0)}</div>
                <div style={{ marginTop: 4 }}>
                  现货直发 <b style={{ color: '#047857' }}>{fmtNum(result.inventory_check.from_stock_qty, 0)} {_uom}</b> · 需新产 <b style={{ color: '#1d4ed8' }}>{fmtNum(result.inventory_check.need_produce_qty, 0)} {_uom}</b>
                </div>
              </div>
              <div style={{ padding: 10, borderRadius: 8, border: '1px solid #e2e8f0', fontSize: 12 }}>
                <div style={{ fontWeight: 700, marginBottom: 4 }}>② 同工艺兼容产线槽位</div>
                {(result.compatible_lines || []).length === 0 ? (
                  <div className="muted">仅主产线可产</div>
                ) : (
                  (result.compatible_lines || []).slice(0, 4).map((cl) => (
                    <div key={cl.line_code} style={{ display: 'flex', justifyContent: 'space-between', padding: '1px 0' }}>
                      <span>{cl.line_name} {cl.is_primary ? '（主）' : '（备）'}</span>
                      <span className="tnum">{cl.effective_rate} {_uom}/h · 约 {cl.est_hours}h</span>
                    </div>
                  ))
                )}
              </div>
            </div>

            {result.bom_check.shortages.length > 0 && (
              <div style={{ padding: 10, borderRadius: 8, background: '#fef2f2', border: '1px solid #fecaca', fontSize: 12 }}>
                <div style={{ fontWeight: 700, color: '#991b1b', marginBottom: 4 }}>③ BOM 原料缺口拦截（{result.bom_check.shortages.length} 项）</div>
                {result.bom_check.shortages.map((s) => (
                  <div key={s.material_id} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 0' }}>
                    <span>{s.material_name}（{s.supplier}）</span>
                    <span className="tnum">缺 <b>{fmtNum(s.gap, 1)} {s.unit}</b> · ETA {s.eta_date}</span>
                  </div>
                ))}
              </div>
            )}

            {(result.displaced_orders || []).length > 0 && (
              <div style={{ padding: 10, borderRadius: 8, background: '#fffbeb', border: '1px solid #fde68a', fontSize: 12 }}>
                <div style={{ fontWeight: 700, color: '#92400e', marginBottom: 4 }}>④ 预计挤占现有工单（{result.displaced_orders?.length} 笔）</div>
                {(result.displaced_orders || []).slice(0, 5).map((d) => (
                  <div key={d.mo_id} style={{ display: 'flex', justifyContent: 'space-between', padding: '1px 0' }}>
                    <span>{d.mo_id} · {d.sku_name}</span>
                    <span className="tnum">原交期 {d.orig_due_date} · 预计顺延 +{d.delay_days} 天</span>
                  </div>
                ))}
              </div>
            )}

            <div style={{ padding: 10, borderRadius: 8, background: '#f8fafc', border: '1px dashed #cbd5e1', fontSize: 12, color: '#334155', display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10 }}>
              <div><b>一键回复销售话术：</b>{result.reply_script}</div>
              <button
                type="button"
                className="btn btn-xs btn-soft"
                style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                data-ctp-copy-script="1"
                onClick={() => {
                  navigator.clipboard?.writeText(result.reply_script)
                    .then(() => pushToast('ok', '已复制回复话术到剪贴板'))
                    .catch(() => pushToast('warn', '浏览器限制剪贴板写入，请手动选中复制'));
                }}
              >
                📋 一键复制话术
              </button>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              {result.inventory_check.from_stock_qty > 0 && (
                <button type="button" className="btn btn-soft" disabled={reserving} onClick={() => void handleReserveStock()}>
                  {reserving ? '预占中…' : `锁定现货预占 (${fmtNum(result.inventory_check.from_stock_qty, 0)} ${_uom})`}
                </button>
              )}
              {onApplyToUrgent && (
                <button
                  type="button"
                  className="btn btn-primary"
                  data-ctp-handoff-btn="1"
                  onClick={() => {
                    onApplyToUrgent({ sku_id: result.parsed.sku_id, qty: result.parsed.qty, due_date: result.parsed.due_date });
                    onClose();
                  }}
                >
                  → 带入急单插队排程
                </button>
              )}
              <button type="button" className={onApplyToUrgent ? 'btn btn-soft' : 'btn btn-primary'} onClick={onClose}>完成</button>
            </div>
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}
