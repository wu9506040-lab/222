import React, { useState } from 'react';
import { apiDelete, apiPost } from '../../api/client';
import type {
  BatchGenealogyRow,
  BomVersionGroup,
  CustomerBatchLockRow,
  CustomerRow,
  PoHeaderRow,
} from './mfgModelingTypes';

interface MsgSetter {
  onMsg: (msg: string) => void;
  onReload: () => Promise<void>;
}

// ── M13: 客户主数据 + 多行 PO 头行 + SKU 级 MOQ / 整箱校验 + 分批交付 ─────────
export const M13CustomerPoTab: React.FC<
  MsgSetter & { customers: CustomerRow[]; purchaseOrders: PoHeaderRow[] }
> = ({ customers, purchaseOrders, onMsg, onReload }) => {
  const [custCode, setCustCode] = useState(customers[0]?.customer_code || 'CUST-YH');
  const [sku1, setSku1] = useState('SKU-1004');
  const [qty1, setQty1] = useState('240');
  const [sku2, setSku2] = useState('SKU-1001');
  const [qty2, setQty2] = useState('180');
  const [autoRound, setAutoRound] = useState(false);
  const [busy, setBusy] = useState(false);

  const handleCreatePo = async () => {
    setBusy(true);
    try {
      const res = await apiPost<{ header_id: string; lines: Array<{ order_id: string }> }>('/mfg-modeling/po', {
        customer_code: custCode,
        due_date: '2026-12-16',
        priority: '高',
        auto_round_carton: autoRound,
        notes: '配置中心多行 PO 演示建单',
        lines: [
          { sku_id: sku1, qty: Number(qty1) || 0, split_batches: 2 },
          { sku_id: sku2, qty: Number(qty2) || 0, split_batches: 1 },
        ],
      });
      onMsg(`多行 PO ${res.header_id} 创建成功（共 ${res.lines.length} 行，通过 MOQ/整箱校验并生成分批交付计划）`);
      await onReload();
    } catch (e) {
      onMsg(`建单校验拦截：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleDeliver = async (orderId: string, remQty: number) => {
    setBusy(true);
    try {
      const ship = Math.max(10, Math.round(remQty * 0.5));
      const res = await apiPost<{ order_id: string; shipped_qty: number; status: string }>(
        `/mfg-modeling/po/${encodeURIComponent(orderId)}/deliver`,
        { ship_qty: ship, notes: '分批齐套发运登记' }
      );
      onMsg(`订单行 ${res.order_id} 已登记发运，累计已发 ${res.shipped_qty}（状态：${res.status}）`);
      await onReload();
    } catch (e) {
      onMsg(`分批交付登记失败：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-w4a-panel="m13">
      <div className="v3-card" style={{ padding: 14 }}>
        <strong style={{ fontSize: 13 }}>新建多行客户 PO（强校验 SKU 级 MOQ 与整箱倍数，支持自动向上取整与分批交付）</strong>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginTop: 10 }}>
          <select value={custCode} onChange={(e) => setCustCode(e.target.value)}>
            {customers.map((c) => (
              <option key={c.customer_code} value={c.customer_code}>
                {c.customer_code} · {c.customer_name} ({c.tier})
              </option>
            ))}
          </select>
          <span style={{ fontSize: 12 }}>行1:</span>
          <input value={sku1} onChange={(e) => setSku1(e.target.value)} style={{ width: 88, padding: '4px 6px' }} />
          <input type="number" value={qty1} onChange={(e) => setQty1(e.target.value)} style={{ width: 72, padding: '4px 6px' }} />
          <span style={{ fontSize: 12 }}>行2:</span>
          <input value={sku2} onChange={(e) => setSku2(e.target.value)} style={{ width: 88, padding: '4px 6px' }} />
          <input type="number" value={qty2} onChange={(e) => setQty2(e.target.value)} style={{ width: 72, padding: '4px 6px' }} />
          <label style={{ fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <input type="checkbox" checked={autoRound} onChange={(e) => setAutoRound(e.target.checked)} />
            不足 MOQ/非整箱自动取整
          </label>
          <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={handleCreatePo}>
            校验并创建多行 PO
          </button>
        </div>
      </div>

      <div className="v3-card" style={{ padding: 14 }}>
        <strong style={{ fontSize: 13 }}>多行 PO 头行与分批交付台账（{purchaseOrders.length} 张 PO 头）</strong>
        {purchaseOrders.slice(0, 4).map((po) => (
          <div key={po.header_id} style={{ marginTop: 10, padding: 10, border: '1px solid #e2e8f0', borderRadius: 6 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 6 }}>
              <span>
                <b>{po.header_id}</b> · {po.customer_name}（{po.channel}）· 交期 {po.due_date}
              </span>
              <span>
                共 {po.line_count} 行 · 已发 {po.total_shipped_qty} / {po.total_qty} · 状态：<b>{po.status}</b>
              </span>
            </div>
            <table className="v3-table">
              <thead>
                <tr><th>订单行</th><th>SKU</th><th>数量 / MOQ / 整箱</th><th>已发 / 待发</th><th>分批计划</th><th>操作</th></tr>
              </thead>
              <tbody>
                {po.lines.map((ln) => (
                  <tr key={ln.order_id}>
                    <td>{ln.order_id}</td>
                    <td>{ln.sku_id} · {ln.sku_name}</td>
                    <td>{ln.qty} / {ln.moq_qty} / ×{ln.order_multiple_qty}</td>
                    <td>{ln.shipped_qty} / <b>{ln.remaining_qty}</b></td>
                    <td style={{ fontSize: 11 }}>
                      {ln.deliveries.length > 0
                        ? ln.deliveries.map((d) => `批${d.batch_seq}:${d.shipped_qty}/${d.planned_qty}(${d.status})`).join('；')
                        : '单批整发'}
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        disabled={busy || ln.remaining_qty <= 0}
                        onClick={() => handleDeliver(ln.order_id, ln.remaining_qty)}
                      >
                        分批发运
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </div>

      <div className="v3-card" style={{ padding: 14 }}>
        <strong style={{ fontSize: 13 }}>客户主数据（{customers.length} 家）</strong>
        <table className="v3-table" style={{ marginTop: 8 }}>
          <thead>
            <tr><th>客户编码</th><th>客户名称</th><th>渠道</th><th>等级</th><th>授信额度</th><th>账期</th></tr>
          </thead>
          <tbody>
            {customers.map((c) => (
              <tr key={c.customer_code}>
                <td>{c.customer_code}</td>
                <td><b>{c.customer_name}</b></td>
                <td>{c.channel}</td>
                <td>{c.tier}</td>
                <td>¥{c.credit_limit_yuan.toLocaleString()}</td>
                <td>{c.payment_terms_days} 天</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

// ── M14: BOM 版本生效日（在制指向旧版）+ 批次谱系 + 客户指定批锁定 ──────────
export const M14BomTraceTab: React.FC<
  MsgSetter & {
    bomVersions: BomVersionGroup[];
    moBindings: Array<{
      mo_id: string;
      sku_id: string;
      line_code: string;
      plan_qty: number;
      due_date: string;
      is_frozen: number;
      bom_version_locked: string;
    }>;
    genealogy: BatchGenealogyRow[];
    batchLocks: CustomerBatchLockRow[];
    onSearchTrace: (q: string) => Promise<void>;
  }
> = ({ bomVersions, moBindings, genealogy, batchLocks, onMsg, onReload, onSearchTrace }) => {
  const [traceQ, setTraceQ] = useState('');
  const [newVer, setNewVer] = useState('V2.1');
  const [effDate, setEffDate] = useState('2026-12-15');
  const [busy, setBusy] = useState(false);

  const handlePublishBom = async () => {
    setBusy(true);
    try {
      const res = await apiPost<{ new_version: string; kept_old_version_mos: number; switched_new_version_mos: number }>(
        '/mfg-modeling/bom-versions',
        {
          sku_id: 'SKU-1004',
          new_version: newVer,
          effective_from: effDate,
          usage_multiplier: 1.02,
          notes: `${newVer} 新配方生效，在制/冻结工单自动锁定旧版`,
        }
      );
      onMsg(`BOM ${res.new_version} 已发布（保留 ${res.kept_old_version_mos} 张在制旧版工单，切换 ${res.switched_new_version_mos} 张未来新单）`);
      await onReload();
    } catch (e) {
      onMsg(`发布 BOM 版本失败：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleReleaseLock = async (lockId: string) => {
    setBusy(true);
    try {
      await apiDelete(`/mfg-modeling/batch-locks/${encodeURIComponent(lockId)}`);
      onMsg(`已释放客户指定批锁定 ${lockId}`);
      await onReload();
    } catch (e) {
      onMsg(`释放锁批失败：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-w4a-panel="m14">
      <div className="v3-card" style={{ padding: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <strong>SKU-1004 BOM 版本生效日（在制/冻结工单锁定旧版，新单自动切换新版）</strong>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <input value={newVer} onChange={(e) => setNewVer(e.target.value)} style={{ width: 68, padding: '4px 6px' }} />
            <input type="date" value={effDate} onChange={(e) => setEffDate(e.target.value)} style={{ padding: '4px 6px' }} />
            <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={handlePublishBom}>
              发布新 BOM 版本
            </button>
          </div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 10, marginTop: 10 }}>
          {bomVersions.map((v) => (
            <div key={v.bom_version} style={{ padding: 10, border: '1px solid #e2e8f0', borderRadius: 6, background: '#f8fafc' }}>
              <div style={{ fontSize: 13, fontWeight: 700 }}>
                版本 {v.bom_version} · 生效期 {v.effective_from} ~ {v.effective_to}
              </div>
              <div style={{ fontSize: 11, color: '#64748b', marginBottom: 6 }}>{v.notes}</div>
              {v.items.slice(0, 4).map((it) => (
                <div key={it.material_id} style={{ fontSize: 12 }}>
                  • {it.material_name} ({it.material_id})：{it.usage_per_unit} {it.unit}/箱
                </div>
              ))}
            </div>
          ))}
        </div>
        <table className="v3-table" style={{ marginTop: 10 }}>
          <thead>
            <tr><th>工单号</th><th>产线</th><th>计划量</th><th>交期</th><th>冻结/在制</th><th>锁定 BOM 版本</th></tr>
          </thead>
          <tbody>
            {moBindings.map((m) => (
              <tr key={m.mo_id}>
                <td>{m.mo_id}</td>
                <td>{m.line_code}</td>
                <td>{m.plan_qty}</td>
                <td>{m.due_date}</td>
                <td>{m.is_frozen ? '🔒 冻结/在制（保旧版）' : '弹性新单'}</td>
                <td><b>{m.bom_version_locked}</b></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="v3-card" style={{ padding: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 8 }}>
          <strong style={{ fontSize: 13 }}>成品 ↔ 工单 ↔ 原料批次正反向谱系追溯（{genealogy.length} 条谱系链）</strong>
          <div style={{ display: 'flex', gap: 6 }}>
            <input
              value={traceQ}
              onChange={(e) => setTraceQ(e.target.value)}
              placeholder="输入成品批号 / 原料批号 / 工单号"
              style={{ width: 220, padding: '4px 8px' }}
            />
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => onSearchTrace(traceQ)}>追溯查询</button>
          </div>
        </div>
        <table className="v3-table">
          <thead>
            <tr><th>成品批号</th><th>成品 SKU</th><th>生产工单</th><th>投料原料</th><th>原料批号</th><th>消耗量</th></tr>
          </thead>
          <tbody>
            {genealogy.slice(0, 8).map((g) => (
              <tr key={g.id}>
                <td><b>{g.fg_batch_no}</b></td>
                <td>{g.fg_sku_id}</td>
                <td>{g.mo_id}</td>
                <td>{g.material_name} ({g.material_id})</td>
                <td>{g.material_lot_no}</td>
                <td>{g.consumed_qty} {g.unit}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="v3-card" style={{ padding: 14 }}>
        <strong style={{ fontSize: 13 }}>客户指定批锁定（{batchLocks.length} 条）</strong>
        <table className="v3-table" style={{ marginTop: 8 }}>
          <thead>
            <tr><th>锁批单号</th><th>客户</th><th>关联 PO</th><th>SKU / 成品批号</th><th>锁定数量</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            {batchLocks.map((lk) => (
              <tr key={lk.lock_id}>
                <td>{lk.lock_id}</td>
                <td><b>{lk.customer_name}</b></td>
                <td>{lk.order_id}</td>
                <td>{lk.sku_id} · {lk.batch_no}</td>
                <td>{lk.locked_qty} 箱</td>
                <td style={{ color: lk.status === '已锁定' ? '#b45309' : '#64748b' }}>{lk.status}</td>
                <td>
                  {lk.status === '已锁定' && (
                    <button type="button" className="btn btn-sm btn-ghost" disabled={busy} onClick={() => handleReleaseLock(lk.lock_id)}>
                      释放锁定
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};
