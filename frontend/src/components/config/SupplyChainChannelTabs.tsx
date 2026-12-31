import React, { useState } from 'react';
import { apiGet, apiPost } from '../../api/client';
import type {
  DealerChannelRow,
  InterPlantTransferRow,
  PromoCampaignRow,
  SubcontractOrderRow,
  SupplierQuoteResponse,
  SupplierTierRow,
} from './supplyChainExtTypes';

interface TabCb {
  onMsg: (msg: string) => void;
  onReload: () => Promise<void>;
}

// ── M3: 经销商渠道库存与压货预警 ─────────────────────────────────────────────
export const M3DealerChannelTab: React.FC<
  TabCb & { rows: DealerChannelRow[]; redCount: number; totalInv: number }
> = ({ rows, redCount, totalInv, onMsg, onReload }) => {
  const [dealerCode, setDealerCode] = useState('DLR-GD-01');
  const [dealerName, setDealerName] = useState('华南嘉丰商贸（总代）');
  const [skuId, setSkuId] = useState('SKU-1004');
  const [onHand, setOnHand] = useState(4800);
  const [sellIn, setSellIn] = useState(3900);
  const [sellOut, setSellOut] = useState(2100);

  const submit = async () => {
    try {
      const res = await apiPost<{ stuffing_alert_level: string; channel_dos_days: number }>(
        '/supply-chain-ext/dealer-channel',
        {
          dealer_code: dealerCode,
          dealer_name: dealerName,
          region: '华南区',
          channel: '区域总代',
          sku_id: skuId,
          channel_on_hand_qty: onHand,
          sell_in_30d_qty: sellIn,
          sell_out_30d_qty: sellOut,
        }
      );
      onMsg(`M3 渠道库存已重算：DOS ${res.channel_dos_days} 天 · 预警状态 ${res.stuffing_alert_level}`);
      await onReload();
    } catch (e) {
      onMsg(`更新渠道库存失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: 12, padding: '8px 12px', background: '#fef2f2', border: '1px solid #fecaca', borderRadius: 6 }}>
        <strong>M3 经销商渠道库存层：</strong>
        <span>红灯压货预警 <strong style={{ color: '#dc2626' }}>{redCount}</strong> 条 · 渠道总库存 <strong>{totalInv.toLocaleString()}</strong> 箱</span>
        <input value={dealerCode} onChange={(e) => setDealerCode(e.target.value)} placeholder="经销商编码" style={{ width: 96, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={dealerName} onChange={(e) => setDealerName(e.target.value)} placeholder="经销商名" style={{ width: 130, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={skuId} onChange={(e) => setSkuId(e.target.value)} placeholder="SKU" style={{ width: 84, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={onHand} onChange={(e) => setOnHand(Number(e.target.value))} title="渠道库存" style={{ width: 72, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={sellIn} onChange={(e) => setSellIn(Number(e.target.value))} title="30天出厂Sell-in" style={{ width: 72, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={sellOut} onChange={(e) => setSellOut(Number(e.target.value))} title="30天动销Sell-out" style={{ width: 72, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <button className="btn-primary btn-xs" onClick={submit}>登记并重算压货</button>
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>经销商 / 区域</th>
            <th>SKU</th>
            <th>渠道现存</th>
            <th>30天 Sell-in</th>
            <th>30天 Sell-out</th>
            <th>进销比</th>
            <th>渠道 DOS</th>
            <th>压货预警</th>
            <th>补货折减系数</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.dealer_code}-${r.sku_id}`}>
              <td><strong>{r.dealer_name}</strong> <span style={{ color: '#64748b' }}>({r.region})</span></td>
              <td>{r.sku_id} · {r.sku_name}</td>
              <td>{r.channel_on_hand_qty.toLocaleString()}</td>
              <td>{r.sell_in_30d_qty.toLocaleString()}</td>
              <td>{r.sell_out_30d_qty.toLocaleString()}</td>
              <td>{r.sell_in_out_ratio}x</td>
              <td><strong>{r.channel_dos_days} 天</strong></td>
              <td>
                <span style={{ color: r.stuffing_alert_level === '红灯压货' ? '#dc2626' : r.stuffing_alert_level === '黄灯偏高' ? '#d97706' : '#059669', fontWeight: 700 }}>
                  {r.stuffing_alert_level}
                </span>
              </td>
              <td>× {r.suggested_replenish_factor}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

// ── M4: 促销全生命周期 ───────────────────────────────────────────────────────
export const M4PromoLifecycleTab: React.FC<
  TabCb & { campaigns: PromoCampaignRow[]; totalUplift: number; totalGift: number }
> = ({ campaigns, totalUplift, totalGift, onMsg, onReload }) => {
  const [name, setName] = useState('元旦礼盒满减促销');
  const [skuId, setSkuId] = useState('SKU-1004');
  const [discount, setDiscount] = useState(20);
  const [elasticity, setElasticity] = useState(2.0);
  const [baseQty, setBaseQty] = useState(3000);
  const [giftSku, setGiftSku] = useState('SKU-1012');
  const [giftRatio, setGiftRatio] = useState(0.2);

  const createPromo = async () => {
    try {
      const res = await apiPost<{ campaign_id: string; incremental_uplift_qty: number; gift_planned_qty: number }>(
        '/supply-chain-ext/promo-lifecycle',
        {
          campaign_name: name,
          channel: '电商+商超KA',
          sku_id: skuId,
          start_date: '2026-12-26',
          end_date: '2027-01-03',
          discount_pct: discount,
          price_elasticity: elasticity,
          baseline_qty: baseQty,
          prebuild_weeks: 2,
          post_promo_dip_pct: 20,
          gift_sku_id: giftSku,
          gift_ratio: giftRatio,
        }
      );
      onMsg(`M4 已建促销 ${res.campaign_id}：弹性增量 +${res.incremental_uplift_qty} 箱，赠品自动入计划 ${res.gift_planned_qty} 件`);
      await onReload();
    } catch (e) {
      onMsg(`新建促销计划失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: 12, padding: '8px 12px', background: '#f5f3ff', border: '1px solid #ddd6fe', borderRadius: 6 }}>
        <strong>M4 促销全生命周期：</strong>
        <span>累计分离增量 <strong>+{totalUplift.toLocaleString()}</strong> 箱 · 赠品入计划 <strong>{totalGift.toLocaleString()}</strong> 件</span>
        <input value={name} onChange={(e) => setName(e.target.value)} style={{ width: 135, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={skuId} onChange={(e) => setSkuId(e.target.value)} style={{ width: 82, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={discount} onChange={(e) => setDiscount(Number(e.target.value))} title="折扣%" style={{ width: 56, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" step="0.1" value={elasticity} onChange={(e) => setElasticity(Number(e.target.value))} title="价格弹性" style={{ width: 56, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={baseQty} onChange={(e) => setBaseQty(Number(e.target.value))} title="基线量" style={{ width: 68, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={giftSku} onChange={(e) => setGiftSku(e.target.value)} placeholder="赠品SKU" style={{ width: 82, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" step="0.05" value={giftRatio} onChange={(e) => setGiftRatio(Number(e.target.value))} title="搭赠比例" style={{ width: 56, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <button className="btn-primary btn-xs" onClick={createPromo}>测算并下发促销计划</button>
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>活动 / 档期</th>
            <th>主推 SKU</th>
            <th>折扣 / 弹性</th>
            <th>基线 + 增量</th>
            <th>前置备货</th>
            <th>促后回落(透支)</th>
            <th>净增益</th>
            <th>赠品入计划</th>
          </tr>
        </thead>
        <tbody>
          {campaigns.map((c) => (
            <tr key={c.campaign_id}>
              <td><strong>{c.campaign_name}</strong><div style={{ color: '#64748b', fontSize: 11 }}>{c.start_date} ~ {c.end_date} ({c.channel})</div></td>
              <td>{c.sku_id} · {c.sku_name}</td>
              <td>-{c.discount_pct}% / E={c.price_elasticity}</td>
              <td>{c.baseline_qty.toLocaleString()} + <strong style={{ color: '#7c3aed' }}>{c.incremental_uplift_qty.toLocaleString()}</strong></td>
              <td>提前 {c.prebuild_weeks} 周</td>
              <td style={{ color: '#dc2626' }}>-{c.post_promo_dip_pct}% (-{c.post_promo_dip_qty})</td>
              <td style={{ color: '#059669', fontWeight: 700 }}>+{c.net_lifecycle_gain_qty}</td>
              <td>{c.gift_sku_id ? `${c.gift_sku_id} × ${c.gift_planned_qty} (${Math.round(c.gift_ratio * 100)}%)` : '无搭赠'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

// ── M11: 供应商分级、MOQ/阶梯价与交期波动 ────────────────────────────────────
export const M11SuppliersTab: React.FC<TabCb & { suppliers: SupplierTierRow[] }> = ({
  suppliers,
  onMsg,
}) => {
  const [matId, setMatId] = useState('M-004');
  const [qty, setQty] = useState(4000);
  const [quote, setQuote] = useState<SupplierQuoteResponse | null>(null);

  const runQuote = async () => {
    try {
      const res = await apiGet<SupplierQuoteResponse>(
        `/supply-chain-ext/suppliers/quote?material_id=${encodeURIComponent(matId)}&order_qty=${qty}`
      );
      setQuote(res);
      onMsg(`M11 阶梯价试算完成：${res.material_id} 采购 ${res.requested_qty}，含 MOQ 折算总价 ¥${res.total_spend_yuan.toLocaleString()}`);
    } catch (e) {
      onMsg(`阶梯价试算失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: 12, padding: '8px 12px', background: '#f0f9ff', border: '1px solid #bae6fd', borderRadius: 6 }}>
        <strong>M11 供应商分级与阶梯价试算：</strong>
        <input value={matId} onChange={(e) => setMatId(e.target.value)} style={{ width: 90, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={qty} onChange={(e) => setQty(Number(e.target.value))} style={{ width: 90, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <button className="btn-primary btn-xs" onClick={runQuote}>按配额与MOQ试算阶梯价</button>
        {quote && (
          <span style={{ color: '#0369a1' }}>
            试算总成本 <strong>¥{quote.total_spend_yuan.toLocaleString()}</strong>：
            {quote.quotes.map((q) => `${q.supplier_name}(${q.tier_label} ¥${q.unit_price}×${q.effective_qty_after_moq})`).join(' + ')}
          </span>
        )}
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>物料</th>
            <th>供应商 / 分级配额</th>
            <th>MOQ</th>
            <th>阶梯价（一/二/三档）</th>
            <th>均值交期 ± 波动(σ)</th>
            <th>P95 安全交期</th>
            <th>准时率</th>
          </tr>
        </thead>
        <tbody>
          {suppliers.map((s) => (
            <tr key={`${s.material_id}-${s.supplier_code}`}>
              <td><strong>{s.material_id}</strong> · {s.material_name}</td>
              <td>{s.supplier_name} <span style={{ color: s.tier_role === '主供' ? '#059669' : '#d97706', fontWeight: 700 }}>[{s.tier_role} {s.quota_split_pct}%]</span></td>
              <td>{s.moq_qty} {s.unit}</td>
              <td>¥{s.tier1_price} / ¥{s.tier2_price} / ¥{s.tier3_price}</td>
              <td>{s.avg_lead_days} ± {s.lead_time_std_days} 天</td>
              <td><strong>{s.effective_lead_days_p95} 天</strong> <span style={{ color: '#64748b' }}>(+{s.recommended_safety_lead_days}d)</span></td>
              <td>{s.on_time_rate_pct}%</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

// ── M16: 多工厂/多仓调拨与在途库存 ───────────────────────────────────────────
export const M16TransfersTab: React.FC<
  TabCb & { transfers: InterPlantTransferRow[]; inTransitTotal: number }
> = ({ transfers, inTransitTotal, onMsg, onReload }) => {
  const [fromFac, setFromFac] = useState('FS');
  const [toFac, setToFac] = useState('DG');
  const [skuId, setSkuId] = useState('SKU-1001');
  const [qty, setQty] = useState(600);

  const createTrf = async () => {
    try {
      const res = await apiPost<{ transfer_id: string; eta_date: string; total_freight_yuan: number }>(
        '/supply-chain-ext/transfers',
        { from_factory: fromFac, to_factory: toFac, sku_id: skuId, transfer_qty: qty, lead_time_days: 2, freight_per_unit_yuan: 1.6, min_shipment_qty: 200 }
      );
      onMsg(`M16 已下达调拨单 ${res.transfer_id}：ETA ${res.eta_date}，预计运费 ¥${res.total_freight_yuan}`);
      await onReload();
    } catch (e) {
      onMsg(`下达调拨单失败：${String(e)}`);
    }
  };

  const receive = async (id: string) => {
    try {
      await apiPost(`/supply-chain-ext/transfers/${encodeURIComponent(id)}/receive`, {});
      onMsg(`调拨单 ${id} 已签收入库，在途库存清零`);
      await onReload();
    } catch (e) {
      onMsg(`签收失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: 12, padding: '8px 12px', background: '#ecfdf5', border: '1px solid #a7f3d0', borderRadius: 6 }}>
        <strong>M16 厂间/仓间调拨网络：</strong>
        <span>当前在途总量 <strong>{inTransitTotal.toLocaleString()}</strong> 箱</span>
        <select value={fromFac} onChange={(e) => setFromFac(e.target.value)} style={{ padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }}>
          <option value="FS">佛山(FS)</option>
          <option value="DG">东莞(DG)</option>
          <option value="SZ">苏州(SZ)</option>
        </select>
        <span>→</span>
        <select value={toFac} onChange={(e) => setToFac(e.target.value)} style={{ padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }}>
          <option value="DG">东莞(DG)</option>
          <option value="FS">佛山(FS)</option>
          <option value="SZ">苏州(SZ)</option>
        </select>
        <input value={skuId} onChange={(e) => setSkuId(e.target.value)} style={{ width: 88, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={qty} onChange={(e) => setQty(Number(e.target.value))} style={{ width: 78, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <button className="btn-primary btn-xs" onClick={createTrf}>下达调拨单</button>
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>调拨单号</th>
            <th>路线</th>
            <th>SKU</th>
            <th>调拨量 / 在途量</th>
            <th>提前期 / ETA</th>
            <th>单箱运费 / 总运费</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {transfers.map((t) => (
            <tr key={t.transfer_id}>
              <td><strong>{t.transfer_id}</strong></td>
              <td>{t.from_factory} → {t.to_factory}</td>
              <td>{t.sku_id} · {t.sku_name}</td>
              <td>{t.transfer_qty} / <strong style={{ color: t.in_transit_qty > 0 ? '#0284c7' : '#64748b' }}>{t.in_transit_qty}</strong></td>
              <td>{t.lead_time_days}天 · {t.eta_date}</td>
              <td>¥{t.freight_per_unit_yuan} / ¥{t.total_freight_yuan}</td>
              <td>{t.status}</td>
              <td>
                {t.status === '在途' ? (
                  <button className="btn-ghost btn-xs" onClick={() => receive(t.transfer_id)}>签收入库</button>
                ) : (
                  <span style={{ color: '#059669' }}>已完成</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

// ── M17: 委外加工 / OEM 代工 ─────────────────────────────────────────────────
export const M17SubcontractTab: React.FC<
  TabCb & { orders: SubcontractOrderRow[]; totalPlan: number; totalFee: number }
> = ({ orders, totalPlan, totalFee, onMsg, onReload }) => {
  const [vendorName, setVendorName] = useState('惠州华美礼盒代工厂');
  const [skuId, setSkuId] = useState('SKU-1002');
  const [supplyMode, setSupplyMode] = useState('客供主料');
  const [planQty, setPlanQty] = useState(3000);

  const createSub = async () => {
    try {
      const res = await apiPost<{ sub_order_id: string; total_fee_yuan: number }>(
        '/supply-chain-ext/subcontract',
        {
          vendor_code: 'OEM-HZ-01',
          vendor_name: vendorName,
          sku_id: skuId,
          supply_mode: supplyMode,
          plan_qty: planQty,
          unit_process_fee_yuan: 3.8,
          monthly_cap_qty: 18000,
          due_date: '2026-12-24',
        }
      );
      onMsg(`M17 已下达委外单 ${res.sub_order_id}，加工费合计 ¥${res.total_fee_yuan.toLocaleString()}`);
      await onReload();
    } catch (e) {
      onMsg(`下达委外单失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: 12, padding: '8px 12px', background: '#fffbeb', border: '1px solid #fde68a', borderRadius: 6 }}>
        <strong>M17 委外代工与外协产能：</strong>
        <span>在执行委外总量 <strong>{totalPlan.toLocaleString()}</strong> 箱 · 加工费预算 <strong>¥{totalFee.toLocaleString()}</strong></span>
        <input value={vendorName} onChange={(e) => setVendorName(e.target.value)} style={{ width: 140, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={skuId} onChange={(e) => setSkuId(e.target.value)} style={{ width: 84, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <select value={supplyMode} onChange={(e) => setSupplyMode(e.target.value)} style={{ padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }}>
          <option value="客供主料">客供主料</option>
          <option value="包工包料">包工包料</option>
        </select>
        <input type="number" value={planQty} onChange={(e) => setPlanQty(Number(e.target.value))} style={{ width: 78, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <button className="btn-primary btn-xs" onClick={createSub}>下达委外单</button>
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>委外单号</th>
            <th>外协商 / 供料方式</th>
            <th>SKU</th>
            <th>计划量 / 完工进度</th>
            <th>外协产能占用</th>
            <th>单价 / 加工费</th>
            <th>交期 / 状态</th>
          </tr>
        </thead>
        <tbody>
          {orders.map((o) => (
            <tr key={o.sub_order_id}>
              <td><strong>{o.sub_order_id}</strong></td>
              <td>{o.vendor_name} <span style={{ color: '#64748b' }}>[{o.supply_mode}]</span></td>
              <td>{o.sku_id} · {o.sku_name}</td>
              <td>{o.plan_qty.toLocaleString()} ({o.progress_pct}%)</td>
              <td>{o.cap_util_pct}% / {o.monthly_cap_qty.toLocaleString()}</td>
              <td>¥{o.unit_process_fee_yuan} / <strong>¥{o.total_fee_yuan.toLocaleString()}</strong></td>
              <td>{o.due_date} · {o.status}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};
