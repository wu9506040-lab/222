import { useState } from 'react';
import { apiPost, fmtNum } from '../../api/client';
import type { InventoryBookResponse } from './executionTypes';

interface Props {
  book: InventoryBookResponse | null;
  onReload: () => void;
  pushToast: (kind: 'ok' | 'err' | 'warn', msg: string) => void;
}

export function InventorySingleBookTab({ book, onReload, pushToast }: Props) {
  const [busySku, setBusySku] = useState('');

  if (!book) return <div className="empty-state">正在加载库存一本账对账表…</div>;

  async function handleReconcile(skuId: string) {
    setBusySku(skuId);
    try {
      const res = await apiPost<{ aligned_on_hand: number }>(`/execution/inventory-book/${skuId}/reconcile`, {});
      pushToast('ok', `${skuId} 成品主账已按分仓合计对齐为 ${res.aligned_on_hand}`);
      onReload();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '对齐失败');
    } finally { setBusySku(''); }
  }

  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1.25fr 1fr', gap: 12 }}>
      <section className="card" style={{ padding: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
          <h3 style={{ margin: 0, fontSize: 14 }}>A9 · 库存一本账四账对账（一致 {book.synced_count} / {book.total_count}）</h3>
        </div>
        <div className="tbl-wrap" style={{ maxHeight: 380, overflowY: 'auto' }}>
          <table className="tbl" style={{ fontSize: 11.5 }}>
            <thead><tr><th>SKU</th><th>分仓合计</th><th>成品主账</th><th>已放行批次</th><th>最大偏差</th><th>状态</th></tr></thead>
            <tbody>
              {book.items.map((it) => (
                <tr key={it.sku_id}>
                  <td><strong>{it.sku_id}</strong><div className="muted">{it.sku_name}</div></td>
                  <td className="tnum">{fmtNum(it.warehouse_total, 0)}</td>
                  <td className="tnum">{fmtNum(it.fg_master, 0)}</td>
                  <td className="tnum">{fmtNum(it.released_batches, 0)}</td>
                  <td className="tnum" style={{ color: it.in_sync ? '#15803d' : '#b45309' }}>{fmtNum(it.max_diff, 1)}</td>
                  <td>
                    {it.in_sync
                      ? <span className="pill pill-ok">一致</span>
                      : <button type="button" className="btn btn-xs" disabled={busySku === it.sku_id} onClick={() => void handleReconcile(it.sku_id)}>按仓对齐</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card" style={{ padding: 14 }}>
        <h3 style={{ margin: '0 0 8px', fontSize: 14 }}>最近库存流水台账（stock_ledger）</h3>
        <div className="tbl-wrap" style={{ maxHeight: 380, overflowY: 'auto' }}>
          <table className="tbl" style={{ fontSize: 11.5 }}>
            <thead><tr><th>类型</th><th>单据/批次</th><th>物料/SKU</th><th>变动量</th><th>时间</th></tr></thead>
            <tbody>
              {book.ledgers.length === 0 && <tr><td colSpan={5} className="muted" style={{ textAlign: 'center', padding: 16 }}>暂无库存流水记录</td></tr>}
              {book.ledgers.map((l) => (
                <tr key={l.ledger_id}>
                  <td>{l.move_type}</td>
                  <td className="tnum">{l.ref_id || l.batch_no}</td>
                  <td>{l.material_id || l.sku_id}</td>
                  <td className="tnum" style={{ color: l.qty >= 0 ? '#15803d' : '#b91c1c' }}>{l.qty >= 0 ? `+${l.qty}` : l.qty}</td>
                  <td className="tnum">{String(l.occurred_at || '').slice(5, 16)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
