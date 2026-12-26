import { useEffect, useState } from 'react';
import { apiGet, apiPost, fmtNum } from '../api/client';
import { useAppContext, useUnitConfig } from '../store/AppContext';

interface AltOption {
  alt_material_id: string;
  alt_material_name: string;
  supplier: string;
  alt_required_qty: number;
  alt_available_qty: number;
  cost_delta_pct: number;
  can_full_cover: boolean;
}

interface BomNode {
  level: number;
  parent_code: string;
  stage_name: string;
  material_id: string;
  material_name: string;
  unit: string;
  gross_req: number;
  on_hand: number;
  net_gap: number;
  status: string;
  alternates: AltOption[];
}

interface UnlockCandidate {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  primary_material_id: string;
  primary_material_name: string;
  alt_material_id: string;
  alt_material_name: string;
  extra_cost_yuan: number;
}

interface Props {
  open: boolean;
  onClose: () => void;
  onUnlocked?: () => void;
}

export default function AltBomModal({ open, onClose, onUnlocked }: Props) {
  const { factory, pushToast, refreshAll } = useAppContext();
  const { baseUom, currencySymbol } = useUnitConfig();
  const [skuId, setSkuId] = useState('');
  const [orderQty, setOrderQty] = useState(5000);
  const [nodes, setNodes] = useState<BomNode[]>([]);
  const [candidates, setCandidates] = useState<UnlockCandidate[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyMo, setBusyMo] = useState('');

  const loadData = () => {
    setLoading(true);
    Promise.all([
      apiGet<{ nodes: BomNode[] }>(`/aps/bom-explode?sku_id=${encodeURIComponent(skuId)}&order_qty=${orderQty}`).catch(() => ({ nodes: [] })),
      apiGet<{ options?: UnlockCandidate[] }>(`/aps/alt-bom/options?factory=${encodeURIComponent(factory || 'all')}`).catch(() => ({ options: [] })),
    ])
      .then(([bomRes, optRes]) => {
        setNodes(bomRes?.nodes || []);
        setCandidates(optRes?.options || []);
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    if (open) loadData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  if (!open) return null;

  const handleUnlock = async (c: UnlockCandidate) => {
    setBusyMo(c.mo_id);
    try {
      await apiPost('/aps/alt-bom/unlock', {
        mo_id: c.mo_id,
        primary_material_id: c.primary_material_id,
        alt_material_id: c.alt_material_id,
      });
      pushToast('ok', `工单 ${c.mo_id} 已采用替代料 ${c.alt_material_name} 解锁排程`);
      loadData();
      refreshAll();
      onUnlocked?.();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '替代料解锁失败');
    } finally {
      setBusyMo('');
    }
  };

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1060,
        background: 'rgba(15, 23, 42, 0.4)',
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
        padding: 16,
      }}
      onClick={onClose}
    >
      <div
        className="card"
        style={{
          width: 'min(820px, 95vw)',
          maxHeight: '86vh',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
          padding: 0,
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ padding: '14px 18px', borderBottom: '1px solid #e2e8f0', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div>
            <h3 style={{ margin: 0, fontSize: 15.5, fontWeight: 700, color: '#0f172a' }}>
              多级 BOM 展算与替代料一键解锁
            </h3>
            <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
              沿成品 → 半成品 → 原料逐级展算并冲减半成品库存，主料缺口自动匹配替代料核算成本增量。
            </div>
          </div>
          <button type="button" className="btn" onClick={onClose}>关闭</button>
        </div>

        <div style={{ flex: 1, overflowY: 'auto', padding: 18 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 14 }}>
            <input className="input" value={skuId} onChange={(e) => setSkuId(e.target.value)} style={{ width: 120 }} placeholder="SKU编码" />
            <input
              type="number"
              className="input"
              value={orderQty}
              onChange={(e) => setOrderQty(Math.max(1, Number(e.target.value) || 1000))}
              style={{ width: 110 }}
            />
            <span className="muted" style={{ fontSize: 12 }}>{baseUom}</span>
            <button type="button" className="btn primary" disabled={loading} onClick={loadData}>
              {loading ? '展算中…' : '重新展算 BOM'}
            </button>
          </div>

          {candidates.length > 0 && (
            <div style={{ marginBottom: 16, padding: 12, borderRadius: 8, background: '#fff7ed', border: '1px solid #fdba74' }}>
              <div style={{ fontSize: 13, fontWeight: 700, color: '#9a3412', marginBottom: 8 }}>
                可一键替代解锁的缺料工单（{candidates.length} 张）
              </div>
              {candidates.slice(0, 6).map((c) => (
                <div
                  key={`${c.mo_id}-${c.alt_material_id}`}
                  style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, padding: '6px 0', borderBottom: '1px dashed #fed7aa' }}
                >
                  <div style={{ fontSize: 12 }}>
                    <strong>{c.mo_id}</strong> ({c.sku_name})：{c.primary_material_name} → <strong>{c.alt_material_name}</strong>
                    <span className="muted" style={{ marginLeft: 8 }}>
                      成本增量 {currencySymbol}{fmtNum(c.extra_cost_yuan, 0)}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn primary"
                    style={{ fontSize: 11.5 }}
                    disabled={busyMo === c.mo_id}
                    onClick={() => void handleUnlock(c)}
                  >
                    {busyMo === c.mo_id ? '解锁中…' : '一键替代解锁'}
                  </button>
                </div>
              ))}
            </div>
          )}

          <table className="tbl" style={{ fontSize: 12 }}>
            <thead>
              <tr>
                <th>层级</th>
                <th>物料</th>
                <th>工序/环节</th>
                <th>毛需求</th>
                <th>在库可用</th>
                <th>净缺口</th>
                <th>齐套/替代状态</th>
              </tr>
            </thead>
            <tbody>
              {nodes.map((n) => (
                <tr key={`${n.level}-${n.material_id}`}>
                  <td>L{n.level}</td>
                  <td>{n.material_id} · {n.material_name}</td>
                  <td>{n.stage_name}</td>
                  <td>{fmtNum(n.gross_req, 1)} {n.unit}</td>
                  <td>{fmtNum(n.on_hand, 1)} {n.unit}</td>
                  <td style={{ color: n.net_gap > 0 ? '#dc2626' : '#0f766e', fontWeight: 600 }}>
                    {fmtNum(n.net_gap, 1)} {n.unit}
                  </td>
                  <td>
                    <span className={`pill ${n.status === '齐套' ? 'ok' : n.status === '可替代解锁' ? 'warn' : 'danger'}`} style={{ fontSize: 10.5 }}>
                      {n.status}
                    </span>
                  </td>
                </tr>
              ))}
              {nodes.length === 0 && (
                <tr>
                  <td colSpan={7} className="muted" style={{ textAlign: 'center', padding: 16 }}>
                    未找到该 SKU 的多级 BOM 明细。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
