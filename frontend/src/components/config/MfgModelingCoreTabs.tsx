import React, { useState } from 'react';
import { apiGet, apiPost, apiPut } from '../../api/client';
import type {
  ChangeoverCipRule,
  DisposalOrderRow,
  FamilyImpactResponse,
  FamilySplitResponse,
  LineOeeItem,
  NearExpiryBatchRow,
  ProductFamilyGroup,
  RepackTransferRecord,
  SfgInventoryRow,
  SfgWorkOrderRow,
  ValidVGroupRow,
} from './mfgModelingTypes';

interface MsgSetter {
  onMsg: (msg: string) => void;
  onReload: () => Promise<void>;
}

// ── M1: 产品族 / 变体同源 ────────────────────────────────────────────────────
export const M1FamiliesTab: React.FC<
  MsgSetter & { families: ProductFamilyGroup[]; repacks: RepackTransferRecord[] }
> = ({ families, repacks, onMsg, onReload }) => {
  const [selectedFam, setSelectedFam] = useState<string>(families[0]?.family_id || 'FAM-CANDY');
  const [impact, setImpact] = useState<FamilyImpactResponse | null>(null);
  const [splitRes, setSplitRes] = useState<FamilySplitResponse | null>(null);
  const [splitQty, setSplitQty] = useState<string>('5000');
  const [repackQty, setRepackQty] = useState<string>('50');
  const [busy, setBusy] = useState(false);

  const curFam = families.find((f) => f.family_id === selectedFam) || families[0];

  const handleLoadImpact = async (fid: string) => {
    setBusy(true);
    try {
      const res = await apiGet<FamilyImpactResponse>(`/mfg-modeling/families/${encodeURIComponent(fid)}/impact`);
      setImpact(res);
    } catch (e) {
      onMsg(`母配方影响清单加载失败：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleSplit = async () => {
    if (!curFam) return;
    setBusy(true);
    try {
      const res = await apiPost<FamilySplitResponse>('/mfg-modeling/families/split-forecast', {
        family_id: curFam.family_id,
        total_family_qty: Number(splitQty) || 5000,
      });
      setSplitRes(res);
      onMsg(`已将 ${curFam.family_name} 族预测 ${res.total_family_qty} 箱按历史占比拆解至 ${res.splits.length} 个变体（汇总 ${res.reconciled_sum}）`);
    } catch (e) {
      onMsg(`族预测拆分失败：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleRepack = async () => {
    if (!curFam || curFam.variants.length < 2) return;
    setBusy(true);
    try {
      const fromSku = curFam.variants[0].sku_id;
      const toSku = curFam.variants[1].sku_id;
      const res = await apiPost<{ transfer_id: string; received_qty: number }>('/mfg-modeling/families/repack-transfer', {
        family_id: curFam.family_id,
        from_sku_id: fromSku,
        to_sku_id: toSku,
        qty: Number(repackQty) || 50,
        repack_loss_pct: 2.0,
        reason: '同族母配方改包装应急调拨',
      });
      onMsg(`同族改包装转库存成功（${res.transfer_id}）：${fromSku} → ${toSku}，实入 ${res.received_qty} 箱`);
      await onReload();
    } catch (e) {
      onMsg(`改包装转库存失败：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-w4a-panel="m1">
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {families.map((f) => (
          <button
            key={f.family_id}
            type="button"
            className={`btn btn-sm ${curFam?.family_id === f.family_id ? 'btn-primary' : 'btn-ghost'}`}
            onClick={() => {
              setSelectedFam(f.family_id);
              setImpact(null);
              setSplitRes(null);
            }}
          >
            <span style={{ display: 'inline-block', width: 9, height: 9, borderRadius: '50%', background: f.family_color, marginRight: 6 }} />
            {f.family_name} ({f.variant_count})
          </button>
        ))}
      </div>

      {curFam && (
        <div className="v3-card" style={{ padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
            <div>
              <strong>{curFam.family_name}</strong>
              <span style={{ marginLeft: 10, color: '#64748b', fontSize: 12 }}>
                族编码 {curFam.family_id} · 母配方 {curFam.parent_recipe_id} · 过敏原：{curFam.allergens.join(' / ')}
              </span>
            </div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <button type="button" className="btn btn-sm btn-ghost" disabled={busy} onClick={() => handleLoadImpact(curFam.family_id)}>
                查看母配方影响清单
              </button>
              <input type="number" value={splitQty} onChange={(e) => setSplitQty(e.target.value)} style={{ width: 84, padding: '4px 6px' }} />
              <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={handleSplit}>
                族预测拆分
              </button>
              <input type="number" value={repackQty} onChange={(e) => setRepackQty(e.target.value)} style={{ width: 68, padding: '4px 6px' }} />
              <button type="button" className="btn btn-sm btn-ghost" disabled={busy || curFam.variants.length < 2} onClick={handleRepack}>
                同族改包装转库存
              </button>
            </div>
          </div>

          <table className="v3-table" style={{ marginTop: 10 }}>
            <thead>
              <tr>
                <th>变体 SKU</th>
                <th>名称</th>
                <th>口味属性</th>
                <th>包装规格</th>
                <th>过敏原</th>
                <th>主产线</th>
                <th>现存库存</th>
                <th>MOQ / 整箱</th>
              </tr>
            </thead>
            <tbody>
              {curFam.variants.slice(0, 8).map((v) => (
                <tr key={v.sku_id}>
                  <td>{v.sku_id}</td>
                  <td>{v.sku_name}</td>
                  <td>{v.flavor_attr}</td>
                  <td>{v.pack_spec}</td>
                  <td>{v.allergen_tag}</td>
                  <td>{v.main_line}</td>
                  <td>{v.on_hand_qty.toLocaleString()}</td>
                  <td>{v.moq_qty} / {v.order_multiple_qty}</td>
                </tr>
              ))}
            </tbody>
          </table>

          {impact && (
            <div style={{ marginTop: 10, padding: 10, background: '#f8fafc', borderRadius: 6, fontSize: 12 }}>
              <strong>母配方 {impact.parent_recipe_id} 变更影响清单：</strong>
              波及 <b>{impact.impacted_sku_count}</b> 个变体 SKU、<b>{impact.impacted_mo_count}</b> 张在排工单
              （示例：{impact.impacted_mos.slice(0, 4).map((m) => `${m.mo_id}[${m.bom_version_locked}]`).join('、')}）
            </div>
          )}

          {splitRes && (
            <div style={{ marginTop: 10, padding: 10, background: '#ecfdf5', borderRadius: 6, fontSize: 12 }}>
              <strong>族预测拆分回执（总量 {splitRes.total_family_qty} → 汇总 {splitRes.reconciled_sum}）：</strong>
              {splitRes.splits.slice(0, 5).map((s) => `${s.sku_id} ${s.allocated_qty}箱(${s.share_pct}%)`).join(' · ')}
            </div>
          )}
        </div>
      )}

      {repacks.length > 0 && (
        <div className="v3-card" style={{ padding: 12 }}>
          <strong style={{ fontSize: 13 }}>同族改包装转库存台账（近 {repacks.length} 笔）</strong>
          <table className="v3-table" style={{ marginTop: 8 }}>
            <thead>
              <tr><th>单号</th><th>产品族</th><th>源 SKU → 目标 SKU</th><th>转出 / 损耗 / 实入</th><th>原因</th><th>时间</th></tr>
            </thead>
            <tbody>
              {repacks.slice(0, 5).map((r) => (
                <tr key={r.transfer_id}>
                  <td>{r.transfer_id}</td>
                  <td>{r.family_id}</td>
                  <td>{r.from_sku_id} → {r.to_sku_id}</td>
                  <td>{r.qty} / {r.repack_loss_pct}% / <b>{r.received_qty}</b></td>
                  <td>{r.reason}</td>
                  <td>{r.created_at}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};

// ── M2: 半成品库存账 + 前道工单 + 清洗假 V 组 ───────────────────────────────
export const M2SfgTab: React.FC<
  MsgSetter & { inventory: SfgInventoryRow[]; orders: SfgWorkOrderRow[]; vGroups: ValidVGroupRow[]; filteredFake: number }
> = ({ inventory, orders, vGroups, filteredFake, onMsg, onReload }) => {
  const [semiId, setSemiId] = useState(inventory[0]?.semi_sku_id || 'SFG-CANDY-BASE');
  const [lineCode, setLineCode] = useState(inventory[0]?.upstream_line_code || 'L1');
  const [planQty, setPlanQty] = useState('1000');
  const [busy, setBusy] = useState(false);

  const handleCreateWo = async () => {
    setBusy(true);
    try {
      const res = await apiPost<{ mo_id: string; plan_hours: number }>('/mfg-modeling/sfg/work-order', {
        semi_sku_id: semiId,
        upstream_line_code: lineCode,
        plan_qty: Number(planQty) || 1000,
        due_date: '2026-12-13',
      });
      onMsg(`已创建可排产前道半成品工单 ${res.mo_id}（绑定 ${lineCode}，预计 ${res.plan_hours}h）`);
      await onReload();
    } catch (e) {
      onMsg(`创建前道工单失败：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-w4a-panel="m2">
      <div className="v3-card" style={{ padding: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <strong>半成品库存账与前道产线绑定（已清洗假 V 组：{filteredFake} 组，有效 V 组分流 ≥2：{vGroups.length} 组）</strong>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <select value={semiId} onChange={(e) => setSemiId(e.target.value)}>
              {inventory.map((i) => <option key={i.semi_sku_id} value={i.semi_sku_id}>{i.semi_sku_id}</option>)}
            </select>
            <select value={lineCode} onChange={(e) => setLineCode(e.target.value)}>
              <option value="L1">L1 糖果线</option>
              <option value="L2">L2 糕点线</option>
              <option value="L3">L3 饮料线</option>
            </select>
            <input type="number" value={planQty} onChange={(e) => setPlanQty(e.target.value)} style={{ width: 80, padding: '4px 6px' }} />
            <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={handleCreateWo}>
              新建前道半成品工单
            </button>
          </div>
        </div>
        <table className="v3-table" style={{ marginTop: 10 }}>
          <thead>
            <tr><th>半成品编码</th><th>名称</th><th>绑定前道产线</th><th>现存量</th><th>已预留</th><th>可用库存</th><th>安全库存</th></tr>
          </thead>
          <tbody>
            {inventory.map((r) => (
              <tr key={r.semi_sku_id}>
                <td>{r.semi_sku_id}</td>
                <td>{r.semi_sku_name}</td>
                <td><b>{r.upstream_line_code}</b></td>
                <td>{r.on_hand_qty} {r.unit}</td>
                <td>{r.reserved_qty} {r.unit}</td>
                <td style={{ color: '#047857', fontWeight: 600 }}>{r.available_qty} {r.unit}</td>
                <td>{r.safety_stock_qty} {r.unit}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="v3-card" style={{ padding: 14 }}>
        <strong style={{ fontSize: 13 }}>可排产前道工单（order_level = 1，共 {orders.length} 单）</strong>
        <table className="v3-table" style={{ marginTop: 8 }}>
          <thead>
            <tr><th>前道工单号</th><th>半成品</th><th>绑定产线</th><th>计划量</th><th>工时</th><th>交期</th><th>状态</th></tr>
          </thead>
          <tbody>
            {orders.map((m) => (
              <tr key={m.mo_id}>
                <td>{m.mo_id}</td>
                <td>{m.sku_id} · {m.sku_name}</td>
                <td>{m.line_code}</td>
                <td>{m.plan_qty}</td>
                <td>{m.plan_hours}h</td>
                <td>{m.due_date}</td>
                <td>{m.kitting_status}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

// ── M5: 换线矩阵 + 过敏原顺序 + 共享 CIP 站排队 ──────────────────────────────
export const M5ChangeoverCipTab: React.FC<
  MsgSetter & { rules: ChangeoverCipRule[]; allergens: Array<{ tag: string; rank: number }> }
> = ({ rules, allergens, onMsg, onReload }) => {
  const [lineCode, setLineCode] = useState('L1');
  const [fromTag, setFromTag] = useState('FAM-CANDY:乳制品');
  const [toTag, setToTag] = useState('FAM-CANDY:无过敏原');
  const [durMin, setDurMin] = useState('90');
  const [ctype, setCtype] = useState('allergen_cip');
  const [busy, setBusy] = useState(false);

  const handleSave = async () => {
    setBusy(true);
    try {
      await apiPost('/mfg-modeling/changeover-cip', {
        line_code: lineCode,
        from_tag: fromTag,
        to_tag: toTag,
        duration_min: Number(durMin) || 60,
        needs_cip: ctype === 'intra_family' ? 0 : 1,
        changeover_type: ctype,
        cip_station_id: 'CIP-STATION-1',
        notes: '配置中心维护规则',
      });
      onMsg(`已保存换线与 CIP 规则（${lineCode}: ${fromTag} → ${toTag}，${durMin}min）并清空 APS 缓存重算`);
      await onReload();
    } catch (e) {
      onMsg(`保存失败：${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-w4a-panel="m5">
      <div className="v3-card" style={{ padding: 14 }}>
        <div style={{ fontSize: 12, color: '#475569', marginBottom: 10 }}>
          <strong>过敏原推荐升序（免全洗）：</strong>
          {allergens.map((a) => `${a.rank}:${a.tag}`).join('  →  ')}
          <span style={{ marginLeft: 10, color: '#b45309' }}>（降序切换强制触发共享 CIP 站 CIP-STATION-1 排队清洗并计入排程工时）</span>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
          <input value={lineCode} onChange={(e) => setLineCode(e.target.value)} style={{ width: 64, padding: '4px 6px' }} placeholder="产线" />
          <input value={fromTag} onChange={(e) => setFromTag(e.target.value)} style={{ width: 170, padding: '4px 6px' }} placeholder="前序标签" />
          <span>→</span>
          <input value={toTag} onChange={(e) => setToTag(e.target.value)} style={{ width: 170, padding: '4px 6px' }} placeholder="后序标签" />
          <select value={ctype} onChange={(e) => setCtype(e.target.value)}>
            <option value="intra_family">族内切换</option>
            <option value="inter_family">跨族切换</option>
            <option value="allergen_cip">过敏原降序CIP</option>
          </select>
          <input type="number" value={durMin} onChange={(e) => setDurMin(e.target.value)} style={{ width: 68, padding: '4px 6px' }} />
          <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={handleSave}>保存换线/CIP规则</button>
        </div>
        <table className="v3-table">
          <thead>
            <tr><th>产线</th><th>类型</th><th>前序 → 后序</th><th>时长(分)</th><th>共享 CIP 站</th><th>说明</th></tr>
          </thead>
          <tbody>
            {rules.map((r) => (
              <tr key={r.id}>
                <td>{r.line_code}</td>
                <td>{r.changeover_type === 'intra_family' ? '族内快切' : r.changeover_type === 'allergen_cip' ? '过敏原CIP' : '跨族换线'}</td>
                <td>{r.from_tag} → {r.to_tag}</td>
                <td><b>{r.duration_min} min</b></td>
                <td>{r.needs_cip ? (r.cip_station_id || 'CIP-STATION-1') : '免洗'}</td>
                <td>{r.notes}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

// ── M6: OEE 三率折算可用产能 ─────────────────────────────────────────────────
export const M6OeeTab: React.FC<
  MsgSetter & { lines: LineOeeItem[]; formula: string; avgOeePct: number }
> = ({ lines, formula, avgOeePct, onMsg, onReload }) => {
  const [edits, setEdits] = useState<Record<string, { a: string; p: string; q: string }>>({});
  const [busy, setBusy] = useState<string>('');

  const handleSave = async (ln: LineOeeItem) => {
    const cur = edits[ln.line_code] || {
      a: String(ln.oee_availability),
      p: String(ln.oee_performance),
      q: String(ln.oee_quality),
    };
    setBusy(ln.line_code);
    try {
      const res = await apiPut<{ oee_pct: number; effective_weekly_hours: number }>(
        `/mfg-modeling/oee/${encodeURIComponent(ln.line_code)}`,
        {
          oee_availability: Number(cur.a),
          oee_performance: Number(cur.p),
          oee_quality: Number(cur.q),
        }
      );
      onMsg(`${ln.line_code} OEE 三率已更新为 ${res.oee_pct}%，折算周可用工时 ${res.effective_weekly_hours}h`);
      await onReload();
    } catch (e) {
      onMsg(`OEE 更新失败：${String(e)}`);
    } finally {
      setBusy('');
    }
  };

  return (
    <div className="v3-card" style={{ padding: 14 }} data-w4a-panel="m6">
      <div style={{ marginBottom: 10, fontSize: 12, color: '#334155' }}>
        <strong>负荷分母口径：</strong>{formula} · 全厂平均 OEE：<b>{avgOeePct}%</b>
      </div>
      <table className="v3-table">
        <thead>
          <tr><th>产线</th><th>名义周工时</th><th>时间稼动(A)</th><th>性能稼动(P)</th><th>良品率(Q)</th><th>综合 OEE</th><th>折算可用工时 / 净节拍</th><th>操作</th></tr>
        </thead>
        <tbody>
          {lines.map((ln) => {
            const ed = edits[ln.line_code] || {
              a: String(ln.oee_availability),
              p: String(ln.oee_performance),
              q: String(ln.oee_quality),
            };
            return (
              <tr key={ln.line_code}>
                <td><b>{ln.line_code}</b> {ln.line_name}</td>
                <td>{ln.nominal_weekly_hours}h</td>
                <td>
                  <input type="number" step="0.01" min="0.3" max="1" value={ed.a}
                    onChange={(e) => setEdits({ ...edits, [ln.line_code]: { ...ed, a: e.target.value } })}
                    style={{ width: 64, padding: '2px 4px' }} />
                </td>
                <td>
                  <input type="number" step="0.01" min="0.3" max="1" value={ed.p}
                    onChange={(e) => setEdits({ ...edits, [ln.line_code]: { ...ed, p: e.target.value } })}
                    style={{ width: 64, padding: '2px 4px' }} />
                </td>
                <td>
                  <input type="number" step="0.005" min="0.5" max="1" value={ed.q}
                    onChange={(e) => setEdits({ ...edits, [ln.line_code]: { ...ed, q: e.target.value } })}
                    style={{ width: 68, padding: '2px 4px' }} />
                </td>
                <td style={{ fontWeight: 700, color: ln.oee_pct < 78 ? '#dc2626' : '#047857' }}>{ln.oee_pct}%</td>
                <td>{ln.effective_weekly_hours}h/周 · {ln.effective_net_rate}箱/h</td>
                <td>
                  <button type="button" className="btn btn-sm btn-primary" disabled={busy === ln.line_code} onClick={() => handleSave(ln)}>
                    应用
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
};

// ── M7: 效期 FEFO 硬约束 + 临期分池处置单落账 ────────────────────────────────
export const M7FefoDisposalTab: React.FC<
  MsgSetter & {
    kaMinPct: number;
    blockedTotal: number;
    batches: NearExpiryBatchRow[];
    disposals: DisposalOrderRow[];
  }
> = ({ kaMinPct, blockedTotal, batches, disposals, onMsg, onReload }) => {
  const [poolType, setPoolType] = useState('折扣特卖池');
  const [busyBatch, setBusyBatch] = useState('');

  const handleDispose = async (b: NearExpiryBatchRow) => {
    setBusyBatch(b.batch_no);
    try {
      const qty = Math.min(b.remaining_qty, Math.max(10, Math.round(b.remaining_qty * 0.25)));
      const res = await apiPost<{ disposal_id: string; recovered_yuan: number }>('/mfg-modeling/fefo-disposal', {
        batch_no: b.batch_no,
        qty,
        pool_type: poolType,
        discount_pct: poolType === '公益捐赠池' ? 100 : 35,
        notes: 'FEFO 硬约束拦截临期批转分池处置落账',
      });
      onMsg(`临期处置单 ${res.disposal_id} 已落账并扣减批次库存（回收 ¥${res.recovered_yuan.toLocaleString()}）`);
      await onReload();
    } catch (e) {
      onMsg(`处置落账失败：${String(e)}`);
    } finally {
      setBusyBatch('');
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-w4a-panel="m7">
      <div className="v3-card" style={{ padding: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
          <div>
            <strong>FEFO 硬约束禁发池：</strong>商超 KA 允收门槛 <b>{kaMinPct}%</b>，当前低于门槛禁发总量 <b style={{ color: '#dc2626' }}>{blockedTotal.toLocaleString()} 箱</b>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <span style={{ fontSize: 12 }}>处置去向池：</span>
            <select value={poolType} onChange={(e) => setPoolType(e.target.value)}>
              <option value="折扣特卖池">折扣特卖池</option>
              <option value="员工内购池">员工内购池</option>
              <option value="公益捐赠池">公益捐赠池</option>
              <option value="销毁报废池">销毁报废池</option>
            </select>
          </div>
        </div>
        <table className="v3-table">
          <thead>
            <tr><th>成品批次</th><th>SKU</th><th>到期日</th><th>剩余天数 / 效期占比</th><th>余量</th><th>FEFO 状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            {batches.slice(0, 8).map((b) => (
              <tr key={b.batch_no}>
                <td>{b.batch_no}</td>
                <td>{b.sku_id} · {b.sku_name}</td>
                <td>{b.expiry_date}</td>
                <td>{b.remaining_days}天 / <b>{b.remaining_ratio_pct}%</b></td>
                <td>{b.remaining_qty}</td>
                <td style={{ color: b.fefo_blocked_for_ka ? '#dc2626' : '#047857', fontWeight: 600 }}>
                  {b.fefo_blocked_for_ka ? '禁发KA（需分池）' : '可正常发运'}
                </td>
                <td>
                  <button type="button" className="btn btn-sm btn-ghost" disabled={busyBatch === b.batch_no} onClick={() => handleDispose(b)}>
                    分池处置落账
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="v3-card" style={{ padding: 14 }}>
        <strong style={{ fontSize: 13 }}>临期分池处置单台账（已落账 {disposals.length} 单）</strong>
        <table className="v3-table" style={{ marginTop: 8 }}>
          <thead>
            <tr><th>处置单号</th><th>批次 / SKU</th><th>处置池</th><th>处置量</th><th>预计回收</th><th>状态</th><th>说明</th></tr>
          </thead>
          <tbody>
            {disposals.slice(0, 6).map((d) => (
              <tr key={d.disposal_id}>
                <td>{d.disposal_id}</td>
                <td>{d.batch_no} ({d.sku_id})</td>
                <td>{d.pool_type}</td>
                <td>{d.qty} 箱</td>
                <td>¥{d.recovered_yuan.toLocaleString()}</td>
                <td style={{ color: '#047857' }}>{d.status}</td>
                <td>{d.notes}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};
