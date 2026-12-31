import { useState } from 'react';
import { apiPost, fmtNum } from '../../api/client';
import type { ExecutionLoopOverview } from './executionTypes';

interface Props {
  data: ExecutionLoopOverview;
  onReload: () => void;
  pushToast: (kind: 'ok' | 'err' | 'warn', msg: string) => void;
}

const OFFLINE_KEY = 'smfg_offline_reports_v1';

export function ShopfloorWarehouseTab({ data, onReload, pushToast }: Props) {
  const [scanFilter, setScanFilter] = useState('');
  const [reportQty, setReportQty] = useState(50);
  const [receiptQty, setReceiptQty] = useState(50);
  const [autoRelease, setAutoRelease] = useState(true);
  const [busy, setBusy] = useState('');

  // A24 安灯上报
  const [andonLine, setAndonLine] = useState('L1');
  const [andonType, setAndonType] = useState('设备异常');
  const [andonDesc, setAndonDesc] = useState('');
  const [offlineCount, setOfflineCount] = useState<number>(() => {
    try { return (JSON.parse(localStorage.getItem(OFFLINE_KEY) || '[]') as unknown[]).length; } catch { return 0; }
  });

  const filteredWos = data.work_orders.filter((w) => !scanFilter.trim() || `${w.mo_id} ${w.sku_id} ${w.sku_name}`.toLowerCase().includes(scanFilter.trim().toLowerCase()));
  const openSos = data.sales_orders.filter((o) => o.status !== '已发货' && o.status !== '已取消' && o.qty > o.shipped_qty);

  async function handleReport(moId: string, maxQty: number) {
    const q = Math.max(1, Math.min(maxQty, reportQty));
    setBusy(`rpt-${moId}`);
    try {
      await apiPost('/execution/mes-reports', { mo_id: moId, good_qty: q, scrap_qty: 0, actual_hours: 1.0 });
      pushToast('ok', `工单 ${moId} 报工 +${q} 成功`);
      onReload();
    } catch (e) {
      if (typeof navigator !== 'undefined' && !navigator.onLine) {
        try {
          const prev = JSON.parse(localStorage.getItem(OFFLINE_KEY) || '[]') as unknown[];
          prev.push({ mo_id: moId, good_qty: q, ts: new Date().toISOString() });
          localStorage.setItem(OFFLINE_KEY, JSON.stringify(prev));
          setOfflineCount(prev.length);
          pushToast('warn', '当前离线：报工已暂存本地队列，联网后可一键补传');
        } catch { /* ignore */ }
      } else {
        pushToast('err', e instanceof Error ? e.message : '报工失败');
      }
    } finally { setBusy(''); }
  }

  async function handleFlushOffline() {
    let list: Array<{ mo_id: string; good_qty: number }> = [];
    try { list = JSON.parse(localStorage.getItem(OFFLINE_KEY) || '[]') as Array<{ mo_id: string; good_qty: number }>; } catch { list = []; }
    if (!list.length) return;
    setBusy('flush');
    let okN = 0;
    for (const item of list) {
      try { await apiPost('/execution/mes-reports', { mo_id: item.mo_id, good_qty: item.good_qty }); okN += 1; } catch { /* keep */ }
    }
    localStorage.setItem(OFFLINE_KEY, '[]');
    setOfflineCount(0);
    setBusy('');
    pushToast('ok', `离线补传完成：成功 ${okN} 条`);
    onReload();
  }

  async function handleReceipt(moId: string, pendingQty: number) {
    const q = Math.max(1, Math.min(pendingQty, receiptQty));
    setBusy(`rcp-${moId}`);
    try {
      const res = await apiPost<{ batch_no: string; status: string }>('/execution/receipts', { mo_id: moId, qty: q, auto_release: autoRelease });
      pushToast('ok', `已入库生成批次 ${res.batch_no}（${res.status}）`);
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '入库失败');
    } finally { setBusy(''); }
  }

  async function handleShip(orderId: string, remQty: number) {
    setBusy(`shp-${orderId}`);
    try {
      const res = await apiPost<{ shipment_id?: string }>('/execution/shipments', { order_id: orderId, qty: remQty, refresh_forecast: false });
      pushToast('ok', `订单 ${orderId} 发货成功${res.shipment_id ? `（${res.shipment_id}）` : ''}`);
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '发货失败');
    } finally { setBusy(''); }
  }

  async function handleRetryOutbox(outboxId: string) {
    setBusy(`obx-${outboxId}`);
    try {
      await apiPost(`/execution/outbox/${outboxId}/retry`, {});
      pushToast('ok', `Outbox ${outboxId} 重试下发成功`);
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '重试失败');
    } finally { setBusy(''); }
  }

  async function handleAndon() {
    setBusy('andon');
    try {
      const res = await apiPost<{ andon_id: string }>('/execution/andon', { line_code: andonLine, incident_type: andonType, severity: '高', description: andonDesc || '现场安灯上报' });
      pushToast('ok', `已提交安灯异常 ${res.andon_id}`);
      setAndonDesc('');
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '安灯上报失败');
    } finally { setBusy(''); }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: 12 }}>
        <section className="card" style={{ padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 8, flexWrap: 'wrap' }}>
            <h3 style={{ margin: 0, fontSize: 14 }}>A6/A24 · 车间扫码大按钮报工 &amp; A7 完工入库</h3>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input className="text-input" style={{ width: 140 }} placeholder="扫码/搜工单号" value={scanFilter} onChange={(e) => setScanFilter(e.target.value)} />
              <label style={{ fontSize: 11.5 }}><input type="checkbox" checked={autoRelease} onChange={(e) => setAutoRelease(e.target.checked)} /> 入库即放行</label>
              {offlineCount > 0 && <button type="button" className="btn btn-xs btn-primary" disabled={busy === 'flush'} onClick={() => void handleFlushOffline()}>补传离线({offlineCount})</button>}
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 8, fontSize: 12 }}>
            <span>快捷报工量</span><input className="text-input tnum" style={{ width: 80 }} type="number" min={1} value={reportQty} onChange={(e) => setReportQty(Number(e.target.value) || 1)} />
            <span>快捷入库量</span><input className="text-input tnum" style={{ width: 80 }} type="number" min={1} value={receiptQty} onChange={(e) => setReceiptQty(Number(e.target.value) || 1)} />
          </div>
          <div className="tbl-wrap" style={{ maxHeight: 280, overflowY: 'auto' }}>
            <table className="tbl" style={{ fontSize: 11.5 }}>
              <thead><tr><th>工单</th><th>产线</th><th>待产/已完/已入</th><th>大按钮操作（≥48px）</th></tr></thead>
              <tbody>
                {filteredWos.slice(0, 12).map((w) => {
                  const pendRcpt = Math.max(0, w.completed_qty - w.received_qty);
                  return (
                    <tr key={w.mo_id}>
                      <td><strong>{w.mo_id}</strong><div className="muted">{w.sku_id}</div></td>
                      <td>{w.line_code}</td>
                      <td className="tnum">{fmtNum(w.plan_qty, 0)} / {fmtNum(w.completed_qty, 0)} / {fmtNum(w.received_qty, 0)}</td>
                      <td>
                        <div style={{ display: 'flex', gap: 6 }}>
                          {w.plan_qty > 0 && (
                            <button type="button" className="btn btn-sm btn-primary" style={{ minHeight: 48, minWidth: 74 }} disabled={busy === `rpt-${w.mo_id}`} data-exec-report={w.mo_id} onClick={() => void handleReport(w.mo_id, w.plan_qty)}>报工</button>
                          )}
                          {pendRcpt > 0 && (
                            <button type="button" className="btn btn-sm" style={{ minHeight: 48, minWidth: 74 }} disabled={busy === `rcp-${w.mo_id}`} data-exec-receipt={w.mo_id} onClick={() => void handleReceipt(w.mo_id, pendRcpt)}>入库建批</button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        <section className="card" style={{ padding: 14 }}>
          <h3 style={{ margin: '0 0 8px', fontSize: 14 }}>A8 · 按单 FEFO 发货（真实发货准时率）</h3>
          <div style={{ fontSize: 12, marginBottom: 8, padding: '6px 10px', borderRadius: 6, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
            {data.real_otd.real_shipment_otd_pct == null
              ? `真实发货 OTD：暂无数据（${data.real_otd.notice}）`
              : `真实发货 OTD：${data.real_otd.real_shipment_otd_pct}%（准时 ${data.real_otd.on_time_count} / 已发 ${data.real_otd.shipped_count} 笔）`}
          </div>
          <div className="tbl-wrap" style={{ maxHeight: 200, overflowY: 'auto', marginBottom: 12 }}>
            <table className="tbl" style={{ fontSize: 11.5 }}>
              <thead><tr><th>订单行</th><th>SKU</th><th>待发</th><th>交期</th><th>操作</th></tr></thead>
              <tbody>
                {openSos.slice(0, 10).map((o) => {
                  const rem = Math.max(0, o.qty - o.shipped_qty);
                  return (
                    <tr key={o.order_id}>
                      <td><strong>{o.order_id}</strong></td>
                      <td>{o.sku_id}</td>
                      <td className="tnum">{fmtNum(rem, 0)}</td>
                      <td className="tnum">{o.due_date}</td>
                      <td><button type="button" className="btn btn-xs btn-primary" disabled={busy === `shp-${o.order_id}`} data-exec-ship={o.order_id} onClick={() => void handleShip(o.order_id, rem)}>发货</button></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <h4 style={{ margin: '0 0 6px', fontSize: 13 }}>A24 · 车间安灯异常快速上报</h4>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <select className="text-input" style={{ width: 80 }} value={andonLine} onChange={(e) => setAndonLine(e.target.value)}>
              {['L1', 'L2', 'L3', 'L4', 'L5', 'L6'].map((l) => <option key={l}>{l}</option>)}
            </select>
            <select className="text-input" style={{ width: 100 }} value={andonType} onChange={(e) => setAndonType(e.target.value)}>
              <option>设备异常</option><option>品质告警</option><option>缺料呼叫</option>
            </select>
            <input className="text-input" style={{ flex: 1, minWidth: 120 }} placeholder="现象说明" value={andonDesc} onChange={(e) => setAndonDesc(e.target.value)} />
            <button type="button" className="btn btn-sm" style={{ minHeight: 42 }} disabled={busy === 'andon'} onClick={() => void handleAndon()}>上报安灯</button>
          </div>
          {data.andon_reports.length > 0 && <div className="muted" style={{ fontSize: 11.5, marginTop: 6 }}>最近安灯：{data.andon_reports[0].line_code} · {data.andon_reports[0].incident_type}（{data.andon_reports[0].status}）</div>}
        </section>
      </div>

      <section className="card" style={{ padding: 14 }}>
        <h3 style={{ margin: '0 0 8px', fontSize: 14 }}>A5 · MES Outbox 派工下发与死信重试队列</h3>
        <div className="tbl-wrap">
          <table className="tbl" style={{ fontSize: 11.5 }}>
            <thead><tr><th>Outbox ID</th><th>连接器</th><th>状态</th><th>重试次数</th><th>错误原因</th><th>操作</th></tr></thead>
            <tbody>
              {data.outbox.length === 0 && <tr><td colSpan={6} className="muted" style={{ textAlign: 'center', padding: 12 }}>暂无下发记录</td></tr>}
              {data.outbox.map((ob) => {
                const isDead = ['dead_letter', 'failed', '死信', '失败'].includes((ob.status || '').toLowerCase());
                return (
                  <tr key={ob.outbox_id}>
                    <td className="tnum">{ob.outbox_id}</td>
                    <td>{ob.connector_id}</td>
                    <td><span className={`pill ${isDead ? 'pill-risk' : 'pill-ok'}`}>{ob.status}</span></td>
                    <td className="tnum">{ob.retry_count}</td>
                    <td>{ob.last_error || '—'}</td>
                    <td>{isDead ? <button type="button" className="btn btn-xs btn-primary" disabled={busy === `obx-${ob.outbox_id}`} onClick={() => void handleRetryOutbox(ob.outbox_id)}>重试下发</button> : '—'}</td>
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
