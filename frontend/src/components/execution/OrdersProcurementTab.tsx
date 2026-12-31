import { useState } from 'react';
import { apiPost, fmtNum } from '../../api/client';
import type { ExecutionLoopOverview } from './executionTypes';

interface Props {
  data: ExecutionLoopOverview;
  onReload: () => void;
  pushToast: (kind: 'ok' | 'err' | 'warn', msg: string) => void;
}

export function OrdersProcurementTab({ data, onReload, pushToast }: Props) {
  const [custName, setCustName] = useState('');
  const [channel, setChannel] = useState('商超');
  const [dueDate, setDueDate] = useState('');
  const [line1Sku, setLine1Sku] = useState(data.skus[0]?.sku_id || 'SKU-1001');
  const [line1Qty, setLine1Qty] = useState(50);
  const [line2Sku, setLine2Sku] = useState(data.skus[1]?.sku_id || 'SKU-1002');
  const [line2Qty, setLine2Qty] = useState(30);
  const [busy, setBusy] = useState('');

  // A2: 真实销售申报
  const [declSku, setDeclSku] = useState(data.skus[0]?.sku_id || 'SKU-1001');
  const [declWeek, setDeclWeek] = useState('2026-12-14');
  const [declQty, setDeclQty] = useState(1200);

  // A4: 供应商与 PO
  const [supName, setSupName] = useState('');
  const [supMat, setSupMat] = useState(data.materials[0]?.material_id || '');
  const [supLt, setSupLt] = useState(5);
  const [poMat, setPoMat] = useState(data.materials[0]?.material_id || '');
  const [poQty, setPoQty] = useState(200);
  const [recvQtyMap, setRecvQtyMap] = useState<Record<string, number>>({});

  async function handleCreateSo() {
    if (!custName.trim()) { pushToast('warn', '请输入客户名称'); return; }
    setBusy('so');
    try {
      const lines = [{ sku_id: line1Sku, qty: line1Qty }];
      if (line2Sku && line2Qty > 0) lines.push({ sku_id: line2Sku, qty: line2Qty });
      const res = await apiPost<{ header_id: string; lines: unknown[] }>('/execution/sales-orders', {
        customer_name: custName.trim(),
        channel,
        due_date: dueDate,
        priority: '高',
        lines,
      });
      pushToast('ok', `已新建多行销售订单 ${res.header_id}（共 ${res.lines.length} 行）`);
      setCustName('');
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '新建订单失败');
    } finally { setBusy(''); }
  }

  async function handleSaveDecl() {
    setBusy('decl');
    try {
      await apiPost('/execution/sales-declarations', { sku_id: declSku, week_start: declWeek, channel: '全渠道', declared_qty: declQty });
      pushToast('ok', `已录入真实销售申报：${declSku} · ${declWeek} = ${declQty}`);
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '录入申报失败');
    } finally { setBusy(''); }
  }

  async function handleSaveSupplier() {
    if (!supName.trim()) { pushToast('warn', '请输入供应商名称'); return; }
    setBusy('sup');
    try {
      await apiPost('/execution/suppliers', { supplier_name: supName.trim(), material_id: supMat, lead_time_days: supLt, moq: 100 });
      pushToast('ok', `已保存供应商 ${supName.trim()} 并同步交期 ${supLt} 天`);
      setSupName('');
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存供应商失败');
    } finally { setBusy(''); }
  }

  async function handleCreatePo() {
    setBusy('po');
    try {
      const res = await apiPost<{ po: { po_id: string }; in_transit_after: number }>('/execution/purchase-orders', { material_id: poMat, ordered_qty: poQty });
      pushToast('ok', `已下发 PO ${res.po.po_id}，在途库存已增至 ${res.in_transit_after}`);
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '下发 PO 失败');
    } finally { setBusy(''); }
  }

  async function handleReceivePo(poId: string, maxRem: number) {
    const rq = recvQtyMap[poId] ?? Math.min(maxRem, 80);
    setBusy(`recv-${poId}`);
    try {
      const res = await apiPost<{ status: string; on_hand_after: number; in_transit_after: number }>(`/execution/purchase-orders/${poId}/receive`, {
        receive_qty: rq,
        qc_passed: true,
      });
      pushToast('ok', `PO ${poId} 收货 ${rq}（${res.status}）· 现货→${res.on_hand_after} / 在途→${res.in_transit_after}`);
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '收货失败');
    } finally { setBusy(''); }
  }

  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1.15fr 1fr', gap: 12 }}>
      <section className="card" style={{ padding: 14 }}>
        <h3 style={{ margin: '0 0 8px', fontSize: 14 }}>A1 · 多行销售订单录入与追踪</h3>
        <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 0.8fr 1fr', gap: 6, marginBottom: 6 }}>
          <input className="text-input" placeholder="客户名称（如 华东联华）" value={custName} onChange={(e) => setCustName(e.target.value)} data-exec-cust-input="1" />
          <select className="text-input" value={channel} onChange={(e) => setChannel(e.target.value)}>
            <option>商超</option><option>电商</option><option>经销商</option><option>大客户直供</option>
          </select>
          <input className="text-input" type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} />
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1.5fr 0.7fr 1.5fr 0.7fr auto', gap: 6, marginBottom: 10 }}>
          <select className="text-input" value={line1Sku} onChange={(e) => setLine1Sku(e.target.value)}>
            {data.skus.map((s) => <option key={s.sku_id} value={s.sku_id}>{s.sku_id} · {s.sku_name}</option>)}
          </select>
          <input className="text-input tnum" type="number" min={1} value={line1Qty} onChange={(e) => setLine1Qty(Number(e.target.value) || 0)} />
          <select className="text-input" value={line2Sku} onChange={(e) => setLine2Sku(e.target.value)}>
            <option value="">（可选第2行）</option>
            {data.skus.map((s) => <option key={s.sku_id} value={s.sku_id}>{s.sku_id} · {s.sku_name}</option>)}
          </select>
          <input className="text-input tnum" type="number" min={0} value={line2Qty} onChange={(e) => setLine2Qty(Number(e.target.value) || 0)} />
          <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'so'} data-exec-create-so="1" onClick={() => void handleCreateSo()}>
            {busy === 'so' ? '提交中…' : '创建多行单'}
          </button>
        </div>

        <div className="tbl-wrap" style={{ maxHeight: 260, overflowY: 'auto' }}>
          <table className="tbl" style={{ fontSize: 11.5 }}>
            <thead><tr><th>订单行号</th><th>客户</th><th>SKU</th><th>数量/已发</th><th>交期</th><th>状态</th></tr></thead>
            <tbody>
              {data.sales_orders.slice(0, 20).map((o) => (
                <tr key={o.order_id}>
                  <td className="tnum"><strong>{o.order_id}</strong></td>
                  <td>{o.customer}</td>
                  <td>{o.sku_id}</td>
                  <td className="tnum">{fmtNum(o.qty, 0)} / {fmtNum(o.shipped_qty, 0)} {o.unit}</td>
                  <td className="tnum">{o.due_date}</td>
                  <td><span className={`pill ${o.status === '已发货' ? 'pill-ok' : o.status === '已取消' ? 'pill-neutral' : 'pill-info'}`}>{o.status}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px solid #e2e8f0' }}>
          <h4 style={{ margin: '0 0 6px', fontSize: 13 }}>A2 · 真实销售申报录入（无录入则显示空，不派生 ×1.02）</h4>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <select className="text-input" style={{ width: 170 }} value={declSku} onChange={(e) => setDeclSku(e.target.value)}>
              {data.skus.map((s) => <option key={s.sku_id} value={s.sku_id}>{s.sku_id} · {s.sku_name}</option>)}
            </select>
            <input className="text-input" style={{ width: 135 }} type="date" value={declWeek} onChange={(e) => setDeclWeek(e.target.value)} />
            <input className="text-input tnum" style={{ width: 100 }} type="number" min={0} value={declQty} onChange={(e) => setDeclQty(Number(e.target.value) || 0)} />
            <button type="button" className="btn btn-sm" disabled={busy === 'decl'} onClick={() => void handleSaveDecl()}>提交申报</button>
            <span className="muted" style={{ fontSize: 11.5, alignSelf: 'center' }}>已录真实申报 {data.sales_declarations.length} 条</span>
          </div>
        </div>
      </section>

      <section className="card" style={{ padding: 14 }}>
        <h3 style={{ margin: '0 0 8px', fontSize: 14 }}>A4 · 供应商主数据（联动 MRP 交期）</h3>
        <div style={{ display: 'grid', gridTemplateColumns: '1.1fr 1.2fr 0.6fr auto', gap: 6, marginBottom: 10 }}>
          <input className="text-input" placeholder="供应商名" value={supName} onChange={(e) => setSupName(e.target.value)} />
          <select className="text-input" value={supMat} onChange={(e) => setSupMat(e.target.value)}>
            {data.materials.map((m) => <option key={m.material_id} value={m.material_id}>{m.material_id} · {m.material_name}</option>)}
          </select>
          <input className="text-input tnum" type="number" min={1} title="交期天数" value={supLt} onChange={(e) => setSupLt(Number(e.target.value) || 7)} />
          <button type="button" className="btn btn-sm" disabled={busy === 'sup'} onClick={() => void handleSaveSupplier()}>保存</button>
        </div>

        <h3 style={{ margin: '10px 0 8px', fontSize: 14 }}>A3 · 采购订单 (PO) 下发与部分收货入库</h3>
        <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
          <select className="text-input" style={{ flex: 1 }} value={poMat} onChange={(e) => setPoMat(e.target.value)}>
            {data.materials.map((m) => <option key={m.material_id} value={m.material_id}>{m.material_id} · {m.material_name}（现{m.on_hand}/途{m.in_transit}）</option>)}
          </select>
          <input className="text-input tnum" style={{ width: 90 }} type="number" min={1} value={poQty} onChange={(e) => setPoQty(Number(e.target.value) || 0)} />
          <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'po'} data-exec-create-po="1" onClick={() => void handleCreatePo()}>下发 PO</button>
        </div>
        <div className="tbl-wrap" style={{ maxHeight: 240, overflowY: 'auto' }}>
          <table className="tbl" style={{ fontSize: 11.5 }}>
            <thead><tr><th>PO 号</th><th>物料</th><th>已收/总量</th><th>状态</th><th>部分收货</th></tr></thead>
            <tbody>
              {data.purchase_orders.length === 0 && <tr><td colSpan={5} className="muted" style={{ textAlign: 'center', padding: 14 }}>暂无已下发 PO，请在上方新建</td></tr>}
              {data.purchase_orders.map((po) => {
                const rem = Math.max(0, po.ordered_qty - po.received_qty);
                return (
                  <tr key={po.po_id}>
                    <td className="tnum"><strong>{po.po_id}</strong></td>
                    <td>{po.material_id}</td>
                    <td className="tnum">{po.received_qty} / {po.ordered_qty} {po.unit}</td>
                    <td><span className={`pill ${po.status === '已收齐' ? 'pill-ok' : 'pill-warn'}`}>{po.status}</span></td>
                    <td>
                      {rem > 0 ? (
                        <div style={{ display: 'flex', gap: 4 }}>
                          <input className="text-input tnum" style={{ width: 62, padding: '2px 5px' }} type="number" min={1} max={rem} value={recvQtyMap[po.po_id] ?? Math.min(rem, 80)} onChange={(e) => setRecvQtyMap((p) => ({ ...p, [po.po_id]: Number(e.target.value) || 0 }))} />
                          <button type="button" className="btn btn-xs" disabled={busy === `recv-${po.po_id}`} onClick={() => void handleReceivePo(po.po_id, rem)}>质检入库</button>
                        </div>
                      ) : '—'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
